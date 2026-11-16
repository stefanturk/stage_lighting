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
--sim, exactly like the Pi. So before anything starts it asks the Pi (host.local) whether it
is already running the lights, because two senders fight; you can continue anyway.

    python3 launcher.py                 the window (what the app runs)
    python3 launcher.py --sim 4x15,1x1  the window, simulated devices, nothing real is touched
    python3 launcher.py --serve ...     only the server (the window starts this itself)
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

APP_NAME = "Stage Lighting"
PORT = 9100
HOST = "127.0.0.1"
PI_URL = "http://host.local:9000/"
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


def pi_is_running(url: str = PI_URL, timeout: float = 1.5, opener=urllib.request.urlopen) -> bool:
    """True if something answers like the Pi's lighting server. Any answer at all counts
    (even an error page): a silent network means the Pi is off or not reachable."""
    try:
        opener(url, timeout=timeout)
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def ask_continue(message: str) -> bool:
    """A native dialog with Quit / Continue. Continue is the second, non-default button."""
    script = ('display dialog "%s" with title "%s" buttons {"Quit", "Continue"} default button "Quit" '
              'with icon caution' % (message.replace('"', "'"), APP_NAME))
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and "Continue" in r.stdout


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


def log_tail(lines: int = 6) -> str:
    try:
        with open(LOG, errors="replace") as f:
            return "".join(f.readlines()[-lines:]).strip()
    except OSError:
        return ""


def main(argv: list) -> int:
    if argv and argv[0] == "--serve":
        serve(argv[1:])
        return 0
    simulating = "--sim" in argv
    if not simulating and pi_is_running():
        if not ask_continue("The Pi is already running the lights. If this app starts too, the two will fight "
                            "over the same lights.\n\nContinue anyway?"):
            return 0
    os.makedirs(data_dir(), exist_ok=True)
    child = subprocess.Popen([sys.executable, "-u", os.path.abspath(__file__), "--serve"] + argv)
    try:
        if not wait_until_up(child):
            show_problem("Stage Lighting could not start.\n\n%s\n\nFull log: %s" % (log_tail(), LOG))
            return 1
        import webview                     # imported late so the helpers above work without it
        webview.create_window(APP_NAME, "http://%s:%d/" % (HOST, PORT), width=1280, height=860, min_size=(800, 560))
        webview.start()
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=6)
            except subprocess.TimeoutExpired:
                child.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
