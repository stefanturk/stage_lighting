#!/usr/bin/env python3
"""2026-12-11 queue: Whole song scene length, Disco Ball only when configured (+ reset), the
Disco Ball colour holding still at drift 0, and a single input feeding kick AND snare.

    python3 hil/test_lights_queue_1211.py
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import ui24_audio as ua                                            # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
sl.HeadMotion._loop = lambda self: None
E = sl.SceneEngine(sl.VirtualDriver(4), None, sl.TapTempo())
sl._engine_ref[0] = E
E.heads = sl.HeadMotion(E)
E.light_map = ["dmx:10"]

print("Whole song")
check("'song' is an accepted scene length", E.set_auto_length("song"))
check("it has no timed window (out of reach)", E._auto_window_beats() >= 10 ** 6)
check("the readout says 0 bars for it", E._auto_state_readout()["auto_window_bars"] == 0)
E.set_auto_length("2")
check("32 bars still 128 beats", E._auto_window_beats() == E.AUTO_WINDOW_BEATS * 2)

print("Disco Ball only when configured")
check("nothing set up: not configured", not E.disco_configured())
check("Auto Scene's pool leaves Disco Ball out",
      all("discoball" not in E._favorite_pool(g) for g in E.SCENE_GROUPS))
E.spot_lights = {"disco": {"dmx:10"}}
check("a ticked Disco Ball light: configured", E.disco_configured())
E.spot_lights = {}
E.heads.spots["disco"] = {"1": [10.0, 5.0]}
check("a saved swivel spot: configured", E.disco_configured())
E.heads.disco = True
E.spot_lights = {"disco": {"dmx:10"}}
E.heads.disco_off.add(3)
E.no_disco_ball()
check("'There is no disco ball' clears spots, lights and ticks, switch off",
      not E.disco_configured() and not E.heads.disco and not E.heads.disco_off and not E.spot_lights.get("disco"))

print("Disco Ball colour at drift 0")
E.current = "discoball"
E._live_color_is_white = False
E.drift_amount = 0.0
a = E.disco_ball_rgb()
import time
E._disco_ball_t -= 3.0
b = E.disco_ball_rgb()
check("drift at its minimum holds one colour", a == b, "%s %s" % (a, b))
E.drift_amount = 0.5
E._disco_ball_t -= 0.9
c = E.disco_ball_rgb()
E._disco_ball_t -= 0.9
d = E.disco_ball_rgb()
check("above 0 the colour moves", len({a, c, d}) > 1, "%s %s %s" % (a, c, d))

print("single input feeds kick and snare")
for mode in ("mixed", "mix", "split"):
    u = ua.Ui24Source({"beat_channels": [1, 2] if mode != "split" else [1], "beat_mode": mode})
    check("%s: a snare consumer exists" % mode, u.snare is not None)
u = ua.Ui24Source({"beat_channels": [1, 2], "beat_mode": "mixed"})
import numpy as np
pushed = []
u.kick._push = lambda b: pushed.append(("kick", b))
u.snare._push = lambda b: pushed.append(("snare", b))
blk = np.random.RandomState(1).uniform(-0.5, 0.5, (384, 2)).astype("float32")
u._tail = {}
u._np = np
u._taps = ua._lowpass_taps(np)
u._process(np, blk)
kinds = {k for k, _ in pushed}
check("the same audio reaches both", kinds == {"kick", "snare"} and
      len({b for k, b in pushed if k == "kick"} ^ {b for k, b in pushed if k == "snare"}) == 0, str(kinds))

print("FAILED: " + ", ".join(FAILED) if FAILED else "PASS")
sys.exit(1 if FAILED else 0)
