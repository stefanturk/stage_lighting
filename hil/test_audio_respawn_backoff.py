#!/usr/bin/env python3
"""An OOM-killed capture child must be reaped, and must not be re-forked every 2 seconds.

This is the test for the 2026-09-08 freeze. The rig went from working to unreachable: HTTP dead,
ssh timing out, ping clean, load average 36.8. dmesg had the answer — the OOM killer had taken
the audio capture child — and the parent had gone from 18MB to 44MB with 26 threads, 29 fds
(healthy: 16) and FIVE ZOMBIE PROCESSES.

Two independent faults, both in the same six lines of _watchdog:

1. The dead child was never reaped. `self._proc = proc` simply overwrote the reference, and
   nothing ever called join() or is_alive() on the old object again, so the kernel kept it as a
   zombie holding its pid and its pipe fds. One is harmless. One per OOM kill is fuel.

2. The retry was a flat 2 seconds, forever. The condition that kills the child is the box being
   out of memory, and the response was to ask that same box for another ~26MB child every two
   seconds — competing for exactly the memory whose absence caused the kill. The strip workers
   already had an escalating cooldown for this; the audio child never got one.

The backoff escalates but never gives up: kick/snare IS the rig, so it keeps trying, just at a
rate the box can survive.

    python3 hil/test_audio_respawn_backoff.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


class _Proc(object):
    """A child that has been killed. Records whether anyone reaped it."""

    def __init__(self):
        self.alive = False
        self.exitcode = -9          # SIGKILL: what the OOM killer leaves behind
        self.joined = 0

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.joined += 1

    def start(self):
        self.alive = True

    def terminate(self):
        self.alive = False


def _detector():
    det = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)
    det._proc = _Proc()
    det._last_restart_attempt = 0.0
    det._restart_times = []
    det._shutting_down = False
    det.shared = det.cmd_q = det.diag_q = det.device = det.snare_device = None
    return det


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-54s %s" % ("ok" if ok else "FAIL", name, detail))

    spawned = []
    real_process, real_crash = sl.multiprocessing.Process, sl._crash_log
    sl.multiprocessing.Process = lambda *a, **k: spawned.append(1) or _Proc()
    sl._crash_log = lambda *a, **k: None
    try:
        print("the zombie")
        det = _detector()
        dead = det._proc
        det._watchdog()
        check("the replaced child is reaped", dead.joined == 1,
              "join() called %d time(s)" % dead.joined)
        check("...and a replacement really did start", len(spawned) == 1)

        print("the fork storm")
        # Every tick the child is dead and the clock has advanced a full minute: without a
        # backoff this is a respawn every single time.
        det = _detector()
        t = 10000.0
        real_time = sl.time.time
        sl.time.time = lambda: t
        try:
            spawned[:] = []
            attempts = 0
            for _ in range(400):
                t += 1.0                    # one simulated second per tick
                attempts += 1
                det._proc.alive = False     # the new child is killed again immediately
                det._watchdog()
            n = len(spawned)
            check("a repeatedly-killed child is not re-forked every tick", n < 20,
                  "%d forks across %d seconds of dying" % (n, attempts))
            # The old flat 2s rule would have managed ~200 in the same window.
            check("...far fewer than the old flat 2s retry would have", n < 200 / 4,
                  "old rule: ~%d" % (attempts // 2))
            check("but it never stops trying entirely", n >= 4,
                  "kick/snare is the rig — backoff, don't give up")
            check("the cooldown is capped, not unbounded",
                  sl.AudioTempoDetector.RESTART_COOLDOWN_MAX_S <= 60.0,
                  "%.0fs" % sl.AudioTempoDetector.RESTART_COOLDOWN_MAX_S)
        finally:
            sl.time.time = real_time

        print("recovery")
        # A child that stays up long enough for the window to pass must not inherit the backoff
        # earned by an earlier bad patch, or one rough night would slow every later restart.
        det = _detector()
        t = 20000.0
        sl.time.time = lambda: t
        try:
            for _ in range(4):
                t += 120.0
                det._proc.alive = False
                det._watchdog()
            t += sl.AudioTempoDetector.RESTART_WINDOW_S + 60.0   # a long healthy stretch
            spawned[:] = []
            det._proc.alive = False
            det._watchdog()
            check("backoff decays once the child stays up", len(spawned) == 1,
                  "restarts immediately again after a quiet window")
        finally:
            sl.time.time = real_time

        print("the deploy path")
        # A child that was already dead when the deploy fired must still be reaped: os.execv
        # keeps this PID, so nothing in the new image will ever wait on it, and the zombie is
        # permanent. This is the OOM case — the state the box is in when a deploy is most
        # likely to be someone rescuing it.
        det = _detector()
        dead = det._proc          # already dead (alive=False), the OOM case
        det.terminate_child()
        check("a child that died BEFORE the deploy is still reaped", dead.joined == 1,
              "join() called %d time(s)" % dead.joined)
        det = _detector()
        det._proc.alive = True
        live = det._proc
        det.terminate_child()
        check("...and a live one is still terminated and reaped", live.joined == 1)

        print("the deliberate-shutdown rule still holds")
        det = _detector()
        det._shutting_down = True
        spawned[:] = []
        det._watchdog()
        check("a child we killed on purpose is not relaunched", not spawned,
              "execv/SIGTERM path — see terminate_child")
    finally:
        sl.multiprocessing.Process = real_process
        sl._crash_log = real_crash

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
