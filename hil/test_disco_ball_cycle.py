#!/usr/bin/env python3
"""The Disco Ball scene cycles colour: every Disco Ball light and every swivel shows the SAME
colour at once (2026-12-05). The DISCO switch over another scene, and the Pointing preview, stay
white.

    python3 hil/test_disco_ball_cycle.py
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
ENG = sl.SceneEngine(sl.VirtualDriver(4), None, sl.TapTempo())
sl._engine_ref[0] = ENG
dmx = sl.dmx_configure({"backend": "null", "enabled": True, "heads": {"count": 2}})
H = dmx.rgb_head_starts
BALL = "dmx:%d" % 10
ENG.light_map = ["dmx:%d" % h for h in H] + [BALL]
ENG.spot_lights = {"disco": {BALL}}
hm = HM(ENG)
ENG.heads = hm

real_mono = time.monotonic
skew = [0.0]                                # seconds added to the clock: it only ever moves forward
time.monotonic = lambda: real_mono() + skew[0]          # (restored at the end)
try:
    print("the shared colour")
    ENG.current = "mirror"
    check("outside the Disco Ball scene there is none", ENG.disco_ball_rgb() is None)
    ENG.current = "discoball"
    seen = set()
    for i in range(96):
        skew[0] += ENG.DISCO_BALL_CYCLE_S / 96.0
        seen.add(ENG.disco_ball_rgb())
    check("it walks the whole hue wheel (many different colours in one cycle)", len(seen) > 60, len(seen))
    check("every colour is bright (top channel 255)", all(max(c) == 255 for c in seen))
    start = ENG.disco_ball_rgb()
    skew[0] += ENG.DISCO_BALL_CYCLE_S
    check("and comes back round after one cycle", ENG.disco_ball_rgb() in (start, ) + tuple(seen))

    print("white and speed (2026-12-06)")
    ENG._live_color_is_white = True
    check("the white swatch picked: no cycling colour, bright white", ENG.disco_ball_rgb() is None)
    r, g, b_, on = ENG._disco_light_override(len(ENG.light_map) - 1, 5, 5, 5, False)
    check("...and a Disco Ball light shows the warm white", (r, g, b_) == ENG._full_warm_white() and on)
    ENG._live_color_is_white = False

    def turns_in(speed, secs=24.0):
        """How many full hue turns the colour makes over `secs` seconds at a speed setting."""
        ENG.scene_speeds["discoball"] = speed
        ENG.disco_ball_rgb()
        last_h, turned = None, 0.0
        n = int(secs / 0.25)
        for _ in range(n):
            skew[0] += 0.25
            rgb = ENG.disco_ball_rgb()
            h = sl.colorsys.rgb_to_hsv(*(c / 255.0 for c in rgb))[0]
            if last_h is not None:
                d = (h - last_h) % 1.0
                turned += d if d < 0.5 else 0.0
            last_h = h
        return turned
    t_slow, t_med, t_ultra = turns_in(0), turns_in(1), turns_in(3)
    check("Slow turns about half a turn in 24 s", 0.4 < t_slow < 0.6, round(t_slow, 2))
    check("Med turns about one turn in 24 s", 0.9 < t_med < 1.1, round(t_med, 2))
    check("Ultra turns about four turns in 24 s", 3.6 < t_ultra < 4.4, round(t_ultra, 2))
    ENG.scene_speeds["discoball"] = 1

    print("the Disco Ball lights")
    skew[0] += 8.0
    want = ENG.disco_ball_rgb()
    r, g, b, on = ENG._disco_light_override(len(ENG.light_map) - 1, 5, 5, 5, False)
    check("a Disco Ball light shows that colour, on", (r, g, b) == want and on, (r, g, b, on))
    ENG.current = "mirror"
    ENG.heads._disco_wanted = lambda name: True        # the DISCO switch over another scene
    r, g, b, on = ENG._disco_light_override(len(ENG.light_map) - 1, 5, 5, 5, False)
    check("the DISCO switch over another scene stays warm white", (r, g, b) == ENG._full_warm_white(), (r, g, b))
    del ENG.heads._disco_wanted
    ENG.current = "discoball"

    print("the swivels")
    t = 5000.0
    for _ in range(int(25.0 / 0.025)):
        t += 0.025
        skew[0] += 0.025
        ENG.current = "discoball"
        hm._tick(dmx, t, 0.025)
    ok_all = True
    detail = []
    want = ENG.disco_ball_rgb()
    for s in H:
        ov = dmx.head_override.get(s)
        base = s - 1
        r_ch, g_ch, b_ch, w_ch = (dmx.buf[base + int(off) - 1] for off in dmx.head["rgbw"])
        detail.append((ov, (r_ch, g_ch, b_ch, w_ch)))
        ok_all = ok_all and ov is not None and len(ov) > 2 and ov[2] == want and w_ch == 255 \
            and max(r_ch, g_ch, b_ch) > 0
    check("each swivel carries the same colour, white LED on (since 2026-12-08)", ok_all, detail)
    cols = {dmx.head_override[s][2] for s in H if dmx.head_override.get(s)}
    check("both swivels share one colour", len(cols) == 1, cols)
finally:
    time.monotonic = real_mono
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.exit(1 if FAILED else 0)
