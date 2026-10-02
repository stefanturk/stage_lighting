#!/usr/bin/env python3
"""The simulator can fake a mixing desk, so Mic Light is testable away from the rig.

There is no Ui24 in --sim, so channel_levels/mic_env/mic_level_raw/mic_threshold were all empty
and nothing about Mic Light could be exercised without standing at the desk. AudioTempoDetector
now publishes a fake desk into exactly the same shared-memory fields the real Ui24 reader thread
writes, through the REAL ui24_audio._MicGate.

The reuse is the point, and it is what this file checks hardest: a hand-rolled stand-in gate
would only prove that the test agrees with itself. Every gate number below comes out of the
shipping gate.

Nothing here needs lights, a desk, or the router. It writes no settings.

    python3 hil/test_sim_desk.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import ui24_audio                                                  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Eng(object):
    """Just the two attributes the sim desk reads off the engine: whether this rig is simulated
    (the refusal) and the live mic-slot config (channel + threshold per slot). Deliberately not a
    real SceneEngine — constructing one starts render threads this test has no use for."""
    def __init__(self, simulated=True, cfg=None):
        self._simulated = simulated
        self._sim_devices = False
        self._mic_lights_cfg = cfg if cfg is not None else []


def _det(engine):
    """A real AudioTempoDetector. Its __init__ allocates shared memory and queues but starts no
    capture process, so this is the shipping object, not a stand-in."""
    return sl.AudioTempoDetector(None, engine)


def main():
    print("a real rig refuses to fake a desk")
    d = _det(_Eng(simulated=False))
    try:
        d.sim_desk_enable()
        ok, why = False, "it was allowed"
    except RuntimeError as exc:
        ok, why = True, str(exc)
    check("sim_desk_enable raises when the rig is not simulated", ok, why)
    check("...and sim_desk_set refuses for the same reason",
          _refuses(lambda: d.sim_desk_set(21, 900)))
    check("...and nothing was published", d.channel_levels == [] and d.mic_env[0] == 0.0)

    print("enabling publishes a desk the rest of the rig cannot tell from a real one")
    eng = _Eng(cfg=[{"channel": 21, "threshold": 400.0, "lights": [0, 6]}])
    d = _det(eng)
    d.sim_desk_enable(30)
    try:
        check("channel_levels reports the channel count it was given",
              len(d.channel_levels) == 30, str(len(d.channel_levels)))
        check("every channel starts silent", not any(d.channel_levels))
        check("slot 0 publishes the configured threshold, in raw units",
              d.mic_threshold[0] == 400.0, str(d.mic_threshold[0]))
        check("an unconfigured slot publishes no threshold", d.mic_threshold[1] == 0.0)
        check("nothing is open yet", d.mic_env[0] == 0.0)

        print("a level over the threshold opens that slot's gate, and only that slot")
        d.sim_desk_set(21, 900)
        check("channel 21's meter reads what was set", d.channel_levels[20] == 900.0,
              str(d.channel_levels[20]))
        check("slot 0 is open", d.mic_env[0] == 1.0, str(d.mic_env[0]))
        check("slot 0's raw peak is published for the meter", d.mic_level_raw[0] == 900.0)
        check("slot 1, pointed at nothing, stays shut", d.mic_env[1] == 0.0)
        check("no OTHER channel moved", sum(1 for v in d.channel_levels if v) == 1)

        print("a level under the threshold does not open it")
        d.sim_desk_off()
        d.sim_desk_enable(30)
        d.sim_desk_set(21, 399)
        check("399 against a threshold of 400 leaves the gate shut", d.mic_env[0] == 0.0,
              str(d.mic_env[0]))
        check("...but the meter still shows the level", d.channel_levels[20] == 399.0)

        print("on Dim the gate opens at half the threshold")
        d.sim_desk_off()
        d.sim_desk_enable(30)
        d.set_mic_threshold_scale(0.5)
        d.sim_desk_set(21, 250)
        check("250 against 400 opens while the scale is 0.5", d.mic_env[0] == 1.0,
              str(d.mic_env[0]))
        check("...and the published threshold is still the operator's own 400",
              d.mic_threshold[0] == 400.0, str(d.mic_threshold[0]))
        d.set_mic_threshold_scale(1.0)
        d.sim_desk_off()
        d.sim_desk_enable(30)
        d.sim_desk_set(21, 250)
        check("...and stays shut once the scale is back to 1", d.mic_env[0] == 0.0,
              str(d.mic_env[0]))

        print("the gate is the REAL ui24_audio._MicGate, not a copy")
        # Run the shipping gate by hand on the same inputs and demand the same answer. If the sim
        # desk ever grows its own arithmetic, these diverge and this check is what says so.
        ref = ui24_audio._MicGate()
        now = time.monotonic()
        ref.update(900.0, now, 400.0)
        d.sim_desk_off()
        d.sim_desk_enable(30)
        d.sim_desk_set(21, 900)
        check("value matches the shipping gate", d.mic_env[0] == ref.value,
              "%s vs %s" % (d.mic_env[0], ref.value))
        ref.update(900.0 * 0.8, now, 400.0)     # inside the hysteresis band
        d.sim_desk_set(21, 900 * 0.8)
        check("the hysteresis band matches it too", d.mic_env[0] == ref.value,
              "%s vs %s" % (d.mic_env[0], ref.value))

        print("the fake desk drives the silence clock too")
        # Without this shared.silent_for sits at its zero-init 0.0 forever, which reads as "sound
        # was heard this instant" -- so Auto Dim and Mic Light's tuning suppression are both
        # permanently told the band is playing, and neither branch can be exercised in --sim.
        d.sim_desk_off()
        d.sim_desk_enable(30)
        d.sim_desk_set(9, sl.AUDIO_SOUND_FLOOR + 1)
        check("a channel over the sound floor makes the room loud", d.silent_for == 0.0,
              "%.2fs" % d.silent_for)
        d.sim_desk_set(9, sl.AUDIO_SOUND_FLOOR - 1)
        time.sleep(0.05)
        d._sim_desk_publish()
        check("dropping under it starts the silence clock", d.silent_for > 0.0,
              "%.3fs after 50ms" % d.silent_for)
        check("...and it uses the rig's OWN sound floor, not a second definition",
              "AUDIO_SOUND_FLOOR" in open(os.path.join(
                  os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "stage_lighting.py"), encoding="utf-8").read().split(
                  "def _sim_desk_publish")[1][:1200])
        d.sim_desk_off()
        check("switching the desk off resets the clock rather than leaving it running",
              d.silent_for == 0.0, "%.2f" % d.silent_for)
        d.sim_desk_enable(30)

        print("re-pointing the slot mid-run needs nothing restarted")
        eng._mic_lights_cfg = [{"channel": 22, "threshold": 50.0, "lights": [0]}]
        d.sim_desk_set(22, 80)
        check("the gate follows the slot to its new channel", d.mic_env[0] == 1.0)
        check("and to its new threshold", d.mic_threshold[0] == 50.0)

        print("a channel outside the desk is refused, not silently ignored")
        check("channel 0 is refused", _refuses(lambda: d.sim_desk_set(0, 100), ValueError))
        check("channel 31 is refused", _refuses(lambda: d.sim_desk_set(31, 100), ValueError))

        print("switching it off leaves nothing behind for the next source to inherit")
        d.sim_desk_off()
        check("channel_levels is empty", d.channel_levels == [])
        check("every mic slot is blanked",
              not any(d.mic_env) and not any(d.mic_level_raw) and not any(d.mic_threshold))
    finally:
        d.sim_desk_off()

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


def _refuses(fn, exc=Exception):
    try:
        fn()
        return False
    except exc:
        return True


if __name__ == "__main__":
    sys.exit(main())
