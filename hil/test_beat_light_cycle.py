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
    _pulse_rise_s = sl.SceneEngine._pulse_rise_s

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
        self.done = threading.Event()

    def _pulse_depth(self):
        return self._depth

    def _set_pulse_blend(self, blend, bulbs=True, strips=True, force=False):
        self.writes.append((time.monotonic(), blend, force))
        if force:
            self.done.set()

    def _set_pulse_cap(self, cap, bulbs=True, strips=True):
        pass

    def _clear_strip_pulse_queue(self):
        pass

    def _strip_pulse_now(self, blend=None, cap=None, force=False):
        pass


def _run_decay(span_s, style="soft"):
    """Drive the real _fire_pulse_decay over `span_s` and wait for its forced final step."""
    e = _Eng(style)
    e._pulse_gen = 1
    e._fire_pulse_decay(1, sl.SceneEngine.PULSE_SOFT_DECAY_FRACTION,
                        sl.SceneEngine.PULSE_SOFT_DECAY_EXPONENT, span_s=span_s)
    e.done.wait(span_s + 2.0)
    return e


def main():
    STEP_MIN = sl.SceneEngine.PULSE_STEP_MIN_S
    FRAC = sl.SceneEngine.PULSE_SOFT_DECAY_FRACTION

    print("a long fall gets proportionally more steps, not the same ten spread thinner")
    quarter = _run_decay(0.25)       # Quarter Note at 120bpm: stride 1, span 0.5s
    twobars = _run_decay(2.00)       # Two Bars at 120bpm would be 4.0s; 2.0s keeps the test short
    nq, nt = len(quarter.writes), len(twobars.writes)
    check("the short fall still runs", nq >= 4, "%d steps" % nq)
    check("the 8x-longer fall gets many more steps, not a fixed ceiling",
          nt > nq * 4, "%d steps vs %d — a count cap would have pinned both at 10" % (nt, nq))
    check("...and more than the old PULSE_DECAY_STEPS ceiling of 10", nt > 10, "%d" % nt)

    print("spacing is the only governor left, and it lands on the bulbs' rate cap")
    # The n >= 4 floor is older than any of this and is deliberately left alone: on a ramp too
    # short to hold four steps at PULSE_STEP_MIN_S it wins, and the steps come out TIGHTER than
    # the rate cap (some are then silently dropped by the bulb, which is the state of the world
    # before and after this change). Everything longer than that is governed by spacing alone.
    for label, e, span in (("quarter", quarter, 0.25), ("two bars", twobars, 2.00)):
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

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
