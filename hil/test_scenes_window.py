#!/usr/bin/env python3
"""The Scenes window (once "Favorites"), the two swapped switches and the 11-channel box, on the real page (2026-12-28).
No server, no lights: every request is answered here, in headless Chromium.

    python3 hil/test_scenes_window.py [folder for screenshots]
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "hil"))
from _hermetic import launch_browser                               # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip the page (no playwright)")
        return 0
    html = open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    posts, fine = [], [False]

    def settings():
        return {"dmx_enabled": True, "dmx_wheel_on": True, "dmx_wheel_count": 2, "dmx_wheel_max": 4, "dmx_wheel_fine": fine[0],
                "dmx_wheel_addresses": [340, 351, 362, 460] if fine[0] else [340, 350, 360, 370],
                "dmx_on_map": [340, 351] if fine[0] else [340, 350]}

    def route(r):
        u, q = r.request.url, r.request
        path = u.split("localhost:1", 1)[-1]
        if q.method == "POST":
            posts.append(path)
            if path == "/settings" and "dmx_wheel_fine" in (q.post_data or ""):
                fine[0] = json.loads(q.post_data)["dmx_wheel_fine"]
        if path == "/":
            r.fulfill(status=200, content_type="text/html", body=html)
        else:
            r.fulfill(status=200, content_type="application/json", body=json.dumps(settings() if path == "/settings" else {}))

    with sync_playwright() as p:
        b = launch_browser(p)
        pg = b.new_page(viewport={"width": 1194, "height": 834})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.route("**/*", route)
        pg.goto("http://localhost:1/")
        pg.wait_for_timeout(600)
        order = pg.evaluate("""() => ['front-white-block', 'mic-light-block'].map(i =>
            document.getElementById(i).getBoundingClientRect()).map(r => [r.top, r.left])""")
        check("Front White now comes before Mic Light", order[0] < order[1], order)

        def hold(sel):
            n = len(posts)
            box = pg.locator(sel).bounding_box()
            pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            pg.mouse.down()
            pg.wait_for_timeout(1200)
            pg.mouse.up()
            pg.wait_for_timeout(200)
            return [x for x in posts[n:] if x.startswith("/scene/")]
        got = hold("#btn-all")
        check("holding a button on the main page still does the swivels' X", got and "held=1" in got[0], got)

        if len(sys.argv) > 1:
            pg.screenshot(path=os.path.join(sys.argv[1], "main.png"))
        pg.evaluate("openAdmin()")
        check("the Admin button says Scenes", pg.locator("#favorites-toggle-btn").inner_text().strip().lower() == "scenes")
        pg.evaluate("openFavorites()")
        pg.wait_for_timeout(200)
        check("so does the window", pg.locator("#favorites-modal h3").first.inner_text().strip().lower() == "scenes")
        seen = pg.locator("#favorites-modal").inner_text().lower()
        check("the word Favorites is gone from it", "favorite" not in seen)
        got = hold("#favorites-grid .sb >> nth=0")
        check("holding a scene there shows it without the X", got and "instant=1" in got[0] and "held=1" not in got[0], got)
        if len(sys.argv) > 1:
            pg.screenshot(path=os.path.join(sys.argv[1], "scenes.png"))
        pg.evaluate("closeFavorites(); openDeviceFilter()")
        pg.wait_for_timeout(400)
        hint = lambda: pg.locator("#dmx-wheel-hint").inner_text()
        check("Devices starts in 9-channel mode", "9-channel" in hint() and "A350" in hint(), hint())
        pg.evaluate("document.getElementById('dmx-wheel-fine').scrollIntoView({block: 'center'})")
        pg.locator("#dmx-wheel-fine").check(force=True)
        pg.wait_for_timeout(400)
        check("ticking 11-channel shows the new addresses", "11-channel" in hint() and "A351" in hint() and "A350" not in hint(), hint())
        wide = pg.evaluate("""() => { const r = document.getElementById('dmx-wheel-fine').closest('.device-item');
            return [r.scrollWidth, r.clientWidth, r.getBoundingClientRect().height]; }""")
        check("the row still fits", wide[0] <= wide[1] + 1, wide)
        if len(sys.argv) > 1:
            pg.screenshot(path=os.path.join(sys.argv[1], "devices.png"))
        check("no page errors", not errs, errs[:2])
        b.close()
    print("FAILED: %s" % FAILED if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
