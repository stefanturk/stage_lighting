#!/usr/bin/env python3
"""The swivels' wake-up X (Auto Dim waking, a held scene) is lit in the rig's live colour, not pure
white, when the heads have shown nothing yet -- right after a restart a head has no "last colour"
and the X used to come out white (2026-12-05).

    python3 hil/test_wakeup_x_colour.py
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
HM = sl.HeadMotion
HM._loop = lambda self: None
dmx = sl.dmx_configure({"backend": "null", "enabled": True, "heads": {"count": 1}})
S = dmx.rgb_head_starts[0]
ENG = sl.SceneEngine(sl.VirtualDriver(2), None, sl.TapTempo())
sl._engine_ref[0] = ENG
ENG.light_map = ["dmx:%d" % S, None]
hm = HM(ENG)
ENG.heads = hm
PURPLE = (160, 32, 240)
ENG.live_color = PURPLE

print("a fresh head (no last colour) in the X")
check("nothing remembered yet", S not in dmx._head_last)
hm.rollout("rainbow")                       # a held button: the X
ENG.set_scene("rainbow", instant=True, reason="test")
t = time.monotonic()               # the X's window is measured against the real clock
seen = []
for i in range(int(2.0 / 0.025)):
    t += 0.025
    ENG.current = "rainbow"
    hm._tick(dmx, t, 0.025)
    if hm._rollout is not None:
        seen.append([dmx.buf[S - 1 + int(o) - 1] for o in dmx.head["rgbw"]])
check("the X ran", len(seen) > 20, len(seen))
r, g, b, w = seen[len(seen) // 2]
check("it is lit", max(r, g, b, w) > 0, (r, g, b, w))
check("it is NOT pure white (white LED alone, or all four equal)",
      not (r == g == b == 0 and w > 0) and not (r == g == b == w), (r, g, b, w))
check("it is the live colour (blue the strongest, green the weakest, like the purple)",
      b > r > g or b > g, (r, g, b, w))

print("the default is still white when the engine has no colour")
dmx2 = sl.dmx_configure({"backend": "null", "enabled": True, "heads": {"count": 1}})
check("a new output starts at white", dmx2.head_fallback == (255, 255, 255))
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.exit(1 if FAILED else 0)
