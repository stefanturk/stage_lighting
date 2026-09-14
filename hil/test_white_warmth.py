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
import threading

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
    _identify_white = sl.SceneEngine._identify_white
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

    print("the MAPPING identify flash follows the knob too")
    # It was the one white in the rig that ignored the setting: a fixed neutral (200,200,200) on
    # bulbs and (255,255,255) on a strip's comet. At warmth 1 the new value is exactly those, so
    # a rig that never touches the knob sees no change at all.
    eng.white_warmth = 1.0
    check("fully cool is the old fixed bulb white, unchanged",
          eng._identify_white(200) == (200, 200, 200), "%s" % (eng._identify_white(200),))
    check("...and the old fixed comet white, unchanged",
          eng._identify_white(255) == (255, 255, 255), "%s" % (eng._identify_white(255),))
    eng.white_warmth = 0.0
    warm = eng._identify_white(255)
    check("fully warm identifies with the warm white", warm == eng.HIGHLIGHT_BULB_WARM_WHITE,
          "%s" % (warm,))
    # Level is a BRIGHTNESS, so the hue must survive being scaled down to it.
    dim = eng._identify_white(200)
    check("scaling to 200 keeps the same hue, just dimmer",
          max(dim) == 200 and abs(dim[1] / float(dim[0]) - warm[1] / float(warm[0])) < 0.01,
          "%s vs %s" % (dim, warm))
    eng.white_warmth = 0.5
    half = eng._identify_white(255)
    check("halfway sits between the two", warm[1] < half[1] < 255, "%s" % (half,))
    check("and it is never dimmer than the level asked for", max(half) == 255, "%s" % (half,))

    # ...and the chase actually USES it. Checked against the source of _light_mapping_bulb
    # rather than by running it: that method spawns a sender thread and blasts raw UDP at every
    # device on the map, which is not something a unit test should be starting. Asserting "no
    # fixed bright-white literal survives in there" is stronger than naming today's two call
    # sites anyway — it also catches a THIRD one being added later.
    import re
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "stage_lighting.py"), encoding="utf-8").read()
    body = src.split("    def _light_mapping_bulb(self, disc_idx):")[1].split("\n    def ")[0]
    body = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith("#"))
    check("every bright white in the mapping chase comes from the knob",
          body.count("_identify_white(") >= 3, "%d call(s)" % body.count("_identify_white("))
    stray = re.findall(r"\(?\b(?:200, 200, 200|255, 255, 255)\b", body)
    check("...and no fixed one is left behind", not stray, "%s" % stray)
    # The near-black floors are NOT whites and must stay exactly where they are — dimming them
    # with the knob would make the unlit devices glow orange during mapping.
    check("the near-black floors are untouched",
          "(2, 2, 2)" in body and '"r": 1, "g": 1, "b": 1' in body)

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

    print("white does not drift — enforced by the SERVER, not just the browser")
    # Live 2026-09-13. "White doesn't drift" was only ever enforced client-side (the swatch
    # disables the slider and POSTs drift 0; a UI scene change POSTs it again). Every scene
    # change the SERVER made for itself — Auto Scene rotating, Auto Dim entering/leaving, or
    # the rig running with no browser open at all — restored that scene's saved drift and
    # started drifting the white away.
    import colorsys

    class _DriftEng(object):
        _restart_drift = sl.SceneEngine._restart_drift
        _stop_drift = sl.SceneEngine._stop_drift

        def __init__(self, is_white):
            self._live_color_is_white = is_white
            self.live_color = (255, 196, 137) if is_white else (255, 0, 110)
            self.staged_color = self.live_color
            self._drift_lock = threading.Lock()
            self._drift_stop = threading.Event()
            self._drift_gen = 0
            self._drift_thread = None
            self._gliding = False
            self._drift_anchor_h = 0.0

    w = _DriftEng(is_white=True)
    w._restart_drift()
    check("white: _restart_drift starts no drift thread", w._drift_thread is None)
    c = _DriftEng(is_white=False)
    c._restart_drift()
    started = c._drift_thread is not None
    c._drift_stop.set()
    if c._drift_thread:
        c._drift_thread.join(timeout=1)
    check("a real colour still drifts normally", started)

    # The other half: picking white does NOT restart the drift thread (a running drift
    # re-centres on the new colour instead of restarting — see _update_staged_color), so an
    # ALREADY-RUNNING drift would carry on rotating the hue of the white that just replaced
    # its colour. Drive one real tick of _drift_loop to prove it now stands down.
    class _OneTickStop(object):
        """A stop Event that lets exactly one loop pass happen, then ends the loop."""
        def __init__(self, eng):
            self.eng, self.passes = eng, 0

        def is_set(self):
            return False

        def wait(self, _s):
            self.passes += 1
            if self.passes > 1:
                self.eng._drift_gen += 1        # supersede this generation -> loop exits
            return False

    class _LoopEng(object):
        _drift_loop = sl.SceneEngine._drift_loop
        DRIFT_TICK_S = sl.SceneEngine.DRIFT_TICK_S

        def __init__(self):
            self._live_color_is_white = True
            self.staged_color = (255, 196, 137)
            self.live_color = (137, 255, 137)   # already drifted off to green
            self.drift_amount = 0.8             # a real drift is running
            self._drift_gen = 0
            self._drift_anchor_h = 0.0
            self.applied = 0

        def _apply_drift_to_scene(self, **kw):
            self.applied += 1

    le = _LoopEng()
    le._drift_stop = _OneTickStop(le)
    le._drift_loop(0)
    check("a drift already running stands down when white is picked",
          le.live_color == le.staged_color,
          "live=%s staged=%s" % (le.live_color, le.staged_color))
    check("...and it does not keep repainting the scene with a drifted hue", le.applied == 0)

    # The damage, stated as a number, so this can never be dismissed as theoretical.
    wr, wg, wb = sl.SceneEngine.HIGHLIGHT_BULB_WARM_WHITE
    _h, _s, _v = colorsys.rgb_to_hsv(wr / 255, wg / 255, wb / 255)
    drifted = tuple(int(x * 255) for x in colorsys.hsv_to_rgb((_h + 0.25) % 1.0, _s, _v))
    check("warm white is saturated enough to visibly drift, which is why this matters",
          _s > 0.4 and drifted != (wr, wg, wb),
          "sat=%.3f -> a quarter-turn of hue gives %s" % (_s, drifted))
    _ch, _cs, _cv = colorsys.rgb_to_hsv(1.0, 1.0, 1.0)
    check("...while fully-cool white was only ever immune by accident", _cs == 0.0,
          "zero saturation, so rotating its hue does nothing — that is why the OLD "
          "two-white palette never showed this")

    print("every white in the rig follows the knob — no fixed literals left")
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "stage_lighting.py")).read()
    hc = src[src.index("    def _highlight_color(self"):]
    hc = hc[:hc.index("\n    def ", 10)]
    check("_highlight_color's no-hue fallback is not a hard-coded white",
          "255, 255, 255, True" not in hc and "self._warm_white()" in hc,
          "it was the last fixed white left after a4eac4d")

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
