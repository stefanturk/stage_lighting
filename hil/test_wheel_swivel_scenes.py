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
    check("%-8s RESET/auto/strobe/pattern stay 0" % scene,
          all(dmx.buf[WH - 1 + n - 1] == 0 for n in (4, 5, 8, 9)))
    check("%-8s colour channel never in the auto range" % scene, dmx.buf[WH - 1 + 2] <= 139)
    if scene in ("mirror", "rainbow", "shift"):
        check("%-8s the wheel head moves (pan or tilt range > 20)" % scene,
              max(max(pans) - min(pans), max(tilts) - min(tilts)) > 20,
              (min(pans), max(pans), min(tilts), max(tilts)))
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.exit(1 if FAILED else 0)
