#!/usr/bin/env python3
"""Split's sparkles belong to the STRIP SEGMENTS, and they fade in and out.

Two 2026-09-21 reports, one file:

  · "Split also 'sparkles the bulbs' and I dont want it to do this. I think the bulbs
     brightness used to very slowly fade off as the 'split' passed it."
  · "The sparkles in split (both white side and color side) need to be slowed down (and
     fading on and off, not as harsh too)."

The bulb fade was never deleted -- the comet trail on the primary side and the
SPLIT_SEC_FLOOR->SPLIT_SEC_VALUE revert ramp on the pale side are both still there. The
sparkle was simply painting over them, because _spark_pool's eligibility sets were built from
`all_lights`, which is every render slot on the stage. So what this file pins is a SCOPE
claim, not a new effect: no bulb slot is ever handed a sparkle colour, while strip segments
still are.

This drives the REAL _split_loop against a real _build_slots table, with a fake clock so a
whole ping-pong cycle can be walked in milliseconds, and records every _set_slot /
_set_slot_env the loop makes. Lever B is off (self._desc_active() -> False) on purpose: with
recipes on, a described segment is drawn by the worker and never reaches _set_slot at all,
so the recording would be blind to exactly the slots this file is about.

    python3 hil/test_split_sparkle_scope.py
"""
import os
import sys
import threading
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


# Four bulbs and two strips, so both kinds of slot are on the same track and a claim about
# one is not vacuous. 12 and 42 are the real segment counts on the rig.
SEG_COUNTS = {1: 12, 4: 42}
LIGHT_MAP = ['a', 'b', 'c', 'd', 'e', 'f']


class Clock(object):
    """A fake time module. The loop reads time.time() every frame and derives the wipe's
    position from the gap, so a real clock would mean sleeping for the real duration of a
    ping-pong cycle. Advanced only by stop.wait(), i.e. once per rendered frame."""

    def __init__(self):
        self.t = 10000.0

    def time(self):
        return self.t

    def monotonic(self):
        return self.t

    def sleep(self, dt):
        self.t += dt


class Stop(object):
    """Stands in for the thread-local stop Event. Every wait() is one frame: it advances the
    fake clock and counts down, so the loop runs a fixed number of frames and then ends."""

    def __init__(self, clock, frames):
        self.clock = clock
        self.left = frames
        self.frames = 0

    def is_set(self):
        return self.left <= 0

    def set(self):
        self.left = 0

    def wait(self, dt=None):
        self.left -= 1
        self.frames += 1
        if dt:
            self.clock.t += dt
        return self.is_set()


def engine(clock, frames, frame_dt=1.0 / 40.0):
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng.light_map = list(LIGHT_MAP)
    eng.row_layout = 2
    eng.grid_cols = 3
    eng.row_variant = 'audience'
    eng.virtual = types.SimpleNamespace(_lights=[None] * len(LIGHT_MAP))
    eng._strip_indices = set(SEG_COUNTS)
    eng._seg_counts = dict(SEG_COUNTS)
    eng._strip_dir = {i: 1 for i in SEG_COUNTS}
    eng._seg_placements = {}
    eng._per_segment_skus = set()
    eng._strip_buf = {}
    eng._strip_bus = None
    eng.real = False
    eng._strip_lock = threading.RLock()
    eng._map_gen = 0
    sl.SceneEngine._build_slots(eng)

    eng.current = 'split'
    eng._outgoing_gen = -1
    eng._outgoing_deadline = 0.0
    # No handoff in this fixture, but the scene loops call _end_outgoing_window() when their
    # rollout finishes -- a stub has to answer for the collaborator it stands in for.
    eng._outgoing_thread = None
    eng._outgoing_stop = None
    eng._outgoing_live_color = (255, 0, 0)
    eng._outgoing_drift = 0.0
    eng._gen = 1
    eng._reveal_claimed = set()
    eng.live_color = (255, 0, 0)
    eng.drift_amount = 0.5
    eng.scene_speeds = {'split': 1}
    eng._instant = True          # skip the entry rollout's real-time scheduling
    eng._prev_live = None
    eng._color_changed_at = None
    eng._color_dirty = False        # a pending colour press (none here)
    eng._color_wash = None          # a running colour wash (_start_color_wash)
    eng._rollout_until = 0.0        # the drift pause it would set
    eng._desc_live = False
    eng._desc_restates = 0
    eng._tls = types.SimpleNamespace(stop=Stop(clock, frames), gen=1)

    painted = []                 # (frame, slot, r, g, b)
    eng._set_slot = lambda slot, r, g, b, on=True: painted.append(
        (eng._tls.stop.frames, slot, r, g, b))

    def _set_slot_env(slot, r, g, b, frac, on=True, peak=1.0):
        m = max(r, g, b)
        if m > 0:
            f = max(0.0, min(1.0, frac))
            v = sl.SceneEngine.BRI_REF_MIN + (peak - sl.SceneEngine.BRI_REF_MIN) * f
            s = (v * 255.0) / m
            r, g, b = int(r * s), int(g * s), int(b * s)
        painted.append((eng._tls.stop.frames, slot, r, g, b))

    eng._set_slot_env = _set_slot_env
    eng._is_current = lambda: True
    eng._desc_active = lambda: False
    eng._frame_wait_dt = lambda *a, **k: frame_dt
    eng.tap = types.SimpleNamespace(beat_seconds=0.5)
    return eng, painted


def run(frames=900):
    clock = Clock()
    eng, painted = engine(clock, frames)
    real_time = sl.time
    sl.time = clock
    try:
        sl.SceneEngine._split_loop(eng, 255, 0, 0)
    finally:
        sl.time = real_time
    return eng, painted


def main():
    eng, painted = run()

    bulb_slots = {s for s, (d, _seg) in enumerate(eng._slots) if d not in SEG_COUNTS}
    strip_slots = {s for s, (d, _seg) in enumerate(eng._slots) if d in SEG_COUNTS}

    print("the fixture really does mix bulbs and strips (guards every check below)")
    check("bulb slots exist", len(bulb_slots) >= 4, "%d bulb slots" % len(bulb_slots))
    check("strip slots exist", len(strip_slots) >= 50, "%d strip slots" % len(strip_slots))
    check("the loop actually rendered frames", len(painted) > 5000,
          "%d paints" % len(painted))

    # What a sparkle looks like, and why brightness alone cannot identify one: the comet
    # trail is at FULL value for the slot the front has just passed, so "max == 255" catches
    # the ordinary wipe too. The two sparkles are identified by HUE instead, against a pure
    # red primary (255, 0, 0):
    #   · white side  -> r == g == b at full, which nothing else in the scene ever paints
    #   · pale side   -> the FULL-saturation complement (cyan), while the ordinary pale
    #                    secondary is that same hue faded toward white and capped at
    #                    SPLIT_SEC_VALUE (0.40), i.e. max ~102 and nowhere near full.
    def is_spark(r, g, b):
        if r >= 250 and g >= 250 and b >= 250:
            return True                      # white sparkle on the coloured side
        return max(r, g, b) >= 250 and (g > r * 1.2 or b > r * 1.2)

    spark_bulbs = sorted({s for _f, s, r, g, b in painted
                          if s in bulb_slots and is_spark(r, g, b)})
    spark_strips = sorted({s for _f, s, r, g, b in painted
                           if s in strip_slots and is_spark(r, g, b)})

    print("sparkles are strip-only")
    check("no bulb is ever painted a sparkle", not spark_bulbs,
          "bulb slots sparkled: %s" % (spark_bulbs[:8] or "none"))
    check("strip segments still sparkle", len(spark_strips) > 5,
          "%d strip slots sparkled" % len(spark_strips))

    print("a sparkle fades in and out instead of snapping")
    # A white sparkle is a MIX of white over the comet trail's pure red, so a fading one paints
    # colours in between: max at full but min well above the trail's zero and well below white.
    # A hard on/off sparkle can only ever produce the two endpoints, never these. The floor is
    # 600 rather than a handful: the anti-aliased wipe EDGE also lands between two colours, and
    # measured ~170 such paints over this run with the envelope mutated flat.
    inter = [1 for _f, s, r, g, b in painted
             if s in strip_slots and max(r, g, b) >= 200
             and 0.08 < min(r, g, b) / float(max(1, max(r, g, b))) < 0.92]
    check("sparkles are painted at partial strength, not just on/off", len(inter) >= 600,
          "%d partially-mixed paints" % len(inter))

    print("and it lasts several times longer than a Sparkle-scene sparkle")
    # Longest continuous stretch a strip slot spends lit by a white sparkle, in seconds of the
    # fake clock. The bare Sparkle on-span at this speed is SPARKLE_ON_BEATS[1] * beat_seconds
    # = 1.0s, jittered up to 1.3s; Split now multiplies that by SPLIT_SPARK_ON_MULT.
    per_slot = {}
    for f, s, r, g, b in painted:
        if s in strip_slots:
            per_slot.setdefault(s, {})[f] = (r, g, b)
    runs = []
    for s, frames in per_slot.items():
        cur = 0
        for f in sorted(frames):
            r, g, b = frames[f]
            m = max(r, g, b)
            if m >= 200 and min(r, g, b) / float(max(1, m)) > 0.02:
                cur += 1
            else:
                if cur:
                    runs.append(cur)
                cur = 0
        if cur:
            runs.append(cur)
    runs.sort(reverse=True)
    longest = [n / 40.0 for n in runs[:5]]        # 40 recorded frames per fake second
    bare = sl.SceneEngine.SPARKLE_ON_BEATS[1] * 0.5 * 1.3    # Sparkle's own span, jitter and all
    check("the five longest sparkles all outlast a jittered Sparkle span",
          len(longest) == 5 and min(longest) > bare,
          "longest %s s, Sparkle's own ceiling %.2f s"
          % (["%.2f" % x for x in longest], bare))

    print("the bulbs still get the slow fade the sparkle used to cover")
    # Every bulb must be seen at several DIFFERENT brightnesses -- that is the comet decay and
    # the revert ramp. A bulb that only ever showed two levels would be snapping, not fading.
    worst = None
    for s in sorted(bulb_slots):
        levels = {max(r, g, b) for _f, sl_i, r, g, b in painted if sl_i == s}
        if worst is None or len(levels) < worst[1]:
            worst = (s, len(levels))
    check("every bulb passes through many brightness levels", worst and worst[1] >= 8,
          "dimmest-varied bulb slot %s had %d distinct levels" % worst)

    print()
    if FAILED:
        print("FAILED: %s" % ", ".join(FAILED))
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
