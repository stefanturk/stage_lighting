#!/usr/bin/env python3
"""Ocean's moving dark patches.

Asked for 2026-09-23: "For ocean in addition to the color waves, can we add some darkness waves?
These would be small patches of a few segments of near darkness with one of complete darkness in
the middle, moving around. Similar to the way the colors move around."

Checked against the shipping module-level functions, and on a real simulated rig:
  1. A patch is fully dark at its centre and ramps evenly back to full OCEAN_DARK_RADIUS
     segments out (widened twice on 2026-10-07).
  2. The patches move, and over a clock cycle each one crosses the whole rig.
  3. Two patches on top of each other stay 0..1 (they multiply, never go negative).
  4. On --sim: some light hits black during Ocean (the swell alone never goes below ~45%), while
     at any moment most of the stage is untouched by darkness.
  5. A patch runs continuously down a strip: neighbouring segments never differ by a hard jump
     except at the one fully-dark core.

    python3 hil/test_ocean_dark_patches.py
"""
import math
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


def shape():
    print("1. the shape of one patch")
    c = [(10.0, 0.0)]
    R = sl.OCEAN_DARK_RADIUS
    at = [sl.ocean_dark_mask(10.0 + R * k / 5.0, 0.0, c) for k in range(0, 7)]
    # An even ramp from black at the centre to full at OCEAN_DARK_RADIUS cells out.
    check("fully dark at the centre", at[0] == 0.0, at[0])
    check("halfway up at half the radius",
          abs(sl.ocean_dark_mask(10.0 + R / 2.0, 0.0, c) - 0.5) < 1e-9)
    check("the ramp is even", all(abs(at[i + 1] - at[i] - 0.2) < 1e-9 for i in range(5)),
          [round(v, 2) for v in at])
    check("untouched at the radius and beyond", at[5] == 1.0 and at[6] == 1.0)

    print("3. overlapping patches")
    two = [(0.0, 0.0), (0.8, 0.0)]
    vals = [sl.ocean_dark_mask(x / 4.0, 0.0, two) for x in range(-12, 16)]
    check("stay within 0..1", all(0.0 <= v <= 1.0 for v in vals), (min(vals), max(vals)))


def motion():
    print("2. the patches move and cross the rig")
    ext = (-14.0, -14.0, 5.0, 1.0)
    a = sl.ocean_dark_centres(0.0, ext, 4)
    b = sl.ocean_dark_centres(0.5, ext, 4)
    check("they move", all(math.dist(p, q) > 0.2 for p, q in zip(a, b)),
          [round(math.dist(p, q), 2) for p, q in zip(a, b)])
    xs = [[] for _ in range(4)]
    for i in range(400):
        for k, (x, _y) in enumerate(sl.ocean_dark_centres(i * 0.05, ext, 4)):
            xs[k].append(x)
    check("each crosses the rig side to side over a clock cycle",
          all(min(v) < -12 and max(v) > 3 for v in xs), [(round(min(v)), round(max(v))) for v in xs])
    check("they wrap every 20 with no jump",
          all(math.dist(p, q) < 1e-9 for p, q in zip(sl.ocean_dark_centres(0.0, ext, 4),
                                                     sl.ocean_dark_centres(20.0, ext, 4))))


def live():
    print("4-5. on a simulated rig")
    eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices("4x45,8x1", "drop")   # the 45-seg strips the thresholds were tuned on
    eng.scene_speeds["ocean"] = 3
    eng.scene_drifts["ocean"] = 0.0
    eng._update_staged_color(0, 80, 255)
    frames = {}
    orig = eng._set_slot

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        frames.setdefault(slot, []).append((time.monotonic(), max(r, g, b)))
        return orig(slot, r, g, b, on=on, force=force, raw=raw)

    eng._set_slot = spy
    try:
        eng.set_scene("ocean", instant=True, reason="test")
        time.sleep(1.0)
        frames.clear()
        time.sleep(8.0)
    finally:
        eng._set_slot = orig
    black = [s for s, fr in frames.items() if any(lvl == 0 for _t, lvl in fr)]
    check("some lights go fully black as a patch passes", len(black) >= 3, len(black))
    # The swell's own floor is ~45% of 255: anything under 40 is a patch.
    n = len(frames)
    dark_share = []
    t_all = sorted({round(t, 1) for fr in frames.values() for t, _l in fr})
    for tb in t_all[::5]:
        lv = [min((l for t, l in fr if round(t, 1) == tb), default=None) for fr in frames.values()]
        lv = [x for x in lv if x is not None]
        if lv:
            dark_share.append(sum(1 for x in lv if x < 40) / float(len(lv)))
    check("most of the stage is untouched at any moment",
          # 0.3 -> 0.4 on 2026-10-07: the approved 30-segment patches measure 0.29-0.33 here.
          dark_share and max(dark_share) < 0.4, "max dark share %.2f of %d lights"
          % (max(dark_share) if dark_share else -1, n))
    # 5. continuity down a strip: neighbours differ smoothly outside the core.
    strip = eng._dev_slot_list(sorted(eng._strip_indices)[1])
    worst = 0
    for i in range(min(len(frames.get(strip[0], [])), 200)):
        row = [frames[s][i][1] if s in frames and i < len(frames[s]) else None for s in strip]
        if None in row or 0 in row:
            continue
        worst = max(worst, max(abs(a - b) for a, b in zip(row, row[1:])))
    check("down a strip, neighbours never jump hard outside the dark core", worst < 170,
          "largest step %d/255" % worst)


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        shape()
        motion()
        live()
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
