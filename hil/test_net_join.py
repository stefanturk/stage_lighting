#!/usr/bin/env python3
"""A light that joins the rig's wifi is picked up within seconds, behind the scenes.

The router forwards its log to the Pi, and scripts/router_syslog.py passes on two kinds of line:
hostapd's AP-STA-CONNECTED (a device associated) and dnsmasq's DHCPACK (it got its address).
A DHCPACK right after an association is a JOIN. A DHCPACK on its own is a lease renewal, and must
do nothing -- reacting to one would blink a strip every few hours.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_net_join.py
"""
import inspect
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import stage_lighting as sl                                        # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %s  %-66s %s" % ("ok  " if ok else "FAIL", name, detail))


# Real lines from the Pi's journal, 2026-09-28 (the Stage Rope and Light 22 being plugged in),
# as the relay passes them on: the <PRI> tag stripped, the router's own timestamp kept.
STA = "Sep 28 15:05:10 lights hostapd: wlan0: AP-STA-CONNECTED 5c:e7:53:d8:74:48"
ACK = "Sep 28 15:05:14 lights dnsmasq-dhcp[24207]: DHCPACK(br-lan) 192.168.8.201 5c:e7:53:d8:74:48"
STA2 = "Sep 28 15:05:36 lights hostapd: wlan0: AP-STA-CONNECTED d0:c9:07:03:c1:58"
ACK2 = "Sep 28 15:05:39 lights dnsmasq-dhcp[24207]: DHCPACK(br-lan) 192.168.8.178 D0:C9:07:03:C1:58"


def parsing():
    print("reading the router's lines")
    check("an association", sl._parse_net_event(STA) == ("sta", "5c:e7:53:d8:74:48"))
    check("an address", sl._parse_net_event(ACK) == ("ack", "192.168.8.201", "5c:e7:53:d8:74:48"))
    check("upper-case MACs are matched to lower-case ones",
          sl._parse_net_event(ACK2)[2] == "d0:c9:07:03:c1:58")
    check("anything else is ignored",
          sl._parse_net_event("Sep 28 lights dnsmasq-dhcp[1]: DHCPREQUEST(br-lan) "
                              "192.168.8.201 5c:e7:53:d8:74:48") is None)


def joining():
    print("what counts as a join")
    t = sl._JoinTracker(window_s=60.0)
    check("an association alone is not yet a join", t.feed(STA, 100.0) is None)
    check("its address 4s later is", t.feed(ACK, 104.0) == ("192.168.8.201", "5c:e7:53:d8:74:48"))
    check("a second ACK for the same join is not a second join", t.feed(ACK, 105.0) is None)
    check("a lease renewal (no association before it) is ignored", t.feed(ACK, 4000.0) is None)
    t.feed(STA2, 200.0)
    check("an address long after the association is a renewal too", t.feed(ACK2, 400.0) is None)
    t.feed(STA2, 500.0)
    check("each device is paired with its own association",
          t.feed(ACK, 501.0) is None and t.feed(ACK2, 502.0) == ("192.168.8.178", "d0:c9:07:03:c1:58"))


class _Strips:
    def __init__(self):
        self.rearmed = []

    def rearm(self, ip):
        self.rearmed.append(ip)


def _engine(light_map, strip_ips=()):
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng.light_map = list(light_map)
    drv = sl.GoveeDriver.__new__(sl.GoveeDriver)
    drv._lock = threading.Lock()
    drv._ips = list(light_map)
    drv._last, drv._last_t, drv._last_true, drv._resting = {}, {}, {}, {}
    drv.strip_ips = frozenset(strip_ips)
    drv.unheard_gate, drv.heard_ips = True, frozenset()
    eng.real = drv
    eng._simulated, eng._sim_devices, eng._mapping_active = False, False, False
    eng._joining, eng._joining_lock, eng._rearm_t = set(), threading.Lock(), {}
    eng._strip_bus = None
    eng._strip_lock = threading.Lock()
    eng._strip_buf, eng._strip_n, eng._strip_rest_buf = {}, {}, {}
    eng._miss_counts, eng._strip_probe_ok_t, eng._light_heard_t = {}, {}, {}
    eng.strips = _Strips()
    eng.worker_rearmed = []
    eng._strip_worker_rearm = eng.worker_rearmed.append
    eng._resolve_seg_counts_live = lambda: None
    return eng


ROPE, BULB = "SER-ROPE", "SER-BULB"
IP_R, IP_B, IP_NEW = "192.168.8.200", "192.168.8.150", "192.168.8.201"


def acting():
    print("what the rig does about a join")
    tmp = tempfile.mkdtemp()
    real = (sl.SETTINGS_PATH, sl._diag_record, sl.discover_govee, sl.NET_JOIN_PROBE_WAITS,
            sl._device_net)
    log = []
    sl._diag_record = lambda kind, text, *a, **k: log.append(text)
    sl.NET_JOIN_PROBE_WAITS = (0.0, 0.0, 0.0)
    sl._device_net = lambda ip, bp=None: "bridged" if ip.startswith("192.168.68.") else "local"
    try:
        def fresh():
            sl.SETTINGS_PATH = Path(tmp) / "settings.json"
            sl.SETTINGS_PATH.write_text(json.dumps({
                "light_map": [IP_R, IP_B], "device_id_map": {"0": ROPE, "1": BULB}}))
            return _engine([IP_R, IP_B], strip_ips=[IP_R])

        # 2026-09-28: the Stage Rope came back on .201, its slot still pointing at .200.
        eng = fresh()
        sl._last_scan_ids[IP_NEW] = ROPE
        sl.discover_govee = lambda **k: [IP_NEW]
        eng._on_light_joined(IP_NEW, "5c:e7:53:d8:74:48")
        check("a light back on a new address: its slot follows it at once",
              eng.light_map == [IP_NEW, IP_B], "%r" % eng.light_map)
        check("...and the strip is re-armed exactly once",
              eng.strips.rearmed == [IP_NEW] and eng.worker_rearmed == [IP_NEW],
              "%r / %r" % (eng.strips.rearmed, eng.worker_rearmed))
        check("...so the watchdog seeing it come back will not blink it again",
              eng._rearmed_recently(IP_NEW))

        # Same address: a strip rebooted and lost its streaming mode.
        eng = fresh()
        sl._last_scan_ids[IP_R] = ROPE
        eng._miss_counts[IP_R] = 4
        sl.discover_govee = lambda **k: [IP_R]
        eng._on_light_joined(IP_R, "d0:c9:07:03:c1:58")
        check("a strip back on its own address is re-armed once",
              eng.strips.rearmed == [IP_R] and eng.worker_rearmed == [IP_R])
        check("...marked heard, and its miss count cleared",
              IP_R in eng.real.heard_ips and IP_R not in eng._miss_counts)
        eng._on_light_joined(IP_R, "d0:c9:07:03:c1:58")
        check("a second join moments later does not blink it again", eng.strips.rearmed == [IP_R])

        # Same address: a bulb. Its remembered colour would make the next frame a "duplicate".
        eng = fresh()
        sl._last_scan_ids[IP_B] = BULB
        eng.real._last[IP_B] = (255, 0, 0)
        sl.discover_govee = lambda **k: [IP_B]
        eng._on_light_joined(IP_B, "5c:e7:53:00:00:01")
        check("a bulb back on its own address is repainted, not re-armed",
              IP_B not in eng.real._last and eng.strips.rearmed == [])

        # A phone, or a Govee light that is not on the stage.
        eng = fresh()
        sl._last_scan_ids["192.168.8.120"] = "SER-GUEST"
        sl.discover_govee = lambda **k: ["192.168.8.120"]
        eng._on_light_joined("192.168.8.120", "aa:bb:cc:dd:ee:ff")
        check("a light not on the stage map is left alone",
              eng.light_map == [IP_R, IP_B] and eng.strips.rearmed == [])
        calls = []
        sl.discover_govee = lambda **k: calls.append(1) or []
        eng._on_light_joined("192.168.8.121", "aa:bb:cc:dd:ee:00")
        check("a device that never answers is asked a few times, then dropped",
              len(calls) == len(sl.NET_JOIN_PROBE_WAITS) and eng.light_map == [IP_R, IP_B])
        calls.clear()
        eng._mapping_active = True
        eng._on_light_joined("192.168.8.122", "aa:bb:cc:dd:ee:01")
        check("nothing is asked while Map is running", calls == [])
        eng._mapping_active = False
        eng._on_light_joined("192.168.68.40", "aa:bb:cc:dd:ee:02")
        check("an address on the bridged wifi is not ours to react to", calls == [])
    finally:
        (sl.SETTINGS_PATH, sl._diag_record, sl.discover_govee, sl.NET_JOIN_PROBE_WAITS,
         sl._device_net) = real

    src = inspect.getsource(sl.SceneEngine._strip_watchdog_loop)
    check("the strip watchdog stays out when a join has just re-armed the strip",
          "self._rearmed_recently(ip)" in src and "self._stamp_rearm(ip)" in src)
    src = inspect.getsource(sl.SceneEngine.start_health_monitor)
    check("the join listener starts with the health monitor", "self._net_event_loop" in src)


def main():
    parsing()
    joining()
    acting()
    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
