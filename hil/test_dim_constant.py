#!/usr/bin/env python3
"""Dim (scene id "dim", was "pulse") holds ONE constant dark level; red / deep blue get a boost.

2026-12-24 ask: Dim should not breathe up and down, and hues our eyes see as darker (red, deep
blue) need more drive so the stage reads evenly dim whatever the colour.

    python3 hil/test_dim_constant.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _src import stage_source                                      # noqa: E402

FAILED = []


def check(name, ok, detail=""):
    print("  %-4s %-70s %s" % ("ok" if ok else "FAIL", name, detail))
    if not ok:
        FAILED.append(name)


E = sl.SceneEngine
lum = lambda c: sum(w * v for w, v in zip((0.2126, 0.7152, 0.0722), c))

print("=== constant level ===")
body = stage_source().split("def _dim_loop", 1)[1].split("    @staticmethod", 1)[0]
check("the loop no longer oscillates (no cos / phase)", "math.cos" not in body and "phase" not in body)
check("the scene id is dim, old 'pulse' is migrated",
      'elif name == "dim"' in stage_source() and '"pulse": "dim"' in stage_source())
check("white sits at the constant level", E._dim_rgb(255, 255, 255) == (38, 38, 38),
      str(E._dim_rgb(255, 255, 255)))

print("=== red and deep blue are boosted, green and white are not ===")
g = {n: E._dim_gain(*c) for n, c in {"white": (255, 255, 255), "green": (0, 255, 0),
     "red": (255, 0, 0), "blue": (0, 0, 255), "yellow": (255, 200, 0)}.items()}
check("white / green / yellow get no boost", g["white"] == g["green"] == g["yellow"] == 1.0, str(g))
check("red is lifted", 1.5 < g["red"] <= E.DIM_GAIN_MAX, "%.2f" % g["red"])
check("deep blue is lifted the most, capped", g["blue"] == E.DIM_GAIN_MAX, "%.2f" % g["blue"])
check("a dim swatch is not boosted twice (hue only)",
      E._dim_gain(100, 0, 0) == E._dim_gain(255, 0, 0))
check("never dimmer than the level, never above 255",
      all(1 <= v <= 255 for c in [(255, 0, 0), (0, 0, 255), (255, 255, 255)] for v in E._dim_rgb(*c)))
spread = lambda f: max(f(c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]) / \
                   min(f(c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)])
check("red/green/blue look closer in brightness than un-boosted",
      spread(lambda c: lum(E._dim_rgb(*c))) < spread(lum),
      "%.1fx vs %.1fx" % (spread(lambda c: lum(E._dim_rgb(*c))), spread(lum)))

print("\n%s" % ("ALL OK" if not FAILED else "FAILED: %s" % FAILED))
sys.exit(1 if FAILED else 0)
