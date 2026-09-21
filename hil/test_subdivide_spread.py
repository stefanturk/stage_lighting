#!/usr/bin/env python3
"""Subdivide: twice as many colour packets, spread over the WHOLE strip instead of one end.

Reported from the rig 2026-09-20: "double the AMOUNT of sploteches (packets of color). They are
sometimes all on the left side of the strip and not on the right."

Three separate causes, all measured on the live rig's real geometry (see test_ocean_continuity.py
for the same fixture and why it is the hard case):

1. The accent gate and the dim-phase brightness were both driven by _row_depth_weight() over the
   slot's row out of _rows_slots(). Those are 89 pseudo-rows of 1-5 slots, not 4 rows, so the
   weight's centre landed INSIDE a strip's own run: accents fell on segments 23-44 of the 45 and
   20-41 of the 42s -- a contiguous half -- and the 12-segment strip never got one at all. The dim
   phase swung 4.6x (0.55 -> 0.12) along a single strip, so its packets faded out toward one end.
   A fixture is the right unit for "outer vs middle" (the scene's own docstring says "the two
   outermost ROWS"), so the weight now comes from the DEVICE's grid row.
2. The tile is read cyclically and its runs alternate starting bright, so an ODD run count made
   the last run abut the first and merge. 50.7% of entries, merged runs up to 20 cells against an
   intended 3-10. The builder now always produces an even count.
3. The diagonal index was `ci + ri` -- rank plus pseudo-row -- which stalled (step 0) or jumped
   backwards (step -3) wherever a row changed length, replaying part of the pattern mid-strip.
   It is now the slot's real position.

Nothing here needs lights, a desk, or the router.

    python3 hil/test_subdivide_spread.py
"""
import inspect
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from test_ocean_continuity import SEG_COUNTS, rig_engine           # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def build_tile(src, seed):
    """Run the SHIPPING tile builder, lifted out of _subdivide_loop by source.

    Executing the real lines (rather than a copy) is the point: a future edit to the builder that
    reintroduces an odd run count fails here instead of silently passing.
    """
    lines = src.split("\n")
    start = next(i for i, l in enumerate(lines) if "SUBDIVIDE_PATTERN_LEN = 48" in l)
    end = next(i for i, l in enumerate(lines) if re.match(r"\s+L = len\(bright_arr\)", l))
    body = "\n".join(l[8:] for l in lines[start:end + 1])
    ns = {"random": random.Random(seed)}
    exec(compile(body, "<subdivide-tile>", "exec"), ns)            # noqa: S102
    return ns["bright_arr"], ns["SUBDIVIDE_PATTERN_LEN"], ns["SUBDIVIDE_EDGE_W"]


def runs_of(arr):
    """Run lengths around the cycle, merging the wrap if the ends match — which is what the
    hardware shows, since the tile is indexed `d % L`."""
    out, cur = [], 1
    for i in range(1, len(arr)):
        if arr[i] == arr[i - 1]:
            cur += 1
        else:
            out.append(cur)
            cur = 1
    out.append(cur)
    if len(out) > 1 and arr[0] == arr[-1]:
        out = [out[0] + out[-1]] + out[1:-1]
    return out


def main():
    src = inspect.getsource(sl.SceneEngine._subdivide_loop)
    eng = rig_engine()
    strips = {d: eng._dev_slot_lists[d] for d in sorted(SEG_COUNTS)}

    print("the tile: twice as many packets, and never a merged monster run")
    counts, longest, shortest, merged = [], 0, 99, 0
    for seed in range(4000):
        arr, LEN, EDGE_W = build_tile(src, seed)
        if len(arr) != LEN:
            check("tile is exactly the pattern length", False, "%d != %d" % (len(arr), LEN))
            break
        if arr[0] == arr[-1]:
            merged += 1
        rl = runs_of(arr)
        counts.append(len(rl))
        longest, shortest = max(longest, max(rl)), min(shortest, min(rl))
    else:
        mean = sum(counts) / len(counts)
        # The old builder drew from (3,4,5,6,7,8,9,10): 7.4 runs per tile before merging, 6.9
        # after (measured over 20000 tiles, 2026-09-20). n_runs of 12 or 14 averages 13, which is
        # 1.9x that -- the doubling that was asked for. 12.5 leaves room for the draw's variance
        # without admitting a builder that quietly went back to wide runs.
        check("about twice as many packets per tile", mean >= 12.5,
              "%.1f runs per tile vs 6.9 before = %.1fx" % (mean, mean / 6.9))
        check("the tile never wrap-merges", merged == 0,
              "%d of %d tiles merged, was 50.7%%" % (merged, len(counts)))
        check("no run is longer than 5 cells", longest <= 5,
              "longest %d, was up to 20" % longest)
        # SUBDIVIDE_EDGE_W blends one cell either side of a boundary, so a 2-cell run is all
        # blend and no core — it would not read as a packet at all.
        check("every run keeps a core the edge blend can't eat",
              shortest >= 2 * EDGE_W + 1, "shortest run %d, edge blend %d each side"
              % (shortest, EDGE_W))

    print("the accent gate reaches every strip, over its whole length")
    w = sl.SceneEngine._depth_weight_map(eng)
    check("one weight per slot", len(w) == len(eng._slots), "%d slots" % len(w))
    for dev, seq in strips.items():
        ws = set(round(w[s], 6) for s in seq)
        check("strip %d is one depth end to end" % dev, len(ws) == 1,
              "weight %s" % sorted(ws))
    lit = [d for d, seq in strips.items() if w[seq[0]] > 0.5]
    check("every strip can show accents, not just some", len(lit) == len(strips),
          "%d of %d strips above the w>0.5 gate, was 3 of 4 and only on half their length"
          % (len(lit), len(strips)))
    bulbs = [s for s, (dev, _seg) in enumerate(eng._slots) if dev not in SEG_COUNTS]
    check("the middle rows still read as the steady centre",
          bulbs and min(w[s] for s in bulbs) < 0.5,
          "lowest bulb weight %.2f" % min(w[s] for s in bulbs))

    print("the dim phase is now even along a strip instead of fading out toward one end")
    CENTER_DIM, EDGE_DIM = 0.55, 0.12
    for dev, seq in strips.items():
        fr = [CENTER_DIM + (EDGE_DIM - CENTER_DIM) * w[s] for s in seq]
        check("strip %d dim level is flat" % dev, max(fr) - min(fr) < 1e-9,
              "%.2f..%.2f, was 0.55..0.12 along a single strip" % (min(fr), max(fr)))

    print("the diagonal advances one cell per segment — no stalls, no backward jumps")
    min_x, min_y, _mx, _my, _md, _sx = sl.SceneEngine._field_extents(eng)
    diag = [(x - min_x) + (y - min_y) for (x, y) in eng._slot_xy]
    for dev, seq in strips.items():
        steps = set(diag[b] - diag[a] for a, b in zip(seq, seq[1:]))
        check("strip %d steps by exactly one" % dev, steps in ({1}, {-1}),
              "steps seen %s" % sorted(steps))

    print("the render loop actually reads those maps, not the row index")
    # Without this the checks above pass while _subdivide_loop quietly goes back to
    # _row_depth_weight(ri, ...) — caught by mutating exactly that, 2026-09-20.
    check("the depth weight is read per slot", "w = slot_weight[slot]" in src)
    check("the diagonal is read per slot", "d_now = slot_diag[slot] + step_i" in src)
    check("no row-indexed depth weight is left in the scene",
          "_row_depth_weight(" not in src)
    check("the maps are built once at entry, not per frame",
          src.count("self._depth_weight_map()") == 1 and src.count("self._field_extents()") == 1)

    print("and the OLD row-indexed versions really did break on this exact rig")
    # Guards the fixture: without this, the checks above could pass on geometry that never had
    # the bug. These are the pre-2026-09-20 expressions, reproduced only as evidence.
    rows = sl.SceneEngine._rows_slots(eng)
    slot_row = {s: (ri, ci) for ri, row in enumerate(rows) for ci, s in enumerate(row)}
    old_w = {s: sl.SceneEngine._row_depth_weight(eng, ri, len(rows))
             for s, (ri, _ci) in slot_row.items()}
    one_sided = []
    for dev, seq in strips.items():
        elig = [i for i, s in enumerate(seq) if old_w[s] > 0.5]
        if len(elig) != len(seq):
            one_sided.append((dev, len(elig), len(seq)))
    check("the old weight split every strip into an accent half and a dead half",
          len(one_sided) == len(strips),
          ", ".join("strip %d %d/%d" % t for t in one_sided))
    old_steps = set()
    for dev, seq in strips.items():
        for a, b in zip(seq, seq[1:]):
            old_steps.add((slot_row[b][0] + slot_row[b][1]) - (slot_row[a][0] + slot_row[a][1]))
    check("the old diagonal stalled or jumped backwards mid-strip",
          any(st != 1 and st != -1 for st in old_steps), "steps seen %s" % sorted(old_steps))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
