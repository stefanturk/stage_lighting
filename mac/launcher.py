#!/usr/bin/env python3
"""Stage Lighting as a Mac app: a window around the same server the Pi runs.

Nothing in parts/ is changed for the Mac. This file starts the real server (the same
`main()` the Pi runs) in a child process and shows its page in a window. Before it imports
the server it points the few places that write next to the code (settings, crash log,
history) at ~/Library/Application Support/Stage Lighting, because a Mac app bundle is
read-only, and it turns off two Pi habits that don't belong on a laptop:

  - the server only listens on this Mac (127.0.0.1) and on port 9100, so the Pi's deploy
    script, which scans the network for port 9000, can never mistake the Mac for the Pi;
    to let an iPad on the same wifi use it, put an empty file called `lan_access` in the
    data folder.
  - it doesn't pop a browser tab; the window is the page.

It starts REAL (finds Govee bulbs, drives a wired DMX box) unless started on purpose with
--sim, exactly like the Pi, but only when no Pi answers: if a Pi running the lights answers (the address
used last, then steezy.local:9000 and 192.168.8.161:9000), the window just opens that Pi's page and nothing
runs on this Mac (no engine, no DMX, no Govee), because two senders on one rig fight. Hold Option while opening
for the shared Steezy start page (pi_or_mac.py, the same one Video Streamer uses): "Use the Pi" or "Run on
this Mac"; with no Pi found you can type your own Pi's address.

    python3 launcher.py                 the window (what the app runs)
    python3 launcher.py --sim 4x15,1x1  the window, simulated devices, nothing real is touched
    python3 launcher.py --serve ...     only the server (the window starts this itself)
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pi_watch

APP_NAME = "Stage Lighting"
PORT = 9100
HOST = "127.0.0.1"
PI_ADDRESSES = ["steezy.local:9000", "192.168.8.161:9000"]     # where a Pi running the lights usually answers (name, then the stagepi address)
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.expanduser("~/Library/Logs/stage_lighting.log")


def _bytecode_outside_the_bundle() -> None:
    """Python writes .pyc files next to the code it imports. The bundle must stay untouched
    (it is signed, and read-only for a normal user), so the cache goes to the data folder."""
    if sys.pycache_prefix is None:
        sys.pycache_prefix = os.path.join(data_dir(), "pycache")
    os.environ.setdefault("PYTHONPYCACHEPREFIX", sys.pycache_prefix)    # the helper processes inherit it


def data_dir() -> str:
    return os.environ.get("STAGE_LIGHTING_DATA") or os.path.expanduser("~/Library/Application Support/Stage Lighting")


def lan_access(data: str) -> bool:
    return os.path.exists(os.path.join(data, "lan_access"))


def show_problem(text: str) -> None:
    script = 'display dialog "%s" with title "%s" buttons {"OK"} default button 1 with icon caution' % (
        text.replace('"', "'")[:900], APP_NAME)
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        pass


def apply_overrides(sl, data: str, lan: bool = False) -> None:
    """Point the server's write-next-to-the-code paths at `data`, switch off the browser tab,
    and (unless `lan`) keep the server on this Mac only. `sl` is the imported server module;
    its functions read these names when they run, so rebinding them after import works."""
    from pathlib import Path
    d = Path(data)
    d.mkdir(parents=True, exist_ok=True)
    sl.SETTINGS_PATH = d / "settings.json"
    sl.SECRETS_PATH = d / "secrets.local.json"
    sl.CRASH_LOG = d / "crash.log"
    sl.DIAG_LOG = d / "bulb_diag.log"
    sl.HIST_DIR = d / "telemetry"
    sl.webbrowser = None
    sl.LISTEN_LOCAL_ONLY = not lan
    if not lan:
        base = sl.ThreadingHTTPServerImpl

        class _LocalOnly(base):
            def __init__(self, address, handler, *a, **k):
                super().__init__((HOST, address[1]), handler, *a, **k)
        sl.ThreadingHTTPServerImpl = _LocalOnly


def _exit_with_parent(parent_pid: int) -> None:
    """The server must not outlive its window (it would keep driving the lights)."""
    def watch():
        while True:
            time.sleep(1.0)
            if os.getppid() != parent_pid:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
                os._exit(0)
    threading.Thread(target=watch, daemon=True).start()


def serve(extra_args: list) -> None:
    """The child: import the real server, adjust it for the Mac, and run its main()."""
    _bytecode_outside_the_bundle()
    sys.path.insert(0, HERE)
    os.chdir(HERE)
    import stage_lighting as sl            # runs the hub, which loads parts/
    data = data_dir()
    apply_overrides(sl, data, lan_access(data))
    _exit_with_parent(os.getppid())
    # strip workers "auto" is what the Pi's service uses: the strips' packet work moves out of the
    # GIL-bound main process into helper processes sized from the saved light map.
    defaults = ["--port", str(PORT)] + ([] if "--strip-workers" in extra_args else ["--strip-workers", "auto"])
    sys.argv = ["stage_lighting.py"] + defaults + extra_args
    sl.main()


def port_busy(port: int) -> bool:
    """Something already answers on this port (another copy of the app, a hand-started server)."""
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            return True
    except OSError:
        return False


def wait_until_up(child, port: int = PORT, seconds: float = 40.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if child.poll() is not None:
            return False
        try:
            urllib.request.urlopen("http://%s:%d/" % (HOST, port), timeout=1.0)
            return True
        except urllib.error.HTTPError:
            return True
        except Exception:
            time.sleep(0.4)
    return False


def _shared():
    """The Steezy start page: beside this file in the app, or in the neighbouring steezy_studio folder."""
    try:
        import pi_or_mac
    except ImportError:
        sys.path.insert(0, os.path.join(HERE, "..", "..", "steezy_studio", "build"))
        import pi_or_mac
    return pi_or_mac


class Local:
    """The server on this Mac, started at most once however often "Run on this Mac" is pressed."""

    guard = None        # set by main(): returns a reason (text) when lights are already being driven from elsewhere, else ""

    def __init__(self, argv: list, popen=subprocess.Popen, wait=None, port_busy=port_busy):
        self.argv, self.popen, self.wait, self.child = argv, popen, wait or wait_until_up, None
        self.port_busy = port_busy

    def __call__(self) -> tuple:
        if self.child is None or self.child.poll() is not None:
            # Never trust a port someone else holds: our server would fail to start while the
            # "is it up?" check got its answer from the other one.
            if self.guard is not None:
                reason = self.guard()
                if reason:
                    return False, reason
            if self.port_busy(PORT):
                return False, ("Something else on this Mac is already using port %d (%s open twice?). "
                               "Close it and press Run on this Mac again." % (PORT, APP_NAME))
            os.makedirs(data_dir(), exist_ok=True)
            self.log_from = log_size()
            self.child = self.popen([sys.executable, "-u", os.path.abspath(__file__), "--serve"] + self.argv)
        if not self.wait(self.child):
            return False, "%s could not start.\n\n%s\n\nFull log: %s" % (
                APP_NAME, why_not_started(self.child, getattr(self, "log_from", 0), self.port_busy), LOG)
        return True, "http://%s:%d/" % (HOST, PORT)

    def stop(self) -> None:
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=6)
            except subprocess.TimeoutExpired:
                self.child.kill()


def make_start(run_here, opener=urllib.request.urlopen):
    P = _shared()
    return P.Start(APP_NAME, data_dir(), PI_ADDRESSES,
                   lambda url: P.looks_like(url, P.lights_state, opener=opener), run_here, "the lights")


def log_size() -> int:
    try:
        return os.path.getsize(LOG)
    except OSError:
        return 0


def log_tail(lines: int = 6, since: int = 0) -> str:
    """The last lines of the log written after byte `since` (so an old run's leftovers never show).
    Python's harmless exit chatter about leaked semaphores is not a reason for anything."""
    try:
        with open(LOG, "rb") as f:
            f.seek(since)
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    keep = [l for l in text.splitlines()
            if l.strip() and "leaked semaphore" not in l and "resource_tracker" not in l]
    return "\n".join(keep[-lines:]).strip()


def why_not_started(child, since: int, busy=None) -> str:
    """The real reason for a failed start: what this run printed, else the port, else the exit code."""
    tail = log_tail(since=since)
    if tail:
        return tail
    if (busy or port_busy)(PORT) and child is not None and child.poll() is not None:
        return "Port %d is already used by something else on this Mac." % PORT
    code = child.poll() if child is not None else None
    if code is not None:
        return "It stopped at once (exit code %s) without saying why." % code
    return "It did not answer within 40 seconds."


def find_saved_pi(P, data: str, opener=urllib.request.urlopen) -> str:
    """The page of a Pi running the lights, if one answers now ("" otherwise): the address used last, then the usual
    ones, so a Pi that answers is used even the first time (two senders on one rig fight and flicker the lights).
    No page is shown while looking (a few seconds at most, all addresses asked at once)."""
    mem = P.load_memory(data)
    prober = pi_watch.Prober(lambda url: P.looks_like(url, P.lights_state, timeout=3.0, opener=opener))
    found = pi_watch.find(P.find_pi, ([mem["pi"]] if mem.get("pi") else []) + PI_ADDRESSES, prober, data)
    return found.rstrip("/") + "/" if found else ""


class PiGuard:
    """No second sender: before this Mac starts its own lights, ask whether a Pi is already running them (any known
    address answers like the lights). Skipped for a few seconds after a search that just found nothing."""
    RECENT_S = 10.0

    def __init__(self, P, data: str, opener=urllib.request.urlopen):
        self.P, self.data, self.opener, self.none_at = P, data, opener, -1e9

    def nothing_found_just_now(self) -> None:
        self.none_at = time.monotonic()

    def __call__(self) -> str:
        if time.monotonic() - self.none_at < self.RECENT_S:
            return ""
        prober = pi_watch.Prober(lambda url: self.P.looks_like(url, self.P.lights_state, timeout=3.0, opener=self.opener))
        found = pi_watch.find(self.P.find_pi, pi_watch.candidates(self.data, PI_ADDRESSES), prober, self.data)
        if found:
            return ("The lights are already being run by a Pi at %s. Running them from this Mac as well would make the "
                    "lights flicker. Open the Pi instead." % found.replace("http://", ""))
        return ""


def make_watch(P, window, base: str, data: str, opener=urllib.request.urlopen, start_lost=False):
    """The reconnect loop for a window that shows (or waits for) a Pi's page (see pi_watch.py)."""
    ask = lambda url: P.looks_like(url, P.lights_state, timeout=3.0, opener=opener)
    return pi_watch.PiWatch(
        base, data, PI_ADDRESSES, ask,
        lambda cands: pi_watch.find(P.find_pi, cands, pi_watch.Prober(ask), data),
        show_lost=lambda: window.load_html(pi_watch.LOST_HTML),
        show_page=lambda url: window.load_url(url),
        current_url=lambda: window.get_current_url(), start_lost=start_lost,
        blocked=pi_watch.network_blocked,
        show_note=lambda text: window.evaluate_js('var m = document.getElementById("m"); if (m) m.textContent = %s;'
                                                  % json.dumps(text)))


def in_background(watch):
    """What webview.start() runs once the window is up. pywebview gives that function a normal (non-daemon) thread, and the
    watcher loops until stopped: closing the window then left the app hanging in 'Not Responding' instead of quitting.
    So the watcher gets a daemon thread of its own, and the function returns at once."""
    def go():
        threading.Thread(target=watch.run, daemon=True, name="pi-watch").start()
    return go


def make_run_here(local, window, watch, P, data: str):
    """The one button on the waiting page. `local` refuses (its guard) if a Pi is answering after all."""
    def run_here():
        ok, where = local()
        if not ok:
            return {"ok": False, "message": where}
        watch.stop.set()                               # stop looking for the Pi: this window is the Mac's now
        P.save_memory(data, last="mac")
        window.load_url(where)
        return {"ok": True}
    return run_here


def main(argv: list) -> int:
    if argv and argv[0] == "--serve":
        serve(argv[1:])
        return 0
    local = Local(argv)
    try:
        import webview                     # imported late so the helpers above work without it
        size = dict(width=1280, height=860, min_size=(800, 560))
        P = _shared()
        data = data_dir()
        # Simulated devices can't fight a Pi: straight in on this Mac. Option held: the Pi-or-Mac page, the one
        # place the choice is still shown. Otherwise the saved Pi if it answers, else this Mac, with no page shown.
        if "--sim" not in argv and P.option_held():
            start = make_start(local)
            # attach() takes `start` back out of pywebview and exposes only the start page's four functions by
            # name (pi_or_mac.Start.attach): a js_api object would let any page in this window walk to its internals.
            start.attach(webview.create_window(APP_NAME, html=P.page(APP_NAME), js_api=start, **size))
        else:
            sim = "--sim" in argv
            where = "" if sim else find_saved_pi(P, data)
            known = not sim and not where and pi_watch.pi_in_use(P.load_memory(data), data)
            if not sim:
                local.guard = PiGuard(P, data)
                if not where:
                    local.guard.nothing_found_just_now()
            if known:
                # A Pi has been used from this app, and none answers (another network, off, a firewall): never start
                # this Mac's own lights unasked. Wait on a page that keeps looking; one button runs here on purpose.
                window = webview.create_window(APP_NAME, html=pi_watch.LOST_HTML, **size)
                watch = make_watch(P, window, "", data, start_lost=True)
                run_here = make_run_here(local, window, watch, P, data)
                run_here.__name__ = run_here.__qualname__ = "run_here"
                if hasattr(window, "expose"):
                    window.expose(run_here)
                webview.start(in_background(watch))
                watch.stop.set()
                return 0
            on_pi = bool(where)
            if where:
                P.save_memory(data, last="pi")
                pi_watch.remember_seen(data, where)
            else:
                ok, where = local()
                if not ok:
                    show_problem(where)
                    return 1
            window = webview.create_window(APP_NAME, where, **size)
            if on_pi:
                # A Pi is running the lights: keep this window tied to it. The watcher can only show a page; it is
                # never given `local`, so it cannot start a second sender however long the Pi stays away.
                watch = make_watch(P, window, where, data)
                webview.start(in_background(watch))
                watch.stop.set()
                return 0
        webview.start()
    finally:
        local.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
