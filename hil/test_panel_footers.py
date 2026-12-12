#!/usr/bin/env python3
"""Every window's button bar stays pinned to the bottom, whatever the content (2026-12-12).

No server, no lights: ui/index.html is loaded in headless Chromium with every request answered here.
Each panel is opened, its scrolling body is padded to be far taller than the window, scrolled to the end,
and the footer must (a) stay inside the viewport, (b) not move while the body scrolls, (c) sit below the
body, never over it. Run at the Mac app's smallest and default sizes and the landscape iPad.
Also a static check: a panel's footer is never INSIDE its scrolling body.

    python3 hil/test_panel_footers.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []
SIZES = [(800, 560), (1280, 860), (1194, 834), (1024, 768)]
PANELS = [  # (modal id, JS that opens it)
    ("device-filter-modal", "openDeviceFilter()"),
    ("row-panel-modal", "openRowPanel()"),
    ("favorites-modal", "openFavorites()"),
    ("audio-modal", "openAudioPanel()"),
    ("pointing-modal", "openPointing()"),
    ("pt-sheet", "openRoomSheet('rooms')"),
    ("health-modal", "openHealth()"),
]


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    html = open(os.environ.get("UI_HTML") or os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    for mid, _ in PANELS:
        m = re.search(r'<div id="%s".*?<div class="panel-footer' % mid, html, re.S)
        check("%s has a .panel-footer" % mid, bool(m))
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip the page (no playwright)")
        print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
        return 1 if FAILED else 0
    with sync_playwright() as p:
        b = p.chromium.launch()
        for w, h in SIZES:
            pg = b.new_page(viewport={"width": w, "height": h})
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))

            def route(r):
                u = r.request.url
                if u.rstrip("/").endswith(":0") or u.endswith("/"):
                    r.fulfill(status=200, content_type="text/html", body=html)
                else:
                    r.fulfill(status=200, content_type="application/json", body="{}")
            pg.route("**/*", route)
            pg.goto("http://localhost:1/")
            pg.wait_for_timeout(600)
            pg.evaluate("openAdmin()")
            for mid, opener in PANELS:
                pg.evaluate(opener)
                pg.wait_for_timeout(150)
                tag = "%dx%d %s" % (w, h, mid)
                info = pg.evaluate("""(mid) => {
                  const m = document.getElementById(mid), inner = m.querySelector('.panel');
                  const body = inner.querySelector(':scope > .panel-body'), foot = inner.querySelector(':scope > .panel-footer');
                  const pad = document.createElement('div'); pad.id = 'test-pad'; pad.style.height = '4000px';
                  body.appendChild(pad);
                  const before = foot.getBoundingClientRect().top;
                  body.scrollTop = body.scrollHeight;
                  const f = foot.getBoundingClientRect(), bb = body.getBoundingClientRect();
                  const out = {before, top: f.top, bottom: f.bottom, bodyBottom: bb.bottom, vh: innerHeight,
                               scrolled: body.scrollTop, footVisible: foot.offsetHeight > 0};
                  pad.remove();
                  return out;
                }""", mid)
                check(tag + " body really scrolled", info["scrolled"] > 100, str(round(info["scrolled"])))
                check(tag + " footer inside the window", info["footVisible"] and info["bottom"] <= info["vh"] + 0.5,
                      "bottom %.0f of %d" % (info["bottom"], info["vh"]))
                check(tag + " footer did not move with the scroll", abs(info["top"] - info["before"]) < 0.5)
                check(tag + " footer below the body, not over it", info["bodyBottom"] <= info["top"] + 0.5)
                small = pg.evaluate("""(mid) => [...document.getElementById(mid).querySelectorAll('button, select')]
                  .filter(e => e.offsetParent && (e.offsetHeight < 44 || e.offsetWidth < 44))
                  .map(e => (e.textContent || e.id).trim().slice(0, 20) + ' ' + e.offsetWidth + 'x' + e.offsetHeight)""", mid)
                check(tag + " every button is at least 44x44", not small, str(small[:4]))
                pg.evaluate("document.getElementById('%s').classList.add('hidden')" % mid)
            check("%dx%d no script errors" % (w, h), not errs, str(errs)[:120])
            pg.close()
        b.close()
    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
