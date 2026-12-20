#!/usr/bin/env python3
"""Unplugging the mixer must not freeze the rig.

Reported from the rig 2026-09-21: "The kick and snare levels dont seem to be working (frozen, they
update one more time after unplug and then stay) after I unplug the USB (souncraft input) and
replug it. It didnt seem to auto switch to aux input. Worse still, when frozen it appears to
unsilence the rig because levels are pinned high."

The cause is a gap between two pieces that each looked complete:

  * ui24_audio.Ui24Source._run() catches the read error, sets .error and sleeps -- and leaves its
    _Consumer PIPES OPEN. So the capture loops never see EOF. They sit in
    `select(...)` -> `if not ready: continue` for ever, with nothing to read and no way out.
  * _AudioCaptureWorker._ui24_source() has a perfectly good rebuild-on-.error path, but the only
    callers are _find_device / _find_snare_device (reached only BETWEEN capture loops) and
    _better_source_available, which returns False immediately once the mixer is the device. While
    the mixer is live, nothing ever asks whether it is still alive.

So the loop cannot end, and the only thing that could end it is never called. Everything the
capture loop publishes -- level, silent_for, mic_env, channel_levels -- then holds its last value
for ever, which is the "pinned high" half: Auto Dim reads silent_for and sees a room that is still
loud, so the stage never parks.

What this file pins:

  * a capture loop that receives NOTHING for AUDIO_FEED_STALL_S gives up, for both the kick and
    the snare loop, driven as the REAL loops against a REAL pipe that simply stops;
  * a loop still being fed is NOT given up on, so the stall break cannot fire on a quiet room;
  * with no device to open at all, the published picture goes quiet and stays honest instead of
    freezing -- silent_for grows, level/mic/channel readouts zero, no_signal is set;
  * the desk's readouts are blanked when the mixer is torn down, so a dead mixer looks dead.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_audio_unplug.py
"""
import collections
import inspect
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import ui24_audio                                                  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _worker():
    """A bare _AudioCaptureWorker, carrying only what the two real capture loops touch.

    Built with __new__ rather than by constructing one for real: __init__ spawns the capture
    process. Every attribute below is one the loops read; none of the logic under test is
    replaced."""
    w = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    w._ui24_lock = threading.RLock()   # set by __init__, bypassed here
    w._enabled = True
    w.shared = sl._AudioShared()
    w.ui24_cfg = {}
    w.cmd_q = None
    # Both of these are read by _find_snare_device before it can decide anything. On macOS
    # ossaudiodev is absent so it returns early and never touches them, which hid the gap
    # entirely until this file was run on the Pi -- where the REAL kick loop crashed on it.
    w.device = w.snare_device = None
    w._proc = w._snare_proc = None
    w._pll = w._snare = None
    w._lag_max_chunks = w._snare_lag_max_chunks = 4
    w._learn_bursts = []
    w._granule_dev = w._snare_granule_dev = None
    w._granule_saved, w._snare_granule_saved = {}, {}
    w._heal, w._heal_snare = sl._SilenceHeal(), sl._SilenceHeal()
    w._snare_bins_ext = collections.deque()
    w._snare_level_raw = w._snare_level_t = 0.0
    w._tap_confirm_t = 0.0
    w._benign_reopen = False
    w.heard_sound_ever = False
    w._ui24 = None
    w._ui24_error_since = None
    w._ui24_next_try = time.monotonic() + 1e6    # never try to open a real mixer from a test
    w._desk_hint_warned = False
    w._aux_gain = 1.0                  # the aux dongles' software gain (2026-11-02); __init__ sets it, a bare worker needs it
    return w


def _silent_feed(name, chunks=4):
    """A real _Consumer, primed with a little audio and then abandoned -- exactly the state an
    unplugged mixer leaves behind: pipe open, reader thread alive, nothing ever written again."""
    c = ui24_audio._Consumer(name)
    c._push(b"\x11\x00" * sl.AUDIO_CAPTURE_CHUNK * chunks)
    return c


def _run_loop(fn, feed, limit):
    """Run a capture loop in a thread; return how long it took to give up, or None."""
    done = []
    t0 = time.time()
    th = threading.Thread(target=lambda: (fn(feed), done.append(time.time() - t0)), daemon=True)
    th.start()
    th.join(limit)
    return done[0] if done else None


def main():
    print("a capture loop that stops being fed gives up, instead of spinning for ever")
    stall = sl.AUDIO_FEED_STALL_S
    check("the stall bar is short enough to matter and long enough to be safe",
          1.0 <= stall <= 10.0, "AUDIO_FEED_STALL_S = %.1fs" % stall)

    for label, method in (("kick", sl._AudioCaptureWorker._capture_loop),
                          ("snare", sl._AudioCaptureWorker._snare_capture_loop)):
        w = _worker()
        took = _run_loop(lambda d, w=w, m=method: m(w, d), _silent_feed(label),
                         stall + 4.0)
        check("the %s loop gives up on a feed that went silent" % label,
              took is not None and took < stall + 2.0,
              "gave up after %s" % ("%.2fs" % took if took is not None else "NEVER"))

    print("...but a feed that is still arriving is never given up on")
    # The dangerous false positive: a quiet ROOM still streams (zeros), and mistaking that for a
    # dead device would tear the mixer down in the middle of a song every few seconds.
    w = _worker()
    feed = ui24_audio._Consumer("kick")
    stop = threading.Event()

    def _keep_feeding():
        quiet = b"\x00\x00" * sl.AUDIO_CAPTURE_CHUNK
        while not stop.is_set():
            feed._push(quiet)
            time.sleep(0.05)

    pump = threading.Thread(target=_keep_feeding, daemon=True)
    pump.start()
    try:
        took = _run_loop(lambda d: sl._AudioCaptureWorker._capture_loop(w, d), feed,
                         stall + 2.0)
        check("silence that is still being delivered does NOT trip the stall break",
              took is None, "gave up after %.2fs" % took if took is not None else "still running")
    finally:
        stop.set()
        w._enabled = False
        pump.join(timeout=1.0)

    print("a feed that dies in the MIDDLE of a chunk is given up on too (2026-12-19)")
    # The real unplug: the mixer vanished with only part of the next chunk in the pipe.
    # select() said "ready", read() then waited for bytes that were never coming, so both capture
    # threads sat in it for good and the rig never fell back to the USB aux dongles.
    feed = ui24_audio._Consumer("kick")
    feed._push(b"\x11\x00" * (sl.AUDIO_CAPTURE_CHUNK // 2))        # half a chunk, then silence for ever
    got, t0 = [], time.time()
    th = threading.Thread(target=lambda: got.append(feed.read(sl.AUDIO_CAPTURE_CHUNK * 2)), daemon=True)
    th.start()
    th.join(ui24_audio._Consumer.READ_GIVE_UP_S + 2.0)
    check("a half-delivered chunk makes read() give up instead of blocking for ever",
          bool(got) and got[0] == b"", "still blocked" if not got else "got %d bytes" % len(got[0]))
    check("...within the give-up time",
          bool(got) and time.time() - t0 < ui24_audio._Consumer.READ_GIVE_UP_S + 1.0)
    full = ui24_audio._Consumer("kick")
    full._push(b"\x22\x00" * sl.AUDIO_CAPTURE_CHUNK)
    check("a full chunk still reads normally", len(full.read(sl.AUDIO_CAPTURE_CHUNK * 2)) == sl.AUDIO_CAPTURE_CHUNK * 2)

    print("with nothing to listen to, the published picture goes quiet and stays honest")
    # This is the half that un-silenced the rig. The loop ending is not enough -- something has
    # to keep saying "the room is quiet", or Auto Dim reads the last loud value for ever.
    w = _worker()
    w.shared.silent_for = 0.05
    w.shared.level = 0.9
    w.shared.audible = True
    w.shared.channel_count = 4
    for i in range(4):
        w.shared.channel_levels[i] = 12345.0
    for i in range(8):
        w.shared.mic_env[i] = 1.0
        w.shared.mic_level_raw[i] = 9999.0
        w.shared.mic_live_raw[i] = 9999.0
    w._no_device_silence(time.time() - 7.0)
    check("silent_for reports the real time since the device went away, not the frozen value",
          6.0 <= w.shared.silent_for <= 8.0, "%.2fs" % w.shared.silent_for)
    check("and it keeps growing, rather than latching once",
          (w._no_device_silence(time.time() - 20.0), w.shared.silent_for)[1] >= 19.0,
          "%.2fs" % w.shared.silent_for)
    check("the level readout drops to zero", w.shared.level == 0.0 and not w.shared.audible)
    check("no_signal is set, so every consumer agrees there is no input",
          w.shared.no_signal is True)
    check("the mic lights go out instead of latching on",
          not any(w.shared.mic_env[i] or w.shared.mic_level_raw[i] or w.shared.mic_live_raw[i]
                  for i in range(8)))
    check("and the input meters go to zero",
          not any(w.shared.channel_levels[i] for i in range(4)))
    # Long enough past Auto Dim's own bar that the stage would actually park.
    check("the silence is past Auto Dim's quiet bar, so the stage really does park",
          w.shared.silent_for >= sl.AUDIO_DIM_QUIET_S,
          "%.1fs vs AUDIO_DIM_QUIET_S %.2fs" % (w.shared.silent_for, sl.AUDIO_DIM_QUIET_S))

    print("a torn-down mixer blanks the readouts only IT writes")
    w = _worker()
    w.shared.channel_count = 6
    for i in range(6):
        w.shared.channel_levels[i] = 5000.0
    for i in range(8):
        w.shared.mic_env[i] = 1.0
        w.shared.mic_live_raw[i] = 4444.0
    w._zero_desk_levels()
    check("channel meters and mic gates are cleared when the mixer goes",
          w.shared.channel_count == 0
          and not any(w.shared.channel_levels[i] for i in range(6))
          and not any(w.shared.mic_env[i] or w.shared.mic_live_raw[i] for i in range(8)))
    src = inspect.getsource(sl._AudioCaptureWorker._ui24_source_locked)
    # Three since 2026-11-30 (e506107): a closed feed, reads that stopped (stall), and a dead source each blank them.
    check("every mixer teardown path blanks them — a closed feed, a stall and a dead source alike",
          src.count("self._zero_desk_levels()") == 3,
          "found %d call sites" % src.count("self._zero_desk_levels()"))

    print("the stall break is in BOTH loops, and is what ends them")
    # Source pins: the false-feed test above proves the kick loop, but a stall break that
    # silently went missing from one loop would leave half the rig frozen exactly as before.
    for name, fn in (("kick", sl._AudioCaptureWorker._capture_loop),
                     ("snare", sl._AudioCaptureWorker._snare_capture_loop)):
        body = inspect.getsource(fn)
        check("the %s loop measures the gap since the last delivered bytes" % name,
              "last_data_wall = time.time()" in body and "AUDIO_FEED_STALL_S" in body)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
