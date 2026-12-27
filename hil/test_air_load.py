#!/usr/bin/env python3
"""Air load test: fake strips on top of a running rig, their traffic caught by a laptop.

What must hold (user brief 2026-09-23: "I don't want to overstress the lights... just talk to
them normally"):
  - the real lights keep their exact cells and map entries while the fakes are on, and get them
    back untouched when the test ends;
  - every fake packet goes to the catcher, none to a light or to 10.98.0.x for real;
  - nothing about the fakes is ever saved;
  - a laptop that goes quiet ends the test on its own (the dead-man switch);
  - the controls are auth-gated like /sim.

A local --sim server stands in for the real rig (a real map on this Mac would mean broadcasting
discovery onto the live the rig's router network). Run once with strip workers off and once with 2,
since the redirect has to reach the worker processes too.

    python3 hil/test_air_load.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hermetic  # noqa: E402
_PROG = _hermetic.hermetic_copy()      # never this machine's own settings.json
# The controls are auth-gated and the throwaway copy has no secrets file: give it a token-only one (never the real file, which
# also holds the router password). The temp dir is removed at exit; the token is a throwaway made here, not the real one.
_TOKEN_ONLY = "air-load-test-token"
with open(os.path.join(os.path.dirname(_PROG), "secrets.local.json"), "w") as _f:
    json.dump({"deploy_auth_token": _TOKEN_ONLY}, _f)

sys.path.insert(0, ROOT)
PORT = 9113
SPEC = "1x45,2x42,1x12,8x1"      # the live rig's shape
FAILED = []
TOKEN = _TOKEN_ONLY


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _req(path, body=None, token=TOKEN):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Auth-Token"] = token
    r = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path),
                               data=None if body is None else json.dumps(body).encode(),
                               headers=headers)
    with urllib.request.urlopen(r, timeout=10) as f:
        return json.loads(f.read())


def _start_server(workers):
    proc = subprocess.Popen(
        [sys.executable, "-u", _PROG, "--sim", SPEC,
         "--port", str(PORT), "--strip-workers", workers],
        cwd=os.path.dirname(_PROG), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(200):
        if proc.poll() is not None:
            raise SystemExit("server exited early:\n" + proc.stdout.read().decode("utf8", "replace"))
        try:
            _req("/state")
            return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise SystemExit("server never answered on port %d" % PORT)


def _stop_server(proc):
    proc.terminate()
    try:
        proc.wait(5)
    except Exception:
        proc.kill()


class _Catcher(object):
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.n = 0
        self.razer = 0

    def drain(self, seconds):
        t_end = time.time() + seconds
        while time.time() < t_end:
            try:
                data = self.sock.recv(4096)
            except socket.timeout:
                continue
            if data.startswith(b"stage-air-hello"):
                continue
            self.n += 1
            if b"razer" in data:
                self.razer += 1


def _real_devices(state, n_real):
    return [(d["idx"], d["col"], d["row"], d["kind"], d["segments"], d.get("axis"),
             d.get("direction")) for d in state["rig_map"]["devices"] if d["idx"] < n_real]


def _events(kind):
    return [e[3] for e in _req("/metrics?events=1")["events"] if e[1] == kind]


def _settle():
    """/state is cached 0.1s and /metrics 1s, so a read straight after a change can describe
    the rig as it was. Wait both out before reading."""
    time.sleep(1.1)


def part_server(workers):
    settings = os.path.join(ROOT, "settings.json")
    settings_before = open(settings, "rb").read() if os.path.exists(settings) else None
    proc = _start_server(workers)
    try:
        print("\nstrip workers = %s" % workers)
        st0 = _req("/state")
        n_real = len([d for d in st0["rig_map"]["devices"]])
        before = _real_devices(st0, 10 ** 6)
        grid0 = st0["rig_map"]["grid"]

        try:
            _req("/air", {"strips": 5, "catcher": ["127.0.0.1", 9]}, token=None)
            check("/air without the token is refused", False)
        except urllib.error.HTTPError as e:
            check("/air without the token is refused", e.code == 401, str(e.code))

        c = _Catcher()
        _req("/air", {"hello": ["127.0.0.1", c.port]})
        got = 0
        t_end = time.time() + 2
        while time.time() < t_end:
            try:
                if c.sock.recv(4096).startswith(b"stage-air-hello"):
                    got += 1
            except socket.timeout:
                pass
        check("hello packets reach the catcher", got == 5, "%d/5" % got)

        st = _req("/air", {"strips": 20, "segments": 15, "catcher": ["127.0.0.1", c.port],
                           "deadman_s": 30})
        check("the test starts with 20 fake strips", st.get("running") and st["strips"] == 20,
              str(st))
        _settle()
        s1 = _req("/state")
        check("the real devices keep their exact cells and shapes",
              _real_devices(s1, n_real) == before)
        check("...and the grid the UI draws is the same size",
              s1["rig_map"]["grid"] == grid0, "%s vs %s" % (s1["rig_map"]["grid"], grid0))
        check("the page's stage grid still gets only the real lights",
              len(s1["lights"]) == len(st0["lights"])
              and all(int(k) < n_real for k in s1["strips"]),
              "%d lights (was %d), strips %s" % (
                  len(s1["lights"]), len(st0["lights"]), sorted(s1["strips"])))
        check("...and the fakes go to its TEST STRIPS block instead",
              s1.get("air_strips") == {"start": n_real, "sizes": [15] * 20},
              str(s1.get("air_strips")))
        fakes = [d for d in s1["rig_map"]["devices"] if d["idx"] >= n_real]
        check("20 fake strips are on the map after the real ones",
              len(fakes) == 20 and all(d["kind"] == "strip" and d["segments"] == 15
                                       for d in fakes), "%d fakes %s" % (len(fakes), fakes[:1]))
        real_cells = {(d[1], d[2]) for d in before}
        check("...none of them on a real device's cell",
              not any((d["col"], d["row"]) in real_cells for d in fakes),
              "layout %s" % grid0["layout"])

        c.drain(3.0)
        _req("/air/catch", {"received": 0})         # opens the loss window
        rx0 = c.n
        c.drain(4.0)
        st = _req("/air/catch", {"received": c.n - rx0})
        check("the fake strips' packets arrive at the catcher", c.n > 200,
              "%d packets" % c.n)
        check("the Pi counts what it sent, and the loss is ~0 on one machine",
              st["sent"] > 200 and st["last_loss_pct"] is not None and st["last_loss_pct"] < 2.0,
              "sent %d, lost %s%%" % (st["sent"], st["last_loss_pct"]))
        # The same razer colour frames a real strip gets (the first packets are its brightness
        # and razer-ON setup, exactly as for a real strip).
        check("the packets are real strip colour frames, not a placeholder",
              c.razer > 100, "%d of %d are razer frames" % (c.razer, c.n))

        # A catcher that only hears half: the Pi must say ~50% lost, and warn on Health.
        caught = c.n - rx0
        c.drain(4.0)
        st = _req("/air/catch", {"received": caught + (c.n - rx0 - caught) // 2})
        check("when half the packets go missing the Pi reports about half lost",
              st["last_loss_pct"] is not None and 35.0 < st["last_loss_pct"] < 65.0,
              "%s%%" % st["last_loss_pct"])
        _settle()
        check("...and puts an 'air getting crowded' line on Health",
              any("air getting crowded" in t for t in _events("AIR-LOSS")))
        _req("/air/catch", {"received": 0})      # a restarted count re-opens the window

        part_mixed(c, n_real, before, grid0)

        st = _req("/air", {"strips": 3, "catcher": ["127.0.0.1", c.port]})
        _settle()
        s2 = _req("/state")
        fakes = [d for d in s2["rig_map"]["devices"] if d["idx"] >= n_real]
        check("re-sizing keeps the test running with the new count",
              st.get("running") and len(fakes) == 3, "%d fakes %s" % (len(fakes), fakes[:1]))
        check("...and the real devices still have their cells",
              _real_devices(s2, n_real) == before)
        check("...with one 'now N fake strips' line, not an end and a start",
              any("now 3 fake strips" in t for t in _events("SIM"))
              and not any("ended" in t for t in _events("SIM")))

        out = _req("/air", {"off": True, "why": "test"})
        _settle()
        s3 = _req("/state")
        check("stopping puts back exactly the real map",
              _real_devices(s3, 10 ** 6) == before and s3["rig_map"]["grid"] == grid0)
        check("...and says so on Health, with the loss",
              any("air test ended" in t and "lost" in t for t in _events("SIM")),
              out.get("summary", ""))
        c.drain(1.0)
        n_after = c.n
        c.drain(2.0)
        check("nothing more is sent to the catcher once it has stopped", c.n == n_after,
              "%d late packets" % (c.n - n_after))

        _req("/air", {"strips": 4, "catcher": ["127.0.0.1", c.port], "deadman_s": 2})
        t0 = time.time()
        while time.time() - t0 < 8 and _req("/metrics?events=1")["air"].get("running"):
            time.sleep(0.25)
        dt = time.time() - t0
        check("a laptop that stops reporting ends the test by itself", dt < 5.0,
              "%.1fs" % dt)
        _settle()
        check("...and Health says why",
              any("laptop stopped answering" in t for t in _events("SIM")))
        check("...and the real map is back", _real_devices(_req("/state"), 10 ** 6) == before)

        err = _req("/air", {"strips": 999, "catcher": ["127.0.0.1", c.port]})
        check("an absurd strip count is refused", "error" in err, str(err))
    finally:
        _stop_server(proc)
    after = open(settings, "rb").read() if os.path.exists(settings) else None
    check("settings.json is byte-for-byte untouched", after == settings_before)


# hil/air_load.py --sizes mixed: 40 strips, 4 to 52 segments, even and odd, with duplicates.
sys.path.insert(0, os.path.join(ROOT, "hil"))
from air_load import MIXED_SIZES                                   # noqa: E402


def part_mixed(c, n_real, before, grid0):
    """Mixed sizes, shown on the iPad map and touchable. Runs on the server part_server started."""
    st = _req("/air", {"strips": 40, "sizes": MIXED_SIZES, "catcher": ["127.0.0.1", c.port]})
    check("40 mixed strips: running, sizes as asked",
          st.get("running") and st["strips"] == 40 and st["sizes"] == MIXED_SIZES
          and st["total_segments"] == sum(MIXED_SIZES) and st["segments"] is None,
          "%s strips, %s segments" % (st.get("strips"), st.get("total_segments")))
    _settle()
    s = _req("/state")
    fakes = sorted((d for d in s["rig_map"]["devices"] if d["idx"] >= n_real),
                   key=lambda d: d["idx"])
    check("...each fake has its own segment count on the rig map",
          [d["segments"] for d in fakes] == MIXED_SIZES,
          [d["segments"] for d in fakes])
    check("...the real devices keep their exact cells and shapes",
          _real_devices(s, n_real) == before)
    check("...and the stage grid is the same size", s["rig_map"]["grid"] == grid0)
    check('"N lights" on the status line counts only the real ones',
          s.get("bulb_count") == n_real, "%s (real %d)" % (s.get("bulb_count"), n_real))
    check("the TEST STRIPS block gets where they start and every size",
          s.get("air_strips") == {"start": n_real, "sizes": MIXED_SIZES})
    # Wait for a painted frame: the scene restarts on every re-size.
    for _ in range(30):
        cols = s.get("strip_colors") or {}
        if all(len(cols.get(str(n_real + k)) or []) == n for k, n in enumerate(MIXED_SIZES)):
            break
        time.sleep(0.2)
        s = _req("/state")
    check("...and a colour for every segment of every fake, 4 up to 52",
          all(len(cols.get(str(n_real + k)) or []) == n for k, n in enumerate(MIXED_SIZES)),
          [len(cols.get(str(n_real + k)) or []) for k in range(5)])
    rx0 = c.n
    c.drain(2.0)
    check("the catcher hears the mixed strips", c.n - rx0 > 200, "%d packets" % (c.n - rx0))

    part_ui(n_real)

    big = n_real + MIXED_SIZES.index(52)
    r = _req("/highlight", {"indices": [big]})
    check("touching a fake on the map holds it like a real light", big in r.get("highlight", []),
          str(r))
    _req("/highlight", {"indices": []})


def part_ui(n_real):
    """The TEST STRIPS block in WebKit at both iPad orientations, while the mixed test runs."""
    try:
        from playwright.sync_api import sync_playwright
        from _hermetic import launch_browser
    except ImportError:
        check("playwright is installed", False, "pip install playwright && playwright install chromium")
        return
    small, big = n_real + MIXED_SIZES.index(4), n_real + MIXED_SIZES.index(52)
    with sync_playwright() as p:
        b = launch_browser(p)
        for w, hgt in ((1024, 768), (768, 1024)):
            tag = "%dx%d" % (w, hgt)
            pg = b.new_page(viewport={"width": w, "height": hgt}, has_touch=True)
            sent = []
            pg.on("request", lambda r: sent.append(r.post_data)
                  if r.url.endswith("/highlight") and r.method == "POST" else None)
            pg.goto("http://127.0.0.1:%d/" % PORT)
            pg.wait_for_timeout(1500)
            check("%s: TEST STRIPS block shown" % tag, pg.locator("#air-map").is_visible())
            cap = pg.locator("#air-cap").inner_text()
            check("%s: ...says they're not real, and how many" % tag,
                  "not real lights" in cap and "40 strips" in cap and "1,079" in cap, cap)
            check("%s: 40 fakes drawn" % tag, pg.locator(".air-strip").count() == 40)
            check("%s: the stage grid is untouched" % tag,
                  pg.locator("#stage-map .light:not(.light-spacer)").count() == n_real,
                  pg.locator("#stage-map .light:not(.light-spacer)").count())
            nseg = [pg.locator("#light-%d .air-seg" % (n_real + k)).count() for k in range(40)]
            check("%s: each fake has its own number of segments" % tag, nseg == MIXED_SIZES,
                  nseg[:6])
            bs = pg.locator("#light-%d" % small).bounding_box()
            bb = pg.locator("#light-%d" % big).bounding_box()
            # The map can be laid sideways (a strip stands up), so compare the LONG side, not the width.
            lb, ls = max(bb["width"], bb["height"]), max(bs["width"], bs["height"])
            check("%s: a 52 is drawn longer than a 4" % tag, lb > 2.5 * ls, "%.0f vs %.0f px" % (lb, ls))
            pg.wait_for_timeout(500)
            lit = pg.evaluate("""() => [...document.querySelectorAll('.air-seg')]
                                   .filter(e => e.style.background).length""")
            check("%s: the fakes show live colours" % tag, lit > 900, "%d of 1079 segments" % lit)
            over = pg.evaluate("() => document.documentElement.scrollWidth - innerWidth")
            check("%s: nothing overflows sideways" % tag, over <= 0, over)
            pg.locator("#light-%d" % big).scroll_into_view_if_needed()
            bb = pg.locator("#light-%d" % big).bounding_box()
            x, y = bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2
            pg.mouse.move(x, y)
            pg.mouse.down()
            pg.wait_for_timeout(300)
            held = pg.locator("#light-%d" % big).get_attribute("class")
            pg.mouse.up()
            pg.wait_for_timeout(300)
            bodies = [json.loads(d) for d in sent if d]
            check("%s: touching the 52 sends its index, like a real light" % tag,
                  any(big in d.get("indices", []) for d in bodies), bodies[:2])
            check("%s: ...and rings it while held" % tag, "held-highlight" in held, held)
            check("%s: ...and lets go on release" % tag,
                  bodies and bodies[-1].get("indices") == [], bodies[-1:])
            pg.close()
        b.close()


def part_units():
    """The pieces that only matter on a REAL rig (a --sim one skips them outright)."""
    import strip_worker as sw
    import stage_lighting as sl
    print("\nsaving and health checks leave the fakes out")
    written = []
    real_write = sl._write_settings_durably
    real_path = sl.SETTINGS_PATH
    tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    tmp.write("{}")
    tmp.close()
    try:
        sl._write_settings_durably = lambda data: written.append(dict(data))
        sl.SETTINGS_PATH = sl.Path(tmp.name)
        sw.air_set(["10.98.0.1", "10.98.0.2"], ("127.0.0.1", 9))
        sl.save_settings(["192.168.8.10", None, "192.168.8.11", "10.98.0.1", "10.98.0.2"])
        t_end = time.time() + 2
        while not written and time.time() < t_end:
            time.sleep(0.01)
        check("save_settings drops the fake strips and keeps the real map's shape",
              written and written[-1].get("light_map") == ["192.168.8.10", None, "192.168.8.11"],
              str(written[-1].get("light_map") if written else None))

        eng = sl.SceneEngine.__new__(sl.SceneEngine)
        eng.light_map = ["192.168.8.10", "10.98.0.1"]
        sl._last_scan_devices["192.168.8.10"] = "H6008"
        sl._last_scan_devices["10.98.0.1"] = "H618F"
        orig_load = sl.load_settings
        sl.load_settings = lambda: {"sku_whitelist": ["H6008"]}
        try:
            eng._resolve_disabled_skus()
        finally:
            sl.load_settings = orig_load
        check("a device-type whitelist doesn't freeze the fake strips",
              "10.98.0.1" not in eng._disabled_sku_ips, str(eng._disabled_sku_ips))

        # The send path: a fake goes to the catcher and is counted; a real address does not.
        sent = []

        class _Sock(object):
            def sendto(self, pkt, dest):
                sent.append(dest)

        before = sw._AIR_TX
        sw._sendto_safe(_Sock(), b"x", "10.98.0.1", 4003, "razer")
        sw._sendto_safe(_Sock(), b"x", "192.168.8.10", 4003, "razer")
        check("a fake strip's packet goes to the catcher, a real one to the light",
              sent == [("127.0.0.1", 9), ("192.168.8.10", 4003)], str(sent))
        check("...and only the catcher's is counted", sw._AIR_TX == before + 1)
        sw.air_set((), None)
        sent[:] = []
        sw._sendto_safe(_Sock(), b"x", "10.98.0.1", 4003, "razer")
        check("once stopped, nothing is redirected any more",
              sent == [("10.98.0.1", 4003)], str(sent))

        class _Bus(object):
            slot_of = {"10.98.0.7": 0}
        weng = sl.SceneEngine.__new__(sl.SceneEngine)
        weng._strip_bus = _Bus()
        weng._strip_mapping_suppress = weng._disabled_row_ips = weng._disabled_sku_ips = set()
        weng._strip_delay, weng._bridge_strip_ips, weng._seg_disabled = {}, set(), {}
        weng.strip_flush_hz = 40.0
        sw.air_set(["10.98.0.7"], ("127.0.0.1", 5))
        wcfg = json.loads(json.dumps(weng._strip_worker_cfg()))
        check("the worker config carries the redirect with the slot table",
              wcfg.get("air_ips") == ["10.98.0.7"] and wcfg.get("air_catcher") == ["127.0.0.1", 5],
              "%s %s" % (wcfg.get("air_ips"), wcfg.get("air_catcher")))
        sw.air_set((), None)
        cfg = {}
        sw.apply_msgs(cfg, [{"air_ips": wcfg["air_ips"], "air_catcher": wcfg["air_catcher"]}])
        check("a worker picks up the redirect from its config message",
              sw._AIR_IPS == {"10.98.0.7"} and sw._AIR_CATCHER == ("127.0.0.1", 5),
              "%s %s" % (sw._AIR_IPS, sw._AIR_CATCHER))
        sw.air_set((), None)
    finally:
        sl._write_settings_durably = real_write
        sl.SETTINGS_PATH = real_path
        os.unlink(tmp.name)


def part_geometry():
    """The live rig is a 4-row grid whose column count is derived from the device count, so
    this is the layout where appending devices would move every real light. Checked directly,
    since this Mac's own settings are a 2-row rig."""
    import stage_lighting as sl
    print("\n4-row stage: real lights keep their cells while fakes are on")
    for layout, n_real in ((4, 16), (3, 9), (2, 12), (1, 8)):
        eng = sl.SceneEngine.__new__(sl.SceneEngine)
        eng.virtual = sl.VirtualDriver(n_real)
        eng.row_layout = layout
        eng.row_variant = "audience"
        eng.grid_cols = 3
        eng._air_tail_start = None
        eng.virtual.set_length(n_real)
        cells = [eng._cell(i) for i in range(n_real)]
        rows = eng._rows()
        sides = (eng._front(), eng._back(), eng._circle())
        eng._air_tail_start = n_real
        eng.virtual.set_length(n_real + 20)
        check("%d-row: every real light keeps its cell" % layout,
              [eng._cell(i) for i in range(n_real)] == cells)
        check("%d-row: the rows hold exactly the real lights" % layout, eng._rows() == rows)
        check("%d-row: front, back and circle hold exactly the real lights" % layout,
              (eng._front(), eng._back(), eng._circle()) == sides)
        fake_cells = {eng._cell(i) for i in range(n_real, n_real + 20)}
        check("%d-row: no fake sits on a real light's cell" % layout,
              not (fake_cells & set(cells)))


def main():
    part_units()
    part_geometry()
    for workers in ("0", "2"):
        part_server(workers)
    print()
    print("FAILED: %s" % FAILED if FAILED else "all passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
