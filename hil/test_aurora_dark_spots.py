#!/usr/bin/env python3
"""Aurora's dark spots at low Color Drift.

Asked for 2026-10-07: "Aurora at low color drift is basically a solid color. Need to do dark spots
like we do for subdivide with low color drift." Chosen: strong at Drift 0, fading out with the knob,
gone by about halfway.

On a simulated rig shaped like the live one (45/42/42/12 segments):
  1. Drift 0: some segments go properly dark, but only a minority of the stage at once.
  2. Drift 0.6: nothing goes dark (the spots have faded out entirely).
  3. Down a strip the darkness is a patch, not salt-and-pepper: neighbours never jump hard.

    python3 hil/test_aurora_dark_spots.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def capture(eng, drift, secs):
    eng.scene_drifts["aurora"] = drift      # set_scene loads the drift from here
    eng.drift_amount = drift
    frames = {}
    orig = eng._set_slot

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        frames.setdefault(slot, []).append(max(r, g, b))
        return orig(slot, r, g, b, on=on, force=force, raw=raw)

    eng._set_slot = spy
    try:
        eng.set_scene("aurora", instant=True, reason="test")
        time.sleep(1.0)
        frames.clear()
        time.sleep(secs)
    finally:
        eng._set_slot = orig
    return frames


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        eng = sl.SceneEngine(sl.VirtualDriver(4), None, sl.TapTempo())
        sl._engine_ref[0] = eng
        eng.sim_devices("1x45,2x42,1x12", "drop")
        eng.scene_speeds["aurora"] = 3
        eng._update_staged_color(0, 80, 255)

        print("1. Drift 0: dark spots, a minority at a time")
        fr = capture(eng, 0.0, 8.0)
        top = max(max(v) for v in fr.values())
        dark = [s for s, v in fr.items() if min(v) < 0.3 * top]
        check("some segments go dark", len(dark) >= 10, "%d of %d" % (len(dark), len(fr)))
        n = min(len(v) for v in fr.values())
        shares = [sum(1 for v in fr.values() if v[i] < 0.3 * top) / float(len(fr))
                  for i in range(0, n, 5)]
        mean = sum(shares) / len(shares)
        check("about a third of the stage is dark on average", 0.12 <= mean <= 0.5,
              "mean dark share %.2f (max %.2f)" % (mean, max(shares)))

        print("3. a patch, not speckle")
        worst = 0
        for dev in sorted(eng._strip_indices):
            seq = eng._dev_slot_list(dev)
            for i in range(0, n, 3):
                row = [fr[s][i] for s in seq if s in fr]
                worst = max(worst, max(abs(a - b) for a, b in zip(row, row[1:])))
        check("neighbours never jump hard", worst < 0.45 * top, "largest step %d of %d" % (worst, top))

        print("2. Drift 0.6: the spots are gone")
        fr = capture(eng, 0.6, 4.0)
        top = max(max(v) for v in fr.values())
        low = min(min(v) for v in fr.values())
        check("nothing dips below ~80%", low >= 0.75 * top, "lowest %d of %d" % (low, top))
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
