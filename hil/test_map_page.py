#!/usr/bin/env python3
"""Devices > Find lights and the Map screen (2026-12-27), on the real page and a throwaway --sim server whose
Wi-Fi search is faked: two new bulbs and a new strip turn up one by one.

    python3 hil/test_map_page.py [folder for screenshots]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _hermetic import hermetic_copy, launch_browser                 # noqa: E402
import test_fog_page as F                                           # noqa: E402

F.PORT, F.URL = 9148, "http://127.0.0.1:9148"      # not the fog test's, they may run side by side
check, SHOTS, req = F.check, (sys.argv[1] if len(sys.argv) > 1 else None), F.req
BULB1, BULB2, STRIP = "127.0.0.201", "127.0.0.202", "127.0.0.203"
FAKE = '''

def discover_govee_until(stop, hint_ips=None, on_found=None, **k):
    found = []
    for ip, sku in (("%s", "H14A1"), ("%s", "H14A1"), ("%s", "H619Z")):
        if stop.wait(0.5):
            break
        _last_scan_devices[ip] = sku
        _last_scan_ids[ip] = "SERIAL-" + ip
        found.append(ip)
        if on_found:
            on_found(found)
    stop.wait(20)
    return found
''' % (BULB1, BULB2, STRIP)


def main():
    from playwright.sync_api import sync_playwright
    prog = hermetic_copy()
    here = os.path.dirname(prog)
    with open(os.path.join(here, "parts", "10_history_and_bridge.py"), "a") as f:
        f.write(FAKE)
    saved = lambda: json.load(open(os.path.join(here, "settings.json")))
    with sync_playwright() as p:
        b = launch_browser(p)
        proc = F.start(prog)
        try:
            errors = []
            pg = b.new_page(viewport={"width": 1194, "height": 834})
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(F.URL)
            shot = lambda n: SHOTS and pg.screenshot(path=os.path.join(SHOTS, n + ".png"))
            text = lambda sel: pg.inner_text(sel)
            until = lambda js: pg.wait_for_function(js, timeout=8000)
            says = lambda t: until("document.getElementById('remap-instruction').textContent.includes(%s)" % json.dumps(t))
            dots = pg.locator("#remap-stage-area .mapping-dot")
            tap = lambda n: dots.nth(n).dispatch_event("pointerdown")
            remap = lambda: req("/state")["remap"]
            pg.wait_for_timeout(1200)
            req("/scene/ocean", {})
            scene = lambda: req("/state")["scene"]

            print("Devices")
            pg.evaluate("openAdmin(); openDeviceFilter()")
            pg.click("#find-btn")
            until("document.getElementById('find-status').textContent.includes('3 found')")
            until("document.querySelectorAll('.device-new').length === 2")
            check("the list fills in while it searches, new ones tagged",
                  pg.locator(".device-new").all_inner_texts() == ["2 not on the map yet", "not on the map yet"] and text("#find-btn") == "Stop searching",
                  (pg.locator(".device-new").all_inner_texts(), text("#find-btn")))
            shot("devices-find")
            pg.click("#find-btn")
            until("document.getElementById('find-btn').textContent === 'Find lights'")
            check("Stop keeps what it found, the show plays on", "3 found" in text("#find-status") and scene() == "ocean", text("#find-status"))
            pg.evaluate("closeDeviceFilter()")

            print("Map")
            n0 = len(req("/state")["remap"]["map"])
            pg.click("#map-btn")
            pg.wait_for_selector("#remap-overlay:not(.hidden)")
            check("opens on the stage, no searching", dots.count() == n0 and not pg.is_visible("#mapping-overlay")
                  and not req("/state")["find"]["searching"])
            chips = pg.locator(".remap-new-light")
            until("document.querySelectorAll('.remap-new-light').length === 3")
            check("a button for each new light", len(set(chips.all_inner_texts())) == 3, chips.all_inner_texts())
            check("a wireless one is not taken for granted", not pg.locator(".open-spot").count(), text("#remap-instruction"))
            shot("map-new")
            tap(0)                      # make room: light 1 goes, so there is an open square
            # light 1 is a strip: once the server answers, its text is about its ends, and a fast answer skips "light 1"
            until("/light 1|Green is the start/.test(document.getElementById('remap-instruction').textContent)")
            pg.wait_for_timeout(500)
            check("a tapped light is shown on the stage", (remap()["picked"] or {}).get("index") == 0, remap()["picked"])
            tap(0)
            says("Pick a new light")
            pg.wait_for_timeout(300)
            check("tapping it again lets it go", remap()["picked"] is None, remap()["picked"])
            full = req("/state")["remap"]["map"]
            opened = [i for i, x in enumerate(full) if not x]
            if not opened:
                print("  (the practice stage is full: start over with more squares)")

            print("Start over")
            pg.click("#map-start-over-btn")
            check("asks first", pg.is_visible("#pr-confirm") and remap()["active"])
            pg.click("#pr-no")
            check("No changes nothing", remap()["active"] and req("/state")["remap"]["map"] == full)
            pg.click("#map-start-over-btn")
            pg.click("#pr-yes")
            pg.wait_for_selector("#grid-config-panel:not(.hidden)")
            check("goes straight to the squares, with the new lights counted",
                  req("/state")["mapping"]["found_count"] == sum(full) + 3 and scene() == "ocean", text("#mapping-progress"))
            check("Simulate is here", pg.is_visible("#mapping-simulate-btn"))
            shot("start-over")
            pg.click("#mapping-overlay .bar-done")
            pg.wait_for_selector("#mapping-overlay", state="hidden")
            check("Done there keeps the old map", req("/state")["remap"]["map"] == full and scene() == "ocean")
            check("no page errors", not errors, errors)
            pg.close()
        finally:
            F.stop(proc)

        # The same rig with four open squares at the end.
        with open(os.path.join(here, "parts", "10_history_and_bridge.py"), "a") as f:
            f.write("\nTEST_OPEN_SQUARES = 4\n")
        with open(os.path.join(here, "parts", "22_http_server.py"), "a") as f:
            f.write('''

def _test_grow():
    import time as _t
    while _engine_ref[0] is None or not _engine_ref[0].light_map:
        _t.sleep(0.05)
    e = _engine_ref[0]
    e._air_relayout(lambda: (setattr(e, "light_map", list(e.light_map) + [None] * TEST_OPEN_SQUARES),
                             e.virtual.resize(len(e.light_map)), e._resolve_seg_counts(), e._build_slots()))
threading.Thread(target=_test_grow, daemon=True).start()
''')
        proc = F.start(prog)
        try:
            errors = []
            pg = b.new_page(viewport={"width": 1194, "height": 834})
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(F.URL)
            dots = pg.locator("#remap-stage-area .mapping-dot")
            pg.wait_for_timeout(1500)
            req("/scene/ocean", {})
            req("/find/start", {})
            pg.wait_for_timeout(2000)
            req("/find/stop", {})
            print("Placing")
            pg.evaluate("openAdmin()")
            pg.click("#map-btn")
            until("document.querySelectorAll('.remap-new-light').length === 3")
            m = remap()["map"]
            free = [i for i, x in enumerate(m) if not x]
            check("four open squares", len(free) == 4, free)
            chips = pg.locator(".remap-new-light")
            chips.nth(0).click()
            says("blinking")
            pg.wait_for_timeout(400)
            check("picking a wireless light blinks it, the show plays on", remap()["picked"]["addr"] == BULB1 and scene() == "ocean", remap()["picked"])
            shot("map-blink")
            tap(free[0])
            until("document.querySelectorAll('.remap-new-light').length === 2")
            pg.wait_for_timeout(500)
            check("it is on the map, and let go", remap()["map"][free[0]] and remap()["picked"] is None)
            pg.locator(".remap-new-light", has_text="H619Z").click() if pg.locator(".remap-new-light", has_text="H619Z").count() else chips.nth(1).click()
            says("blinking")
            tap(free[1])
            says("Green is the start")
            pg.wait_for_selector("#remap-flip-btn:visible")
            segs = int(pg.input_value("#remap-seg-count"))
            check("a new strip stays picked, with Flip and its length", remap()["picked"]["strip"] and segs > 1, remap()["picked"])
            shot("map-strip")
            d = lambda: saved().get("strip_dir", {}).get(str(free[1]))
            was = d()
            pg.click("#remap-flip-btn")
            pg.wait_for_timeout(700)
            check("Flip turns it round and saves", (was, d()) == (1, -1), (was, d()))
            pg.click("#remap-light-controls button[aria-label='One fewer segment']")
            pg.wait_for_timeout(900)
            check("the length is saved for its type, still picked", saved()["sku_segments"].get("H619Z") == segs - 1
                  and remap()["picked"]["segments"] == segs - 1, remap()["picked"])
            tap(free[2])
            pg.wait_for_timeout(900)
            check("moving it keeps its direction and its pick", saved()["strip_dir"].get(str(free[2])) == -1
                  and str(free[1]) not in saved()["strip_dir"] and remap()["picked"]["index"] == free[2], saved()["strip_dir"])
            pg.click("#remap-undo-btn")
            pg.wait_for_timeout(700)
            check("Undo puts it back", saved()["strip_dir"].get(str(free[1])) == -1 and remap()["picked"] is None)
            pg.click("#remap-undo-btn")
            pg.wait_for_timeout(700)
            check("...and once more takes it off", not remap()["map"][free[1]] and len(remap()["new"]) == 2
                  and str(free[1]) not in saved()["strip_dir"], saved()["strip_dir"])
            check("the scene never stopped", scene() == "ocean")
            pg.click("#remap-overlay .bar-done")
            pg.wait_for_selector("#remap-overlay", state="hidden")

            print("the other menus")
            menu = [t.strip() for t in pg.locator(".admin-footer button").all_inner_texts()]
            check("Rooms instead of Saving", "rooms" in " ".join(menu).lower() and "saving" not in " ".join(menu).lower(), menu)
            pg.click("#saving-btn")
            pg.click("#pr-reset-tab")
            check("Reset all is inside Rooms, audio left unticked", pg.is_visible("#pr-reset-box")
                  and pg.evaluate("_prParts.audio") is False)
            pg.click("#pt-sheet .bar-done")
            check("Done goes back to Rooms", pg.is_visible("#pr-rooms-box") and not pg.is_visible("#pr-reset-box"))
            shot("rooms")
            pg.click("#pt-sheet .bar-done")
            pg.click("#health-btn")
            pg.click("#signals-btn")
            check("Signal opens over Health", pg.is_visible("#signal-modal") and pg.evaluate(
                "document.elementFromPoint(innerWidth/2, innerHeight/2).closest('#signal-modal') !== null"))
            pg.evaluate("closeSignalModal()")
            shot("health")
            check("no page errors", not errors, errors)
        finally:
            F.stop(proc)
            b.close()
    print("ALL OK" if not F.FAILED else "FAILED: %s" % ", ".join(F.FAILED))
    return 1 if F.FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
