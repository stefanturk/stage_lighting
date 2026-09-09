#!/usr/bin/env python3
"""The crash log must describe THIS restart, not the whole history of the box.

Found 2026-09-09 chasing what looked like a live crash loop. /metrics' first event read

    BOOT  started (prior exit: EXIT main-thread exception, restarts 214)

on a rig that had not crashed in nine days. Nothing was wrong with the rig; the telemetry
was wrong, and it cost an investigation to find that out. Three separate defects:

1. `restarts` summed every STARTED record in the entire file, for all time. The log goes back
   to the day the router was reflashed, and most of those starts are deploys. The number can
   only ever grow, so it says nothing about whether the rig is flapping right now.

2. `prior exit` scanned backwards for the most recent failure ANYWHERE in the file, with no
   recency bound at all. The last real crash was 2026-08-31, so every boot from 2026-09-01
   onward reported that same nine-day-old traceback as though the previous session had just
   died. A clean shutdown writes no record, so nothing could ever clear it — the field was
   latched on for the life of the file.

3. The whole 2.3MB file was re-read and re-parsed on EVERY write, because _crash_log() calls
   _refresh_last_exit() unconditionally. That is O(history) per event on a 118MB box with no
   rotation to bound it. The audio watchdog calls _crash_log on every respawn — so during an
   OOM spiral this allocated the entire log, repeatedly, at the exact moment memory ran out.
   See [[audio-child-oom-spiral-2026-09-08]]: this made that freeze worse.

    python3 hil/test_crash_log_scoping.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def _ts(offset_s):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + offset_s))


def _write(path, records):
    path.write_text("".join(records))
    sl.CRASH_LOG = path
    sl._refresh_last_exit()
    return dict(sl._LAST_EXIT)


DAY = 86400


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    real_log = sl.CRASH_LOG
    tmp = Path(tempfile.mkdtemp()) / "crash.log"
    try:
        print("a stale crash must not be reported as the last exit")
        # The exact shape of the live rig: one real crash, then many clean restarts after it.
        recs = ["%s EXIT main-thread exception\nTraceback (most recent call last):\n"
                "KeyError: <Thread(Thread-4147, started daemon)>\n" % _ts(-9 * DAY)]
        for d in range(8, 0, -1):
            recs.append("%s STARTED pid=%d\n" % (_ts(-d * DAY), 1000 + d))
        recs.append("%s STARTED pid=2000\n" % _ts(-10))
        le = _write(tmp, recs)
        check("a crash 9 days and 9 restarts ago is not 'prior exit'",
              le["reason"] is None, "got %r" % (le["reason"],))

        print("a real crash in the previous session IS reported")
        recs = ["%s STARTED pid=1000\n" % _ts(-600),
                "%s EXIT main-thread exception\nTraceback...\n" % _ts(-300),
                "%s STARTED pid=1001\n" % _ts(-10)]
        le = _write(tmp, recs)
        check("the session that just died is still surfaced",
              le["reason"] == "EXIT main-thread exception", "got %r" % (le["reason"],))

        print("a failure in the CURRENT session is reported")
        # A daemon thread dying mid-show must show up without waiting for a restart.
        recs = ["%s STARTED pid=1000\n" % _ts(-600),
                "%s STARTED pid=1001\n" % _ts(-300),
                "%s THREAD-DEATH scene worker\n" % _ts(-5)]
        le = _write(tmp, recs)
        check("a thread death since the last start is surfaced",
              le["reason"] == "THREAD-DEATH scene worker", "got %r" % (le["reason"],))

        print("an OOM in the previous session keeps its severity flag")
        recs = ["%s STARTED pid=1000\n" % _ts(-600),
                "%s OOM prior-death? Killed process 8933 (python3)\n" % _ts(-300),
                "%s STARTED pid=1001\n" % _ts(-10)]
        le = _write(tmp, recs)
        check("oom flag still set for a real prior OOM", le["oom"] is True)

        print("restarts counts recent flapping, not all of history")
        recs = []
        for d in range(30, 1, -1):          # 29 starts spread over a month
            recs.append("%s STARTED pid=%d\n" % (_ts(-d * DAY), 1000 + d))
        for m in (400, 300, 200, 100):      # 4 starts in the last hour
            recs.append("%s STARTED pid=%d\n" % (_ts(-m * 60), 2000 + m))
        recs.append("%s STARTED pid=3000\n" % _ts(-10))
        le = _write(tmp, recs)
        check("a month of old starts is not counted", le["restarts"] <= 6,
              "restarts=%r (old rule would say %d)" % (le["restarts"], len(recs)))
        check("...but recent restarts still are", le["restarts"] >= 5,
              "restarts=%r" % (le["restarts"],))

        print("the log is bounded and reading it is not O(history)")
        check("a rotation ceiling exists", getattr(sl, "CRASH_LOG_MAX_B", 0) > 0,
              "%s bytes" % getattr(sl, "CRASH_LOG_MAX_B", None))
        check("...and it is small enough for a 118MB box",
              0 < getattr(sl, "CRASH_LOG_MAX_B", 1 << 30) <= 512 * 1024)
        big = ["%s STARTED pid=1\n" % _ts(-DAY)] * 40000
        big.append("%s STARTED pid=2\n" % _ts(-10))
        tmp.write_text("".join(big))
        sl.CRASH_LOG = tmp
        size = tmp.stat().st_size
        t0 = time.time()
        sl._refresh_last_exit()
        dt = time.time() - t0
        check("parsing a huge log stays fast (tail-only read)", dt < 0.15,
              "%.3fs for %.1fMB" % (dt, size / 1e6))

        print("rotation actually caps the file")
        tmp.write_text("x" * (sl.CRASH_LOG_MAX_B + 50000))
        sl.CRASH_LOG = tmp
        sl._crash_log("STARTED pid=99")
        check("an oversized log is rotated, not grown",
              tmp.stat().st_size < sl.CRASH_LOG_MAX_B,
              "now %d bytes" % tmp.stat().st_size)
        check("...and the previous log is kept for forensics",
              tmp.with_suffix(".log.1").exists() or
              Path(str(tmp) + ".1").exists())
    finally:
        sl.CRASH_LOG = real_log

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
