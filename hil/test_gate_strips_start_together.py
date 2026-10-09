#!/usr/bin/env python3
"""Gate scenes start every strip at once.

Asked for 2026-10-08: "Checkers rolls out to all strips at once (what I want). Other scenes like
Ocean, Aurora, Subdivide, Mirror, Rainbow, Split all seem to wait for the innermost strips to
light ... Bulbs may be treated as a line (wait for the center ones to bloom before the outer ones
do), but strips should all start their animation at the same time."

On a simulated rig with four bulbs and four strips (45/42/42/12), the Ocean entry gate:
  1. reveals the first segment of EVERY strip at t0;
  2. wipes each strip down its own line, in order, over the Checkers wipe length;
  3. still blooms the bulbs centre-out.

    python3 hil/test_gate_strips_start_together.py
"""
import math
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        eng = sl.SceneEngine(sl.VirtualDriver(8), None, sl.TapTempo())
        sl._engine_ref[0] = eng
        eng.sim_devices("4x1,1x45,2x42,1x12", "drop")
        eng._gate_strips_flag = True
        gate = eng._build_entry_gate("bloom")
        rv = gate["reveal"]
        t0 = min(rv.values())
        strips = sorted(eng._strip_indices)
        bulbs = [d for d in range(len(eng.light_map)) if d not in eng._strip_indices]

        print("1. every strip starts at t0")
        firsts = [min(rv[s] for s in eng._dev_slot_list(d)) - t0 for d in strips]
        check("first segment of each strip at t0", all(f < 0.001 for f in firsts),
              ["%.2f" % f for f in firsts])

        print("2. each strip wipes down its own line")
        wipe = eng._entry_strip_wipe_s(eng.tap.beat_seconds)
        ok = True
        for d in strips:
            ts = [rv[s] - t0 for s in eng._dev_slot_list(d)]
            mono = ts == sorted(ts) or ts == sorted(ts, reverse=True)
            ok = ok and mono and abs(max(ts) - wipe * (len(ts) - 1) / len(ts)) < 0.01
        check("monotone along the strip, over the Checkers wipe", ok, "wipe %.2fs" % wipe)
        check("the gate lasts until the wipe is done", gate["until"] - t0 >= wipe - 0.001)

        print("3. bulbs still bloom centre-out")
        bslots = [s for d in bulbs for s in eng._dev_slot_list(d)]
        pts = [eng._cell_slot(s) for s in bslots]
        cx = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2.0
        cy = (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2.0
        by_t = sorted(bslots, key=lambda s: rv[s])
        d = [math.hypot(eng._cell_slot(s)[0] - cx, eng._cell_slot(s)[1] - cy) for s in by_t]
        check("bulbs revealed nearest-first", d == sorted(d) and len(set(rv[s] for s in bslots)) > 1,
              ["%.1f" % x for x in d])
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)


if __name__ == "__main__":
    main()
