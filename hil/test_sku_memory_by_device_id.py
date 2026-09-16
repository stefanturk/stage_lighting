#!/usr/bin/env python3
"""A light's TYPE is remembered by its serial number, never by its DHCP address.

Background. _resolve_seg_counts caches "what kind of device is this" so a light that misses a
scan is not re-filed as a bulb and driven with colorwc -- which freezes a rope (#19, 2026-09-15,
see test_strip_never_gets_colorwc.py). That cache was keyed by IP.

An IP is a lease, not an identity. Observed 2026-09-16: the rig was powered on cold, the router
had lost its lease table (it lives in /tmp), and three lights came back on DIFFERENT addresses
(.115->.116, .101->.102, .178->.179). The health monitor followed them by serial and re-pointed
light_map -- but the SKU cache still had the OLD addresses, so at the new address the rope looked
like a device nothing was known about.

Two failures fall out of that, both tested here:
  1. A rope that moves address and misses the scan is filed as a bulb -> colorwc -> frozen rope.
  2. The stale entry never expires, so a DIFFERENT device that later gets handed that retired
     address inherits the rope's SKU and is driven as a 15-segment strip. Exactly the guest-light
     case: a friend's bulb joining the LAN must never inherit a departed rope's identity.

    python3 hil/test_sku_memory_by_device_id.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

ROPE_OLD = "10.97.0.1"      # where the rope lived before the power cut
ROPE_NEW = "10.97.0.9"      # where DHCP put it afterwards
BULB = "10.97.0.2"
ROPE_ID = "AA:BB:5C:E7:53:D8:74:48"
BULB_ID = "CC:DD:5C:E7:53:FF:0A:24"
GUEST_ID = "EE:FF:11:22:33:44:55:66"


class _Wire(object):
    """Fake the final sendto so a real GoveeDriver can be driven with no LAN."""

    def __init__(self):
        self.sent = []

    def install(self):
        def fake(sock, pkt, ip, port, what):
            self.sent.append((ip, what))
            return True
        self._real = sl._sendto_safe
        sl._sendto_safe = fake

    def restore(self):
        sl._sendto_safe = self._real

    def colorwc(self, ip):
        return sum(1 for i, w in self.sent if i == ip and w == "colorwc")


def _engine(light_map):
    eng = sl.SceneEngine(sl.VirtualDriver(len(light_map)), None, sl.TapTempo())
    eng.light_map = list(light_map)
    eng.real = sl.GoveeDriver(eng.light_map)
    eng.rearmed = []
    eng._strip_worker_rearm = lambda ip: eng.rearmed.append(ip)
    return eng


def _settle(pred, tries=50):
    """save_settings_keys writes on a daemon thread; give it a moment."""
    for _ in range(tries):
        try:
            data = json.loads(sl.SETTINGS_PATH.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        if pred(data):
            return data
        sl.time.sleep(0.02)
    return data


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", name, detail))

    tmp = tempfile.mkdtemp()
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tmp) / "settings.json"
    saved_devs = dict(sl._last_scan_devices)
    saved_ids = dict(sl._last_scan_ids)
    wire = _Wire()
    wire.install()
    try:
        # ── The rope is mapped and scanned normally ───────────────────────────
        sl.SETTINGS_PATH.write_text(json.dumps(
            {"device_id_map": {"0": ROPE_ID, "1": BULB_ID}}))
        sl._last_scan_devices.clear()
        sl._last_scan_ids.clear()
        sl._last_scan_devices.update({ROPE_OLD: "H61D3", BULB: "H14A1"})
        sl._last_scan_ids.update({ROPE_OLD: ROPE_ID, BULB: BULB_ID})

        eng = _engine([ROPE_OLD, BULB])
        eng._resolve_seg_counts()
        check("a scanned rope is a strip", 0 in eng._strip_indices)

        print("the type is filed under the serial, not the address")
        data = _settle(lambda d: d.get("id_skus"))
        check("its SKU is remembered by serial", data.get("id_skus", {}).get(ROPE_ID) == "H61D3",
              repr(data.get("id_skus")))
        check("...and the bulb's too", data.get("id_skus", {}).get(BULB_ID) == "H14A1")

        # ── The power cut: same rope, new address, silent through the scan ────
        print("a rope that moves address and misses the scan is still a rope")
        sl._last_scan_devices.pop(ROPE_OLD, None)
        sl._last_scan_ids.pop(ROPE_OLD, None)
        # The health monitor re-pointed light_map by serial, but nothing has heard
        # the rope's SKU at its new address yet.
        settings = json.loads(sl.SETTINGS_PATH.read_text())
        settings["device_id_map"] = {"0": ROPE_ID, "1": BULB_ID}
        sl.SETTINGS_PATH.write_text(json.dumps(settings))

        eng2 = _engine([ROPE_NEW, BULB])
        eng2._resolve_seg_counts()
        check("after a DHCP move + missed scan: still a strip", 0 in eng2._strip_indices,
              "this is the frozen-rope failure")
        before = wire.colorwc(ROPE_NEW)
        eng2.real.set_all(9, 9, 9, True, force=True)
        eng2.real.pulse_reassert(final=True)
        check("...and it receives no colorwc at the new address",
              wire.colorwc(ROPE_NEW) == before, "%d sent" % (wire.colorwc(ROPE_NEW) - before))

        # ── The retired address must not haunt whoever gets it next ───────────
        print("a retired address carries no memory")
        data = _settle(lambda d: ROPE_NEW in (d.get("ip_skus") or {})
                       or not (d.get("ip_skus") or {}))
        check("the departed address is not still on file as a rope",
              (data.get("ip_skus") or {}).get(ROPE_OLD) is None,
              repr(data.get("ip_skus")))
        check("no address-keyed entry outlives the map",
              set(data.get("ip_skus") or {}) <= {ROPE_NEW, BULB},
              repr(data.get("ip_skus")))

        # A friend's bulb joins and DHCP hands it the rope's old address.
        sl._last_scan_ids[ROPE_OLD] = GUEST_ID          # a different device entirely
        settings = json.loads(sl.SETTINGS_PATH.read_text())
        settings["device_id_map"] = {"0": GUEST_ID}
        sl.SETTINGS_PATH.write_text(json.dumps(settings))
        eng3 = _engine([ROPE_OLD])
        eng3._resolve_seg_counts()
        check("a guest device on the rope's old address is not driven as a strip",
              0 not in eng3._strip_indices,
              "inherited SKU %r" % (sl._last_scan_devices.get(ROPE_OLD),))

        # The rope is no longer in the map at all, so nothing should still be filed under its
        # serial either -- otherwise the cache grows forever with every device that ever visited.
        data = _settle(lambda d: ROPE_ID not in (d.get("id_skus") or {}))
        check("a serial that left the rig is forgotten",
              ROPE_ID not in (data.get("id_skus") or {}), repr(data.get("id_skus")))
    finally:
        wire.restore()
        sl.SETTINGS_PATH = real_path
        sl._last_scan_devices.clear()
        sl._last_scan_devices.update(saved_devs)
        sl._last_scan_ids.clear()
        sl._last_scan_ids.update(saved_ids)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
