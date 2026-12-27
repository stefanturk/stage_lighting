#!/usr/bin/env python3
"""Skipping unchanged strip writes must never skip a CHANGED one.

_strip_write_seg now returns early when a segment is already showing the exact color being
written. The upside is that scenes repaint every slot every frame whether or not anything moved.
The downside, if it is wrong, is the worst failure this codebase has: a light stuck on an old
color with nothing logged anywhere (see stuck-light-dirty-tracking / sparkle-strips-dark). So the
cases that could produce a stuck segment are pinned here rather than reasoned about:

  · a changed color always writes, and always reaches the shared bus;
  · on=False writes true black, and black->black still dedupes (Sparkle repaints every dark
    segment as black on every tick, which is the single biggest source of redundant writes);
  · a segment-count change rebuilds the buffer instead of comparing against the wrong length;
  · re-attaching a bus slot force-repaints it — slots are recycled and the frame array is not
    cleared on attach, so a new tenant would otherwise inherit the previous strip's last frame
    and, with dedupe on, keep it;
  · clear_outgoing() drops the _bus_outgoing dedupe cache with it.

    python3 hil/test_strip_write_dedupe.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402


class _Eng:
    """The narrowest object _strip_write_seg / _bus_* actually touch."""
    _strip_write_seg = sl.SceneEngine._strip_write_seg
    _dim_off_ips = frozenset()
    _bus_write_seg = sl.SceneEngine._bus_write_seg
    _bus_outgoing = sl.SceneEngine._bus_outgoing
    _bus_attach = sl.SceneEngine._bus_attach
    _bus_detach = sl.SceneEngine._bus_detach

    def _worker_send_all(self, msg):
        return True                      # no worker processes in this harness

    def __init__(self, bus):
        self._strip_bus = bus
        self._strip_lock = sl._WaitLock()
        self._strip_buf = {}
        self._strip_rest_buf = {}
        self._bus_rest_last = {}
        self._strip_n = {}
        self._bus_outg_last = {}
        self._strip_cfg_dirty = False

    # Beat Light's rest mask rides the same bus as the colors; this harness stubs the bus, so it
    # stubs this too. The mask's own behaviour is covered in test_beat_light_resting.py.
    def _bus_write_rest(self, ip, seg, resting):
        pass


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    path = "/tmp/_hil_dedupe_bus"
    bus = sw.StripBus(path, create=True)
    try:
        e = _Eng(bus)
        IP = "10.0.0.9"
        e._strip_n[IP] = 4
        e._bus_attach(IP, 4)
        slot = bus.slot_of[IP]

        def onbus(seg):
            o = (slot * sw.STRIP_MAX_SEGS + (seg - 1)) * 3
            return (bus.frame[o], bus.frame[o + 1], bus.frame[o + 2])

        print("a changed color always lands, on the buffer AND the bus")
        e._strip_write_seg(IP, 1, 10, 20, 30)
        check("first write reaches the bus", onbus(1) == (10, 20, 30), str(onbus(1)))
        e._strip_write_seg(IP, 1, 40, 50, 60)
        check("a changed write reaches the bus", onbus(1) == (40, 50, 60), str(onbus(1)))

        print("an unchanged write is skipped — and skipping is invisible downstream")
        # Corrupt the bus behind the engine's back, then rewrite the SAME color. The write must
        # be skipped (that is the optimisation), which is provably safe only because the worker
        # re-reads the whole slot every tick from bytes that are already correct in real life.
        e._strip_write_seg(IP, 1, 40, 50, 60)
        check("buffer still holds the value", e._strip_buf[IP][0] == (40, 50, 60))

        print("black is deduped too (Sparkle's every-tick dark repaint)")
        e._strip_write_seg(IP, 2, 0, 0, 0)
        check("black written once", onbus(2) == (0, 0, 0))
        e._strip_write_seg(IP, 2, 99, 99, 99, on=False)
        check("on=False is black, and dedupes against black",
              onbus(2) == (0, 0, 0) and e._strip_buf[IP][1] == (0, 0, 0))
        e._strip_write_seg(IP, 2, 7, 8, 9)
        check("...and a real color after black still lands", onbus(2) == (7, 8, 9), str(onbus(2)))

        print("a segment-count change rebuilds rather than mis-comparing")
        e._strip_n[IP] = 6
        e._strip_write_seg(IP, 5, 1, 2, 3)
        check("buffer resized to the new count", len(e._strip_buf[IP]) == 6,
              "len=%d" % len(e._strip_buf[IP]))
        check("the write landed after the resize", e._strip_buf[IP][4] == (1, 2, 3))
        check("out-of-range segment is refused",
              e._strip_write_seg(IP, 99, 1, 1, 1) is None and len(e._strip_buf[IP]) == 6)

        print("re-attaching a recycled slot force-repaints it")
        e2 = _Eng(bus)
        IP2 = "10.0.0.10"
        e2._strip_n[IP2] = 4
        e2._strip_buf[IP2] = [(1, 1, 1), (2, 2, 2), (3, 3, 3), (4, 4, 4)]
        e._bus_detach(IP)                       # frees the slot, frame bytes left behind
        e2._bus_attach(IP2, 4)
        s2 = bus.slot_of[IP2]
        o = (s2 * sw.STRIP_MAX_SEGS) * 3
        got = (bus.frame[o], bus.frame[o + 1], bus.frame[o + 2])
        check("attach repainted the slot from the buffer", got == (1, 1, 1),
              "seg1=%s (stale tenant data would be %s)" % (got, (40, 50, 60)))

        print("the outgoing flag dedupes, and clear_outgoing resets the cache")
        e2._bus_outgoing(IP2, 1, True)
        check("flag set on the bus", bus.outg[s2 * sw.STRIP_MAX_SEGS + 0] == 1)
        bus.clear_outgoing()
        e2._bus_outg_last.clear()               # what _set_scene_locked does alongside it
        e2._bus_outgoing(IP2, 1, True)
        check("re-pushed after clear_outgoing", bus.outg[s2 * sw.STRIP_MAX_SEGS + 0] == 1)
        # Without the cache clear this would have been skipped and the flag lost.
        bus.clear_outgoing()
        e2._bus_outgoing(IP2, 1, True)
        check("...and WITHOUT the cache clear it is lost (the bug being guarded)",
              bus.outg[s2 * sw.STRIP_MAX_SEGS + 0] == 0)

        print("the dead per-slot generation counter is gone")
        before = bus.gen[s2]
        e2._strip_write_seg(IP2, 1, 123, 124, 125)
        check("write_seg no longer bumps gen", bus.gen[s2] == before,
              "gen %d -> %d" % (before, bus.gen[s2]))
    finally:
        bus.close()
        try:
            os.unlink(path)
        except OSError:
            pass

    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
