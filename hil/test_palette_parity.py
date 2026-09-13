#!/usr/bin/env python3
"""The color row: eleven evenly-spaced hues plus one white, and the server's copy agrees.

2026-09-13: the palette used to be ten hand-picked colors — two greens about 30 degrees apart,
nothing at all between yellow and green — so moving along the row jumped unevenly and some of the
wheel was unreachable from the swatches. It is now eleven hues at i/11, which are exactly evenly
spaced, plus the warmth-aware white (twelve tiles, filling the 6-column grid).

Later the same day: hue 4/11 was still reading as the same green as hue 3/11 on a bulb, so it was
darkened into a forest green. It keeps its exact hue slot — the even-spacing check below covers all
eleven, unrelaxed — and is exempted by index from the saturation/value checks only.

The parity check is the load-bearing one. The palette exists TWICE — `PRESETS` in ui/index.html
for the swatch row, and `SceneEngine.AUTO_COLORS` in stage_lighting.py for what Auto Scene rolls.
Nothing in the running system compares them, so if they drift apart Auto quietly picks colors that
appear nowhere on the row, and the UI's swatch highlight (an exact-RGB findIndex) matches nothing.

Nothing here needs lights, a desk, or the router.

    python3 hil/test_palette_parity.py
"""
import colorsys
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-60s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def read_presets():
    """The PRESETS array out of the shipping UI file: the literal colors, and the white entry."""
    html = open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    start = html.index("const PRESETS = [")
    # End on the array's own closing bracket at its indent level — a plain search for "];"
    # stops early, because the white entry's `warmWhiteRGB()[0];` contains that pair too.
    body = html[start:html.index("\n  ];", start)]
    colors = [tuple(int(v) for v in m)
              for m in re.findall(r"\{\s*r:\s*(\d+),\s*g:\s*(\d+),\s*b:\s*(\d+)\s*\}", body)]
    return colors, body


def main():
    colors, body = read_presets()

    print("the row is eleven hues plus one white")
    check("eleven literal colors", len(colors) == 11, "found %d" % len(colors))
    check("exactly one white entry", body.count("isWhite: true") == 1)
    check("twelve tiles fills the 6-column grid", (len(colors) + 1) % 6 == 0,
          "%d tiles" % (len(colors) + 1))

    print("the white is the warmth knob's color, not a frozen literal")
    # A literal here would mean dragging warmth left the swatch showing the old white.
    check("white reads warmWhiteRGB() live", "get r() { return warmWhiteRGB()[0]; }" in body)
    check("white is excluded from drift", "noDrift: true" in body)

    print("the eleven are evenly spaced around the wheel at full saturation")
    hues = [colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)[0] for r, g, b in colors]
    gaps = [(hues[i + 1] - hues[i]) % 1.0 for i in range(len(hues) - 1)]
    want = 1.0 / 11
    worst = max(abs(g - want) for g in gaps)
    check("every neighbouring pair is the same distance apart", worst < 0.004,
          "worst gap is %.1f deg off the even %.1f deg" % (worst * 360, want * 360))
    check("they go all the way round once, with no doubling back",
          all(g > 0 for g in gaps) and sum(gaps) < 1.0,
          "total travel %.0f deg" % (sum(gaps) * 360))
    sats = [colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)[1] for r, g, b in colors]
    vals = [colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)[2] for r, g, b in colors]
    # Hue 4/11 is the one deliberate exception (2026-09-13): at full value it was a second plain
    # green, near-indistinguishable on a bulb from hue 3/11 beside it, so it was taken down to a
    # forest green. Exempted BY INDEX, not by lowering the threshold for everyone — the moment a
    # second swatch drifts off full saturation this still fails, which is the point. Its own
    # darkness is asserted separately below, so the exemption can never quietly become "any value".
    FOREST = 4
    others = [i for i in range(len(colors)) if i != FOREST]
    check("all fully saturated except the forest green",
          min(sats[i] for i in others) > 0.99,
          "lowest saturation %.3f" % min(sats[i] for i in others))
    check("all at full value except the forest green — Brightness is what dims them",
          min(vals[i] for i in others) > 0.99,
          "lowest value %.3f" % min(vals[i] for i in others))
    # The exemption has to be spent on an actually-dark green, not on a swatch that drifted. Its
    # hue is NOT exempted anywhere — the even-spacing check above still covers all eleven.
    check("the forest green is genuinely dark and still green",
          0.3 < vals[FOREST] < 0.7 and 0.7 < sats[FOREST] < 0.95
          and 0.30 < hues[FOREST] < 0.42,
          "hue %.0f deg, sat %.2f, val %.2f"
          % (hues[FOREST] * 360, sats[FOREST], vals[FOREST]))
    check("it is clearly darker than the green next to it",
          vals[FOREST] < vals[FOREST - 1] - 0.25,
          "forest val %.2f vs neighbour %.2f" % (vals[FOREST], vals[FOREST - 1]))

    print("the server's copy is the same list")
    auto = [tuple(c) for c in sl.SceneEngine.AUTO_COLORS]
    check("Auto Scene rolls exactly the swatch colors", auto == colors,
          "" if auto == colors else "UI %s vs engine %s" % (colors[:2], auto[:2]))
    check("and no more and no fewer", len(auto) == len(colors),
          "engine has %d, UI has %d" % (len(auto), len(colors)))
    check("white is not one of Auto's colors", not any(r == g == b for r, g, b in auto),
          "white is the warmth knob's, not a hue to roll")

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
