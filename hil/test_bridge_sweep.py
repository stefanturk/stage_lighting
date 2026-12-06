#!/usr/bin/env python3
"""A light on the bridged network is only reachable by a unicast sweep.

Why this exists. Since the rig moved to the Pi, a Govee light on the house wifi has been
invisible to discovery, and the reason is structural rather than a bug anyone introduced:

  - A broadcast cannot cross a routed boundary, so the broadcast sweep never reaches it.
  - The directed-broadcast branch needs a local interface ON that subnet to send from, and the
    Pi holds no address there at all (it reaches the bridged net through the router's NAT).
  - _arp_ips() only ever lists hosts on the rig's own wire, so the unicast list never names it.

So nothing in discover_govee was ever addressed to it. _bridge_sweep_targets is the fix: probe
every host address under each configured bridge prefix directly, because a unicast packet is the
only kind that arrives.

What this file pins is the SHAPE of that sweep, which is the part that goes wrong quietly. A
sweep that also ran on the strip watchdog's health check would put hundreds of extra packets on
the air every few seconds; a sweep that expanded a short prefix like "192.168." would address
65,536 hosts instead of 254; a sweep with no ceiling would turn a /22 uplink into a multi-second
flood of a stranger's network. None of those raise — they just make the rig slow or rude.

    python3 hil/test_bridge_sweep.py
"""
import json
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    print("the sweep addresses a whole /24 and no more")
    t = sl._bridge_sweep_targets(["192.168.68."])
    check("254 host addresses", len(t) == 254, str(len(t)))
    check("...from .1 to .254", t[0] == "192.168.68.1" and t[-1] == "192.168.68.254",
          "%s .. %s" % (t[0], t[-1]))
    check("never .0 or .255", "192.168.68.0" not in t and "192.168.68.255" not in t,
          "the network and broadcast addresses are not hosts")

    print("a short prefix is not expanded")
    # "192.168." describes 65,536 addresses. Expanding it would take over four minutes at the
    # sweep's pacing and hammer a network the user never pointed us at — the prefix simply is
    # not a /24, so it names no sweepable range.
    check("a two-octet prefix yields nothing", sl._bridge_sweep_targets(["192.168."]) == [])
    check("a prefix with no trailing dot yields nothing",
          sl._bridge_sweep_targets(["192.168.68"]) == [],
          "startswith() matching depends on that dot elsewhere too")

    print("a wide uplink is capped")
    # the home network hands the router a /22 — 1016 host addresses. _bridge_iface_prefixes turns that
    # into four prefixes, and without a ceiling every Map scan would sweep all of them.
    wide = ["192.168.68.", "192.168.69.", "192.168.70.", "192.168.71."]
    t4 = sl._bridge_sweep_targets(wide)
    check("capped at BRIDGE_SWEEP_MAX", len(t4) == sl.BRIDGE_SWEEP_MAX, str(len(t4)))
    check("...and the cap is well under a /22", sl.BRIDGE_SWEEP_MAX < 1016,
          "%d of 1016" % sl.BRIDGE_SWEEP_MAX)
    check("the cap stops mid-range rather than dropping a prefix",
          t4[-1].startswith("192.168.70."), t4[-1])

    print("an address already being probed is not probed twice")
    skip = {"192.168.68.5", "192.168.68.200"}
    t5 = sl._bridge_sweep_targets(["192.168.68."], skip=skip)
    check("skipped addresses are absent", not (skip & set(t5)))
    check("...and only those", len(t5) == 254 - len(skip), str(len(t5)))

    print("the bridge interface is looked up by a name that exists")
    # The default was "wlan-sta0" for months, which is not what this router calls it — verified
    # live 2026-09-16, wireless.sta.ifname='sta1'. A wrong name fails silently: the function
    # returns [] and _ensure_bridge_prefixes_detected simply never detects anything.
    check("sta1 is tried", "sta1" in sl.BRIDGE_IFACE_CANDIDATES,
          " ".join(sl.BRIDGE_IFACE_CANDIDATES))
    check("a missing interface gives no prefixes",
          sl._bridge_iface_prefixes("definitely-not-an-iface") == [])
    # Asserting that an explicit name ALSO returns [] would prove nothing — every name returns []
    # on a machine with no such interface, for reasons that have nothing to do with dispatch. Ask
    # the dispatch which names it actually tried instead.
    tried = []
    _real_one = sl._bridge_iface_prefixes_one
    sl._bridge_iface_prefixes_one = lambda n: (tried.append(n) or [])
    try:
        sl._bridge_iface_prefixes()
        default_tried = list(tried)
        del tried[:]
        sl._bridge_iface_prefixes("en9")
        explicit_tried = list(tried)
        del tried[:]
        sl._bridge_iface_prefixes_one = lambda n: (tried.append(n) or ["10.1.2."])
        first_hit = sl._bridge_iface_prefixes()
    finally:
        sl._bridge_iface_prefixes_one = _real_one
    check("with nothing set, every candidate is tried",
          default_tried == list(sl.BRIDGE_IFACE_CANDIDATES), " ".join(default_tried))
    check("an explicit name is the ONLY one tried",
          explicit_tried == ["en9"], " ".join(explicit_tried),)
    check("the first interface that answers wins",
          first_hit == ["10.1.2."] and tried == [sl.BRIDGE_IFACE_CANDIDATES[0]],
          "stops at %s rather than merging every candidate" % " ".join(tried))

    print("the sweep runs on a full scan and NOT on the watchdog's health check")
    got = _run_discovery(broadcast=True)
    check("a bridged responder is discovered on a full scan", got["found_responder"],
          "the stand-in replies on fixed 4002, as a real light does")
    # Breadth cannot be measured by counting arrivals at the responder: it is bound to one
    # address, so the other 253 probes land on loopback addresses nothing is listening on and
    # are invisible to it. Ask discovery what it asked the sweep for instead.
    check("the sweep was handed the configured bridge prefixes",
          [c[0] for c in got["sweeps"]] == [["127.0.0."]], repr(got["sweeps"]))
    check("...and it addressed the whole /24",
          got["sweeps"] and got["sweeps"][0][1] == 254,
          str(got["sweeps"][0][1]) if got["sweeps"] else "never called")
    quiet = _run_discovery(broadcast=False)
    # The strip watchdog calls discover_govee(broadcast=False) every few seconds. A sweep there
    # would be hundreds of extra packets per cycle, forever.
    check("a targeted health check sweeps nothing", quiet["sweeps"] == [],
          "%d sweeps — the watchdog must stay cheap" % len(quiet["sweeps"]))

    print("on the Pi, the bridged subnet is read from the router")
    # the home network itself is a /22 (router uplink 192.168.68.61/22, 2026-09-28), and so was
    # Bryan's venue. On the Pi there is no uplink interface to read locally, so detection used
    # to return nothing and 69-71.x lights were never accepted.
    saved = (sl._bridge_iface_prefixes, sl._router_run, sl._on_router, sl.load_settings,
             sl.mutate_settings)
    written = {}
    try:
        sl._bridge_iface_prefixes = lambda name=None: []
        sl._on_router = lambda: False
        sl._router_run = lambda cmd: ("    inet 192.168.68.61/22 brd 192.168.71.255 scope "
                                      "global sta1\n") if cmd.startswith("ip -4 addr show") else None
        sl.load_settings = lambda: {"bridge_prefixes": ["192.168.68."]}

        def _mut(fn):
            d = {}
            fn(d)
            written.update(d)
        sl.mutate_settings = _mut
        check("the router's uplink subnet becomes prefixes",
              sl._router_uplink_prefixes() == ["192.168.68.", "192.168.69.", "192.168.70.",
                                               "192.168.71."], repr(sl._router_uplink_prefixes()))
        sl._ensure_bridge_prefixes_detected()
        check("...and the missing /24s are added to bridge_prefixes",
              written.get("bridge_prefixes") == ["192.168.68.", "192.168.69.", "192.168.70.",
                                                 "192.168.71."], repr(written))
        sl._router_run = lambda cmd: None
        check("a router that can't be asked adds nothing", sl._router_uplink_prefixes() == [])
    finally:
        (sl._bridge_iface_prefixes, sl._router_run, sl._on_router, sl.load_settings,
         sl.mutate_settings) = saved

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


def _run_discovery(broadcast):
    """Drive the REAL discover_govee against a stand-in light on loopback.

    The stand-in answers on fixed port 4002, which is what a real Govee device does — measured
    against a live rope 2026-09-16, and the opposite of what the plan had assumed. That detail is
    the whole reason this path needs a router port-forward to work across the bridge, so the
    stand-in must not quietly model the easier behaviour.
    """
    state = {"probes": 0, "found_responder": False, "sweeps": []}
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    rx.bind(("127.0.0.1", 4001))
    rx.settimeout(0.2)
    stop = threading.Event()

    def _serve():
        reply = json.dumps({"msg": {"cmd": "scan", "data": {
            "ip": "127.0.0.9", "device": "AA:BB", "sku": "H6199"}}}).encode()
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while not stop.is_set():
            try:
                _data, addr = rx.recvfrom(4096)
            except socket.timeout:
                continue
            state["probes"] += 1
            tx.sendto(reply, (addr[0], 4002))

    th = threading.Thread(target=_serve, daemon=True)
    th.start()

    fixture = {"bridge_prefixes": ["127.0.0."], "sku_whitelist": [], "lan_iface": "lo0"}
    saved = (sl.load_settings, sl._arp_ips, sl._lan_iface, sl._iface_broadcasts,
             sl._resolve_unknown_segments, sl._bridge_sweep_targets)
    _real_sweep = sl._bridge_sweep_targets

    def _spy_sweep(prefixes, **kw):
        out = _real_sweep(prefixes, **kw)
        state["sweeps"].append((list(prefixes), len(out)))
        return out

    sl._bridge_sweep_targets = _spy_sweep
    sl.load_settings = lambda: dict(fixture)
    sl._arp_ips = lambda: []
    sl._lan_iface = lambda: None
    sl._iface_broadcasts = lambda: []          # never broadcast on the real network from a test
    sl._resolve_unknown_segments = lambda *a, **k: None
    try:
        found = sl.discover_govee(timeout=1.0, broadcast=broadcast)
        state["found_responder"] = "127.0.0.9" in found
    finally:
        (sl.load_settings, sl._arp_ips, sl._lan_iface, sl._iface_broadcasts,
         sl._resolve_unknown_segments, sl._bridge_sweep_targets) = saved
        stop.set()
        th.join(timeout=2.0)
        rx.close()
    return state


if __name__ == "__main__":
    sys.exit(main())
