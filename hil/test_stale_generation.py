#!/usr/bin/env python3
"""A superseded scene must not paint the stage — and everything else still must.

Scene switches on the rig cost 32-490ms, and the phase breakdown said most of it was the JOIN:
the switch blocked until the outgoing scene thread finished, because nothing rejected a dead
generation's writes and so waiting was the only thing keeping the old scene's last frame off the
new one. Measured on the rig, every switch over 150ms had a join over 100ms, one caught mid-frame
at `_split_loop:12508`.

The fix inverts it: silence the stale thread's writes instead of waiting for them. That makes the
join optional, which is only safe if the silence is aimed precisely. This test aims it — the
danger is not under-blocking, it is over-blocking, because the write path is shared by everything
that is NOT a scene: mapping's identify blink, a held color, Beat Light, the idle reassert. Those
threads never captured a generation, and silencing them would be an invisible, stage-wide bug.

    python3 hil/test_stale_generation.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def _engine():
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng.spot_lights = {}                  # _dispatch_real reads it (spotlights, 2026-10-17)
    eng._tls = sl.threading.local()
    eng._gen = 7
    eng._outgoing_gen = -1
    eng._outgoing_deadline = 0.0
    return eng


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    eng = _engine()

    print("who is silenced")
    eng._tls.gen = 7
    check("the CURRENT scene paints", not eng._stale_writer())
    eng._tls.gen = 6
    check("a superseded scene is silenced", eng._stale_writer())
    eng._tls.gen = 99
    check("...whatever generation it claims", eng._stale_writer())

    print("who must never be silenced")
    # Mapping, holds, Beat Light, the idle reassert and the HTTP handlers all write through the
    # same sinks and never captured a generation. Over-blocking here is the real hazard.
    del eng._tls.gen
    check("a thread that is not a scene at all paints", not eng._stale_writer(),
          "gen -1: mapping, holds, Beat Light, idle reassert")
    eng._tls.gen = -1
    check("...explicitly, too", not eng._stale_writer())

    print("the crossfade still works")
    # The outgoing generation of a live soft handoff is kept alive ON PURPOSE to keep animating
    # the slots the incoming scene has not revealed yet. Silencing it would not slow anything
    # down — it would just delete the crossfade.
    eng._outgoing_gen = 6
    eng._outgoing_deadline = time.monotonic() + 5.0
    eng._tls.gen = 6
    check("a crossfade's outgoing generation still paints", not eng._stale_writer())
    eng._outgoing_deadline = time.monotonic() - 0.01
    check("...and is silenced the moment its window closes", eng._stale_writer())

    print("the write sinks really consult it")
    # _stale_writer is only worth anything if the two sinks call it. Drive _dispatch_real for
    # real: it is the sink every bulb write funnels through.
    eng2 = _engine()
    eng2._disabled_row_indices = set()
    eng2._disabled_sku_indices = set()
    eng2._dev_delay = {}
    sent = []

    class _Real(object):
        def set_light(self, i, r, g, b, on, force=False, resting=False):
            sent.append((i, r, g, b))
    eng2.real = _Real()

    eng2._tls.gen = 7
    eng2._dispatch_real(0, 1, 2, 3, True)
    check("_dispatch_real passes the current scene's write", sent == [(0, 1, 2, 3)])
    eng2._tls.gen = 6
    eng2._dispatch_real(0, 9, 9, 9, True)
    check("_dispatch_real drops a superseded scene's write", sent == [(0, 1, 2, 3)],
          "%d writes reached the bulb" % len(sent))
    del eng2._tls.gen
    eng2._dispatch_real(0, 4, 5, 6, True)
    check("...and still passes a non-scene write", sent[-1] == (0, 4, 5, 6))

    check("_set_slot consults it too", "_stale_writer" in sl.SceneEngine._set_slot.__code__.co_names,
          "the strip/slot sink")

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
