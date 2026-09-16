#!/usr/bin/env python3
"""Sparkle's dark segments are describable, and describing them changes nothing you can see.

Why this exists. Recipes (Lever B) let the strip workers draw their own 40Hz frames from a
description instead of being repainted by the render loop every frame. Until now _desc_active
refused every DARK_REST_SCENES scene outright, because the brightness table published to the
workers carries only the LIT path — an off cell in those scenes rests at a dim floor rather than
going black, and a table entry cannot say that. That exclusion hit exactly the wrong scene:
Sparkle is ~70% dark cells at any instant, so it spent most of its render loop painting black
over black, and it had more to gain from recipes than any scene that was allowed them.

strip_worker.DESC_MODE_REST is the fix — one mode meaning "show the published rest colour" —
and DESC_DARK_REST_SCENES is the allow-list that lets Sparkle through the gate.

What this file pins is that the change is INVISIBLE. Two things can go wrong and neither one
raises: a dark segment under recipes could show a different dim level than the same segment
without them (the stage would change brightness when a hold ended), and a resting segment could
lose its Beat Light rest flag (the flash would start hitting the background it exists to skip).
Both are the kind of fault that reads as "the lights look a bit off tonight".

    python3 hil/test_sparkle_recipes.py
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-56s %s" % ("ok" if ok else "FAIL", name, detail))

    eng = sl.SceneEngine(sl.VirtualDriver(4), None, sl.TapTempo())

    print("the gate is an allow-list, not a lifted rule")
    check("sparkle is still a DARK_REST scene", "sparkle" in eng.DARK_REST_SCENES,
          "its dark cells still rest at the floor — that did not change")
    check("...and is allowed recipes anyway", "sparkle" in eng.DESC_DARK_REST_SCENES)
    check("the other DARK_REST scenes are not",
          not (eng.DARK_REST_SCENES - {"sparkle"}) & eng.DESC_DARK_REST_SCENES,
          "pulse/fireworks/chase still take the old per-frame path")
    check("the allow-list cannot name a scene that has no rest to describe",
          eng.DESC_DARK_REST_SCENES <= eng.DARK_REST_SCENES,
          "DESC_MODE_REST paints the DARK_REST level and nothing else")
    eng.strip_recipes_enabled = True

    print("a dark segment looks the same described or not")
    # The whole risk of this change in one comparison: _bri_apply is what paints an off cell
    # when the render loop owns it, and the published rest colour is what the worker paints
    # when it does. A divergence here is the stage changing brightness the moment a hold ends.
    bus = sw.StripBus(os.path.join(tempfile.mkdtemp(), "bus"), create=True)
    try:
        eng.current = "sparkle"
        eng._strip_bus = bus
        # _desc_active refuses for BLEND_S after the newest slot claim, and _reveal_last_claim
        # starts at 0.0 — which on a freshly started interpreter is only a few hundredths of a
        # second ago, because time.monotonic() reads near zero there (measured 0.038 on this
        # Mac; same quirk hil/test_radio_instrument.py documents). Live that is invisible;
        # in a test that starts fast enough it is the difference between a pass and a fail.
        eng._reveal_last_claim = time.monotonic() - 10.0
        check("_desc_active lets sparkle through", eng._desc_active(), eng._desc_veto)
        eng.current = "fireworks"
        eng._desc_active()
        check("...and still vetoes fireworks by scene", eng._desc_veto == "scene",
              eng._desc_veto)
        eng.current = "sparkle"
        bad = []
        for (bmin, bmax) in [(0.0, 1.0), (0.0, 0.5), (0.25, 1.0), (0.5, 0.6), (1.0, 1.0),
                             (0.0, 0.0)]:
            eng.bri_min_strip, eng.bri_max_strip = bmin, bmax
            eng._bri_tbl = {}
            eng._breathe_cache = None
            eng._desc_bri_key = None
            # What the render loop paints for an off cell in this scene, today.
            want = eng._bri_apply(0, 0, 0, False, strip=True)
            eng._desc_publish_bri()
            got = bus.read_bri()
            if got is None or tuple(got[4]) != want[:3]:
                bad.append(((bmin, bmax), want[:3], None if got is None else tuple(got[4])))
        check("every brightness window agrees exactly", not bad, repr(bad[:2]))
        check("...and the Min thumb still moves it", len(set(
            _rest_at(eng, bus, m) for m in (0.0, 0.3, 0.6, 1.0))) > 1,
            "DARK_REST_MIN is a clamp on the min thumb's floor, not a constant")

        print("a resting segment is painted by the worker, from the frame bytes' place")
        eng.bri_min_strip, eng.bri_max_strip = 0.0, 1.0
        eng._bri_tbl = {}
        eng._breathe_cache = None
        eng._desc_bri_key = None
        eng._desc_publish_bri()
        got = bus.read_bri()
        rest = tuple(got[4])
        slot = bus.attach("10.0.0.1", 4)
        for i in range(4):
            bus.write_seg(slot, i + 1, (9, 9, 9))
        bus.write_desc_rest(slot, 2)
        out = sw._desc_target(bus, slot, 4, 1000.0, (got[1], got[3], got[4]),
                              bus.read(slot, 4))
        check("the resting segment shows the rest colour", out[1] == rest, str(out[1]))
        check("its neighbours keep their frame bytes",
              out[0] == (9, 9, 9) and out[2] == (9, 9, 9), str(out))
        # A rest is static BY DESIGN (see _dark_rest_rgb — it replaced a breathe that the user
        # asked to have removed from exactly this scene). A future "improvement" that animates
        # it here would be re-introducing that, invisibly, in the other process.
        later = sw._desc_target(bus, slot, 4, 1600.0, (got[1], got[3], got[4]),
                                bus.read(slot, 4))
        check("...and it does not animate", later[1] == out[1],
              "the rest level replaced a breathe the user asked to remove")

        print("a lit sparkle segment is a flat recipe, and flat means flat")
        check("tau 0 holds at full freshness forever",
              sw._saw_frac(1000.0, 0.0, 1e9) == 1.0 and sl.SceneEngine._saw_frac(
                  1000.0, 0.0, 1e9) == 1.0,
              "which is how a constant colour is expressed as a sawtooth")
        # Sparkle paints its lit strip segments through _set_slot_env(frac=1.0) precisely so
        # this holds: _env_rgb re-normalises a colour's value, and hue-shifting a value-maxed
        # colour can land a channel on 254 instead of 255, so a plain _set_slot would round
        # apart from the recipe by a step.
        bad = []
        for col in [(255, 0, 0), (254, 130, 3), (12, 200, 255), (255, 255, 255), (1, 1, 1),
                    (7, 3, 0), (128, 129, 130)]:
            er, eg, eb = sw._env_rgb(col[0], col[1], col[2], 1.0, 1.0)
            w = sw._bri_lut_apply(er, eg, eb, got[1], got[3])
            m = max(col)
            if m > 0:
                s = (1.0 * 255.0) / m
                ref = eng._bri_apply(int(col[0] * s), int(col[1] * s), int(col[2] * s), True,
                                     strip=True)
            else:
                ref = eng._bri_apply(col[0], col[1], col[2], True, strip=True)
            if ref[:4] != w:
                bad.append((col, ref[:4], w))
        check("the two paths agree byte-for-byte", not bad, repr(bad[:2]))

        print("Beat Light still knows which pixels are background")
        # _bri_apply returns `resting` True for an off cell in a PULSE_HERO scene, and the
        # workers read that flag every tick to decide which pixels the per-beat flash skips.
        # With recipes live nothing else in main is writing that segment, so the recipe writers
        # own the flag — if they forget it, the flash starts boosting the dark background.
        check("an off cell in sparkle is a rest pixel",
              eng._bri_apply(0, 0, 0, False, strip=True)[4] is True)
        eng._slots = [(0, 1), (0, 2), (0, 3), (0, 4)]
        eng.light_map = ["10.0.0.1"]
        eng._strip_indices = {0}
        eng._bulb_string_indices = set()
        eng._strip_n = {"10.0.0.1": 4}
        eng._gen = eng._handoff_gen = 1
        eng._tls.gen = 1
        eng._bus_rest_last = {}
        check("describing a rest marks it resting",
              eng._desc_write_rest(1) and bus.read_rest(slot, 4)[1] is True)
        check("...and describing it lit clears the flag again",
              eng._desc_write(1, 255, 0, 0, 0.0, 0.0) and bus.read_rest(slot, 4)[1] is False,
              "a lit sparkle segment IS the hero pixel — the flash must hit it")

        print("the UI reads a described segment instead of a frozen buffer")
        # _strip_buf stops tracking a described segment, so without this /state shows whatever
        # colour it held before it went dark, frozen, for as long as it stays dark.
        eng._desc_write_rest(1)
        check("a resting segment answers with the rest colour",
              eng._desc_ui_color("10.0.0.1", 2) == rest,
              str(eng._desc_ui_color("10.0.0.1", 2)))
        check("an undescribed segment still answers None",
              eng._desc_ui_color("10.0.0.1", 4) is None,
              "the caller falls back to _strip_buf, as before")
    finally:
        bus.close()
        bus.unlink()

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


def _rest_at(eng, bus, bri_min):
    """The published rest colour with the Min thumb at `bri_min`."""
    eng.bri_min_strip, eng.bri_max_strip = bri_min, 1.0
    eng._bri_tbl = {}
    eng._breathe_cache = None
    eng._desc_bri_key = None
    eng._desc_publish_bri()
    got = bus.read_bri()
    return None if got is None else tuple(got[4])


if __name__ == "__main__":
    sys.exit(main())
