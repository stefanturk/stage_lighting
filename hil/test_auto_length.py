#!/usr/bin/env python3
"""Auto Scene's Scene length: 16 / 32 / 64 bars (1x / 2x / 4x). Bare SceneEngine object.

    PYTHONDONTWRITEBYTECODE=1 python3 hil/test_auto_length.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

SE = sl.SceneEngine
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-50s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class Tap:
    beat_seconds = 0.5


def rig(length):
    e = object.__new__(SE)
    e.auto_length = length
    e.tap = Tap()
    e._auto_window_next_beat = 0
    e._beat_index = lambda beat_s: 0
    return e


def main():
    for v, n in (("1", 64), ("2", 128), ("4", 256)):
        e = rig(v)
        check("window for %sx is %d beats" % (v, n), e._auto_window_beats() == n, e._auto_window_beats())
    e = rig("1")
    check("refuses nonsense (3, change)", not e.set_auto_length("3") and not e.set_auto_length("change")
          and e.auto_length == "1")
    check("takes 4 and restarts the window", e.set_auto_length("4") and e._auto_window_next_beat == 256)
    print("FAILED: %s" % FAILED if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
