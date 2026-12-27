#!/usr/bin/env python3
"""Undo and Done live only in the pinned bar, side by side, Done on the right (2026-12-12).

Static check on ui/index.html (no browser): every <button> labelled Undo or Done is a .bar-undo / .bar-done inside a
.panel-footer or the Admin footer, never loose in a panel body or pinned somewhere else; each such bar holds exactly one
of each, Undo directly before Done as the last two buttons. The Map screens' bars (.mapping-footer) end in the same pair. No button says Cancel (2026-12-27), except the one that
drops a name being typed in the shared channels block.
Then, in headless Chromium: every window's Undo and Done are the same size, on one line, Undo left of Done, and Undo
is greyed until something is undoable.

    python3 hil/test_undo_done_bar.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    html = open(os.environ.get("UI_HTML") or os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    body = html[html.index("<body"):html.index("<script")]      # markup only, not the JS strings
    bars = [m.group(3) for m in re.finditer(r'^( *)<div class="(panel-footer[^"]*)">(.*?)^\1</div>', body, re.S | re.M)]
    a = body.index('<div class="admin-footer">')
    bars.insert(0, body[a:body.index("\n    </div>\n    </div>", a)])      # Admin's own bar wraps its view row
    check("found the 9 bars (8 windows + Admin; Calibrate follow is the 8th window)", len(bars) == 9, str(len(bars)))
    for i, bar in enumerate(bars):
        btns = re.findall(r'<button\b([^>]*)>(.*?)</button>', bar, re.S)
        labels = [re.sub(r"<[^>]+>", "", t).strip() for _, t in btns]
        if "closeHealth()" in bar:          # nothing in Health can be undone (2026-12-27)
            check("Health ends with Done and has no Undo", labels[-1] == "Done" and "Undo" not in labels, str(labels))
            continue
        check("bar %d ends with Undo, Done" % i, labels[-2:] == ["Undo", "Done"], str(labels))
        check("bar %d: Undo and Done classes" % i,
              "bar-undo" in btns[-2][0] and "bar-done" in btns[-1][0])
        check("bar %d: one Undo, one Done" % i, labels.count("Undo") == 1 and labels.count("Done") == 1)
    inbar = set()
    for bar in bars:
        inbar.update(re.findall(r'<button\b[^>]*>\s*(?:Undo|Done)\s*</button>', bar))
    allbtns = re.findall(r'<button\b[^>]*>\s*(Undo|Done)\s*</button>', body)
    loose = []
    for m in re.finditer(r'<button\b[^>]*>\s*(Undo|Done)\s*</button>', body):
        if m.group(0) in inbar:
            continue
        before = body[:m.start()]
        pair = body[before.rfind('<div class="bar-pair">'):].split("</div>")[0]
        if m.group(0) in pair and re.findall(r">\s*(\w+)\s*</button>", pair) == ["Undo", "Done"]:
            continue                                            # the stage screen's own pair
        loose.append(m.group(0)[:80])
    check("no Undo/Done outside a bar ", not loose, str(loose))
    check("no Cancel or Exit button on the page", not re.findall(r'<button\b[^>]*>\s*(?:Cancel|Exit)\s*</button>', body, re.I))
    check("the old top-pinned Undo is gone", "win-undo" not in html and 'id="admin-undo"' not in html)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip the page (no playwright)")
        print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
        return 1 if FAILED else 0
    panels = [("device-filter-modal", "openDeviceFilter()"), ("row-panel-modal", "openRowPanel()"),
              ("favorites-modal", "openFavorites()"), ("audio-modal", "openAudioPanel()"),
              ("pointing-modal", "openPointing()"), ("pt-sheet", "openRoomSheet('rooms')")]
    with sync_playwright() as p:
        b = p.chromium.launch()
        for w, h in [(800, 560), (1194, 834)]:
            pg = b.new_page(viewport={"width": w, "height": h})

            def route(r):
                u = r.request.url
                if u.rstrip("/").endswith(":0") or u.endswith("/"):
                    r.fulfill(status=200, content_type="text/html", body=html)
                else:
                    r.fulfill(status=200, content_type="application/json", body="{}")
            pg.route("**/*", route)
            pg.goto("http://localhost:1/")
            pg.wait_for_timeout(500)
            pg.evaluate("openAdmin()")
            for mid, op in panels + [(None, None)]:
                if op:
                    pg.evaluate(op)
                    pg.wait_for_timeout(120)
                sel = ("#%s " % mid if mid else ".admin-footer ")
                r = pg.evaluate("""(sel) => { const u = document.querySelector(sel + '.bar-undo'), d = document.querySelector(sel + '.bar-done');
                    const a = u.getBoundingClientRect(), c = d.getBoundingClientRect();
                    return {ul: a.left, ur: a.right, dl: c.left, dr: c.right, ut: a.top, dt: c.top, uh: u.offsetHeight, dh: d.offsetHeight,
                            uw: u.offsetWidth, dw: d.offsetWidth, dis: u.disabled, vw: innerWidth}; }""", sel)
                tag = "%dx%d %s" % (w, h, mid or "admin")
                check(tag + " Undo left of Done, one row", r["ur"] <= r["dl"] + 0.5 and abs(r["ut"] - r["dt"]) < 1.5)
                check(tag + " same size, 44px tall or more", abs(r["uh"] - r["dh"]) < 1 and abs(r["uw"] - r["dw"]) < 40 and r["uh"] >= 44,
                      "%.0fx%.0f / %.0fx%.0f" % (r["uw"], r["uh"], r["dw"], r["dh"]))
                check(tag + " Done at the right end", r["dr"] > r["vw"] * 0.6)
                check(tag + " Undo greyed with nothing to undo", r["dis"])
                if mid:
                    pg.evaluate("document.getElementById('%s').classList.add('hidden')" % mid)
            pg.close()
        b.close()
    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
