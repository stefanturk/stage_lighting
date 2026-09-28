#!/usr/bin/env python3
"""A light that joins the rig's wifi is picked up within seconds, behind the scenes.

The router forwards its log to the Pi, and scripts/router_syslog.py passes on two kinds of line:
hostapd's AP-STA-CONNECTED (a device associated) and dnsmasq's DHCPACK (it got its address).
A DHCPACK right after an association is a JOIN. A DHCPACK on its own is a lease renewal, and must
do nothing -- reacting to one would blink a strip every few hours.

Nothing here needs lights, a desk, or the router.

    python3 hil/test_net_join.py
"""
import os
import sys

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


def main():
    parsing()
    joining()
    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
