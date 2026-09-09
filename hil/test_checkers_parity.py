#!/usr/bin/env python3
"""Checkers must alternate along every strip, whatever else shares the strip's rows.

The bug this exists for (2026-09-08, user: "the 15th segment is the same as the 14th"): the
checkerboard took a slot's parity from its INDEX WITHIN ITS ROW. That reads like a stage column
and is not one. _rows_slots buckets slots by y, so a VERTICAL strip puts its 15 segments into 15
different rows, one per row, and a slot's index within a row is only its rank among whatever else
happens to share that y. On this rig four of the 32 y-buckets hold 4 slots instead of 2 (the rows
the bulbs sit in), and every index after a bulb shifts by one — so the alternation broke at that
boundary, on all four strips at once. It stayed hidden until the rig grew and was remapped.

The geometry below is not invented: it is the live rig's real slot table, produced by the real
_build_slots from its settings.json (4x4 grid, four vertical 15-segment strips at cells (1,0),
(2,0), (1,3), (2,3), plus ten bulbs). An earlier version of this test used plausible-looking
made-up coordinates and PASSED against the unfixed code — the bug needs this specific row
membership to show up, which is precisely why the last check below is here.

    python3 hil/test_checkers_parity.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

# Captured from the live rig, 2026-09-08. Slot index -> (x, y) on the stage grid.
SLOT_XY = [(0, 0), (1, 0), (1, -1), (1, -2), (1, -3), (1, -4), (1, -5), (1, -6), (1, -7), (1, -8), (1, -9), (1, -10), (1, -11), (1, -12), (1, -13), (1, -14), (2, 0), (2, -1), (2, -2), (2, -3), (2, -4), (2, -5), (2, -6), (2, -7), (2, -8), (2, -9), (2, -10), (2, -11), (2, -12), (2, -13), (2, -14), (3, 0), (0, 1), (1, 1), (2, 1), (3, 1), (0, 2), (1, 2), (2, 2), (3, 2), (0, 3), (1, 3), (1, 4), (1, 5), (1, 6), (1, 7), (1, 8), (1, 9), (1, 10), (1, 11), (1, 12), (1, 13), (1, 14), (1, 15), (1, 16), (1, 17), (2, 3), (2, 4), (2, 5), (2, 6), (2, 7), (2, 8), (2, 9), (2, 10), (2, 11), (2, 12), (2, 13), (2, 14), (2, 15), (2, 16), (2, 17), (3, 3)]

STRIP_SLOTS = {1: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], 2: [16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30], 13: [41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55], 14: [56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69, 70]}

def _engine(slot_xy):
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng._slot_xy = list(slot_xy)
    eng._slots = [(i, 0) for i in range(len(slot_xy))]
    eng._strip_indices = set()
    eng.light_map = []
    return eng


def _rows_by_y(slot_xy):
    """What _rows_slots() produces for a multi-row rig: bucket by y, order each row by x."""
    buckets = {}
    for s, (x, y) in enumerate(slot_xy):
        buckets.setdefault(y, []).append((x, s))
    return [[s for _, s in sorted(buckets[y])] for y in sorted(buckets)]


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-50s %s" % ("ok" if ok else "FAIL", name, detail))

    slot_xy = SLOT_XY
    strips = STRIP_SLOTS
    strip_members = {s for v in strips.values() for s in v}
    bulb_slots = [s for s in range(len(slot_xy)) if s not in strip_members]

    eng = _engine(slot_xy)
    rows = _rows_by_y(slot_xy)
    group_a, group_b = sl.SceneEngine._checker_groups(eng, rows)
    ga = set(group_a)

    print("coverage")
    check("every slot lands in exactly one group",
          len(group_a) + len(group_b) == len(slot_xy)
          and not (ga & set(group_b)), "%d slots" % len(slot_xy))

    print("alternation along each strip — the reported bug")
    for dev in sorted(strips):
        seq = [1 if s in ga else 0 for s in strips[dev]]
        dups = [i for i in range(1, len(seq)) if seq[i] == seq[i - 1]]
        check("strip %d alternates for all 15 segments" % dev, not dups,
              "".join(str(v) for v in seq) + ("  dup at %r" % dups if dups else ""))

    print("it is a real checkerboard, not just stripes")
    # Strips 1 and 2 sit in adjacent columns (x=1, x=2) covering the same y range, as do 13/14.
    # Adjacent columns must be in counter-phase or the stage reads as vertical bars.
    neighbours_ok = True
    for a, b in ((1, 2), (13, 14)):
        for sa, sb in zip(strips[a], strips[b]):
            if slot_xy[sa][1] == slot_xy[sb][1] and (sa in ga) == (sb in ga):
                neighbours_ok = False
    check("adjacent strip columns are counter-phase", neighbours_ok)

    print("bulbs follow the same field as the strips")
    bulb_ok = all(((x + y) % 2 == 0) == (s in ga)
                  for s, (x, y) in ((s, slot_xy[s]) for s in bulb_slots))
    check("a bulb's group matches its stage coordinate", bulb_ok)

    print("the old rule really did fail here (guards against a no-op 'fix')")
    old_a = set()
    for ri, row in enumerate(rows):
        for ci, slot in enumerate(row):
            if (ri + ci) % 2 == 0:
                old_a.add(slot)
    old_dups = {dev: [i for i in range(1, len(strips[dev]))
                      if (strips[dev][i] in old_a) == (strips[dev][i - 1] in old_a)]
                for dev in sorted(strips)}
    check("index-within-row parity duplicates on EVERY strip",
          all(old_dups.values()), "dups per strip: %r" % old_dups)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
