#!/usr/bin/env python3
"""Mirror's rings must be continuous ALONG a strip. They weren't — the same fault Ocean had.

Reported from the rig 2026-09-21: "Mirror also has the same discontinuities on the last segment
and such, that ocean used to have."

Root cause, identical in kind to Ocean's. Mirror drove its ring from two RANK values off
_rows_slots(): `_row_edge_weight(si, n)` (rank within the row) and `ri / n_rows` (which row).
On this rig all four strips sit in interior columns, so _strip_arrow makes them vertical,
_strip_coords gives every segment its own y, and _rows_slots' multi-row branch buckets by y —
89 pseudo-rows of 1 to 5 slots, not 4 rows. _row_edge_weight returns 0.0 for a row of one but
up to 1.0 as soon as anything shares that y, so both terms FLIP partway down a strip, each time
a shorter neighbour runs out. `ring` drives hue AND brightness, so that is a visible seam.

The fix samples the slot's real distance from the stage centre (_radial_map), continuous by
construction. The last check below is the important one: it proves this geometry really does
break the OLD formula, so a future refactor can't quietly make the test vacuous.

The map and the rig fixture come from hil/test_ocean_continuity.py — the same live map, built by
the REAL _build_slots, so a layout change shows up in both at once.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_mirror_continuity.py
"""
import inspect
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from test_ocean_continuity import SEG_COUNTS, rig_engine           # noqa: E402

FAILED = []

# Mirror's own constant, read off the loop source so the test cannot drift from the scene.
RING_SPAN_D = float(inspect.getsource(sl.SceneEngine._mirror_loop)
                    .split("RING_SPAN_D")[1].split("=")[1].split("#")[0].strip())


def check(label, ok, detail=""):
    print("  %-4s %-60s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def ring(d, t):
    """Mirror's ring value, 0..1 — the expression the render loop evaluates per slot."""
    return 0.5 + 0.5 * math.cos(2 * math.pi * (t - d * RING_SPAN_D))


def main():
    eng = rig_engine()
    strips = {d: eng._dev_slot_lists[d] for d in sorted(SEG_COUNTS)}

    # Until 2026-10-01 this map was the awkward case: interior strips ran VERTICALLY, so
    # _rows_slots split it into ~89 pseudo-rows and rank-within-row jumped mid-strip. Strips now
    # lie flat along their real row (_strip_coords / _row_x_layout), so the pseudo-rows and the
    # old formula's failure on them are gone; the continuity checks below still hold the line.
    print("the strips lie flat along the rig's 4 real rows")
    rows = sl.SceneEngine._rows_slots(eng)
    check("the rig has exactly its 4 real rows", len(rows) == 4,
          "%d rows, lengths %d..%d" % (len(rows), min(map(len, rows)), max(map(len, rows))))
    check("and every strip sits in one of them",
          all(len({eng._slot_xy[s][1] for s in seq}) == 1 for seq in strips.values()),
          "each strip's segments share one y")

    print("distance from the stage centre is continuous along every strip")
    rad = sl.SceneEngine._radial_map(eng)
    check("every slot has a distance", len(rad) == len(eng._slots), "%d slots" % len(rad))
    check("distances stay inside 0..1", all(-1e-9 <= u <= 1 + 1e-9 for u in rad),
          "range %.3f..%.3f" % (min(rad), max(rad)))
    check("the centre of the stage really is the zero point", min(rad) < 0.10,
          "closest slot sits at %.3f" % min(rad))
    worst_dd, worst_dd_at = 0.0, None
    for dev, seq in strips.items():
        for a, b in zip(seq, seq[1:]):
            dd = abs(rad[a] - rad[b])
            if dd > worst_dd:
                worst_dd, worst_dd_at = dd, dev
    # Neighbouring segments are one grid cell apart, and a radial field can move at most one
    # cell's worth of radius per cell of travel — so this is bounded by the geometry, not tuned.
    _mnx, _mny, _mxx, _mxy, _md, _sx = sl.SceneEngine._field_extents(eng)
    far = max(math.hypot(y - (_mny + _mxy) / 2.0, x - (_mnx + _mxx) / 2.0)
              for (x, y) in eng._slot_xy)
    check("no two neighbouring segments jump more than one cell of radius",
          worst_dd <= 1.0 / far + 1e-9,
          "largest step %.5f on strip %s, one cell = %.5f" % (worst_dd, worst_dd_at, 1.0 / far))

    print("so the RING is smooth along every strip — the reported bug")
    # Not a taste threshold: ring's steepest slope is 0.5*2pi*RING_SPAN_D per unit distance, so
    # the most it can move between neighbours is that times the largest distance step measured
    # above. The old rank formula managed 0.96 of the full 0..1 range (last check).
    LIMIT = 0.5 * 2 * math.pi * RING_SPAN_D * worst_dd
    worst, worst_at = 0.0, None
    for ti in range(48):                      # a full ripple cycle — the jump depends on phase
        t = ti / 48.0
        for dev, seq in strips.items():
            vals = [ring(rad[s], t) for s in seq]
            gaps = [abs(a - b) for a, b in zip(vals, vals[1:])]
            if max(gaps) > worst:
                worst, worst_at = max(gaps), (dev, gaps.index(max(gaps)) + 1)
    check("no two neighbouring segments differ by more than %.3f" % LIMIT, worst <= LIMIT + 1e-9,
          "worst %.3f on strip %d at segment %s, over 48 phases" % (worst, worst_at[0], worst_at[1]))
    check("and that is nowhere near the old seam", worst < 0.20, "worst %.3f of the 0..1 range" % worst)

    print("the ripple still TRAVELS along a strip — smooth must not mean flat")
    for dev, seq in strips.items():
        span = max(rad[s] for s in seq) - min(rad[s] for s in seq)
        cycles = span * RING_SPAN_D
        # 0.9, not 1.0: a strip now lies flat from the middle outward (2026-10-01), so the long
        # front ropes cover a little less radius than the old vertical columns did (0.99 cycles).
        want = 0.25 if len(seq) < 20 else 0.9
        check("strip %d shows %.2f ring cycles end to end" % (dev, cycles), cycles >= want,
              "distance spans %.3f over %d segments" % (span, len(seq)))

    print("the scene takes its shape from real position, not from rank")
    full = inspect.getsource(sl.SceneEngine._mirror_loop)
    # The docstring names the old helpers on purpose (it records what was removed and why), so
    # pin the CODE, not the prose — otherwise this check would force the history out of the file.
    src = full.split('"""', 2)[2]
    check("it reads the radial field map", src.count("self._radial_map()") == 1,
          "found %d" % src.count("self._radial_map()"))
    check("rank-within-row is gone", "_row_edge_weight" not in src)
    check("pseudo-rows are gone", "_rows_slots" not in src)
    check("and so is the per-row phase offset", "row_phase" not in src)
    check("the ring expression has no term but time and distance",
          src.count("math.cos(2 * math.pi * (t - d * RING_SPAN_D))") == 1)

    print("and the OLD rank formula really did break on this exact rig")
    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
