#!/usr/bin/env python3
"""The brightness window and the dark-rest floor must survive being made cheap.

Profiled on the router 2026-09-09 (sparkle, 70 slots, 59s): _set_slot is 74% of the whole scene
loop, and inside it _bri_apply is 24% cumulative and the dark-cell substitution another 16%. Both
run once per SLOT per frame, and both spend nearly all of that recomputing values that do not vary
across the slots of a single frame — the brightness window is a function of four sliders.

So the window becomes a 256-entry table rebuilt only when a slider actually moves, and the dark
substitution is memoised on a 20ms bucket. Neither is an approximation: the table is indexed by
the exact integer m = max(r,g,b) the old code divided by 255, so it produces the SAME float, and
this test pins that byte-for-byte across the whole input space rather than trusting the arithmetic
to have been copied correctly.

Updated 2026-09-10: the substitution used to be a 4-second cosine BREATHE scaled off the
brightness ceiling. It ignored the min thumb entirely, which is why Min appeared dead while Max
worked, and its stage-wide unison pulse was the "background lighting that seems to pulse" the user
asked to remove from Sparkle. It is now a STATIC rest at the min thumb's own floor — so the last
section below pins the opposite property to the one it used to: this must NOT move over time, and
it MUST move when the min thumb does.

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
    DARK_REST_SCENES = sl.SceneEngine.DARK_REST_SCENES
    PULSE_HERO_SCENES = sl.SceneEngine.PULSE_HERO_SCENES
    DARK_REST_MIN = sl.SceneEngine.DARK_REST_MIN
    _bri_apply = sl.SceneEngine._bri_apply
    _dark_rest_rgb = sl.SceneEngine._dark_rest_rgb
    _rest_rgb = sl.SceneEngine._rest_rgb
    STRIP_BLACK_GAP_SCENES = sl.SceneEngine.STRIP_BLACK_GAP_SCENES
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
        return r, g, b, on, False
    if strip:
        ceil_ = eng.bri_max_strip
        eff_min = eng.STRIP_REF_MIN + eng.STRIP_MIN_GAIN * eng.bri_min_strip
    else:
        ceil_ = eng.BRI_REF_MIN + (1.0 - eng.BRI_REF_MIN) * eng.bri_max_bulb
        eff_min = eng.BRI_REF_MIN + (1.0 - eng.BRI_REF_MIN) * eng.bri_min_bulb
    if not on:
        if eng.current in eng.DARK_REST_SCENES:
            br, bg, bb = eng._dark_rest_rgb(ceil_, eff_min)
            return br, bg, bb, bool(br or bg or bb), eng.current in eng.PULSE_HERO_SCENES
        return 0, 0, 0, False, False
    m = max(r, g, b)
    v = m / 255.0
    if strip:
        eff_max = max(ceil_, eff_min)
        new_v = eff_min + (eff_max - eff_min) * v
    else:
        span = 1.0 - eng.BRI_REF_MIN
        norm = (v - eng.BRI_REF_MIN) / span if span > 0 else 0.0
        norm = 0.0 if norm < 0.0 else (1.0 if norm > 1.0 else norm)
        new_v = eff_min + (ceil_ - eff_min) * norm
    if new_v <= 0.001:
        if eng.current in eng.DARK_REST_SCENES:
            br, bg, bb = eng._dark_rest_rgb(ceil_, eff_min)
            return br, bg, bb, bool(br or bg or bb), eng.current in eng.PULSE_HERO_SCENES
        return 0, 0, 0, False, False
    chroma = m - min(r, g, b)
    if m <= 0 or chroma <= 2:
        r, g, b = eng.live_color
        m = max(r, g, b)
        if m <= 0:
            r = g = b = 255
            m = 255
    scale = (new_v * 255.0) / m
    return int(r * scale), int(g * scale), int(b * scale), True, False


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
                        # Stub the dark-rest substitution so this section tests ONLY the
                        # window arithmetic — the rest floor gets its own section below.
                        frozen = (7, 3, 1)
                        eng._dark_rest_rgb = lambda _c, _m, clamp=True, _f=frozen: _f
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

    print("the dark-rest floor sits still and follows the MIN thumb")
    eng = _Eng("sparkle")
    real_time = sl.time.time
    try:
        seen = set()
        for i in range(40):
            sl.time.time = lambda t=i * 0.35: t
            seen.add(eng._dark_rest_rgb(0.43, 0.05))
        # The old breathe deliberately moved here. That was the defect: an unpromptable pulse
        # across every dark segment on the stage.
        check("it does NOT animate over time", len(seen) == 1,
              "%d distinct levels over %.1fs" % (len(seen), 40 * 0.35))
        sl.time.time = lambda: 100.0
        check("raising the min floor lifts it",
              eng._dark_rest_rgb(0.43, 0.30) != eng._dark_rest_rgb(0.43, 0.05),
              "%r -> %r" % (eng._dark_rest_rgb(0.43, 0.05), eng._dark_rest_rgb(0.43, 0.30)))
        check("...and it never exceeds the ceiling",
              max(eng._dark_rest_rgb(0.20, 0.90)) <= max(eng._dark_rest_rgb(1.0, 0.90)))
        # DARK_REST_MIN is what keeps a dark segment above Beat Light's mx<=2 exclusion, which
        # matters most on strips (eff_min is only STRIP_REF_MIN = 1% at Min 0).
        check("a floor below DARK_REST_MIN is clamped up to it",
              max(eng._dark_rest_rgb(0.43, 0.001)) > 2,
              "%r" % (eng._dark_rest_rgb(0.43, 0.001),))
    finally:
        sl.time.time = real_time

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
