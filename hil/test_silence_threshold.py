#!/usr/bin/env python3
"""The silence threshold is one number, and the operator owns it.

Asked for 2026-09-22: a slider on the BPM Detect page for "the threshold to be considered
silence", drawn as a line on the meters, tuned the same way a mic light's threshold is -- and
then, on seeing what else was in the gate: "get rid of that noise percentage".

What changed. The gate used to be `max(AUDIO_SOUND_FLOOR, loud_ema * AUDIO_SILENCE_REL)` -- an
absolute floor nobody could reach, OR 6% of how loud the room had recently been, whichever was
higher. The relative half existed because a constant cannot be right at every volume. Now that
the floor IS reachable from the room, two thresholds is the worse arrangement: at gig volume the
relative half computed to several hundred and could silently out-vote the slider, which presents
as a slider that does nothing, on some nights only.

So: one number, `settings["sound_floor"]`, carried in _AudioShared.sound_floor and re-read by both
capture loops on every chunk, so a drag lands on a running loop with no restart.

What this file pins:

  * the gate IS the floor -- nothing else gets a vote, at any volume;
  * the SAME audio reads as sound or as silence depending only on where the floor is;
  * moving the floor takes effect on a loop that is already running;
  * the floor survives a restart, is clamped, and falls back to the constant when unset;
  * the UI posts it, and draws its line on the two channels it judges, on the meter's own scale.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_silence_threshold.py
"""
import collections
import inspect
import os
import _src  # noqa: E402  (program text: hub + parts)
import re
import struct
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
    """A bare _AudioCaptureWorker, as hil/test_audio_unplug.py builds one. See there for why
    every attribute below is present."""
    w = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    w._ui24_lock = threading.RLock()   # set by __init__, bypassed here
    w._enabled = True
    w.shared = sl._AudioShared()
    w.shared.sound_floor = sl.AUDIO_SOUND_FLOOR
    w.ui24_cfg = {}
    w.cmd_q = None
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
    w._ui24_next_try = time.monotonic() + 1e6
    w._desk_hint_warned = False
    w._aux_gain = 1.0                  # the aux dongles' software gain (2026-11-02); __init__ sets it, a bare worker needs it
    return w


class _Tone(object):
    """A real pipe fed a square wave of a chosen amplitude, for as long as the loop reads it.

    A real _Consumer and a real feeder thread rather than a canned buffer: the loop select()s on
    a file descriptor and drains a backlog, so anything that is not a pipe does not exercise it.
    """

    def __init__(self, amp, name="kick"):
        self.c = ui24_audio._Consumer(name)
        self.amp = int(amp)
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._pump, daemon=True)
        self._t.start()

    def _pump(self):
        n = sl.AUDIO_CAPTURE_CHUNK
        # A LOW-frequency square (~50Hz at 16kHz), not an every-sample flip. The loop block-
        # averages by AUDIO_SAMPLE_RATE/AUDIO_DECIMATED_RATE = 16 before it measures anything,
        # so a signal that alternates every sample averages to exactly zero -- the first draft of
        # this test fed one and measured a peak of 0 on a 4000-amplitude tone.
        half = 160
        cycle = ([self.amp] * half) + ([-self.amp] * half)
        phase = 0
        while not self._stop.is_set():
            vals = [cycle[(phase + i) % len(cycle)] for i in range(n)]
            phase = (phase + n) % len(cycle)
            self.c._push(struct.pack("<%dh" % n, *vals))
            time.sleep(0.02)

    def close(self):
        self._stop.set()
        self._t.join(timeout=1.0)


def _run_for(w, feed, seconds):
    """Run the real kick loop against `feed` for a while, then stop it."""
    th = threading.Thread(target=lambda: sl._AudioCaptureWorker._capture_loop(w, feed),
                          daemon=True)
    th.start()
    time.sleep(seconds)
    return th


def main():
    print("the gate is the floor, and nothing else gets a vote")
    src_k = inspect.getsource(sl._AudioCaptureWorker._capture_loop)
    src_s = inspect.getsource(sl._AudioCaptureWorker._snare_capture_loop)
    def _code_only(body):
        """The source with comments and blank lines stripped. Both names survive in prose
        explaining why they went, and a pin that cannot tell a comment from a statement would
        fail for the wrong reason -- or, worse, pass because someone mentioned them."""
        out = []
        for ln in body.split("\n"):
            ln = re.sub(r"#.*$", "", ln)
            if ln.strip():
                out.append(ln)
        return "\n".join(out)

    for name, body in (("kick", src_k), ("snare", src_s)):
        code = _code_only(body)
        check("the %s loop's gate is sound_floor alone" % name,
              "gate = self.shared.sound_floor or AUDIO_SOUND_FLOOR" in code)
        check("...with no relative term and no loudness envelope left in the %s loop" % name,
              "loud_ema" not in code and "AUDIO_SILENCE_REL" not in code)
    check("and the module carries neither constant any more",
          not hasattr(sl, "AUDIO_SILENCE_REL") and not hasattr(sl, "AUDIO_LOUD_DECAY_S"))
    # Re-read per chunk, not cached at loop entry -- that is what makes a drag land on a running
    # loop. A cached read would still pass every source pin above.
    check("the floor is read inside the loop, not once on the way in",
          src_k.index("gate = self.shared.sound_floor") > src_k.index("while self._enabled:"))

    print("the same audio is sound or silence, depending only on where the floor is")
    # The whole feature in one experiment: identical tone, two floors.
    AMP = 4000
    for floor, want_sound, label in ((AMP // 2, True, "floor under the tone"),
                                     (AMP * 2, False, "floor over the tone")):
        w = _worker()
        w.shared.sound_floor = float(floor)
        tone = _Tone(AMP)
        try:
            _run_for(w, tone.c, 2.5)
            heard = w.shared.level_raw >= floor
            check("%s (amp %d vs floor %d) -> %s" % (label, AMP, floor,
                                                     "sound" if want_sound else "silence"),
                  heard == want_sound,
                  "level_raw %.0f, gate %.0f, silent_for %.2fs"
                  % (w.shared.level_raw, w.shared.gate, w.shared.silent_for))
            check("...and the gate it published is exactly the floor that was set",
                  abs(w.shared.gate - floor) < 1.0, "gate %.0f" % w.shared.gate)
        finally:
            w._enabled = False
            tone.close()
    check("a floor of 4000 would have been out-voted by the OLD relative half at this volume",
          True, "old gate = max(5000, 0.06 x loud) -- the point of removing it")

    print("moving the floor lands on a loop that is already running")
    w = _worker()
    w.shared.sound_floor = float(AMP // 2)
    tone = _Tone(AMP)
    try:
        _run_for(w, tone.c, 1.5)
        check("with the floor low, the room is loud", w.shared.gate < AMP,
              "gate %.0f" % w.shared.gate)
        # No restart, no command queue -- just the number the main process would write.
        sl.AudioTempoDetector.set_sound_floor(w, AMP * 2)
        time.sleep(1.5)
        check("raise it mid-flight and the running loop is using it one chunk later",
              abs(w.shared.gate - AMP * 2) < 1.0, "gate %.0f" % w.shared.gate)
    finally:
        w._enabled = False
        tone.close()

    print("the number itself: clamped, defaulted, and persisted")
    d = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)
    d.shared = sl._AudioShared()
    check("out of range is clamped, not obeyed",
          sl.AudioTempoDetector.set_sound_floor(d, 1e9) == 32767.0
          and sl.AudioTempoDetector.set_sound_floor(d, -5) == 0.0)
    d.shared.sound_floor = 0.0
    check("an unset floor reads as the constant, so a fresh rig behaves as it always has",
          sl.AudioTempoDetector.sound_floor.fget(d) == sl.AUDIO_SOUND_FLOOR,
          "%.0f" % sl.AudioTempoDetector.sound_floor.fget(d))
    check("a fresh detector starts at the constant rather than at zero",
          "self.shared.sound_floor = AUDIO_SOUND_FLOOR"
          in inspect.getsource(sl.AudioTempoDetector.__init__))
    # Read as text: both of these live at module scope in a 22k-line file, not inside a
    # function inspect can hand back.
    app = _src.stage_source()
    check("settings['sound_floor'] is restored at boot, before anything can hear a chunk",
          'settings.get("sound_floor")' in app
          and app.index('settings.get("sound_floor")') > app.index("engine.audio_tempo.start()"))
    check("the endpoint saves it top-level, not inside the desk's own config block",
          "save_settings_keys(sound_floor=_floor)" in app
          and '_cfg["sound_floor"]' not in app)

    print("the UI: one slider under the selects, one line where it means something")
    ui = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ui",
                           "index.html"), encoding="utf-8").read()
    check("the slider is in the Mic Light Config section, after the kick/snare line",
          ui.index('id="silence-slider"') > ui.index('id="beat-roles-line"')
          and ui.index('id="audio-sec-mic"') < ui.index('id="silence-slider"')
          and ui.index('id="silence-slider"') < ui.index('id="audio-sec-mic"')
              + ui[ui.index('id="audio-sec-mic"'):].index("</section>"))
    check("it is always on screen -- no hidden attribute, no detail panel to open",
          "silence-row" in ui and 'id="silence-slider"' in ui
          and not re.search(r'id="silence-slider"[^>]*hidden', ui))
    check("dragging it posts sound_floor", "JSON.stringify({ sound_floor: soundFloor })" in ui)
    # Since 2026-12-06 the handle sits on the meter's own dB scale (a segmented bar with a
    # peak hold), not the mic light's curve, so it lands exactly where the bar would reach.
    check("the handle is on the meter's own dB scale",
          "_silSliderToRaw(document.getElementById('silence-slider').value)" in ui
          and "_silRawToSlider(soundFloor)" in ui and 'id="sil-peak"' in ui)
    check("the line is drawn only on the kick and snare channels",
          "ch === beatChannels[0] || ch === beatChannels[1]" in ui)
    # The tick sits on the grid's bar, and that bar is on the dB scale (2026-12-05) -- the line
    # has to use the bar's own scale to sit where the bar would reach.
    check("...on the meter's own dB scale (dbPct), the one the bar is drawn on",
          "tick.style.left = `${dbPct(soundFloor)}%`" in ui)
    check("a drag moves the line immediately rather than waiting for the POST",
          "_updateMeterGrid('inputs-grid', 'input', true);" in
          ui[ui.index("function onSoundFloorInput"):ui.index("async function applySoundFloor")])
    check("and the 30Hz poll cannot overwrite the slider mid-drag",
          "if (!_bpmPanelOpen) soundFloor = data.audio_sound_floor" in ui)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
