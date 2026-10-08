#!/usr/bin/env python3
"""DMX pars ride the same engine as the Govee lights.

Groundwork for the ZQ01641 pars on a ProX X-DMX2USB via OLA (2026-10-07, before the hardware
arrived). A fixture is a light_map entry "dmx:<start>", one segment, painted through
GoveeDriver._send_ip into DmxOutput. On a simulated rig with 4 DMX fixtures and two strips:

  1. They are plain 1-segment lights, never strips.
  2. A scene's colour lands on each fixture's RGB channels; the fixed channels (dimmer, strobe,
     mode, speed) hold their constants.
  3. Off is a true 0, not the Govee keep-awake 1,1,1.
  4. Beat Light boosts them like a bulb.
  5. The sender thread actually pushes frames, and an animating scene moves them.
  6. No DMX address reaches a socket, a scan or a probe.

    python3 hil/test_dmx_output.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def chans(dmx, addr):
    st = sl.dmx_start(addr) - 1
    return list(dmx.buf[st:st + dmx.footprint])


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    leaked = []
    real_send = sw._sendto_safe

    def spy_send(sock, pkt, ip, port, kind):
        if sl.is_dmx(ip):
            leaked.append((kind, ip))
        return real_send(sock, pkt, ip, port, kind)

    sw._sendto_safe = spy_send
    if hasattr(sl, "_sendto_safe"):
        sl._sendto_safe = spy_send
    try:
        eng = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
        sl._engine_ref[0] = eng
        eng.sim_devices("1x45,1x12,4xdmx", "drop")
        dmx = sl.dmx_output()
        addrs = [a for a in eng.light_map if sl.is_dmx(a)]
        idx = [eng.light_map.index(a) for a in addrs]

        print("1. plain 1-segment lights")
        check("four fixtures at 1, 8, 15, 22", addrs == ["dmx:1", "dmx:8", "dmx:15", "dmx:22"],
              addrs)
        check("none of them is a strip", not (set(idx) & set(eng._strip_indices)),
              "strips %s" % sorted(eng._strip_indices))
        check("one slot each", all(len(eng._dev_slot_list(i)) == 1 for i in idx))

        print("2. a scene's colour lands on the RGB channels")
        eng._update_staged_color(0, 80, 255)
        eng.set_scene("all", instant=True, reason="test")
        time.sleep(1.5)
        got = [chans(dmx, a) for a in addrs]
        check("blue dominates every fixture", all(c[3] > c[1] and c[3] > 40 for c in got), got)
        check("fixed channels hold (dimmer 255, strobe/mode/speed 0)",
              all(c[0] == 255 and c[4:] == [0, 0, 0] for c in got))
        want = [eng.real._last.get(a) for a in addrs]
        check("channels carry exactly what the driver sent",
              all(tuple(c[1:4]) == w for c, w in zip(got, want)), "%s vs %s" % (got[0], want[0]))

        print("3. off is a true 0")
        eng.real.set_light(idx[0], 200, 100, 50, on=False, force=True)
        check("rgb 0,0,0 and dimmer still pinned", chans(dmx, addrs[0])[:4] == [255, 0, 0, 0],
              chans(dmx, addrs[0]))

        print("4. Beat Light boosts them")
        eng.set_scene("off", instant=True, reason="test")      # nothing else writing the fixture
        time.sleep(0.3)
        eng.real.pulse_blend = 1.0
        eng.real.set_light(idx[1], 100, 50, 20, force=True)
        base = chans(dmx, addrs[1])[1:4]
        eng.real.pulse_blend = 0.0
        eng.real.set_light(idx[1], 100, 50, 20, force=True)
        peak = chans(dmx, addrs[1])[1:4]
        eng.real.pulse_blend = 1.0
        check("a flash is brighter than the true colour", max(peak) > max(base),
              "%s -> %s" % (base, peak))

        print("5. frames really go out, and an animation moves them")
        sent0 = dmx.sent
        eng.scene_drifts["ocean"] = 1.0
        eng.set_scene("ocean", instant=True, reason="test")
        seen = set()
        for _ in range(40):
            time.sleep(0.1)
            seen.add(bytes(dmx.last_frame[:28]))
        check("the sender pushed frames", dmx.sent - sent0 >= 20, "%d in 4s" % (dmx.sent - sent0))
        check("ocean moves the pars", len(seen) >= 10, "%d distinct frames" % len(seen))

        print("6. never on the network")
        silent, asked = sl._govee_probe_burst(addrs, rounds=1, wait_s=0.05)
        # An empty probe returns (set(), True) by contract: nobody silent. So a DMX fixture can
        # never be reported dead by the sweep, which is the point.
        check("a probe never reports a DMX fixture silent", not silent, (silent, asked))
        check("no DMX address reached a socket", not leaked, leaked[:3])
    finally:
        sw._sendto_safe = real_send
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
