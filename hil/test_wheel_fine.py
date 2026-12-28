#!/usr/bin/env python3
"""The Color-Wheel swivels' 11-channel mode (2026-12-28): finer pan and tilt, the channels in their new places, and
everything saved under an address following it when Devices' box is ticked and unticked.

    python3 hil/test_wheel_fine.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


D = sl.DmxOutput
sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
LM = [None, "dmx:340", "dmx:260", "dmx:350", "dmx:440"]
SAVED = {"dmx": {"backend": "null", "enabled": True, "layout": 4, "gamma": 1.0, "heads": {"count": 1}, "wheel": {"count": 2},
                 "fog": {"on": True}, "scorp": {"count": 4}},
         "light_map": LM, "head_spots": {"limit_l": {"350": [8.2, 60.0], "340": [40.0, 60.0]}, "mic1": {"350": [-151.0, 90.0]}},
         "follow_heads": {"350": "vocals"}, "follow_curves": {"350": {"cam": [[0.1, -20.0], [0.9, 20.0]]}},
         "head_disco_off": [350], "head_upside_down": [350], "spot_lights": {"disco": ["dmx:350"]},
         "rooms": {"Bar": {"lights": {"head_spots": {"limit_r": {"350": [1.0, 2.0]}}, "head_disco_off": [350]}}}}
sl.SETTINGS_PATH.write_text(json.dumps(SAVED))
D._ensure_thread = lambda self: None
sl.HeadMotion._loop = lambda self: None
eng = sl.SceneEngine(sl.VirtualDriver(len(LM)), None, sl.TapTempo())
sl._engine_ref[0] = eng
out = sl.dmx_configure(SAVED["dmx"])
eng.light_map, eng.real = list(LM), sl.GoveeDriver(list(LM))
eng.virtual.resize(len(LM))
eng._resolve_seg_counts()
hm = eng.heads = sl.HeadMotion(eng)
hm.spots = {n: {k: tuple(v) for k, v in sp.items()} for n, sp in SAVED["head_spots"].items()}
hm.disco_off, hm.upside_down = {350}, {350}
eng.spot_lights = {"disco": {"dmx:350"}}
hm.follow.load(SAVED)

print("off until it is asked for")
check("9 channels at 340 and 350, as before", out.wheel_starts == [340, 350] and out.wheel["footprint"] == 9 and not out.wheel_fine)

for st in out.wheel_starts:                     # both at full tilt/turn, lit: the worst thing to leave behind
    out.set_head(st, pan=255, tilt=255, dimmer=1.0)
    out.set_rgb(st, 255, 0, 0)

print("ticking the box")
sl.wheel_fine_switch(eng, True)
o = sl.dmx_output()
check("11 channels at 340 and 351", o.wheel_starts == [340, 351] and o.wheel["footprint"] == 11 and o.wheel_fine)
bad = {(s, c): o.buf[s - 1 + c - 1] for s in o.wheel_starts for c in (6, 7, 10, 11) if o.buf[s - 1 + c - 1]}
check("nothing left on the strobe, own-shows or RESET channels", not bad, bad)
d = json.loads(sl.SETTINGS_PATH.read_text())
check("the Map spot moved", d["light_map"] == [None, "dmx:340", "dmx:260", "dmx:351", "dmx:440"] == eng.light_map, eng.light_map)
check("so did limits, mic spots and ticks", d["head_spots"] == {"limit_l": {"351": [8.2, 60.0], "340": [40.0, 60.0]},
      "mic1": {"351": [-151.0, 90.0]}} and d["head_disco_off"] == [351] and d["head_upside_down"] == [351]
      and d["spot_lights"] == {"disco": ["dmx:351"]})
check("...in saved Rooms too", d["rooms"]["Bar"]["lights"] == {"head_spots": {"limit_r": {"351": [1.0, 2.0]}}, "head_disco_off": [351]})
check("...and in the running program", "351" in hm.spots["limit_l"] and "350" not in hm.spots["limit_l"] and hm.disco_off == {351}
      and hm.upside_down == {351} and eng.spot_lights == {"disco": {"dmx:351"}})

check("what a swivel follows, and its calibration", list(d["follow_heads"]) == ["351"] == list(d["follow_curves"])
      and list(hm.follow.targets) == [351] and list(hm.follow.curves) == ["351"])

print("finer steps")
at = lambda s, k: o.buf[s - 1 + o.wheel[k] - 1] * 256 + o.buf[s - 1 + o.wheel[k + "_fine"] - 1]
seen = []
for i in range(401):
    o.set_head(351, pan=100 + i / 100.0, tilt=128 - i / 100.0)
    seen.append((at(351, "pan"), at(351, "tilt")))
steps = [(b[0] - a[0], a[1] - b[1]) for a, b in zip(seen, seen[1:])]
check("a slow turn moves on every tick, by the same tiny amount", all(2 <= x <= 3 for st in steps for x in st),
      (min(steps), max(steps)))
o.set_head(351, pan=999, tilt=-5)
check("past the ends it stops at the ends", at(351, "pan") == 255 * 256 and at(351, "tilt") == 0)

print("the shows")
for scene in ("mirror", "strobe", "stars", "jellyfish", "off", "siren"):
    eng.set_scene(scene, instant=True, reason="test")
    worst, t = 0, 100.0
    for _ in range(160):
        t += 0.025
        hm._tick(o, t, 0.025)
        f = o._wheel_masked(bytes(o.buf), t)
        worst = max([worst] + [f[s - 1 + c - 1] for s in o.wheel_starts for c in (7, 10, 11)])
        pats = {f[s - 1 + o.wheel["pattern"] - 1] for s in o.wheel_starts}
    check("%-9s strobe, own shows and RESET stay 0, a pattern is set" % scene, worst == 0 and pats <= set(D.WHEEL_PATTERNS.values()), pats)
r = o.override_heads({str(351 + 9): 200, str(351 + 10): 255, "351": 5})
check("trying channels by hand refuses own shows and RESET", r["refused"] == [360, 361] and 351 in r["held"], r)
o.override_heads({})

print("addresses")
every = D({"backend": "null", "count": 19, "heads": {"count": 4}, "wheel": {"count": 4, "fine": True}, "hex": {"count": 6},
           "scorp": {"count": 4}, "amki": {"on": True, "count": 1}, "fog": {"on": True}})
spans = sorted((st, st + every.head_fp(st)) for st in every.wheel_starts)
others = [(s, s + 13) for s in every.rgb_head_starts] + [(s, s + 10) for s in every.scorp_starts] + [(420, 431), (440, 453)]
check("four of them touch nothing else", len(spans) == 4 and all(b <= c or a >= e for a, b in spans for c, e in others)
      and all(x[1] <= y[0] for x, y in zip(spans, spans[1:])), spans)

print("and back")
sl.wheel_fine_switch(eng, False)
d = json.loads(sl.SETTINGS_PATH.read_text())
o = sl.dmx_output()
check("everything is where it was", o.wheel_starts == [340, 350] and d["light_map"] == LM == eng.light_map
      and d["head_spots"] == SAVED["head_spots"] and d["rooms"] == SAVED["rooms"] and hm.disco_off == {350}
      and d["follow_heads"] == SAVED["follow_heads"] and list(hm.follow.targets) == [350])
check("nothing left on strobe, own shows or RESET", not any(o.buf[s - 1 + c - 1] for s in o.wheel_starts for c in (5, 8, 9)))
sl.wheel_fine_switch(eng, False)
check("the same again changes nothing", json.loads(sl.SETTINGS_PATH.read_text())["light_map"] == LM)

print("FAILED: %s" % FAILED if FAILED else "all ok")
sys.stdout.flush()
os._exit(1 if FAILED else 0)
