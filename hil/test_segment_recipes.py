#!/usr/bin/env python3
"""The recipe region of the strip bus (Lever B, step 1).

A recipe says what a segment SHOULD BE DOING rather than what colour it is this instant, so a
worker can evaluate its own 40Hz frames instead of waiting for the render loop to paint every
segment of every strip every frame.

This file pins the SHARED LAYOUT, which is the part that cannot be fixed later by testing: both
processes index the same bytes of the same mapping, so a skew between two builds does not raise
anything — it quietly paints the wrong strip the wrong colour.

    python3 hil/test_segment_recipes.py
"""
import ctypes
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import strip_worker as sw                                          # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    print("the layout may only ever grow at the end")
    names = [n for n, _c, _k in sw._LAYOUT]
    check("the pre-recipe fields keep their order",
          names[:7] == ["pulse", "ctl", "stats", "segn", "gen", "frame", "outg"],
          " ".join(names[:7]))
    check("recipes are appended after them",
          names[7:] == ["dmode", "dcol", "dpeak", "dtau", "dt0", "britbl", "brimeta", "rest",
                        "drest", "dgrad", "dfall", "dgmeta", "ptint"],
          " ".join(names[7:]))
    # An older worker computes `frame`'s offset by summing the table up to it. If anything were
    # inserted above, that sum would differ and the two processes would disagree about which
    # bytes are the frame.
    off, offs = 0, {}
    for n, c, k in sw._LAYOUT:
        offs[n] = off
        off += ctypes.sizeof(c) * k
    # `frame` is the one offset that must NEVER move: everything before it is fixed-size, so a
    # shift here means something was inserted above, which is the silent cross-build corruption
    # this file exists to catch.
    # 5528 -> 5592 on 2026-09-23: the air load test grew the per-worker stats block from 6 to 7
    # doubles (_STRIP_STAT_N, one cumulative air-TX counter), 8 workers x 8 bytes = 64. Deliberate,
    # and parent and workers are always restarted together by a deploy.
    check("frame still starts at byte 5592", offs["frame"] == 5592, str(offs["frame"]))
    # The two below DO move when STRIP_MAX_SEGS changes, because every per-segment array is that
    # many entries wide. They were 30104 and 38296 at STRIP_MAX_SEGS=64; raising it to 128 on
    # 2026-09-16 (a strip with more than 64 cells lit only its first stretch) slid them down by
    # exactly one extra frame-array's worth. Pinned as literals on purpose — deriving them from
    # the constant would make the check tautological, and the whole risk being guarded is a
    # PARENT AND WORKER BUILT AGAINST DIFFERENT CONSTANTS, which no self-consistent formula can
    # see. If you change STRIP_MAX_SEGS, these numbers change with it and every worker must be
    # restarted alongside the parent.
    check("outg still starts at byte 54744", offs["outg"] == 54744, str(offs["outg"]))
    check("recipes start after everything that predates them", offs["dmode"] == 71128,
          "%d — the end of the pre-recipe fields, i.e. appended exactly at that end" % offs["dmode"])

    print("t0 has the precision an absolute monotonic clock needs")
    t0type = dict((n, c) for n, c, _k in sw._LAYOUT)["dt0"]
    check("dt0 is a double", t0type is ctypes.c_double, t0type.__name__)
    # The concrete failure a c_float would cause: on a box up for a fortnight, monotonic is
    # ~1.2e6, and float32 carries ~7 significant digits.
    q = ctypes.c_float(1234567.0 + 0.02).value - ctypes.c_float(1234567.0).value
    check("...because float32 would quantise a 20ms step away", q == 0.0,
          "a 20ms advance at t=1.2e6 survives as %.4fs in float32" % q)

    # The 256KB budget came from the router, which had 118MB of RAM total and no headroom to
    # spare. The rig moved to a Raspberry Pi 4 in 2026-09, so the ceiling that matters now is
    # "still obviously small", not "fits beside everything else on a 118MB box". Raised with
    # STRIP_MAX_SEGS 64 -> 128, which took the bus from ~176KB to ~364KB. Kept as a budget at all
    # because this mapping is per-rig-process and grows with every appended per-segment array —
    # an unbounded one would be noticed only as memory pressure months later.
    print("the bus stays small enough for the Pi's tmpfs")
    check("under 512KB", sw.BUS_BYTES < 512 * 1024, "%.1f KB" % (sw.BUS_BYTES / 1024.0))

    path = os.path.join(tempfile.mkdtemp(), "bus")
    bus = sw.StripBus(path, create=True)
    try:
        slot = bus.attach("10.0.0.1", 15)

        print("a fresh segment carries no recipe")
        check("mode defaults to colour", not bus.has_desc(slot, 15),
              "un-described segments keep the pre-Lever-B behaviour")

        print("a written recipe reads back exactly")
        bus.write_desc(slot, 3, (200, 100, 50), t0=1234567.25, tau=0.5, peak=0.75)
        i = slot * sw.STRIP_MAX_SEGS + 2
        check("mode is SAW", bus.dmode[i] == sw.DESC_MODE_SAW)
        check("colour round-trips",
              tuple(bus.dcol[i * 3:i * 3 + 3]) == (200, 100, 50))
        check("t0 round-trips exactly", bus.dt0[i] == 1234567.25, repr(bus.dt0[i]))
        check("tau round-trips", abs(bus.dtau[i] - 0.5) < 1e-6)
        check("peak quantises to 1/255, finer than the 8-bit output",
              abs(bus.dpeak[i] / 255.0 - 0.75) < 1.0 / 255.0,
              "%d/255 = %.4f" % (bus.dpeak[i], bus.dpeak[i] / 255.0))
        check("has_desc sees it", bus.has_desc(slot, 15))

        print("only the segment written is described")
        check("its neighbours are untouched",
              bus.dmode[i - 1] == sw.DESC_MODE_COLOUR and bus.dmode[i + 1] == sw.DESC_MODE_COLOUR)

        print("clearing puts a segment back under the frame array")
        bus.clear_desc(slot, 3)
        check("mode is back to colour", bus.dmode[i] == sw.DESC_MODE_COLOUR)
        check("has_desc no longer sees it", not bus.has_desc(slot, 15))

        print("a scene switch can drop a whole strip's recipes at once")
        for seg in range(1, 16):
            bus.write_desc(slot, seg, (10, 20, 30), t0=1.0, tau=1.0)
        check("all 15 described", bus.has_desc(slot, 15))
        bus.clear_desc_slot(slot)
        check("clear_desc_slot drops them", not bus.has_desc(slot, 15))

        print("a detached slot cannot hand its recipes to whatever lands there next")
        # This is the same failure _bus_attach's force-repaint fixed for the frame bytes: slots
        # are recycled (_free is a queue, so reuse is delayed but certain), and whatever is left
        # behind becomes the next strip's starting state. detach() must scrub, because by the
        # time the slot is handed out again nothing remembers what used to be on it.
        for seg in range(1, 16):
            bus.write_desc(slot, seg, (10, 20, 30), t0=1.0, tau=1.0)
        check("described before detaching", bus.has_desc(slot, 15))
        bus.detach("10.0.0.1")
        check("detach scrubbed the freed slot", not bus.has_desc(slot, 15))
        check("the slot really was freed", slot in bus._free)
        slot2 = bus.attach("10.0.0.2", 15)
        check("a new strip starts undescribed", not bus.has_desc(slot2, 15),
              "slot %s" % slot2)

        print("mode is published last, so a reader never sees a half-written recipe")
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "strip_worker.py")).read()
        body = src[src.index("def write_desc"):src.index("def clear_desc")]
        check("dmode is the final assignment in write_desc",
              body.rindex("self.dmode[i]") > max(body.rindex("self.dt0[i]"),
                                                 body.rindex("self.dtau[i]"),
                                                 body.rindex("self.dpeak[i]"),
                                                 body.rindex("self.dcol[o + 2]")),
              "the two processes share these bytes with no lock")
    finally:
        bus.close()
        bus.unlink()

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
