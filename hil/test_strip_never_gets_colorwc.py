#!/usr/bin/env python3
"""A strip must never receive a colorwc from the bulb driver.

Found live 2026-09-15 on rope #19 (an H61D3): it sat frozen on purple while its strip worker
streamed razer frames to it at 40Hz. A sniff with sender ports showed the MAIN process's bulb
socket also sending it colorwc ~18x/s -- the Beat Light pulse envelope. A colorwc knocks an H61D3
out of streaming mode, so the frames were ignored.

The chain:
  1. The strip missed the boot scan (router outage), so _resolve_seg_counts saw SKU "" and filed
     it as a 1-segment bulb.
  2. The bulb driver painted it -> GoveeDriver._last_true[ip], which is never cleared.
  3. A later scan found its real SKU and it became a strip again -- but pulse_reassert has no
     strip skip, so every Beat Light pulse re-sent that stale colorwc.

This drives a real SceneEngine + real GoveeDriver; only the final sendto is faked. Settings are
redirected to a temp file so the test cannot rewrite the live settings.json.

    python3 hil/test_strip_never_gets_colorwc.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

ROPE = "10.97.0.1"     # an H61D3 rope
BULB = "10.97.0.2"     # an H14A1 bulb
ROPE_ID = "AA:BB:5C:E7:53:D8:74:48"   # the serial, which no DHCP lease can change
BULB_ID = "CC:DD:5C:E7:53:FF:0A:24"


class _Wire(object):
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


def _engine():
    eng = sl.SceneEngine(sl.VirtualDriver(2), None, sl.TapTempo())
    eng.light_map = [ROPE, BULB]
    eng.real = sl.GoveeDriver(eng.light_map)
    eng.rearmed = []
    eng._strip_worker_rearm = lambda ip: eng.rearmed.append(ip)
    return eng


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-60s %s" % ("ok" if ok else "FAIL", name, detail))

    tmp = tempfile.mkdtemp()
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tmp) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    saved_scan = dict(sl._last_scan_devices)
    saved_ids = dict(sl._last_scan_ids)
    wire = _Wire()
    wire.install()
    try:
        print("the rope #19 sequence, replayed")
        sl._last_scan_devices.pop(ROPE, None)            # missed the boot scan
        sl._last_scan_ids.pop(ROPE, None)
        sl._last_scan_devices[BULB] = "H14A1"
        sl._last_scan_ids[BULB] = BULB_ID
        eng = _engine()
        eng._resolve_seg_counts()
        check("a rope with no SKU on a fresh process is filed as a bulb", 0 not in eng._strip_indices,
              "nothing is known about it yet -- unavoidable")
        eng.real.set_light(0, 128, 0, 255, True, force=True)  # the bulb path paints it purple
        check("...and the bulb driver paints it", wire.colorwc(ROPE) == 1)

        sl._last_scan_devices[ROPE] = "H61D3"           # the next scan hears it
        sl._last_scan_ids[ROPE] = ROPE_ID
        eng._resolve_seg_counts()
        check("the next scan makes it a strip", 0 in eng._strip_indices)
        check("...which re-arms its stream exactly once", eng.rearmed == [ROPE], repr(eng.rearmed))
        check("...and the bulb driver forgets it", ROPE not in eng.real._last_true)

        before = wire.colorwc(ROPE)
        eng.real.pulse_blend = 0.3
        for _ in range(20):
            eng.real.pulse_reassert(final=False)
            eng.real.pulse_reassert(final=True)
        eng.real.reassert_stale(0.0)
        eng.real.reassert_idle()
        eng.real.set_all(255, 0, 0, True, force=True)
        eng.real.set_light(0, 0, 255, 0, True, force=True)
        check("pulse / stale / idle reasserts, set_all, set_light: zero colorwc",
              wire.colorwc(ROPE) == before, "%d sent" % (wire.colorwc(ROPE) - before))
        check("...while the bulb still gets them", wire.colorwc(BULB) > 0)

        eng._resolve_seg_counts()
        check("a re-resolve with no change does not re-arm again", eng.rearmed == [ROPE])

        print("a known strip that misses a scan stays a strip")
        persisted = json.loads(sl.SETTINGS_PATH.read_text()) if sl.SETTINGS_PATH.exists() else {}
        # save_settings_keys writes on a daemon thread; wait for it.
        for _ in range(50):
            persisted = json.loads(sl.SETTINGS_PATH.read_text())
            if persisted.get("id_skus", {}).get(ROPE_ID):
                break
            sl.time.sleep(0.02)
        check("the rope's SKU is persisted under its serial",
              persisted.get("id_skus", {}).get(ROPE_ID) == "H61D3",
              repr(persisted.get("id_skus")))

        sl._last_scan_devices.pop(ROPE, None)            # same process, a scan misses it
        eng._resolve_seg_counts()
        check("same process: still a strip", 0 in eng._strip_indices)

        eng2 = _engine()                                 # a restart during an outage
        eng2._resolve_seg_counts()
        check("after a restart with the rope silent: still a strip", 0 in eng2._strip_indices)
        eng2.real.set_all(9, 9, 9, True, force=True)
        eng2.real.pulse_reassert(final=True)
        check("...and it gets no colorwc", wire.colorwc(ROPE) == before,
              "%d sent" % (wire.colorwc(ROPE) - before))
        check("...and nothing is re-armed (it was never a bulb here)", eng2.rearmed == [])
    finally:
        wire.restore()
        sl.SETTINGS_PATH = real_path
        sl._last_scan_devices.clear()
        sl._last_scan_devices.update(saved_scan)
        sl._last_scan_ids.clear()
        sl._last_scan_ids.update(saved_ids)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
