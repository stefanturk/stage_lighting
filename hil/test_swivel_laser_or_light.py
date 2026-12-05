#!/usr/bin/env python3
"""A swivel shows its laser OR its light in a scene, never both taking turns (2026-12-05).

Ocean = the lasers alone (beam dark), Shift and Heartbeat = lights only (no swivel laser). A
Color-Wheel swivel has no laser, so in Ocean it keeps its beam. Ticks are driven by hand.

    python3 hil/test_swivel_laser_or_light.py
"""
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


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
HM = sl.HeadMotion
HM._loop = lambda self: None
ENG = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
dmx = sl.dmx_configure({"backend": "null", "enabled": True, "heads": {"count": 2},
                        "wheel": {"count": 1}})
RGB, WH = dmx.rgb_head_starts, dmx.wheel_starts[0]
ENG.light_map = ["dmx:%d" % s for s in RGB] + ["dmx:%d" % WH]
hm = HM(ENG)
ENG.heads = hm
LASER_CH = dmx.head["laser"]

print("roles")
check("Ocean is laser_only", HM.HEAD_ROLE.get("ocean") == "laser_only")
check("Shift and Heartbeat have no swivel laser pattern",
      "shift" not in HM.LASER_PATTERNS and "heartbeat" not in HM.LASER_PATTERNS)


CLOCK = [3000.0]        # one clock for every run: a tick ignores time going backwards


def run(scene, secs=24.0):
    ENG.set_scene(scene, instant=True, reason="test")
    t = CLOCK[0]
    both, laser_ticks, blank_ticks, wheel_dark = 0, 0, 0, 0
    wheel_lit = 0
    n = int(secs / 0.025)
    for i in range(n):
        t += 0.025
        ENG.current = scene             # (the engine flips back on its own a few seconds in)
        hm._tick(dmx, t, 0.025)
        if i < 80:                      # the last scene's laser fades out over about 1 s
            continue
        for s in RGB:
            lasing = dmx.buf[s - 1 + LASER_CH - 1] > 0
            blank = s in dmx.head_blank
            laser_ticks += 1 if lasing else 0
            blank_ticks += 1 if blank else 0
            # a laser on while the beam is lit = "both"; a lit beam is a head that is not blank
            both += 1 if (lasing and not blank) else 0
        wheel_lit += 1 if WH not in dmx.head_blank else 0
    CLOCK[0] = t
    return both, laser_ticks, blank_ticks, wheel_lit, n


print("Ocean: lasers alone")
both, lasers, blanks, wlit, n = run("ocean")
check("lasers play", lasers > 0, lasers)
check("the beam is dark on every swivel the whole time (no light turns)",
      blanks == 2 * (n - 80), "%d of %d" % (blanks, 2 * (n - 80)))
check("a Color-Wheel swivel (no laser) is never blanked", wlit == n - 80, "%d of %d" % (wlit, n - 80))

for scene in ("shift", "heartbeat"):
    print("%s: lights only" % scene.capitalize())
    both, lasers, blanks, wlit, n = run(scene)
    check("%s: the swivel laser never fires" % scene, lasers == 0, lasers)
    check("%s: the beam is never blanked for a laser" % scene, blanks == 0, blanks)

print("Lasers switched off in Devices: Ocean's beam comes back")
dmx_off = sl.dmx_configure({"backend": "null", "enabled": True,
                            "heads": {"count": 2, "lasers_on": False}})
ENG.set_scene("ocean", instant=True, reason="test")
hm2 = HM(ENG)
ENG.heads = hm2
t, lit = CLOCK[0] + 100.0, 0
for _ in range(int(8.0 / 0.025)):
    t += 0.025
    ENG.current = "ocean"
    hm2._tick(dmx_off, t, 0.025)
    lit += 1 if dmx_off.rgb_head_starts and dmx_off.rgb_head_starts[0] not in dmx_off.head_blank else 0
check("Ocean with lasers off: the beam shows", lit > 100, lit)
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.exit(1 if FAILED else 0)
