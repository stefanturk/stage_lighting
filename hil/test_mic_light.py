#!/usr/bin/env python3
"""A mic light snaps on, holds across the gaps between words, then fades out.

The old behaviour, measured in the simulator 2026-09-13: the light stayed FULLY on for about
three seconds after the singer stopped, then dropped. That was not a tuning problem — the gate
released as a timed exponential decay of mic_env, and every consumer asks "is this open" as
`> 0.0`, so the whole decay read as "still held". the owner's report was "it stays on for a while
without fading, and then immediately switches to the next colour when told to".

Now ui24_audio._MicGate answers only "over its threshold right now", and the shape lives here,
next to the thing that renders it:

    gate opens   -> full brightness on the same tick        (MIC_ATTACK_S = 0)
    gate shuts   -> still fully lit for MIC_HOLD_S          (0.5s, survives the gaps)
    then         -> eases out over MIC_FADE_S               (0.5s)

A FINGER hold is deliberately unchanged at HIGHLIGHT_FADE_S in both directions, and that
difference is checked here too — the two envelopes sharing one code path is what makes it easy
to change one and silently change the other.

Everything binds the real SceneEngine methods rather than reimplementing them. Nothing here
needs lights, a desk, or the router, and it writes no settings.

    python3 hil/test_mic_light.py
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Clock(object):
    """Time under the test's control. The envelope IS a function of elapsed time, so sleeping
    through it would make this file slow AND flaky — half a second of wall clock is exactly the
    window a loaded CI box gets wrong."""
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t


class _Eng(object):
    """The real methods under test, on the smallest object that can run them."""
    MIC_ATTACK_S = sl.SceneEngine.MIC_ATTACK_S
    MIC_HOLD_S = sl.SceneEngine.MIC_HOLD_S
    MIC_FADE_S = sl.SceneEngine.MIC_FADE_S
    HIGHLIGHT_FADE_S = sl.SceneEngine.HIGHLIGHT_FADE_S
    HIGHLIGHT_BULB_WARM_WHITE = sl.SceneEngine.HIGHLIGHT_BULB_WARM_WHITE
    COOL_WHITE_RGB = sl.SceneEngine.COOL_WHITE_RGB
    HL_ROLL_STEP_S = sl.SceneEngine.HL_ROLL_STEP_S

    mic_state = sl.SceneEngine.mic_state
    _mic_suppressed_by_tuning = sl.SceneEngine._mic_suppressed_by_tuning
    MIC_TUNING_TTL_S = sl.SceneEngine.MIC_TUNING_TTL_S
    _mic_slot_live = sl.SceneEngine._mic_slot_live
    _mic_light_loop = sl.SceneEngine._mic_light_loop
    _apply_highlight_union = sl.SceneEngine._apply_highlight_union
    set_ui_highlight = sl.SceneEngine.set_ui_highlight
    set_highlight = sl.SceneEngine.set_highlight
    _highlight_blend = sl.SceneEngine._highlight_blend
    _highlight_color = sl.SceneEngine._highlight_color
    _warm_white = sl.SceneEngine._warm_white
    set_mic_lights = sl.SceneEngine.set_mic_lights

    def __init__(self, env=None, lights=None, scene="disco"):
        self.light_map = ["10.0.0.%d" % (i + 1) for i in range(8)]
        self.current = scene
        self.live_color = (0, 68, 255)
        self.white_warmth = 1.0
        self.mic_light_enabled = True
        self._mic_lights = dict(lights or {})
        self._mic_lights_cfg = []
        self._mic_held = set()
        self._mic_release_at = {}
        self._mic_tuning_until = 0.0
        self._ui_highlight = set()
        self._highlight = set()
        self._highlight_fade = {}
        self._highlight_segs = set()
        self._strip_roll = {}
        self._strip_indices = set()
        self._highlight_ts = 0.0
        self._mic_stop = threading.Event()
        self._mic_wake = threading.Event()
        self.audio_tempo = type("T", (), {"mic_env": list(env or [0.0] * 8),
                                          "silent_for": 99.0})()
        self.pushed = []

    # collaborators set_highlight calls that are not what this file is about
    def _cell_to_dev_seg(self, i):
        return None

    def _dev_is_mode_a_strip(self, i):
        return False

    def _push_seg_hold(self, dev, seg, boost=False):
        pass

    def _dev_slot_list(self, i):
        return [i]

    def _tm_track_hold(self, held, now):
        pass

    def _push_lights(self, indices, force=False):
        self.pushed.append(sorted(indices))

    def _set_light(self, *a, **k):
        pass

    # one tick of the mic loop, without the thread or the wait
    def tick(self):
        self._mic_stop.clear()
        waits = []
        real_wait = self._mic_wake.wait
        self._mic_wake.wait = lambda t: (waits.append(t), self._mic_stop.set())[0]
        try:
            _Eng._mic_light_loop(self)
        finally:
            self._mic_wake.wait = real_wait
        return waits


def _install_clock():
    clk = _Clock()
    real = sl.time
    sl.time = type("T", (), {"monotonic": staticmethod(clk.monotonic),
                             "sleep": staticmethod(lambda s: None)})()
    return clk, real


def main():
    clk, real_time = _install_clock()
    try:
        _run(clk)
    finally:
        sl.time = real_time
    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


def _run(clk):
    print("the envelope constants are the ones that were asked for")
    check("attack is instant — no ramp", sl.SceneEngine.MIC_ATTACK_S == 0.0,
          "%ss" % sl.SceneEngine.MIC_ATTACK_S)
    check("hold is 0.5s", sl.SceneEngine.MIC_HOLD_S == 0.5)
    check("fade is 0.5s", sl.SceneEngine.MIC_FADE_S == 0.5)

    print("a slot is live while its gate is open, and for MIC_HOLD_S after it shuts")
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0], 3: [0]})
    check("open -> live", e._mic_slot_live(0) is True)
    e.audio_tempo.mic_env[0] = 0.0
    clk.t += 0.4
    check("still live 0.4s after it shuts — inside the hold", e._mic_slot_live(0) is True)
    clk.t += 0.2                                    # 0.6s total, past the 0.5s hold
    check("let go once the hold expires", e._mic_slot_live(0) is False, "at 0.6s")
    check("...and the deadline is cleaned up, not left to leak",
          0 not in e._mic_release_at, "%s" % e._mic_release_at)

    print("a word inside the hold window pushes the deadline out again")
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e._mic_slot_live(0)
    e.audio_tempo.mic_env[0] = 0.0
    clk.t += 0.4
    e._mic_slot_live(0)                             # still inside the hold
    e.audio_tempo.mic_env[0] = 1.0                  # next word
    check("re-crossing re-opens it", e._mic_slot_live(0) is True)
    e.audio_tempo.mic_env[0] = 0.0
    clk.t += 0.4
    check("and the hold restarts from THAT word, not the first one",
          e._mic_slot_live(0) is True, "0.8s after the first word ended")

    print("a slot that never opened is never held")
    e = _Eng(env=[0.0] * 8, lights={0: [0]})
    check("silence holds nothing", e._mic_slot_live(0) is False)
    check("and stamps no deadline to expire later", e._mic_release_at == {})

    print("the loop turns a live slot into held lights")
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0], 3: [0], 5: [1]})
    e.tick()
    check("every device on that slot is held", e._mic_held == {0, 3}, "%s" % sorted(e._mic_held))
    check("a device on a DIFFERENT slot is not", 5 not in e._mic_held)
    check("and the hold reached the render path", e._highlight == {0, 3},
          "%s" % sorted(e._highlight))

    print("a mic hold snaps to full on the same tick — no ramp")
    fade = e._highlight_fade[0]
    check("it was seeded with the mic attack, not the finger one",
          fade.get('dur') == sl.SceneEngine.MIC_ATTACK_S, "%s" % fade.get('dur'))
    out = e._highlight_blend(0, 10, 20, 30, True, warm=True)
    full = e._highlight_color(10, 20, 30, warm=True)
    check("the very first frame is already the full highlight colour",
          out[:3] == full[:3], "%s vs %s" % (out[:3], full[:3]))

    print("a mic-lit STRIP runs the same rollout comet a finger would")
    # This is the whole reason a mic light is delivered as a hold rather than as a colour
    # overlay: holding a bulb already gives it the warm-white spotlight, and holding a strip
    # already fires its comet. The old "fade" look sat outside all of that and had to reproduce
    # both by hand — it painted bulbs pure white instead of the warm white, and painted strips
    # flat white instead of running the comet. Reusing the hold makes them identical by
    # construction, and this checks that construction actually holds.
    strip = _Eng(env=[1.0] + [0.0] * 7, lights={2: [0]})
    strip._strip_indices = {2}
    strip._dev_is_mode_a_strip = lambda i: i == 2
    strip.tick()
    roll = strip._strip_roll.get(2)
    check("a mic opening starts the strip's rollout", roll is not None and roll['rel'] is None,
          "%s" % (roll,))
    check("...at the same constant rate a manual hold uses",
          roll and roll['step'] == sl.SceneEngine.HL_ROLL_STEP_S, "%s" % (roll or {}).get('step'))
    # A rolling strip is governed by _strip_roll, not by the fade machinery, so it must NOT also
    # be handed a fade entry — that is the path that would snap it instead of letting the comet
    # play out.
    check("and it is left to the roll pump, not the fade machinery",
          2 not in strip._highlight_fade, "%s" % sorted(strip._highlight_fade))

    finger = _Eng()
    finger._strip_indices = {2}
    finger._dev_is_mode_a_strip = lambda i: i == 2
    finger.set_ui_highlight([2])
    check("a finger produces the very same rollout entry",
          {k: v for k, v in finger._strip_roll[2].items() if k != 't0'} ==
          {k: v for k, v in strip._strip_roll[2].items() if k != 't0'},
          "%s" % (finger._strip_roll[2],))

    strip.audio_tempo.mic_env[0] = 0.0
    clk.t += sl.SceneEngine.MIC_HOLD_S + 0.01
    strip.tick()
    check("letting go stamps the reverse wave rather than cutting it",
          strip._strip_roll[2]['rel'] is not None, "%s" % strip._strip_roll[2])

    print("a FINGER hold still eases in over HIGHLIGHT_FADE_S")
    # The two envelopes share one code path. If they ever stop differing here, changing the mic
    # feel has silently changed how it feels to grab a light with your hand.
    e2 = _Eng()
    e2.set_ui_highlight([0])
    check("seeded with the finger duration",
          e2._highlight_fade[0].get('dur') == sl.SceneEngine.HIGHLIGHT_FADE_S,
          "%s" % e2._highlight_fade[0].get('dur'))
    mid = e2._highlight_blend(0, 10, 20, 30, True, warm=True)
    target = e2._highlight_color(10, 20, 30, warm=True)
    check("the first frame is NOT already at full", mid[:3] != target[:3],
          "%s vs %s" % (mid[:3], target[:3]))
    clk.t += sl.SceneEngine.HIGHLIGHT_FADE_S + 0.01
    done = e2._highlight_blend(0, 10, 20, 30, True, warm=True)
    check("...and it gets there by the end of the ease", done[:3] == target[:3], "%s" % (done,))

    print("releasing a mic light fades out over MIC_FADE_S, not the finger's 0.4s")
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e.tick()
    e.audio_tempo.mic_env[0] = 0.0
    clk.t += sl.SceneEngine.MIC_HOLD_S + 0.01
    e.tick()
    check("the light is let go once the hold expires", e._mic_held == set())
    rel = e._highlight_fade.get(0)
    check("and the release carries the MIC fade duration",
          rel and rel['mode'] == 'out' and rel.get('dur') == sl.SceneEngine.MIC_FADE_S,
          "%s" % (rel,))
    clk.t += sl.SceneEngine.HIGHLIGHT_FADE_S + 0.01     # past the FINGER fade
    part = e._highlight_blend(0, 10, 20, 30, True, warm=True)
    check("still mid-fade after the finger duration would have finished",
          0 in e._highlight_fade and part[:3] != (10, 20, 30), "%s" % (part,))
    clk.t += sl.SceneEngine.MIC_FADE_S
    end = e._highlight_blend(0, 10, 20, 30, True, warm=True)
    check("and lands exactly on the scene colour once MIC_FADE_S is up",
          end[:3] == (10, 20, 30) and 0 not in e._highlight_fade, "%s" % (end,))

    print("a finger release is untouched by any of this")
    e2 = _Eng()
    e2.set_ui_highlight([0])
    clk.t += 1.0
    e2.set_ui_highlight([])
    check("released with the finger duration",
          e2._highlight_fade[0].get('dur') == sl.SceneEngine.HIGHLIGHT_FADE_S,
          "%s" % e2._highlight_fade[0].get('dur'))

    print("a light held by BOTH a finger and a mic follows the finger")
    # The finger is the deliberate gesture. Grabbing a light should feel identical whether or not
    # a singer happens to be assigned to it.
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e._ui_highlight = {0}
    e.tick()
    check("the finger's envelope wins", e._highlight_fade[0].get('dur') ==
          sl.SceneEngine.HIGHLIGHT_FADE_S, "%s" % e._highlight_fade[0].get('dur'))

    print("the Off scene overrides Mic Light entirely")
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]}, scene="off")
    e.tick()
    check("a singer lights nothing while the stage is Off", e._mic_held == set())
    check("and the loop parks rather than spinning at 100Hz",
          e.tick() == [sl.MIC_IDLE_POLL_S])
    # Dim/Pulse is where Auto Dim parks a quiet room. A singer stepping up there is exactly when
    # this should fire, so it must NOT be lumped in with Off.
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]}, scene="pulse")
    e.tick()
    check("but Dim/Pulse keeps working — that is where Auto Dim parks", e._mic_held == {0})

    print("leaving Off re-arms at once instead of waiting out the idle poll")
    # The loop parks at MIC_IDLE_POLL_S (0.5s) while Off. Half a second is a whole sung word, so
    # set_scene has to wake it.
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "stage_lighting.py"), encoding="utf-8").read()
    i = src.index("        self.current = name\n")
    check("set_scene wakes the mic loop", "_mic_wake.set()" in src[i:i + 500],
          "so leaving Off does not cost up to MIC_IDLE_POLL_S")

    print("switching the feature off drops everything it was holding")
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e.tick()
    e.mic_light_enabled = False
    e.tick()
    check("nothing stays held", e._mic_held == set() and e._highlight == set())
    check("and no deadline survives to re-light it later", e._mic_release_at == {})

    print("a slot can be switched off without losing its mapping")
    # The "this band has no second singer tonight" case. Switching a slot off must keep its
    # channel, threshold and lights exactly as they are — re-arming next week is one tap, not a
    # remap — while making it physically unable to fire.
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng._mic_wake = threading.Event()
    table = eng.set_mic_lights([
        {"channel": 21, "threshold": 25.0, "lights": [0, 6], "enabled": True},
        {"channel": 22, "threshold": 25.0, "lights": [7, 8], "enabled": False}])
    check("an armed slot owns its devices", sorted(table.get(0, [])) == [0] and 6 in table,
          "%s" % table)
    check("a disabled slot owns NONE — it is dropped from the table, not filtered later",
          7 not in table and 8 not in table, "%s" % table)
    kept = eng._mic_lights_cfg[1]
    check("but its channel, threshold and lights are all still there",
          kept["channel"] == 22 and kept["threshold"] == 25.0 and kept["lights"] == [7, 8],
          "%s" % kept)
    check("and the switch itself is remembered", kept["enabled"] is False)

    # A disabled slot cannot reach a light even with its gate wide open, because the render path
    # never asks "is this one armed" — there is simply nothing mapped to it.
    e = _Eng(env=[1.0, 1.0] + [0.0] * 6, lights=table)
    e.tick()
    check("a singer on a disabled slot lights nothing", e._mic_held == {0, 6},
          "%s" % sorted(e._mic_held))

    print("a settings file written before the switch existed comes up ARMED")
    # Defaulting the other way would silently dark every mic light on the rig after an update —
    # the exact failure this feature exists to make deliberate.
    old_shape = sl._migrate_mic_lights(
        {"mic_lights": [{"channel": 9, "threshold": 3000, "lights": [1]}]})
    check("a slot with no `enabled` key at all is on", old_shape[0]["enabled"] is True,
          "%s" % old_shape)
    eng2 = sl.SceneEngine.__new__(sl.SceneEngine)
    eng2._mic_wake = threading.Event()
    check("...and set_mic_lights agrees, given the same shape directly",
          eng2.set_mic_lights([{"channel": 9, "threshold": 3000.0, "lights": [1]}]) == {1: [0]})
    conv = sl._migrate_mic_lights({"vox_channels": [21], "vox_lights": {"21": [0]}})
    check("a converted Vox Lights file is armed too", conv[0]["enabled"] is True, "%s" % conv)

    print("the switch reports exactly what the rig is doing")
    # grey  — switched off             (the browser's own case: mic_light_enabled false)
    # red   — on, but nothing can fire (nothing mapped, all slots off, or the stage is Off)
    # purple— armed and waiting
    # green — mic-driven light on stage right now, fade tail included
    def _state(**kw):
        e = _Eng(**{k: v for k, v in kw.items() if k in ("env", "lights", "scene")})
        e._mic_lights_cfg = kw.get("cfg", [])
        e.mic_light_enabled = kw.get("enabled", True)
        return e

    e = _state(cfg=[])
    check("nothing mapped -> not armed (red)", e.mic_state() == (False, False))
    e = _state(cfg=[{"channel": 21, "threshold": 25.0, "lights": [], "enabled": True}])
    check("a channel with no lights -> not armed", e.mic_state()[0] is False)
    e = _state(cfg=[{"channel": None, "threshold": 25.0, "lights": [0], "enabled": True}])
    check("lights with no channel -> not armed", e.mic_state()[0] is False)
    e = _state(cfg=[{"channel": 21, "threshold": 25.0, "lights": [0], "enabled": False}])
    check("every slot switched off -> not armed", e.mic_state()[0] is False)
    good = [{"channel": 21, "threshold": 25.0, "lights": [0], "enabled": True}]
    e = _state(cfg=good)
    check("one usable slot -> armed, nothing lit (purple)", e.mic_state() == (True, False))
    e = _state(cfg=good + [{"channel": 22, "threshold": 25.0, "lights": [1], "enabled": False}])
    check("one usable slot among disabled ones is still armed", e.mic_state()[0] is True)
    e = _state(cfg=good, enabled=False)
    check("the feature switched off is never armed", e.mic_state()[0] is False)
    e = _state(cfg=good, scene="off")
    check("the Off scene is not armed either — it cannot fire there",
          e.mic_state()[0] is False)
    e = _state(cfg=good, scene="pulse")
    check("...but Dim/Pulse is", e.mic_state()[0] is True)

    print("green covers the whole time a light is on stage, tail included")
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e._mic_lights_cfg = good
    e.tick()
    check("green while the singer is going", e.mic_state() == (True, True))
    e.audio_tempo.mic_env[0] = 0.0
    clk.t += sl.SceneEngine.MIC_HOLD_S + 0.01
    e.tick()
    check("still green through the fade, after the hold has let go",
          e._mic_held == set() and e.mic_state()[1] is True,
          "held=%s fade=%s" % (sorted(e._mic_held), e._highlight_fade))
    clk.t += sl.SceneEngine.MIC_FADE_S + 0.01
    # Deliberately WITHOUT rendering a frame first. The fade entry is only deleted when something
    # re-renders that device, so on a static scene it can outlive the fade by any amount — and
    # the switch sat green with the stage already dark. mic_state has to judge the fade on its
    # own clock, not on whether the bookkeeping has been tidied up yet.
    check("back to purple once the light is dark, even with no frame since",
          e.mic_state() == (True, False), "%s" % e._highlight_fade)

    print("a FINGER release does not turn the mic switch green")
    # The fade entry is flagged at the point it is created rather than inferred from its
    # duration — the two would become indistinguishable the moment MIC_FADE_S and
    # HIGHLIGHT_FADE_S happened to match.
    e2 = _Eng()
    e2._mic_lights_cfg = good
    e2.set_ui_highlight([0])
    clk.t += 0.1
    e2.set_ui_highlight([])
    check("a finger fade is not mic light", e2.mic_state() == (True, False),
          "%s" % e2._highlight_fade)

    print("the Mic Light panel does not put on a light show mid-song")
    # Dragging a threshold around fires whatever it is pointed at. In a quiet room that is the
    # POINT — you need to see it take effect. With the band playing it is a light show nobody
    # asked for, so the lights stay off the stage and you tune off the meter instead.
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e._mic_tuning_until = clk.t + 10.0
    e.audio_tempo.silent_for = 99.0                  # quiet room
    check("quiet room: not suppressed", e._mic_suppressed_by_tuning() is False)
    e.tick()
    check("...so the light comes on and you can see the threshold work",
          e._mic_held == {0}, "%s" % sorted(e._mic_held))

    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e._mic_tuning_until = clk.t + 10.0
    e.audio_tempo.silent_for = 0.0                   # band playing
    check("band playing: suppressed", e._mic_suppressed_by_tuning() is True)
    e.tick()
    check("...so nothing reaches the stage", e._mic_held == set())
    check("and the loop parks rather than spinning while it waits",
          e.tick() == [sl.MIC_IDLE_POLL_S])

    # Auto Dim's own measure, not a second definition of silence for the rig to disagree with.
    e.audio_tempo.silent_for = sl.AUDIO_DIM_QUIET_S - 0.01
    check("just under Auto Dim's quiet threshold is still 'the band is playing'",
          e._mic_suppressed_by_tuning() is True, "%ss" % e.audio_tempo.silent_for)
    e.audio_tempo.silent_for = sl.AUDIO_DIM_QUIET_S
    check("...and at it, the room counts as quiet", e._mic_suppressed_by_tuning() is False)

    print("an abandoned panel cannot suppress the lights all night")
    # A browser closed (or walked off the wifi) mid-set would otherwise leave the mic lights dead
    # for the rest of the night with nothing on screen to explain it. Failing OPEN is the only
    # safe direction.
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e.audio_tempo.silent_for = 0.0
    e._mic_tuning_until = clk.t + sl.SceneEngine.MIC_TUNING_TTL_S
    check("suppressed while the declaration is fresh", e._mic_suppressed_by_tuning() is True)
    clk.t += sl.SceneEngine.MIC_TUNING_TTL_S + 0.01
    check("it lapses on its own once nothing re-states it",
          e._mic_suppressed_by_tuning() is False, "TTL %ss" % sl.SceneEngine.MIC_TUNING_TTL_S)
    e.tick()
    check("and the lights come straight back", e._mic_held == {0})

    print("closing the panel re-arms at once")
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e.audio_tempo.silent_for = 0.0
    e._mic_tuning_until = clk.t + 10.0
    e.tick()
    check("suppressed with the panel open", e._mic_held == set())
    e._mic_tuning_until = 0.0                        # what POST /mic_lights {tuning:false} does
    e.tick()
    check("lit the instant it closes, without waiting out the TTL", e._mic_held == {0})

    print("tuning never turns the switch red")
    # It is temporary, self-clearing, and happening while the operator is looking at the panel
    # that caused it. Painting the alarm colour for that is crying wolf.
    e = _Eng(env=[1.0] + [0.0] * 7, lights={0: [0]})
    e._mic_lights_cfg = [{"channel": 21, "threshold": 25.0, "lights": [0], "enabled": True}]
    e.audio_tempo.silent_for = 0.0
    e._mic_tuning_until = clk.t + 10.0
    check("still armed (purple), not red", e.mic_state()[0] is True)

    print("the old fade look is gone, not merely hidden")
    check("SceneEngine has no mic_light_mode", not hasattr(sl.SceneEngine, "mic_light_mode"))
    check("and no _mic_boost to blend toward white with",
          not hasattr(sl.SceneEngine, "_mic_boost"))
    check("the capture child no longer publishes a continuous envelope",
          "mic_scaled" not in [f[0] for f in sl._AudioShared._fields_],
          "%s" % [f[0] for f in sl._AudioShared._fields_ if f[0].startswith("mic")])

    print("both whites follow the white-warmth knob")
    e = _Eng()
    e.white_warmth = 0.0
    warm = e._highlight_color(10, 20, 30, warm=True)[:3]
    check("warmth 0 is the warm end", warm == sl.SceneEngine.HIGHLIGHT_BULB_WARM_WHITE,
          "%s" % (warm,))
    e.white_warmth = 1.0
    cool = e._highlight_color(10, 20, 30, warm=True)[:3]
    check("warmth 1 is the cool end", cool == sl.SceneEngine.COOL_WHITE_RGB, "%s" % (cool,))
    # A mic hold and a finger hold reach the light through the SAME call, so this cannot drift.
    e.white_warmth = 0.5
    mic_white = e._highlight_color(10, 20, 30, warm=True)[:3]
    check("a mic light and a finger hold are the same white by construction",
          mic_white == e._highlight_color(99, 99, 99, warm=True)[:3], "%s" % (mic_white,))

    print("a release fades down FROM the white that was actually on stage")
    # The bug this pins, live 2026-09-13: `from` was computed without warm=, so a bulb recorded
    # the scene colour maxed out instead of its warm white. The white then disappeared in one
    # frame and the 0.5s fade ran scene-colour to scene-colour — a hard snap, not a fade.
    # Wrong since 2026-07-09; only mic lights made releases frequent enough to see it.
    e = _Eng()
    e.white_warmth = 0.0
    e.live_color = (255, 0, 110)          # the pink the rig was actually on when reported
    e.set_highlight([0], mic_devs={0})    # mic grabs a bulb
    e.set_highlight([], mic_devs={0})     # ...and lets go
    fade = e._highlight_fade[0]
    check("a BULB fades from its warm white, not from the scene colour",
          fade['from'] == e._warm_white(), "from=%s warm=%s" % (fade['from'], e._warm_white()))
    check("...which is emphatically not the maxed scene colour",
          fade['from'] != e._highlight_color(*e.live_color)[:3],
          "the old wrong answer was %s" % (e._highlight_color(*e.live_color)[:3],))
    check("and it still fades over MIC_FADE_S", fade['dur'] == sl.SceneEngine.MIC_FADE_S)

    e2 = _Eng()
    e2._strip_indices = {0}               # same cell, but a strip this time
    e2.live_color = (255, 0, 110)
    e2.set_highlight([0], mic_devs={0})
    e2.set_highlight([], mic_devs={0})
    check("a STRIP still fades from the scene colour, not white",
          e2._highlight_fade[0]['from'] == e2._highlight_color(*e2.live_color)[:3],
          "%s" % (e2._highlight_fade[0]['from'],))

    print("the static-scene pump outlives the longest fade it seeded")
    # HIGHLIGHT_FADE_S is 0.4s and MIC_FADE_S is 0.5s, so a fixed constant stopped pushing a
    # fifth of the way from the end — the tail snapped on any scene with no natural repaint.
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "stage_lighting.py")).read()
    check("the pump no longer hard-codes HIGHLIGHT_FADE_S",
          "t_end = time.monotonic() + self.HIGHLIGHT_FADE_S" not in src)
    check("it takes the longest seeded dur instead",
          "t_end = time.monotonic() + pump_s" in src and "_pump_s = max(" in src)
    check("MIC_FADE_S really is the longer of the two, so this matters",
          sl.SceneEngine.MIC_FADE_S > sl.SceneEngine.HIGHLIGHT_FADE_S,
          "mic=%.2f finger=%.2f" % (sl.SceneEngine.MIC_FADE_S,
                                    sl.SceneEngine.HIGHLIGHT_FADE_S))


if __name__ == "__main__":
    sys.exit(main())
