#!/usr/bin/env python3
"""The BRIDGE tile on the Health panel (2026-09-23).

Asked for before a gig where every light is reached across the router's bridge to the host's
house wifi: *"Can you add a Health item for health of the bridge to other wifi?"*

On the Pi the old uplink readers (read_uplink_signal, _wifi_names) are structurally empty —
iwinfo and uci live on the router — so the Pi asks the router over SSH and times the bridge
itself with pings. Five parts:

  * the parsers read REAL router output (captured from the rig 2026-09-23) and fail soft;
  * bridge_verdict turns a reading into up / weak / down with the right warnings;
  * the router being unreachable is "timing only", never an exception;
  * DOWN and UP fire once each with the outage length, WEAK waits and then rate-limits;
  * the real server publishes it, and the tile lays out at iPad size.

Nothing here needs the router or lights. The last two parts start a --sim server.

    python3 hil/test_bridge_health.py
"""
import json
import os
import _src  # noqa: E402  (program text: hub + parts)
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import stage_lighting as sl                                        # noqa: E402

PORT = 9098
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-60s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


# Captured from the rig's router (GL-SFT1200) 2026-09-23 with sl._BRIDGE_ROUTER_CMD.
INFO_5G = """sta1      ESSID: "HomeNet"
          Access Point: 92:83:C4:83:EC:77
          Mode: Client  Channel: 40 (5.200 GHz) HT Mode: VHT80
          Tx-Power: 0 dBm  Link Quality: 55/70
          Signal: -55 dBm  Noise: unknown
          Bit Rate: unknown
          Encryption: WPA2 PSK (CCMP)
          Type: nl80211  HW Mode(s): 802.11nac
"""
ROUTE = "default via 192.168.68.1 dev sta1 proto static src 192.168.68.56 metric 20 \n"
UCI = """wireless.default_radio0.device='radio0'
wireless.default_radio0.network='lan'
wireless.default_radio0.mode='ap'
wireless.default_radio0.ssid='RigNet'
wireless.guest2g.network='guest'
wireless.guest2g.mode='ap'
wireless.guest2g.ssid='GL-SFT1200-c75-Guest'
wireless.guest2g.disabled='1'
wireless.sta.mode='sta'
wireless.sta.device='radio1'
wireless.sta.network='wwan'
wireless.sta.ssid='HomeNet'
"""
# The same, bridged on the 2.4 radio instead, and weak.
INFO_24 = INFO_5G.replace("Channel: 40 (5.200 GHz)", "Channel: 11 (2.462 GHz)") \
                 .replace("Signal: -55", "Signal: -76")
# iwinfo on a client interface that isn't associated: no quoted ESSID.
INFO_DOWN = """sta1      ESSID: unknown
          Access Point: 00:00:00:00:00:00
          Mode: Client  Channel: unknown (unknown)
          Tx-Power: unknown  Link Quality: unknown/70
          Signal: unknown  Noise: unknown
"""


def _router(info, route=ROUTE, uci=UCI):
    sep = "\n" + sl._BRIDGE_SEP + "\n"
    return sep.join([info, route, uci])


def part_parse():
    print("the parsers read the router's real output")
    r = sl.parse_router_bridge(_router(INFO_5G))
    up = r["uplink"] or {}
    check("ssid", up.get("ssid") == "HomeNet", up.get("ssid"))
    check("5 GHz, channel 40", up.get("ghz") == 5.2 and up.get("channel") == 40,
          (up.get("ghz"), up.get("channel")))
    check("signal -55 dBm", up.get("signal_dbm") == -55, up.get("signal_dbm"))
    check("the house router's address from the default route", r["gateway"] == "192.168.68.1",
          r["gateway"])
    check("both network names from uci, guest AP ignored",
          r["names"] == {"local": "RigNet", "bridged": "HomeNet"}, r["names"])
    r = sl.parse_router_bridge(_router(INFO_24))
    check("2.4 GHz bridge reads as 2.4", (r["uplink"] or {}).get("ghz") == 2.462,
          (r["uplink"] or {}).get("ghz"))
    r = sl.parse_router_bridge(_router(INFO_DOWN, route=""))
    check("an unassociated client radio is uplink None", r["uplink"] is None, r["uplink"])
    check("...and no default route, no gateway", r["gateway"] is None)
    for junk in ("", "garbage\n@@@\n@@@\n@@@\n@@@", None, "\x00\xff"):
        try:
            r = sl.parse_router_bridge(junk)
            ok = r["uplink"] is None and r["gateway"] is None
        except Exception as e:
            ok, r = False, e
        check("garbage in, nothing out, no raise: %r" % (junk,), ok, r)
    # The split-out parsers are the SAME code the local readers run.
    check("read_uplink_signal goes through _parse_uplink_info",
          "return _parse_uplink_info(out)" in _src.stage_source())


def part_verdict():
    print("bridge_verdict: up / weak / down, and why")
    good = sl.parse_router_bridge(_router(INFO_5G))
    b = sl.bridge_verdict(good, [5.0, 6.0, 7.0, 9.0, 26.0], 5)
    check("healthy 5 GHz bridge is up, no warnings", b["state"] == "up" and not b["warn"],
          (b["state"], b["warn"]))
    check("median and p90 round trip", b["rtt_ms"] == 7.0 and b["rtt_p90_ms"] == 26.0,
          (b["rtt_ms"], b["rtt_p90_ms"]))
    check("0% lost", b["loss_pct"] == 0.0, b["loss_pct"])
    check("signal in words", b["signal_word"] == "great", b["signal_word"])
    check("names the house wifi", b["ssid"] == "HomeNet")

    b = sl.bridge_verdict(sl.parse_router_bridge(_router(INFO_24)), [5.0] * 5, 5)
    check("2.4 GHz and weak signal both warn", b["state"] == "weak" and
          b["warn"] == ["on 2.4 GHz", "weak signal"], b["warn"])
    b = sl.bridge_verdict(good, [5.0, 5.0, 5.0, 5.0], 5)
    check("1 of 5 pings lost = 20% = weak", b["state"] == "weak" and b["loss_pct"] == 20.0
          and "20% lost" in b["warn"], (b["loss_pct"], b["warn"]))
    b = sl.bridge_verdict(good, [60.0, 70.0, 80.0, 90.0, 99.0], 5)
    check("p90 over 50ms warns slow", b["warn"] == ["slow"], b["warn"])
    b = sl.bridge_verdict(good, [], 5)
    check("router says associated but pings all lost: weak, NOT down",
          b["state"] == "weak" and b["warn"] == ["house router not answering"],
          (b["state"], b["warn"]))
    b = sl.bridge_verdict(sl.parse_router_bridge(_router(INFO_DOWN, route="")), None, 5)
    check("router says not associated: down", b["state"] == "down", b["state"])
    check("...still named, from uci", b["ssid"] == "HomeNet", b["ssid"])
    b = sl.bridge_verdict(None, [8.0] * 5, 5)
    check("no router, pings fine: up on timing alone",
          b["state"] == "up" and b["source"] == "timing", (b["state"], b["source"]))
    b = sl.bridge_verdict(None, [], 5)
    check("no router, every ping lost: down", b["state"] == "down", b["state"])
    b = sl.bridge_verdict(None, None, 5)
    check("nothing to go on: unknown (tile hidden)", b["state"] == "unknown", b["state"])


def part_ssh_failure():
    print("the router can't be asked: None, never an exception")
    real_run, real_exists, real_load = subprocess.run, os.path.exists, sl.load_settings
    try:
        sl.load_settings = lambda: {"router_ssh_key": "/nonexistent/key"}
        check("no key: None, and ssh never runs", sl.read_router_bridge() is None)
        os.path.exists = lambda p: True

        def boom(*a, **k):
            raise subprocess.TimeoutExpired(a[0], 5)
        subprocess.run = boom
        check("ssh times out: None", sl.read_router_bridge() is None)

        class R(object):
            returncode = 255
            stdout = b""
        subprocess.run = lambda *a, **k: R()
        check("ssh refused (exit 255): None", sl.read_router_bridge() is None)

        seen = {}

        class OK(object):
            returncode = 0
            stdout = _router(INFO_5G).encode()

        def ok(cmd, **k):
            seen["cmd"], seen["timeout"] = cmd, k.get("timeout")
            return OK()
        subprocess.run = ok
        r = sl.read_router_bridge()
        check("ssh answers: parsed", (r or {}).get("gateway") == "192.168.68.1", r)
        check("BatchMode so a missing key can't hang on a password prompt",
              "BatchMode=yes" in seen["cmd"], seen["cmd"])
        check("the legacy algorithms dropbear needs",
              "KexAlgorithms=+diffie-hellman-group14-sha1" in seen["cmd"])
        check("hard timeout", seen["timeout"] == sl.BRIDGE_SSH_TIMEOUT_S, seen["timeout"])
        subprocess.run = boom
        check("bridge_ping can't run: None (not [] = all lost)", sl.bridge_ping("1.2.3.4") is None)
    finally:
        subprocess.run, os.path.exists, sl.load_settings = real_run, real_exists, real_load


def _events(kind):
    with sl._TM_LOCK:
        return [list(e) for e in sl._TM_EVENTS if e[1] == kind]


class _Eng(object):
    """Enough engine to run the REAL _bridge_poll."""
    _bridge_poll = sl.SceneEngine._bridge_poll

    def __init__(self):
        self.light_map = ["192.168.8.20", "192.168.68.60", "192.168.68.61", None, "10.98.0.1"]
        self.offline_indices = set()
        self._cached_bridge_prefixes = ["192.168.68."]
        self._bridge = None
        self._bridge_down_since = None
        self._bridge_warn_since = None
        self._bridge_weak_t = None


def part_events():
    print("DOWN / UP once each with the outage length; WEAK waits, then rate-limits")
    e = _Eng()
    good = sl.parse_router_bridge(_router(INFO_5G))
    down = sl.parse_router_bridge(_router(INFO_DOWN, route=""))
    n0 = {k: len(_events(k)) for k in ("BRIDGE-DOWN", "BRIDGE-UP", "BRIDGE-WEAK")}
    b = e._bridge_poll(good, [5.0] * 5, 5, now=1000.0)
    check("counts only the bridged lights (not local, not test fakes)",
          b["lights_total"] == 2 and b["lights_up"] == 2, (b["lights_up"], b["lights_total"]))
    e.offline_indices = {2}
    b = e._bridge_poll(good, [5.0] * 5, 5, now=1030.0)
    check("a bridged light down shows in the count", b["lights_up"] == 1, b["lights_up"])
    e.offline_indices = set()
    check("up: no events", all(len(_events(k)) == n0[k] for k in n0))
    e._bridge_poll(down, None, 5, now=1060.0)
    e._bridge_poll(down, None, 5, now=1090.0)
    b = e._bridge_poll(down, None, 5, now=1120.0)
    d = _events("BRIDGE-DOWN")[n0["BRIDGE-DOWN"]:]
    check("three down polls, ONE BRIDGE-DOWN", len(d) == 1, len(d))
    check("...saying how many lights it cut off", d and "2 bridged lights unreachable" in d[0][3],
          d and d[0][3])
    check("down_s counts from the first down poll", b.get("down_s") == 60.0, b.get("down_s"))
    e._bridge_poll(good, [5.0] * 5, 5, now=1150.0)
    e._bridge_poll(good, [5.0] * 5, 5, now=1180.0)
    u = _events("BRIDGE-UP")[n0["BRIDGE-UP"]:]
    check("ONE BRIDGE-UP", len(u) == 1, len(u))
    check("...with the outage length (1m 30s)", u and "back after 1m 30s" in u[0][3],
          u and u[0][3])
    check("after coming back, down_s is gone", "down_s" not in e._bridge)

    slow = [60.0, 70.0, 80.0, 90.0, 99.0]
    e._bridge_poll(good, slow, 5, now=2000.0)
    w = _events("BRIDGE-WEAK")[n0["BRIDGE-WEAK"]:]
    check("one weak poll: no event yet", len(w) == 0, len(w))
    e._bridge_poll(good, slow, 5, now=2030.0)
    w = _events("BRIDGE-WEAK")[n0["BRIDGE-WEAK"]:]
    check("weak for 30s: BRIDGE-WEAK", len(w) == 1, len(w))
    check("...saying why", w and w[0][3] == "Bridge to HomeNet: slow", w and w[0][3])
    for k in range(1, 19):                       # 9 more minutes of weak
        e._bridge_poll(good, slow, 5, now=2030.0 + 30 * k)
    w = _events("BRIDGE-WEAK")[n0["BRIDGE-WEAK"]:]
    check("still weak 9 minutes later: no repeat", len(w) == 1, len(w))
    e._bridge_poll(good, slow, 5, now=2030.0 + sl.BRIDGE_WEAK_GAP_S)
    w = _events("BRIDGE-WEAK")[n0["BRIDGE-WEAK"]:]
    check("10 minutes on: one reminder", len(w) == 2, len(w))
    e._bridge_poll(good, [5.0] * 5, 5, now=3000.0)
    check("recovered: warn timer cleared", e._bridge_warn_since is None)


def _get(path, timeout=3):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=timeout) as r:
        return json.loads(r.read())


import _hermetic  # noqa: E402
PROG = _hermetic.hermetic_copy()      # never this machine's own settings.json


def _start_server():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen(
        [sys.executable, "-u", PROG,
         "--sim", "4x15,8x1", "--port", str(PORT), "--strip-workers", "0"],
        cwd=os.path.dirname(PROG), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(200):
        if proc.poll() is not None:
            raise SystemExit("server exited early")
        try:
            _get("/state", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise SystemExit("server never answered /state on port %d" % PORT)


def part_server():
    print("the real server publishes it")
    d = _get("/metrics")
    check("health.bridge is present (None in --sim)", "bridge" in d["health"]
          and d["health"]["bridge"] is None, d["health"].get("bridge"))
    check("bridge_rtt_ms and bridge_loss_pct series",
          "bridge_rtt_ms" in d["series"] and "bridge_loss_pct" in d["series"],
          sorted(k for k in d["series"] if k.startswith("bridge")))


BRIDGES = {
    "up": {"source": "router", "ssid": "HomeNet", "ghz": 5.2, "channel": 40, "signal_dbm": -55,
           "signal_word": "great", "rtt_ms": 14.2, "rtt_p90_ms": 26.0, "loss_pct": 0.0,
           "warn": [], "state": "up", "lights_total": 1, "lights_up": 1},
    "weak": {"source": "router", "ssid": "HomeNet", "ghz": 2.462, "channel": 11,
             "signal_dbm": -76, "signal_word": "weak", "rtt_ms": 80.0, "rtt_p90_ms": 99.0,
             "loss_pct": 20.0, "warn": ["on 2.4 GHz", "weak signal", "20% lost", "slow"],
             "state": "weak", "lights_total": 1, "lights_up": 1},
    "down": {"source": "router", "ssid": "HomeNet", "ghz": None, "channel": None,
             "signal_dbm": None, "signal_word": None, "rtt_ms": None, "rtt_p90_ms": None,
             "loss_pct": None, "warn": [], "state": "down", "down_s": 95.0,
             "lights_total": 1, "lights_up": 0},
}


def part_layout():
    print("the BRIDGE tile at iPad size")
    try:
        from playwright.sync_api import sync_playwright
        from _hermetic import launch_browser
    except ImportError:
        check("playwright is installed", False, "pip install playwright && playwright install chromium")
        return
    cur = ["up"]

    def doctor(route):
        r = route.fetch()
        d = r.json()
        if "health" in d:                  # not /metrics?past=1, which has no health block
            d["health"]["bridge"] = BRIDGES[cur[0]]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(d))

    with sync_playwright() as p:
        b = launch_browser(p)
        pg = b.new_page(viewport={"width": 1024, "height": 768})
        pg.goto("http://127.0.0.1:%d/" % PORT)
        pg.wait_for_timeout(600)
        pg.evaluate("openHealth()")
        pg.wait_for_timeout(1200)
        check("no bridge reading: five tiles (BPM included), no BRIDGE",
              pg.locator(".health-tile").count() == 5 and
              pg.locator('[data-tile="bridge"]').count() == 0)
        pg.close()
        for w, hgt in ((1024, 768), (768, 1024)):
            tag = "%dx%d" % (w, hgt)
            for state, dot, sub in (("up", "", "5 GHz · great signal · 14 ms"),
                                    ("weak", "warn", "on 2.4 GHz · weak signal · 20% lost · slow"),
                                    ("down", "bad", "down 1m 35s · 1 light cut off")):
                cur[0] = state
                pg = b.new_page(viewport={"width": w, "height": hgt})
                pg.route("**/metrics*", doctor)
                pg.goto("http://127.0.0.1:%d/" % PORT)
                pg.wait_for_timeout(600)
                pg.evaluate("openHealth()")
                pg.wait_for_timeout(1200)
                t = pg.locator('[data-tile="bridge"]')
                check("%s %s: BRIDGE tile shown" % (tag, state), t.count() == 1)
                if not t.count():
                    pg.close()
                    continue
                cls = t.get_attribute("class")
                check("%s %s: colour" % (tag, state),
                      (dot in cls.split()) if dot else cls.strip() == "health-tile", cls)
                check("%s %s: names HomeNet" % (tag, state),
                      t.locator(".t-main").inner_text().strip() == "HomeNet",
                      t.locator(".t-main").inner_text())
                got = t.locator(".t-sub").inner_text().strip()
                check("%s %s: says why" % (tag, state), got == sub, got)
                boxes = [pg.locator(".health-tile").nth(i).bounding_box()
                         for i in range(pg.locator(".health-tile").count())]
                check("%s %s: six tiles on screen" % (tag, state), len(boxes) == 6 and all(
                    bx["y"] + bx["height"] <= hgt and bx["x"] + bx["width"] <= w for bx in boxes),
                    len(boxes))
                if w == 1024:
                    check("%s %s: one row of five" % (tag, state),
                          len({round(bx["y"]) for bx in boxes}) == 1)
                over = pg.evaluate("""() => {
                    const i = document.querySelector('.health-inner');
                    return [document.documentElement.scrollWidth - innerWidth,
                            i.scrollWidth - i.clientWidth]; }""")
                check("%s %s: nothing overflows sideways" % (tag, state),
                      over[0] <= 0 and over[1] <= 0, over)
                if state == "up" and w == 1024:
                    t.click()
                    pg.wait_for_timeout(300)
                    cap = pg.locator("#health-spark .health-cap").inner_text()
                    check("tapping it charts the round trip", "round trip" in cap, cap)
                pg.close()
        b.close()


def main():
    part_parse()
    part_verdict()
    part_ssh_failure()
    part_events()
    proc = _start_server()
    try:
        part_server()
        part_layout()
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
    print()
    print("FAILED: %s" % FAILED if FAILED else "all passed")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
