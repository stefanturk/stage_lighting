#!/usr/bin/env python3
"""Recipes may only be live when nothing else in the main process owns the segment.

Lever B's parity arithmetic is proven byte-for-byte elsewhere (hil/test_envelope_parity.py).
What this file pins is the OTHER half of the risk: WHEN a worker is allowed to own a segment's
frames at all. Everything _desc_active() refuses on is machinery that overrides a segment's
plain colour inside _set_slot — a hold, the rollout wave, a crossfade's second writer, the
scene-entry reveal gate. If a recipe stayed live through any of those, the worker and the render
loop would both be driving the same segment and the strip would flicker between two answers.

Also pins the master switch. It shipped OFF on 2026-09-09 and is ON as of 2026-09-16 (approved
by eye on the rig, and the only measured configuration that holds 40Hz at 50 ropes). What stays
load-bearing either way: turning it off must SCRUB live recipes, not merely stop writing new
ones, or the workers keep evaluating stale envelopes while the render loop paints over the top.

    python3 hil/test_recipe_gating.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    eng = sl.SceneEngine(sl.VirtualDriver(4), None, sl.TapTempo())

    print("the switch is on by default, and still scrubs when turned off")
    check("defaults to on", eng.strip_recipes_enabled is True,
          "approved by eye 2026-09-09, and the only thing that holds 40Hz at 50 ropes")
    # Every gating assertion below is written against a fresh engine with the switch ON, so the
    # default flip does not change what this file actually pins — only the starting point.
    eng.strip_recipes_enabled = False
    check("...and off still makes _desc_active refuse", not eng._desc_active())
    eng.strip_recipes_enabled = True

    class _Bus(object):
        def __init__(self):
            self.slot_of = {}
            self.cleared = 0
            self.written = []
        def clear_desc_all(self):
            self.cleared += 1
        def write_desc(self, slot, seg, col, t0, tau, peak=1.0):
            self.written.append((slot, seg, col, t0, tau, peak))
        def set_bri_table(self, tbl, ceiling, live, rest=(0, 0, 0)):
            pass
        def write_desc_rest(self, slot, seg):
            self.written.append((slot, seg, "rest"))
        def write_rest(self, slot, seg, resting):
            pass

    bus = _Bus()
    eng._strip_bus = bus
    eng.strip_recipes_enabled = True
    eng.current = "disco"
    eng._gen, eng._handoff_gen = 1, 1
    eng._reveal_last_claim = time.monotonic() - eng.BLEND_S - 1.0
    check("on, with a bus and a settled plain scene, it allows them", eng._desc_active())

    # REGRESSION (2026-09-09): the gate used to also demand `_gen == _handoff_gen`, on the
    # belief that a mismatch meant "a crossfade is in play". It means the opposite.
    # _handoff_gen is assigned in exactly one place -- the SOFT-HANDOFF branch of
    # _set_scene_locked, as `self._gen + 1` -- and starts at -1, so `==` is the crossfade
    # case and `!=` is every ordinary scene. Recipes were therefore refused whenever nothing
    # was crossfading, and stayed refused for good after any hard switch: the rig sat at
    # desc_segs 0 / desc_veto 'crossfade' indefinitely. The two checks that bracket it are
    # the real ones -- _outgoing_deadline for the two-writer window, _reveal_last_claim for
    # a slot still easing. This case is the one the old test never covered, because it set
    # _gen = _handoff_gen = 1 everywhere, which is the crossfade case.
    eng._gen, eng._handoff_gen = 7, -1
    check("a HARD switch (no soft handoff) still describes", eng._desc_active(),
          "_gen != _handoff_gen is the ORDINARY case, not a crossfade")
    eng._gen, eng._handoff_gen = 7, 8
    check("...and so does a generation mid-soft-handoff, absent a deadline",
          eng._desc_active(), "only _outgoing_deadline says a second writer is live")

    print("every main-process owner of a segment vetoes the whole frame")
    cases = [
        ("the 'off' scene bypasses the brightness window",
         lambda: setattr(eng, "current", "off")),
        # Pulse, not Sparkle or Fireworks: both of those are on the DESC_DARK_REST_SCENES
        # allow-list as of 2026-09-16 (their dark cells are described with DESC_MODE_REST
        # instead of being refused), so neither is an example of this rule any more. See
        # hil/test_sparkle_recipes.py and hil/test_fireworks_recipes.py.
        ("a DARK_REST scene substitutes a min-thumb floor for off cells",
         lambda: setattr(eng, "current", "pulse")),
        ("a bulb/device hold is spotlighting something",
         lambda: eng._highlight.add(0)),
        ("a hold is fading out",
         lambda: eng._highlight_fade.__setitem__(0, (time.monotonic(), (1, 1, 1), True))),
        ("a per-segment hold is spotlighting something",
         lambda: eng._highlight_segs.add((0, 1))),
        ("the rollout wave owns a strip",
         lambda: eng._strip_roll.__setitem__(0, object())),
        ("the scene-entry reveal gate is still pacing writes",
         lambda: setattr(eng, "_entry_gate", {"until": time.monotonic() + 5, "reveal": {}})),
        ("a crossfade has a second writer",
         lambda: setattr(eng, "_outgoing_deadline", time.monotonic() + 5)),
        ("a slot is still easing from the outgoing scene's colour",
         lambda: setattr(eng, "_reveal_last_claim", time.monotonic())),
    ]
    for label, arm in cases:
        # reset to the permissive state
        eng.current = "disco"
        eng._highlight = set()
        eng._highlight_fade = {}
        eng._highlight_segs = set()
        eng._strip_roll = {}
        eng._entry_gate = None
        eng._outgoing_deadline = 0.0
        eng._gen, eng._handoff_gen = 7, -1   # a hard switch: the ordinary case
        eng._reveal_last_claim = time.monotonic() - eng.BLEND_S - 1.0
        assert eng._desc_active(), "permissive baseline broken before: %s" % label
        arm()
        check(label, not eng._desc_active())

    # back to permissive
    eng.current = "disco"
    eng._highlight = set()
    eng._highlight_fade = {}
    eng._highlight_segs = set()
    eng._strip_roll = {}
    eng._entry_gate = None
    eng._outgoing_deadline = 0.0
    eng._gen, eng._handoff_gen = 7, -1
    eng._reveal_last_claim = time.monotonic() - eng.BLEND_S - 1.0

    print("no bus, no recipes")
    eng._strip_bus = None
    check("a rig with no workers never describes anything", not eng._desc_active())
    eng._strip_bus = bus

    print("turning the switch off scrubs what is already live")
    eng._desc_live = True
    before = bus.cleared
    eng.set_speed_controls(strip_recipes=False)
    check("the switch is off", eng.strip_recipes_enabled is False)
    check("live recipes were cleared, not just left to rot", bus.cleared > before,
          "otherwise the workers keep drawing stale envelopes under the repaint")
    check("_desc_live is reset", eng._desc_live is False)

    print("a scene switch cannot leave the last scene's envelopes behind")
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "stage_lighting.py")).read()
    head = src[src.index("def _set_scene_locked"):]
    head = head[:head.index("\n    def ", 10)]
    check("_set_scene_locked clears them", "_desc_clear_all()" in head)

    print("only a real strip segment can be described")
    eng.strip_recipes_enabled = True
    eng.light_map = ["10.0.0.1"]
    eng._slots = [(0, 0)]               # a flood slot: device 0, seg 0
    bus.slot_of = {"10.0.0.1": 0}
    check("a bulb slot is refused", not eng._desc_write(0, 1, 2, 3, time.time(), 1.0),
          "the recipe carries the STRIP brightness curve")
    eng._slots = [(0, 1)]               # now a strip segment
    eng._bulb_string_indices = {0}
    check("a bulb-string device is refused",
          not eng._desc_write(0, 1, 2, 3, time.time(), 1.0),
          "it uses the bulb curve, not the table the worker was given")
    eng._bulb_string_indices = set()
    check("a strip segment is accepted", eng._desc_write(0, 1, 2, 3, time.time(), 1.0))

    print("a superseded scene cannot leave a recipe behind")
    # A late COLOUR is overwritten by the next frame; a late RECIPE is evaluated forever. Seen
    # on the rig: 2 segments still carrying disco's envelope after the switch to pulse.
    eng._gen = 5
    eng._handoff_gen = 5
    eng._tls.gen = 4                     # this thread belongs to an abandoned generation
    bus.written = []
    check("a stale generation's recipe is rejected",
          not eng._desc_write(0, 1, 2, 3, time.time(), 1.0) and not bus.written)
    eng._tls.gen = 5
    check("the live generation's is accepted", eng._desc_write(0, 1, 2, 3, time.time(), 1.0))

    print("a recipe can be handed back one segment at a time")
    # Checkers needs this and Disco never did: its two groups TRADE roles every beat, so a
    # segment running the complement's decay envelope becomes a flat primary-colour cell on the
    # next swap. Nothing overwrites a recipe the way the next frame overwrites a colour, so
    # without a per-segment clear the worker keeps decaying that cell forever underneath the
    # flat colour written over it -- visible as "some checkers cells pulse and some don't".
    class _ClearBus(_Bus):
        def __init__(self):
            _Bus.__init__(self)
            self.cleared_segs = []
        def clear_desc(self, slot, seg):
            self.cleared_segs.append((slot, seg))

    cb = _ClearBus()
    cb.slot_of = {"10.0.0.1": 0}
    eng._strip_bus = cb
    eng.strip_recipes_enabled = True
    eng.light_map = ["10.0.0.1"]
    eng._slots = [(0, 1), (0, 2), (0, 0)]     # two strip segments, then a flood slot
    eng._bulb_string_indices = set()
    eng._tls.gen = eng._gen
    check("_desc_target agrees with _desc_write on what is describable",
          (eng._desc_target(0) is not None) and (eng._desc_target(2) is None)
          and eng._desc_write(0, 1, 2, 3, time.time(), 1.0)
          and not eng._desc_write(2, 1, 2, 3, time.time(), 1.0),
          "the steady state writes NOTHING, so it needs to know this without writing")
    eng._desc_state[("10.0.0.1", 1)] = "sentinel"
    eng._desc_clear(0)
    check("clearing one slot releases exactly that segment",
          cb.cleared_segs == [(0, 1)], "got %r" % (cb.cleared_segs,))
    check("...and forgets its cached state", ("10.0.0.1", 1) not in eng._desc_state,
          "a stale entry would keep showing the old envelope in /state")
    cb.cleared_segs = []
    eng._desc_clear(2)
    check("clearing a bulb slot is a no-op, not an error", cb.cleared_segs == [])
    eng._strip_bus = bus
    eng._slots = [(0, 1)]

    print("t0 crosses the boundary on the clock the worker actually reads")
    bus.written = []
    t_wall = time.time()
    eng._desc_write(0, 1, 2, 3, t_wall, 1.0)
    sent_t0 = bus.written[-1][3]
    check("wall-clock t0 is converted to monotonic",
          abs(sent_t0 - time.monotonic()) < 0.5 and abs(sent_t0 - t_wall) > 1000,
          "sent %.3f, wall was %.3f — a wall t0 would decode as an ancient envelope" % (
              sent_t0, t_wall))

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
