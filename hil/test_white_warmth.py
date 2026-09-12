#!/usr/bin/env python3
"""The white warmth knob: its lerp, its clamp, its settings round-trip, and its wire convention.

2026-09-12: the palette used to carry two fixed whites (pure white, warm beige). Now there is
one "white" concept and it is continuous — a slider from fully warm (HIGHLIGHT_BULB_WARM_WHITE,
the bulb hold-to-highlight color that already existed) to fully bright (COOL_WHITE_RGB), read
live by _warm_white() from every place in the rig that used to hold a fixed white literal.

Nothing here needs lights, a desk, or the router.

    python3 hil/test_white_warmth.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Eng(object):
    """Just enough SceneEngine to exercise the warmth methods, with no threads."""
    HIGHLIGHT_BULB_WARM_WHITE = sl.SceneEngine.HIGHLIGHT_BULB_WARM_WHITE
    COOL_WHITE_RGB = sl.SceneEngine.COOL_WHITE_RGB
    _warm_white = sl.SceneEngine._warm_white
    set_white_warmth = sl.SceneEngine.set_white_warmth

    def __init__(self):
        self.white_warmth = 1.0
        self.white_warmth_target = 1.0
        self.eased = 0
        self._live_color_is_white = False

    def _start_brightness_ease(self):
        self.eased += 1


def main():
    eng = _Eng()

    print("the blend hits both ends and the middle")
    eng.white_warmth = 0.0
    check("fully warm is exactly the warm white", eng._warm_white() == eng.HIGHLIGHT_BULB_WARM_WHITE,
          str(eng._warm_white()))
    eng.white_warmth = 1.0
    check("fully cool is exactly the cool white", eng._warm_white() == eng.COOL_WHITE_RGB,
          str(eng._warm_white()))
    wr, wg, wb = eng.HIGHLIGHT_BULB_WARM_WHITE
    cr, cg, cb = eng.COOL_WHITE_RGB
    eng.white_warmth = 0.5
    mid = (round((wr + cr) / 2.0), round((wg + cg) / 2.0), round((wb + cb) / 2.0))
    check("halfway is the midpoint of the two", eng._warm_white() == mid,
          "%s vs expected %s" % (eng._warm_white(), mid))

    # The knob has to move the color MONOTONICALLY, or dragging it would wander rather than
    # warm. The warm end is redder and dimmer in green/blue, so green and blue must rise with t
    # while red (255 at both ends on this pair) simply must not move.
    seq = []
    for i in range(11):
        eng.white_warmth = i / 10.0
        seq.append(eng._warm_white())
    check("green rises steadily from warm to cool",
          all(b[1] >= a[1] for a, b in zip(seq, seq[1:])) and seq[-1][1] > seq[0][1],
          "%d -> %d" % (seq[0][1], seq[-1][1]))
    check("blue rises steadily from warm to cool",
          all(b[2] >= a[2] for a, b in zip(seq, seq[1:])) and seq[-1][2] > seq[0][2],
          "%d -> %d" % (seq[0][2], seq[-1][2]))
    check("every step stays a legal 0-255 color",
          all(all(0 <= c <= 255 for c in rgb) for rgb in seq))

    print("setting the knob clamps, and always starts the ease")
    eng.eased = 0
    eng.set_white_warmth(-0.5)
    check("below the bottom clamps to fully warm", eng.white_warmth_target == 0.0,
          str(eng.white_warmth_target))
    eng.set_white_warmth(1.5)
    check("above the top clamps to fully cool", eng.white_warmth_target == 1.0,
          str(eng.white_warmth_target))
    eng.set_white_warmth(0.73)
    check("a normal value passes straight through", eng.white_warmth_target == 0.73,
          str(eng.white_warmth_target))
    check("each set eased toward the new target", eng.eased == 3, "%d eases" % eng.eased)

    print("the wire convention: 0..1 floats and 0..100 ints both work")
    # These call the REAL function the endpoint calls. An earlier draft of this test re-declared
    # the conversion inline and therefore proved only that the test agreed with itself.
    check("a fraction passes through", sl.warmth_from_request(0.42) == 0.42)
    check("a 0..100 slider value is scaled down", abs(sl.warmth_from_request(73) - 0.73) < 1e-9)
    check("1.0 is the boundary and is NOT rescaled", sl.warmth_from_request(1.0) == 1.0,
          "otherwise 'fully cool' would come back as 1%")
    check("100 is fully cool", sl.warmth_from_request(100) == 1.0)
    check("garbage out of range still lands in range",
          sl.warmth_from_request(999) == 1.0 and sl.warmth_from_request(-5) == 0.0)

    print("the saved setting round-trips, and 'never set' is its own answer")
    check("a saved value comes back", sl.load_white_warmth({"white_warmth": 0.4}) == 0.4)
    check("a saved value out of range is clamped", sl.load_white_warmth({"white_warmth": 5.0}) == 1.0)
    check("no saved value means 'leave the default alone'", sl.load_white_warmth({}) is None,
          "None, not 0.0 — 0.0 would boot an untouched rig orange")
    check("a corrupt saved value is ignored, not crashed on",
          sl.load_white_warmth({"white_warmth": "warm"}) is None)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
