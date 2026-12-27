#!/usr/bin/env python3
"""The fog machine's two lights as a 2-segment strip, and "a wired light does nothing until it is on
the Map". The real SceneEngine on a null DMX output, reading the frames as sent.

    python3 hil/test_fog_lights.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
sl.HeadMotion._loop = lambda self: None
SENT = []
sl.DmxOutput._send = lambda self, frame: SENT.append(bytes(frame))
CFG = {"backend": "null", "enabled": True, "count": 1, "gamma": 1.0, "fog": {"on": True}, "heads": {"count": 1},
       "wheel": {"count": 1}, "hex": {"on": True, "count": 1}, "scorp": {"on": True, "count": 1},
       "amki": {"on": True}}
out = sl.dmx_configure(CFG)
eng = sl.SceneEngine(sl.VirtualDriver(3), None, sl.TapTempo())
sl._engine_ref[0] = eng


def place(addrs):
    eng.light_map = list(addrs)
    eng.real = sl.GoveeDriver(eng.light_map)
    eng.virtual.resize(len(addrs))
    eng._resolve_seg_counts()


def frame(wait=0.35):
    time.sleep(wait)
    return SENT[-1]


def leds(f):
    return tuple(f[440:443]), tuple(f[445:448])


ALL = out.addresses()
check("Map offers the fog machine's lights", ALL[-1] == "dmx:440", ALL)

print("nothing placed")
place([None, None, None])
with out._lock:
    for i in range(512):
        if i != 439:
            out.buf[i] = 200                        # as if every scene and laser were busy
    out._dirty = True
out._ensure_thread()
f = frame()
par, h, w = out.par_start(0), out.rgb_head_starts[0], out.wheel_starts[0]
sc, hx, am = out.scorp_starts[0], out.hex_starts[0], out.amki_start
check("fixed, 6-color and background: every channel 0", not any(
    any(f[s - 1:s - 1 + n]) for s, n in ((par, out.footprint), (hx, out.HEX_FOOTPRINT), (am, out.AMKI_FOOTPRINT))))
check("Scorpion: laser off, aim kept", f[sc + 1] == 0 and f[sc + 5] == out.SCORP_AIM_MID)
hp, wp = out.head, out.wheel
check("swivels dark", all(f[h - 1 + int(o) - 1] == 0 for o in hp["rgbw"]) and f[h - 1 + int(hp["laser"]) - 1] == 0
      and f[w - 1 + int(wp["dimmer"]) - 1] == 0)
park = lambda f, s, p: (f[s - 1 + int(p["pan"]) - 1], f[s - 1 + int(p["tilt"]) - 1])
was = park(f, h, hp), park(f, w, wp)
with out._lock:
    for i in range(512):
        out.buf[i] = 90
    out._dirty = True
f = frame()
check("...and still, whatever the show asks for", (park(f, h, hp), park(f, w, wp)) == was and was[1][1] == int(wp["home_tilt"]), was)
check("fog itself needs no place on the Map", out.fog(60, 0.4) and frame(0.15)[439] == 60)
check("...but its lights do", leds(SENT[-1]) == ((0, 0, 0), (0, 0, 0)))
out.fog_stop()
eng._mapping_active = True
check("Map can still light them up to identify them", frame()[par - 1] == 90)
out.set_rgb(440, 200, 200, 200)
check("the fog lights too, no fog needed", leds(frame(0.15)) == ((200,) * 3,) * 2 and SENT[-1][439] == 0)
eng._mapping_active = False
place(["dmx:%d" % par, None, None])
check("placing one frees that one only", frame()[par - 1] == 90 and frame()[hx - 1] == 0)

print("placed")
place([None, "dmx:440", "dmx:%d" % par])
time.sleep(1.4)                                     # the identify colour has to run out
check("two segments, left half on the left", [s for s in eng._slots if s[0] == 1] == [(1, 1), (1, 2)], eng._slots)
check("it is a strip to the scenes", eng._strip_indices == {1} and eng._rig_map()["devices"][0]["kind"] == "strip")
slots = eng._dev_slot_list(1)
eng._strip_slew_s = eng._strip_entry_until = 0


def paint(a, b):
    eng._strip_write_seg("dmx:440", 1, *a)
    eng._strip_write_seg("dmx:440", 2, *b)


paint((255, 0, 0), (0, 0, 255))
time.sleep(0.2)
f = frame()
check("lit with no fog, each half its own colour", leds(f) == ((255, 0, 0), (0, 0, 255)) and f[439] == 0, leds(f))
eng.current = "ocean"
out.fog_kick = lambda now: 0.0          # the plain colours first, without the kick
out.fog(60, 0.2)
f = frame(0.15)
check("the same while it fogs", leds(f) == ((255, 0, 0), (0, 0, 255)) and f[439] == 60, leds(f))
f = frame(0.4)
check("...and after", leds(f) == ((255, 0, 0), (0, 0, 255)) and f[439] == 0, leds(f))

print("the kick after fog")
del out.fog_kick
eng.live_color = (0, 200, 0)
paint((40, 0, 0), (0, 0, 0))
out._fog_kick_from = -1e9
check("no fog: the scene's own brightness", leds(frame()) == ((40, 0, 0), (0, 0, 0)), leds(SENT[-1]))
out.fog(60, 0.1)
f = frame(0.3)
check("fog: full in each half's colour, a dark half takes the stage colour",
      leds(f) == ((255, 0, 0), (0, 255, 0)) and f[439] == 0, leds(f))
t = time.monotonic()
ks = []
for ago in (59, 61, 120, 179, 181):
    out._fog_kick_from = t - ago
    ks.append(round(out.fog_kick(t), 2))
check("full for a minute, back to normal over two", ks == [1.0, 1.0, 0.5, 0.0, 0.0], ks)
out._fog_kick_from = t - 120
check("halfway back", 130 < leds(frame())[0][0] < 165, leds(SENT[-1]))
out._fog_kick_from = t
for sc in ("dim", "off"):
    eng.current = sc
    check("none in " + sc, leds(frame()) == ((40, 0, 0), (0, 0, 0)), leds(SENT[-1]))
eng.current = "strobe"
check("Strobe's dark beat stays dark", leds(frame()) == ((255, 0, 0), (0, 0, 0)), leds(SENT[-1]))
eng.current = "ocean"
out._fog_kick_from = -1e9
eng.bri_max_dmx, eng.bri_max_strip = 0.3, 1.0
w = eng._bri_apply(255, 0, 0, True, strip=eng._bri_kind(1))[0]
check("they follow the Fixed DMX slider, not the strips'", eng._bri_kind(1) == "dmx" and w < 120, w)
eng._set_slot(eng._dev_slot_list(1)[0], 255, 0, 0, True)
check("...per half too", 0 < leds(frame(0.6))[0][0] < 120, leds(SENT[-1]))
eng.bri_max_dmx = 1.0
paint((255, 0, 0), (0, 0, 255))
out.strobe_dark = True
check("dark in a strobe's dark half", leds(frame()) == ((0, 0, 0), (0, 0, 0)))
out.strobe_dark = False
eng.strips.pulse_blend = 0.0
paint((60, 0, 0), (0, 0, 60))
f = frame()
check("Beat Light flashes it", f[440] > 60, leds(f))
eng.strips.pulse_blend = 1.0
sl.dmx_configure(dict(CFG, count=2))
check("a Devices change keeps it lit", leds(frame())[0][0] == 60, leds(SENT[-1]))
seen = set()
eng.set_scene("rainbow", instant=True, reason="test")
for _ in range(40):
    time.sleep(0.05)
    seen.add(leds(SENT[-1]))
check("a real scene moves both halves", len(seen) > 3 and any(a != b for a, b in seen), len(seen))
check("no Wi-Fi strip traffic for it", "dmx:440" not in eng.strips._razer_t)
import types                                                      # noqa: E402
eng.set_scene("off", instant=True, reason="test")
time.sleep(0.6)
eng._strip_worker_cfg_push = lambda: None
ATT = []
eng._strip_bus = types.SimpleNamespace(slot_of={}, attach=lambda ip, n: ATT.append(ip))  # as on the Pi
paint((9, 0, 0), (0, 0, 9))
check("still sent when workers own the Wi-Fi strips", leds(frame(0.5)) == ((9, 0, 0), (0, 0, 9)), leds(SENT[-1]))
eng._build_slots()
eng._strip_fill("dmx:440", 1, 1, 1)
check("...and never handed to them", not ATT, ATT)
eng._strip_bus = None
paint((0, 0, 0), (0, 0, 0))
eng.set_scene("off", instant=True, reason="test")
time.sleep(1.2)
check("Off: dark", leds(frame()) == ((0, 0, 0), (0, 0, 0)), leds(SENT[-1]))
sl.dmx_configure(dict(CFG, fog={"on": True, "leds": False}))
paint((255, 0, 0), (0, 0, 255))
sl.dmx_output().fog(60, 0.3)
f = frame(0.15)
check("the LEDs box off: dark, and it still fogs", leds(f) == ((0, 0, 0), (0, 0, 0)) and f[439] == 60, leds(f))
sl.dmx_configure(dict(CFG, fog={"on": False}))
eng._resolve_seg_counts_live()
check("switched off in Devices: no longer a strip", not eng._strip_indices and "dmx:440" not in sl.dmx_output().addresses())
print("FAILED: %s" % FAILED if FAILED else "all ok")
sys.stdout.flush()
os._exit(1 if FAILED else 0)
