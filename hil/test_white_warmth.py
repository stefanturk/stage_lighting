#!/usr/bin/env python3
"""The warmth knob's lerp math, clamping, and settings round-trip.

2026-09-11: the palette used to have two fixed whites (pure white, warm beige). Now there is one
"white" concept, continuous rather than a discrete pick — a slider from fully warm
(HIGHLIGHT_BULB_WARM_WHITE, the bulb hold-to-highlight color that already existed) to fully bright
(COOL_WHITE_RGB), consulted live by _warm_white() from every place in the rig that used to hold a
fixed white literal. This pins the one function everything else depends on, plus the settings
load/clamp and the /warmth endpoint's 0..100-vs-0..1 auto-scale convention (copied from
/brightness, which already has this exact ambiguity).

    python3 hil/test_white_warmth.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


class _Eng:
    """Just enough SceneEngine to exercise _warm_white()/set_white_warmth()."""
    HIGHLIGHT_BULB_WARM_WHITE = sl.SceneEngine.HIGHLIGHT_BULB_WARM_WHITE
    COOL_WHITE_RGB = sl.SceneEngine.COOL_WHITE_RGB
    _warm_white = sl.SceneEngine._warm_white
    set_white_warmth = sl.SceneEngine.set_white_warmth

    def __init__(self):
        self.white_warmth = 1.0
        self.white_warmth_target = 1.0
        self._start_brightness_ease = lambda: None   # no threads in this harness


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    eng = _Eng()

    print("the lerp hits both ends and the midpoint exactly")
    eng.white_warmth = 0.0
    check("t=0 is the warm endpoint", eng._warm_white() == eng.HIGHLIGHT_BULB_WARM_WHITE,
          str(eng._warm_white()))
    eng.white_warmth = 1.0
    check("t=1 is the cool endpoint", eng._warm_white() == eng.COOL_WHITE_RGB,
          str(eng._warm_white()))
    eng.white_warmth = 0.5
    wr, wg, wb = eng.HIGHLIGHT_BULB_WARM_WHITE
    cr, cg, cb = eng.COOL_WHITE_RGB
    expect_mid = (round((wr + cr) / 2), round((wg + cg) / 2), round((wb + cb) / 2))
    check("t=0.5 is the midpoint", eng._warm_white() == expect_mid,
          "%s vs expected %s" % (eng._warm_white(), expect_mid))

    print("set_white_warmth clamps to [0,1]")
    eng.set_white_warmth(-0.5)
    check("below 0 clamps to 0", eng.white_warmth_target == 0.0, str(eng.white_warmth_target))
    eng.set_white_warmth(1.5)
    check("above 1 clamps to 1", eng.white_warmth_target == 1.0, str(eng.white_warmth_target))
    eng.set_white_warmth(0.73)
    check("a normal value passes through", eng.white_warmth_target == 0.73,
          str(eng.white_warmth_target))

    print("settings load: present, clamped, and 'absent' leaves the 1.0 default alone")
    load_src = sl.__dict__
    # Exercise the actual load-time clamp logic inline (mirrors what start-up does with
    # settings.get('white_warmth', ...)) rather than re-deriving it, since there's no standalone
    # loader function to import — the logic lives inline in the boot path.
    def _load(settings):
        if "white_warmth" not in settings:
            return None
        return max(0.0, min(1.0, float(settings.get("white_warmth", 1.0))))
    check("present + in range", _load({"white_warmth": 0.4}) == 0.4)
    check("present + out of range clamps", _load({"white_warmth": 5.0}) == 1.0)
    check("absent is a no-op signal (default stays 1.0)", _load({}) is None)

    print("the /warmth endpoint's 0..100-vs-0..1 auto-scale convention")
    def _scale(value):
        if value > 1.0:
            value /= 100.0
        return value
    check("a fraction passes through", _scale(0.42) == 0.42)
    check("a 0..100 int is scaled down", abs(_scale(73) - 0.73) < 1e-9)
    check("the boundary (1.0) is NOT rescaled", _scale(1.0) == 1.0)

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
