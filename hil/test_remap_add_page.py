#!/usr/bin/env python3
"""Remap's screen with new wired lights (2026-12-26): tapping an open square adds the picked one.
A throwaway --sim server in headless Chromium; the `remap` block of /state is played by the test.

    python3 hil/test_remap_add_page.py [folder for screenshots]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _hermetic import hermetic_copy                                 # noqa: E402
import test_fog_page as F                                           # noqa: E402

check, SHOTS = F.check, (sys.argv[1] if len(sys.argv) > 1 else None)
REMAP = {"active": True, "phase": "pick", "selected": [], "new_count": 2, "moves": 0, "scanning": True,
         "new_wired": ["dmx:340", "dmx:350"],
         "map": [False, True, False, True, True, True, True, True, True, True, False, True]}
POSTS = []


def state(route):
    body = route.fetch().json()
    body["remap"] = REMAP
    route.fulfill(json=body)


def remap_post(route):
    path, body = route.request.url.split("/remap/")[1], json.loads(route.request.post_data or "{}")
    POSTS.append((path, body))
    if path == "add":
        REMAP["map"][body["to"]] = True
        REMAP["new_wired"].remove(body["addr"])
        REMAP["new_count"] -= 1
        REMAP["moves"] += 1
    route.fulfill(json={"ok": True})


def main():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        proc = F.start(hermetic_copy())
        try:
            errors = []
            pg = b.new_page(viewport={"width": 1194, "height": 834})
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.route("**/state*", state)
            pg.route("**/remap/*", remap_post)
            pg.goto(F.URL)
            pg.wait_for_selector("#remap-overlay:not(.hidden) .open-spot")
            say = lambda: pg.inner_text("#remap-instruction")
            tap = lambda n: pg.locator("#remap-stage-area .mapping-dot").nth(n).dispatch_event("pointerdown")
            check("says which light goes where", say() == "Tap an open square for Swivel 340", say())
            check("three open squares, no Place button",
                  pg.locator(".open-spot").count() == 3 and pg.is_disabled("#remap-undo-btn") and not pg.is_visible("#remap-place-btn"))
            if SHOTS:
                pg.screenshot(path=os.path.join(SHOTS, "remap-add.png"))
            pg.click("text=Swivel 350")
            pg.wait_for_function("document.getElementById('remap-instruction').textContent.includes('350')")
            tap(0)
            pg.wait_for_function("document.getElementById('remap-instruction').textContent.includes('340')")
            check("the picked one is added", POSTS == [("add", {"addr": "dmx:350", "to": 0})], POSTS)
            pg.wait_for_function("document.querySelectorAll('.open-spot').length === 2")
            tap(1)
            pg.wait_for_function("document.getElementById('remap-instruction').textContent.startsWith('Now tap')")
            check("tapping a light still moves it", len(POSTS) == 1, say())
            tap(1)
            pg.wait_for_function("document.getElementById('remap-instruction').textContent.includes('340')")
            tap(2)
            pg.wait_for_function("document.getElementById('remap-instruction').textContent.startsWith('Tap the light')")
            check("the last one too, then back to moving", POSTS[-1] == ("add", {"addr": "dmx:340", "to": 2})
                  and not pg.locator(".remap-new-light").count() and pg.is_enabled("#remap-undo-btn"), POSTS)
            check("no page errors", not errors, errors)
        finally:
            F.stop(proc)
            b.close()
    print("ALL OK" if not F.FAILED else "FAILED: %s" % ", ".join(F.FAILED))
    return 1 if F.FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
