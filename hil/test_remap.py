#!/usr/bin/env python3
"""Remap: fix a couple of wrongly-placed bulbs without redoing the whole rig.

2026-09-11. Unlike full Map (redo everything from scratch), Remap only ever touches positions the
operator explicitly decouples — the rest of light_map is untouched and the rest of the stage keeps
showing its normal running scene. Bulb count is conserved by construction: a decoupled bulb always
sits in the placement queue until re-assigned, so Done is refused while anything is still waiting.
This pins the state machine (decouple/assign/undo/cancel/done) with no hardware and no network.

    python3 hil/test_remap.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

# start_remap() fires a background rescan + identify-blink thread — neither is exercised here
# (no hardware, no network in this harness); stub both so the state-machine tests run in-process
# with no threads or sockets left dangling.
sl.discover_govee = lambda *a, **k: []


class _Eng:
    """Just enough SceneEngine to exercise the remap state machine, no threads/sockets/driver."""
    start_remap = sl.SceneEngine.start_remap
    remap_tap = sl.SceneEngine.remap_tap
    remap_undo = sl.SceneEngine.remap_undo
    cancel_remap = sl.SceneEngine.cancel_remap
    finish_remap = sl.SceneEngine.finish_remap
    _stop_remap_loop = lambda self: None   # no thread was ever started in this harness
    _remap_blink_loop = lambda self: None  # never invoked directly; only a real Thread target
    start_health_monitor = lambda self: None  # not exercised here — see test_strip_rearm_workers.py

    def __init__(self, light_map, strip_indices=()):
        self.light_map = list(light_map)
        self._strip_indices = set(strip_indices)
        self._mapping_active = False
        self._mapping_scanning = False
        self._remap_active = False
        self._remap_map = []
        self._remap_old_map = []
        self._remap_queue = []
        self._remap_pending_confirm = None
        self._remap_suppress = set()
        self._remap_history = []
        self.real = None
        self.virtual = _NoopVirtual()
        self.offline_indices = set()

    def _build_slots(self):
        pass


class _NoopVirtual:
    def resize(self, n):
        pass


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    print("a plain decouple + reassign round-trip")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None, "10.0.0.3"])
    eng.start_remap()
    check("starts inactive-free, a working copy of light_map", eng._remap_map == eng.light_map)
    eng.remap_tap(0)   # arm position 0 (filled) for decouple
    check("first tap arms, does not free yet", eng._remap_map[0] == "10.0.0.1")
    check("armed position is suppressed", 0 in eng._remap_suppress)
    eng.remap_tap(0)   # confirm — same position
    check("confirmed decouple frees the position", eng._remap_map[0] is None)
    check("the bulb is queued", eng._remap_queue == [{'idx': 0, 'ip': '10.0.0.1'}])
    eng.remap_tap(2)   # position 2 was already empty before Remap started
    check("assigning to an originally-empty position works",
          eng._remap_map[2] == "10.0.0.1")
    check("queue is empty again", eng._remap_queue == [])
    check("Done is now allowed (queue empty, nothing pending)",
          eng.finish_remap() is True)
    check("light_map committed with the swap", eng.light_map[0] is None and eng.light_map[2] == "10.0.0.1")

    print("Done is refused while a bulb is still queued")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None])
    eng.start_remap()
    eng.remap_tap(0); eng.remap_tap(0)   # arm + confirm
    check("queue non-empty blocks Done", eng.finish_remap() is False)
    check("nothing was committed", eng.light_map == ["10.0.0.1", "10.0.0.2", None])

    print("Done is refused while a decouple is only armed, not confirmed")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None])
    eng.start_remap()
    eng.remap_tap(0)   # arm only
    check("pending confirm blocks Done", eng.finish_remap() is False)

    print("tapping elsewhere cancels an unconfirmed arm (and lifts its suppression)")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None])
    eng.start_remap()
    eng.remap_tap(0)   # arm position 0
    eng.remap_tap(1)   # tap a DIFFERENT filled position instead of confirming
    check("position 0 is no longer armed", eng._remap_pending_confirm['idx'] == 1)
    check("position 0's suppression lifted", 0 not in eng._remap_suppress)
    check("position 0 was never actually decoupled", eng._remap_map[0] == "10.0.0.1")

    print("multiple rounds: decoupling a bulb already re-placed this same session")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None])
    eng.start_remap()
    eng.remap_tap(0); eng.remap_tap(0)      # decouple L0's bulb
    eng.remap_tap(2)                         # place it at the empty slot
    check("re-placed at position 2", eng._remap_map[2] == "10.0.0.1")
    eng.remap_tap(2); eng.remap_tap(2)      # now decouple it AGAIN from its new home
    check("re-decoupling an already-moved bulb works", eng._remap_map[2] is None)
    check("it's back in the queue", eng._remap_queue == [{'idx': 2, 'ip': '10.0.0.1'}])

    print("Undo reverses an assign (bulb returns to front of queue)")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None])
    eng.start_remap()
    eng.remap_tap(0); eng.remap_tap(0)
    eng.remap_tap(2)
    eng.remap_undo()
    check("position 2 empty again", eng._remap_map[2] is None)
    check("bulb back in the queue", eng._remap_queue == [{'idx': 0, 'ip': '10.0.0.1'}])

    print("Undo reverses a decouple (bulb returns to its old position)")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None])
    eng.start_remap()
    eng.remap_tap(0); eng.remap_tap(0)
    eng.remap_undo()
    check("position 0 refilled", eng._remap_map[0] == "10.0.0.1")
    check("queue emptied", eng._remap_queue == [])

    print("Cancel restores the ORIGINAL map exactly, discarding everything")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None])
    eng.start_remap()
    eng.remap_tap(0); eng.remap_tap(0)
    eng.remap_tap(2)
    eng.cancel_remap()
    check("light_map untouched by a cancelled session", eng.light_map == ["10.0.0.1", "10.0.0.2", None])
    check("remap state cleared", not eng._remap_active and eng._remap_queue == [])

    print("Remap never grows the grid — no endpoint accepts a new position count")
    eng = _Eng(["10.0.0.1", None])
    eng.start_remap()
    check("working map is the same length as light_map", len(eng._remap_map) == len(eng.light_map))
    eng.remap_tap(0); eng.remap_tap(0)
    eng.remap_tap(5)   # out of range — must be ignored, not silently extend anything
    check("an out-of-range tap is a no-op", len(eng._remap_map) == 2 and eng._remap_queue,
          "queue still has the pending bulb")

    print("strip positions are shown but not tappable — Remap is bulbs-only this round")
    eng = _Eng(["10.0.0.1", "10.0.0.2", None], strip_indices=[1])
    eng.start_remap()
    eng.remap_tap(1)   # a strip's position — must be a no-op
    check("tapping a strip position does not arm a decouple", eng._remap_pending_confirm is None)
    check("the strip's cell is untouched", eng._remap_map[1] == "10.0.0.2")
    eng.remap_tap(0); eng.remap_tap(0)   # queue a bulb...
    eng.remap_tap(1)   # ...then try to assign it onto a strip's position
    check("a queued bulb cannot be assigned onto a strip position",
          eng._remap_queue == [{'idx': 0, 'ip': '10.0.0.1'}] and eng._remap_map[1] == "10.0.0.2")

    print("full Map and Remap refuse to run at once")
    eng = _Eng(["10.0.0.1"])
    eng._mapping_active = True
    eng.start_remap()
    check("start_remap no-ops while full Map is active", not eng._remap_active)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
