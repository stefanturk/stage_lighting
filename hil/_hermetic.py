"""A throwaway copy of the program, so a test that starts a --sim server never reads the developer's own settings.json,
telemetry/ or crash logs (the server looks for settings.json next to the hub file). 2026-12-12: test_bridge_health passed
in a clean checkout and failed here with 7 Health tiles, because of this machine's settings.json.

    prog = hermetic_copy()          # -> path of the new stage_lighting.py; the temp dir is removed at exit
"""
import atexit
import os
import shutil
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_KEEP = ("stage_lighting.py", "strip_worker.py", "audio_map.py", "ui24_audio.py", "parts", "ui")


def hermetic_copy() -> str:
    d = tempfile.mkdtemp(prefix="stage_hil_")
    atexit.register(shutil.rmtree, d, True)
    for name in _KEEP:
        src = os.path.join(ROOT, name)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(d, name), ignore=shutil.ignore_patterns("__pycache__"))
        elif os.path.exists(src):
            shutil.copy2(src, os.path.join(d, name))
    return os.path.join(d, "stage_lighting.py")


def launch_browser(p):
    """A browser for a page test. Chromium, because on a Mac Playwright's "headless" WebKit still puts a
    real Safari-like window on the screen (seen 2026-12-27). STAGE_WEBKIT=1 asks for WebKit anyway."""
    return (p.webkit if os.environ.get("STAGE_WEBKIT") else p.chromium).launch()
