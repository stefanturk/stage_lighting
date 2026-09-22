#!/usr/bin/env python3
"""Split's wipe crawls across a bulb and keeps its old pace across a strip segment.

2026-09-21: *"Split's animation goes over bulbs as fast as the segments. But instead id like
bulbs to go 10x slower than they currently do. Keep strips as is."* Asked which of three
readings was meant, the user chose the literal one: the wipe FRONT slows down while it is
crossing a bulb, rather than the bulb merely crossfading more gently underneath a front moving
at the old speed.

So the loop's position is now measured in WEIGHTED steps — a strip segment costs 1, a bulb
costs SPLIT_BULB_STEP_MULT — and this file pins both halves of the request from the outside:
the bulb is 10x slower, AND the segment is unchanged. The second half is the one worth having.
A "make bulbs slower" change that also slowed the strips would satisfy a one-sided test and
still be wrong, so the strip's dwell is pinned against beat_s computed independently here, not
against a number read back out of the new code.

Measurement: sl.bisect is swapped for a recording shim. That one call is how the loop turns
the weighted position into "which slot is the front on" (stage_lighting.py has exactly one
bisect call, and it is that one), so counting frames per returned index measures the dwell
directly instead of inferring it from painted colours.

    python3 hil/test_split_bulb_pace.py
"""
import bisect as _real_bisect
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import stage_lighting as sl                                        # noqa: E402
import test_split_sparkle_scope as harness                         # noqa: E402

FAILED = []
FPS = 40.0                      # the harness renders one frame per 1/40 s of its fake clock


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    clock = harness.Clock()
    eng, _painted = harness.engine(clock, frames=6000)

    seen = []                   # (frame, front slot index)

    def rec(cum, boundary):
        i = _real_bisect.bisect_right(cum, boundary)
        seen.append((eng._tls.stop.frames, min(max(i - 1, 0), len(cum) - 1)))
        return i

    real_time, real_bisect = sl.time, sl.bisect
    sl.time = clock
    sl.bisect = types.SimpleNamespace(bisect_right=rec)
    try:
        sl.SceneEngine._split_loop(eng, 255, 0, 0)
    finally:
        sl.time, sl.bisect = real_time, real_bisect

    kind = {s: ('strip' if d in harness.SEG_COUNTS else 'bulb')
            for s, (d, _seg) in enumerate(eng._slots)}

    print("the fixture really does mix bulbs and strips (guards every check below)")
    check("both kinds of slot are on the track",
          len(set(kind.values())) == 2,
          "%d bulb, %d strip" % (sum(1 for v in kind.values() if v == 'bulb'),
                                 sum(1 for v in kind.values() if v == 'strip')))
    check("the front moved over many slots", len({i for _f, i in seen}) > 20,
          "%d distinct front positions over %d frames" % (len({i for _f, i in seen}), len(seen)))

    # One VISIT is one contiguous run of frames on the same slot. Summing instead would just
    # measure how many times the ping-pong came back round, which is not what "slower" means.
    # The first and last run are dropped: the recording starts and ends mid-slot, so those two
    # are partial by construction.
    runs = []                   # (slot, frames)
    cur_i, cur_n = seen[0][1], 0
    for _f, i in seen:
        if i == cur_i:
            cur_n += 1
        else:
            runs.append((cur_i, cur_n))
            cur_i, cur_n = i, 1
    runs.append((cur_i, cur_n))
    runs = runs[1:-1]

    def median(vals):
        vals = sorted(vals)
        return vals[len(vals) // 2] if vals else 0.0

    bulb = median([n / FPS for i, n in runs if kind[i] == 'bulb'])
    strip = median([n / FPS for i, n in runs if kind[i] == 'strip'])

    # What one strip segment SHOULD cost: exactly one beat_s, the same as every slot cost
    # before this change. Computed here from the scene's own constants, not read off the loop.
    beat_s = (eng.tap.beat_seconds * sl.SceneEngine.SPEED_SPLIT[1]
              / sl.SceneEngine._speed_tier(eng, len(eng._slots)))

    print("the front's dwell per slot")
    check("a strip segment is unchanged — one beat_s, as before",
          abs(strip - beat_s) <= max(2.0 / FPS, beat_s * 0.15),
          "%.4f s measured vs %.4f s expected" % (strip, beat_s))
    check("a bulb takes SPLIT_BULB_STEP_MULT times as long",
          strip > 0 and abs(bulb / strip - 10.0) <= 1.0,
          "bulb %.4f s / strip %.4f s = %.2fx" % (bulb, strip, bulb / strip if strip else 0))

    print()
    if FAILED:
        print("FAILED: %s" % ", ".join(FAILED))
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
