#!/usr/bin/env python3
"""A replugged USB interface must come back without restarting the app.

Two separate latches used to make an unplug permanent, and neither one logged anything:

  1. AudioTempoDetector._ui24_tried was set on the first attempt and never cleared, so a mixer
     that was not up yet at boot was gone for the life of the process.
  2. A source that opened fine and then died (cable pulled) left Ui24Source._run() raising on
     every read against a sounddevice handle bound to a device index that no longer exists.
     Nothing rebuilt it, so replugging the cable did nothing.

The danger in fixing this is the opposite failure: rebuilding the source on every hiccup, which
tears down a working feed mid-show. So the grace window is tested in both directions -- it must
hold through a blip and must fire on a real unplug.

No hardware needed.

    python3 hil/test_ui24_selfheal.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _FakeShared(object):
    """The shared-memory block, to the extent _ui24_source() touches it.

    The mic/channel arrays are here because tearing a mixer down BLANKS them (see
    _zero_desk_levels): a stub that does not carry them would make this file fail for a reason
    that has nothing to do with what it tests, and a stub that silently absorbed the writes
    would hide whether the blanking happened at all."""

    def __init__(self):
        self.vox_env = [0.0] * 8
        self.vox_level_raw = [0.0] * 8
        self.vox_gate = 0.0
        self.mic_env = [0.0] * 8
        self.mic_level_raw = [0.0] * 8
        self.mic_live_raw = [0.0] * 8
        self.channel_levels = [0.0] * 32
        self.channel_count = 0


class _FakeSrc(object):
    """Stands in for a Ui24Source: only the attributes _ui24_source() actually touches."""
    opened = 0

    def __init__(self):
        _FakeSrc.opened += 1
        self.serial = _FakeSrc.opened
        self.error = None
        self.closed = False
        self.feeds_closed = False
        self.stall = False
        self.on_mic = None
        self.beat_channels, self.beat_mode = [9, 10], "split"
        self.mic_slots = [{"channel": 21, "threshold": 25.0}]

    def stalled(self, limit_s):
        return self.stall

    def close(self):
        self.closed = True


def _detector(opens_ok=True):
    """A bare _AudioCaptureWorker with just the fields _ui24_source() reads, and ui24_audio's
    open_source stubbed so no hardware is touched."""
    d = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    d._ui24_lock = threading.RLock()   # set by __init__, bypassed here
    d._ui24 = None
    d._ui24_next_try = 0.0
    d._ui24_error_since = None
    d._ui24_tried = False       # the field the OLD one-shot latch used; set so this test runs
                                # against pre-fix code and FAILS there rather than erroring out
    d.ui24_cfg = {"enabled": True}
    d.shared = _FakeShared()

    import ui24_audio
    ui24_audio.open_source = (lambda cfg: (_FakeSrc(), None)) if opens_ok \
        else (lambda cfg: (None, "no such device"))
    return d


def main():
    print("a failed open is retried, not latched forever")
    _FakeSrc.opened = 0
    d = _detector(opens_ok=False)
    check("a mixer that is not there yet opens nothing", d._ui24_source() is None)
    check("...and is not re-probed on the very next poll", d._ui24_source() is None,
          "inside the %.0fs cooldown" % sl.AUDIO_UI24_RETRY_S)

    # The whole point of the fix: once the cooldown lapses it tries AGAIN, for the life of the
    # process. The old code never reached this line.
    d._ui24_next_try = time.monotonic() - 0.01
    import ui24_audio
    ui24_audio.open_source = lambda cfg: (_FakeSrc(), None)
    src = d._ui24_source()
    check("...but IS retried once the cooldown lapses", src is not None,
          "the mixer came up late and was picked up")
    check("a healthy source is handed back as-is", d._ui24_source() is src)

    print("a live source that dies is rebuilt")
    _FakeSrc.opened = 0
    d = _detector()
    src = d._ui24_source()
    check("opens once", src is not None and _FakeSrc.opened == 1)

    src.error = "PortAudioError: device unavailable"
    check("the first sighting of an error does NOT rebuild", d._ui24_source() is src,
          "the grace clock starts instead")
    check("...and still does not, inside the grace window", d._ui24_source() is src)

    # Rewind the clock rather than sleeping: the test must not take AUDIO_UI24_DEAD_S seconds.
    d._ui24_error_since -= sl.AUDIO_UI24_DEAD_S + 0.01
    rebuilt = d._ui24_source()
    check("a sustained error rebuilds the source", rebuilt is not None and rebuilt is not src,
          "held %.0fs first" % sl.AUDIO_UI24_DEAD_S)
    check("...and the dead one is closed, not leaked", src.closed,
          "a leaked sounddevice handle keeps the device busy on replug")
    check("...immediately, not after another cooldown", _FakeSrc.opened == 2)

    print("a hiccup must NOT tear down a working feed")
    _FakeSrc.opened = 0
    d = _detector()
    src = d._ui24_source()
    src.error = "one bad block"
    d._ui24_source()                       # starts the grace clock
    src.error = None                       # Ui24Source._run clears it on the next good block
    check("a recovered source is kept", d._ui24_source() is src and _FakeSrc.opened == 1)
    check("...and its grace clock is reset", d._ui24_error_since is None,
          "otherwise the NEXT blip would rebuild instantly")

    print("Ui24Source clears .error itself on a good block")
    # Without this the clearing above never happens on the real class, and every source dies
    # 3s after its first transient read error.
    import threading

    import numpy as np

    import ui24_audio as u

    class _Stream(object):
        """One bad read, then good ones -- the shape of a hiccup, not an unplug."""
        def __init__(self):
            self.reads = 0

        def read(self, n):
            self.reads += 1
            if self.reads == 1:
                raise RuntimeError("input overflowed")
            return np.zeros((n, 1), dtype="float32"), False

    live = u.Ui24Source.__new__(u.Ui24Source)

    live._mic_volume_was = None      # set by __init__; a bare instance needs it for close()
    live._np = np
    live._stop = threading.Event()
    live._stream = _Stream()
    live.error = None
    seen = []

    def _proc(np_, data):
        seen.append(len(data))
        if len(seen) >= 3:
            live._stop.set()
    live._process = _proc

    live._run()
    check("a bad read sets .error", live._stream.reads > 1, "%d reads" % live._stream.reads)
    check("...and a later good block clears it", live.error is None,
          "latched .error would kill every source 3s after its first blip")
    check("...and the loop kept processing", len(seen) >= 3, "%d blocks" % len(seen))

    print("a source whose reads simply stop is rebuilt (2026-11-30: PortAudio spun on the dead card, read() never raised)")
    # The trap: after the mixer vanished, stream.read() blocked forever instead of raising, so .error stayed None, every health signal
    # said "working", and the show sound (and the lights' beat) stayed dead until the app was restarted.
    _FakeSrc.opened = 0
    d = _detector()
    src = d._ui24_source()
    check("a source still delivering blocks is kept", d._ui24_source() is src and _FakeSrc.opened == 1)
    src.stall = True
    rebuilt = d._ui24_source()
    check("a source with no block for the stall limit is rebuilt", rebuilt is not None and rebuilt is not src and _FakeSrc.opened == 2)
    check("...and the stuck one is closed", src.closed)

    print("Ui24Source knows its own reads stopped")
    st = u.Ui24Source.__new__(u.Ui24Source)
    st._mic_volume_was = None      # set by __init__; a bare instance needs it for close()
    st._closed = False
    st.last_block_at = time.monotonic()
    check("a fresh block is not a stall", not st.stalled(3.0))
    st.last_block_at = time.monotonic() - 3.5
    check("3.5 s with no block is a stall", st.stalled(3.0))
    st._closed = True
    check("a source already closed is not reported again", not st.stalled(3.0))

    print("closing a source whose stream will not stop does not hang the capture child")
    gate = threading.Event()

    class _Stuck(object):
        def stop(self):
            gate.wait(30)
        close = stop

    cl = u.Ui24Source.__new__(u.Ui24Source)

    cl._mic_volume_was = None      # set by __init__; a bare instance needs it for close()
    cl._close_lock = threading.Lock()
    cl._closed = False
    cl._stop = threading.Event()
    cl._thread = None
    cl.kick = cl.snare = None
    cl._stream = _Stuck()
    t0 = time.monotonic()
    cl.close()
    took = time.monotonic() - t0
    gate.set()
    check("close() returns while PortAudio is stuck", took < 5.0, "%.1fs" % took)

    print("a closed beat feed is rebuilt even though the source looks healthy")
    # The trap this covers: the reader thread is fine and .error is None, so every health signal
    # says "working" while both capture loops spin on a closed pipe. Seen live 2026-09-12 after
    # the 60s silence self-heal closed the consumer on a mixer that was playing the whole time.
    _FakeSrc.opened = 0
    d = _detector()
    src = d._ui24_source()
    src.feeds_closed = True
    rebuilt = d._ui24_source()
    check("a closed feed rebuilds despite error being None", rebuilt is not src and rebuilt is not None,
          "%d opens" % _FakeSrc.opened)
    check("...with no grace period at all", _FakeSrc.opened == 2,
          "a pipe never comes back, unlike a read error")
    check("...and the old source is closed", src.closed)

    print("the silence self-heal leaves a Ui24 feed alone")
    # Seen live 2026-09-14: ~60s into a quiet room the heal's "reopen" tore the mixer feed down,
    # the kick and snare loops knocked each other onto closed fds, and the rig was deaf for ~12s.
    # Music returning inside that window took seconds to un-dim. A quiet mixer is not a dead one.
    d = _detector()
    consumer = object()                    # anything that is not a /dev/dsp path string
    heal = sl._SilenceHeal()
    acts = [d._heal_step(heal, consumer, float(t), True) for t in range(0, 1300)]
    check("21 minutes of silence never reopens a Ui24 feed", "reopen" not in acts,
          "%d reopens" % acts.count("reopen"))
    check("...nor re-applies a mixer gain it does not have", "gain" not in acts)

    heal = sl._SilenceHeal()
    acts = [d._heal_step(heal, "/dev/dsp", float(t), True) for t in range(0, 1300)]
    check("a /dev/dsp dongle still gets both recoveries", "gain" in acts and "reopen" in acts,
          "%d gains, %d reopens" % (acts.count("gain"), acts.count("reopen")))

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
