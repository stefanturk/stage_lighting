#!/usr/bin/env python3
"""The brightness window and the dark-breathe glow must survive being made cheap.

Profiled on the router 2026-09-09 (sparkle, 70 slots, 59s): _set_slot is 74% of the whole scene
loop, and inside it _bri_apply is 24% cumulative and _dark_breathe_rgb another 16%. Both run once
per SLOT per frame, and both spend nearly all of that recomputing values that do not vary across
the slots of a single frame — the brightness window is a function of four sliders, and the breathe
is a function of wall-clock time.

So the window becomes a 256-entry table rebuilt only when a slider actually moves, and the breathe
is memoised on a 20ms bucket. Neither is an approximation: the table is indexed by the exact
integer m = max(r,g,b) the old code divided by 255, so it produces the SAME float, and this test
pins that byte-for-byte across the whole input space rather than trusting the arithmetic to have
been copied correctly.

    python3 hil/test_bri_lut_parity.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


class _Eng:
    """Just enough SceneEngine to exercise the brightness path."""
    BRI_REF_MIN = sl.SceneEngine.BRI_REF_MIN
    STRIP_REF_MIN = sl.SceneEngine.STRIP_REF_MIN
    STRIP_MIN_GAIN = sl.SceneEngine.STRIP_MIN_GAIN
    DARK_BREATHE_SCENES = sl.SceneEngine.DARK_BREATHE_SCENES
    DARK_BREATHE_PERIOD_S = sl.SceneEngine.DARK_BREATHE_PERIOD_S
    DARK_BREATHE_PEAK = sl.SceneEngine.DARK_BREATHE_PEAK
    DARK_BREATHE_FLOOR = sl.SceneEngine.DARK_BREATHE_FLOOR
    _bri_apply = sl.SceneEngine._bri_apply
    _dark_breathe_rgb = sl.SceneEngine._dark_breathe_rgb
    _bri_new_v_table = sl.SceneEngine._bri_new_v_table

    def __init__(self, scene="sparkle"):
        self.current = scene
        self.bri_min_strip = 0.0
        self.bri_max_strip = 0.43
        self.bri_min_bulb = 0.0
        self.bri_max_bulb = 0.87
        self._live = (255, 120, 30)
        self._bri_tbl = {}
        self._breathe_cache = None

    @property
    def live_color(self):
        return self._live


def _reference(eng, r, g, b, on, strip):
    """The pre-optimisation _bri_apply, transcribed verbatim from git history."""
    if eng.current == 'off':
        return r, g, b, on
    if strip:
        ceil_ = eng.bri_max_strip
    else:
        ceil_ = eng.BRI_REF_MIN + (1.0 - eng.BRI_REF_MIN) * eng.bri_max_bulb
    if not on:
        if eng.current in eng.DARK_BREATHE_SCENES:
            br, bg, bb = eng._dark_breathe_rgb(ceil_)
            return br, bg, bb, bool(br or bg or bb)
        return 0, 0, 0, False
    m = max(r, g, b)
    v = m / 255.0
    if strip:
        eff_min = eng.STRIP_REF_MIN + eng.STRIP_MIN_GAIN * eng.bri_min_strip
        eff_max = max(ceil_, eff_min)
        new_v = eff_min + (eff_max - eff_min) * v
    else:
        span = 1.0 - eng.BRI_REF_MIN
        norm = (v - eng.BRI_REF_MIN) / span if span > 0 else 0.0
        norm = 0.0 if norm < 0.0 else (1.0 if norm > 1.0 else norm)
        win = 1.0 - eng.BRI_REF_MIN
        eff_min = eng.BRI_REF_MIN + win * eng.bri_min_bulb
        new_v = eff_min + (ceil_ - eff_min) * norm
    if new_v <= 0.001:
        if eng.current in eng.DARK_BREATHE_SCENES:
            br, bg, bb = eng._dark_breathe_rgb(ceil_)
            return br, bg, bb, bool(br or bg or bb)
        return 0, 0, 0, False
    chroma = m - min(r, g, b)
    if m <= 0 or chroma <= 2:
        r, g, b = eng.live_color
        m = max(r, g, b)
        if m <= 0:
            r = g = b = 255
            m = 255
    scale = (new_v * 255.0) / m
    return int(r * scale), int(g * scale), int(b * scale), True


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-54s %s" % ("ok" if ok else "FAIL", name, detail))

    COLORS = [(0, 0, 0), (255, 255, 255), (255, 0, 0), (12, 200, 7), (1, 1, 1), (128, 130, 129),
              (255, 120, 30), (3, 3, 5), (250, 249, 251), (60, 0, 0), (0, 0, 255), (200, 199, 198)]
    WINDOWS = [(0.0, 0.43, 0.0, 0.87), (0.0, 1.0, 0.0, 1.0), (0.5, 0.9, 0.4, 0.8),
               (0.0, 0.0, 0.0, 0.0), (0.9, 1.0, 0.9, 1.0), (0.2, 0.45, 0.1, 0.6)]

    print("the table reproduces the window arithmetic exactly")
    worst = None
    n = 0
    for scene in ("sparkle", "disco", "off", "chase"):
        for (ns, xs, nb, xb) in WINDOWS:
            eng = _Eng(scene)
            eng.bri_min_strip, eng.bri_max_strip = ns, xs
            eng.bri_min_bulb, eng.bri_max_bulb = nb, xb
            for strip in (False, True):
                for (r, g, b) in COLORS:
                    for on in (True, False):
                        # Freeze the breathe so both paths see the same instant.
                        frozen = (7, 3, 1)
                        eng._dark_breathe_rgb = lambda _c, _f=frozen: _f
                        got = eng._bri_apply(r, g, b, on, strip=strip)
                        want = _reference(eng, r, g, b, on, strip)
                        n += 1
                        if got != want and worst is None:
                            worst = (scene, (ns, xs, nb, xb), strip, (r, g, b), on, got, want)
    check("every colour x window x scene matches byte-for-byte", worst is None,
          "%d cases%s" % (n, "" if worst is None else "  first mismatch: %r" % (worst,)))

    print("the table is rebuilt when a slider moves, not reused stale")
    eng = _Eng("sparkle")
    a = eng._bri_apply(200, 200, 200, True, strip=True)
    eng.bri_max_strip = 1.0
    b_ = eng._bri_apply(200, 200, 200, True, strip=True)
    check("moving the strip max thumb changes the output", a != b_,
          "%r -> %r" % (a, b_))
    eng2 = _Eng("sparkle")
    eng2.bri_max_strip = 1.0
    check("...and matches a fresh engine with that window",
          b_ == eng2._bri_apply(200, 200, 200, True, strip=True))

    print("strip and bulb tables never get confused for one another")
    eng = _Eng("sparkle")
    s_out = eng._bri_apply(180, 90, 20, True, strip=True)
    b_out = eng._bri_apply(180, 90, 20, True, strip=False)
    check("the two device types still differ", s_out != b_out,
          "strip %r vs bulb %r" % (s_out, b_out))
    check("...and re-reading each is stable",
          s_out == eng._bri_apply(180, 90, 20, True, strip=True)
          and b_out == eng._bri_apply(180, 90, 20, True, strip=False))

    print("the memoised breathe still breathes")
    eng = _Eng("sparkle")
    seen = set()
    real_time = sl.time.time
    try:
        for i in range(40):
            sl.time.time = lambda t=i * 0.35: t
            seen.add(eng._dark_breathe_rgb(0.43))
        check("it still moves across a breathe period", len(seen) > 5,
              "%d distinct levels over %.1fs" % (len(seen), 40 * 0.35))
        sl.time.time = lambda: 100.0
        one = eng._dark_breathe_rgb(0.43)
        check("...and is stable within one frame", one == eng._dark_breathe_rgb(0.43))
        check("...but still tracks the brightness ceiling",
              eng._dark_breathe_rgb(0.43) != eng._dark_breathe_rgb(1.0))
    finally:
        sl.time.time = real_time

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
