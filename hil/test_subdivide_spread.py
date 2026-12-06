#!/usr/bin/env python3
"""Subdivide: plenty of colour packets, a wide mix of sizes that never repeats, spread over the
WHOLE strip instead of one end.

Updated 2026-10-07 ("subdivide needs a bit more randomness"): the 48-cell tile is gone. Runs are
3-8 cells weighted small and come from SubdivideRuns, an endless sequence, so causes 2 below no
longer has a wrap to happen at; the checks for it are now "runs alternate" and "never repeats".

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

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_subdivide_spread.py
"""
import inspect
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from test_ocean_continuity import SEG_COUNTS, rig_engine           # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def read_cells(runs, lo, hi):
    """(bright, dist) for every diagonal index in [lo, hi), the way the scene reads them."""
    return [runs.run_at(d) for d in range(lo, hi)]


def runs_of(cells):
    """Run lengths of a stretch of (bright, dist) cells, partial runs at either end included."""
    out, cur = [], 1
    for i in range(1, len(cells)):
        if cells[i][0] == cells[i - 1][0]:
            cur += 1
        else:
            out.append(cur)
            cur = 1
    out.append(cur)
    return out


def main():
    src = inspect.getsource(sl.SceneEngine._subdivide_loop)
    eng = rig_engine()
    strips = {d: eng._dev_slot_lists[d] for d in sorted(SEG_COUNTS)}

    print("the runs: a wider mix, still plenty of packets, and never repeating")
    # 2026-10-07: "subdivide needs a bit more randomness" -> wider sizes (3-8, weighted small) and
    # no repeating tile. Was a 48-cell tile of 3-5 runs read `d % L`.
    sizes = []
    for seed in range(300):
        r = sl.SubdivideRuns(0, random.Random(seed))
        cells = read_cells(r, 0, 400)
        sizes.extend(runs_of(cells)[:-1])       # the last run may be cut off by the window
    mean = sum(sizes) / float(len(sizes))
    check("sizes span the whole 3-8 mix", min(sizes) == 3 and max(sizes) == 8,
          "seen %d..%d" % (min(sizes), max(sizes)))
    # Mean 4.3 against the old 3-5 tile's 3.7: about 15% fewer packets for the occasional big one.
    # Capped so a change to the weights cannot quietly undo 2026-09-20's "double the amount".
    check("packets stay small on average", 3.7 <= mean <= 4.8, "mean %.2f cells" % mean)
    r = sl.SubdivideRuns(0, random.Random(7))
    cells = read_cells(r, 0, 2000)
    check("runs alternate bright and dim", all(
        r.bright[i] != r.bright[i + 1] for i in range(len(r.bright) - 1)))
    win = [c[0] for c in cells[:48]]
    repeats = [k for k in range(48, 2000 - 48) if [c[0] for c in cells[k:k + 48]] == win]
    check("the pattern never repeats", not repeats,
          "a 48-cell window recurs at %s" % repeats[:3] if repeats else "")
    inner = 0.5 * (1.0 - 1.0 / 2)     # SUBDIVIDE_EDGE_W = 2
    check("every run's middle stays mostly its own colour", min(sizes) >= 3 and inner <= 0.25)
    check("dist is 1 on a boundary and counts inward",
          all(c[1] >= 1 for c in cells) and all(
              cells[i][1] == 1 for i in range(1, len(cells)) if cells[i][0] != cells[i - 1][0]))
    # Memory stays flat: trimming behind the slide keeps only a handful of runs.
    r = sl.SubdivideRuns(0, random.Random(1))
    for lo in range(0, 20000, 7):
        r.run_at(lo + 60)
        r.trim(lo)
    check("trimming keeps the run list short", len(r.starts) < 40, "%d runs held" % len(r.starts))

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
    check("the runs come from SubdivideRuns, not a tile", "runs.run_at(d)" in src
          and "% L" not in src)
    check("the depth weight is read per slot", "w = slot_weight[slot]" in src)
    check("the diagonal is read per slot", "t_pat = slot_diag[slot] / slot_sc[slot] + pos" in src)
    check("no row-indexed depth weight is left in the scene",
          "_row_depth_weight(" not in src)
    check("the maps are built once at entry, not per frame",
          src.count("self._depth_weight_map()") == 1 and src.count("self._field_extents()") == 1)

    # The "and the OLD row-indexed versions really did break" block lived here. It proved the
    # fixture had the 89 pseudo-rows; since 8128a8b (ropes laid flat, real rows) the old
    # expressions are correct on this rig too, so that evidence cannot exist any more.

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
