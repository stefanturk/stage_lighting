#!/usr/bin/env python3
"""ui24_audio: slow mixer reads are logged, rate limited (2026-11-29: video_streamer heard 2 s holes in the mixer feed while the lights'
CPU was idle; this tells a mixer/USB stall from a slow lights process). Logging only.

    python3 hil/test_ui24_read_log.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u                                             # noqa: E402


def main():
    fails = []
    src = u.Ui24Source.__new__(u.Ui24Source)                       # no mixer, no stream: only the bookkeeping
    got = []
    src.on_diag = got.append
    for _ in range(100):
        src._note_read(0.008, 0.001, False)                        # healthy reads: nothing logged
    if got:
        fails.append("healthy reads were logged")
    src._rstat["t"] -= 10                                          # the rate limit window has passed
    src._note_read(2.08, 0.001, False)                             # one read blocked 2.08 s: the mixer/USB stopped delivering
    if len(got) != 1 or "slow_reads=1 max=2080ms" not in got[0]:
        fails.append("a 2 s read was not logged as a slow read: %r" % got)
    src._note_read(2.0, 0.0, True)                                 # straight after: inside the rate limit, held back
    if len(got) != 1:
        fails.append("the log is not rate limited")
    src._rstat["t"] -= 10
    src._note_read(0.008, 0.4, False)                              # fast read, but our own work took 400 ms
    if len(got) != 2 or "slow_reads=1" not in got[1] or "slow_work=1 max=400ms" not in got[1] or "overflows=1" not in got[1]:
        fails.append("the held-back counts and slow work were not reported: %r" % got)
    src.on_diag = lambda t: 1 / 0                                  # a broken logger never breaks the capture
    src._rstat["t"] -= 10
    src._note_read(1.0, 0.0, False)
    for f in fails:
        print("FAIL:", f)
    print("PASS" if not fails else "FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
