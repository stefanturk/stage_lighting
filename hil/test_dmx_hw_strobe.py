#!/usr/bin/env python3
"""Hardware strobe for the Fixed 3-Color pars (Devices > HW strobe, opt-in).

The Strobe scene sets the par's own strobe channel (ch5) instead of flashing the colour from
software. One owner: it lapses by itself, and every way out of the scene clears it.

    python3 hil/test_dmx_hw_strobe.py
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
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


D = sl.DmxOutput


def ch5(d, k=0):
    return d.buf[d.par_start(k) - 1 + 4]


print("the driver")
d = D({"backend": "null", "count": 2, "enabled": True, "smooth_s": 0.0})
check("always on (no setting)", d.hw_strobe_on)
d.hw_strobe_on = False
d.set_hw_strobe(8.0)
d._apply_hw_strobe()
check("with the switch forced off a request does nothing", ch5(d) == 0)

d = D({"backend": "null", "count": 2, "enabled": True, "smooth_s": 0.0, "hw_strobe": True})
d.set_rgb(10, 255, 0, 0)
d.set_hw_strobe(1.0)
d._apply_hw_strobe()
lo = ch5(d)
d.set_hw_strobe(20.0)
d._apply_hw_strobe()
hi = ch5(d)
d.set_hw_strobe(5.0)
d._apply_hw_strobe()
mid = ch5(d)
check("slowest -> fastest maps onto 11..255", (lo, hi) == (11, 255) and lo < mid < hi, (lo, mid, hi))
check("every live par gets it", ch5(d, 0) == ch5(d, 1) == mid)
d.set_rgb(10, 0, 255, 0)
check("a repaint keeps the strobe value (not reset to 0)", ch5(d) == mid and d.buf[10 - 1 + 2] > 0)
before = bytes(d.buf[9:16])
d.set_rgb(10, 0, 0, 0)
check("black while strobing is ignored: the par stays lit, the light flashes",
      bytes(d.buf[9:16]) == before)
d.set_hw_strobe(0)
d._apply_hw_strobe()
check("stop: ch5 back to 0 at once", ch5(d) == 0 and ch5(d, 1) == 0)
d.set_rgb(10, 0, 0, 0)
check("...and black paints work again", d.buf[10 - 1 + 1] == 0 and d.buf[10 - 1 + 2] == 0)

print("review findings")
d = D({"backend": "null", "count": 2, "enabled": True, "smooth_s": 0.0, "hw_strobe": True})
d.set_rgb(10, 255, 0, 0)
d.set_rgb(20, 255, 0, 0)
d.set_hw_strobe(5.0)
d._apply_hw_strobe()
d.set_rgb(20, 0, 0, 0)                     # held back while strobing
d.set_hw_strobe(0)
d._apply_hw_strobe()
check("a black held back during the strobe is applied when it ends",
      d.buf[20 - 1 + 1] == 0 and d.buf[10 - 1 + 1] > 0)
d.set_hw_strobe(5.0)
d._apply_hw_strobe()
sl._DMX[0] = d
d2 = sl.dmx_configure({"backend": "null", "count": 2, "enabled": True, "smooth_s": 0.0,
                       "hw_strobe": False})
d2._apply_hw_strobe()
check("box unticked mid-strobe: reconfigure clears ch5 on every par",
      d2.buf[10 - 1 + 4] == 0 and d2.buf[20 - 1 + 4] == 0)

print("swivels strobe too")
d = D({"backend": "null", "count": 1, "enabled": True, "smooth_s": 0.0,
       "heads": {"count": 1}, "wheel": {"count": 1}})
d.set_rgb(260, 255, 0, 0)
d.set_rgb(340, 255, 0, 0)
d.set_hw_strobe(6.0)
d._apply_hw_strobe()
v = ch5(d)
check("RGB swivel and Color-Wheel ch5 follow the pars", v > 10 and d.buf[260 - 1 + 4] == v and d.buf[340 - 1 + 4] == v,
      (v, d.buf[259 + 4], d.buf[339 + 4]))
d.set_rgb(260, 0, 0, 0)
d.set_rgb(340, 0, 0, 0)
check("black held back on the swivels while strobing (stay lit)", d.buf[340 - 1 + 5] > 0)
d.set_hw_strobe(0)
d._apply_hw_strobe()
check("stop: swivel ch5 0 and the held-back black applied",
      d.buf[259 + 4] == 0 and d.buf[339 + 4] == 0 and d.buf[340 - 1 + 5] == 0)
check("RESET ch9 and auto ch8 untouched", d.buf[339 + 7] == 0 and d.buf[339 + 8] == 0)
d2 = D({"backend": "null", "count": 0, "enabled": True, "heads": {"count": 1, "on": False}})
d2.set_hw_strobe(6.0)
d2._apply_hw_strobe()
check("a switched-off swivel row is not strobed", d2.buf[259 + 4] == 0)

print("lapse (a scene that dies can never leave the pars strobing)")
d.set_hw_strobe(8.0)
d._apply_hw_strobe()
on = ch5(d)
time.sleep(D.HW_STROBE_LAPSE_S + 0.15)
d._apply_hw_strobe()
check("no refresh -> back to 0 by itself", on > 0 and ch5(d) == 0, (on, ch5(d)))

print("the Strobe scene")
sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
sl.HeadMotion._loop = lambda self: None
dmx = sl.dmx_configure({"backend": "null", "count": 2, "enabled": True, "smooth_s": 0.0,
                        "hw_strobe": True})
ENG = sl.SceneEngine(sl.VirtualDriver(2), None, sl.TapTempo())
sl._engine_ref[0] = ENG
ENG.light_map = ["dmx:10", "dmx:20"]
try:
    ENG.set_scene("strobe", instant=True, reason="test")
    time.sleep(1.2)
    running = ch5(dmx)
    check("Strobe scene: pars strobing by hardware", running >= 11, running)
    ENG.set_scene("off", instant=True, reason="test")
    time.sleep(0.5)
    check("leaving Strobe: ch5 cleared", ch5(dmx) == 0, ch5(dmx))
    ENG.set_scene("strobe", instant=True, reason="test")
    time.sleep(0.8)
    ENG.set_scene("disco", instant=True, reason="test")
    time.sleep(0.5)
    check("Strobe -> another scene: cleared", ch5(dmx) == 0, ch5(dmx))
    dmx.hw_strobe_on = False
    ENG.set_scene("strobe", instant=True, reason="test")
    time.sleep(0.8)
    check("box off: the Strobe scene never touches ch5", ch5(dmx) == 0, ch5(dmx))
finally:
    try:
        ENG.set_scene("off", instant=True, reason="test")
    except Exception:                                             # noqa: BLE001
        pass

print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.stdout.flush()
os._exit(1 if FAILED else 0)
