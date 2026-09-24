#!/usr/bin/env python3
"""Quick repeated taps on a strip send several comets down it at once.

Asked for 2026-09-23: "When I do a 'tap a light' either manually or with vox, it generates a
comet but if I do it again quickly, it deletes that comet and restarts one at the beginning.
Ideally id like each one to be able to handle 3+ comets in case there are short taps."

On a real simulated rig (roll pump and all):
  1. Three short taps make three comets, all travelling at once as separate bands.
  2. The first comet is not restarted by the later taps (it keeps its start time).
  3. They retire oldest first, and the strip only returns to the scene after the last one.
  4. A fifth tap with four still running drops the oldest (MAX_STRIP_COMETS).

    python3 hil/test_strip_comets.py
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
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _bands(eng, dev):
    """Runs of lit segments on the strip right now."""
    comets = eng._strip_roll.get(dev) or []
    n = len(eng._dev_slot_list(dev))
    now = time.monotonic()
    lit = [eng._roll_seg_boosted(comets, k, now) for k in range(n)]
    runs, prev = 0, False
    for x in lit:
        if x and not prev:
            runs += 1
        prev = x
    return runs


def tap(eng, dev, hold=0.09):
    eng.set_ui_highlight([dev])
    time.sleep(hold)
    eng.set_ui_highlight([])


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
        sl._engine_ref[0] = eng
        eng.sim_devices("1x45,4x1", "drop")
        eng.set_scene("off", instant=True, reason="test")
        time.sleep(0.5)
        dev = sorted(eng._strip_indices)[0]
        restored = []
        orig = eng._roll_restore
        eng._roll_restore = lambda d: (restored.append((time.monotonic(), d)), orig(d))[1]

        print("1-2. three short taps")
        tap(eng, dev)
        first_t0 = eng._strip_roll[dev][0]["t0"]
        time.sleep(0.12)
        tap(eng, dev)
        time.sleep(0.12)
        tap(eng, dev)
        comets = list(eng._strip_roll.get(dev) or [])
        check("three comets on the strip", len(comets) == 3, len(comets))
        check("the first was not restarted by the later taps",
              comets and comets[0]["t0"] == first_t0)
        time.sleep(0.25)
        b = _bands(eng, dev)
        check("they travel as three separate bands at once", b == 3, "%d bands" % b)

        print("3. retiring")
        seen = []
        t_end = time.monotonic() + 8
        while eng._strip_roll.get(dev) and time.monotonic() < t_end:
            ids = [c["t0"] for c in eng._strip_roll.get(dev) or []]
            if not seen or ids != seen[-1]:
                seen.append(ids)
            time.sleep(0.01)
        firsts = [s[0] for s in seen if s]
        check("the oldest retires first", firsts == sorted(firsts), len(seen))
        check("all three got to finish", len(seen) >= 3 and len(seen[-1]) == 1,
              [len(s) for s in seen])
        check("the strip went back to the scene once, after the last",
              len([d for _t, d in restored if d == dev]) == 1, restored)

        print("4. the cap")
        for _ in range(sl.SceneEngine.MAX_STRIP_COMETS + 1):
            tap(eng, dev, hold=0.03)
        n = len(eng._strip_roll.get(dev) or [])
        check("never more than MAX_STRIP_COMETS at once",
              n == sl.SceneEngine.MAX_STRIP_COMETS, n)
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
