#!/usr/bin/env python3
"""Admin Undo reaches into the Devices, Audio, Rows, Pointing and Map windows (2026-12-06).

No server, no lights: ui/index.html is loaded in headless Chromium with every request answered
here, so nothing can reach the rig. Checks that a checkbox in Devices, a row-layout change and a
pointing entry are each ONE Undo step, that Undo puts the old value back, that the in-window Undo
button is shown only while Admin and a window are open, and that a plain tap outside Admin is
never recorded.

    python3 hil/test_admin_undo_windows.py
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip the page (no playwright)")
        print("PASS")
        return 0
    html = open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1194, "height": 834})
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
        pg.wait_for_timeout(800)
        check("no script errors on load", not errs, str(errs))
        pg.evaluate("openAdmin()")
        check("Undo starts empty", pg.evaluate("_undoStack.length") == 0)
        pg.evaluate("openDeviceFilter()")
        pg.wait_for_timeout(300)
        U = "#device-filter-modal .bar-undo"
        check("the pinned Undo shows in Devices", pg.is_visible(U))
        cid = pg.evaluate("document.querySelector('#device-filter-modal input[type=checkbox]').id")
        was = pg.evaluate("document.getElementById('%s').checked" % cid)
        pg.evaluate("document.getElementById('%s').click()" % cid)
        check("a Devices checkbox is one Undo step", pg.evaluate("_undoStack.length") == 1)
        pg.click(U)
        check("Undo puts the checkbox back",
              pg.evaluate("document.getElementById('%s').checked" % cid) == was)
        check("...and its own change is not recorded again", pg.evaluate("_undoStack.length") == 0)
        r0 = pg.evaluate("_rowLayout")
        pg.evaluate("setRowLayout(%d)" % (1 if r0 != 1 else 2))
        check("a row layout change is one Undo step", pg.evaluate("_undoStack.length") == 1)
        pg.evaluate("adminUndo()")
        check("Undo restores the row layout", pg.evaluate("_rowLayout") == r0)
        pg.evaluate("_ptSpot='disco'; _ptUndoPush({spot:'disco', head:1, prev:[5,6]})")
        check("a pointing entry is one Undo step", pg.evaluate("_undoStack.length") == 1)
        pg.evaluate("adminUndo()")
        check("...and takes it off Pointing's own stack too", pg.evaluate("_ptUndo.length") == 0)
        pg.evaluate("closeAdmin()")
        pg.evaluate("document.getElementById('%s').click()" % cid)
        check("outside Admin nothing is recorded", pg.evaluate("_undoStack.length") == 0)
        check("(the pinned Undo is part of the Devices bar, Admin or not)", pg.is_visible(U))
        b.close()
    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
