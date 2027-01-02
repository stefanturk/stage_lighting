#!/usr/bin/env python3
"""The page fits every screen: phones (upright, sideways, with Safari's bars and a notch), iPads, computer windows (2027-01-01).

A throwaway --sim server and headless Chromium. On each screen: no button, tile, slider or light is cut off or
under the notch, the two columns do not overlap, and the scenes reach the bottom. Then: turning a phone, a tap
on a page that is shown turned, and Android's keyboard.

    python3 hil/test_fit_screen.py
"""
import os, subprocess, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _hermetic import hermetic_copy, launch_browser
from playwright.sync_api import sync_playwright

PORT = 9478
URL = f"http://127.0.0.1:{PORT}/"
FAILED = []
# name: window w, h; screen short, long (0 = a computer); notch top, right, bottom, left
SCREENS = {
    "iPhone SE sideways": (667, 331, 375, 667, None), "iPhone SE upright": (375, 553, 375, 667, None),
    "iPhone sideways": (844, 340, 390, 844, (0, 47, 21, 47)), "iPhone sideways, tabs showing": (844, 290, 390, 844, (0, 47, 21, 47)),
    "iPhone upright": (390, 664, 390, 844, None), "iPhone upright, Home Screen app": (390, 844, 390, 844, (47, 0, 34, 0)),
    "iPhone Max sideways": (932, 430, 430, 932, (0, 59, 21, 59)), "Android sideways": (915, 340, 412, 915, None),
    "iPad": (1194, 790, 834, 1194, None), "iPad upright": (834, 1112, 834, 1194, None), "iPad mini": (1133, 650, 744, 1133, None),
    "Mac app, smallest": (800, 560, 0, 0, None), "Mac app": (1280, 860, 0, 0, None), "full screen": (1920, 1080, 0, 0, None),
    "wide and low window": (1500, 500, 0, 0, None), "tall window": (700, 1000, 0, 0, None)}
LOOK = """ins => {
  const W = innerWidth, H = innerHeight, k = W / ins.w, t = ins.i[0]*ins.s, r = ins.i[1]*ins.s, l = ins.i[3]*ins.s;
  const seen = [...document.querySelectorAll('#scenes .sb, .right-col button, .right-col input, .right-col .swatch, .right-col .toggle, .right-col .light, .admin-footer button')]
    .filter(x => x.offsetParent && getComputedStyle(x).visibility !== 'hidden');
  const cut = seen.filter(x => { const b = x.getBoundingClientRect(); return b.left < l - 1 || b.top < t - 1 || b.right > W - r + 1 || b.bottom > H + 1; });
  const S = document.querySelector('#scenes'), L = document.querySelector('.left-col'), R = document.querySelector('.right-col'), B = document.body;
  return { n: seen.length, cut: cut.map(x => x.id || x.className), apart: R.offsetLeft - (S.offsetLeft + S.offsetWidth), spare: B.offsetHeight - (S.offsetTop + S.offsetHeight),
           compact: B.classList.contains('compact'), tf: B.style.transform }; }"""


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {label}{'' if ok else '  ' + str(detail)}", flush=True)
    if not ok:
        FAILED.append(label)


def opened(b, w, h, short, long, ins):
    kw = dict(is_mobile=True, has_touch=True, screen={"width": min(short, long) if h > w else long, "height": long if h > w else short}) if short else {}
    c = b.new_context(viewport={"width": w, "height": h}, **kw)
    g = c.new_page()
    g.errs = []
    g.on("pageerror", lambda e: g.errs.append(str(e)))
    if ins:
        c.new_cdp_session(g).send("Emulation.setSafeAreaInsetsOverride", {"insets": dict(zip(("top", "right", "bottom", "left"), ins))})
    g.goto(URL)
    g.wait_for_selector("#scenes .sb")
    time.sleep(1.2)
    return g


def sizes(names):
    out = []
    with sync_playwright() as p:
        b = launch_browser(p)
        for n in names:
            w, h, short, long, ins = SCREENS[n]
            g = opened(b, w, h, short, long, ins)
            # the notch is given in page px, which are not screen px on a touch screen (838 wide whatever the screen)
            arg = {"w": w, "i": list(ins or (0, 0, 0, 0)), "s": 1}
            main = g.evaluate(LOOK, arg)
            g.evaluate("openAdmin()"); time.sleep(.4)
            out.append((n, main, g.evaluate(LOOK, arg), g.errs))
            g.context.close()
        b.close()
    return out


def main():
    prog = hermetic_copy()
    srv = subprocess.Popen([sys.executable, prog, "--sim", "4x15,12x1", "--sim-wire", "drop", "--lights", "16", "--port", str(PORT)], cwd=os.path.dirname(prog),
                           env={**os.environ, "STAGE_NO_BROWSER": "1", "PYTHONDONTWRITEBYTECODE": "1"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(URL + "state", timeout=1).read(); break
            except OSError:
                time.sleep(.3)
        names = list(SCREENS)
        with ThreadPoolExecutor(3) as ex:
            res = [r for part in ex.map(sizes, [names[i::3] for i in range(3)]) for r in part]
        for n, m, a, errs in sorted(res, key=lambda r: names.index(r[0])):
            touch, phone = SCREENS[n][2], 0 < SCREENS[n][2] < 500
            check(f"{n}: everything is on the screen", m["n"] > 40 and not m["cut"], m)
            check(f"{n}: columns apart, scenes down to the bottom", m["apart"] >= 8 and (m["spare"] <= 20 or n == "tall window"), m)
            check(f"{n}: Admin fits too", a["n"] > 15 and not a["cut"], a)
            check(f"{n}: {'flat' if phone or 'wide' in n else 'normal'} board, no errors", m["compact"] == (phone or "wide" in n) and not errs, (m, errs))
            if touch:
                check(f"{n}: {'turned' if 'upright' in n else 'not turned'}", ("rotate" in m["tf"]) == ("upright" in n), m["tf"])
        with sync_playwright() as p:
            b = launch_browser(p)
            g = opened(b, 390, 664, 390, 844, None)
            g.tap("#btn-off"); time.sleep(.5)
            check("a tap lands while the page is shown turned", "active" in g.get_attribute("#btn-off", "class"))
            g.set_viewport_size({"width": 844, "height": 340}); time.sleep(.9)
            m = g.evaluate(LOOK, {"w": 844, "i": [0, 0, 0, 0], "s": 1})
            check("turning the phone: fits again", "rotate" not in m["tf"] and not m["cut"], m)
            g.evaluate("() => { const i = document.createElement('input'); i.type = 'text'; i.id = 'typing'; document.body.appendChild(i); i.focus(); }")
            g.set_viewport_size({"width": 844, "height": 150}); time.sleep(.5)
            check("the keyboard does not shrink the board", g.evaluate("document.body.style.transform") == m["tf"])
            g.evaluate("document.getElementById('typing').blur()"); g.set_viewport_size({"width": 844, "height": 340}); time.sleep(.7)
            check("and it fits after typing", g.evaluate("document.body.style.transform") == m["tf"])
            b.close()
    finally:
        srv.terminate(); srv.wait(10)
    print("FAILED: " + ", ".join(FAILED) if FAILED else "all ok")
    return bool(FAILED)


if __name__ == "__main__":
    sys.exit(main())
