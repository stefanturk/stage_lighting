#!/usr/bin/env python3
"""Two live-rig bugs from 2026-09-13: the mic-light scene freeze, and Auto Dim never waking.

1. **A mic light on a strip froze the whole scene.** `_set_slot`'s held / raw branches never
   bound `rrest`, so the `resting=rrest` argument on the next line raised UnboundLocalError.
   That killed the scene ANIMATION THREAD outright — every light held its last frame while Beat
   Light, the roll pump and the idle-reassert loop kept running, so only a scene change brought
   it back. It is the exact twin of a bug fixed in `_set_light` the same morning; the bulb path
   was fixed and the strip-segment path was missed, which is why bulbs were fine and strips were
   not. See [[tests-that-stub-the-method-with-the-bug]] — every check here drives the REAL
   method, because a reimplementation cannot reproduce an unbound local.

   The freeze was permanent because `_stall_check` watches `_last_frame_t`, and `_last_frame_t`
   is stamped by every write path including the loops that were still alive. So the recovery now
   lives in `_start`'s runner, which actually knows the thread died.

2. **Auto Dim could never wake the stage.** Two independent faults:
   · a hand-picked Pulse only armed when Auto SCENE was on, so with it off nothing ever went
     green and `_exit_pulse_fallback` returned at its first line forever;
   · on scene `all` the stale-flag backstop cleared a legitimately-armed state at the top of
     every 50Hz tick while the enter branch re-armed it at the bottom of the same tick. Measured
     live: `/state` read `silence_active: true` on every sample while `/diag` was 200 consecutive
     `dim-enter fired` lines spanning four seconds.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_scene_freeze_and_undim.py
"""
import os
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stage_lighting as sl                                        # noqa: E402
import test_beat_light_cycle as blc                                # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-64s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


# ──────────────────────────────────────────────────────────────────────────────
# 1. _set_slot on a held strip segment
# ──────────────────────────────────────────────────────────────────────────────

class _SlotEng(object):
    """Enough SceneEngine to run the REAL _set_slot down its strip-segment path.

    Device 0 is a 4-segment continuous strip; slots 0-3 are its segments (seg is 1-based, so
    seg 0 would be a flood and would delegate to _set_light instead)."""
    _set_slot = sl.SceneEngine._set_slot
    PAINT_FAST = False                    # the write step below is a stand-in, so take the full path (test_paint_fast_parity.py: same result)
    _bri_apply = sl.SceneEngine._bri_apply
    _dark_rest_rgb = sl.SceneEngine._dark_rest_rgb
    _rest_rgb = sl.SceneEngine._rest_rgb
    STRIP_BLACK_GAP_SCENES = sl.SceneEngine.STRIP_BLACK_GAP_SCENES
    _bri_new_v_table = sl.SceneEngine._bri_new_v_table
    _highlight_color = sl.SceneEngine._highlight_color
    _highlight_blend = sl.SceneEngine._highlight_blend
    _roll_seg_boosted = sl.SceneEngine._roll_seg_boosted
    _blend_s = sl.SceneEngine._blend_s
    _warm_white = sl.SceneEngine._warm_white
    for _n in ("BRI_REF_MIN", "STRIP_REF_MIN", "STRIP_MIN_GAIN", "DARK_REST_SCENES",
               "PULSE_HERO_SCENES", "DARK_REST_MIN", "HIGHLIGHT_BULB_WARM_WHITE",
               "COOL_WHITE_RGB", "HIGHLIGHT_FADE_S", "HL_ROLL_STEP_S", "BLEND_S",
               "CHASE_SPARKLE_BLEND_S", "LONG_BLEND_SCENES",
               # 2026-09-20: _set_slot's strip-segment exemption now asks whether the current
               # scene reveals itself (Fireworks' comet). A stub that does not carry it raises
               # AttributeError from inside the real code, so it belongs here.
               # 2026-09-21: the set grew to OWN_REVEAL_SCENES (the authored rollouts --
               # Checkers, Split, the location scenes -- reveal segments one at a time too).
               "SELF_REVEAL_SCENES", "OWN_REVEAL_SCENES"):
        locals()[_n] = getattr(sl.SceneEngine, _n)
    del _n

    def __init__(self, scene="disco"):
        self.current = scene
        self.live_color = (0, 68, 255)
        self.white_warmth = 1.0
        self.bri_min_strip, self.bri_max_strip = 0.0, 0.43
        self.bri_min_bulb, self.bri_max_bulb = 0.0, 0.87
        self._bri_tbl = {}
        self._breathe_cache = None
        self._color_wash = None        # no colour wash running
        self._tls = threading.local()
        self._tls.gen = 1
        self._gen = 1
        self._handoff_gen = -1
        self._outgoing_gen = -1
        self._outgoing_deadline = 0.0
        self._entry_gate = None
        self._gate_strips_flag = False
        self._reveal_claimed = set()
        self._reveal_claimed_at = {}
        self._slots = [(0, 1), (0, 2), (0, 3), (0, 4)]
        self._slot_seg_pos = {0: 0, 1: 1, 2: 2, 3: 3}
        self.light_map = ["10.0.0.1"]
        self.real = True
        self._strip_seg_outgoing = set()
        self._strip_raw_buf = {}
        self._strip_roll = {}
        self._highlight = set()
        self._highlight_segs = set()
        self._highlight_fade = {}
        self._strip_indices = {0}
        self._bulb_string_indices = set()
        self._last_frame_t = 0.0
        self.virtual = self
        self.written = []          # (seg, r, g, b, on, resting)

    # collaborators _set_slot calls
    def _stale_writer(self, gen):
        return False

    def _bus_outgoing(self, ip, seg, flag):
        pass

    def set_light(self, *a, **k):
        pass

    def _strip_write_seg(self, ip, seg, r, g, b, on, resting=False):
        self.written.append((seg, r, g, b, on, resting))


def _slot_case(label, setup):
    """Run the real _set_slot on slot 0 with `setup` applied, catching whatever it raises."""
    e = _SlotEng()
    setup(e)
    try:
        e._set_slot(0, 200, 40, 90, True, **getattr(setup, "kw", {}))
        return e, None
    except Exception as exc:                      # noqa: BLE001 — the bug WAS an exception
        return e, exc


def section_held_strip():
    print("a held strip segment reaches the wire instead of raising")

    def _roll(e):
        e._strip_roll[0] = [{'t0': time.monotonic(), 'rel': None, 'n': 4,
                             'step': e.HL_ROLL_STEP_S}]

    def _seg_hold(e):
        e._highlight_segs.add((0, 1))

    def _seg_fade(e):
        e._highlight_fade[(0, 1)] = {'mode': 'in', 't0': time.monotonic(), 'dur': 0.4}

    def _dev_hold(e):
        e._highlight.add(0)

    for label, setup in (("mid-rollout (what a mic light on a strip does)", _roll),
                         ("a per-segment hold", _seg_hold),
                         ("a per-segment fade", _seg_fade),
                         ("a whole-device hold", _dev_hold)):
        e, exc = _slot_case(label, setup)
        check("%s does not raise" % label, exc is None, repr(exc))
        check("...and it wrote the segment", len(e.written) == 1, str(e.written))
        if e.written:
            check("...marked NOT resting (it is the pixel being singled out)",
                  e.written[0][5] is False, str(e.written[0]))

    print("the raw (location rest floor) branch is bound too")
    e = _SlotEng()
    try:
        e._set_slot(0, 12, 12, 12, True, raw=True)
        exc = None
    except Exception as exc_:                     # noqa: BLE001
        exc = exc_
    check("raw=True does not raise", exc is None, repr(exc))
    check("...and writes the authored level exactly, not resting",
          e.written == [(1, 12, 12, 12, True, False)], str(e.written))

    print("the ordinary path still reports what _bri_apply says")
    e = _SlotEng("sparkle")
    e._set_slot(0, 0, 0, 0, False)
    check("a sparkle background segment is still marked resting",
          e.written and e.written[0][5] is True, str(e.written))


# ──────────────────────────────────────────────────────────────────────────────
# 2. a dead scene thread restarts itself
# ──────────────────────────────────────────────────────────────────────────────

class _StartEng(object):
    """Enough SceneEngine to run the REAL _start and see what a crashing scene body does."""
    _start = sl.SceneEngine._start

    def __init__(self):
        self._tls = threading.local()
        self._stop = None
        self._gen = 0
        self._thread = None
        self.current = "disco"
        self._last_frame_t = 0.0
        self.restarts = []

    def _kill(self):
        pass

    def set_scene(self, name, instant=False, reason="?"):
        time.sleep(0.05)          # a restart is not instant; the Health line must say how long
        self.restarts.append((name, reason))


def _run_start(eng, fn, bump_gen_after=False):
    """Start `fn` as a scene body and wait for the thread (and any restart thread) to settle."""
    logged, events = [], []
    real_crash, real_ev = sl._crash_log, sl._tm_event
    sl._crash_log = lambda line: logged.append(line)
    # Each event also records how many restarts had happened when it was emitted, so a test can
    # tell "after the restart" from "before it".
    sl._tm_event = lambda kind, msg, **kw: events.append((kind, msg, len(eng.restarts)))
    try:
        bumped = threading.Event()

        def body():
            bumped.wait(2.0)      # crash only once the newer scene is in, or the crash can win the race
            fn()
        eng._start(body if bump_gen_after else fn)
        if bump_gen_after:
            # A newer scene has claimed the stage while the old body was still unwinding.
            eng._gen += 1
            bumped.set()
        eng._thread.join(2.0)
        time.sleep(0.15)          # let any restart thread the runner spawned actually run
    finally:
        sl._crash_log = real_crash
        sl._tm_event = real_ev
    return logged, events


def section_scene_thread():
    print("a scene thread that dies is logged AND restarted")
    started = threading.Event()

    def _boom():
        started.set()
        raise RuntimeError("kaboom")

    e = _StartEng()
    logged, events = _run_start(e, _boom)
    check("the body actually ran", started.is_set())
    check("the crash is written to crash.log",
          any("SCENE-THREAD-DIED" in ln and "kaboom" in ln for ln in logged),
          str(logged)[:160])
    check("...with a traceback, not just the repr",
          any("Traceback" in ln for ln in logged))
    crash = [ev for ev in events if ev[0] == "SCENE-CRASH"]
    check("it lands on the session timeline too", len(crash) == 1, str(events))
    check("and the current scene is respawned",
          e.restarts == [("disco", "thread-crash-restart")], str(e.restarts))
    if crash:
        _, msg, n_restarts = crash[0]
        check("the Health line names the scene", msg.startswith("Disco scene crashed"), msg)
        m = re.search(r"back after (\d+\.\d)s", msg)
        check("...and says how long it was out", bool(m) and 0.04 <= float(m.group(1)) < 1.0, msg)
        check("...and is emitted only AFTER the restart", n_restarts == 1, str(crash[0]))

    print("a superseded generation must NOT respawn — someone else owns the stage now")
    e = _StartEng()
    logged, events = _run_start(e, _boom, bump_gen_after=True)
    check("the crash is still logged", any("SCENE-THREAD-DIED" in ln for ln in logged))
    check("but nothing is respawned", e.restarts == [], str(e.restarts))
    check("Health still says which scene crashed",
          any(ev[0] == "SCENE-CRASH" and "Disco scene crashed" in ev[1]
              and "back after" not in ev[1] for ev in events), str(events))

    print("'off' is static by design and is not respawned")
    e = _StartEng()
    e.current = "off"
    _run_start(e, _boom)
    check("no restart for off", e.restarts == [], str(e.restarts))

    print("a clean scene body is untouched")
    e = _StartEng()
    ran = []
    logged, _ = _run_start(e, lambda: ran.append(1))
    check("it runs", ran == [1])
    check("nothing logged", logged == [], str(logged))
    check("nothing restarted", e.restarts == [], str(e.restarts))


# ──────────────────────────────────────────────────────────────────────────────
# 3. Auto Dim: arming, and the 50Hz flap on 'all'
# ──────────────────────────────────────────────────────────────────────────────

class _DimEng(blc._LoopEng):
    """_LoopEng with the REAL Auto Dim entry/exit bound, so the flap is reproducible.

    The parent stubs both, which is right for the Beat Light checks it was written for and
    exactly wrong here — the bug lives in the interaction between the loop's backstop and
    _enter_pulse_fallback's own arming branches."""
    _enter_pulse_fallback = sl.SceneEngine._enter_pulse_fallback
    _exit_pulse_fallback = sl.SceneEngine._exit_pulse_fallback
    _disarm_dim = sl.SceneEngine._disarm_dim
    WAKE_SCENES = sl.SceneEngine.WAKE_SCENES

    def __init__(self, script, scene="all", quiet=True, auto_on=True, dim_on=True):
        blc._LoopEng.__init__(self, script)
        self.pulse_enabled = False          # Beat Light out of the way; this is the dim axis
        self.current = scene
        self.auto_on = auto_on
        self.silence_fallback_enabled = dim_on
        self._dim_wait_quiet = False
        self.audio_tempo = _CountingTempo()
        self.audio_tempo.silent_for = 999.0 if quiet else 0.0
        self.scene_requests = []

    def request_scene(self, name, reason="?", instant=False, visual_instant=None):
        self.scene_requests.append((name, reason))
        self.current = name

    def _auto_window_beats(self):           # Auto Scene's window length; a collaborator of _exit_pulse_fallback (Whole song, 2026-12-11)
        return 64

    def _auto_pick_color(self):
        pass

    def _favorite_pool(self, group):
        return ["disco", "ocean", "chase"]


class _CountingTempo(blc._AudioTempo):
    def __init__(self):
        blc._AudioTempo.__init__(self)
        self.resets = []

    def reset_on_silence(self, why):
        self.resets.append(why)


def _run_dim(eng):
    """Drive the real _beat_pulse_loop for len(script) passes, capturing EVERY diag kind.

    Counting diag lines is the point, not decoration: a state-only assertion passes today even
    while the flag is flapping fifty times a second, because /state only ever samples it between
    ticks. The flood and the reset count are what actually expose it."""
    import time as _t
    real_sleep, real_crash, real_diag = _t.sleep, sl._crash_log, sl._diag_record
    logged, diag = [], []
    # The debounces are wall-clock (AUDIO_DIM_ENTER_S 10s, EXIT_S sub-second) and this harness
    # burns forty ticks in well under a millisecond, so without collapsing them the decision
    # branches are simply never reached and every check below passes vacuously. Zeroing them
    # tests the DECISION, which is what these bugs are in; the debounce durations themselves are
    # tuned live and are not this file's business.
    real_enter, real_exit = sl.AUDIO_DIM_ENTER_S, sl.AUDIO_DIM_EXIT_S
    sl.AUDIO_DIM_ENTER_S = 0.0
    sl.AUDIO_DIM_EXIT_S = 0.0

    sl._crash_log = lambda line: logged.append(line)
    sl._diag_record = lambda tag, msg, **kw: diag.append((tag, msg))

    def _counting_sleep(_s):
        eng.pass_i += 1
        if eng.pass_i >= len(eng.script):
            raise blc._Stop()

    _t.sleep = _counting_sleep
    try:
        try:
            sl.SceneEngine._beat_pulse_loop(eng)
        except blc._Stop:
            pass
    finally:
        _t.sleep = real_sleep
        sl._crash_log = real_crash
        sl._diag_record = real_diag
        sl.AUDIO_DIM_ENTER_S, sl.AUDIO_DIM_EXIT_S = real_enter, real_exit
    errors = [m for t, m in diag if t == "PULSE-ERR"]
    return diag, errors


QUIET = [(1, 0.0)] * 40          # 40 ticks, nothing moving — the beat axis is idle here


def section_auto_dim():
    print("Auto Dim does not re-arm itself on every tick while parked on All")
    e = _DimEng(QUIET, scene="all")
    diag, errors = _run_dim(e)
    check("nothing was swallowed by the loop's own handler", errors == [], str(errors[:2]))
    check("it ends up armed", e._pulse_fallback_active is True)
    check("the tempo detector is reset ONCE, not once per tick",
          len(e.audio_tempo.resets) == 1,
          "%d resets over %d ticks" % (len(e.audio_tempo.resets), len(QUIET)))
    decides = [m for t, m in diag if t == "AUDIO-DIM-DECIDE"]
    check("...and the diag ring gets one decide line, not forty",
          len(decides) <= 1, "%d lines" % len(decides))
    check("All is never parked over", e.scene_requests == [], str(e.scene_requests))

    print("the backstop it sits next to still clears a genuinely stale flag")
    e = _DimEng(QUIET, scene="disco", quiet=False)
    e._pulse_fallback_active = True
    e._pulse_fallback_scene = None        # the 2026-08-24 signature: armed in place, but on disco
    _run_dim(e)
    check("armed-with-no-target on a scene that cannot arm in place is cleared",
          e._pulse_fallback_active is False)

    print("a hand-picked Pulse arms on Auto Dim alone, with Auto Scene off")
    e = _DimEng(QUIET, scene="dim", auto_on=False, dim_on=True)
    diag, errors = _run_dim(e)
    check("nothing was swallowed", errors == [], str(errors[:2]))
    check("it arms", e._pulse_fallback_active is True,
          "with Auto Scene off this used to return without arming, so it could never wake")
    check("nothing was parked over — it was already there", e.scene_requests == [],
          str(e.scene_requests))

    print("...but Auto Scene alone arms nothing (2026-10-16: the switch owns dim AND undim)")
    e = _DimEng(QUIET, scene="dim", auto_on=True, dim_on=False)
    _run_dim(e)
    check("Auto Scene on + Auto Dim off does not arm Pulse", e._pulse_fallback_active is False)
    check("...and does not even reset the tempo detector", e.audio_tempo.resets == [],
          str(e.audio_tempo.resets))

    print("with both switched off, nothing arms")
    e = _DimEng(QUIET, scene="dim", auto_on=False, dim_on=False)
    _run_dim(e)
    check("no arming", e._pulse_fallback_active is False)

    print("Off arms on Auto Dim itself")
    e = _DimEng(QUIET, scene="off", auto_on=False, dim_on=True)
    _run_dim(e)
    check("Off arms with Auto Scene off", e._pulse_fallback_active is True)
    e = _DimEng(QUIET, scene="off", auto_on=True, dim_on=False)
    _run_dim(e)
    check("...but not with Auto Dim off, however Auto Scene is set",
          e._pulse_fallback_active is False,
          "parking on Off is Auto Dim's own machinery")

    print("armed on a hand-picked Pulse, the room coming back lifts the stage out")
    e = _DimEng(QUIET, scene="dim", auto_on=False, dim_on=True)
    _run_dim(e)                              # quiet: arms
    e.audio_tempo.silent_for = 0.0           # the music comes back
    e.script = [(1, 0.0)] * 40
    e.pass_i = 0
    _run_dim(e)
    check("it leaves Pulse", e.current != "dim", e.current)
    check("...into a real scene, by the resumed route",
          any(r.startswith("dim-exit-resumed") for _, r in e.scene_requests),
          str(e.scene_requests))
    check("and it is no longer armed", e._pulse_fallback_active is False)

    # 2026-11-19: switching Auto Dim ON over Off/Dim while music plays must not light the show.
    print("Auto Dim switched on over Off waits for a quiet spell before it will wake")
    e = _DimEng([(1, 0.0)] * 40, scene="off", auto_on=False, dim_on=True)
    e._dim_wait_quiet = True                 # what POST /silence_fallback sets
    e.audio_tempo.silent_for = 0.0           # loud the whole time
    _run_dim(e)
    check("loud music does not start a scene", e.scene_requests == [], str(e.scene_requests))
    check("still on Off", e.current == "off", e.current)
    e = _DimEng(QUIET, scene="off", auto_on=False, dim_on=True)
    e._dim_wait_quiet = True
    _run_dim(e)                              # a quiet spell is heard
    check("a quiet spell clears the wait", e._dim_wait_quiet is False)
    e.audio_tempo.silent_for = 0.0           # then the music comes back
    e.script = [(1, 0.0)] * 40
    e.pass_i = 0
    _run_dim(e)
    check("and now the music wakes it", e.current != "off", e.current)

    # 2026-10-24: "if off, it shouldnt do ANYTHING auto".
    print("switching Auto Dim OFF while parked leaves the stage dim")
    e = _DimEng([(1, 0.0)] * 40, scene="dim", quiet=False, dim_on=False)
    e._pulse_fallback_active = True
    e._pulse_fallback_scene = "disco"     # parked over disco by Auto Dim
    _run_dim(e)
    check("no scene change at all", e.scene_requests == [], str(e.scene_requests))
    check("still on Dim", e.current == "dim", e.current)
    check("and disarmed, so the ring shows off", e._pulse_fallback_active is False)

    print("on Dim, Auto Dim switched on while the band is ALREADY playing: it wakes")
    e = _DimEng([(1, 0.0)] * 40, scene="dim", quiet=False, dim_on=True)
    _run_dim(e)                           # never quiet, not armed beforehand
    check("it leaves Dim by the resumed route",
          any(r.startswith("dim-exit-resumed") for _, r in e.scene_requests),
          str(e.scene_requests))

    print("...same on Off")
    e = _DimEng([(1, 0.0)] * 40, scene="off", quiet=False, dim_on=True)
    _run_dim(e)
    check("Off wakes too", e.current != "off", str(e.scene_requests))

    print("a hand-pressed Dim with the band playing waits out the 10s hold, then wakes")
    e = _DimEng([(1, 0.0)] * 40, scene="dim", quiet=False, dim_on=True)
    e._manual_park_at = time.time() + 1000      # hold running for the whole first run
    _run_dim(e)
    check("still dim while held", e.scene_requests == [], str(e.scene_requests))
    e._manual_park_at = 0.0                     # the 10s are up
    e.script = [(1, 0.0)] * 40
    e.pass_i = 0
    _run_dim(e)
    check("wakes once the hold ends, because there is sound",
          any(r.startswith("dim-exit-resumed") for _, r in e.scene_requests),
          str(e.scene_requests))

    print("...but in a silent room it stays dim after the hold")
    e = _DimEng(QUIET, scene="dim", quiet=True, dim_on=True)
    _run_dim(e)
    check("no wake in silence", e.scene_requests == [], str(e.scene_requests))
    check("armed, ready for the music", e._pulse_fallback_active is True)

    print("with Auto Dim off, Dim stays Dim however loud it gets")
    e = _DimEng([(1, 0.0)] * 40, scene="dim", quiet=False, dim_on=False)
    _run_dim(e)
    check("no wake", e.scene_requests == [], str(e.scene_requests))


# ──────────────────────────────────────────────────────────────────────────────
# 4. the diag ring cannot be erased by a runaway logger
# ──────────────────────────────────────────────────────────────────────────────

def section_diag_flood():
    print("one runaway caller cannot erase the diag ring")
    before = len(sl._DIAG_RING)
    sl._DIAG_RATE.pop("FLOODTEST", None)
    for i in range(500):
        sl._diag_record("FLOODTEST", "line %d" % i, to_disk=False)
    added = len(sl._DIAG_RING) - before
    check("500 lines in one second are capped at DIAG_FLOOD_MAX",
          added <= sl.DIAG_FLOOD_MAX, "%d written of 500" % added)
    check("...and DIAG_FLOOD_MAX is well above any healthy rate",
          sl.DIAG_FLOOD_MAX >= 10, str(sl.DIAG_FLOOD_MAX))

    print("the suppressed count is reported, so a flood is visible rather than silent")
    sl._DIAG_RATE["FLOODTEST"] = (time.time() - 2.0, sl.DIAG_FLOOD_MAX, 417)
    sl._diag_record("FLOODTEST", "after the storm", to_disk=False)
    last = sl._DIAG_RING[-1]["text"]
    check("the next line carries the count", "417" in last and "suppressed" in last, last)

    print("an ordinary caller is untouched")
    sl._DIAG_RATE.pop("QUIETTEST", None)
    before = len(sl._DIAG_RING)
    for i in range(sl.DIAG_FLOOD_MAX):
        sl._diag_record("QUIETTEST", "line %d" % i, to_disk=False)
    check("every line under the cap is kept",
          len(sl._DIAG_RING) - before == sl.DIAG_FLOOD_MAX,
          "%d" % (len(sl._DIAG_RING) - before))
    check("kinds are counted separately, not pooled",
          sl._DIAG_RATE["QUIETTEST"][1] == sl.DIAG_FLOOD_MAX)


def main():
    section_held_strip()
    section_scene_thread()
    section_auto_dim()
    section_diag_flood()
    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
