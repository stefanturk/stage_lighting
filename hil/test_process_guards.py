#!/usr/bin/env python3
"""The guards that keep this program's extra OS processes from killing the router.

Two of them, both added after live failures on 2026-09-08:
  · the strip workers' memory-pressure guard (does it stand them down, and only when it should)
  · the audio watchdog's shutdown flag (does it stay out of the way while we kill the child)

Why this exists. The workers' original safety net counted worker *deaths* and gave up after
three. Live on the router that net never fired: with 2 workers the rig held ~35Hz for minutes
and then slid into a starvation spiral — load average 47, /state dead — without a single worker
ever dying. The box suffocated quietly. The guard added afterwards watches MemAvailable and
load average instead, and this test is the reason to believe it works, since reproducing the
real spiral means taking the live rig down.

Two properties matter and both are tested here:
  · it FIRES on sustained pressure, on either trigger, before the box is unrecoverable
  · it does NOT fire on a blip, and it does not fire on a healthy box

Pure in-process — no router, no real processes. Run before any deploy touching the guard:
  python3 hil/test_strip_worker_guard.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                      # noqa: E402


class _NoWait(object):
    """An Event whose wait() returns instantly, so a 2s-cadence watchdog runs at test speed."""

    def __init__(self):
        self._set = False

    def set(self):
        self._set = True

    def is_set(self):
        return self._set

    def wait(self, _timeout=None):
        return self._set


class _FakeEngine(object):
    """Only what _strip_worker_watchdog actually touches. The real SceneEngine would drag in
    discovery, threads and the HTTP server for arithmetic that needs none of them."""

    def __init__(self, readings):
        self._readings = list(readings)   # one (mem_mb, load1) per watchdog tick
        self._tick = 0
        self._strip_worker_stop = _NoWait()
        self._strip_worker_procs = [_AlwaysAlive()]
        self._strip_worker_deaths = [[]]
        self._strip_worker_born = [1e12]  # far future = always inside the spawn cooldown
        # Worker stats now live in the shared mapping rather than a separate array, so the
        # watchdog reads them off the bus. Only the heartbeat slot is ever touched here.
        self._strip_bus = _FakeBus()
        self.gave_up = None

    # Substitutes for the real reader, which would report the machine running the test.
    def _strip_worker_pressure(self):
        if self._tick >= len(self._readings):
            self._strip_worker_stop.set()
            return None
        mem_mb, load1 = self._readings[self._tick]
        self._tick += 1
        if mem_mb < sl.STRIP_WORKER_MEM_FLOOR_MB:
            return "MemAvailable %.1fMB below floor" % mem_mb
        if load1 > sl.STRIP_WORKER_LOAD_CEILING:
            return "load average %.1f above ceiling" % load1
        return None

    def _strip_workers_giveup(self, why):
        self.gave_up = why

    _strip_worker_spawn = staticmethod(lambda *a: None)
    _strip_worker_cfg_push = staticmethod(lambda *a, **k: None)


class _AlwaysAlive(object):
    """A live worker. subprocess.Popen.poll() returns None while the child is running."""

    def poll(self):
        return None


class _FakeBus(object):
    stats = [0.0] * (sl.STRIP_MAX_WORKERS * sl._STRIP_STAT_N)


def run(name, readings, expect_giveup):
    eng = _FakeEngine(readings)
    sl.SceneEngine._strip_worker_watchdog(eng)
    fired = eng.gave_up is not None
    ok = (fired == expect_giveup)
    print("  %-3s %-38s %s" % ("ok" if ok else "FAIL", name,
                               eng.gave_up if fired else "workers kept"))
    return ok


class _FakeProc(object):
    """A Process that is dead and counts anyone trying to replace it."""

    def __init__(self):
        self.alive = True
        self.exitcode = -15

    def is_alive(self):
        return self.alive

    def start(self):
        self.alive = True

    def terminate(self):
        self.alive = False

    def join(self, timeout=None):
        return None


def _audio_watchdog_case(shutting_down):
    """Drive AudioTempoDetector._watchdog against a child that has just been killed.

    The live failure this pins down: terminate_child() kills the capture child, the watchdog
    runs ~100ms later on the beat-pulse loop, sees a dead child, and helpfully starts a
    replacement — which os.execv then orphans. Two ~26MB children on a 118MB box, and the new
    instance gets OOM-killed during startup."""
    det = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)
    det._proc = _FakeProc()
    det._last_restart_attempt = 0.0
    det._restart_times = []
    det._shutting_down = False
    det.shared = det.cmd_q = det.diag_q = det.device = det.snare_device = None
    if shutting_down:
        det.terminate_child()      # the real thing: sets the flag, then kills
    else:
        det._proc.alive = False    # child died on its own (OOM) — must be relaunched
    relaunched = []
    real_process = sl.multiprocessing.Process
    sl.multiprocessing.Process = lambda *a, **k: relaunched.append(1) or _FakeProc()
    try:
        det._watchdog()
    finally:
        sl.multiprocessing.Process = real_process
    return bool(relaunched)


def main():
    n = sl.STRIP_WORKER_PRESSURE_TICKS
    healthy = (13.0, 2.8)          # measured w0 idle on the live router
    starved = (4.0, 2.8)           # MemAvailable under the floor
    thrash = (8.0, 40.0)           # the real failure: memory looked ok, load did not

    print("strip worker memory-pressure guard (floor %.1fMB, ceiling %.1f, %d ticks)"
          % (sl.STRIP_WORKER_MEM_FLOOR_MB, sl.STRIP_WORKER_LOAD_CEILING, n))
    results = [
        run("healthy box, never gives up",
            [healthy] * (n * 4), False),
        run("sustained low memory fires",
            [healthy] * 2 + [starved] * n, True),
        run("sustained high load fires",
            [healthy] * 2 + [thrash] * n, True),
        # The blip cases are the ones that matter for a live show: standing the workers down
        # costs frame rate, so a momentary dip must not do it.
        run("one-tick memory blip is ignored",
            ([healthy] * 3 + [starved]) * 4, False),
        run("blip run one short of the limit is ignored",
            ([healthy] + [thrash] * (n - 1)) * 3, False),
        run("pressure resets after recovering",
            [thrash] * (n - 1) + [healthy] + [thrash] * (n - 1), False),
    ]

    print("audio capture watchdog vs. a deliberate shutdown")
    for name, shutting, expect in (
            ("child died on its own -> relaunch", False, True),
            ("we killed it (execv/SIGTERM) -> no relaunch", True, False)):
        got = _audio_watchdog_case(shutting)
        results.append(got == expect)
        print("  %-3s %-38s %s" % ("ok" if got == expect else "FAIL", name,
                                   "relaunched" if got else "left alone"))

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
