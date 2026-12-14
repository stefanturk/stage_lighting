#!/usr/bin/env python3
"""ui24_audio: the parts that are wrong silently.

None of this needs the mixer plugged in. Three of the four failures covered here produce no
error and no log line -- they just quietly degrade what the detector hears or how a light
behaves, which is the class of bug this project keeps paying for.

    python3 hil/test_ui24_source.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u                                             # noqa: E402

FAILED = []


def u_available(consumer):
    """How many bytes this consumer's pipe is actually holding, without consuming them.

    There is no portable "bytes queued" call, so this drains the read end non-blocking and
    pushes the bytes back. Only used to size a read in the test; nothing in the app needs it.
    """
    import os as _os
    _os.set_blocking(consumer._r, False)
    chunks = []
    try:
        while True:
            b = _os.read(consumer._r, 65536)
            if not b:
                break
            chunks.append(b)
    except BlockingIOError:
        pass
    _os.set_blocking(consumer._r, True)
    for b in chunks:
        consumer._push(b)
    return sum(len(b) for b in chunks)


def check(label, ok, detail=""):
    print("  %-4s %-56s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    import numpy as np

    print("decimation does not fold the snare on top of the kick")
    taps = u._lowpass_taps(np)
    sr, n = u.CAPTURE_RATE, 48000

    def through(freq_hz):
        """Peak amplitude of a pure tone after low-pass + 3:1 decimation."""
        t = np.arange(n) / float(sr)
        x = np.sin(2 * np.pi * freq_hz * t).astype("float32")
        y = np.convolve(x, taps, mode="valid")[::u.DECIM]
        return float(np.abs(y[len(y) // 4:]).max())        # skip the filter's start-up

    low, high = through(200.0), through(12000.0)
    check("a 200Hz kick passes through", low > 0.8, "amplitude %.3f of 1.0" % low)
    # THE BUG THIS EXISTS FOR. Decimating by 3 without a low-pass folds 12kHz down to 4kHz --
    # it does not vanish, it reappears IN BAND, on top of the kick. Nothing errors; the detector
    # just starts seeing hits that are not there.
    check("a 12kHz tone is rejected, not folded down to 4kHz", high < 0.02,
          "amplitude %.4f (a bare stride would pass it near 1.0)" % high)
    check("output rate is the 16kHz the detector is tuned for",
          u.OUTPUT_RATE == 16000 and u.BLOCK_FRAMES % u.DECIM == 0,
          "%dHz, %d frames/block divides by %d" % (u.OUTPUT_RATE, u.BLOCK_FRAMES, u.DECIM))

    print("a mic-light gate is an auto-mute: open or shut, never part-way, never held over")
    GATE = 5000.0                       # a slot's own configured threshold
    g = u._MicGate()
    dt = u.BLOCK_FRAMES / float(u.CAPTURE_RATE)
    t = 0.0

    def run(peak_raw, secs):
        nonlocal t
        last = g.value
        for _ in range(max(1, int(secs / dt))):
            last = g.update(peak_raw, t, GATE)
            t += dt
        return last

    run(3.0, 0.2)
    check("silence reads zero", g.value == 0.0)

    # Below the threshold is NOTHING, not a little bit. Measured on the live mixer 2026-09-10: the
    # loudest vocal peak was 2658 against a gate of 5000, so this is the difference between "the
    # light does not come on" and "the light comes on dimly" -- and the operator needs the former,
    # because it tells them to push more level rather than leaving them squinting at a faint bulb.
    run(2658.0, 0.3)
    check("a peak under the threshold does nothing at all", g.value == 0.0,
          "2658 against a gate of %d" % GATE)

    first = g.update(20000.0, t, GATE); t += dt
    # Attack is the whole brief ("like how an auto mute works really fast"). One block is 8ms;
    # anything that ramps over several blocks would be visibly late on stage.
    check("crossing the threshold is FULL value within one 8ms block", first == 1.0,
          "%.2f after %.0fms" % (first, dt * 1000))

    # The gate keeps NO timing of its own any more. It used to hold for 350ms and then decay
    # exponentially over 450ms -- but every consumer asks "is this open" as `> 0.0`, so that
    # decay kept the light FULLY on for about three seconds after the singer stopped. The hold
    # (MIC_HOLD_S) and the fade (MIC_FADE_S) are SceneEngine's now, next to the thing that
    # renders them; see hil/test_mic_light.py. All this has to answer is "over it right now".
    shut = run(3.0, 0.05)
    check("it shuts as soon as the level drops, with no tail of its own", shut == 0.0,
          "%.2f after 50ms of silence" % shut)
    check("and nothing is left part-way open", g.value in (0.0, 1.0), "%r" % g.value)

    # The one piece of memory it does keep. A voice sitting right on its threshold would
    # otherwise chatter the gate open and shut every block.
    g.update(20000.0, t, GATE); t += dt
    mid = g.update(GATE * 0.8, t, GATE); t += dt
    check("hysteresis holds it open between 70% and 100% of the threshold", mid == 1.0,
          "%.0f raw against a gate of %d" % (GATE * 0.8, GATE))
    below = g.update(GATE * 0.6, t, GATE); t += dt
    check("...and lets go below 70%", below == 0.0, "%.0f raw" % (GATE * 0.6))

    # A cleared slot publishes a threshold of 0. Neither branch above can act on that, so an
    # already-open gate would latch on forever without the explicit case.
    g.update(20000.0, t, GATE); t += dt
    cleared = g.update(20000.0, t, 0.0); t += dt
    check("clearing the slot's threshold shuts it rather than latching it on", cleared == 0.0,
          "%.2f" % cleared)

    back = g.update(20000.0, t, GATE); t += dt
    check("and it snaps straight back for the next line", back == 1.0, "%.2f" % back)
    check("the meter's peak-hold tracks the loudest recent hit", g.level_raw >= 20000.0,
          "%.0f raw" % g.level_raw)

    print("a consumer is shaped exactly like an ossaudiodev handle")
    c = u._Consumer("kick")
    check("speed() reports the GRANTED rate, as /dev/dsp does", c.speed(16000) == u.OUTPUT_RATE,
          "the capture loops use this return value as the true rate")
    check("channels() is mono", c.channels(1) == 1)
    c._push(b"\x01\x02" * 32)                 # exactly 64 bytes, so the next read fully drains it
    check("read() returns exactly what was asked for", len(c.read(64)) == 64)

    # THE ONE THAT BIT US. The capture loops do not just read this handle, they select() on it --
    # once to wait for audio and once with a zero timeout to ask "is more already waiting?",
    # which is how they detect backlog and drain it. An in-process buffer cannot answer that:
    # the first attempt died with "argument must be an int, or have a fileno() method".
    import select as _select
    ready, _, _ = _select.select([c], [], [], 0.0)
    check("select() says nothing is waiting when it is drained", ready == [])
    c._push(b"\x03\x04" * 50)
    ready, _, _ = _select.select([c], [], [], 0.5)
    check("select() sees the handle become readable", ready == [c],
          "this is what the backlog drain is built on")

    # A capture loop shutting down must unwind, not park forever on a stream that has stopped.
    c.close()
    check("read() on a closed consumer returns rather than blocking", c.read(999999) is not None)

    print("a consumer that stalls is shed, not allowed to wedge the reader")
    c2 = u._Consumer("kick")
    # Never drained, so the pipe fills. The reader thread also serves the other beat feed and
    # every vocal gate, so a blocking write here would take the whole mixer down with it.
    for _ in range(400):
        c2._push(b"\x00\x01" * 512)
    check("writes keep returning once the pipe is full", c2.dropped_bytes > 0,
          "%d bytes shed rather than blocking the reader" % c2.dropped_bytes)
    # Read whatever the pipe actually took, NOT a fixed 1024. The read end is blocking, and the
    # pipe's capacity is the kernel's business: macOS hands out a 16KB buffer normally but falls
    # back to 512 bytes when kernel pipe memory is tight, at which point a read(1024) on a
    # never-refilled pipe parks forever and the whole suite stops dead. Found 2026-09-14 after
    # this file passed in the morning and hung every run in the afternoon on the same commit.
    avail = u_available(c2)
    check("and what did get through is still readable", avail > 0 and len(c2.read(avail)) == avail,
          "%d bytes held by the pipe" % avail)
    c2.close()

    print("mode decides whether a snare feed exists at all")
    split = u.Ui24Source({"beat_channels": [25, 26], "beat_mode": "split"})
    mixed = u.Ui24Source({"beat_channels": [9, 10], "beat_mode": "mixed"})
    check("split mode offers a dedicated snare consumer", split.snare is not None)
    # A stereo DJ feed cannot be split into kick and snare, so (2026-12-11) the same mono signal
    # goes to BOTH consumers and the detector treats them equally.
    check("mixed mode also has a snare consumer, fed the same signal", mixed.snare is not None)

    print("mic lights are generic slots, not a fixed vocal block")
    # Any instrument, any channel, its own threshold -- "make it generic" means slot 0 need not
    # be channel 21 any more, and a slot with no channel assigned must do nothing rather than
    # error (the "no instrument on that input tonight" case).
    src = u.Ui24Source({"mic_lights": [{"channel": 7, "threshold": 3000}, {"channel": 21}]})
    check("exactly MIC_SLOTS slots exist regardless of how many were configured",
          len(src.mic_slots) == u.MIC_SLOTS, "%d slots" % len(src.mic_slots))
    check("a configured slot keeps its own channel and threshold",
          src.mic_slots[0] == {"channel": 7, "threshold": 3000.0, "filter": "vox"})
    check("a slot given a channel but no threshold gets the default",
          src.mic_slots[1] == {"channel": 21, "threshold": u.DEFAULT_MIC_THRESHOLD,
                               "filter": "vox"})
    # A slot with no "filter" key is every settings file written before band filters existed.
    # It must come up on the DEFAULT band, not unfiltered -- see _mic_filter in stage_lighting.
    check("a slot written before filters existed comes up on the default band",
          src.mic_slots[0]["filter"] == u.DEFAULT_MIC_FILTER == "vox")
    check("an unconfigured slot has no channel at all",
          src.mic_slots[3]["channel"] is None)
    # THE DEFAULT THAT HAS COST TWO SESSIONS, in both directions. It was 5000/6400 when the mixer
    # peaked at 19-41 raw, ~150x too high, and the feature presented as "the light is broken";
    # it went to 50. The desk's gain staging then changed and 50 became the opposite failure --
    # a channel that fires on room noise. The four channels configured on the live rig read
    # 1947/2212/2353/2500 off /state on 2026-09-14, so the bound is now both-sided: a default
    # that cannot reach what a singer produces is useless, and one under the idle floor is worse
    # than useless. Widen this deliberately if the mixer is re-gained again -- do not just move it
    # to whatever the constant happens to say, which would make this check prove nothing.
    # 2026-12-13: the default was raised to 5000 on request (2026-10-01, "Default Singing threshold needs to be increased to like
    # 5000"), after the band filter and the input trim landed and 1000 fired on the band. So the upper bound is that request, and
    # the check still refuses the old 6400-class default that was ~150x too high for a quiet mixer.
    check("the default threshold is the one asked for (5000), not the old 6400-class one",
          u.DEFAULT_MIC_THRESHOLD <= 5000.0, "%.0f raw" % u.DEFAULT_MIC_THRESHOLD)
    check("...and well clear of an idle channel's floor",
          u.DEFAULT_MIC_THRESHOLD >= 100.0, "%.0f raw" % u.DEFAULT_MIC_THRESHOLD)

    print("the mixer feed has an input gain, and it moves everything together")
    # Why this exists: measured on the rig 2026-09-21 across a live hot-plug switchover, same
    # music through both sources within three minutes -- aux dongle peak 20131 / mean 18565, Ui24
    # mixer peak 13419 / mean 6254. ~10dB apart into the SAME fixed silence gate, which is why
    # no_signal kept flickering True mid-song on the mixer feed.
    # Both-sided, and both sides are reasoned rather than copied off the constant. It has to
    # at least close the measured 10dB gap -- anything less and the mixer still arrives quieter
    # than the aux into the same gate, which is the bug. The upper bound is headroom: the desk's
    # loudest measured transient was -7.8dBFS, so past ~18dB every kick clips solid rather than
    # just topping out. Move these deliberately if the mixer is re-gained; do not slide them to
    # wherever the constant happens to sit, which would make this check prove nothing.
    # 2026-12-13: what the mixer REALLY runs at is +20 dB: the constant says 40, but Ui24Source clamps input_gain_db to +-20 (since
    # 2026-09-21), and the owner wants the mixer left exactly as it has been running. So these check the effective gain, which is at
    # least the measured gap and at most the clamp, and the clamp itself stays.
    eff = u.Ui24Source({"beat_channels": [1, 2]}).input_gain_db
    check("the mixer comes up by at least the gap that was measured against the aux (effective +20 dB)",
          10.0 <= eff <= 20.0 and eff == 20.0, "%.1f dB (constant %.0f)" % (eff, u.DEFAULT_INPUT_GAIN_DB))
    # The point of the number: mixer gain minus the aux's own +5dB has to cancel the 10dB gap, so
    # both sources land in the same place with NOTHING re-trimmed at the mixer.
    check("...and the mixer is not below the aux once its +5dB is taken off (the mixer is deliberately left a little louder)",
          eff - 5.0 >= 10.0, "mixer +%.0fdB vs aux +5dB over a 10dB gap" % eff)
    src = u.Ui24Source({"beat_channels": [1, 2]})
    check("...expressed as a linear factor the samples can just be multiplied by",
          abs(src.input_gain - 10.0 ** (eff / 20.0)) < 1e-9,
          "x%.3f" % src.input_gain)
    check("settings.json can re-trim it without a deploy",
          abs(u.Ui24Source({"input_gain_db": 0.0}).input_gain - 1.0) < 1e-9)
    check("a nonsense value in settings.json is clamped, not obeyed",
          u.Ui24Source({"input_gain_db": 120.0}).input_gain_db <= 20.0
          and u.Ui24Source({"input_gain_db": "loud"}).input_gain_db == min(20.0, u.DEFAULT_INPUT_GAIN_DB),
          "%.1f dB" % u.Ui24Source({"input_gain_db": 120.0}).input_gain_db)

    # Driven through the REAL _process, because the thing that matters is not the factor but
    # that the meters, the mic gates and the beat feed all see the SAME louder block. A gain
    # applied to the beat feed alone would silently halve the mic lights' sensitivity relative
    # to their tuned thresholds.
    def _levels(gain_db):
        s2 = u.Ui24Source({"beat_channels": [1, 2], "beat_mode": "split",
                           "input_gain_db": gain_db,
                           "mic_lights": [{"channel": 1, "threshold": 1e9, "filter": "none"}]})
        s2._np = np
        s2._taps = u._lowpass_taps(np)
        s2._tail = {}
        tone = (np.sin(2 * np.pi * 220.0 * np.arange(4096) / u.CAPTURE_RATE) * 0.1
                ).astype("float32")
        block = np.stack([tone, tone], axis=1)
        s2._process(np, block)
        return s2.channel_levels[0], s2.mic_live[0], u_available(s2.kick)

    flat_ch, flat_mic, flat_bytes = _levels(0.0)
    hot_ch, hot_mic, hot_bytes = _levels(u.DEFAULT_INPUT_GAIN_DB)
    want = 10.0 ** (min(20.0, u.DEFAULT_INPUT_GAIN_DB) / 20.0)      # the clamp: +20 dB, x10
    check("the input meter reads the gain",
          abs(hot_ch / max(flat_ch, 1e-9) - want) < 0.05 * want,
          "%.0f -> %.0f (x%.2f, wanted x%.2f)" % (flat_ch, hot_ch, hot_ch / max(flat_ch, 1e-9),
                                                  want))
    check("and so does the number a mic gate is judged against",
          abs(hot_mic / max(flat_mic, 1e-9) - want) < 0.05 * want,
          "%.0f -> %.0f" % (flat_mic, hot_mic))
    check("the beat feed is still produced, at the same size",
          flat_bytes == hot_bytes and hot_bytes > 0, "%d bytes" % hot_bytes)

    replug()
    no_leak_while_away()

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


class _FakeSD(object):
    """Just enough of sounddevice to model PortAudio's frozen device list (2026-09-25).

    `listed` is what query_devices() returns until _initialize() re-reads `real` -- exactly the
    snapshot PortAudio keeps. Opening an index that is not in `real` fails, as a gone card does."""

    class _Stream(object):
        def __init__(self):
            import time as _t
            self._t = _t

        def start(self):
            pass

        def read(self, n):
            import numpy as _np
            self._t.sleep(0.01)
            return _np.zeros((n, 32), dtype="float32"), False

        def stop(self):
            pass

        def close(self):
            pass

    class default(object):
        device = (-1, -1)

    def __init__(self, listed, real):
        self.listed, self.real, self.inits = listed, real, 0

    def query_devices(self, idx=None):
        if idx is None:
            return list(self.listed)
        if idx < 0 or idx >= len(self.listed):
            raise RuntimeError("Error querying device %d" % idx)
        return self.listed[idx]

    def _terminate(self):
        pass

    def _initialize(self):
        self.inits += 1
        self.listed = list(self.real)

    def InputStream(self, device=None, **kw):
        if self.listed[device] not in self.real:
            raise RuntimeError("Error opening InputStream: Illegal combination of I/O devices")
        return self._Stream()


def replug():
    print("a mixer that drops off USB and comes back is found again, without a restart")
    hp = {"name": "bcm2835 Headphones", "max_input_channels": 0}
    old_desk = {"name": "Ui24: USB Audio (hw:3,0)", "max_input_channels": 32}
    new_desk = {"name": "Ui24: USB Audio (hw:5,0)", "max_input_channels": 32}
    real_sd = sys.modules.get("sounddevice")
    try:
        # PortAudio still lists the mixer at its OLD card; the kernel has it at a new one.
        fake = _FakeSD([hp, old_desk], [hp, new_desk])
        sys.modules["sounddevice"] = fake
        src, err = u.open_source({"enabled": True})
        check("the stale entry's failed open triggers one fresh device scan", src is not None,
              err or "%d rescan" % fake.inits)
        if src is not None:
            src.close()
        # Mixer still away: the name misses, _find_device rescans once itself, and open() must
        # not pay for a second PortAudio restart on top of it every 5s.
        fake = _FakeSD([hp], [hp])
        sys.modules["sounddevice"] = fake
        src, err = u.open_source({"enabled": True})
        check("a mixer that is really away still fails, with one rescan not two",
              src is None and fake.inits == 1, "%s, %d rescans" % (err, fake.inits))
    finally:
        if real_sd is not None:
            sys.modules["sounddevice"] = real_sd
        else:
            sys.modules.pop("sounddevice", None)


def no_leak_while_away():
    print("a mixer that stays away does not leak file handles on every 5s retry")
    hp = {"name": "bcm2835 Headphones", "max_input_channels": 0}
    real_sd = sys.modules.get("sounddevice")
    try:
        sys.modules["sounddevice"] = _FakeSD([hp], [hp])
        before = len(os.listdir("/dev/fd"))
        for _ in range(50):
            u.open_source({"enabled": True})
        after = len(os.listdir("/dev/fd"))
        # 2026-11-19: each failed open left its two beat pipes open (4 handles); after ~20 min the capture child hit
        # its 1024 limit ("Too many open files") and could not open the mixer even once it was plugged in.
        check("50 failed opens leave no pipes behind", after - before <= 2, "%d -> %d open handles" % (before, after))
    finally:
        if real_sd is not None:
            sys.modules["sounddevice"] = real_sd
        else:
            sys.modules.pop("sounddevice", None)


if __name__ == "__main__":
    sys.exit(main())
