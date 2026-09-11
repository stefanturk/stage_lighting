#!/usr/bin/env python3
"""ui24_audio: the parts that are wrong silently.

None of this needs the desk plugged in. Three of the four failures covered here produce no
error and no log line -- they just quietly degrade what the detector hears or how a light
behaves, which is the class of bug this project keeps paying for.

    python3 hil/test_ui24_source.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u                                             # noqa: E402

FAILED = []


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

    print("the vocal gate behaves like an auto-mute, not a VU meter")
    g = u._VoxGate(hold_s=0.35, release_s=0.45)
    dt = u.BLOCK_FRAMES / float(u.CAPTURE_RATE)
    t = 0.0

    def run(level_db, secs):
        nonlocal t
        last = g.value
        for _ in range(max(1, int(secs / dt))):
            last = g.update(level_db, t)
            t += dt
        return last

    run(-90.0, 0.2)
    check("silence reads zero", g.value == 0.0)
    first = g.update(-18.0, t); t += dt
    # Attack is the whole brief ("like how an auto mute works really fast"). One block is 8ms;
    # anything that ramps over several blocks would be visibly late on stage.
    check("a voice is at full value within ONE 8ms block", first > 0.8,
          "%.2f after %.0fms" % (first, dt * 1000))
    peak = g.value
    held = run(-90.0, 0.2)
    check("it holds through a gap between words", held >= peak * 0.99,
          "%.2f after 200ms of silence" % held)
    mid = run(-90.0, 0.1)        # 300ms of silence total, still inside the 350ms hold
    check("...and still holds to the end of the hold window", mid >= peak * 0.99,
          "%.2f at 300ms, hold is %.0fms" % (mid, g.hold_s * 1000))
    just_after = run(-90.0, 0.12)   # 420ms total: past the hold, decay must have begun
    check("decay begins once the hold expires, not before", just_after < peak * 0.99,
          "%.2f at 420ms" % just_after)
    late = run(-90.0, 1.2)
    check("then decays once they have actually stopped", late < peak * 0.2,
          "%.2f after ~1.6s of silence" % late)
    back = g.update(-18.0, t); t += dt
    check("and snaps straight back for the next line", back > 0.8, "%.2f" % back)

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
    # every vocal gate, so a blocking write here would take the whole desk down with it.
    for _ in range(400):
        c2._push(b"\x00\x01" * 512)
    check("writes keep returning once the pipe is full", c2.dropped_bytes > 0,
          "%d bytes shed rather than blocking the reader" % c2.dropped_bytes)
    check("and what did get through is still readable", len(c2.read(1024)) == 1024)
    c2.close()

    print("mode decides whether a snare feed exists at all")
    split = u.Ui24Source({"beat_channels": [25, 26], "beat_mode": "split"})
    mixed = u.Ui24Source({"beat_channels": [9, 10], "beat_mode": "mixed"})
    check("split mode offers a dedicated snare consumer", split.snare is not None)
    # A stereo DJ feed cannot be split into kick and snare. Returning no snare device makes the
    # detector take its EXISTING single-dongle fallback and derive the snare from the kick
    # buffer -- the mixed case needs no new detection code because of this.
    check("mixed mode offers none, so the detector uses its own fallback", mixed.snare is None)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
