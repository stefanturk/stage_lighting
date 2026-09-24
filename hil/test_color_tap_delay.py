#!/usr/bin/env python3
"""A colour tap waits ~0.2s before reaching the lights; a scene tap inside that wait takes it.

Asked for 2026-09-23: "When you press a color, wait a short delay (like 0.2 seconds) before
actually changing the color. This is so that someone can choose a color and then another scene
without changing the color of the first scene."

Driven in WebKit (Safari's engine) against a --sim server, watching the page's own requests:
  1. A colour tap alone sends /color about 200ms later, not at once.
  2. Colour then scene within the wait: no /color reaches the server before /scene, and the new
     scene opens in the new colour.
  3. Two colour taps inside the wait send only the second.

    python3 hil/test_color_tap_delay.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
        [sys.executable, "-u", os.path.join(ROOT, "stage_lighting.py"),
         "--sim", "4x15,8x1", "--port", str(PORT), "--strip-workers", "0"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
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
    pg.wait_for_timeout(600)
    col = [x for x in log if x[2].startswith("/color")]
    dt = (col[0][0] - t0) if col else -1
    check("exactly one /color goes out", len(col) == 1, len(col))
    check("...about 200ms after the tap, not at once", 0.15 <= dt <= 0.5, "%.3fs" % dt)

    print("2. colour, then a scene inside the wait")
    pg.evaluate("setScene('chase', true)")
    pg.wait_for_timeout(800)
    del log[:]
    sw.nth(b).click()
    pg.wait_for_timeout(100)                   # well inside the 200ms wait
    t_scene = time.monotonic()
    pg.locator("#scenes #btn-ocean").click()
    pg.wait_for_timeout(1200)
    paths = [x[2].split("?")[0] for x in log if x[2].startswith(("/color", "/scene"))]
    first_scene = paths.index("/scene/ocean") if "/scene/ocean" in paths else len(paths)
    check("the scene went out", "/scene/ocean" in paths, paths)
    # One /color is allowed, and expected: setScene sends the unapplied colour immediately
    # before /scene (awaited), so it lands on the NEW scene. What must not happen is a /color
    # going out on its own and recolouring chase first — i.e. from the delayed timer.
    col = [x for x in log if x[2].startswith("/color")]
    check("the colour went out once, as part of the scene press", len(col) == 1,
          [x[2] for x in log])
    check("no /color left before the scene was pressed (the old scene kept its colour)",
          col and col[0][0] >= t_scene, "/color %+.3fs from the scene press" % (
              (col[0][0] - t_scene) if col else 0))
    check("...it went right before the scene, not 200ms after the colour tap",
          col and paths.index("/color") == first_scene - 1, paths)
    st = _get("/state")
    want = pg.evaluate("[PRESETS[%d].r, PRESETS[%d].g, PRESETS[%d].b]" % (b, b, b))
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
    pg.wait_for_timeout(600)
    col = [x for x in log if x[2].startswith("/color")]
    check("only the last one is sent", len(col) == 1, len(col))


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        check("playwright is installed", False, "pip install playwright && playwright install webkit")
        sys.exit(1)
    proc = _start_server()
    try:
        with sync_playwright() as p:
            b = p.webkit.launch()
            pg = b.new_page(viewport={"width": 1024, "height": 768})
            run(pg)
            b.close()
    finally:
        proc.kill()
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
