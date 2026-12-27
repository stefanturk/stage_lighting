#!/usr/bin/env python3
"""A Swivel Color-Wheel next to an RGB+Laser swivel, driven by HeadMotion through real scenes.

The wheel swivel moves like the others (pan/tilt/mirroring) but has no laser or ring, and its
dimmer is its brightness. Ticks are driven by hand (no thread), like test_swivel_limits.

    python3 hil/test_wheel_swivel_scenes.py
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
HM = sl.HeadMotion
HM._loop = lambda self: None
ENG = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
dmx = sl.dmx_configure({"backend": "null", "enabled": True, "heads": {"count": 1},
                        "wheel": {"count": 1}})
RGBH, WH = dmx.rgb_head_starts[0], dmx.wheel_starts[0]
ENG.light_map = ["dmx:%d" % RGBH, "dmx:%d" % WH]
hm = HM(ENG)
ENG.heads = hm

print("forward")
ENG.set_scene("off", instant=True, reason="test")
hm.pose_try = (0.0, 45.0)               # 45 degrees toward the audience
for k in range(400):
    hm._tick(dmx, 3000.0 + k * .025, 0.025)
check("45 degrees at the audience is what was seen at the rig", abs(dmx.buf[WH - 1] - 86) <= 1
      and abs(dmx.buf[WH] - 170) <= 1, (dmx.buf[WH - 1], dmx.buf[WH]))
hm.pose_try = None
w = dmx.wheel
ends = [w["home_pan"] + p / float(w["pan_deg"]) * 255 for p in (-HM.MAX_PAN_DEG, HM.MAX_PAN_DEG)]
check("the whole turn a scene may use fits its travel", 0 <= ends[0] and ends[1] <= 255, ends)

print("holding Rainbow while it plays")
whip = []
for scene, held in (("rainbow", False), ("rainbow", True), ("mirror", True), ("rainbow", False)):
    ENG.set_scene(scene, instant=True, reason="test")
    ENG._tapchase_active = held
    hm._tick(dmx, 4000.0 + len(whip), 0.025)
    whip.append(dmx.wheel_whip)
check("the wheel whips only then", whip == [False, True, False, False], whip)

print("its own brightness slider")
ENG._seg_counts = {0: 1, 1: 1}
ENG.set_brightness(0.0, 0.4, "head"); ENG.set_brightness(0.0, 1.0, "wheel")
ENG.bri_max_head, ENG.bri_max_wheel = 0.4, 1.0
lv = [max(ENG._bri_apply(255, 0, 0, True, strip=ENG._bri_kind(i))[:3]) for i in (0, 1)]
check("dimming the RGB+Laser ones leaves it at full", ENG._bri_kind(1) == "wheel" and lv[1] == 255 and lv[0] < 160, lv)

print("one pattern a scene")
pat = {}
for k, scene in enumerate(("disco", "off", "ocean", "lightsabers", "mirror", "strobe", "siren")):
    ENG.set_scene(scene, instant=True, reason="test")
    hm._tick(dmx, 5000.0 + k, 0.025)
    pat[scene] = dmx.wheel_pattern
check("the scene picks it, Off leaves it", pat == {"disco": "dots", "off": "dots", "ocean": "swirl",
      "lightsabers": "circle", "mirror": "trifecta", "strobe": "trifecta", "siren": "circle"}, pat)
check("every pattern named exists, and most scenes have one", set(HM.PATTERNS.values()) <= set(dmx.WHEEL_PATTERNS)
      and "plain" not in HM.PATTERNS.values() and len(HM.PATTERNS) == 27,
      set(HM.PATTERNS) - set(HM.HEAD_MOVES))
dmx._wheel_at.clear(); dmx._wheel_dark.clear()
dmx._pattern_at, dmx._pattern_dark = 4, 0.0
f = bytearray(512); f[WH - 1 + 2], f[WH - 1 + 5] = 35, 255
def sent(t, name):
    dmx.wheel_pattern = name
    r = dmx._wheel_masked(bytes(f), t)
    return r[WH - 1 + 3], r[WH - 1 + 5]
got = [sent(10, "plain"), sent(11, "tiger"), sent(11.8, "tiger"), sent(12.0, "tiger")]
check("a new pattern is turned to in the dark, then lit", got == [(4, 255), (60, 0), (60, 0), (60, 255)], got)
f[WH - 1 + 2] = 45
check("a color change keeps the pattern", sent(13, "tiger")[0] == 60 and sent(14, "tiger") == (60, 255))

for scene in ("mirror", "rainbow", "shift", "stars", "radar", "all", "strobe", "off"):
    ENG.set_scene(scene, instant=True, reason="test")
    t, pans, dims, tilts = 5000.0, [], [], []
    err = None
    try:
        for _ in range(int(8.0 / 0.025)):
            t += 0.025
            hm._tick(dmx, t, 0.025)
            pans.append(dmx.buf[WH - 1])
            dims.append(dmx.buf[WH - 1 + 5])
            tilts.append(dmx.buf[WH - 1 + 1])
    except Exception as e:                                    # noqa: BLE001
        err = repr(e)
    check("%-8s ticks without error" % scene, err is None, err or "")
    # ch5 is the strobe: the Strobe scene (hardware strobe) legitimately drives it
    check("%-8s RESET/auto/pattern stay 0%s" % (scene, "" if scene == "strobe" else ", strobe too"),
          all(dmx.buf[WH - 1 + n - 1] == 0 for n in ((4, 8, 9) if scene == "strobe" else (4, 5, 8, 9))))
    check("%-8s colour channel never in the auto range" % scene, dmx.buf[WH - 1 + 2] <= 139)
    if scene in ("mirror", "rainbow", "shift"):
        check("%-8s the wheel head moves (pan or tilt range > 20)" % scene,
              max(max(pans) - min(pans), max(tilts) - min(tilts)) > 20,
              (min(pans), max(pans), min(tilts), max(tilts)))
print("rows switched off stay quiet (review finding)")
dmx2 = sl.dmx_configure({"backend": "null", "enabled": True, "heads": {"count": 1, "on": False},
                         "wheel": {"count": 1}})
RGBH, WH = dmx2.rgb_head_starts[0], dmx2.wheel_starts[0]
ENG.set_scene("mirror", instant=True, reason="test")
hm2 = HM(ENG)
ENG.heads = hm2
rgb0 = bytes(dmx2.buf[RGBH - 1:RGBH + 12])
t = 9000.0
for _ in range(int(4.0 / 0.025)):
    t += 0.025
    hm2._tick(dmx2, t, 0.025)
check("RGB swivel row off: not moved, no laser, no ring", bytes(dmx2.buf[RGBH - 1:RGBH + 12]) == rgb0)
check("...while the wheel row on still moves", dmx2.buf[WH - 1] != 0)
dmx3 = sl.dmx_configure({"backend": "null", "enabled": True, "wheel": {"count": 1, "on": False}})
hm3 = HM(ENG)
ENG.heads = hm3
w0 = bytes(dmx3.buf[WH - 1:WH + 8])
for _ in range(int(2.0 / 0.025)):
    t += 0.025
    hm3._tick(dmx3, t, 0.025)
check("wheel row off: parked and dark", bytes(dmx3.buf[WH - 1:WH + 8]) == w0 and dmx3.buf[WH - 1 + 5] == 0)

print("a laser scene")
dmx4 = sl.dmx_configure({"backend": "null", "enabled": True, "heads": {"count": 1},
                         "wheel": {"count": 1}})
WH = dmx4.wheel_starts[0]
hm4 = HM(ENG)
ENG.heads = hm4
ENG.set_scene("sparkle", instant=True, reason="test")
lit = 0
for _ in range(int(10.0 / 0.025)):
    t += 0.025
    hm4._tick(dmx4, t, 0.025)
    lit += 1 if _ > 40 and dmx4.buf[WH - 1 + 5] > 0 else 0      # (it fades out first)
check("Sparkle, a laser scene: the wheel swivel sits it out", lit == 0, lit)
check("wheel never counts as a laser", WH not in hm4.laser_starts)
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.stdout.flush()
os._exit(1 if FAILED else 0)      # sys.exit crashed now and then: a thread still starting as Python shut down
