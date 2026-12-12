#!/usr/bin/env python3
"""Upside-down (hung) swivels, 2026-12-11. Everything upstream stays in the standing frame; HeadMotion.to_hung is
the one place the mount shows, so a beam lands where a standing head's would: left stays left, front stays front.

    python3 hil/test_upside_down.py
"""
import math
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._legacy_dmx import pin as _pin_legacy                 # noqa: E402
_pin_legacy(sl)

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


HM = sl.HeadMotion
sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
HM._loop = lambda self: None


def world_standing(pan, tilt, aim):
    """Beam direction (x right, y toward the audience, z up) of a STANDING head sent (pan, tilt)."""
    r, t = math.radians(pan - aim), math.radians(tilt)
    return (math.sin(t) * math.sin(r), math.sin(t) * math.cos(r), math.cos(t))


def world_hung(pan, tilt, aim):
    """The same head turned over about the audience axis: x and z flip."""
    x, y, z = world_standing(pan, tilt, aim)
    return (-x, y, -z)


print("the maths")
hm = HM.__new__(HM)
hm._aim = -45.0
bad = []
for pan in (-120, -60, -45, -10, 20, 90, 170):
    for tilt in (90, 80, 60, 45, 30, 10, 0, -20, -60, -85):
        P, T = hm.to_hung(0, pan, tilt, 270.0, 180.0)           # a fixture with room to spare
        a, b = world_standing(pan, tilt, -45.0), world_hung(P, T, -45.0)
        if max(abs(a[i] - b[i]) for i in range(3)) > 1e-9:
            bad.append((pan, tilt, a, b))
check("a hung head's beam is where a standing head's would be (every pan, lean and lean-back)", not bad, bad[:1])
P, T = hm.to_hung(0, -45.0, 60.0)
check("straight at the audience stays straight at the audience", abs(P - -45.0) < 1e-9, (P, T))
P1, _ = hm.to_hung(0, -45.0 + 30.0, 60.0)
P2, _ = hm.to_hung(0, -45.0 - 30.0, 60.0)
check("left stays left: 30 degrees off the audience goes to the mirror side", abs((P1 + 45.0) + (P2 + 45.0)) < 1e-9 and P1 < P2, (P1, P2))
P, T = hm.to_hung(0, 0.0, 85.0)
check("a +-90 fixture cannot aim above level: held at its end", T == 90.0, T)
P, T = hm.to_hung(0, 0.0, 30.0, 225.0, 135.0)
check("a fixture with more tilt reaches it, up to its end", T == 135.0 and hm.to_hung(0, 0.0, 60.0, 225.0, 135.0)[1] == 120.0, T)

print("on the wire")
ENG = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
ENG.sim_devices("2x1,2xhead", "drop")
DMX = sl.dmx_output()
A, B = DMX.head_starts[:2]
hm = HM(ENG)
ENG.heads = hm
h = DMX.profile(A)


def wire(upside):
    hm.upside_down = {A} if upside else set()
    hm.pose_try = (0.0, 60.0)
    ENG.set_scene("mirror", instant=True, reason="test")
    for i in range(20):
        hm._tick(DMX, 5000.0 + i * 0.025, 0.025)
    return DMX.buf[A - 1 + int(h["pan"]) - 1], DMX.buf[A - 1 + int(h["tilt"]) - 1]


up = wire(False)
dn = wire(True)
check("a standing head: pan at the audience, lean 60", up[1] == round(h["home_tilt"] + h["tilt_sign"] * 60 / h["tilt_deg"] * 255), up)
check("hung: same turn off the audience axis, lean at the end of its travel", dn[0] == up[0] and dn[1] != up[1], (up, dn))
other = (DMX.buf[B - 1 + int(h["pan"]) - 1], DMX.buf[B - 1 + int(h["tilt"]) - 1])
check("the other head (not hung) is unchanged", other == up, (other, up))

print("settings")
import time                                                         # noqa: E402


def saved(want):
    for _ in range(100):                                            # the write is a background thread
        if sl.load_settings().get("head_upside_down") == want:
            return True
        time.sleep(0.05)
    return False


hm.set_upside_down(A, True)
check("saved by start address", saved([A]), sl.load_settings().get("head_upside_down"))
check("shown in the Pointing state", hm.point_state()["upside_down"] == [A])
hm.set_upside_down(A, False)
check("and cleared", saved([]))

print("FAILED: " + ", ".join(FAILED) if FAILED else "PASS")
sys.exit(1 if FAILED else 0)
