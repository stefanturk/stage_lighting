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
  7. Map offers them first, lights the one being placed, and saves them in the map.

    python3 hil/test_dmx_output.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._legacy_dmx import pin as _pin_legacy                 # noqa: E402
_pin_legacy(sl)   # layout-3 addresses: these tests are about behaviour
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
    print("0. brightness curve: DMX colour is curved like a Govee bulb's dimming")
    curved = sl.DmxOutput({"backend": "null"})
    check("default curve darkens the middle, keeps the ends",
          curved._gamma_lut[0] == 0 and curved._gamma_lut[255] == 255 and curved._gamma_lut[128] < 64,
          (curved.gamma, curved._gamma_lut[128]))
    # the rest of this file checks exact channel values: run it linear
    sl.DmxOutput.DEFAULTS["gamma"] = 1.0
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
        check("four fixtures at 100, 110, 120, 130",
              addrs == ["dmx:100", "dmx:110", "dmx:120", "dmx:130"],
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
            seen.add(bytes(dmx.last_frame[109:145]))
        check("the sender pushed frames", dmx.sent - sent0 >= 20, "%d in 4s" % (dmx.sent - sent0))
        check("ocean moves the pars", len(seen) >= 10, "%d distinct frames" % len(seen))

        print("6. never on the network")
        silent, asked = sl._govee_probe_burst(addrs, rounds=1, wait_s=0.05)
        # An empty probe returns (set(), True) by contract: nobody silent. So a DMX fixture can
        # never be reported dead by the sweep, which is the point.
        check("a probe never reports a DMX fixture silent", not silent, (silent, asked))
        check("no DMX address reached a socket", not leaked, leaked[:3])

        print("7. Map: DMX first, lit white one at a time, saved like any light")
        eng.set_scene("off", instant=True, reason="test")
        sl.dmx_configure({"backend": "null", "count": 3})
        dmx = sl.dmx_output()
        govee = ["10.99.0.1", "10.99.0.2"]
        eng._mapping_old_map = list(eng.light_map)
        eng._mapping_ips = eng._with_dmx(govee)
        eng._mapping_excluded_disc = set()
        eng._mapping_assignments, eng._mapping_assigned_positions = [], set()
        eng._mapping_disabled_positions, eng._mapping_grid_size = set(), 5
        eng._mapping_seed_queue()
        line = [eng._mapping_ips[i] for i in eng._mapping_queue]
        check("DMX fixtures lead the line", line[:3] == ["dmx:100", "dmx:110", "dmx:120"], line)
        eng._mapping_active = True
        eng._light_mapping_bulb(eng._mapping_queue[0])
        time.sleep(0.8)
        lit = [chans(dmx, a)[1:4] for a in ("dmx:100", "dmx:110", "dmx:120")]
        check("the one being placed is white, the others dark",
              min(lit[0]) > 100 and lit[1] == [0, 0, 0] and lit[2] == [0, 0, 0], lit)
        check("labelled by channel", eng._mapping_current_sku() == "DMX Fixed at A100",
              eng._mapping_current_sku())
        eng.set_mapping_segments(delta=3)
        check("no segment count on a DMX light", eng._mapping_seg == 1, eng._mapping_seg)
        for pos in range(5):
            eng.assign_mapping_position(pos)
        check("the live map has them in place", eng.light_map[:3] == ["dmx:100", "dmx:110", "dmx:120"],
              eng.light_map)
        time.sleep(1.0)                 # save_settings writes on a background thread
        lm = sl.load_settings().get("light_map")
        check("the saved map keeps the fixtures", lm and lm[:3] == ["dmx:100", "dmx:110", "dmx:120"], lm)
        ids = sl.load_settings().get("device_id_map", {})
        check("no serial is invented for them", all(k not in ids for k in ("0", "1", "2")), ids)

        print("8. moving heads: their own 13-channel profile at 10, 30; pars from 100")
        eng.set_scene("off", instant=True, reason="test")
        eng.sim_devices("2x1,2xdmx,2xhead", "drop")
        dmx = sl.dmx_output()
        heads = [a for a in eng.light_map if sl.is_dmx(a) and dmx.is_head(sl.dmx_start(a))]
        check("two heads at 10 and 30", heads == ["dmx:10", "dmx:30"], eng.light_map)
        # 16 since 2026-11-02: the Hex Pars own 260 up ("save room for at least 12-16 PARs")
        check("pars fill 100 up to the Hex Pars at 260", dmx.max_count() == 16,
              dmx.max_count())
        h = list(dmx.buf[9:22])
        check("parked: home pan/tilt, dimmer full, strobe/ring/laser off",
              h[0] == int(round(128 - 45.0 / 450 * 255)) and h[1] == 128 and h[3] == 255 and h[4] == 0 and h[9] == 0
              and h[10] == 0, h)
        hi = eng.light_map.index("dmx:10")
        eng.real.set_light(hi, 255, 200, 40, force=True)
        c = list(dmx.buf[14:19])
        check("colour lands as RGBW: white LED takes the shared part", c[:4] == [215, 160, 0, 40], c)
        dmx.set_head(10, pan=10, tilt=250, ring=True, laser=False)
        check("set_head writes position and the ring",
              list(dmx.buf[9:11]) == [10, 250] and dmx.buf[19] > 0 and dmx.buf[18] == 0,
              list(dmx.buf[9:22]))
        par = list(dmx.buf[109:116])
        check("the pars' layout is untouched", par[0] == 255 and par[4:] == [0, 0, 0], par)

        print("9. heads move smoothly, mirror-image; spins go dark to snap back")
        dmx.prime_heads()               # undo 8's hand-placed position
        time.sleep(1.2)                 # HeadMotion naps 1s while no head is set up
        eng.set_scene("audience", instant=True, reason="test")
        time.sleep(2.8)                 # past the scene-change glide
        trace = []
        for _ in range(60):
            trace.append([(dmx.buf[s - 1], dmx.buf[s]) for s in dmx.head_starts])
            time.sleep(0.04)
        step = max(abs(a[k][j] - b[k][j]) for a, b in zip(trace, trace[1:])
                   for k in range(2) for j in range(2))
        check("they move", len({tuple(t[0]) for t in trace}) > 20,
              "%d positions" % len({tuple(t[0]) for t in trace}))
        check("no jumps (a glide, not a snap)", step <= 8, "biggest step %d" % step)
        # mirror = the right head's pan reflected about the real audience (aim_offset_deg
        # clockwise of pan 0); both lean the same way
        mid = 128 + dmx.head["pan_sign"] * dmx.head["aim_offset_deg"] / 450.0 * 255.0
        check("mirror-image", all(abs(t[0][0] + t[1][0] - 2 * mid) <= 1.5
                                  and abs(t[0][1] - t[1][1]) <= 1 for t in trace[-10:]),
              trace[-1])
        check("low: leaning well over toward the audience",
              all(t[0][1] > 128 + 40 for t in trace), trace[-1])
        # Siren (2026-10-16): swings round and back lit both ways, never dark, the two heads on
        # opposite colours.
        hm = eng.heads
        eng.set_scene("siren", instant=True, reason="test")
        time.sleep(3.0)                 # past the glide
        samples = []
        t_end = time.monotonic() + 5.0
        while time.monotonic() < t_end:
            samples.append([(hm.pos[s][0], hm.beam[s]) for s in dmx.head_starts])
            time.sleep(0.04)
        both_dark = sum(1 for sm in samples if all(x[1] < 0.05 for x in sm))
        check("Siren: never both heads dark", both_dark == 0, "%d samples" % both_dark)
        lit_all = all(x[1] > 0.95 for sm in samples for x in sm)
        check("Siren: lit the whole time, both ways", lit_all,
              min(x[1] for sm in samples for x in sm))
        check("Siren: no laser", all(dmx.buf[s + 8] == 0 for s in dmx.head_starts))
        # Siren's main hue moves and the ring follows it a moment later, so one read of each can straddle a change (flaky: green's 70
        # vs a red/blue ring's 80). Read the ring and the hue back to back and let it take a few tries to catch them in step.
        # Since 2026-10-31 the ring is the two-colour spin holding Siren's main hue (RING_PAIR),
        # R+B also showing as its 180 counter-spin twin -- no longer always the 180 police ring.
        ok_ring, last = False, None
        for _try in range(12):
            hs = eng._siren_hs or (0.0, 1.0)
            pair = sl.HeadMotion.RING_PAIR[
                sl.HeadMotion._hue_name(sl.SceneEngine._hue_rgb(hs[0], hs[1]))]
            rings = {dmx.buf[s + 9] for s in dmx.head_starts}
            hs2 = eng._siren_hs or (0.0, 1.0)
            if hs2 == hs:
                last = (rings, pair)
                if len(rings) == 1 and rings <= {pair, sl.HeadMotion.RING_TWIN.get(pair, pair)}:
                    ok_ring = True
                    break
            time.sleep(0.25)
        check("Siren: the two-colour ring holding its main hue (or its twin)", ok_ring, last)
        # Heartbeat (2026-10-17): laser and light took clean turns. Since 2026-12-05 the swivels
        # are lights only (no swivel laser): the beam still pulses with gaps between.
        eng.set_scene("heartbeat", instant=True, reason="test")
        time.sleep(3.0)
        samples = []
        t_end = time.monotonic() + 5.0
        while time.monotonic() < t_end:
            samples.append([(hm._laser_lv.get(s, 0.0), hm.beam.get(s, 0.0)) for s in dmx.head_starts])
            time.sleep(0.02)
        both = sum(1 for sm in samples for lv, b in sm if lv > 0.5 and b > 0.5)
        las_n = sum(1 for sm in samples if sm[0][0] > 0.5)
        lit_n = sum(1 for sm in samples if sm[0][1] > 0.5)
        dark_n = sum(1 for sm in samples if sm[0][0] < 0.05 and sm[0][1] < 0.05)
        check("Heartbeat: laser and light never on together", both == 0, both)
        check("Heartbeat: the swivels are lights only (no swivel laser)", las_n == 0, las_n)
        check("Heartbeat: the beam pulses, with dark gaps between",
              lit_n > 0 and dark_n > 0 and lit_n < 0.5 * len(samples),
              (las_n, lit_n, dark_n, len(samples)))
        # Holding a Standard scene sends comets, no strobe (2026-10-18)
        eng.set_scene("rainbow", instant=True, reason="test")
        time.sleep(0.5)
        eng.tapchase_start()
        time.sleep(0.5)
        check("held Standard scene: comets, no strobe",
              eng._hold_strobe is None and not dmx.strobe_dark and not eng._tapchase_strobe)
        eng.tapchase_stop()
        # Holding a Crazy scene sends comets too since 2026-10-25 (strobe is the Hold row only)
        eng.set_scene("split", instant=True, reason="test")
        time.sleep(0.5)
        eng.tapchase_start()
        time.sleep(0.5)
        check("held Crazy scene: comets, no strobe",
              eng._hold_strobe is None and not dmx.strobe_dark and eng._tapchase_comets)
        eng.tapchase_stop()
        # Holding Strobe: strobe AND comets (2026-10-25)
        eng.set_scene("strobe", instant=True, reason="test")
        time.sleep(0.5)
        eng.tapchase_start()
        check("held Strobe: strobe and comets", eng._tapchase_strobe and eng._tapchase_comets)
        eng.tapchase_stop()
        # Holding a Hold-row scene strobes it (2026-10-17): the Beat Light transform and the
        # DMX mask flip together, and both let go on release
        eng.set_scene("siren", instant=True, reason="test")
        time.sleep(0.5)
        eng.tapchase_start()
        flips, darks, prev = 0, 0, None
        t_end = time.monotonic() + 2.0
        while time.monotonic() < t_end:
            d = (eng.real.pulse_blend == 0.0, dmx.strobe_dark)
            darks += d[0] and d[1]
            flips += prev is not None and d != prev
            prev = d
            time.sleep(0.01)
        eng.tapchase_stop()
        check("held scene strobes: bulbs and DMX dark together, flipping",
              flips >= 6 and darks > 0, (flips, darks))
        check("...and lets go on release",
              eng.real.pulse_blend == 1.0 and not dmx.strobe_dark and eng._hold_strobe is None)
        eng.set_scene("off", instant=True, reason="test")
        time.sleep(3.0)
        home = 128 - 45.0 / 450 * 255           # straight up, turned to the real audience
        check("Off glides home", all(abs(dmx.buf[s - 1] - home) <= 1 and dmx.buf[s] == 128
                                     for s in dmx.head_starts) and dmx.buf[18] == 0,
              [(dmx.buf[s - 1], dmx.buf[s]) for s in dmx.head_starts])

        print("10. the laser: per-head patterns and the button")
        hm = eng.heads
        sides = {10: 1, 30: -1}
        las = lambda name: hm.effects(name, sides)[1]
        check("Fireworks: no laser", las("fireworks") == {10: False, 30: False}, las("fireworks"))
        check("Disco: no laser (it has the ring)", not any(las("disco").values()))
        hm.laser_held = True
        check("...held: both solid on", las("fireworks") == {10: True, 30: True})
        check("held wins in a patterned scene too", las("disco") == {10: True, 30: True})
        check("...and turns the ring off (never all three)", hm.effects("disco", sides)[0] is False)
        hm.laser_held_t = time.monotonic() - hm.LASER_HOLD_MAX_S - 1
        check("a hold whose release never came lets go by itself", hm.laser_held is False)
        check("Off is always dark", las("off") == {10: False, 30: False})
        check("Chase: no laser of its own", not any(las("chase").values()))

        print("11. Disco Ball: the heads on their spot, full white, ring and laser hard off")
        hm.set_spot("disco", 10, 30.0, 40.0)
        hm._spots_save_at = None                # (SETTINGS_PATH is a scratch file anyway)
        eng.set_scene("disco", instant=True, reason="test")
        hm.laser_held = True                    # someone holding LASER must not win
        hm.disco = True
        # lit while they travel (2026-11-15; it went dark until 2026-10-17's reveal), every head
        # landing on the ball at the same instant, and the white coming on in the same frame once
        # the last has arrived and settled
        t0, white_at, last_move, prev, dark_trip = time.monotonic(), {}, {}, None, set()
        while time.monotonic() - t0 < 4.0:
            now_t = time.monotonic() - t0
            pos = {s: bytes(dmx.buf[s:s + 2]) for s in dmx.head_starts}
            for s in dmx.head_starts:
                white = dmx.buf[s + 4:s + 8] == bytearray([255] * 4)
                if white and s not in white_at:
                    white_at[s] = now_t
                if prev is not None and pos[s] != prev[s] and s not in white_at:
                    last_move[s] = now_t
                if 0.4 < now_t and s not in white_at and s in last_move and dmx.buf[s + 2] == 0:
                    dark_trip.add(s)
            prev = pos
            time.sleep(0.01)
        check("Disco Ball: the light stays ON while the heads travel", not dark_trip, dark_trip)
        check("...every head lands together, then all white in the same frame",
              len(white_at) == len(dmx.head_starts)
              and max(white_at.values()) - min(white_at.values()) < 0.05
              and (not last_move or max(last_move.values()) - min(last_move.values()) < 0.3),
              (white_at, last_move))
        a = chans(dmx, "dmx:10")
        check("Disco Ball: head 1 at its saved spot",
              abs(dmx.buf[9] - (128 + 30.0 / 450 * 255)) <= 1
              and abs(dmx.buf[10] - (128 + 40.0 / 180 * 255)) <= 1, a)
        check("...R, G, B and white all at full, dimmer on",
              all(dmx.buf[s + 2] == 255 and dmx.buf[s + 4:s + 8] == bytearray([255] * 4)
                  for s in dmx.head_starts),
              [chans(dmx, "dmx:%d" % s) for s in dmx.head_starts])
        check("...laser and ring hard off", all(dmx.buf[s + 8] == 0 and dmx.buf[s + 9] == 0
                                                for s in dmx.head_starts))
        hm.disco = False
        hm.laser_held_t = None

        print("11b. Disco Ball roles: the switch skips an unticked head; in the scene it goes dark")
        two = dmx.head_starts[:2]
        hm.disco_off = {two[1]}                       # Pointing: head 2 not ticked
        eng.set_scene("disco", instant=True, reason="test")
        hm.disco = True
        time.sleep(3.0)
        check("switch: the ticked head is on the ball (white override)",
              dmx.head_override.get(two[0]) is not None, dict(dmx.head_override))
        check("...the unticked head carries on with its scene",
              dmx.head_override.get(two[1]) is None, dict(dmx.head_override))
        hm.disco = False
        eng.set_scene("discoball", instant=True, reason="test")
        time.sleep(4.0)
        # Since 2026-12-05 the scene cycles colour: every head shows the SAME bright colour (RGB,
        # the white LED kept ON since 2026-12-08); the DISCO switch over another scene stays white (above).
        # Since 2026-12-27 the tick covers the scene too: an unticked head is dark in it.
        on, off = two
        check("Disco Ball SCENE: the ticked head is on the ball in a bright colour",
              dmx.buf[on + 2] == 255 and max(dmx.buf[on + 4:on + 7]) == 255 and dmx.buf[on + 7] == 255,   # white LED stays ON (2026-12-08)
              chans(dmx, "dmx:%d" % on))
        check("...the unticked head is dark: dimmer, laser and ring all off",
              dmx.buf[off + 2] == 0 and dmx.buf[off + 8] == 0 and dmx.buf[off + 9] == 0,
              list(dmx.buf[off - 1:off + 12]))
        check("...and it is a Hold scene", "discoball" in sl.SceneEngine.HOLD_SCENES
              and "discoball" in sl.SceneEngine.SCENE_NAMES)
        hm.disco_off = set()
        eng.set_scene("disco", instant=True, reason="test")
        time.sleep(1.0)

        # The ring follows Sparkle's colour since 2026-10-31 (was always the green 120): one of
        # the four growing rings or white, the same on every head.
        print("12. Sparkle: lasers + colour-matched ring, beam black with the dimmer kept up")
        eng.set_scene("sparkle", instant=True, reason="test")
        time.sleep(3.0)                 # the laser waits out Disco Ball's 1.5 s glide back
        # (one laser on, not both: the sides take turns down to 0 on the beat clock, so which
        # side is up at this instant depends on how long the test has run)
        rings = {dmx.buf[s + 9] for s in dmx.head_starts}
        check("Sparkle: laser on, dimmer full, RGBW black, matched ring",
              any(dmx.buf[s + 8] >= 0.3 * 255 for s in dmx.head_starts)
              and all(dmx.buf[s + 2] == 255 and dmx.buf[s + 4:s + 8] == bytearray(4)
                      for s in dmx.head_starts)
              and len(rings) == 1 and rings <= set(sl.HeadMotion.RING_SINGLE.values()),
              [chans(dmx, "dmx:%d" % s) for s in dmx.head_starts])
        # the two sides take turns being the brighter laser (2026-10-17)
        a, b = dmx.head_starts[:2]
        lv = []
        for _ in range(160):
            lv.append((dmx.buf[a + 8], dmx.buf[b + 8]))
            time.sleep(0.05)
        swaps = sum(1 for (p, q), (r, t) in zip(lv, lv[1:]) if (p > q) != (r > t))
        check("Sparkle: lasers swell and fade, the brighter side swapping",
              # (floor 0 since 2026-10-17: a side may swell all the way out)
              max(max(x) for x in lv) > 0.8 * 255
              and max(max(x) for x in lv) - min(min(x) for x in lv) > 0.3 * 255
              and swaps >= 1, "range %d..%d, %d swaps in 8 s"
              % (min(min(x) for x in lv), max(max(x) for x in lv), swaps))
        eng.set_scene("dim", instant=True, reason="test")
        hm.disco = True
        time.sleep(1.5)
        check("Dim: heads dark, no ring, Disco Ball ignored",
              all(dmx.buf[s + 2] == 0 and dmx.buf[s + 9] == 0 for s in dmx.head_starts),
              [chans(dmx, "dmx:%d" % s) for s in dmx.head_starts])
        hm.disco = False
    finally:
        sw._sendto_safe = real_send
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
