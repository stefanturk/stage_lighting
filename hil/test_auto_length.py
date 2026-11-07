#!/usr/bin/env python3
"""Auto Scene's Scene length (2026-11-06): 1x / 2x / 4x / On Change.

The window between Auto Scene picks scales with the setting; On Change waits up to 4x but fires
early on a split-second silence or a lasting loudness shift, never inside 8 bars of the last
pick, and never on steady audio. No engine, no audio: SceneEngine's own methods on a bare object.

    PYTHONDONTWRITEBYTECODE=1 python3 hil/test_auto_length.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

SE = sl.SceneEngine
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class Tap:
    beat_seconds = 0.5


def rig(length):
    e = object.__new__(SE)
    e.auto_length = length
    e.tap = Tap()
    e._auto_e_t = None
    e._auto_e_short = e._auto_e_long = None
    e._auto_dev_bi = None
    e._auto_gap_seen = False
    e._auto_window_next_beat = 0
    e._beat_index = lambda beat_s: 0
    return e


def run(e, seconds, level, silent=0.0, t0=0.0, step=0.05):
    """Feed the detector for `seconds` (beats are 0.5 s); the time it first fires, or None."""
    t = t0
    while t < t0 + seconds:
        if e._auto_change_due(int(t / 0.5), t, level, silent, 0.5):
            return t
        t += step
    return None


def main():
    # window per setting
    for v, n in (("1", 64), ("2", 128), ("4", 256), ("change", 256)):
        e = rig(v)
        check("window for %s is %d beats" % (v, n), e._auto_window_beats() == n, e._auto_window_beats())
    e = rig("1")
    check("set_auto_length refuses nonsense", not e.set_auto_length("3") and e.auto_length == "1")
    check("...and takes 4", e.set_auto_length("4") and e._auto_window_next_beat == 256)

    # steady audio never fires
    e = rig("change")
    e._auto_window_next_beat = 256
    fired = run(e, 120.0, 0.4)
    check("On Change: steady loudness for 2 minutes does not fire", fired is None, fired)

    # a loudness step fires, after the hold, once the scene has had 8 bars
    e = rig("change")
    e._auto_window_next_beat = 256
    run(e, 60.0, 0.2)                       # 60 s = 120 beats of quiet verse
    t = run(e, 20.0, 0.5, t0=60.0)
    check("...a verse-to-chorus loudness jump fires", t is not None, t)
    check("...and only after about a bar of it", t is not None and t - 60.0 >= 1.5, t)
    again = run(e, 20.0, 0.5, t0=80.0)
    check("...then stays quiet on the same loud level (one change, one firing)", again is None, again)

    # a drop fires too
    e = rig("change")
    e._auto_window_next_beat = 256
    run(e, 60.0, 0.5)
    t = run(e, 20.0, 0.2, t0=60.0)
    check("...a drop to a quiet part fires", t is not None, t)

    # a short silence gap fires
    e = rig("change")
    e._auto_window_next_beat = 256
    run(e, 60.0, 0.4)
    run(e, 0.5, 0.0, silent=0.45, t0=60.0)
    t = run(e, 1.0, 0.4, silent=0.0, t0=60.5)
    check("...a half-second silence then sound again fires", t is not None, t)

    # nothing fires inside the first 8 bars (32 beats = 16 s)
    e = rig("change")
    e._auto_window_next_beat = 256
    run(e, 8.0, 0.2)
    t = run(e, 3.0, 0.8, t0=8.0)
    check("...never inside 8 bars of the last pick", t is None, t)

    # other lengths never fire early
    e = rig("2")
    e._auto_window_next_beat = 128
    run(e, 40.0, 0.2)
    t = run(e, 20.0, 0.9, silent=0.0, t0=40.0)
    check("2x never fires early", t is None, t)

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.exit(0 if not FAILED else 1)


if __name__ == "__main__":
    main()
