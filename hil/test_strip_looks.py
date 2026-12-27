#!/usr/bin/env python3
"""Devices' two strip settings (2026-12-27): "Dim" unticked = that type goes fully dark in Dim and comes
back with the next scene; "Partial" = some of its pieces stay dark in every scene. The real engine and
flush loop on simulated strips, reading the frames as sent; then the Devices page in headless Chromium.

    python3 hil/test_strip_looks.py [folder for screenshots]
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import stage_lighting as sl                                        # noqa: E402
from _hermetic import hermetic_copy                                # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
PORT = 9163
URL = "http://127.0.0.1:%d" % PORT
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def engine():
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    eng = sl.SceneEngine(sl.VirtualDriver(3), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices("1x45,1x42,1x1", "drop")
    A, B = eng.light_map[:2]
    last, peak = {}, {}

    def grab(ip, colors, **kw):
        last[ip] = [tuple(c) for c in colors]
        peak[ip] = max(peak.get(ip, 0), max(max(c) for c in colors))
    eng.strips.frame = grab
    lit = lambda ip: sum(max(c) > 0 for c in last.get(ip, ()))
    go = lambda name, secs: (eng.set_scene(name, reason="test"), time.sleep(secs))
    saved = lambda: json.loads(sl.SETTINGS_PATH.read_text())

    print("Dim")
    go("all", 3.5)
    check("both strips lit", lit(A) == 45 and lit(B) == 42, (lit(A), lit(B)))
    go("dim", 4)
    check("ticked (the default): both glow in Dim", lit(A) == 45 and lit(B) == 42, (lit(A), lit(B)))
    eng.set_strip_looks(dim={"SIM45": False})
    time.sleep(2.5)
    check("unticked while in Dim: that type goes dark at once, the other stays", lit(A) == 0 and lit(B) == 42, (lit(A), lit(B)))
    check("...and it is saved", saved()["sku_dim_off"] == ["SIM45"])
    go("all", 3.5)
    check("the next scene brings it back", lit(A) == 45, lit(A))
    go("disco", 2)
    go("dim", 4)
    peak.clear()
    time.sleep(1.5)
    check("dark in Dim again, and stays so", peak[A] == 0 and lit(B) == 42, peak)
    was = peak[B]
    check("the others look as they did", was > 0)
    go("rainbow", 3.5)
    check("back again", lit(A) > 30, lit(A))
    go("dim", 4)
    eng.set_strip_looks(dim={"SIM45": True})
    time.sleep(2.5)
    check("ticked again while in Dim: it glows like the other", lit(A) == 45 and max(last[A][0]) == max(last[B][0]), (last[A][0], last[B][0]))

    print("Partial")
    eng.set_strip_looks(partial={"SIM45": {"on": True, "from": 20, "to": 11}})
    seen = [set(), set()]
    for sc in ("all", "rainbow", "strobe", "dim"):
        go(sc, 2.2)
        for _ in range(20):
            for i, c in enumerate(last[A]):
                seen[10 <= i <= 19].add(max(c) > 0)
            time.sleep(0.02)
    check("pieces 11 to 20 stay dark in every scene, typed either way round", seen[1] == {False} and True in seen[0], seen)
    check("the other type is whole", lit(B) == 42)
    check("...saved", saved()["sku_partial"] == {"SIM45": {"on": True, "from": 11, "to": 20}}, saved()["sku_partial"])
    eng.set_strip_looks(partial={"SIM45": {"on": False, "from": 11, "to": 20}})
    go("all", 3)
    check("switched off: whole again, the pieces remembered", lit(A) == 45 and saved()["sku_partial"]["SIM45"]["from"] == 11)
    eng.set_strip_looks(partial={"SIM45": {"on": True, "from": None, "to": "x"}})
    time.sleep(0.3)
    check("on with no pieces typed: nothing goes dark", lit(A) == 45)
    sl.SETTINGS_PATH.write_text('{"sku_partial": 3, "sku_dim_off": "x"}')
    eng._resolve_strip_looks()
    check("a damaged settings file is ignored", not eng._dim_off_ips and not eng._seg_partial)


def req(path):
    with urllib.request.urlopen(URL + path, timeout=10) as f:
        return json.loads(f.read())


def page():
    from playwright.sync_api import sync_playwright
    print("the Devices page")
    prog = hermetic_copy()
    seg = os.path.join(os.path.dirname(prog), "parts", "12_ocean_and_segments.py")
    s = open(seg).read()
    assert '"H618F": 45,' in s
    open(seg, "w").write(s.replace('"H618F": 45,', '"H618F": 15,'))    # --sim then makes that model
    proc = subprocess.Popen([sys.executable, prog, "--sim", "1x15,1x42,2x1", "--port", str(PORT)],
                            cwd=os.path.dirname(prog), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(200):
            try:
                req("/state")
                break
            except OSError:
                time.sleep(0.1)
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": 1194, "height": 834})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(URL)
            pg.wait_for_timeout(800)
            open_ = lambda: (pg.evaluate("openDeviceFilter()"), pg.wait_for_selector(".device-partial"))
            open_()
            check("a Dim box for each strip type, ticked; none for bulbs", [pg.is_checked('[data-dim="%s"]' % k) for k in
                  ("H618F", "SIM42")] == [True, True] and pg.locator("[data-dim]").count() == 2)
            check("Partial only on the Overhead Strip", pg.locator(".device-partial").count() == 1
                  and pg.input_value('.device-name-input[data-sku="H618F"]') == "Overhead Strip")
            pg.uncheck('[data-dim="SIM42"]')
            pg.fill('[data-p="from"]', "4")
            pg.fill('[data-p="to"]', "9")
            pg.check('[data-p="on"]')
            pg.wait_for_timeout(600)
            st = req("/settings")
            check("saved", st["sku_dim_off"] == ["SIM42"] and st["sku_partial"] == {"H618F": {"on": True, "from": 4, "to": 9}},
                  (st["sku_dim_off"], st["sku_partial"]))
            open_()
            check("shown again when Devices is reopened", not pg.is_checked('[data-dim="SIM42"]')
                  and pg.is_checked('[data-p="on"]') and pg.input_value('[data-p="to"]') == "9")
            for name, w, h in (("ipad", 1194, 834), ("ipad-portrait", 834, 1194), ("phone", 390, 844)):
                pg.set_viewport_size({"width": w, "height": h})
                pg.wait_for_timeout(300)
                bad = pg.evaluate("""() => [...document.querySelectorAll('.device-dim, .device-partial')].filter(e => {
                    const q = e.getBoundingClientRect(); return q.width && (q.right > innerWidth + 1 || q.left < 0); }).length""")
                check(name + ": the new boxes fit", bad == 0, bad)
                if SHOTS:
                    pg.locator(".device-partial").scroll_into_view_if_needed()
                    pg.screenshot(path=os.path.join(SHOTS, "devices-%s.png" % name))
            check("no script errors", not errors, errors)
            b.close()
    finally:
        proc.terminate()
        proc.wait(8)


engine()
page()
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.stdout.flush()
os._exit(1 if FAILED else 0)
