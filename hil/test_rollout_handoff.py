#!/usr/bin/env python3
"""Every spatial rollout keeps the LAST scene playing underneath it.

Reported 2026-09-21: *"going from checkers to fireworks, checkers keeps flashing until fireworks
rolls onto it, but when going from fireworks to checkers, the comets of fireworks pause as soon
as the rollout starts ... I want to keep the last scene going for every one."*

The soft handoff (keep the outgoing scene's thread alive, arbitrate per slot, blend each slot
from its LIVE colour as the reveal front reaches it) already existed and was already doing this
for the reveal-gate scenes and for Fireworks. It was never extended to the scenes that run a
HAND-AUTHORED cascade instead of a gate -- Checkers, Split, and the six location scenes -- so
every switch into one of those took the `else: self._kill()` branch and the rollout wiped away a
frozen snapshot of the old scene's last frame.

What this file pins:

  · all eight authored-rollout scenes are handoff-eligible, with a bounded window
  · while Checkers rolls out, the outgoing generation keeps painting the slots the rollout has
    not reached -- bulbs AND strip segments -- and its colour keeps CHANGING there
  · it backs off a slot the instant the rollout claims it (no two-generation fight), which for
    strip segments only works because those scenes lost _set_slot's segment exemption
  · each entry closes the handoff window itself instead of running out the ceiling
  · a location entry's OFF-zone is claimed up front, so the outgoing scene stops fighting the
    rest-fade that _set_raw sends through the bulk path (which _set_slot never sees)

    python3 hil/test_rollout_handoff.py
"""
import inspect
import os
import sys
import threading
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import stage_lighting as sl                                        # noqa: E402
import _src                                                        # noqa: E402  (hub + parts text)
import test_split_sparkle_scope as harness                         # noqa: E402

FAILED = []

IN_GEN = 2
OUT_GEN = 1


def check(label, ok, detail=""):
    print("  %-4s %-64s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


# ---------------------------------------------------------------- fixture


class Recorder(object):
    """Every write that actually LANDS, tagged with the generation that made it.

    Recorded at the sinks BELOW _set_slot's arbitration (_set_light for a bulb,
    _strip_write_seg for a segment, the driver for the bulk _set_raw path), because the claim
    under test is about which writes survive arbitration, not which were attempted."""

    def __init__(self, eng):
        self.eng = eng
        self.rows = []            # (frame, gen, slot, (r, g, b))

    def add(self, slot, r, g, b):
        self.rows.append((self.eng._tls.stop.frames, getattr(self.eng._tls, 'gen', -1),
                          slot, (int(r), int(g), int(b))))

    def by_gen(self, gen, slots=None):
        return [x for x in self.rows if x[1] == gen and (slots is None or x[2] in slots)]


def engine(clock, frames, scene, deadline_s=30.0):
    """The split-sparkle fixture (4 bulbs + two real-sized strips) with the REAL _set_slot, a
    handoff in progress, and every landed write recorded."""
    eng, _ = harness.engine(clock, frames)
    del eng._set_slot                     # the harness stubs these out; we want the real ones
    del eng._set_slot_env
    eng.current = scene
    eng._gen = IN_GEN
    eng._handoff_gen = IN_GEN
    eng._outgoing_gen = OUT_GEN
    eng._outgoing_deadline = clock.t + deadline_s
    eng._outgoing_thread = object()       # _end_outgoing_window no-ops without one
    eng._outgoing_stop = types.SimpleNamespace(_set=False, set=lambda: None)
    eng._reveal_claimed = set()
    eng._reveal_claimed_at = {}
    eng._reveal_last_claim = 0.0
    eng._entry_gate = None
    eng._gate_strips_flag = False
    eng._tls.gen = IN_GEN
    eng.scene_speeds = {scene: 1}
    eng.staged_color = (255, 0, 0)
    eng.phase_origin = clock.t
    eng.beat_latency = 0.0
    eng._beat_edge = lambda *a, **k: None
    eng._comet_strip_indices = set(harness.SEG_COUNTS)
    eng._instant = False

    # strip-segment plumbing (_set_slot's seg != 0 tail)
    eng.real = types.SimpleNamespace(set_light=lambda *a, **k: None)
    eng._strip_raw_buf = {}
    eng._strip_roll = {}
    eng._highlight = set()
    eng._highlight_fade = {}
    eng._highlight_segs = set()
    eng.PAINT_FAST = False                # the write step below is a stand-in, so take the full path (test_paint_fast_parity.py: same result)
    eng._strip_seg_outgoing = set()
    eng._bus_outg_last = {}
    eng._bulb_string_indices = set()
    eng._last_frame_t = 0.0
    eng._bri_apply = lambda r, g, b, on=True, strip=False: (r, g, b, on, False)
    # bulk-path plumbing (_set_raw -> _dispatch_real)
    eng._disabled_row_indices = set()
    eng._disabled_sku_indices = set()
    eng._dev_delay = {}
    eng._bulb_delay_buf = {}
    eng._mapping_active = False
    eng.bri_min_bulb = 0.0
    eng.spot_lights = {}                  # _dispatch_real reads it (spotlights, 2026-10-17)

    rec = Recorder(eng)
    slot_of_dev = {d: s for s, (d, seg) in enumerate(eng._slots) if seg == 0}
    shown = [{"r": 0, "g": 0, "b": 0, "on": True} for _ in eng.light_map]

    def _set_light(dev, r, g, b, on=True, force=False, resting=False):
        # The sink for a flood slot. _slot_last_color reads the UI state for a flood, so this
        # doubles as the live blend source the incoming scene fades FROM.
        shown[dev] = {"r": int(r), "g": int(g), "b": int(b), "on": on}
        rec.add(slot_of_dev.get(dev, dev), r, g, b)

    def _strip_write_seg(ip, seg, r, g, b, on=True, resting=False):
        dev = eng.light_map.index(ip)
        rec.add(eng._dev_slot_list(dev)[seg - 1], r, g, b)

    def _bus_write_all(ip, col, n):
        # The sink for a WHOLE-strip fill (_strip_fill, which _set_raw uses for a strip in the
        # off-zone). Recorded too, or an outgoing fill that sails past arbitration would be
        # invisible to this file -- exactly the write the off-zone claim has to stop.
        dev = eng.light_map.index(ip)
        for s_ in eng._dev_slot_list(dev)[:n]:
            rec.add(s_, *col)

    eng._set_light = _set_light
    eng._strip_write_seg = _strip_write_seg
    eng._bus_write_all = _bus_write_all
    eng._strip_rest_buf = {}
    eng._strip_n = {eng.light_map[d]: n for d, n in harness.SEG_COUNTS.items()}
    eng.virtual = types.SimpleNamespace(
        _lights=[None] * len(eng.light_map),
        state=lambda: shown,
        set_light=lambda *a, **k: None)
    return eng, rec


class Interleave(harness.Stop):
    """One outgoing-generation frame between every two incoming frames.

    Single-threaded on purpose: flipping _tls.gen around the outgoing writes reproduces exactly
    what the two live threads do to _set_slot, without a real race to chase. The colour moves
    every frame, so "the old scene is still playing" is a measurable claim and not just "it
    wrote something once"."""

    def __init__(self, clock, frames, eng, write):
        harness.Stop.__init__(self, clock, frames)
        self.eng = eng
        self.write = write

    def wait(self, dt=None):
        self.eng._tls.gen = OUT_GEN
        try:
            self.write(self.frames)
        finally:
            self.eng._tls.gen = IN_GEN
        return harness.Stop.wait(self, dt)


def outgoing_slot_writer(eng):
    """An outgoing scene that paints every slot a blue that changes every frame."""
    def write(frame):
        v = 100 + (frame * 13) % 155
        for slot in range(len(eng._slots)):
            sl.SceneEngine._set_slot(eng, slot, 0, 0, v)
    return write


def run_checkers(frames=400):
    clock = harness.Clock()
    eng, rec = engine(clock, frames, 'checkers')
    eng.row_layout = 4
    sl.SceneEngine._build_slots(eng)
    eng._tls.stop = Interleave(clock, frames, eng, outgoing_slot_writer(eng))
    rows = sl.SceneEngine._rows_slots(eng)
    ga, gb = sl.SceneEngine._checker_groups(eng, rows, sl.SceneEngine.CHECKERS_BLOCKS)
    parity = {}
    for s in ga:
        parity[s] = 0
    for s in gb:
        parity[s] = 1
    ordered = list(range(len(eng.light_map)))
    real_time = sl.time
    sl.time = clock
    try:
        out = sl.SceneEngine._checkers_entry(eng, ordered, parity, 255, 0, 0, (0, 200, 200))
    finally:
        sl.time = real_time
    return eng, rec, out


def main():
    print("1. every authored rollout is handoff-eligible, on a real engine")
    eng = sl.SceneEngine(sl.VirtualDriver(8), None, sl.TapTempo())
    authored = set(eng.AUTHORED_REVEAL_SCENES)
    check("all the authored-rollout scenes are in the set",
          authored == {"checkers", "stage", "audience"},
          "%s" % sorted(authored))
    check("...derived from SCENE_ROLLOUT, not hand-listed",
          "SCENE_ROLLOUT.items()" in _src.stage_source().split(
              "AUTHORED_REVEAL_SCENES = ")[1].split("\n\n")[0],
          "a new location scene must be covered automatically")
    check("fireworks is still in there too", "fireworks" in eng.OWN_REVEAL_SCENES)
    check("a gate scene is NOT (it reads its deadline off the gate)",
          "disco" not in eng.OWN_REVEAL_SCENES and eng.SCENE_ENTRY.get("disco"))

    for name in ("checkers", "split", "stage"):
        eng.set_scene("sparkle", reason="test")
        time.sleep(0.2)
        prev_thread, prev_gen = eng._thread, eng._gen
        eng.set_scene(name, reason="test")
        left = eng._outgoing_deadline - time.monotonic()
        ceiling = eng.AUTHORED_HANDOFF_BEATS * eng.tap.beat_seconds
        check("%s keeps the outgoing thread alive" % name,
              eng._outgoing_thread is prev_thread and eng._outgoing_gen == prev_gen
              and prev_thread.is_alive())
        check("...with a bounded window", 0 < left <= ceiling + 0.3,
              "%.2fs of a %.2fs ceiling" % (left, ceiling))
        check("...and that generation may still paint",
              not sl.SceneEngine._stale_writer(eng, prev_gen))

    eng.set_scene("sparkle", reason="test")
    time.sleep(0.2)
    eng.set_scene("checkers", instant=True, reason="test")
    check("a hold/preview (instant) still hard-cuts",
          eng._outgoing_thread is None or not eng._outgoing_thread.is_alive())
    eng.set_scene("off", instant=True, reason="test")

    print("2. Checkers rolls out over a STILL-MOVING old scene")
    eng, rec, out = run_checkers()
    check("the entry ran to completion", out is not None, "returned beat index %s" % out)
    bulb_slots = {s for s, (d, seg) in enumerate(eng._slots) if seg == 0}
    seg_slots = {s for s, (d, seg) in enumerate(eng._slots) if seg != 0}
    check("the fixture mixes bulbs and strip segments",
          len(bulb_slots) >= 4 and len(seg_slots) >= 50,
          "%d bulbs, %d segments" % (len(bulb_slots), len(seg_slots)))

    first_in = {}
    for f, gen, slot, col in rec.rows:
        if gen == IN_GEN:
            first_in.setdefault(slot, f)
    check("the rollout reached every slot", len(first_in) == len(eng._slots),
          "%d of %d slots claimed" % (len(first_in), len(eng._slots)))

    # The old scene is still PLAYING, not frozen: before the rollout reaches a slot, the
    # outgoing generation keeps landing writes there and the colour keeps changing.
    def moving(slots):
        n = 0
        for s in slots:
            cut = first_in.get(s, 10 ** 9)
            cols = {c for f, g, sl_, c in rec.rows
                    if g == OUT_GEN and sl_ == s and f < cut}
            if len(cols) >= 3:
                n += 1
        return n
    late_bulbs = sorted(bulb_slots, key=lambda s: -first_in.get(s, 0))[:3]
    late_segs = sorted(seg_slots, key=lambda s: -first_in.get(s, 0))[:20]
    check("un-reached bulbs keep changing colour", moving(late_bulbs) == len(late_bulbs),
          "%d of %d" % (moving(late_bulbs), len(late_bulbs)))
    check("un-reached strip segments keep changing colour too",
          moving(late_segs) == len(late_segs),
          "%d of %d" % (moving(late_segs), len(late_segs)))

    print("3. ...and the two generations never fight over the same slot")
    fight_b, fight_s = [], []
    for f, gen, slot, col in rec.rows:
        if gen == OUT_GEN and f > first_in.get(slot, 10 ** 9):
            (fight_b if slot in bulb_slots else fight_s).append(slot)
    check("no outgoing write lands on a claimed BULB", not fight_b,
          "%d late writes over %d bulbs" % (len(fight_b), len(set(fight_b))))
    check("no outgoing write lands on a claimed SEGMENT", not fight_s,
          "%d late writes over %d segments" % (len(fight_s), len(set(fight_s))))
    ssrc = inspect.getsource(sl.SceneEngine._set_slot)
    check("because the segment exemption now spells OWN_REVEAL_SCENES",
          "self.current not in self.OWN_REVEAL_SCENES" in ssrc)
    check("...and every other scene's segments are still exempt",
          "if seg != 0 and not self._gate_strips_flag" in ssrc)

    print("4. each entry closes the handoff window itself")
    check("Checkers closed it when the board was full",
          eng._outgoing_deadline <= harness.Clock().monotonic() or eng._outgoing_deadline == 0.0,
          "deadline %.1f" % eng._outgoing_deadline)
    # Split is not in this list since 2026-10-07: its entry is the shared reveal gate, and set_scene sets the outgoing
    # deadline to that gate's own `until`, so the handoff window closes with the gate (parts/16 _set_scene_locked).
    for fn in (sl.SceneEngine._checkers_entry, sl.SceneEngine._location_entry):
        check("%s calls _end_outgoing_window" % fn.__name__,
              "_end_outgoing_window()" in inspect.getsource(fn))
    check("closing it never joins",
          ".join(" not in inspect.getsource(sl.SceneEngine._end_outgoing_window),
          "a join inside a render loop costs up to JOIN_COURTESY_S")

    print("5. a location entry claims its OFF-zone before the fade starts")
    clock = harness.Clock()
    eng, rec = engine(clock, 400, 'stage')
    zone = [0, 1]                                  # a bulb and a strip
    rest = [i for i in range(len(eng.light_map)) if i not in zone]
    rest_slots = {s for i in rest for s in sl.SceneEngine._cell_slots(eng, i)}

    def write_raw(frame):
        v = 100 + (frame * 13) % 155
        for i in range(len(eng.light_map)):
            sl.SceneEngine._set_raw(eng, i, 0, 0, v)
    eng._tls.stop = Interleave(clock, 400, eng, write_raw)
    eng._per_seg_cell_slot = {}
    eng.live_color = (255, 0, 0)
    real_time = sl.time
    sl.time = clock
    try:
        ok = sl.SceneEngine._location_entry(eng, zone, 255, 0, 0, 1.0)
    finally:
        sl.time = real_time
    check("the entry completed", ok is True)
    claimed_early = rest_slots <= eng._reveal_claimed
    check("every off-zone slot was claimed", claimed_early,
          "%d of %d" % (len(rest_slots & eng._reveal_claimed), len(rest_slots)))
    late = [s for f, gen, s, c in rec.rows if gen == OUT_GEN and s in rest_slots and f > 0]
    check("the outgoing scene stops fighting the rest-fade", not late,
          "%d outgoing writes into the off-zone" % len(late))
    zone_slots = {s for i in zone for s in sl.SceneEngine._cell_slots(eng, i)}
    first_in = {}
    for f, gen, s, c in rec.rows:
        if gen == IN_GEN:
            first_in.setdefault(s, f)
    kept = sum(1 for s in zone_slots
               if len({c for f, g, sl_, c in rec.rows
                       if g == OUT_GEN and sl_ == s and f < first_in.get(s, 10 ** 9)}) >= 2)
    check("...while un-revealed ZONE slots keep animating", kept >= 5,
          "%d of %d zone slots still moving before the cascade reached them"
          % (kept, len(zone_slots)))

    print()
    if FAILED:
        print("FAILED: %s" % ", ".join(FAILED))
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
