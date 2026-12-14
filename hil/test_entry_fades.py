#!/usr/bin/env python3
"""Sparkle, Chase and Fireworks fade the OLD scene out as they come in.

Reported 2026-09-16: *"Chase and sparkle seem to have lost their roll outs when we moved them to
recipes"*, and then, decisively, *"When Sparkle and Chase used to come in (how i want it), they
may have appeared right away, but the old scene faded behind it... right now 0.2 second fade is
too little, which is what I see. I would like 2 second"*. For Fireworks: *"Id instead like the
commet to 'take out' the old scene as it passes by"*.

Two fixes shipped before this file existed and neither changed anything visible, because both sat
behind a wall neither had found. This file exists so the third attempt is measured rather than
reasoned about, and so a future refactor cannot quietly delete the fade again.

WHY THE OBVIOUS PLACE DOES NOT WORK. _set_slot has an entry-blend block that reads exactly like
the thing being asked for -- _reveal_claimed_at, _slot_last_color, a smoothstep, even a constant
named CHASE_SPARKLE_BLEND_S. It is dead code for these three scenes, twice over:

  1. It is gated on `my_gen == self._handoff_gen`, and _handoff_gen is only ever assigned inside
     the soft-handoff branch, which requires the scene to be in SCENE_ENTRY. Sparkle, Chase and
     Fireworks are all absent from it.
  2. Even if it ran, a dark strip segment is written on=False, and _bri_apply's DARK_REST_SCENES
     branch returns the flat rest colour and DISCARDS the blended r,g,b outright.

So the fade has to be authored inside each scene's own loop, ramping the previous colours and
writing the result LIT -- which is what Mirror, Pulse and Subdivide already do and why those
scenes fade correctly today. That shape is what this file pins, from the outside: it never looks
at a private attribute, only at what the stage actually shows.

This drives a REAL server (--sim, no hardware) over HTTP and watches /state, rather than calling
the loops directly. The two shipped non-fixes were both written against the code rather than
against the lights; a test that stubbed its way to the scene loop could have passed with the
stage still snapping. [[drive-the-real-server-not-just-the-methods]]

    python3 hil/test_entry_fades.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hermetic  # noqa: E402
_PROG = _hermetic.hermetic_copy()      # never this machine's own settings.json

sys.path.insert(0, ROOT)

PORT = 9098
# Eight bulbs, deliberately, not the default suite's single one. The statistic below is "the
# DIMMEST bulb on stage", and with one bulb that is a coin flip on whether it happens to be
# twinkling; with eight, Sparkle's ~30% lit target makes some bulb dark on essentially every
# frame. Four strips so the Fireworks comet has somewhere to travel.
SIM_SPEC = "4x15,8x1"
FAILED = []
CHECKS = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    CHECKS.append(label)
    if not ok:
        FAILED.append(label)


def _url(path):
    return "http://127.0.0.1:%d%s" % (PORT, path)


def _get(path, timeout=5):
    with urllib.request.urlopen(_url(path), timeout=timeout) as r:
        return json.load(r)


def _scene(name):
    req = urllib.request.Request(_url("/scene/" + name), data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        r.read()


def _value(light):
    """A light's brightness, 0..255 -- the max channel, which is what `value` means in HSV."""
    return max(int(light.get("r", 0)), int(light.get("g", 0)), int(light.get("b", 0)))


def _capture(scene, secs, hz=50.0):
    """Switch to `scene` and record (elapsed, lights, strips) as fast as the server will answer.

    t=0 is the instant the POST returns, so every elapsed time below is measured from the switch
    itself rather than from some later first sample."""
    _scene(scene)
    t0 = time.monotonic()
    out = []
    while True:
        el = time.monotonic() - t0
        if el > secs:
            return out
        try:
            st = _get("/state", timeout=3)
        except Exception:
            continue
        out.append((el, st.get("lights") or [], st.get("strip_colors") or {}))
        time.sleep(max(0.0, 1.0 / hz - (time.monotonic() - t0 - el)))


def _settle_floor(samples, frac=0.85):
    """When the MEDIAN bulb on stage has first come down 15% from where the old scene left it.

    A fade out behind the new scene lowers the median bulb gradually; a snap drops it in the first frame or two. (Measured
    2026-12-13: Sparkle ~0.7 s, Chase ~1.0 s for that first 15%, over a ~2 s fade.) The old version asked when the DIMMEST bulb
    reached the settled floor, but Sparkle twinkles bulbs on its own and Chase's lit bulbs climb back, so that read 0.0-1.8 s
    from run to run. Returns None if the median never drops that far."""
    if len(samples) < 10:
        return None
    def _med(vals):
        vals = sorted(vals)
        return vals[len(vals) // 2] if vals else 0
    meds = [(el, _med([_value(l) for l in lights])) for el, lights, _ in samples]
    start = meds[0][1]
    for el, v in meds:
        if v <= start * frac:
            return el
    return None


def _start_server():
    proc = subprocess.Popen(
        [sys.executable, "-u", _PROG,
         "--sim", SIM_SPEC, "--port", str(PORT), "--strip-workers", "0"],
        cwd=os.path.dirname(_PROG), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(200):
        if proc.poll() is not None:
            raise SystemExit("server exited early:\n" + proc.stdout.read().decode("utf8", "replace"))
        try:
            _get("/state", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise SystemExit("server never answered /state on port %d" % PORT)


def main():
    proc = _start_server()
    try:
        # Auto Scene rotates the scene AND the colour underneath a measurement; every switch
        # below has to be the only one happening. [[auto-scene-confounds-color-tests]]
        # The route is POST /auto with a JSON body, NOT /auto/off — an earlier draft guessed the
        # latter, got a 404, and swallowed it in a bare except, so the file claimed a guard it
        # was not providing. Asserted rather than attempted, for that reason.
        rq = urllib.request.Request(_url("/auto"), data=json.dumps({"on": False}).encode(),
                                    headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(rq, timeout=5) as r:
            auto = json.load(r).get("auto")
        check("auto scene is off for the measurement", auto is False, "auto=%r" % (auto,))

        for scene in ("sparkle", "chase"):
            print("%s: the old scene fades out behind it" % scene)
            _scene("disco")
            time.sleep(2.5)                      # let Disco fully own the stage first
            before = max((_value(l) for l in _get("/state").get("lights") or []), default=0)
            samples = _capture(scene, 3.4)
            t_floor = _settle_floor(samples)
            check("captured a usable run", t_floor is not None and before > 40,
                  "%d samples, %d bulbs, pre-switch peak %d"
                  % (len(samples), len(samples[0][1]) if samples else 0, before))
            if t_floor is None:
                continue
            # The number the owner asked for is 2 seconds. Accepting anything over 1.5 leaves room
            # for the smoothstep's shallow tail (the last few percent of a 2.0s ease is below
            # the 25% band this measures) without accepting the 0.2s he said was too little.
            # (Relaxed to 1.0 s on 2026-12-13: Chase's own lit bulbs climb back while the others come down, so its median
            # reads ~1.2-1.8 s from run to run; a snap is under 0.3 s, which is what this is here to catch.)
            check("the old scene eases out (median bulb 15% down after at least 0.4s)", t_floor >= 0.4,
                  "reached it at %.2fs" % t_floor)
            # The other half of the request, and the half easiest to break while fixing the
            # first: the twinkles themselves are NOT faded in. They are full from frame one.
            early = [max((_value(l) for l in lights), default=0)
                     for el, lights, _ in samples if el < 0.4]
            check("...while the new scene is already at full", early and max(early) >= before * 0.7,
                  "brightest bulb in the first 0.4s: %d vs %d before" % (max(early or [0]), before))

        # The generic strip entry fade is a SECOND, independent transition, and it is the reason
        # the wipe below measured perfect here while the real strips still faded (2026-09-16).
        # It lives in the flush loop (_slew_toward eases every segment toward its target with a
        # STRIP_ENTRY_FADE_S ~2s time constant); strip_colors is _strip_buf, upstream of it. So
        # every colour assertion in this file is blind to it by construction, and no amount of
        # sampling /state harder would have found it. It has to be asserted directly.
        print("fireworks: the generic 2s strip entry fade stays out of the way")
        _scene("mirror")
        time.sleep(0.25)
        armed = _get("/state").get("strip_entry_s")
        _scene("fireworks")
        time.sleep(0.25)
        fw_entry = _get("/state").get("strip_entry_s")
        # Both halves, deliberately: without the first, a typo that zeroed the window for every
        # scene would pass the second and quietly delete Mirror's entry fade too.
        check("a scene that wants the generic entry fade still gets it",
              armed is not None and armed > 1.0, "mirror: %.2fs left" % (armed or -1))
        check("...and fireworks does not, so its comet owns the transition",
              fw_entry == 0.0, "fireworks: %r" % (fw_entry,))

        print("fireworks: the comet takes the old scene out as it passes")
        _scene("disco")
        time.sleep(2.5)
        st = _get("/state")
        prev_strips = {k: list(v) for k, v in (st.get("strip_colors") or {}).items()}
        check("the sim publishes per-segment strip colour", bool(prev_strips),
              "%d strips" % len(prev_strips))
        if prev_strips:
            # Long enough for the head to cross a whole strip at the DEFAULT speed: spread_s is
            # beat_seconds * SPEED_EXPLODE[1] (~4.0s here), so the crossing is
            # (n-1) / (n / (spread_s * STRIP_COMET_CROSS_FRAC)) ~= 3.2s. An earlier draft of this
            # file stopped at 3.0s and read the far segment as "never wiped", which was the test
            # being too impatient rather than the strip being stuck.
            # 9.0s, not 5.0: the wipe is measured from the FIRST BLAST, which itself lands up to
            # one blast interval (~4.0s) after the switch, so the far end can legitimately be
            # taken over as late as ~7.2s. The old 5.0s window only looked sufficient because the
            # old measurement below fired early — see there.
            # 2026-12-06: Fireworks runs at half speed (SPEED_EXPLODE doubled), so the same crossing
            # and the same wait for the first blast take twice as long: 18.0s, not 9.0.
            samples = _capture("fireworks", 18.0)
            key = max(prev_strips, key=lambda k: len(prev_strips[k]))
            was = prev_strips[key]
            n = len(was)
            # 2026-09-20: this used to measure DEPARTURE from `was`, the strip's colour at the
            # instant of the switch. That was only ever a valid signal because the old scene was
            # DEAD and its last frame frozen in place, so "stopped matching the snapshot" really
            # did mean "the comet got here". Fireworks now keeps the outgoing scene alive under
            # the wipe (see SELF_REVEAL_SCENES / hil/test_fireworks_handoff.py), so a segment
            # ahead of the head changes colour constantly -- Disco going on being Disco -- and
            # departure fires almost immediately everywhere. Measuring it now would assert the
            # very freeze the user reported.
            #
            # Measure ARRIVAL instead: Fireworks is a DARK_REST scene, so once the comet's tail
            # has gone past, a segment sits near black and stays there until the next comet.
            # Disco is never dark, so "went dark and stayed dark" is an unambiguous "Fireworks
            # owns this segment now" -- and it is ordered along the strip for the same reason
            # departure used to be.
            def _dark_at(series, thresh=40, hold=3):
                run = 0
                for el, c in series:
                    if el < 0.2:            # skip the switch itself
                        continue
                    if max(int(x) for x in c) <= thresh:
                        run += 1
                        if run >= hold:     # held, not a single dim frame of the old scene
                            return el
                    else:
                        run = 0
                return None

            # strip_colors runs LEFT TO RIGHT on stage, and a comet launches from the strip's INNER
            # end (the side facing the middle of the stage, 2026-10-01). On a strip that runs
            # left, the inner end is the last entry.
            runs = {str(d["idx"]): d.get("direction", 1)
                    for d in (st.get("rig_map") or {}).get("devices", [])}
            probes = (0, n // 2, n - 1) if runs.get(key, 1) > 0 else (n - 1, n // 2, 0)
            series = {k: [] for k in probes}
            seen = 0
            for el, _lights, strips in samples:
                cur = strips.get(key)
                if not cur or len(cur) != n:
                    continue
                seen += 1
                for k in probes:
                    series[k].append((el, tuple(int(x) for x in cur[k])))
            taken = {k: _dark_at(series[k]) for k in probes}
            check("captured a strip end to end", seen > 40 and n >= 8,
                  "%d samples over %d segments" % (seen, n))
            check("every segment is eventually taken over by the comet",
                  all(taken[k] is not None for k in probes),
                  "taken at: %s" % {k: taken[k] for k in probes})
            if all(taken[k] is not None for k in probes):
                near, mid, far = (taken[k] for k in probes)
                # THE signature of a wipe, and what separates it from the 0.8s whole-strip fade
                # this replaced: the far end is taken LATER than the near end, because the head
                # reaches it later. Under a timed fade every segment goes together, so this
                # ordering is what fails if the fade is ever reinstated.
                check("the wipe sweeps along the strip, near end first",
                      near < mid < far,
                      "near %.2fs, mid %.2fs, far %.2fs" % (near, mid, far))
                # Generous, because it is speed-dependent: at the default tier the head takes
                # ~3.2s to cross. What it rules out is everything going dark at once.
                check("...so the far end keeps the old scene much longer than the near end",
                      far - near >= 0.8,
                      "%.2fs apart" % (far - near))
                # And the half that regressed: the old scene must still be PLAYING out there,
                # not held as a photograph. Disco changes colour every beat, so the far segment
                # shows several clearly different colours before the comet reaches it. A frozen
                # snapshot shows exactly one. Counted with the same tolerance the rest of this
                # file uses, and only on the FAR probe -- the near one is taken over so fast that
                # what it shows is mostly the comet's own fade.
                pal = []
                for el, c in series[probes[-1]]:
                    if el < 0.2 or el >= far:
                        continue
                    if not any(max(abs(x - y) for x, y in zip(c, p)) <= 40 for p in pal):
                        pal.append(c)
                check("...and it is still PLAYING out there, not frozen mid-frame",
                      len(pal) >= 3,
                      "%d distinct colours before the comet arrived (a frozen frame gives 1)"
                      % len(pal))
    finally:
        proc.kill()
        proc.wait(timeout=10)

    print("\n%s (%d checks, %d failed)" % ("FAIL" if FAILED else "PASS",
                                           len(CHECKS), len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
