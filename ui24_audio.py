"""Multichannel capture from a mixer Ui24 (or any multichannel USB interface).

WHY THIS IS A SEPARATE FILE. Every line added to stage_lighting.py is charged to the router on
every restart -- it compiles 1.16MB of source at ~2.2KB of peak RSS per line against 12-20MB
free, which is how deploys became the memory hazard. The router will never import this module,
so it costs the router exactly nothing. `sounddevice` and `numpy` are imported lazily inside
open_source() for the same reason: a box without them simply has no Ui24 source, and says so.

WHAT IT REPLACES. stage_lighting's two capture loops (_capture_loop, _snare_capture_loop) only
ever call four methods on their ossaudiodev handle -- setfmt(), channels(), speed(), read() --
plus close(). That is the entire seam. `_Consumer` below presents exactly that shape, so those
loops are untouched and the tuned kick/snare/PLL code behind them cannot tell the difference.

WHAT IT ADDS. One USB stream carries every channel, so the same read that feeds beat detection
also carries the vocal mics. That turns "react to the beat" into "react to who is playing".

SAMPLE RATE IS DELIBERATELY DECIMATED TO 16kHz. The hardware runs at 48k and it is tempting to
hand that straight over, but every constant downstream -- the onset thresholds, Auto Dim's
QUIET_S/ENTER_S, the PLL's windows -- was tuned in a 16kHz world, and the last attempt to change
that rate broke Auto Dim's undim debounce and had to be reverted. This module changes WHERE the
samples come from, not what the detector believes about them. Raising the rate is a separate
job with its own retune.
"""

import os
import threading
import time

# 8ms of audio per block at 48kHz, and an exact multiple of the 3:1 decimation ratio so a block
# always yields a whole number of output samples (128). The size is set by the VOCALS, not by
# beat detection: the brief is "like an auto-mute", and a gate that can only re-evaluate every
# 20ms does not feel instant. 8ms does.
BLOCK_FRAMES = 384
CAPTURE_RATE = 48000
DECIM = 3
OUTPUT_RATE = CAPTURE_RATE // DECIM          # 16000, matching AUDIO_SAMPLE_RATE


def _lowpass_taps(np, ntaps=33, cutoff_hz=7200.0, rate=CAPTURE_RATE):
    """Windowed-sinc low-pass, built once at import of a source.

    Decimation without this is the classic aliasing bug: taking every third sample folds
    everything above 8kHz back down into the audible band, and on a drum feed that means the
    snare's and hi-hat's high content lands ON TOP of the kick's. Cutting at 7.2kHz leaves a
    little transition room below the 8kHz Nyquist of the decimated stream.
    """
    n = np.arange(ntaps) - (ntaps - 1) / 2.0
    fc = cutoff_hz / rate
    h = 2.0 * fc * np.sinc(2.0 * fc * n)
    h *= np.hamming(ntaps)
    return (h / h.sum()).astype("float32")


class _Consumer:
    """One beat-detection feed, shaped exactly like an ossaudiodev handle.

    BACKED BY A REAL PIPE, not a buffer with a condition variable, because the capture loops do
    not merely read this thing -- they select() on it, twice:

        ready, _, _ = select.select([dsp], [], [], 0.5)   # wait for audio
        more,  _, _ = select.select([dsp], [], [], 0.0)   # is MORE already waiting?

    That second call is how they learn they have fallen behind and drain the backlog, so it is
    load-bearing, not a detail. select() needs a genuine file descriptor, and a first attempt
    with an in-process buffer died on exactly that ("argument must be an int, or have a fileno()
    method"). A pipe gives blocking reads, working select(), and EOF-on-close for free -- the
    same semantics /dev/dsp already had.

    setfmt/channels/speed are answered rather than acted on: the format is fixed by what the
    reader thread produces (mono S16_LE at OUTPUT_RATE), and the capture loops take the RETURN of
    speed() as the true rate, which is exactly how they already cope with a dongle granting
    something other than what was asked for.
    """

    def __init__(self, name):
        self.name = name
        self._r, self._w = os.pipe()
        # Non-blocking WRITE end only. A full pipe must never stall the reader thread, because
        # that thread also serves the other beat feed and every vocal gate -- one wedged consumer
        # would take the whole desk down with it.
        os.set_blocking(self._w, False)
        self._closed = False
        self.dropped_bytes = 0

    # -- the ossaudiodev shape ------------------------------------------------
    def fileno(self):
        return self._r

    def setfmt(self, fmt):
        return fmt

    def channels(self, n):
        return 1

    def speed(self, rate):
        return OUTPUT_RATE

    def read(self, nbytes):
        """Blocking read of exactly nbytes, or short at EOF -- as a /dev/dsp read behaves."""
        out = bytearray()
        while len(out) < nbytes:
            try:
                chunk = os.read(self._r, nbytes - len(out))
            except OSError:
                break
            if not chunk:
                break          # write end closed: unwind rather than park forever
            out.extend(chunk)
        return bytes(out)

    def close(self):
        if self._closed:
            return
        self._closed = True
        for fd in (self._w, self._r):
            try:
                os.close(fd)
            except OSError:
                pass

    # -- the producer side ----------------------------------------------------
    def _push(self, data):
        """Write a block, dropping it whole if the pipe is full.

        A full pipe is roughly 2 seconds of audio at this rate, which means the consumer is
        already far enough behind that its OWN drain logic (the select(...,0.0) above) is the
        thing that should recover it -- that drain discards stale audio, which is the right
        direction, since a detector fed old audio reports beats that have already happened.
        Dropping here is the backstop, and it is counted rather than silent.
        """
        if self._closed:
            return
        try:
            written = os.write(self._w, data)
            if written < len(data):
                self.dropped_bytes += len(data) - written
        except BlockingIOError:
            self.dropped_bytes += len(data)
        except OSError:
            self._closed = True


class _MicGate:
    """Per-channel presence: OPEN or SHUT, not a VU meter.

    The brief settled on binary -- "100% white when the threshold is crossed" -- so the output is
    1.0 the instant the level clears the gate, with no level scaling. An earlier version scaled
    brightness by how loud the voice was, and on a real mic that meant a full-throated singer
    reached 41% white, because the "full voice" reference was set for a hot line feed.

    Works in RAW int16 units (0..32767), the same units the kick and snare meters use, so the
    threshold can literally BE their threshold rather than a second number that has to be kept in
    agreement with it by hand.

    Attack is instant by construction. Release is a hold (so a light does not drop between words)
    then a smooth decay (so it does not snap off mid-phrase).
    """

    CLOSE_FRAC = 0.7    # shut below 70% of the open level -- one bare threshold chatters for any
                        # voice sitting right on it

    def __init__(self, hold_s=0.35, release_s=0.45):
        self.hold_s = hold_s
        self.release_s = release_s
        self.value = 0.0
        self.level_raw = 0.0       # peak-held, for the meter
        self.open_raw = 0.0        # last threshold used, published for the meter's tick
        self._open_until = 0.0
        self._gate = False
        self._last_t = None
        self._raw_t = 0.0

    def update(self, peak_raw, now, open_raw):
        self.open_raw = open_raw
        # Peak-hold for the meter, same 3s idea the UI uses: a glance while playing should show
        # the loudest recent hit, not whichever instant it happened to sample.
        if peak_raw >= self.level_raw or now - self._raw_t > 3.0:
            self.level_raw = peak_raw
            self._raw_t = now

        if peak_raw >= open_raw and open_raw > 0:
            self._gate = True
            self._open_until = now + self.hold_s
        elif self._gate and now >= self._open_until and peak_raw < open_raw * self.CLOSE_FRAC:
            self._gate = False

        target = 1.0 if (self._gate or now < self._open_until) else 0.0
        if target >= self.value:
            self.value = target                      # attack: instant, on purpose
        else:
            # Decay against REAL elapsed time, not a per-call constant -- a per-call decay assumes
            # blocks always arrive on schedule, so a late one would silently change the fade.
            dt = 0.0 if self._last_t is None else max(0.0, now - self._last_t)
            self.value += (target - self.value) * min(1.0, dt / max(1e-6, self.release_s))
        self._last_t = now
        return self.value


MIC_SLOTS = 4     # "up to 4 instruments could have this light configured (for now, maybe more
                  # later)" -- the shared-memory array is sized 8 wide for headroom, but the
                  # settings shape, the gates and the UI all agree on 4 today.


def _parse_mic_slots(cfg):
    """{"mic_lights": [{"channel": 21, "threshold": 5000}, ...]} -> MIC_SLOTS dicts, padded/
    truncated to exactly MIC_SLOTS entries so every list downstream can be indexed positionally
    by slot without a bounds check. A slot with no channel is real config (nobody assigned to
    it), not an error -- it just never lights anything."""
    raw = cfg.get("mic_lights") or []
    out = []
    for i in range(MIC_SLOTS):
        d = raw[i] if i < len(raw) else {}
        if not isinstance(d, dict):
            d = {}
        ch = d.get("channel")
        out.append({"channel": int(ch) if ch is not None else None,
                    "threshold": float(d.get("threshold", 5000.0))})
    return out


class Ui24Source:
    """One input stream, fanned out to beat consumers and mic-light gates."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.device = cfg.get("device") or "Ui24"
        self.beat_channels = [int(c) for c in cfg.get("beat_channels", [25, 26])]
        self.beat_mode = cfg.get("beat_mode", "split")
        self.mic_slots = _parse_mic_slots(cfg)
        self.kick = _Consumer("kick")
        self.snare = _Consumer("snare") if self.beat_mode == "split" else None
        self._gates = [
            _MicGate(hold_s=float(cfg.get("mic_hold_s", 0.35)),
                     release_s=float(cfg.get("mic_release_s", 0.45)))
            for _ in range(MIC_SLOTS)]
        self.mic = [0.0] * MIC_SLOTS
        self.mic_raw = [0.0] * MIC_SLOTS
        # Set by the capture worker to publish into shared memory; left None when this source is
        # driven standalone (the tuning harness), so the module stays usable without the engine.
        self.on_mic = None
        # Peak level of EVERY input channel the stream offers, published every block regardless
        # of what is currently assigned -- this is what lets the config UI show a live meter next
        # to a channel BEFORE it is chosen, so picking the right one is "watch which bar moves",
        # not trial and error against a running show.
        self.channel_levels = []
        self.on_levels = None
        self.error = None
        self._stream = None
        self._thread = None
        self._stop = threading.Event()
        self._np = None
        self._taps = None
        self._tail = None
        self._lock = threading.Lock()   # guards self.mic_slots against a live re-config

    def set_mic_slots(self, slots):
        """Live re-point of channel/threshold, applied without reopening the stream.

        Called from the capture child's command thread (see stage_lighting.py's "mic_cfg"
        command) so an operator can re-aim a mic light mid-show. Deliberately does NOT touch
        self._gates -- swapping in fresh _MicGate objects would drop a light that happens to be
        mid-hold at the instant of the edit, which would read as a glitch."""
        with self._lock:
            self.mic_slots = slots

    # -- lifecycle ------------------------------------------------------------
    def open(self):
        import numpy as np
        import sounddevice as sd
        self._np = np

        idx, info = _find_device(sd, self.device)
        mic_channels = [s["channel"] for s in self.mic_slots if s["channel"] is not None]
        need = max(self.beat_channels + mic_channels) if mic_channels else max(self.beat_channels)
        if info["max_input_channels"] < need:
            raise RuntimeError("%s offers %d input channels, need at least %d"
                               % (info["name"], info["max_input_channels"], need))
        self._n_channels = info["max_input_channels"]
        self.channel_levels = [0.0] * self._n_channels
        self._taps = _lowpass_taps(np)
        # Filter state per decimated feed, so block boundaries do not produce a click that the
        # onset detector would happily report as a drum hit.
        self._tail = {}
        self._stream = sd.InputStream(device=idx, channels=info["max_input_channels"],
                                      samplerate=CAPTURE_RATE, blocksize=BLOCK_FRAMES,
                                      dtype="float32")
        self._stream.start()
        self._thread = threading.Thread(target=self._run, name="ui24", daemon=True)
        self._thread.start()
        return self

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        for c in (self.kick, self.snare):
            if c is not None:
                c.close()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    # -- the reader -----------------------------------------------------------
    def _decimate(self, key, mono):
        """Low-pass then take every DECIM'th sample, carrying filter state across blocks."""
        np = self._np
        tail = self._tail.get(key)
        if tail is None:
            tail = np.zeros(len(self._taps) - 1, dtype="float32")
        padded = np.concatenate((tail, mono))
        filtered = np.convolve(padded, self._taps, mode="valid")
        self._tail[key] = padded[-(len(self._taps) - 1):]
        return filtered[::DECIM]

    def _run(self):
        np = self._np
        while not self._stop.is_set():
            try:
                data, _overflow = self._stream.read(BLOCK_FRAMES)
            except Exception as e:
                self.error = repr(e)
                time.sleep(0.1)
                continue
            try:
                self._process(np, data)
            except Exception as e:
                self.error = repr(e)

    def _process(self, np, data):
        now = time.monotonic()

        # Every channel's peak, published unconditionally -- cheap (one vectorised max over the
        # block) and it is what lets the config UI show a live meter for a channel that is not
        # assigned to anything yet, so picking the right one is "watch which bar moves".
        self.channel_levels = (np.abs(data).max(axis=0) * 32767.0).tolist()
        if self.on_levels is not None:
            self.on_levels(self.channel_levels)

        # Mic lights next: this is the latency-critical half, and it is cheap -- one peak per
        # channel off the raw block, no filtering and no decimation. A presence gate needs to
        # know "is there a voice", which peak answers immediately; fidelity buys it nothing.
        with self._lock:
            slots = self.mic_slots
        for i, slot in enumerate(slots):
            ch = slot["channel"]
            if ch is None:
                self.mic[i] = 0.0
                self.mic_raw[i] = 0.0
                continue
            peak_raw = self.channel_levels[ch - 1] if ch - 1 < len(self.channel_levels) else 0.0
            self.mic[i] = self._gates[i].update(peak_raw, now, slot["threshold"])
            self.mic_raw[i] = self._gates[i].level_raw
        if self.on_mic is not None:
            self.on_mic(self.mic, self.mic_raw)

        if self.beat_mode == "split" and len(self.beat_channels) >= 2:
            feeds = (("kick", self.kick, data[:, self.beat_channels[0] - 1]),
                     ("snare", self.snare, data[:, self.beat_channels[1] - 1]))
        else:
            # DJ / full-song case: the beat cannot be split out of a stereo mix, so sum to mono
            # and hand it to the kick feed alone. The snare consumer does not exist, which makes
            # the detector take its EXISTING single-dongle fallback and derive the snare from
            # the kick buffer -- no new detection code for this case at all.
            cols = [data[:, c - 1] for c in self.beat_channels] or [data[:, 0]]
            feeds = (("kick", self.kick, sum(cols) / float(len(cols))),)

        for key, consumer, mono in feeds:
            if consumer is None:
                continue
            out = self._decimate(key, np.ascontiguousarray(mono, dtype="float32"))
            clipped = np.clip(out * 32767.0, -32768.0, 32767.0).astype("<i2")
            consumer._push(clipped.tobytes())


def _find_device(sd, name_hint):
    """Input device whose name contains `name_hint`, else the default input."""
    hint = (name_hint or "").lower()
    for idx, info in enumerate(sd.query_devices()):
        if info["max_input_channels"] > 0 and hint and hint in info["name"].lower():
            return idx, info
    idx = sd.default.device[0]
    return idx, sd.query_devices(idx)


def open_source(cfg):
    """Open a Ui24Source, or return (None, reason) when it cannot be used.

    Never raises: a missing library, a missing interface or a desk that has been unplugged must
    leave the rig running exactly as it would with no dongle attached -- the capture loops
    already poll forever for a device that is not there, which is the correct behaviour here too.
    """
    if not cfg or not cfg.get("enabled"):
        return None, "not enabled"
    try:
        return Ui24Source(cfg).open(), None
    except ImportError as e:
        return None, "missing library: %r" % (e,)
    except Exception as e:
        return None, repr(e)
