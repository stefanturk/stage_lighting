#!/usr/bin/env python3
"""Mic Lights: the per-slot band filter (Vox / Toms / None).

THE BUG THIS EXISTS FOR. A mic light fired on the raw full-band peak of one mixer channel, so on
a loud stage the kick drum opened the singer's light as readily as the singer did. Each slot now
picks a band: "vox" (300-1500Hz plus a leak test), "toms" (80-400Hz), or "none" (the old
behaviour, byte for byte).

THE DESIGN MISTAKE THIS PINS. The vox leak test was first written as "the voice must be louder
than the low end" -- which would have shut the light every time the drummer hit the kick, because
a cardioid vocal mic hears plenty of kick. It is a LEAK test instead: open only if the vocal-band
reading is more than the low band could have seeped through the filter's skirt. The four cases
below are that table, and the last of them -- singing UNDERNEATH a much louder thump -- is the
one the wrong version broke.

No mixer, no numpy tricks, no rig: synthetic tones straight into _process.

    python3 hil/test_mic_filters.py
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u                                             # noqa: E402
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _src(np, slots):
    """A source primed to run _process with no mixer attached.

    open() is what normally installs the taps and the per-feed tail state; these tests drive
    _process directly, so they stand in for exactly that much of it and nothing else."""
    # Unity input gain on purpose: DEFAULT_INPUT_GAIN_DB exists to line the mixer up with the aux
    # dongle, and every absolute level asserted below was measured before it existed. Testing the
    # filters through a gain stage would only mean neither is pinned.
    src = u.Ui24Source({"beat_channels": [9, 10], "beat_mode": "split", "mic_lights": slots,
                        "input_gain_db": 0.0})
    src._np = np
    src._taps = u._lowpass_taps(np)
    src._tail = {}
    src._vox_taps = u._bandpass_taps(np, u.VOX_BAND_HZ[0], u.VOX_BAND_HZ[1],
                                     u.MIC_TAPS_16K, u.OUTPUT_RATE)
    src._toms_taps = u._bandpass_taps(np, u.TOMS_BAND_HZ[0], u.TOMS_BAND_HZ[1],
                                      u.MIC_TAPS_4K, u.MIC_RATE2)
    src._vox_low_taps = u._lowpass_taps(np, u.MIC_TAPS_4K, u.VOX_LOW_HZ, u.MIC_RATE2)
    src._aa2_taps = u._lowpass_taps(np, 33, u.MIC_ANTIALIAS2_HZ, u.OUTPUT_RATE)
    return src


def _tones(np, n_ch, ch, comps, block, phase_base=0.0):
    """One capture block carrying a sum of sine tones on `ch`.

    `comps` is [(freq_hz, peak_in_0..32767), ...]. `block` is the block INDEX, so consecutive
    calls produce a continuous waveform across block boundaries -- which is the only way to test
    that the filters carry their state (a filter restarted every 8ms puts a step edge at every
    seam, and a peak detector calls that a drum hit)."""
    data = np.zeros((u.BLOCK_FRAMES, n_ch), dtype="float32")
    t = (np.arange(u.BLOCK_FRAMES) + block * u.BLOCK_FRAMES) / float(u.CAPTURE_RATE)
    sig = np.zeros(u.BLOCK_FRAMES, dtype="float64")
    for f, peak in comps:
        sig += (peak / 32767.0) * np.sin(2.0 * math.pi * f * t + phase_base)
    data[:, ch - 1] = sig.astype("float32")
    return data


def _step(np, src, data, slot=0):
    """One block, reported as THAT BLOCK's own peak rather than the held one.

    mic_live bleeds off over LEVEL_HOLD_S of WALL CLOCK, and these tests run ~100x faster than
    real time -- eight hundred blocks arrive inside one hold window, so nothing ever decays and
    the very first block's filter-startup ramp would be reported as the steady-state level for
    the rest of the run. Zeroing the hold first makes each reading the block's own peak, which
    is the number the filters are actually being tested on. (On a real mixer the blocks arrive
    8ms apart and the hold does its job; that behaviour is pinned in test_mic_thresholds.)"""
    src.mic_live[slot] = 0.0
    src._process(np, data)
    return src.mic_live[slot]


def _settle(np, src, ch, comps, blocks=24, n_ch=32):
    """Feed a steady tone for a while and report the last block's level and gate.

    The warm-up is not padding: the vox filter is 255 taps at 16kHz, ~16ms of group delay, so
    the first blocks legitimately read low while the filter fills. A test that looked at block 0
    would be measuring the ramp, not the response."""
    lvl = 0.0
    for b in range(blocks):
        lvl = _step(np, src, _tones(np, n_ch, ch, comps, b))
    return lvl, src.mic[0]


def _response(np, filt, freqs, peak=8000.0):
    """Live level out of a slot on `filt` for each tone in `freqs`, as a fraction of `peak`."""
    out = {}
    for f in freqs:
        src = _src(np, [{"channel": 21, "threshold": 1.0, "filter": filt}])
        lvl, _ = _settle(np, src, 21, [(f, peak)])
        out[f] = lvl / peak
    return out


def main():
    import numpy as np

    print("the band-pass taps do what the constants claim")
    # Measured through the SHIPPING tap builder, not a re-derivation, so a change to the window
    # or the normalisation shows up here rather than on stage.
    vox = _response(np, "vox", [60, 150, 500, 900, 1200, 3000, 6000])
    check("vox passes 500Hz at full level", 0.9 <= vox[500] <= 1.1, "%.3f" % vox[500])
    check("...and 900Hz", 0.9 <= vox[900] <= 1.1, "%.3f" % vox[900])
    check("...and 1200Hz", 0.9 <= vox[1200] <= 1.1, "%.3f" % vox[1200])
    check("vox rejects a 60Hz kick fundamental by >40dB", vox[60] < 0.01, "%.5f" % vox[60])
    check("...and 150Hz", vox[150] < 0.01, "%.5f" % vox[150])
    check("vox rejects a 3kHz snare crack", vox[3000] < 0.01, "%.5f" % vox[3000])
    check("...and 6kHz hi-hat", vox[6000] < 0.01, "%.5f" % vox[6000])

    toms = _response(np, "toms", [60, 120, 250, 380, 800, 2000])
    check("toms passes 120Hz", 0.7 <= toms[120] <= 1.1, "%.3f" % toms[120])
    check("...and 250Hz at full level", 0.9 <= toms[250] <= 1.1, "%.3f" % toms[250])
    check("toms rejects 800Hz", toms[800] < 0.02, "%.5f" % toms[800])
    check("...and 2kHz", toms[2000] < 0.02, "%.5f" % toms[2000])

    print("the whole feature, in one comparison")
    # Same channel, same peak amplitude, same threshold. Only the FREQUENCY differs. Unfiltered
    # these two are indistinguishable -- that is exactly why the light fired on the drummer.
    voice = _src(np, [{"channel": 21, "threshold": 2000.0, "filter": "vox"}])
    _, v_gate = _settle(np, voice, 21, [(500.0, 9000.0)])
    thump = _src(np, [{"channel": 21, "threshold": 2000.0, "filter": "vox"}])
    _, t_gate = _settle(np, thump, 21, [(60.0, 9000.0)])
    check("a 500Hz voice at 9000 raw opens a vox gate", v_gate == 1.0)
    check("a 60Hz kick at the SAME 9000 raw does not", t_gate == 0.0)
    plain = _src(np, [{"channel": 21, "threshold": 2000.0, "filter": "none"}])
    _, p_gate = _settle(np, plain, 21, [(60.0, 9000.0)])
    check("...and on filter 'none' that same kick still does, as it always did", p_gate == 1.0)

    print("the leak test: all four cases from the design table")
    # Forced ON for this section rather than assumed: VOX_LOW_LEAK_TEST is an A/B switch meant
    # to be flipped on the rig, and these four cases have to stay pinned whichever way it ships.
    _was = u.VOX_LOW_LEAK_TEST
    u.VOX_LOW_LEAK_TEST = True
    a = _src(np, [{"channel": 21, "threshold": 500.0, "filter": "vox"}])
    _, a_gate = _settle(np, a, 21, [(500.0, 4000.0)])
    check("500Hz tone, quiet low band -> opens", a_gate == 1.0)

    b = _src(np, [{"channel": 21, "threshold": 100.0, "filter": "vox"}])
    b_lvl, b_gate = _settle(np, b, 21, [(60.0, 30000.0)])
    check("60Hz thump alone, very loud -> stays shut", b_gate == 0.0,
          "vox band read %.0f" % b_lvl)

    c = _src(np, [{"channel": 21, "threshold": 100.0, "filter": "vox"}])
    c_lvl, c_gate = _settle(np, c, 21, [(100.0, 30000.0)])
    check("100Hz thump alone, very loud -> stays shut", c_gate == 0.0,
          "vox band read %.0f" % c_lvl)

    # THE REGRESSION TEST FOR THE WRONG FRAMING. Under "the voice must beat the drums" this
    # singer -- 20x quieter than the kick, which is completely normal at a vocal mic -- would
    # have been gated off every time the drummer hit one.
    d = _src(np, [{"channel": 21, "threshold": 500.0, "filter": "vox"}])
    _, d_gate = _settle(np, d, 21, [(500.0, 1500.0), (60.0, 30000.0)])
    check("500Hz voice UNDERNEATH a 20x louder 60Hz kick -> still opens", d_gate == 1.0)

    print("VOX_LOW_LEAK_TEST = False is the plain band-pass, no second opinion")
    # The other half of the A/B. With the veto off nothing is ever rejected for being small
    # relative to the low band -- a loud enough thump CAN leak its way in, which is exactly the
    # trade being offered. Pinned so the switch cannot quietly stop meaning anything.
    u.VOX_LOW_LEAK_TEST = False
    off = _src(np, [{"channel": 21, "threshold": 100.0, "filter": "vox"}])
    off_lvl, off_gate = _settle(np, off, 21, [(60.0, 30000.0)])
    check("the same 60Hz thump now DOES open a sensitive gate", off_gate == 1.0,
          "vox band read %.0f against a threshold of 100" % off_lvl)
    off2 = _src(np, [{"channel": 21, "threshold": 2000.0, "filter": "vox"}])
    _, off2_gate = _settle(np, off2, 21, [(60.0, 9000.0)])
    check("...but the band-pass itself still does the heavy lifting", off2_gate == 0.0,
          "a realistic kick against a realistic threshold is still rejected")
    off3 = _src(np, [{"channel": 21, "threshold": 2000.0, "filter": "vox"}])
    _, off3_gate = _settle(np, off3, 21, [(500.0, 9000.0)])
    check("...and a voice still opens it", off3_gate == 1.0)
    u.VOX_LOW_LEAK_TEST = True

    print("VOX_LOW_LEAK_RATIO is consistent with the taps it was derived from")
    # The constant is the vox filter's worst-case leak from the low band, plus margin. Measure
    # the real leak through the shipping taps across that whole band and assert the constant
    # still clears it. Change the taps or the band edges and this fails HERE, instead of the rig
    # going quietly deaf mid-song.
    worst_f, worst = 0, 0.0
    for f in (40, 60, 80, 100, 120, 150, 180, 200):
        src = _src(np, [{"channel": 21, "threshold": 1.0, "filter": "vox"}])
        v_lvl, _ = _settle(np, src, 21, [(float(f), 20000.0)])
        leak = v_lvl / 20000.0
        if leak > worst:
            worst_f, worst = f, leak
    check("worst measured leak across the low band is under the constant",
          worst < u.VOX_LOW_LEAK_RATIO,
          "%.4f at %dHz vs ratio %.3f" % (worst, worst_f, u.VOX_LOW_LEAK_RATIO))
    check("...with at least 2x margin, so the test is not sitting on the line",
          worst * 2.0 < u.VOX_LOW_LEAK_RATIO,
          "margin %.1fx" % (u.VOX_LOW_LEAK_RATIO / max(worst, 1e-9)))

    print("filter 'none' is the old code path, unchanged")
    # 1001 rather than exactly 1000 on purpose: the block carries int16-scaled float32, so a
    # "1000" sample comes back as 999.99997 and the on-the-line case belongs to the gate's own
    # suite (test_mic_thresholds), which tests it without a float round trip in the way.
    for peak in (200.0, 999.0, 1001.0, 5000.0):
        old = _src(np, [{"channel": 21, "threshold": 1000.0, "filter": "none"}])
        data = np.zeros((u.BLOCK_FRAMES, 32), dtype="float32")
        data[:, 20] = peak / 32767.0
        _step(np, old, data)
        want = 1.0 if peak >= 1001.0 else 0.0
        check("a flat block at %5.0f raw gates exactly as it did before" % peak,
              old.mic[0] == want and abs(old.mic_live[0] - peak) < 1.0,
              "gate %.0f live %.0f" % (old.mic[0], old.mic_live[0]))

    print("block boundaries do not click")
    # A filter restarted at every 8ms seam ramps up from silence, and that step edge is what a
    # peak detector reports as a hit -- 125 phantom hits a second, forever. self._tail is what
    # stops it; this is the test that notices if it is ever dropped.
    for filt, freq in (("vox", 700.0), ("toms", 200.0)):
        src = _src(np, [{"channel": 21, "threshold": 1.0, "filter": filt}])
        peaks = []
        for b in range(40):
            peaks.append(_step(np, src, _tones(np, 32, 21, [(freq, 8000.0)], b)))
        steady = peaks[12:]
        spread = (max(steady) - min(steady)) / max(max(steady), 1e-9)
        check("a continuous %s tone is steady block to block (%s)" % (freq, filt),
              spread < 0.05, "spread %.1f%% over %d blocks" % (spread * 100.0, len(steady)))

    print("two slots on one channel share the decimation without disturbing each other")
    # The per-channel cache advances the filter state once per block. Reading it twice would
    # feed one of the two slots a block of audio the other already consumed.
    pair = _src(np, [{"channel": 21, "threshold": 1000.0, "filter": "vox"},
                     {"channel": 21, "threshold": 1000.0, "filter": "toms"}])
    for b in range(24):
        pair.mic_live[0] = pair.mic_live[1] = 0.0
        pair._process(np, _tones(np, 32, 21, [(700.0, 8000.0)], b))
    check("the vox slot hears the 700Hz tone", pair.mic[0] == 1.0,
          "%.0f raw" % pair.mic_live[0])
    check("the toms slot on the SAME channel does not", pair.mic[1] == 0.0,
          "%.0f raw" % pair.mic_live[1])

    print("the meter still tells the truth when the leak test vetoes")
    u.VOX_LOW_LEAK_TEST = True          # forced, like the leak section above
    veto = _src(np, [{"channel": 21, "threshold": 100.0, "filter": "vox"}])
    v_lvl, v_gate = _settle(np, veto, 21, [(60.0, 30000.0)])
    check("the gate is shut", v_gate == 0.0)
    check("...but the level is still published, so the slider stays tunable",
          veto._gates[0].level_raw > 0.0, "%.1f raw" % veto._gates[0].level_raw)
    u.VOX_LOW_LEAK_TEST = _was

    print("'filter' survives every place a slot dict gets rebuilt")
    # Four separate code paths narrow a slot to a fixed key set. A field missed in any one of
    # them is dropped silently -- and in set_mic_slots' case, silently ONLY mid-show.
    posted = [{"channel": 21, "threshold": 1500.0, "lights": [0], "enabled": True,
               "filter": "toms"}]
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng._mic_wake = __import__("threading").Event()
    sl.SceneEngine.set_mic_lights(eng, posted)
    check("set_mic_lights keeps it", eng._mic_lights_cfg[0].get("filter") == "toms",
          "%s" % (eng._mic_lights_cfg[0],))
    migrated = sl._migrate_mic_lights({"mic_lights": eng._mic_lights_cfg})
    check("_migrate_mic_lights keeps it across a restart",
          migrated[0].get("filter") == "toms")
    parsed = u._parse_mic_slots({"mic_lights": migrated})
    check("_parse_mic_slots hands it to the capture child",
          parsed[0]["filter"] == "toms", "%s" % (parsed[0],))

    sent = []

    class _Q(object):
        def put_nowait(self, item):
            sent.append(item)

    det = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)
    det.cmd_q = _Q()
    check("set_mic_slots carries it to the LIVE capture child, mid-show",
          sl.AudioTempoDetector.set_mic_slots(det, posted)
          and sent[0][1][0].get("filter") == "toms", "%s" % (sent and sent[0],))

    print("a bad filter name falls back to the default, never to unfiltered")
    for bad in (None, "", "vocals", "VOX", 7, {"a": 1}):
        got = u._parse_mic_slots({"mic_lights": [{"channel": 21, "filter": bad}]})[0]["filter"]
        check("%-8r becomes the default band, not 'none'" % (bad,),
              got == u.DEFAULT_MIC_FILTER == "vox", got)
    check("a slot with no filter key at all comes up on the default too",
          u._parse_mic_slots({"mic_lights": [{"channel": 21}]})[0]["filter"] == "vox")

    print("\n%s" % ("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
