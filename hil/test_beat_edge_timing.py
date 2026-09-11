#!/usr/bin/env python3
"""A beat-locked scene must find its beat edge on the GRID, not on its own frame boundary.

Beat Light polls the beat grid on a fixed 50Hz tick and lands ~11ms past each boundary
(measured on the rig: /state beat_light_off_ms). Every beat-locked SCENE polled the identical grid
once per RENDERED frame -- and the render loop runs at 7-10Hz on the router under Checkers and
Strobe (measured 2026-09-09), so a scene's edge landed 70-140ms late and by a different amount
each frame. Two consequences, both reported by the user before this was measured:

  * Checkers swaps on the beat and Beat Light flashes on the beat, and the two are visibly
    apart -- because one is 11ms late and the other ~71ms.
  * Strobe at speed 3 is a 135ms square wave sampled every ~97ms, so its ON and OFF halves come
    out different lengths. That is the "hiccup every second or so".

What this file pins is the fix: _frame_wait_dt(beat_s) may never hand back a sleep that carries
PAST the next grid boundary, at any frame rate, and must be bit-for-bit unchanged when called
the old way.

    python3 hil/test_beat_edge_timing.py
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
        print("  %-3s %-62s %s" % ("ok" if ok else "FAIL", name, detail))

    eng = sl.SceneEngine(sl.VirtualDriver(4), None, sl.TapTempo())

    print("the switch is on by default -- a late edge is a defect, not a look")
    check("beat_edge_snap defaults on", eng.beat_edge_snap is True)

    def fresh(fps):
        """A scene thread arriving at its pacing call exactly on time, at the given rate.

        Set next_tick directly rather than seeding with a real _frame_wait_dt() call: the
        deadline is meant to advance once per frame, so two back-to-back calls with no sleep
        between them legitimately hand back two periods. That is correct behaviour, not the
        state we want to measure from."""
        eng.target_fps = fps
        period = eng._frame_dt()
        eng._tls.next_tick = time.monotonic()
        eng._tls.body_t0 = None
        eng._tls.body_slept = 0.0
        return period

    def to_edge(beat_s):
        elapsed = time.time() - (eng.phase_origin - eng.beat_latency)
        return beat_s - (elapsed % beat_s)

    print("passing no beat period leaves the old pacing untouched")
    # The fix must be inert on every loop that is not beat-locked. Same seed, same rate, so the
    # two calls are directly comparable; the deadline advances by exactly one period either way.
    period = fresh(40.0)
    plain = eng._frame_wait_dt()
    check("_frame_wait_dt() still returns ~one frame period",
          abs(plain - period) < 0.004, "%.4fs vs period %.4fs" % (plain, period))

    print("the real rig cases: a slow render against a fast beat")
    # Strobe at speed 3, 110.9 BPM: half = 135ms. Render measured at 10.3Hz => 97ms frames.
    # Checkers: beat 2.16s, render 7.0Hz => 143ms frames.
    for label, fps, beat_s in (("strobe  (135ms edge, ~10Hz render)", 10.3, 0.135),
                               ("checkers(2.16s edge, ~7Hz render)", 7.0, 2.164),
                               ("pathological (1Hz render)", 1.0, 0.135)):
        worst = 0.0
        # Sweep the grid phase DELIBERATELY rather than letting the wall clock wander into it.
        # 400 iterations of this loop take microseconds, so every draw samples essentially the
        # same phase -- which is how an earlier version of this test reported a clean 0.0ms for
        # the Checkers case even with the fix disabled, purely because the boundary happened to
        # fall outside the one frame it ever looked at. Placing the boundary at each of 400
        # points across the period covers the case that matters (the edge landing INSIDE the
        # frame we were about to sleep through) instead of hoping to stumble into it.
        # The sweep deliberately skips a guard band at want~=0. There the boundary sits at the
        # very instant of measurement, so this loop reads the gap a few microseconds BEFORE it
        # and _frame_wait_dt reads a few microseconds AFTER -- landing on opposite sides, with
        # the function correctly aiming at the NEXT boundary a full period away. Both are right;
        # comparing them across the edge is what is meaningless. Everything either side of the
        # band, which is where the real behaviour lives, is covered.
        GUARD_S = 0.004
        for i in range(400):
            fresh(fps)
            want = GUARD_S + (beat_s - 2 * GUARD_S) * i / 399.0   # distance to next boundary
            eng.phase_origin = time.time() + eng.beat_latency - (beat_s - want)
            gap = to_edge(beat_s)
            slept = eng._frame_wait_dt(beat_s)
            # How far past the boundary this sleep would carry us. <=0 means we wake at or
            # before the edge, which is what the scene loop needs to act on it in time.
            worst = max(worst, slept - gap)
        check("never sleeps past the edge: %s" % label,
              worst <= eng.EDGE_SNAP_OVERSHOOT_S + 0.001,
              "worst overshoot %.1fms (allowed %.1fms)" % (
                  worst * 1000, eng.EDGE_SNAP_OVERSHOOT_S * 1000))

    print("...and it lands JUST past, so one wake is enough")
    # Waking a hair EARLY would read the old beat index and need a second wake per edge.
    fresh(1.0)
    gap = to_edge(0.135)
    slept = eng._frame_wait_dt(0.135)
    check("the wake is on the far side of the boundary", slept >= gap,
          "slept %.1fms, edge at %.1fms" % (slept * 1000, gap * 1000))

    print("it only ever moves a wake EARLIER, never later")
    # The pacing deadline stays in charge of the upper bound: this must not be able to stretch a
    # frame, only cut one short, or a fast scene would slow down to the beat rate.
    stretched = 0
    for _ in range(200):
        p = fresh(40.0)
        if eng._frame_wait_dt(0.135) > p + 0.001:
            stretched += 1
    check("a 40Hz loop against a 135ms beat is never slowed", stretched == 0,
          "%d/200 sleeps exceeded the frame period" % stretched)

    print("turning it off restores the old behaviour exactly")
    eng.set_speed_controls(beat_edge_snap=False)
    check("the switch is off", eng.beat_edge_snap is False)
    same = 0
    for _ in range(200):
        p = fresh(1.0)
        if abs(eng._frame_wait_dt(0.135) - p) < 0.004:
            same += 1
    check("with snapping off, beat_s is ignored", same == 200,
          "%d/200 matched the plain frame period" % same)
    eng.set_speed_controls(beat_edge_snap=True)

    print("the instrument reports, and does not latch")

    def regrid():
        """Back to a known grid, with this thread's edge key primed as a running scene's is."""
        eng._scene_beat_off = 0.0
        eng._scene_beat_off_t = 0.0
        eng._scene_beat_off_max = 0.0
        eng._tls.beat_edge_key = None
        eng._beat_edge(0.5)          # first edge on a new grid: primes, records nothing

    regrid()
    check("the first edge after the grid moves records nothing",
          eng._scene_beat_off_t == 0.0 and eng._drain_beat_off() == 0.0,
          "it fires at an arbitrary point in the cycle, so it is not lateness")
    eng._beat_edge(0.5)
    check("an edge stamps a lateness and a time",
          eng._scene_beat_off_t > 0 and 0.0 <= eng._scene_beat_off < 0.5)
    check("the metrics max is drained, not accumulated",
          eng._drain_beat_off() > 0.0 and eng._drain_beat_off() == 0.0,
          "a max that only grows reports the worst edge since boot, forever")

    # The three ways the grid moves under a running scene. Each must cost exactly ONE reading,
    # not silence the instrument afterwards -- suppressing too much would hide a real miss.
    # This is what made scene_beat_off_ms report max 2758ms while p95 was 10ms: the window
    # contained taps and scene switches, and every one of them injected a bogus near-full-cycle
    # reading. Measured 2026-09-10: five scenes held 150s each with the tempo set once produced
    # exactly one reading over 100ms, at t+0s of a switch.
    moves = (
        ("a tap / tempo change moves phase_origin",
         lambda: setattr(eng, "phase_origin", eng.phase_origin - 0.123), 0.5),
        ("a scene switch bumps the generation",
         lambda: setattr(eng, "_gen", eng._gen + 1), 0.5),
        ("a per-scene speed change alters the stride",
         lambda: None, 0.25),
    )
    for label, move, beat_s in moves:
        regrid()
        eng._beat_edge(0.5)          # settled on the old grid
        eng._drain_beat_off()
        move()
        eng._beat_edge(beat_s)
        check("...%s costs one reading" % label, eng._drain_beat_off() == 0.0)
        eng._beat_edge(beat_s)
        check("...and the very next edge is measured again", eng._drain_beat_off() > 0.0)

    print("every beat-locked scene loop passes its period")
    # A loop that computes a beat index but paces on a bare _frame_wait_dt() is exactly the bug.
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "stage_lighting.py")).read()
    for name, period_expr in (("_strobe_loop", "half"),
                              ("_checkers_loop", "beat_s"),
                              ("_disco_loop", "interval"),
                              ("_chase_loop", "beat_s"),
                              ("_heartbeat_loop", "stride_s")):
        body = src[src.index("def %s" % name):]
        body = body[:body.index("\n    def ", 10)]
        check("%s paces on its beat period" % name,
              "_frame_wait_dt(%s)" % period_expr in body,
              "found bare _frame_wait_dt()" if "_frame_wait_dt()" in body else "")

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
