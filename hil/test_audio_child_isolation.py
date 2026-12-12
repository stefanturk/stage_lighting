#!/usr/bin/env python3
"""A mixer unplug must not crash the capture child, and a relaunched child must not steal strip
replies.

Both seen live on the Pi, 2026-09-23, one causing the other:

1. The crash. Unplugging the Ui24 made BOTH capture threads (kick and snare) see feeds_closed in
   _ui24_source() at the same moment, and both called close() on the same Ui24Source. PortAudio's
   stream was freed twice: "double free or corruption (out)", a glibc abort, exit -6.

2. The strips. The watchdog relaunched the dead child by FORKING, and a forked child inherits
   every fd the parent has open -- including discover_govee's UDP 4002 probe socket, which is
   open ~2/3 of the time. It is SO_REUSEPORT, so the kernel then load-balanced strip replies
   between the parent and the child's never-read copy. Half the answers vanished, every strip
   "missed 3 probes", and the strip watchdog re-armed (and visibly blinked) them ~3 times a
   minute until the service was restarted.

No hardware needed. Launches two real (idle) child processes.

    python3 hil/test_audio_child_isolation.py
"""
import os
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import ui24_audio                                                  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _idle_child(*_args):
    """Stands in for _audio_capture_entry: a child that just stays alive to be inspected.
    Module-level so a spawned child can find it by name."""
    time.sleep(30)


def _probe_socket():
    """discover_govee's socket, same options, on a free port so a running rig or sim on this
    machine is not disturbed."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.bind(("", 0))
    return s


def _child_holds(pid, sock):
    """Does process `pid` have `sock` open? /proc on Linux (the Pi), lsof on macOS."""
    ino = os.fstat(sock.fileno()).st_ino
    fd_dir = "/proc/%d/fd" % pid
    if os.path.isdir(fd_dir):
        for fd in os.listdir(fd_dir):
            try:
                if os.readlink(os.path.join(fd_dir, fd)) == "socket:[%d]" % ino:
                    return True
            except OSError:
                pass
        return False
    port = sock.getsockname()[1]
    out = subprocess.run(["lsof", "-a", "-p", str(pid), "-iUDP:%d" % port],
                         capture_output=True, text=True).stdout
    return str(port) in out


class _Dead(object):
    exitcode = -6

    def is_alive(self):
        return False

    def join(self, timeout=None):
        pass


def test_relaunch_does_not_inherit_the_probe_socket():
    print("a (re)launched capture child holds no strip probe socket")
    det = sl.AudioTempoDetector(None, None)
    real_entry, real_crash, real_settings = (sl._audio_capture_entry, sl._crash_log,
                                             det._ui24_settings)
    sl._audio_capture_entry = _idle_child
    sl._crash_log = lambda *a, **k: None
    det._ui24_settings = lambda: {}
    sock = _probe_socket()
    procs = []
    try:
        # Boot-time start(), with the probe socket open (at boot it happens not to be).
        det.start()
        procs.append(det._proc)
        time.sleep(0.5)
        check("start(): child is up", det._proc.is_alive())
        check("start(): child does not hold the probe socket",
              not _child_holds(det._proc.pid, sock), "pid %d" % det._proc.pid)

        # The watchdog relaunch -- the path that actually bit, mid-show.
        det._proc.terminate()
        det._proc.join(2.0)
        det._proc = _Dead()
        det._last_restart_attempt = 0.0
        det._restart_times = []
        det._watchdog()
        procs.append(det._proc)
        time.sleep(0.5)
        relaunched = not isinstance(det._proc, _Dead) and det._proc.is_alive()
        check("watchdog: child relaunched", relaunched)
        if relaunched:
            check("watchdog: relaunched child does not hold the probe socket",
                  not _child_holds(det._proc.pid, sock), "pid %d" % det._proc.pid)
    finally:
        for p in procs:
            try:
                if not isinstance(p, _Dead):
                    p.terminate()
                    p.join(2.0)
            except Exception:
                pass
        sock.close()
        sl._audio_capture_entry, sl._crash_log = real_entry, real_crash
        det._ui24_settings = real_settings


class _ClosingSrc(object):
    """A Ui24Source whose beat feed has been closed (mixer unplugged). close() is slow, like the
    real one (it joins the reader thread for up to 2s), so two unlocked callers overlap."""

    def __init__(self):
        self.closes = 0
        self.feeds_closed = True
        self.error = None

    def close(self):
        self.closes += 1
        time.sleep(0.2)


class _FakeShared(object):
    def __init__(self):
        self.mic_env = [0.0] * 8
        self.mic_level_raw = [0.0] * 8
        self.mic_live_raw = [0.0] * 8
        self.channel_levels = [0.0] * 32
        self.channel_count = 0


def test_two_capture_threads_close_once():
    print("both capture threads see the unplug: the source is closed once")
    w = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    w._ui24_lock = threading.RLock()   # set by __init__, bypassed here
    src = _ClosingSrc()
    w._ui24 = src
    w._ui24_next_try = 0.0
    w._ui24_error_since = None
    w.ui24_cfg = {"enabled": False}    # no reopen: this test is about the teardown only
    w.shared = _FakeShared()
    go = threading.Barrier(2)

    def capture_thread():
        go.wait()
        w._ui24_source()

    ts = [threading.Thread(target=capture_thread) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5.0)
    check("close() ran exactly once", src.closes == 1, "%d close() calls" % src.closes)


def test_ui24source_close_is_idempotent():
    print("Ui24Source.close() twice at once frees the stream once")

    class _Stream(object):
        def __init__(self):
            self.closes = 0

        def stop(self):
            time.sleep(0.1)

        def close(self):
            self.closes += 1

    class _Feed(object):
        def __init__(self):
            self.closes = 0

        def close(self):
            self.closes += 1

    src = ui24_audio.Ui24Source.__new__(ui24_audio.Ui24Source)

    src._mic_volume_was = None      # set by __init__; a bare instance needs it for close()
    src._close_lock = threading.Lock()
    src._closed = False
    src._stop = threading.Event()
    src._thread = None
    src.kick, src.snare = _Feed(), _Feed()
    stream = src._stream = _Stream()
    ts = [threading.Thread(target=src.close) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5.0)
    src.close()   # and a third, late
    check("stream closed once", stream.closes == 1, "%d" % stream.closes)
    check("feeds closed once", src.kick.closes == 1 and src.snare.closes == 1,
          "kick %d, snare %d" % (src.kick.closes, src.snare.closes))


def main():
    test_two_capture_threads_close_once()
    test_ui24source_close_is_idempotent()
    test_relaunch_does_not_inherit_the_probe_socket()
    print()
    print("FAILED: %s" % FAILED if FAILED else "all passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
