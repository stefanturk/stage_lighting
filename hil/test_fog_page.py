#!/usr/bin/env python3
"""The fog machine's screen (2026-12-26) against a throwaway --sim server in headless Chromium:
nothing of it shows until it is ticked; the tank arms, fogs, follows the finger and stops on
release or at the longest hold; sliders and switches are saved.

    python3 hil/test_fog_page.py [folder for screenshots]
"""
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _hermetic import hermetic_copy                                 # noqa: E402

PORT = 9147
URL = "http://127.0.0.1:%d" % PORT
SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def req(path, body=None):
    r = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=10) as f:
        return json.loads(f.read())


def start(prog, spec="1x45,3x15,8x1,2xdmx,2xhead"):
    proc = subprocess.Popen([sys.executable, prog, "--sim", spec, "--port", str(PORT)],
                            cwd=os.path.dirname(prog), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(200):
        try:
            st = req("/state")
            if st["dmx_count"] != 2:        # a bad spec falls back to a real DMX output: never test on that
                proc.kill()
                raise SystemExit("the simulated rig did not load")
            return proc
        except OSError:
            time.sleep(0.1)
    proc.kill()
    raise SystemExit("server never answered")


def stop(proc):
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(6)
    except subprocess.TimeoutExpired:
        proc.kill()


def main():
    from playwright.sync_api import sync_playwright
    prog = hermetic_copy()
    settings = os.path.join(os.path.dirname(prog), "settings.json")
    with sync_playwright() as p:
        b = p.chromium.launch()
        proc = start(prog)
        try:
            pg = b.new_page(viewport={"width": 1194, "height": 834})
            pg.goto(URL)
            pg.wait_for_timeout(1500)
            check("no fog machine: no main screen switch", not pg.is_visible("#fog-auto-block"))
            pg.evaluate("openAdmin()")
            check("no fog machine: nothing in Admin", not pg.is_visible("#fog-section"))
            check("then Scenes sits on the left", pg.evaluate("!!document.querySelector('#admin-side #admin-scenes')"))
            if SHOTS:
                pg.wait_for_timeout(400)
                pg.screenshot(path=os.path.join(SHOTS, "admin-nofog.png"))
            pg.evaluate("openDeviceFilter()")
            pg.wait_for_timeout(600)
            check("Devices hides the row until you say you own one", not pg.is_visible("#dmx-fog-on"))
            pg.evaluate("setMyLight('fog', true)")
            pg.wait_for_timeout(200)
            pg.check("#dmx-fog-on", force=True)
            pg.wait_for_timeout(600)
            check("ticking it shows the address", "440" in pg.inner_text("#dmx-fog-hint"))
            check("and is saved", json.load(open(settings))["dmx"]["fog"]["on"] is True)
        finally:
            stop(proc)

        proc = start(prog)          # a --sim rig keeps its own DMX setup until it restarts
        try:
            errors = []
            pg.close()
            pg = b.new_page(viewport={"width": 1194, "height": 834})
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(URL)
            pg.wait_for_selector("#fog-auto-block:not(.hidden)")
            check("main screen switch shows, off", not pg.is_checked("#fog-auto-toggle"))
            shot = lambda name: SHOTS and pg.screenshot(path=os.path.join(SHOTS, name + ".png"))
            shot("main")
            check("all the main switches fit on their row, every one showing", pg.evaluate("""() => {
                const row = document.querySelector('.switch-row'), hid = [...row.children].filter(e => e.classList.contains('hidden'));
                const old = [...row.children].map(e => e.style.display);
                [...row.children].forEach(e => e.style.setProperty('display', 'flex', 'important'));
                const k = [...row.children].map(e => e.getBoundingClientRect());
                const ok = row.scrollWidth <= row.clientWidth + 1 && k.every((r, i) => !i || r.left >= k[i-1].right - 1);
                [...row.children].forEach((e, i) => { e.style.display = old[i]; });
                return ok && k.length === 8; }"""))
            pg.evaluate("setFog({auto: true})")
            pg.wait_for_timeout(500)
            check("the switch turns auto fog on", req("/state")["fog"]["auto"] is True)
            pg.evaluate("openAdmin()")
            pg.wait_for_timeout(400)
            shot("admin")
            check("Admin's meters are titled", pg.inner_text(".admin-side .admin-sect").lower() == "audio inputs")
            check("a row for each kind of light in the rig", [pg.is_visible("#bri-%s-row" % k) for k in
                  ("bulb", "strip", "dmx", "head", "hex")] == [True, True, True, True, False])
            fits = """(sel) => [...document.querySelectorAll(sel)].filter(e => e.offsetParent).every(c => {
                const r = c.getBoundingClientRect(), f = document.querySelector('.admin-footer').getBoundingClientRect();
                return r.bottom <= f.top + 1 && [...c.querySelectorAll('*')].filter(e => e.offsetParent).every(e => {
                    const q = e.getBoundingClientRect(); return q.right <= r.right + 1 && q.bottom <= r.bottom + 1; }); })"""
            check("every card fits: nothing cut off or behind the buttons", pg.evaluate(fits, ".admin-card"))
            pg.locator("#fog-tank").scroll_into_view_if_needed()
            box = pg.locator("#fog-tank").bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.8
            fog = lambda: req("/state")["fog"]
            pg.mouse.move(x, y)
            pg.mouse.down()
            pg.wait_for_timeout(500)
            pg.mouse.up()
            pg.wait_for_timeout(300)
            check("a short tap makes no fog", fog()["last_ago_s"] is None)
            pg.mouse.down()
            pg.wait_for_timeout(1500)
            read, pct = (lambda: pg.inner_text("#fog-read")), (lambda: pg.inner_text("#fog-pct"))
            low = pg.locator(".fog-core").bounding_box()["y"]
            check("held a second: fogging, at the weakest", fog()["firing"] and pct() == "Weakest", pct())
            check("the seconds count up", 0.3 <= float(read().rstrip("s")) <= 2.5, read())
            shot("fog-low")
            pg.mouse.move(x, y - 85, steps=4)
            pg.wait_for_timeout(250)
            half = pct()
            mid = pg.locator(".fog-core").bounding_box()["y"]
            pg.mouse.move(x, y - 400, steps=4)
            pg.wait_for_timeout(300)
            check("sliding up cranks it to full", half in ("Soft", "Strong") and pct() == "Max", half)
            check("the knob rides up with the finger", low > mid > pg.locator(".fog-core").bounding_box()["y"])
            shot("gopher")
            pg.mouse.up()
            pg.wait_for_timeout(300)
            check("letting go stops it", not fog()["firing"] and read() == "HOLD" and pct() == "")
            pg.mouse.move(x, y)
            pg.mouse.down()
            pg.wait_for_timeout(1300)
            pg.route("**/fog", lambda r: r.fulfill(json={"fog": False, "why": "max"}))      # its 30 s stop
            pg.wait_for_timeout(900)
            check("the server's safety stop: stopped, says FULL", not fog()["firing"] and read() == "FULL", read())
            pg.unroute("**/fog")
            pg.mouse.up()

            def slide(key, pos):
                pg.evaluate("""([k, p]) => { const e = document.querySelector(`[data-fog="${k}"]`);
                    e.dispatchEvent(new Event('pointerdown')); e.value = p;
                    e.dispatchEvent(new Event('input')); e.dispatchEvent(new Event('change')); }""", [key, pos])
            nxt = lambda: pg.inner_text("#fog-next").lower()
            pg.wait_for_function("document.getElementById('fog-next').textContent.includes('skip')")
            check("the wait counts down", fog()["ready_in_s"] > 400 and nxt()[0].isdigit() and ":" in nxt(), nxt())
            shot("wait")
            box = pg.locator("#fog-next-row").bounding_box()
            pg.evaluate("window._n = 0; new MutationObserver(m => window._n += m.length).observe(document.getElementById('fog-next'), {childList: true})")
            pg.wait_for_timeout(2000)
            check("the countdown is only rewritten when it changes", pg.evaluate("window._n") <= 3, pg.evaluate("window._n"))
            pg.mouse.click(box["x"] + 6, box["y"] + 4)      # a corner of the row, on the label's side
            pg.wait_for_timeout(900)
            check("a tap skips it", fog()["ready_in_s"] == 0 and nxt().startswith("ready")
                  and not fog()["firing"], nxt())
            pg.mouse.click(box["x"] + 6, box["y"] + 4)
            pg.wait_for_timeout(900)
            check("...and a tap while ready starts the wait over", fog()["ready_in_s"] > 400 and "skip" in nxt()
                  and not fog()["firing"], nxt())
            two = pg.evaluate("""() => { stripColors = {99: [[255,0,0],[0,0,255]]};
                stripGridEls = {99: Array.from({length: 16}, () => document.createElement('div'))};
                applyStripGrids(); return stripGridEls[99].map(c => c.style.background.includes('255, 0, 0') ? 'L' : 'R').join(''); }""")
            check("a two-part light (the fog machine) is drawn left and right", two == "LLRR" * 4, two)
            slide("puff_s", 0)
            pg.wait_for_timeout(300)
            weak = pg.inner_text('[data-fog-val="puff_s"]')
            slide("puff_level", 500)
            pg.wait_for_timeout(300)
            check("shortest length: 0.5 s while weak, 0.1 s once stronger",
                  (weak, pg.inner_text('[data-fog-val="puff_s"]')) == ("0.5 s", "0.1 s"), weak)
            check("no Timer trigger", pg.locator("[data-fog-sw]").count() == 2)
            check("no Fog Max Brightness switch, it is always on", "max_bright" not in fog()
                  and pg.get_by_text("Fog Max Brightness").count() == 0)
            slide("puff_s", 1000)
            slide("puff_level", 1000)
            slide("wait_min", 1000)
            pg.wait_for_timeout(400)
            check("the wait reaches 60 minutes, strength is named", (fog()["wait_min"], pg.inner_text('[data-fog-val="wait_min"]'),
                  pg.inner_text('[data-fog-val="puff_level"]')) == (60, "60 min", "Max"))
            slide("wait_min", 0)
            pg.click('[data-fog-sw="on_scene"]')
            pg.wait_for_timeout(900)
            f = fog()
            check("auto fog's length, strength and wait are set",
                  (f["puff_s"], f["puff_level"], f["wait_min"], f["on_scene"]) == (10, 255, 1, False), str(f))
            check("and saved", json.load(open(settings))["fog"]["puff_level"] == 255)
            pg.evaluate("adminUndo()")
            pg.wait_for_timeout(400)
            check("Undo takes back the last change", fog()["on_scene"] is True)
            tags = """() => [...document.querySelectorAll('#favorites-grid .fog-tag')].map(e => e.parentElement.id.slice(4)).sort()"""
            pg.evaluate("openFavorites()")
            pg.wait_for_timeout(300)
            check("Favorites tags the scenes that can puff", pg.evaluate(tags) == fog()["scenes"], str(pg.evaluate(tags)))
            check("...and only there", pg.locator(".fog-tag").count() == len(fog()["scenes"]))
            shot("favorites")
            pg.evaluate("closeFavorites(); syncFog(null)")
            check("no fog machine: no tags", pg.locator(".fog-tag").count() == 0)
            pg.wait_for_timeout(400)
            check("no script errors", not errors, str(errors))
            for name, w, h in (("ipad-portrait", 834, 1194), ("mac", 1440, 750), ("phone-landscape", 844, 390)):
                pg.set_viewport_size({"width": w, "height": h})
                pg.wait_for_timeout(400)
                check(name + ": nothing sticks out sideways",
                      pg.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                pg.locator("#fog-tank").scroll_into_view_if_needed()
                shot("admin-" + name)
                pg.evaluate("closeAdmin()")
                pg.wait_for_timeout(200)
                shot("main-" + name)
                pg.evaluate("openAdmin()")
        finally:
            stop(proc)
            b.close()
    print("\n%s" % ("ALL OK" if not FAILED else "%d FAILED: %s" % (len(FAILED), FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
