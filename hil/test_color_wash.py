#!/usr/bin/env python3
"""WASH scenes: a colour press sweeps across the stage the way the scene rolls in.

The 2026-09-23 decision: in Ocean, Mirror, Subdivide, Checkers, Split, the location scenes and
All, a new colour arrives as a wash that follows the scene's own rollout, while the scene keeps
moving underneath — not as one stage-wide melt, and not after waiting a whole cycle.

Every check here watches what the scene actually paints (_set_slot), red -> blue, drift off, and
classifies each write as the old or the new colour by hue:
  1. Ocean washes centre-out, Mirror and Subdivide from the sides in; each takes a real stretch
     of time (not one frame), and every light has the new colour when it is done.
  2. Checkers starts within one flip of the press, and its strips fill progressively.
  3. Split picks the colour up straight away (not at the end of its ping-pong) and carries it on
     the moving front: for a while the old and new primaries are both on stage.
  4. Front washes in its entry direction every time (it used to flip a coin).
  5. All's strips finish with its bulbs (they ignored All's 8x faster pace).
  6. Drift holds still for the length of a wash.

    python3 hil/test_color_wash.py
"""
import colorsys
import math
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []
OLD, NEW = (255, 0, 0), (0, 0, 255)


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _engine(spec="4x15,8x1", rows=None):
    eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices(spec, "drop")
    if rows is not None:
        eng.row_layout = rows      # 4 = the multi-row paths, as on the rig
    return eng


def _kind(rgb, complements=True):
    """'old' (red family), 'new' (blue family), or None (dark / pale / in between)."""
    r, g, b = (x / 255.0 for x in rgb[:3])
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if v < 0.08 or s < 0.3:
        return None
    # Checkers and Split also paint the colour's pale complement: cyan for red, yellow for blue.
    # Off for the field scenes: Ocean tilts the hue along the stage, and since strips lie flat at
    # their full length (2026-10-01) the far end of a blue rope reaches toward cyan. That is the
    # NEW colour's tilt, not red's complement.
    if complements and abs(h - 0.5) < 0.08:
        return "old"
    if complements and abs(h - 0.167) < 0.08:
        return "new"
    if s < 0.45:
        return None
    if min(h, 1 - h) < 0.12:
        return "old"
    if abs(h - 0.667) < 0.12:
        return "new"
    return None


def _run(eng, scene, secs, press_after=1.5, drift=0.0, complements=True):
    """Start `scene` in OLD, press NEW, and record every write for `secs` after the press.
    Returns (t_press, {slot: first time it was painted NEW and stayed NEW}, writes)."""
    eng.scene_drifts[scene] = drift
    eng._update_staged_color(*OLD)
    eng.set_scene(scene, instant=True, reason="test")
    time.sleep(press_after)
    writes = []
    orig = eng._set_slot

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        writes.append((time.monotonic(), slot, _kind((r, g, b), complements)))
        return orig(slot, r, g, b, on=on, force=force, raw=raw)

    eng._set_slot = spy
    try:
        t_press = time.monotonic()
        eng._update_staged_color(*NEW)
        time.sleep(secs)
    finally:
        eng._set_slot = orig
    first_new, last_old = {}, {}
    for t, slot, k in writes:
        if k == "new":
            first_new.setdefault(slot, t)
        elif k == "old":
            last_old[slot] = t
    switched = {s: t - t_press for s, t in first_new.items()
                if last_old.get(s, 0) <= t + 0.25}
    return t_press, switched, writes


def _order_ok(eng, switched, key, label):
    """Slots nearer the wash's start (smaller key) switch earlier, on average."""
    slots = sorted(switched, key=key)
    if len(slots) < 8:
        check("%s: enough lights switched to judge" % label, False, len(slots))
        return
    q = len(slots) // 4
    early = sum(switched[s] for s in slots[:q]) / q
    late = sum(switched[s] for s in slots[-q:]) / q
    check("%s: the first quarter switches before the last quarter" % label, early < late - 0.3,
          "%.2fs vs %.2fs" % (early, late))


def gate_scenes():
    for scene, label, rows in (("ocean", "Ocean centre-out", None),
                               ("ocean", "Ocean centre-out, multi-row", 4),
                               ("mirror", "Mirror centre-out", None),
                               ("subdivide", "Subdivide centre-out", None)):
        print(label)
        eng = _engine(rows=rows)
        _t, sw, _w = _run(eng, scene, 6.0, complements=False)
        n = eng._n_slots()
        check("%s: every light took the new colour" % scene, len(sw) >= n - 2, "%d of %d" % (len(sw), n))
        spread = (max(sw.values()) - min(sw.values())) if sw else 0
        check("%s: it washed across over time, not in one frame" % scene, spread > 0.8,
              "%.2fs from first to last" % spread)
        min_x, min_y, max_x, max_y, _d, _s = eng._field_extents()
        pts = [eng._cell(d) for d, ip in enumerate(eng.light_map) if ip is not None]
        cx = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2.0
        cy = (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2.0
        if scene == "ocean":
            key = lambda s: math.hypot(eng._cell_slot(s)[0] - cx, eng._cell_slot(s)[1] - cy)
        else:
            key = lambda s: abs(eng._cell_slot(s)[0] - cx)   # Mirror/Subdivide bloom centre-out since 2026-10-07 (was sides-in)
        _order_ok(eng, sw, key, scene)


def checkers(rows=None):
    print("Checkers" + (" multi-row" if rows else ""))
    eng = _engine(rows=rows)
    eng.scene_speeds["checkers"] = 1
    _t, sw, _w = _run(eng, "checkers", 8.0, press_after=4.0)
    swap_s = eng.tap.beat_seconds * sl.SceneEngine.SPEED_BEATS[1]
    first = min(sw.values()) if sw else 99
    check("the wash starts within one flip of the press", first <= swap_s + 0.3,
          "first light %.2fs after, a flip is %.2fs" % (first, swap_s))
    strip = eng._dev_slot_list(sorted(eng._strip_indices)[0])
    ts = [sw.get(s) for s in strip]
    ok = None not in ts
    check("a strip's segments all switched", ok, sum(1 for t in ts if t is not None))
    if ok:
        spread = max(ts) - min(ts)
        mono = (all(a <= b + 0.1 for a, b in zip(ts, ts[1:]))
                or all(a >= b - 0.1 for a, b in zip(ts, ts[1:])))
        check("...one after another along the strip (a wipe, not a flash)",
              spread > 1.0 and mono, "%.2fs end to end" % spread)


def split():
    print("Split")
    eng = _engine()
    eng.scene_speeds["split"] = 2
    t_press, sw, writes = _run(eng, "split", 3.0, press_after=2.0)
    first = min(sw.values()) if sw else 99
    check("picked up straight away, not at the end of the ping-pong", first < 1.0,
          "first new light %.2fs after the press" % first)
    # Both primaries on stage at once = the colour is riding the front, not snapping everywhere.
    latest = {}
    both = False
    for t, slot, k in writes:
        latest[slot] = k
        if t - t_press > 0.2:
            vals = set(latest.values())
            if "old" in vals and "new" in vals:
                both = True
                break
    check("for a while the old and new colours are both on stage", both)


def front_direction():
    print("Stage washes in its entry direction")
    firsts = []
    for _ in range(3):
        eng = _engine("8x1")
        _t, sw, _w = _run(eng, "stage", 4.0, press_after=3.0)
        if sw:
            firsts.append(min(sw, key=sw.get))
    check("the same light starts the wash every time", len(firsts) == 3 and len(set(firsts)) == 1,
          firsts)


def all_scene():
    print("All")
    eng = _engine()
    _t, sw, _w = _run(eng, "all", 3.0)
    strips = {s for d in eng._strip_indices for s in eng._dev_slot_list(d)}
    bulb_t = [t for s, t in sw.items() if s not in strips]
    strip_t = [t for s, t in sw.items() if s in strips]
    ok = bool(bulb_t) and bool(strip_t)
    check("both bulbs and strips switched", ok, (len(bulb_t), len(strip_t)))
    if ok:
        check("the strips finish with the bulbs (they took ~8x longer)",
              max(strip_t) <= max(bulb_t) + 0.6, "strips done at %.2fs, bulbs at %.2fs"
              % (max(strip_t), max(bulb_t)))


def drift_pause():
    print("drift during a wash")
    eng = _engine()
    eng.scene_drifts["ocean"] = 1.0
    eng.scene_speeds["ocean"] = 3
    eng._update_staged_color(*OLD)
    eng.set_scene("ocean", instant=True, reason="test")
    time.sleep(1.0)
    eng._update_staged_color(*NEW)
    until = eng._rollout_until
    hues = []
    while time.monotonic() < until - 0.05:
        hues.append(colorsys.rgb_to_hsv(*(x / 255.0 for x in eng.live_color))[0])
        time.sleep(0.05)
    check("the wash set a drift pause", until > time.monotonic() - 5 and len(hues) > 5, len(hues))
    check("...and the colour stayed put through it",
          hues and max(hues) - min(hues) < 0.005, "%.4f" % ((max(hues) - min(hues)) if hues else -1))


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        gate_scenes()
        checkers()
        checkers(rows=4)
        split()
        front_direction()
        all_scene()
        drift_pause()
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
