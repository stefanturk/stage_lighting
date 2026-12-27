#!/usr/bin/env python3
"""A colour tap waits 1s before reaching the lights; a scene tap inside that wait takes it.

Asked for 2026-09-23: "When you press a color, wait a short delay (like 0.2 seconds) before
actually changing the color. This is so that someone can choose a color and then another scene
without changing the color of the first scene." Raised to 1s on 2026-10-08, and the colour
now rides ON the /scene request so the old scene can't catch it for a round trip.

Driven in WebKit (Safari's engine) against a --sim server, watching the page's own requests:
  1. A colour tap alone sends /color about 1s later, not at once.
  2. Colour then scene within the wait: no /color at all, the colour rides on /scene, and the
     new scene opens in the new colour.
  3. Two colour taps inside the wait send only the second.
  4. Colour then the scene already playing: the colour goes out at once, no scene re-fire.

    python3 hil/test_color_tap_delay.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hermetic  # noqa: E402
_PROG = _hermetic.hermetic_copy()      # never this machine's own settings.json

PORT = 9131
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _get(path, timeout=3):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=timeout) as r:
        return json.loads(r.read())


def _start_server():
    proc = subprocess.Popen(
        [sys.executable, "-u", _PROG,
         "--sim", "4x15,8x1", "--port", str(PORT), "--strip-workers", "0"],
        cwd=os.path.dirname(_PROG), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(200):
        if proc.poll() is not None:
            raise SystemExit("server exited early:\n" + proc.stdout.read().decode("utf8", "replace"))
        try:
            _get("/state", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise SystemExit("server never answered /state on port %d" % PORT)


def run(pg):
    log = []
    pg.on("request", lambda r: log.append((time.monotonic(), r.method, r.url.split(str(PORT))[1],
                                           r.post_data)) if r.method == "POST" else None)
    pg.goto("http://127.0.0.1:%d/" % PORT)
    pg.wait_for_timeout(1500)
    sw = pg.locator(".swatch")
    n = sw.count()
    check("the colour row is there", n >= 4, n)
    sel = pg.evaluate("selectedSwatch")
    a, b = [i for i in range(n) if i != sel][:2]

    print("1. a colour tap alone")
    del log[:]
    t0 = time.monotonic()
    sw.nth(a).click()
    pg.wait_for_timeout(1500)
    col = [x for x in log if x[2].startswith("/color")]
    dt = (col[0][0] - t0) if col else -1
    check("exactly one /color goes out", len(col) == 1, len(col))
    check("...about 1s after the tap, not at once", 0.9 <= dt <= 1.4, "%.3fs" % dt)

    print("2. colour, then a scene inside the wait")
    pg.evaluate("setScene('chase', true)")
    pg.wait_for_timeout(800)
    del log[:]
    sw.nth(b).click()
    pg.wait_for_timeout(300)                   # well inside the 1s wait
    t_scene = time.monotonic()
    pg.locator("#scenes #btn-ocean").click()
    pg.wait_for_timeout(1500)
    urls = [x[2] for x in log if x[2].startswith(("/color", "/scene"))]
    scene = [u for u in urls if u.startswith("/scene/ocean")]
    check("the scene went out", len(scene) == 1, urls)
    want = pg.evaluate("[PRESETS[%d].r, PRESETS[%d].g, PRESETS[%d].b]" % (b, b, b))
    check("the colour rode on it", scene and "r=%d&g=%d&b=%d" % tuple(want) in scene[0], urls)
    check("no /color on its own (the old scene kept its colour)",
          not any(u.startswith("/color") for u in urls), urls)
    st = _get("/state")
    sc = st.get("staged_color") or {}
    got = [sc.get("r"), sc.get("g"), sc.get("b")]
    check("the new scene is running in the new colour",
          st.get("scene") == "ocean" and list(got) == list(want), "%s %s vs %s" % (
              st.get("scene"), got, want))

    print("3. two colour taps inside the wait")
    pg.wait_for_timeout(500)
    del log[:]
    sw.nth(a).click()
    pg.wait_for_timeout(60)
    sw.nth(b if pg.evaluate("_appliedSwatch") != b else a).click()
    pg.wait_for_timeout(1500)
    col = [x for x in log if x[2].startswith("/color")]
    check("only the last one is sent", len(col) == 1, len(col))

    print("4. colour, then the scene already playing")
    pg.wait_for_timeout(500)
    del log[:]
    sw.nth(a if pg.evaluate("_appliedSwatch") != a else b).click()
    pg.wait_for_timeout(200)
    t_tap = time.monotonic()
    pg.locator("#scenes #btn-ocean").click()
    pg.wait_for_timeout(400)                   # still well inside the 1s wait
    col = [x for x in log if x[2].startswith("/color")]
    check("the colour went out at the tap, not after the wait",
          len(col) == 1 and col[0][0] - t_tap < 0.3,
          "%d /color, %+.3fs" % (len(col), (col[0][0] - t_tap) if col else 0))
    check("the scene was not re-fired", not any(x[2].startswith("/scene") for x in log),
          [x[2] for x in log])
    pg.wait_for_timeout(1200)
    check("...and no second /color when the wait would have ended",
          len([x for x in log if x[2].startswith("/color")]) == 1, [x[2] for x in log])


def main():
    try:
        from playwright.sync_api import sync_playwright
        from _hermetic import launch_browser
    except ImportError:
        check("playwright is installed", False, "pip install playwright && playwright install chromium")
        sys.exit(1)
    proc = _start_server()
    try:
        with sync_playwright() as p:
            b = launch_browser(p)
            pg = b.new_page(viewport={"width": 1024, "height": 768})
            run(pg)
            b.close()
    finally:
        proc.kill()
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
