#!/usr/bin/env python3
"""Favorite presets, the LASER button's rule, and Hollywood on a rig with no swivels (2026-12-31). No lights, no server;
the page part runs in headless Chromium with every request answered here.

    python3 hil/test_favorite_presets.py [folder for screenshots]
"""
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "hil"))
import stage_lighting as sl                                        # noqa: E402
from _hermetic import launch_browser                               # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-70s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
sl.HeadMotion._loop = lambda self: None
sl.DmxOutput._ensure_thread = lambda self: None
E = sl.SceneEngine
e = E(sl.VirtualDriver(4), None, sl.TapTempo())
sl._engine_ref[0] = e
saved = lambda: json.loads(sl.SETTINGS_PATH.read_text())


def rig(lights, strips=(), **dmx):
    sl._DMX[0] = None
    sl.dmx_configure(dict({"backend": "null", "enabled": True}, **dmx))
    e.light_map = list(lights)
    e.virtual.resize(len(lights))
    e._seg_counts = {i: 15 for i in strips}
    e._strip_indices = set(strips)
    e.row_layout = 1


ALL = dict(heads={"count": 1}, wheel={"count": 1}, amki={"on": True, "count": 1}, scorp={"count": 1})
rows = dict(E.SCENE_GROUPS, HOLD=E.HOLD_SCENES)
print("the presets")
for k in E.FAVORITE_PRESETS:
    n = [len(set(e.preset_scenes(k)) & set(r)) for r in rows.values()]
    check("%s: four scenes in every row" % k, n == [4] * 4 and len(e.preset_scenes(k)) == 16, n)
check("Swivels: Strobe until there is a disco ball", "strobe" in e.preset_scenes("swivels") and "discoball" not in e.preset_scenes("swivels"))
src = os.path.join(ROOT, "native", "shared", "presets.cpp")
cpp = dict(re.findall(r'\{"(\w+)", "[^"]+", "([^"]+)"\}', open(src).read()))
check("the plug's copy has the same scenes", cpp == {k: " ".join(v[1].split()) for k, v in E.FAVORITE_PRESETS.items()}, sorted(cpp))

print("which one fits")
rig(["10.0.0.1", None], **ALL)
check("only bulbs: Bulbs", e.fitting_preset() == "bulbs")
rig(["dmx:10", "10.0.0.2"], strips=[1], **ALL)
check("bulbs and strips: Strips", e.fitting_preset() == "strips")
o = sl.dmx_output()
H, W, S, A = o.rgb_head_starts[0], o.wheel_starts[0], o.scorp_starts[0], o.amki_start
for name, st, want in (("a swivel", W, "swivels"), ("a big laser", S, "lasers"), ("the party laser", A, "lasers")):
    rig(["dmx:10", "dmx:%d" % st], **ALL)
    check("bulbs and %s: %s" % (name, want), e.fitting_preset() == want, e.fitting_preset())
rig(["10.0.0.2", "dmx:%d" % W], strips=[0], **ALL)
check("strips and swivels: Mixed rig", e.fitting_preset() == "mixed")

print("first time, then only a suggestion")
e.first_preset()
time.sleep(0.4)
check("the first map picks the fitting preset", set(e.all_favorites()) == set(e.preset_scenes("mixed")), saved().get("favorites_fit"))
check("nothing to suggest", e.presets_state()["suggest"] is None)
rig(["dmx:10"], **ALL)
e.first_preset()
check("another map does not switch it", set(e.all_favorites()) == set(e.preset_scenes("mixed")))
check("...but suggests the one that fits now", e.presets_state()["suggest"] == "bulbs")
check("one scene can still be changed", e.set_favorite("aurora", False)[0] and e.set_favorite("stars", True)[0] and "stars" in e.all_favorites())
time.sleep(0.4)
check("...and then it stops suggesting", e.presets_state()["suggest"] is None)
before = e.all_favorites()
for bad in (["ocean"], ["ocean", "nope"], e.preset_scenes("mixed") + ["stars"], []):
    check("refused: %s" % str(bad)[:40], not e.set_favorites(bad)[0] and e.all_favorites() == before)

print("the LASER button")
can = lambda: sl._laser_lights(e)
rig(["dmx:10", "dmx:%d" % W], **ALL)
check("only color-wheel swivels: no lasers", can() == [])
for st in (H, S, A):
    rig(["dmx:10", "dmx:%d" % st], **ALL)
    check("dmx:%d has a laser" % st, can() == [True])
rig(["dmx:%d" % H], **dict(ALL, heads={"count": 1, "on": False}))
check("a swivel switched off in Devices does not count", can() == [])
rig(["dmx:%d" % H, "dmx:%d" % S], **dict(ALL, heads={"count": 1, "lasers_on": False}))
check("one kind's Lasers box off: the other still can", can() == [False, True])

print("Hollywood with no swivels")
tour = E._hollywood_tour
check("one row: right and back", tour([(c, 0, 4, 1) for c in range(4)]) == [0, 1, 2, 3, 2, 1])
check("one light, two lights", tour([(0, 0, 1, 1)]) == [0] and tour([(0, 0, 2, 1), (1, 0, 2, 1)]) == [0, 1])
grid = [(c, r, 4, 3) for r in range(3) for c in range(4)]
ring = [grid[k][:2] for k in tour(grid)]
edge = [p for p in ring if p[0] in (0, 3) or p[1] in (0, 2)]
check("a grid: once each, round the edge in order", sorted(ring) == sorted(g[:2] for g in grid)
      and edge == [(0, 0), (1, 0), (2, 0), (3, 0), (3, 1), (3, 2), (2, 2), (1, 2), (0, 2), (0, 1)], ring)


def play(secs, speed=1, colour=(255, 0, 0)):
    """[(time, [each light's rgb])] of the real loop."""
    e.current, e.live_color, e.scene_speeds["hollywood"] = "hollywood", colour, speed
    e._live_color_eased = lambda *a, **k: colour
    e._is_current = lambda: True
    e._slots, e._dev_slot_lists = [(i, 0) for i in range(len(e.light_map))], {i: [i] for i in range(len(e.light_map))}
    look, out = [(0, 0, 0)] * len(e.light_map), []
    e._set_slot = lambda s, r, g, b, *a, **k: look.__setitem__(s, (r, g, b))
    stop = threading.Event()

    def run():
        e._tls.stop = stop
        e._hollywood_loop()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        time.sleep(0.02)
        out.append((time.monotonic() - t0, list(look)))
    stop.set()
    th.join(2)
    return out


rig(["dmx:%d" % s for s in (10, 20, 30, 40)] + [None, "dmx:%d" % S], **ALL)
got = play(6.6)
who, whens = [], []
for t, l in got:
    w = [i for i, c in enumerate(l) if min(c) >= 250]
    if w and (not who or who[-1] != w[0]):
        who.append(w[0])
        whens.append(t)
check("white goes 1 2 3 4 3 2 1", who[:6] == [0, 1, 2, 3, 2, 1], who)
gaps = [b - a for a, b in zip(whens, whens[1:])]
check("a second each", all(0.9 < g < 1.1 for g in gaps), [round(g, 2) for g in gaps])
check("never two bright whites at once", max(sum(min(c) >= 250 for c in l) for _, l in got) == 1)
rest = {l[3] for t, l in got if 0.6 < t < 2.4}
check("the others hold Dim's red", rest == {e._dim_rgb(255, 0, 0)}, rest)
check("a Scorpion gets no turn", all(l[5] == (0, 0, 0) for _, l in got))
fast = play(2.2, speed=3)
check("Ultra: half a second each", len({i for _, l in fast for i, c in enumerate(l) if min(c) >= 250}) == 4)
rig(["dmx:10", "192.168.9.7", "dmx:20"], **ALL)
e._dim_off_ips = frozenset({"192.168.9.7"})
got = play(2.2, speed=3)
check("a strip that is not Lit when Dim: no turn, always dark", all(l[1] == (0, 0, 0) for _, l in got))
order = [i for _, l in got for i, c in enumerate(l) if min(c) >= 250]
check("...and the white goes straight past it, with no gap", {0, 2} == set(order)
      and [i for k, i in enumerate(order) if not k or order[k - 1] != i][:4] == [0, 2, 0, 2], order[:3])
rig(["192.168.9.7", "192.168.9.8"], **ALL)
e._dim_off_ips = frozenset({"192.168.9.7", "192.168.9.8"})
check("nothing but such strips: they take turns after all", any(min(c) >= 250 for _, l in play(0.8) for c in l))
e._dim_off_ips = frozenset()
rig(["dmx:10", "dmx:%d" % W], **ALL)
got = play(0.5)[-1][1]
check("with a swivel it stays as it was: the swivel white, the rest dark", got == [(0, 0, 0), (255, 255, 255)], got)
rig(["dmx:10", "dmx:%d" % W], **dict(ALL, wheel={"count": 1, "on": False}))
got = play(0.8)[-1][1]
check("a swivel switched off in Devices does not count", min(got[0]) >= 250, got)


def page():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip the page (no playwright)")
        return
    html = open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    st = types.SimpleNamespace(fav=sorted(set(e.preset_scenes("bulbs")) - {"aurora"} | {"stars"}), suggest="mixed", lasers=0)

    def route(r):
        path, body = r.request.url.split("localhost:1", 1)[-1], None
        if path == "/":
            return r.fulfill(status=200, content_type="text/html", body=html)
        if path == "/favorites":
            if r.request.method == "POST":
                q = json.loads(r.request.post_data)
                st.fav, st.suggest = (sorted(q["scenes"]) if "scenes" in q else sorted(set(st.fav) ^ {q["scene"]})), None
                body = {"ok": True, "favorite_scenes": st.fav}
            else:
                body = {"presets": e.presets_state()["presets"], "suggest": st.suggest}
        elif path.startswith("/state"):
            body = {"favorite_scenes": st.fav, "heads": 2, "laser_lights": st.lasers, "lasers_allowed": True}
        r.fulfill(status=200, content_type="application/json", body=json.dumps(body or {}))
    with sync_playwright() as p:
        b = launch_browser(p)
        pg = b.new_page(viewport={"width": 1194, "height": 834})
        errs = []
        pg.on("pageerror", lambda x: errs.append(str(x)))
        pg.route("**/*", route)
        pg.goto("http://localhost:1/")
        pg.wait_for_timeout(900)
        check("page: no LASER button without lasers", not pg.is_visible("#laser-btn"))
        st.lasers = 1
        pg.wait_for_timeout(900)
        check("page: there with one", pg.is_visible("#laser-btn"))
        pg.evaluate("openAdmin(); openFavorites()")
        pg.wait_for_timeout(500)
        shown = lambda: pg.evaluate("(s => s.options[s.selectedIndex].text)(document.getElementById('fav-preset'))")
        check("page: an own choice says Custom", shown() == "Custom", shown())
        check("page: the fitting one is offered", pg.is_visible("#fav-suggest") and "Mixed rig" in pg.inner_text("#fav-suggest"))
        fits = pg.evaluate("(b => [b.scrollHeight, b.clientHeight])(document.querySelector('#favorites-modal .panel-body'))")
        check("page: the window still needs no scrolling", fits[0] <= fits[1] + 1, fits)
        if len(sys.argv) > 1:
            pg.screenshot(path=os.path.join(sys.argv[1], "presets.png"))
        old = st.fav
        pg.click("#fav-suggest button")
        pg.wait_for_timeout(400)
        check("page: Use it picks it", shown() == "Mixed rig" and set(st.fav) == set(e.preset_scenes("mixed")) and not pg.is_visible("#fav-suggest"))
        pg.locator("#favorites-modal .bar-undo").click()
        pg.wait_for_timeout(400)
        check("page: Undo brings the own choice back", st.fav == old and shown() == "Custom", shown())
        pg.select_option("#fav-preset", "strips")
        pg.wait_for_timeout(400)
        check("page: the dropdown picks one", shown() == "Strips" and set(st.fav) == set(e.preset_scenes("strips")))
        check("page: no errors", not errs, errs[:2])
        b.close()


page()
print("FAILED: %s" % FAILED if FAILED else "all ok")
sys.exit(1 if FAILED else 0)
