#!/usr/bin/env python3
"""Audio > Channels (2026-12-02, group 3 step 4): the shared audio map's screen in the lights page.

No server, no lights: ui/index.html is loaded in headless Chromium and EVERY request is answered here (a fake /audio_map
with rev checks, a fake /audio_devices, empty answers for the rest), so nothing can reach the rig. Checks:
- the channels-ui block is the same as video_streamer's (both apps show the same screen);
- the Channels tab opens on the map and the cards plugged in now;
- a move, a kick pick and a card pick are POSTed to /audio_map with the rev they were based on;
- the names typed in the map are the names the rest of the page shows.

    python3 hil/test_channels_tab.py
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import audio_map as am                                             # noqa: E402

FAILED = []
BLOCK = re.compile(r"// ==== channels-ui:.*?// ==== end channels-ui ====\n", re.S)


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def block(path):
    with open(path, encoding="utf-8") as f:
        m = BLOCK.search(f.read())
    return m.group(0) if m else None


def main():
    print("one screen in both apps")
    page_path = os.path.join(ROOT, "ui", "index.html")
    video = os.path.join(os.path.dirname(ROOT), "video_streamer", "vsapp", "ui", "index.html")
    if os.path.exists(video):
        check("the channels-ui block matches video_streamer's", block(page_path) == block(video))
    else:
        print("  skip (no video_streamer checkout beside this one)")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip the page (no playwright)")
        return 1 if FAILED else 0

    m = am.defaults(); m["rev"] = 5
    m["names"] = {"31": "Ipod L", "11": "Guit1"}      # the defaults are neutral now ("Ch 1"); this test wants a known set
    m["roles"]["beat"] = [1, 10]                        # (kick on 1, snare on 10)
    srv = {"map": m, "posts": []}
    devices = {"available": True, "listed": True, "preferred": "", "in_use": "", "enabled": True, "problems": [],
               "cards": [{"name": "Ui24", "channels": 32, "preferred": False, "in_use": True},
                         {"name": "Scarlett 2i2 USB", "channels": 2, "preferred": False, "in_use": False}]}
    html = open(page_path, encoding="utf-8").read()

    def handle(route):
        req = route.request
        path = "/" + req.url.split("://", 1)[1].split("/", 1)[1] if "://" in req.url else req.url
        path = path.split("?")[0]
        if path in ("/", "/index.html"):
            return route.fulfill(status=200, content_type="text/html", body=html)
        if path == "/audio_map" and req.method == "GET":
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"available": True, "map": srv["map"], "problems": [], "note": ""}))
        if path == "/audio_map" and req.method == "POST":
            body = json.loads(req.post_data)
            srv["posts"].append(body)
            if body["rev"] != srv["map"]["rev"]:
                return route.fulfill(status=409, content_type="application/json", body=json.dumps({"map": srv["map"], "error": "x"}))
            new = dict(body["map"]); new["rev"] = body["rev"] + 1
            srv["map"] = new
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"map": new, "applied": {}}))
        if path == "/audio_devices":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(devices))
        if path == "/state":
            return route.fulfill(status=200, content_type="application/json", body="{}")
        return route.fulfill(status=404, body="")

    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("dialog", lambda d: d.accept())
        pg.route("**/*", handle)
        pg.goto("http://lights.test/")
        pg.wait_for_function("typeof ChannelsUI === 'object' && typeof setAudioTab === 'function'")

        print("the Inputs tab")
        check("Inputs is the first tab", pg.evaluate("document.querySelector('.page-actions .audio-tab').id") == "audio-tab-ch"
              and pg.inner_text("#audio-tab-ch") == "Inputs")
        pg.evaluate("openAudioPanel(); setAudioTab('ch')")
        pg.wait_for_selector("#ch-ui .chgrp")
        check("two groups: Mixes and Instruments", pg.locator("#ch-ui .chgrp span").all_inner_texts() == ["▸ Mixes (10)", "▸ Instruments (22)"],
              "%s" % pg.locator("#ch-ui .chgrp span").all_inner_texts())
        check("the description, word for word", "Configure audio interface monitor mix and/or input channels to be used for beat "
              "detection and auto-dim, mic light, and video too. Tap a channel to change how its treated" in pg.inner_text("#ch-ui"))
        check("the tags are explained", "Kick and Snare: beat detection · Drum: video angle choices" in pg.inner_text("#ch-ui"))
        check("the card picker lists the cards plugged in now", pg.locator("#ch-ui [data-card] option").count() == 2)
        check("the other view (Mic Light Config) is hidden", pg.is_hidden("#audio-sec-mic")
              and pg.query_selector("#audio-sec-bpm") is None)
        pg.click("#ch-ui [data-grp=inputs]")
        pg.click("#ch-ui [data-ch='25']")
        pg.click("#ch-ui [data-act=kick]")
        pg.wait_for_function("document.querySelector('#ch-ui .chmsg').innerText.includes('Kick/snare is now')")
        check("a kick pick is POSTed with its rev", srv["posts"] and srv["posts"][-1]["rev"] == 5
              and srv["posts"][-1]["map"]["roles"]["beat"] == [25, 10], "%s" % (srv["posts"][-1:] and srv["posts"][-1]["map"]["roles"]))
        check("...and the page's kick/snare follow", pg.evaluate("beatChannels") == [25, 10], "%s" % pg.evaluate("beatChannels"))
        pg.click("#ch-ui [data-act=move]")
        pg.wait_for_function("document.querySelector('#ch-ui .chmsg').innerText.includes('moved')")
        check("a move is POSTed on top of the last save", srv["posts"][-1]["rev"] == 6 and 25 in srv["map"]["groups"]["mixes"])
        pg.select_option("#ch-ui [data-card]", "1")
        pg.wait_for_function("document.querySelector('#ch-ui .chmsg').innerText.includes('Switching')")
        check("a card pick is POSTed as the preferred card", srv["posts"][-1]["map"]["device"] == "Scarlett 2i2 USB")

        print("names")
        check("the map's names are the page's names", pg.evaluate("deskName(31)") == "Ipod L" and pg.evaluate("deskName(11)") == "Guit1",
              "%s %s" % (pg.evaluate("deskName(31)"), pg.evaluate("deskName(11)")))
        check("a channel the map leaves unnamed has no name (one list: the map's)", pg.evaluate("deskName(1)") == "")
        pg.evaluate("_useAudioMap(Object.assign({}, _audioMap, {in_use: 'Scarlett 2i2 USB', names: {}}))")
        check("another card: no mixer names", pg.evaluate("deskName(1)") == "")
        pg.evaluate("_useAudioMap(Object.assign({}, _audioMap, {in_use: '', channels: 32, names: {'9': 'Mon7', '10': 'Mon8'}})); beatChannels = [9, 10]")
        pg.evaluate("setAudioTab('mic')")
        check("back to Mic Light Config hides Inputs", pg.is_hidden("#audio-sec-ch") and not pg.is_hidden("#audio-sec-mic"))
        check("Mic Light Config says kick/snare, read only", pg.inner_text("#beat-roles-line") == "Kick: 9 Mon7 · Snare: 10 Mon8"
              and pg.locator("#audio-sec-mic select").count() == 0, pg.inner_text("#beat-roles-line"))
        pg.click("#beat-roles button")
        check("Change › opens Inputs", not pg.is_hidden("#audio-sec-ch"))
        check("no errors on the page", not errors, "%s" % errors[:3])
        b.close()

    print("PASS" if not FAILED else "FAILED: %s" % FAILED)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
