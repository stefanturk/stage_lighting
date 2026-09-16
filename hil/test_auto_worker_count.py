#!/usr/bin/env python3
"""The rig sizes its own strip-worker pool from the saved light map.

Why this exists. The worker count used to be a literal in the service file (`--strip-workers 2`),
which meant it only stayed right for as long as the rig stayed the size it was when someone last
edited it. Ropes are being added — 30+ at the next connect — so it now reads the map:
one worker per STRIP_ZONES_PER_WORKER zones, clamped to [STRIP_WORKER_MIN, STRIP_WORKER_MAX].

What matters here is the CLAMP, not the arithmetic. Measured on the Pi 2026-09-16 against a
50-rope sim with recipes on: 1 worker collapses the wire to 18Hz, and 2, 4 and 6 all hold a flat
40Hz on both the wire and the scene loop. So the count is a floor, and the two ends of the clamp
are the whole safety property — under the floor the strips visibly stutter, and over the core
count more processes measured WORSE (w3 lost to w2 on the 4-core router, 2026-09-09).

The other property pinned here: this runs BEFORE discovery, so it must survive a map full of
lights that have never been scanned, and must never raise. A launcher that throws is a rig that
does not come up.

    python3 hil/test_auto_worker_count.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def _rig(n_ropes, segs=42, n_bulbs=0, sku="H619Z"):
    """A saved-settings dict shaped like the real one: map -> device id -> serial -> SKU."""
    ips, ids, skus = [], {}, {}
    for i in range(n_ropes + n_bulbs):
        ips.append("10.0.0.%d" % (i + 1))
        ids[str(i)] = "id%d" % i
        skus["id%d" % i] = sku if i < n_ropes else "H14A1"
    return {"light_map": ips, "device_id_map": ids, "id_skus": skus,
            "sku_segments": {sku: segs}}


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    print("the clamp holds at both ends")
    n, z = sl._auto_worker_count({})
    check("a rig that has never been mapped gets the floor",
          n == sl.STRIP_WORKER_MIN and z == 0,
          "0 zones -> %d worker(s); this is what the service asked for by hand" % n)
    n, z = sl._auto_worker_count(_rig(1))
    check("one rope still gets the floor, not one worker",
          n == sl.STRIP_WORKER_MIN, "%d zone(s) -> %d worker(s); 1 measured 18Hz" % (z, n))
    n, z = sl._auto_worker_count(_rig(400))
    check("an absurd rig is capped, not uncapped",
          n == sl.STRIP_WORKER_MAX,
          "%d zones -> %d worker(s); past the core count more processes are slower" % (z, n))
    check("...and the cap is under the bus ceiling",
          sl.STRIP_WORKER_MAX <= sl.STRIP_MAX_WORKERS,
          "cap %d, bus stats block holds %d" % (sl.STRIP_WORKER_MAX, sl.STRIP_MAX_WORKERS))

    print("between the ends it tracks zones, not devices")
    n12, z12 = sl._auto_worker_count(_rig(12))
    n50, z50 = sl._auto_worker_count(_rig(50))
    check("12 ropes of 42 is 504 zones", z12 == 504, "got %d" % z12)
    check("50 ropes of 42 is 2100 zones", z50 == 2100, "got %d" % z50)
    check("...and the bigger rig gets at least as many workers", n50 >= n12,
          "%d -> %d" % (n12, n50))
    # The same 2100 zones as one-segment bulbs must count the same: a send is a send, and the
    # per-worker cost this sizes against is per SEGMENT, not per device.
    _, z_bulbs = sl._auto_worker_count(_rig(0, n_bulbs=2100))
    check("2100 bulbs count like 2100 rope zones", z_bulbs == 2100, "got %d" % z_bulbs)

    print("it runs before discovery, so nothing may raise")
    unmapped = {"light_map": ["10.0.0.1", None, "10.0.0.3"]}
    n, z = sl._auto_worker_count(unmapped)
    check("a map with holes and no SKUs at all is fine", n == sl.STRIP_WORKER_MIN and z == 2,
          "unknown SKU counts as 1 zone, which can only UNDER-count -> the floor")
    bad = {"light_map": ["10.0.0.1"], "device_id_map": {"0": "x"},
           "id_skus": {"x": "H619Z"}, "sku_segments": {"H619Z": "banana"}}
    n, z = sl._auto_worker_count(bad)
    check("a corrupt sku_segments value degrades, not crashes", n == sl.STRIP_WORKER_MIN,
          "%d zone(s)" % z)
    huge = {"light_map": ["10.0.0.1"], "device_id_map": {"0": "x"},
            "id_skus": {"x": "H619Z"}, "sku_segments": {"H619Z": 99999}}
    _, z = sl._auto_worker_count(huge)
    check("a nonsense segment count is clamped to SEG_MAX", z == sl.SEG_MAX,
          "got %d, SEG_MAX %d" % (z, sl.SEG_MAX))

    print("it reads the dict it was handed, not whatever is on disk")
    # The reason _auto_worker_count does its own SKU lookup instead of calling device_segments():
    # that helper resolves against load_settings(), so on any box whose settings.json differs
    # from the argument (a test, a second install, a hypothetical map) it would answer about the
    # wrong rig — silently, and in the direction of too few workers.
    _, z_small = sl._auto_worker_count(_rig(10, segs=5))
    _, z_big = sl._auto_worker_count(_rig(10, segs=50))
    check("the passed sku_segments is what counts", (z_small, z_big) == (50, 500),
          "same map, different learned segment counts -> %d vs %d" % (z_small, z_big))

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
