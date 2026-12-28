#!/usr/bin/env python3
"""Mic Lights: every channel gets its OWN threshold, and it can move mid-show.

The old Vox Lights mechanism opened at one global -42dB (~260 raw) for every vocal channel at
once. Channel 21 on this mixer peaks at 19-41 raw with someone singing into it -- live-measured
twice, 2026-09-11 and 2026-09-12 -- so a shared threshold either never fires for the quiet
channel or fires constantly for the loud one. There is no single number that works, which is
the whole reason this feature exists.

None of this needs the mixer plugged in.

    python3 hil/test_mic_thresholds.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u                                             # noqa: E402
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-56s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _src(np, slots, **kw):
    """A source primed to run _process without a mixer attached.

    open() is what normally installs the filter taps and per-feed tail state; these tests drive
    _process directly so they have to stand in for that much of it, and nothing else."""
    # Every slot here defaults to filter "none" unless it says otherwise. These tests are about
    # the THRESHOLD -- what opens a gate and what shuts it -- and they feed DC blocks, which any
    # band filter correctly rejects entirely. Band behaviour has its own suite
    # (hil/test_mic_filters.py); mixing the two would only mean neither is pinned.
    slots = [dict(sl, **({} if "filter" in sl else {"filter": "none"})) for sl in slots]
    # Unity input gain on purpose: DEFAULT_INPUT_GAIN_DB exists to line the mixer up with the aux
    # dongle, and every absolute level asserted below was measured before it existed. Testing the
    # filters through a gain stage would only mean neither is pinned.
    cfg = {"beat_channels": [9, 10], "beat_mode": "split", "mic_lights": slots,
           "input_gain_db": 0.0}
    cfg.update(kw)
    src = u.Ui24Source(cfg)
    src._np = np
    src._taps = u._lowpass_taps(np)
    src._tail = {}
    _install_mic_taps(np, src)
    return src


def _install_mic_taps(np, src):
    """What open() normally does for the band filters; these tests never call open()."""
    src._vox_taps = u._bandpass_taps(np, u.VOX_BAND_HZ[0], u.VOX_BAND_HZ[1],
                                     u.MIC_TAPS_16K, u.OUTPUT_RATE)
    src._toms_taps = u._bandpass_taps(np, u.TOMS_BAND_HZ[0], u.TOMS_BAND_HZ[1],
                                      u.MIC_TAPS_4K, u.MIC_RATE2)
    src._vox_low_taps = u._lowpass_taps(np, u.MIC_TAPS_4K, u.VOX_LOW_HZ, u.MIC_RATE2)
    src._aa2_taps = u._lowpass_taps(np, 33, u.MIC_ANTIALIAS2_HZ, u.OUTPUT_RATE)


def _block(np, n_ch, levels):
    """One capture block: {channel number -> peak in 0..32767} -> a float32 frame array.

    Shaped exactly like what sounddevice hands _process (frames x channels, +-1.0 floats), so
    these tests exercise the real per-channel indexing rather than a stand-in for it."""
    data = np.zeros((u.BLOCK_FRAMES, n_ch), dtype="float32")
    for ch, peak in levels.items():
        data[:, ch - 1] = float(peak) / 32767.0
    return data


def main():
    import numpy as np

    dt = u.BLOCK_FRAMES / float(u.CAPTURE_RATE)

    print("each slot carries its own threshold, not one shared with every other channel")
    # THE BUG THIS EXISTS FOR. Channel 21 is a quiet vocal mic (peaks ~30 raw); channel 9 is a
    # hot line feed (peaks ~3700). Under one global gate, whichever number you pick is wrong for
    # the other channel -- and it fails SILENTLY, as a light that just never comes on.
    src = _src(np, [{"channel": 21, "threshold": 25.0},
                {"channel": 9, "threshold": 3000.0}])
    src.on_levels = None
    src._process(np, _block(np, 32, {21: 30.0, 9: 500.0}))
    check("a quiet mic at 30 raw opens its own 25 gate", src.mic[0] == 1.0,
          "slot 0 = %.2f" % src.mic[0])
    # 500 is far above slot 0's threshold and far below slot 1's. A shared gate cannot tell
    # these two apart at all.
    check("...while a hot channel at 500 stays shut against its 3000 gate", src.mic[1] == 0.0,
          "slot 1 = %.2f" % src.mic[1])
    check("each slot publishes the threshold it actually used",
          src._gates[0].open_raw == 25.0 and src._gates[1].open_raw == 3000.0,
          "%.0f / %.0f" % (src._gates[0].open_raw, src._gates[1].open_raw))

    print("a slot with no channel assigned is config, not an error")
    quiet = _src(np, [{"channel": None, "threshold": 25.0}])
    quiet._process(np, _block(np, 32, {21: 30000.0}))
    check("an unassigned slot lights nothing however loud the room is", quiet.mic[0] == 0.0)
    check("and every slot exists regardless of how few were configured",
          len(quiet.mic_slots) == u.MIC_SLOTS, "%d slots" % len(quiet.mic_slots))

    print("the gate does not chatter for a signal sitting right on the line")
    # A bare threshold flickers a light on and off several times a second for anyone whose level
    # straddles it -- which on stage reads as a broken light, not as a tuning problem.
    g = u._MicGate()
    t = 0.0
    g.update(1000.0, t, 1000.0); t += dt          # opens exactly on the line
    check("it opens at the threshold, not above it", g.value == 1.0)
    # A level that has dropped BELOW the open threshold but is plainly still live -- someone
    # holding a note more softly than they started it. 800 against a gate of 1000 sits under the
    # line but well over the 70% close point. Hysteresis is the ONLY memory this gate keeps now
    # (the timed hold moved to SceneEngine.MIC_HOLD_S), so it is the only thing that can be
    # holding the light up here.
    flips = 0
    prev = g.value
    for _ in range(400):                           # ~3.2s, ~9x the hold window
        g.update(800.0, t, 1000.0)
        t += dt
        if (g.value > 0.5) != (prev > 0.5):
            flips += 1
        prev = g.value
    check("a level that dips under the line but stays live never drops it", flips == 0,
          "%d transitions over 3.2s at 80%% of the threshold" % flips)
    check("...and it is genuinely open, not part-way", g.value == 1.0, "%.3f" % g.value)
    # It must still SHUT below the close point, or hysteresis has become a latch.
    for _ in range(300):
        g.update(600.0, t, 1000.0)
        t += dt
    check("but dropping under the close point does shut it", g.value == 0.0, "%.3f" % g.value)

    print("channel and threshold can be re-aimed mid-show without a restart")
    live = _src(np, [{"channel": 21, "threshold": 25.0}])
    live._process(np, _block(np, 32, {21: 30.0}))
    check("it is lit before the edit", live.mic[0] == 1.0)
    # Re-point at a different channel entirely. The gate object must SURVIVE -- replacing it
    # would drop a light that happened to be mid-hold at the instant of the edit, which on
    # stage reads as a glitch rather than as a config change.
    gate_before = live._gates[0]
    live.set_mic_slots([{"channel": 9, "threshold": 3000.0, "filter": "none"}]
                       + [{"channel": None, "threshold": 50.0, "filter": "none"}] * 3)
    check("the gate object survives the edit", live._gates[0] is gate_before)
    check("the new channel and threshold are in place",
          live.mic_slots[0] == {"channel": 9, "threshold": 3000.0, "filter": "none"})
    # The surviving gate carries its OPEN state across the edit on purpose -- replacing it would
    # drop a lit light at the instant of a config change, which on stage reads as a glitch. What
    # it must not carry is the old channel's ability to keep it open.
    live._process(np, _block(np, 32, {21: 30000.0, 9: 100.0}))
    check("the old channel can no longer re-open it, however loud it gets",
          live._gates[0]._gate is False, "ch21 at 30000 raw")
    live._process(np, _block(np, 32, {9: 5000.0}))
    check("and the new one does", live.mic[0] == 1.0)

    print("opening the stream asks for enough channels to cover the mics AND the beat")
    wide = _src(np, [{"channel": 30, "threshold": 50.0}])
    chans = [s["channel"] for s in wide.mic_slots if s["channel"] is not None]
    check("a mic on channel 30 raises the channel count the stream needs",
          max(wide.beat_channels + chans) == 30, "need %d" % max(wide.beat_channels + chans))
    none_cfg = _src(np, [{"channel": None, "threshold": 50.0}])
    nchans = [s["channel"] for s in none_cfg.mic_slots if s["channel"] is not None]
    # max() of an empty list raises -- with every slot unassigned this is the ONLY thing
    # standing between a blank mic config and a source that cannot open at all.
    check("with no mics assigned it falls back to the beat channels alone",
          (max(none_cfg.beat_channels + nchans) if nchans else max(none_cfg.beat_channels)) == 10)

    print("a gate that has released reads EXACTLY zero, not almost zero")
    # THE BUG THIS EXISTS FOR, found live 2026-09-12. The release used to be an exponential
    # decay, so `value` approached zero without ever arriving -- and the engine's hold test is
    # `env[slot] > 0.0`. A mic light therefore came on at the first hit and NEVER released:
    # /state showed mic_env 0.0 (rounded for display) while mic_held still listed every light,
    # 15s into a silent room. Nothing errored; the stage just stayed lit.
    #
    # 2026-09-13: the decay is gone entirely rather than snapped to zero below an epsilon -- the
    # gate now answers only "over the threshold right now", and the hold and the fade belong to
    # SceneEngine. This check stays because the INVARIANT is what mattered, not the mechanism:
    # every consumer asks `> 0.0`, so anything between 0 and 1 is a light nobody can release.
    g3 = u._MicGate()
    t3 = 0.0
    g3.update(5000.0, t3, 1000.0)
    t3 += dt
    seen3 = set()
    for _ in range(int(6.0 / dt)):                 # 6s of silence
        g3.update(0.0, t3, 1000.0)
        seen3.add(g3.value)
        t3 += dt
    check("value is exactly 0.0 once released, so `> 0.0` means held",
          g3.value == 0.0, "%r" % g3.value)
    check("...and it never passed through an in-between value on the way",
          seen3 == {0.0}, "%s" % sorted(seen3))

    print("an older settings file is converted, not silently ignored")
    # The failure mode of ignoring an old shape is invisible: the lights just never come on
    # again after an update, with nothing logged and nothing wrong-looking in the config.
    conv = sl._migrate_mic_lights({"vox_channels": [21, 22, 23, 24],
                                   "vox_lights": {"21": [0, 6, 8, 9]}})
    check("a Vox Lights file becomes a mic slot on the same channel",
          len(conv) == 1 and conv[0]["channel"] == 21 and conv[0]["lights"] == [0, 6, 8, 9],
          "%s" % conv)
    # The old global gate was -42dB ~= 260 raw, ABOVE what this desk's vocal channels reach.
    # Carrying it across would reproduce the exact "the light is broken" report this feature
    # exists to end, so a converted slot takes the in-range default instead.
    check("it does NOT inherit the old out-of-range global threshold",
          conv[0]["threshold"] == u.DEFAULT_MIC_THRESHOLD, "%.0f raw" % conv[0]["threshold"])
    check("a channel nobody was assigned to makes no slot",
          sl._migrate_mic_lights({"vox_channels": [21, 22], "vox_lights": {}}) == [])
    kept = sl._migrate_mic_lights({"mic_lights": [{"channel": 9, "threshold": 3000, "lights": [1]}],
                                   "vox_lights": {"21": [0]}})
    # "enabled" is filled in because a file predating the per-slot switch has to come up ARMED
    # -- see hil/test_mic_light.py. Everything the operator actually set is carried across
    # untouched.
    check("a file already on the new shape keeps everything it set",
          kept == [{"channel": 9, "threshold": 3000.0, "lights": [1], "enabled": True,
                    "filter": "vox", "vox_level": None, "band_level": None}],
          "%s" % kept)

    print("the engine inverts slots to a per-device lookup the render path can use")
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng._mic_wake = threading.Event()
    table = sl.SceneEngine.set_mic_lights(eng, [
        {"channel": 21, "threshold": 25.0, "lights": [0, 6]},
        {"channel": 9, "threshold": 3000.0, "lights": [6, 7]}])
    check("a device driven by two slots lists both", sorted(table.get(6, [])) == [0, 1],
          "%s" % table)
    check("a device driven by one lists one", table.get(0) == [0] and table.get(7) == [1])
    check("a device driven by none is absent rather than empty", 3 not in table)

    print("a finger and a mic can hold lights at the same time")
    # set_highlight owns the WHOLE held set. If the two sources each wrote it directly, the next
    # /highlight poll from the iPad would erase every mic-lit device, and a mic gate closing
    # would drop whatever the operator had a finger on. Both symptoms look like flickering
    # hardware rather than like a bug in here.
    eng2 = sl.SceneEngine.__new__(sl.SceneEngine)
    eng2._mic_held = set()
    eng2._ui_highlight = set()
    pushed = []
    eng2.set_highlight = lambda idx, roll_step=None, mic_devs=(): pushed.append(sorted(idx))

    eng2._mic_held = {0, 6}
    sl.SceneEngine.set_ui_highlight(eng2, [3])
    check("the operator's hold does not erase the mic's", pushed[-1] == [0, 3, 6], "%s" % pushed[-1])
    eng2._mic_held = set()
    sl.SceneEngine._apply_highlight_union(eng2)
    check("the mic releasing does not drop the operator's", pushed[-1] == [3], "%s" % pushed[-1])
    sl.SceneEngine.set_ui_highlight(eng2, [])
    check("and letting go releases everything", pushed[-1] == [])

    print("the poll loop parks when there is nothing to watch")
    # An idle loop waking 100x/second cost this box most of a core once already (tapchase and
    # pulsedelay, 2026-09-09). A rig with no mic light configured must not pay for the feature.
    eng3 = sl.SceneEngine.__new__(sl.SceneEngine)
    eng3._mic_stop = threading.Event()
    eng3._mic_wake = threading.Event()
    eng3._mic_held = set()
    eng3._mic_lights = {}
    eng3._mic_release_at = {}
    eng3._mic_tuning_until = 0.0        # nobody has the Mic Light panel open
    eng3.mic_light_enabled = True
    eng3.current = "disco"
    eng3.audio_tempo = type("T", (), {"mic_env": [0.0] * 8})()
    eng3._apply_highlight_union = lambda mic_touched=(): None
    waits = []
    eng3._mic_wake.wait = lambda t: (waits.append(t), eng3._mic_stop.set())[0]

    sl.SceneEngine._mic_light_loop(eng3)
    check("nothing configured -> the slow idle poll", waits == [sl.MIC_IDLE_POLL_S],
          "%s" % waits)

    waits.clear(); eng3._mic_stop.clear()
    eng3._mic_lights = {0: [0]}
    sl.SceneEngine._mic_light_loop(eng3)
    check("a configured mic light -> the fast poll", waits == [sl.MIC_POLL_S], "%s" % waits)

    waits.clear(); eng3._mic_stop.clear()
    eng3.current = "off"
    sl.SceneEngine._mic_light_loop(eng3)
    check("the Off scene keeps listening: a mic light works there too (2026-12-28)",
          waits == [sl.MIC_POLL_S], "%s" % waits)

    waits.clear(); eng3._mic_stop.clear()
    eng3.current = "disco"; eng3.mic_light_enabled = False
    sl.SceneEngine._mic_light_loop(eng3)
    check("and so does switching the feature off", waits == [sl.MIC_IDLE_POLL_S], "%s" % waits)

    # Parking is only safe if arming wakes it. set_mic_lights must set the event, or configuring
    # a mic light would sit dead for up to half a second before anything happened.
    eng4 = sl.SceneEngine.__new__(sl.SceneEngine)
    eng4._mic_wake = threading.Event()
    sl.SceneEngine.set_mic_lights(eng4, [{"channel": 21, "threshold": 25.0, "lights": [0]}])
    check("configuring a mic light wakes the parked loop at once", eng4._mic_wake.is_set())

    # -- the input meter must show what the GATE sees, not one block in ten ------------------
    #
    # The UI polls channel_levels ~30 times a second; _process runs ~125 times a second. A bare
    # per-block peak therefore shows the operator a randomly chosen minority of blocks, and the
    # loud ones -- the ones that decide whether the gate opens -- are exactly what gets dropped.
    # Live on 2026-09-12 that read as "the threshold is a bit low and the light fires randomly":
    # the bar said 5-45 while the gate was handed 4407 off the same channel.
    class _Clock(object):
        def __init__(self): self.t = 1000.0
        def monotonic(self): return self.t

    clk = _Clock()
    real_time = u.time
    u.time = clk
    try:
        src = _src(np, [{"channel": 21, "threshold": 30.0}])
        src.channel_levels = [0.0] * 24
        src._process(np, _block(np, 24, {21: 4000}))
        peak_seen = src.channel_levels[20]
        clk.t += 0.033                                   # one UI frame later, signal gone quiet
        src._process(np, _block(np, 24, {21: 5}))
        held = src.channel_levels[20]
        check("a transient is still on the meter one UI frame later",
              held > 1000.0, "peak %.0f -> %.0f after 33ms" % (peak_seen, held))

        clk.t += u.LEVEL_HOLD_S                          # and well after the hold, it is gone
        src._process(np, _block(np, 24, {21: 5}))
        check("the meter falls back to the live level once the hold expires",
              src.channel_levels[20] < 10.0, "%.1f" % src.channel_levels[20])

        # The hold must never REPLACE the live reading upward: a channel that gets louder has to
        # show the new peak immediately, or the bar lags the thing being tuned.
        src._process(np, _block(np, 24, {21: 900}))
        check("a louder block shows immediately, no attack lag",
              abs(src.channel_levels[20] - 900.0) < 2.0, "%.1f" % src.channel_levels[20])

        # Channels are held independently -- a loud kick must not prop up a quiet mic's bar.
        src2 = _src(np, [{"channel": 21, "threshold": 30.0}])
        src2._process(np, _block(np, 24, {9: 9000, 21: 4}))
        check("the hold is per channel", src2.channel_levels[20] < 10.0,
              "ch21 %.1f while ch9 %.0f" % (src2.channel_levels[20], src2.channel_levels[8]))
    finally:
        u.time = real_time

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
