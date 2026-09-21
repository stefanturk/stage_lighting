#!/usr/bin/env python3
"""Ocean's colour must be continuous ALONG a strip. It wasn't, and this is the geometry that shows it.

Reported from the rig 2026-09-20: "Ocean has some harsh discontinuities where I expected it to be
really smooth ... Each strip has a few segments (even just one) at a totally different color. It
seems apparent on both 42 and 45 segment strips."

Root cause. Ocean's hue was driven by `ci / n_r` -- a slot's RANK within its row, off _rows_slots.
That reads like "how far across the stage am I" and on this rig it is not. All four strips sit in
interior columns, so _strip_arrow makes them VERTICAL, _strip_coords gives every segment its own y,
and _rows_slots' multi-row branch buckets by y: 89 pseudo-rows holding 1 to 5 slots each, not 4
rows. A segment's rank is therefore only its standing among whatever else shares that y -- and it
SHIFTS PARTWAY DOWN A STRIP each time a shorter neighbour runs out (the 12-segment strip ends, then
the 42s do). The hue jumped right there, mid-strip, by tens of degrees.

The fix samples the slot's real stage position instead (_field_u_map -> ocean_hue_at), which is
continuous by construction. The last check below is the important one: it proves this geometry
really does break the OLD formula, so a future refactor can't quietly make the test vacuous.

The map is the live rig's, read off the Pi's settings.json on 2026-09-20 (4 rows x 5 cols, strips
at light_map 2/16/17/18 = 45/12/42/42 segments). The slot table is built by the REAL _build_slots,
not a captured literal, so a layout change shows up here too.

Nothing here needs lights, a desk, or the router.

    python3 hil/test_ocean_continuity.py
"""
import inspect
import os
import sys
import threading
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

# The live rig, 2026-09-20. Strips: 2 = H618F (45 seg), 16 = H619Z (12), 17 = H61D3 (42),
# 18 = the bridged rope, H61D3 (42).
LIGHT_MAP = [None, None, '192.168.8.232', None, None, None, '192.168.8.211', '192.168.8.115',
             '192.168.8.151', None, '192.168.8.156', '192.168.8.172', '192.168.8.212',
             '192.168.8.146', '192.168.8.167', None, '192.168.8.101', '192.168.8.178',
             '192.168.68.60', None]
SEG_COUNTS = {2: 45, 16: 12, 17: 42, 18: 42}

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-60s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def rig_engine():
    """The real _build_slots over the real map — 157 slots, four vertical strips."""
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng.light_map = list(LIGHT_MAP)
    eng.row_layout = 4
    eng.grid_cols = 5
    eng.row_variant = 'audience'
    eng.virtual = types.SimpleNamespace(_lights=[None] * len(LIGHT_MAP))
    eng._strip_indices = set(SEG_COUNTS)
    eng._seg_counts = dict(SEG_COUNTS)
    eng._strip_dir = {i: 1 for i in SEG_COUNTS}
    eng._seg_placements = {}
    eng._per_segment_skus = set()
    eng._strip_buf = {}
    eng._strip_bus = None
    eng.real = False
    eng._strip_lock = threading.RLock()
    eng._map_gen = 0
    sl.SceneEngine._build_slots(eng)
    return eng


def hue_gap(a, b):
    """Distance between two hues in DEGREES, the short way round the wheel."""
    d = abs(a - b) % 1.0
    return min(d, 1.0 - d) * 360.0


def main():
    eng = rig_engine()
    strips = {d: eng._dev_slot_lists[d] for d in sorted(SEG_COUNTS)}

    print("the geometry really is the awkward one (guards every check below)")
    rows = sl.SceneEngine._rows_slots(eng)
    check("the rig has far more pseudo-rows than its 4 real rows", len(rows) > 40,
          "%d rows, lengths %d..%d" % (len(rows), min(map(len, rows)), max(map(len, rows))))
    check("and they are of unequal length — which is what shifts rank mid-strip",
          len(set(map(len, rows))) > 1, "%d distinct row lengths" % len(set(map(len, rows))))

    print("position is continuous along every strip")
    umap = sl.SceneEngine._field_u_map(eng)
    check("every slot has a position", len(umap) == len(eng._slots), "%d slots" % len(umap))
    check("positions stay inside 0..1", all(-1e-9 <= u <= 1 + 1e-9 for u in umap),
          "range %.3f..%.3f" % (min(umap), max(umap)))
    worst_du, worst_du_at = 0.0, None
    for dev, seq in strips.items():
        for a, b in zip(seq, seq[1:]):
            du = abs(umap[a] - umap[b])
            if du > worst_du:
                worst_du, worst_du_at = du, dev
    # One grid cell of travel is 1/max_d of the field; neighbouring segments are one cell apart.
    _mnx, _mny, _mxx, _mxy, max_d, _sx = sl.SceneEngine._field_extents(eng)
    check("neighbouring segments are exactly one cell apart", abs(worst_du - 1.0 / max_d) < 1e-9,
          "largest step %.5f on strip %s, one cell = %.5f" % (worst_du, worst_du_at, 1.0 / max_d))

    print("so the COLOUR is smooth along every strip — the reported bug")
    # Full drift is the worst case: the widest ripple span the scene can ask for.
    ripple = sl.ocean_ripple_span(1.0)
    # 6 deg is not a taste threshold, it is above the field's own ceiling with room to spare.
    # ocean_hue_ripple's steepest slope is 0.62*2pi*0.75 + 0.38*2pi*1.45 = 6.38 turns per unit u,
    # so the hue can move at most (OCEAN_HUE_SPREAD + ripple * 6.38) = 1.21 turns per unit u. One
    # cell is 1/max_d = 0.0109 of u, giving 4.7 deg between neighbours at absolute worst. The old
    # rank formula managed 66 deg (last check) because rank could jump several places at once.
    LIMIT = 6.0
    for base_h in (0.0, 0.33, 0.61):
        for hue_t in (0.0, 1.7, 5.25, 13.0):
            for dev, seq in strips.items():
                hues = [sl.ocean_hue_at(base_h, umap[s], ripple, hue_t) for s in seq]
                gaps = [hue_gap(a, b) for a, b in zip(hues, hues[1:])]
                worst = max(gaps)
                if worst > LIMIT:
                    check("strip %d smooth at base %.2f t %.2f" % (dev, base_h, hue_t), False,
                          "biggest neighbour jump %.1f deg at segment %d"
                          % (worst, gaps.index(worst) + 1))
                    break
            else:
                continue
            break
        else:
            continue
        break
    else:
        check("no two neighbouring segments differ by more than %.0f deg" % LIMIT, True,
              "checked 3 base colours x 4 clock times x 4 strips")

    print("the colour still travels along a strip — smooth must not mean flat")
    for dev, seq in strips.items():
        hues = [sl.ocean_hue_at(0.61, umap[s], ripple, 0.0) for s in seq]
        span = max(hue_gap(h, hues[0]) for h in hues)
        # The 12-segment strip is physically short, so it gets a proportionally smaller slice.
        want = 2.0 if len(seq) < 20 else 8.0
        check("strip %d spans real colour end to end" % dev, span >= want,
              "%.1f deg over %d segments" % (span, len(seq)))

    print("the drift slider responds evenly, not all at the top")
    # Two drift-scaled terms used to compound (spread 0.05+0.15*d TIMES a widening ripple), so the
    # bottom of the slider barely moved. One drift-driven term makes the response linear.
    spans = [sl.ocean_ripple_span(d / 10.0) for d in range(11)]
    steps = [b - a for a, b in zip(spans, spans[1:])]
    check("each notch of drift adds the same amount of travel",
          max(steps) - min(steps) < 1e-9, "step %.4f, spread of steps %.2e"
          % (steps[0], max(steps) - min(steps)))
    check("Ocean's hue tilt no longer scales with drift too",
          isinstance(sl.OCEAN_HUE_SPREAD, float), "fixed at %.3f" % sl.OCEAN_HUE_SPREAD)

    print("both render paths use it, and neither uses rank any more")
    src = inspect.getsource(sl.SceneEngine._set_scene_locked)
    check("the shared hue helper is called twice — one per render path",
          src.count("ocean_hue_at(") == 2, "found %d" % src.count("ocean_hue_at("))
    check("neither path builds its own hue from the ripple",
          src.count("ocean_hue_ripple(") == 0, "found %d call sites" % src.count("ocean_hue_ripple("))
    check("each path takes its positions from the shared field map",
          src.count("self._field_u_map()") == 2, "found %d" % src.count("self._field_u_map()"))

    print("and the OLD rank formula really did break on this exact rig")
    # Without this the tests above could pass on a geometry that never had the bug. This is the
    # pre-2026-09-20 expression, reproduced here only to prove the fixture is the hard case.
    old_hues = {}
    for ri, row in enumerate(rows):
        x = ri / max(len(rows) - 1, 1)
        n_r = max(len(row) - 1, 1)
        for ci, slot in enumerate(row):
            old_hues[slot] = (0.61 + (ci / n_r - 0.5) * 0.125
                              + ripple * sl.ocean_hue_ripple(x + 0.6 * ci / n_r, 0.0)) % 1.0
    old_worst = max(hue_gap(old_hues[a], old_hues[b])
                    for seq in strips.values() for a, b in zip(seq, seq[1:]))
    check("the old formula jumped hard between neighbouring segments", old_worst > 20.0,
          "worst neighbour jump was %.0f deg" % old_worst)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
