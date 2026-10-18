#!/usr/bin/env python3
"""A colour press in a FADE scene melts in over ~2s, on a real simulated rig.

2026-09-23 bug: in Auto Dim (the Pulse scene) the first colour tap crept in over ~30s and a
second tap of the same colour snapped it. Pulse faded over max(0.25, beat_s), but its beat_s is a
whole BREATH (SPEED_PULSE is beats per cycle: 16-40s). The second tap "worked" because
_prev_live was the previous TARGET, so the new fade ran from the new colour to itself.

Checked here:
  1. Pulse: a press reaches the new colour within COLOR_FADE_S (+ a frame or two).
  2. ...and is still visibly partway at a quarter of the fade (it fades, it does not snap).
  3. A second press mid-fade starts from what is on screen, not from the first pick.
  4. Chase keeps the quick 0.35s melt (the user wants it unchanged).
  5. Rainbow and Aurora glide to a new colour (they used to snap on the next frame).

    python3 hil/test_color_fades.py
"""
import colorsys
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _engine():
    eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices("4x15,8x1", "drop")
    return eng


def _bulb_hues(eng):
    """Hue of every lit bulb on the wire right now."""
    bulbs = [eng.light_map[i] for i, ip in enumerate(eng.light_map)
             if ip is not None and i not in eng._strip_indices]
    out = []
    with eng.real._lock:
        for ip in bulbs:
            c = eng.real._last_true.get(ip)
            if c and c[3] and max(c[:3]) > 0:
                out.append(colorsys.rgb_to_hsv(*(x / 255.0 for x in c[:3])))
    return out


def _all_near(hsvs, hue, tol=0.04):
    return bool(hsvs) and all(min(abs(h - hue), 1 - abs(h - hue)) < tol and s > 0.6
                              for h, s, _v in hsvs)


def pulse(eng):
    print("1-3. Pulse (Auto Dim) colour press")
    eng.scene_speeds["pulse"] = 1              # Medium: one breath = 32 beats
    eng.scene_drifts["pulse"] = 0.0            # drift would move the hue under the checks
    eng._update_staged_color(255, 0, 0)
    eng.set_scene("pulse", instant=True, reason="test")
    time.sleep(1.5)
    check("starts red", _all_near(_bulb_hues(eng), 0.0), repr(_bulb_hues(eng)[:2]))
    eng._update_staged_color(0, 0, 255)        # blue, hue 0.667
    time.sleep(0.5)                            # fixed times: the fade must fit
    mid = _bulb_hues(eng)
    check("a quarter in, it is still on its way (a fade, not a snap)",
          mid and not _all_near(mid, 0.667), repr(mid[:2]))
    time.sleep(1.8)                            # 2.3s after the press
    end = _bulb_hues(eng)
    time.sleep(2.0)
    settled = _bulb_hues(eng)                  # the wire's own rendering of blue (colour
    ref = settled[0][0] if settled else -1     # correction shifts hue a little off 0.667)
    check("blue has settled well away from red", settled and _all_near(settled, ref)
          and min(abs(ref - 0.0), 1 - abs(ref - 0.0)) > 0.25, repr(settled[:1]))
    check("reached that blue within the ~2s fade (was a whole breath, 16-40s)",
          _all_near(end, ref, tol=0.02), "at 2.3s %r, settled %r" % (end[:1], settled[:1]))

    # 3. second press mid-fade: _prev_live is what was on screen, not the first target.
    eng._update_staged_color(255, 0, 0)
    time.sleep(1.0)
    on_screen = eng._live_color_eased()
    eng._update_staged_color(0, 255, 0)
    check("a second press mid-fade starts from the colour on screen",
          eng._prev_live == on_screen or
          max(abs(a - b) for a, b in zip(eng._prev_live, on_screen)) <= 12,
          "prev_live %r vs on screen %r" % (eng._prev_live, on_screen))
    check("...not from the first press's target (red)", eng._prev_live != (255, 0, 0),
          repr(eng._prev_live))


def chase(eng):
    print("4. Chase keeps the quick melt")
    eng.set_scene("chase", instant=True, reason="test")
    time.sleep(0.5)
    check("Chase's colour fade is still 0.35s",
          eng._color_fade_s() == sl.SceneEngine.COLOR_REAPPLY_FADE_S, repr(eng._color_fade_s()))
    eng.set_scene("pulse", instant=True, reason="test")
    time.sleep(0.3)
    check("Pulse's is the ~2s FADE", eng._color_fade_s() == sl.SceneEngine.COLOR_FADE_S,
          repr(eng._color_fade_s()))


def _hue_jump(eng, scene):
    """Biggest frame-to-frame hue step of one bulb across a red -> green press."""
    eng.scene_drifts[scene] = 0.0
    eng._update_staged_color(255, 0, 0)
    eng.set_scene(scene, instant=True, reason="test")
    time.sleep(1.5)
    hues = []
    # Spied on _set_light (what a bulb is actually sent), not _set_slot's input: since
    # 2026-10-18 _set_slot turns a not-yet-reached light back to the old colour during a press
    # (_wash_remap), so its input jumps by design and the light does not.
    orig = eng._set_light

    bulb = next(i for i, ip in enumerate(eng.light_map)
                if ip is not None and i not in eng._strip_indices)

    def spy(dev, r, g, b, *a, **k):
        if dev == bulb and max(r, g, b) > 20:
            hues.append(colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)[0])
        return orig(dev, r, g, b, *a, **k)

    eng._set_light = spy
    try:
        time.sleep(0.5)
        eng._update_staged_color(0, 255, 0)    # a third of the wheel away
        time.sleep(3.0)
    finally:
        eng._set_light = orig
    steps = [min(abs(a - b), 1 - abs(a - b)) for a, b in zip(hues, hues[1:])]
    return max(steps) if steps else 1.0, len(hues)


def glides():
    print("5. Rainbow and Aurora glide")
    for scene in ("rainbow", "aurora"):
        eng = _engine()
        jump, n = _hue_jump(eng, scene)
        check("%s: no frame jumps a big hue step on a press" % scene, n > 30 and jump < 0.08,
              "largest step %.3f over %d frames" % (jump, n))


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        eng = _engine()
        pulse(eng)
        chase(eng)
        glides()
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join

if __name__ == "__main__":
    main()
