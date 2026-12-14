"""A colour press rolls out across the stage in the scene's own entry order (2026-10-18,
"Tapping a new color seems to wait and then suddenly change the color everywhere. I want it to
rollout as the scene rolls out"), instead of every light changing at once.

Spies on _set_light (what each bulb is actually sent, after _set_slot's _wash_remap) and on
_strip_raw_buf (what each strip segment shows), and records when each light first lands near
the new colour's side of the wheel."""
import colorsys
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import stage_lighting as sl

FAILED = []


def check(name, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", name, detail))
    if not ok:
        FAILED.append(name)


def _engine():
    eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices("4x45,8x1", "drop")   # the 45-seg strips the timings were tuned on
    return eng


def _hue(r, g, b):
    return colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)[0]


def _moved(h0, r, g, b):
    # Turned well away from this light's own hue just before the press. (A fixed "is it green
    # yet" test broke once hue steps went plain: Core's outer lights sit on red's opposite,
    # cyan, which already reads green before the press.)
    if max(r, g, b) < 30:
        return False
    d = abs(_hue(r, g, b) - h0) % 1.0
    return min(d, 1.0 - d) > 0.15


def _greenish(r, g, b):
    return g > 40 and g > r            # strips: red -> green press, "has crossed over"


def _press(scene):
    eng = _engine()
    eng.scene_drifts[scene] = 0.0
    eng._update_staged_color(255, 0, 0)
    eng.set_scene(scene, instant=True, reason="test")
    time.sleep(2.0)
    bulbs = [i for i, ip in enumerate(eng.light_map)
             if ip is not None and i not in eng._strip_indices]
    seen, base = {}, {}
    pressed = [False]
    orig = eng._set_light

    def spy(dev, r, g, b, *a, **k):
        if dev in bulbs and max(r, g, b) >= 30:
            if not pressed[0]:
                base[dev] = _hue(r, g, b)
            elif dev not in seen and dev in base and _moved(base[dev], r, g, b):
                seen[dev] = time.monotonic()
        return orig(dev, r, g, b, *a, **k)

    eng._set_light = spy
    strip_seen = {}
    vetoes = set()
    try:
        time.sleep(3.0)                   # each bulb's own hue before the press (Aurora has dark gaps: a bulb dark for the old 0.5 s was never learned, so it could never be 'moved')
        pressed[0] = True
        t0 = time.monotonic()
        eng._update_staged_color(0, 255, 0)
        while time.monotonic() - t0 < 9.0:
            vetoes.add(eng._desc_veto)
            for s_, c in list(eng._strip_raw_buf.items()):
                if s_ not in strip_seen and _greenish(*c[:3]):
                    strip_seen[s_] = time.monotonic()
            time.sleep(0.01)
    finally:
        eng._set_light = orig
    return eng, bulbs, seen, strip_seen, vetoes, t0


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        for scene in ("aurora", "core", "heartbeat", "chase"):
            print(scene)
            for _attempt in (1, 2):      # one retry: on a busy machine Aurora's dark gaps sometimes hide 2-4 of 8 bulbs for the whole
                eng, bulbs, seen, strip_seen, vetoes, t0 = _press(scene)     # window (1 run in 4 here); a real regression fails both
                if len(seen) == len(bulbs):
                    break
            ts = sorted(seen.values())
            check("%s: every bulb took the new colour" % scene, len(seen) == len(bulbs),
                  "%d of %d" % (len(seen), len(bulbs)))
            spread = (ts[-1] - ts[0]) if len(ts) > 1 else 0.0
            check("%s: ...one after another, not all at once" % scene, spread > 0.3,
                  "first to last %.2fs" % spread)
            n_seg = sum(len(eng._dev_slot_list(d)) for d in eng._strip_indices)
            check("%s: the strips took it too" % scene, len(strip_seen) >= n_seg * 0.8,
                  "%d of %d segments" % (len(strip_seen), n_seg))
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
