#!/usr/bin/env python3
"""While Map or Remap is open, the auto machinery keeps its hands off the stage.

Mapping blacks the stage out (`set_scene("off", reason="map-identify")`) and then identifies
each light with its own direct UDP sends, deliberately bypassing the normal write path. Anything
still painting scenes underneath is fighting the operator for the very bulb they are trying to
find.

Seen live 2026-09-13, straight out of /diag:

    pulse -> off (map-identify)      <- mapping blacks the stage out
    off armed for dim-exit           <- Auto Dim claims it as the operator's OWN off
    off -> split (dim-exit-resumed)  <- a drum hit "resumes the show"
    split -> pulse (dim-enter)       <- quiet again, parks on Pulse

...after which Pulse repainted the bulbs at ~10 packets/sec underneath the white identify flash,
which the operator saw as bulbs pulsing red and white.

`_mapping_active` already gated the stall watchdog, the health monitor and the strip re-arm
probe. The two auto loops were the gap. Both are closed here:

  * `_auto_loop` treats a Map like a manual hold — rolls its beat targets forward, fires nothing.
  * `_beat_pulse_loop` skips the whole dim enter/exit decision, so the mapper's `off` can never
    be armed as "the operator's own off" in the first place.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_map_quiet.py
"""
import os
import _src  # noqa: E402  (program text: hub + parts)
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Tap(object):
    beat_seconds = 0.5


class _Eng(object):
    """Enough SceneEngine to run the REAL _auto_loop body for one tick.

    The loop itself is `while True:` with a sleep, so it can't be called directly. We bind the
    real method and drive it on a thread that we let take exactly one pass — the alternative
    (reimplementing the tick here) would only prove this test agrees with itself, which is the
    trap `stub-must-honour-the-collaborators-contract` records."""
    MANUAL_HOLD_SCENES = sl.SceneEngine.MANUAL_HOLD_SCENES
    AUTO_WINDOW_BEATS = sl.SceneEngine.AUTO_WINDOW_BEATS
    AUTO_LENGTHS = sl.SceneEngine.AUTO_LENGTHS
    auto_length = "1"
    _auto_window_beats = sl.SceneEngine._auto_window_beats
    _mood_tick = sl.SceneEngine._mood_tick      # called every tick; a no-op unless the length is "mood"
    _mood = None
    _mood_pending = None
    _mood_resync = True
    _mood_seen = None
    _mood_sense = None
    mood_hears = "drums"
    SCENE_GROUPS = sl.SceneEngine.SCENE_GROUPS
    AUTO_CONF_DARK_MAX = sl.SceneEngine.AUTO_CONF_DARK_MAX
    AUTO_CONF_NORMAL_MAX = sl.SceneEngine.AUTO_CONF_NORMAL_MAX
    _beat_index = sl.SceneEngine._beat_index
    _auto_choose_group = sl.SceneEngine._auto_choose_group
    _favorite_pool = sl.SceneEngine._favorite_pool

    def __init__(self, scene="disco"):
        self.auto_on = True
        self.current = scene
        self.tap = _Tap()
        self.tempo_source = "audio"
        self.phase_origin = 0.0
        self.beat_latency = 0.1                 # _beat_index reads it; missing it raises
                                                # AttributeError, which _auto_loop's blanket
                                                # except swallows into a silent no-op tick
        self._pulse_fallback_active = False
        self._mapping_active = False
        self._remap_active = False
        self._auto_window_next_beat = -1        # a boundary is already due
        self._auto_window_conf_sum = 0.0
        self._auto_window_conf_n = 0
        self._auto_first_decision = True
        self._auto_current_group = None
        self._auto_scene_history = []
        self.favorite_scenes = set(sl.SceneEngine.AUTO_SCENES)
        self.audio_tempo = self
        self.locked = True
        self.confidence = 0.9
        self.requested = []                     # what the tick tried to do to the stage
        self.colors_picked = 0

    # collaborators the tick reaches for
    def request_scene(self, name, **kw):
        self.requested.append(name)

    def _auto_pick_color(self):
        self.colors_picked += 1

    def _auto_pick_scene(self, group):
        pool = self._favorite_pool(group)
        self.request_scene(pool[0], reason="auto")


def _one_tick(eng):
    """Run exactly one pass of the real _auto_loop body."""
    import threading
    import time as _t
    real_sleep = _t.sleep
    state = {"passes": 0}

    def _counting_sleep(_s):
        state["passes"] += 1
        raise _Stop()

    class _Stop(Exception):
        pass

    _t.sleep = _counting_sleep
    try:
        try:
            sl.SceneEngine._auto_loop(eng)
        except _Stop:
            pass
    finally:
        _t.sleep = real_sleep
    return state["passes"]


def main():
    print("_auto_loop fires nothing while a Map is open")

    e = _Eng()
    _one_tick(e)
    check("baseline: a due window boundary DOES pick a scene", len(e.requested) == 1,
          "requested %s" % (e.requested,))

    e = _Eng()
    e._mapping_active = True
    _one_tick(e)
    check("Map open -> no scene request", e.requested == [], "requested %s" % (e.requested,))
    check("Map open -> no colour change either", e.colors_picked == 0)
    check("Map open -> window target rolled forward, so no catch-up burst on close",
          e._auto_window_next_beat > 0, "next_beat=%s" % e._auto_window_next_beat)

    e = _Eng()
    e._remap_active = True
    _one_tick(e)
    check("Remap open -> no scene request", e.requested == [], "requested %s" % (e.requested,))

    e = _Eng()
    e._mapping_active = True
    _one_tick(e)
    e._mapping_active = False
    e._auto_window_next_beat = -1          # the boundary comes due again
    _one_tick(e)
    check("once Map closes, the cycler resumes", len(e.requested) == 1,
          "requested %s" % (e.requested,))

    print("the existing guards are untouched")
    e = _Eng(scene="off")                  # a manual hold
    _one_tick(e)
    check("a manual hold (Off) still stands it down", e.requested == [])
    e = _Eng()
    e._pulse_fallback_active = True        # Auto Dim parked
    _one_tick(e)
    check("an Auto Dim park still stands it down", e.requested == [])

    print("_beat_pulse_loop makes no dim decision while mapping — source check")
    # The loop is a long-lived thread with a lot of collaborators; the guard itself is what
    # matters and it is a single branch, so it is pinned at the source rather than by building
    # a second full harness for it. The mutation run covers that this assertion can fail.
    src = _src.stage_source()
    marker = "if self._mapping_active or self._remap_active:\n                pass\n            elif (self.silence_fallback_enabled"   # the chain opens with this since 2026-11-19 (wait-for-quiet)
    check("the dim enter/exit chain is skipped wholesale while mapping", marker in src,
          "guard must precede the silence_fallback_enabled chain as an if/elif, so the "
          "exit and restore branches are skipped too — not just the enter")

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
