#!/usr/bin/env python3
"""Beat Light's envelope: enough steps to look smooth, and it always finishes what it starts.

Reported 2026-09-13, three symptoms with one root shape:

  * "Soft flash style on Two bars looks pretty choppy. Are we changing the number of steps based
    on the flash rate? We have like 8x the time to do updates when at Two bars compared to the
    Quarter Note." — correct. PULSE_DECAY_STEPS capped the step COUNT at 10 while
    PULSE_STEP_MIN_S floored the step SPACING, so a 0.25s fall ran at the full wire rate and a
    2.0s fall got the same ten steps 200ms apart.
  * "When confidence is lost on the beat, the beat light seems to immediately cut out... Lets
    make sure to only stop doing the pulse at the bottom of the pulse."
  * "Start the next kind of beat light after doing a complete cycle, so it doesnt glitch."

Nothing here needs lights, a desk, or the router. It DOES run real ramp threads with real
sleeps, so it takes a couple of seconds.

    python3 hil/test_beat_light_cycle.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Tap(object):
    beat_seconds = 0.5


class _Strips(object):
    pulse_blend = 1.0
    pulse_cap = 5.0
    pulse_tint = None

    def pulse_reassert(self, final=False):
        pass


class _Eng(object):
    """Enough SceneEngine to run the REAL ramp builders and record the blend sequence.

    Deliberately binds the real methods rather than reimplementing the ramp arithmetic — a copy
    would only prove this file agrees with itself (see the `tests-that-stub-the-method-with-the-bug`
    trap). Only the collaborators the ramps call out to are stubbed.
    """
    for _n in dir(sl.SceneEngine):
        if _n.startswith("PULSE_"):
            locals()[_n] = getattr(sl.SceneEngine, _n)
    del _n

    _fire_pulse_decay = sl.SceneEngine._fire_pulse_decay
    _fire_pulse_pre_rise = sl.SceneEngine._fire_pulse_pre_rise
    _fire_pulse_reverse_release = sl.SceneEngine._fire_pulse_reverse_release
    _fire_pulse_hard = sl.SceneEngine._fire_pulse_hard
    _pulse_rise_s = sl.SceneEngine._pulse_rise_s
    _pulse_cycle_begin = sl.SceneEngine._pulse_cycle_begin
    _beat_tint = lambda self: None      # no flash tint: these tests time the blend only
    _pulse_cycle_end = sl.SceneEngine._pulse_cycle_end

    def __init__(self, style="soft", depth=1.0):
        self.pulse_style = style
        self.pulse_enabled = True
        self.tap = _Tap()
        self.real = None
        self.strips = _Strips()
        self._pulse_gen = 0
        self._pulse_soft_rise_gen = 0
        self._pulse_soft_rise_bi = None
        self._pulse_flash_span_s = None
        self._depth = depth
        self.writes = []            # (monotonic, blend, force)
        self.calls = []             # (monotonic, blend, bulbs, strips, force) -- who it went to
        self.done = threading.Event()
        self._pulse_cycle_open = False
        self._pulse_cycle_t0 = 0.0
        self.stopped = 0
        self._pulse_reverse_build_gen = 0
        self._pulse_reverse_build_bi = None

    def _pulse_depth(self):
        return self._depth

    def _set_pulse_blend(self, blend, bulbs=True, strips=True, force=False):
        self.writes.append((time.monotonic(), blend, force))
        self.calls.append((time.monotonic(), blend, bulbs, strips, force))
        if force:
            self.done.set()

    def _set_pulse_cap(self, cap, bulbs=True, strips=True):
        pass

    def _clear_strip_pulse_queue(self):
        pass

    def _strip_pulse_now(self, blend=None, cap=None, force=False):
        pass

    def _pulse_stop_now(self):
        self.stopped += 1


def _run_decay(span_s, style="soft"):
    """Drive the real _fire_pulse_decay over `span_s` and wait for its forced final step."""
    e = _Eng(style)
    e._pulse_gen = 1
    e._fire_pulse_decay(1, sl.SceneEngine.PULSE_SOFT_DECAY_FRACTION,
                        sl.SceneEngine.PULSE_SOFT_DECAY_EXPONENT, span_s=span_s)
    e.done.wait(span_s + 2.0)
    return e


# ---------------------------------------------------------------------------------------------
# The second half of this file drives the REAL _beat_pulse_loop. The loop is `while True:` with a
# blanket `except Exception`, so it is driven the same way hil/test_map_quiet.py drives _auto_loop:
# time.sleep is replaced with something that counts passes and finally raises. _Stop derives from
# BaseException on purpose — an Exception would be swallowed by the loop's own handler and the
# harness would spin forever.
#
# _beat_index/_beat_frac are scripted rather than real. They are collaborators that answer "where
# are we on the grid", and scripting them is what makes a confidence drop at an exact beat
# reproducible; the decision logic under test — which beat arms, which beat fires — is the real
# loop's.


class _Stop(BaseException):
    pass


class _AudioTempo(object):
    def __init__(self):
        self.locked = True
        self.audible = True
        self.confidence = 0.95
        self.silent_for = 0.0
        self.no_signal = False
        self.snare_period = 1
        self.snare_anchor_t = 0.0

    def poll(self):
        pass


class _LoopEng(object):
    """Enough SceneEngine to run the REAL _beat_pulse_loop for a scripted number of passes."""
    for _n in dir(sl.SceneEngine):
        if _n.startswith(("PULSE_", "AUTO_")):
            locals()[_n] = getattr(sl.SceneEngine, _n)
    del _n
    PULSE_MUTE_SCENES = sl.SceneEngine.PULSE_MUTE_SCENES
    _hold_strobe = None             # no scene button held (SceneEngine._hold_strobe)

    _beat_pulse_loop = sl.SceneEngine._beat_pulse_loop
    _pulse_stride = sl.SceneEngine._pulse_stride
    _pulse_phase = sl.SceneEngine._pulse_phase
    _pulse_rise_s = sl.SceneEngine._pulse_rise_s
    _pulse_cycle_begin = sl.SceneEngine._pulse_cycle_begin
    _beat_tint = lambda self: None      # no flash tint: these tests time the blend only
    _pulse_cycle_end = sl.SceneEngine._pulse_cycle_end
    stop_pulse = sl.SceneEngine.stop_pulse

    def __init__(self, script, style="soft"):
        self.script = script            # [(beat_index, beat_fraction), ...] one entry per pass
        self.pass_i = 0
        self.pulse_style = style
        self.pulse_enabled = True
        self.pulse_rate = 1
        self.tempo_source = "audio"
        self.tap = _Tap()
        self.current = "disco"
        self.audio_tempo = _AudioTempo()
        self.phase_origin = 0.0
        self.beat_latency = 0.0
        self.real = None
        self.strips = _Strips()
        self.silence_fallback_enabled = False
        self._pulse_fallback_active = False
        self._pulse_fallback_scene = None
        self._mapping_active = False
        self._remap_active = False
        self._dim_resumed_t = 0.0
        self._manual_park_at = 0.0
        self._auto_silent_active = False
        self._auto_current_group = "SOLID"
        self._auto_first_decision = True
        self._auto_window_next_beat = 10 ** 9
        self._auto_window_conf_sum = 0.0
        self._auto_window_conf_n = 0
        self._pulse_style_req = None
        self._pulse_rate_req = None
        self._pulse_flash_on = False
        self._pulse_firing = False
        self._pulse_fire_seq = 0
        self._pulse_fire_off = 0.0
        self._pulse_gen = 0
        self._pulse_soft_rise_gen = 0
        self._pulse_soft_rise_bi = None
        self._pulse_reverse_build_gen = 0
        self._pulse_reverse_build_bi = None
        self._pulse_flash_span_s = None
        self._pulse_cycle_open = False
        self._pulse_cycle_t0 = 0.0
        # what the loop tried to do
        self.armed = []          # (bi, time_to_next) each _fire_pulse_pre_rise call
        self.fired = []          # bi passed to _fire_pulse_flash
        self.stopped = 0         # _pulse_stop_now calls
        self.dim_calls = []      # Auto Dim shares this loop; recorded, not refused

    def _beat_index(self, beat_s):
        return self.script[min(self.pass_i, len(self.script) - 1)][0]

    def _beat_frac(self, beat_s):
        return self.script[min(self.pass_i, len(self.script) - 1)][1]

    def _fire_pulse_pre_rise(self, bi, time_to_next):
        self.armed.append((bi, round(time_to_next, 4)))
        self._pulse_soft_rise_bi = bi
        self._pulse_cycle_begin()

    def _fire_pulse_flash(self, bi=None):
        self.fired.append(bi)

    def _fire_pulse_reverse_build(self, bi, t):
        pass

    def _fire_pulse_reverse_release(self, bi):
        pass

    def _pulse_stop_now(self):
        self.stopped += 1

    # Auto Dim shares this loop. With silence_fallback_enabled False it calls _disarm_dim() on
    # every tick (it used to be _exit_pulse_fallback(resumed=False)), so these record
    # rather than refuse — a stub that refuses a call production makes every tick just turns the
    # whole loop into one swallowed AssertionError, which is exactly what _errors below catches.
    def _enter_pulse_fallback(self, *a, **k):
        self.dim_calls.append("enter")

    def _exit_pulse_fallback(self, *a, **k):
        self.dim_calls.append("exit")

    def _disarm_dim(self):
        self.dim_calls.append("disarm")


def _run_loop(eng):
    """Run the real loop for exactly len(eng.script) passes.

    Returns (crash_log_lines, swallowed_errors). The second one matters more than it looks: the
    loop wraps every tick in a blanket `except Exception` and reports it through _diag_record's
    PULSE-ERR tag, NOT through _crash_log — so a gap in this harness's stubs shows up as a tick
    that silently did nothing at all, with every check below quietly passing for the wrong
    reason. That happened while writing this file. Both are captured; the errors are asserted on.
    """
    import time as _t
    real_sleep = _t.sleep
    logged, errors = [], []
    real_crash, real_diag = sl._crash_log, sl._diag_record

    def _diag(tag, msg, **kw):
        if tag == "PULSE-ERR":
            errors.append(msg)

    sl._crash_log = lambda line: logged.append(line)
    sl._diag_record = _diag

    def _counting_sleep(_s):
        eng.pass_i += 1
        if eng.pass_i >= len(eng.script):
            raise _Stop()

    _t.sleep = _counting_sleep
    try:
        try:
            sl.SceneEngine._beat_pulse_loop(eng)
        except _Stop:
            pass
    finally:
        _t.sleep = real_sleep
        sl._crash_log = real_crash
        sl._diag_record = real_diag
    return logged, errors


def main():
    STEP_MIN = sl.SceneEngine.PULSE_STEP_MIN_S
    FRAC = sl.SceneEngine.PULSE_SOFT_DECAY_FRACTION

    print("a long fall gets proportionally more steps, not the same ten spread thinner")
    quarter = _run_decay(0.25)       # Quarter Note at 120bpm: stride 1, span 0.5s
    twobars = _run_decay(4.00)       # Two Bars at 120bpm: stride 8, span 4.0s. The real value --
                                     # a 2.0s stand-in stopped clearing 4x once Soft was halved
    nq, nt = len(quarter.writes), len(twobars.writes)
    check("the short fall still runs", nq >= 4, "%d steps" % nq)
    check("the 16x-longer fall gets many more steps, not a fixed ceiling",
          nt > nq * 4, "%d steps vs %d — a count cap would have pinned both at 10" % (nt, nq))
    check("...and more than the old PULSE_DECAY_STEPS ceiling of 10", nt > 10, "%d" % nt)

    print("spacing is the only governor left, and it lands on the bulbs' rate cap")
    # The n >= 4 floor is older than any of this and is deliberately left alone: on a ramp too
    # short to hold four steps at PULSE_STEP_MIN_S it wins, and the steps come out TIGHTER than
    # the rate cap (some are then silently dropped by the bulb, which is the state of the world
    # before and after this change). Everything longer than that is governed by spacing alone.
    for label, e, span in (("quarter", quarter, 0.25), ("two bars", twobars, 4.00)):
        decay_s = max(sl.SceneEngine.PULSE_DECAY_MIN_S, span * FRAC)
        n = len(e.writes)
        want = max(4, min(sl.SceneEngine.PULSE_STEPS_MAX,
                          int(decay_s / STEP_MIN) + 1))
        check("%s: step count is exactly the spacing formula" % label, n == want,
              "%d steps, formula says %d" % (n, want))
        nominal = decay_s / (n - 1)
        if n > 4:
            check("%s: nominal step spacing >= PULSE_STEP_MIN_S" % label,
                  nominal >= STEP_MIN - 1e-9, "%.4fs over %d steps" % (nominal, n))
            check("%s: ...and no wider than it has to be" % label,
                  nominal <= STEP_MIN * 1.5, "%.4fs (floor %.3fs)" % (nominal, STEP_MIN))
        else:
            check("%s: too short for four steps at the cap, so the n>=4 floor wins" % label,
                  nominal < STEP_MIN, "%.4fs — pre-existing, unchanged by this fix" % nominal)

    print("the real ramps open the cycle and close it at the trough")
    # The loop harness further down stubs _fire_pulse_pre_rise, so without this nothing would
    # pin that the REAL one opens a cycle — a mutation run is what surfaced that gap.
    e = _Eng("soft")
    e._fire_pulse_pre_rise(4, 0.30)
    check("arming a real pre-rise opens the cycle", e._pulse_cycle_open is True)
    check("...and stamps the liveness clock", e._pulse_cycle_t0 > 0.0)
    e.done.wait(1.0)
    check("a real decay leaves the cycle closed at the trough",
          quarter._pulse_cycle_open is False and twobars._pulse_cycle_open is False)

    print("the ramp still starts at the peak and lands exactly on the scene colour")
    for label, e in (("quarter", quarter), ("two bars", twobars)):
        blends = [b for _, b, _ in e.writes]
        check("%s: first step is the full peak" % label, abs(blends[0] - 0.0) < 1e-9,
              "blend %.4f (0.0 = peak at depth 1.0)" % blends[0])
        check("%s: last step is exactly true colour" % label, blends[-1] == 1.0,
              "blend %r" % (blends[-1],))
        check("%s: and only that last step is forced onto the wire" % label,
              [f for _, _, f in e.writes] == [False] * (len(blends) - 1) + [True],
              "unforced mid-ramp is what keeps the 2026-08-17 wire overload shut")
        check("%s: the fall is monotonic" % label,
              all(b <= c + 1e-9 for b, c in zip(blends, blends[1:])))

    print("PULSE_STEPS_MAX is a length bound, not a smoothness knob")
    check("it is far past any real span", sl.SceneEngine.PULSE_STEPS_MAX * STEP_MIN > 20.0,
          "%d steps x %.3fs = %.1fs" % (sl.SceneEngine.PULSE_STEPS_MAX, STEP_MIN,
                                        sl.SceneEngine.PULSE_STEPS_MAX * STEP_MIN))
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "stage_lighting.py")).read()
    code = [ln for ln in src.splitlines() if not ln.strip().startswith("#")]
    check("no ramp builder caps the step count any more",
          not any("PULSE_DECAY_STEPS" in ln for ln in code),
          "the old ceiling is gone from the code")

    print("a committed cycle always gets its fall, even after the gate closes")
    # stride 4 at beat_s 0.5 -> a 2.0s flash gap, so Soft's rise window is 2.0 * 0.225 = 0.45s.
    # Pass 1 is too early to arm, pass 2 sits exactly on the window's leading edge, pass 3 is the
    # beat the rise was armed for.
    SCRIPT = [(1, 0.0), (3, 0.1), (4, 0.0)]

    e = _LoopEng(SCRIPT)
    logged, errors = _run_loop(e)
    check("the loop swallowed nothing — every tick really ran", errors == [],
          "a stub gap shows up here, not as a failing check below: %s" % (errors[:1],))
    check("exactly one rise is armed across the three passes, on the window's edge",
          e.armed == [(4, 0.45)],
          "armed %s — pass 1 is 1.5s out, outside the 0.45s window" % (e.armed,))
    check("pass 3 fires its fall", e.fired == [4], "fired %s" % (e.fired,))

    e = _LoopEng(SCRIPT)
    e.audio_tempo.confidence = 0.0          # the gate slams shut between the rise and the beat
    logged, errors = _run_loop(e)
    check("confidence lost mid-rise: the rise never armed, so nothing fires",
          e.armed == [] and e.fired == [], "armed %s fired %s" % (e.armed, e.fired))

    e = _LoopEng(SCRIPT)

    def _drop_after_arming(bi, time_to_next, _e=e):
        _e.armed.append((bi, round(time_to_next, 4)))
        _e._pulse_soft_rise_bi = bi
        _e._pulse_cycle_begin()
        _e.audio_tempo.confidence = 0.0     # _pulse_stride now returns 0 — the gate has closed
    e._fire_pulse_pre_rise = _drop_after_arming
    _run_loop(e)
    check("confidence lost AFTER the rise armed: the fall still runs", e.fired == [4],
          "fired %s — without this the peak is stranded until some later flash reclaims it"
          % (e.fired,))
    check("...and the loop knows it is no longer firing", e._pulse_firing is False)

    e = _LoopEng(SCRIPT)
    e._fire_pulse_pre_rise = lambda bi, t, _e=e: (_e.armed.append((bi, t)),
                                                  setattr(_e, "_pulse_soft_rise_bi", bi),
                                                  _e._pulse_cycle_begin(),
                                                  setattr(_e, "pulse_enabled", False))[0]
    _run_loop(e)
    check("Beat Light switched off mid-rise: the fall still runs to the trough",
          e.fired == [4], "fired %s" % (e.fired,))

    print("a rise is only joined at the leading edge of its window, never partway through")
    e = _LoopEng([(1, 0.0), (3, 0.6), (4, 0.0)])   # pass 2 sits 0.2s out, deep inside the 0.45s
    _run_loop(e)
    check("mid-window, so no rise is armed", e.armed == [],
          "armed %s — this is what stops a mid-gap switch-on giving Soft a 20ms rise"
          % (e.armed,))
    check("and with no rise behind it, the beat does not flash either", e.fired == [],
          "fired %s — a soft flash with no rise starts AT the peak, which is the snap-on the "
          "style exists to avoid. It waits for the next clean window." % (e.fired,))

    e = _LoopEng([(1, 0.0), (3, 0.6), (4, 0.0)], style="hard")
    _run_loop(e)
    check("hard has no pre-rise, so it is unaffected and still fires on its beat",
          e.fired == [None], "fired %s" % (e.fired,))

    print("switching Beat Light off waits for the bottom of the flash")
    e = _LoopEng(SCRIPT)
    e._pulse_cycle_open = True
    e.stop_pulse()
    check("mid-cycle: the flag drops but the trough restore is deferred",
          e.pulse_enabled is False and e.stopped == 0,
          "stopped=%d — the in-flight ramp's own final step does it" % e.stopped)
    e._pulse_cycle_end()
    check("...and lands the moment the cycle closes", e.stopped == 1, "stopped=%d" % e.stopped)

    e = _LoopEng(SCRIPT)
    e._pulse_cycle_open = False
    e.stop_pulse()
    check("with no cycle open it still stops immediately, as it always did",
          e.pulse_enabled is False and e.stopped == 1, "stopped=%d" % e.stopped)

    e = _LoopEng(SCRIPT)
    e._pulse_cycle_open = True
    e._pulse_cycle_end()
    check("closing a cycle while Beat Light is still ON stops nothing", e.stopped == 0)

    print("a cycle that never closes is rescued, so the switch can never wedge")
    # A script that never reaches a rise window, so nothing can legitimately re-open the cycle
    # after the watchdog closes it.
    STUCK = [(1, 0.0), (1, 0.0), (1, 0.0)]
    e = _LoopEng(STUCK)
    e._pulse_cycle_open = True
    e._pulse_flash_span_s = 2.0
    e._pulse_cycle_t0 = time.monotonic() - 100.0
    gen_before = e._pulse_gen
    logged, errors = _run_loop(e)
    check("the stuck flag is forced closed", e._pulse_cycle_open is False)
    check("the trough is restored", e.stopped >= 1, "stopped=%d" % e.stopped)
    check("any ramp still holding the old token is orphaned", e._pulse_gen > gen_before,
          "%d -> %d" % (gen_before, e._pulse_gen))
    check("and it says so in the crash log", any("BEAT-LIGHT" in ln for ln in logged),
          "%s" % (logged,))

    e = _LoopEng(STUCK)
    e._pulse_cycle_open = True
    e._pulse_flash_span_s = 2.0
    e._pulse_cycle_t0 = time.monotonic()          # healthy, just started
    _run_loop(e)
    check("a healthy in-flight cycle is left alone", e._pulse_cycle_open is True
          and e.stopped == 0, "stopped=%d" % e.stopped)

    print("reverse's release closes the cycle even though the next build has already opened one")
    # Reverse is the one style whose next cycle starts before the previous one ends: the release
    # early-fires PULSE_REVERSE_LEAD_S before its beat and the next build is armed AT that beat.
    # A gen-guarded close here would leave the flag stuck True for as long as reverse ran, and the
    # watchdog would be the only thing ever bringing it down.
    e = _Eng("reverse")
    e._pulse_gen = 5
    e._pulse_reverse_build_gen = 5
    e._pulse_reverse_build_bi = 9
    e._pulse_cycle_open = True
    e._fire_pulse_reverse_release(9)
    e._pulse_gen = 6                 # the next build lands while the release is still snapping back
    time.sleep(0.45)                 # past PULSE_HARD_HOLD_BULB_S, so the release thread is done
    check("the flag comes down anyway", e._pulse_cycle_open is False,
          "a gen guard here would wedge it True for the whole of a reverse set")

    print("a style or rate change waits for the bottom of the flash")
    e = _LoopEng(SCRIPT)
    e._pulse_cycle_open = True
    e._pulse_cycle_t0 = time.monotonic()
    e._pulse_style_req = "hard"
    e._pulse_rate_req = 4
    _run_loop(e)
    check("mid-cycle: neither lands", e.pulse_style == "soft" and e.pulse_rate == 1,
          "style=%s rate=%s" % (e.pulse_style, e.pulse_rate))
    check("...and both are still pending",
          e._pulse_style_req == "hard" and e._pulse_rate_req == 4)

    e = _LoopEng(STUCK)
    e._pulse_cycle_open = False
    e._pulse_style_req = "hard"
    e._pulse_rate_req = 4
    _run_loop(e)
    check("at the trough: both land", e.pulse_style == "hard" and e.pulse_rate == 4,
          "style=%s rate=%s" % (e.pulse_style, e.pulse_rate))
    check("...and the request slots are cleared",
          e._pulse_style_req is None and e._pulse_rate_req is None)

    src3 = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "stage_lighting.py")).read()
    for path, live, req in (("/pulse_style", "engine.pulse_style = ", "_pulse_style_req"),
                            ("/pulse_rate", "engine.pulse_rate = ", "_pulse_rate_req")):
        blk = src3[src3.index('elif self.path == "%s":' % path):]
        blk = blk[:blk.index('\n            elif self.path ==', 10)]
        check("%s records a request" % path, req in blk)
        check("%s never applies it itself" % path, live not in blk,
              "applying it here is the glitch — the loop commits it at the trough")

    st = src3[src3.index('"pulse_style": engine.'):]
    st = st[:st.index("pulse_rate_active") + 30]
    check("/state reports the REQUESTED style, so the UI button lights up at once",
          "_pulse_style_req" in st)
    check("/state reports the REQUESTED rate too", "_pulse_rate_req" in st)
    check("/state also says what is actually driving the lights",
          "pulse_style_active" in st and "pulse_rate_active" in st)

    print("hard: a held hit, then a quick slide off (2026-09-23), not a snap")
    # beat 0.5s -> fade over 0.125s (a quarter beat); strip hold 0.08s, bulb hold 0.2s.
    e = _Eng("hard")
    e._pulse_gen = 1
    e._pulse_cycle_open = True
    t0 = time.monotonic()
    e._fire_pulse_hard(1)
    time.sleep(0.2 + 0.25 + 0.25)
    peak = e.calls[0] if e.calls else None
    check("it opens on the full peak, forced to both", peak is not None and peak[1] == 0.0
          and peak[2] and peak[3] and peak[4], str(peak))
    for name, want_hold, pick in (("strips", 0.08, lambda c: c[3] and not c[2]),
                                  ("bulbs", 0.2, lambda c: c[2] and not c[3])):
        fade = [c for c in e.calls[1:] if pick(c)]
        bl = [round(c[1], 3) for c in fade]
        check("%s: slides through in-between levels" % name,
              len([b for b in bl if 0.0 < b < 1.0]) >= 2, str(bl))
        check("%s: only ever gets dimmer-to-normal, never jumps back" % name,
              bl == sorted(bl) and bl and bl[-1] == 1.0, str(bl))
        if name == "strips":   # force= only steers the strip queue; bulbs force via reassert
            check("%s: only the last step is forced" % name,
                  fade and fade[-1][4] and not any(c[4] for c in fade[:-1]))
        if fade:
            start, end = fade[0][0] - t0, fade[-1][0] - t0
            # The first write is one step INTO the slide: 0.125s / 3 steps (n=4) after the hold.
            check("%s: holds the peak ~%.2fs before sliding" % (name, want_hold),
                  abs(start - (want_hold + 0.0417)) < 0.02, "%.3fs" % start)
            check("%s: back to normal a quarter beat later" % name,
                  abs(end - (want_hold + 0.125)) < 0.04, "%.3fs" % end)
    check("the cycle closes at the bottom", e._pulse_cycle_open is False)

    e = _Eng("hard")
    e._pulse_gen = 1
    e._pulse_cycle_open = True
    e._fire_pulse_hard(1)
    time.sleep(0.15)                 # mid strip-slide
    e._pulse_gen = 2                 # the next beat lands
    n_at = len(e.calls)
    time.sleep(0.5)
    check("a newer beat stops the slide where it is", len(e.calls) == n_at,
          "%d writes after the newer beat claimed the token" % (len(e.calls) - n_at))
    check("...and leaves the cycle to the newer beat", e._pulse_cycle_open is True)

    print("reverse keeps its near-instant snap-off")
    check("its release hold is still 40ms, not Hard's new one",
          sl.SceneEngine.PULSE_REVERSE_RELEASE_HOLD_S == 0.04
          and sl.SceneEngine.PULSE_HARD_HOLD_S > 0.04)

    print("no ramp snaps the envelope to true colour part-way any more")
    src2 = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "stage_lighting.py")).read()
    body = src2[src2.index("    def _fire_pulse_hard"):src2.index("    def _pulse_stride")]
    check("the mid-ramp `if not self.pulse_enabled` bail is gone from every ramp",
          "if not self.pulse_enabled:" not in body,
          "that check WAS the snap — the ramps end at 1.0 by construction")

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
