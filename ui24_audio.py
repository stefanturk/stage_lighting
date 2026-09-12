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

    @property
    def closed(self):
        return self._closed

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


class _VoxGate:
    """Per-channel presence follower, tuned to feel like an automixer rather than a VU meter.

    Attack is INSTANT by construction -- the output jumps to any louder reading the moment it
    is seen, which at an 8ms block is the fastest a light can honestly be told. Release is a
    hold (so the light does not drop between words) followed by a smooth decay (so it does not
    snap off mid-phrase). Open and close thresholds differ, because a single threshold chatters
    for any voice sitting right on it.
    """

    def __init__(self, open_db=-42.0, close_db=-50.0, ref_db=-12.0,
                 hold_s=0.35, release_s=0.45):
        self.open_db = open_db
        self.close_db = close_db
        self.ref_db = ref_db
        self.hold_s = hold_s
        self.release_s = release_s
        self.value = 0.0
        # Raw peak in the SAME 0..32767 int16 units the kick and snare meters use, so a vox meter
        # can be drawn on the same scale against the same kind of threshold tick rather than
        # inventing a second, incomparable one.
        self.level_raw = 0.0
        self._open_until = 0.0
        self._held = 0.0        # level the hold window sustains
        self._last_t = None

    @property
    def open_raw(self):
        """The open threshold in those same raw units -- where the meter's tick belongs."""
        return (10.0 ** (self.open_db / 20.0)) * 32767.0

    def update(self, level_db, now, peak=None):
        if peak is not None:
            # Peak-hold in raw units, same 3s idea the UI meter uses, so a glance at the meter
            # while playing shows the loudest recent hit rather than whatever instant it sampled.
            raw = peak * 32767.0
            if raw >= self.level_raw or now - getattr(self, "_raw_t", 0.0) > 3.0:
                self.level_raw = raw
                self._raw_t = now
        span = max(1e-6, self.ref_db - self.close_db)
        lvl = min(1.0, max(0.0, (level_db - self.close_db) / span))

        if level_db >= self.open_db:
            # Singing. Sustain at the loudest reading of this phrase rather than tracking every
            # syllable down -- a light that follows the waveform flickers on consonants.
            self._held = max(self._held, lvl)
            self._open_until = now + self.hold_s
            target = self._held
        elif now < self._open_until:
            # Inside the hold. THE OUTPUT MUST STAY UP HERE. Deriving the target from the (now
            # quiet) input instead would collapse it to zero and drop the light between words,
            # which is the exact thing the hold exists to prevent.
            target = self._held
        else:
            self._held = 0.0
            target = 0.0

        if target >= self.value:
            self.value = target                      # attack: instant, on purpose
        else:
            # Decay against REAL elapsed time, not a per-call constant. A per-call decay assumes
            # blocks always arrive exactly on schedule, so a late or dropped block would silently
            # change how fast a light falls.
            dt = 0.0 if self._last_t is None else max(0.0, now - self._last_t)
            k = dt / max(1e-6, self.release_s)
            self.value += (target - self.value) * min(1.0, k)
        self._last_t = now
        return self.value


class Ui24Source:
    """One input stream, fanned out to beat consumers and vocal gates."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.device = cfg.get("device") or "Ui24"
        self.beat_channels = [int(c) for c in cfg.get("beat_channels", [25, 26])]
        self.beat_mode = cfg.get("beat_mode", "split")
        self.vox_channels = [int(c) for c in cfg.get("vox_channels", [21, 22, 23, 24])]
        self.kick = _Consumer("kick")
        self.snare = _Consumer("snare") if self.beat_mode == "split" else None
        self._gates = [
            _VoxGate(open_db=float(cfg.get("vox_open_db", -42.0)),
                     close_db=float(cfg.get("vox_close_db", -50.0)),
                     ref_db=float(cfg.get("vox_ref_db", -12.0)),
                     hold_s=float(cfg.get("vox_hold_s", 0.35)),
                     release_s=float(cfg.get("vox_release_s", 0.45)))
            for _ in self.vox_channels]
        self.vox = [0.0] * len(self.vox_channels)
        self.vox_raw = [0.0] * len(self.vox_channels)
        # Set by the capture worker to publish into shared memory; left None when this source is
        # driven standalone (the tuning harness), so the module stays usable without the engine.
        self.on_vox = None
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

    @property
    def vox_gate_raw(self):
        """Open threshold in raw int16 units -- one number for every vocal channel, matching how
        kick and snare share a single gate tick rather than each carrying their own."""
        return self._gates[0].open_raw if self._gates else 0.0

    # -- lifecycle ------------------------------------------------------------
    def open(self):
        import numpy as np
        import sounddevice as sd
        self._np = np

        idx, info = _find_device(sd, self.device)
        need = max(self.beat_channels + self.vox_channels)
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

    @property
    def feeds_closed(self):
        """True once either beat feed's pipe has been closed.

        A capture loop closes its own handle on the way out -- that is correct for /dev/dsp,
        where the next pass just opens the path again, but a _Consumer cannot be reopened: the
        pipe is gone and only a new Ui24Source can make another one. Without this the caller
        hands the SAME closed pipe back forever and both loops spin on EBADF, which is exactly
        what the 60s silence self-heal did to a live desk on 2026-09-12. The reader thread is
        still perfectly healthy at that point, so .error says nothing about it."""
        return any(c is not None and c.closed for c in (self.kick, self.snare))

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
                continue
            # A read AND a process that both went through means the stream is alive again.
            # Without this, .error latches on the first transient blip and stays set for the
            # life of the source -- which would make the caller's dead-stream grace period
            # (AUDIO_UI24_DEAD_S) fire on a hiccup instead of on a real unplug.
            if self.error is not None:
                self.error = None

    def _process(self, np, data):
        now = time.monotonic()

        # Every channel's peak, published unconditionally -- cheap (one vectorised max over the
        # block) and it is what lets the config UI show a live meter for a channel that is not
        # assigned to anything yet, so picking the right one is "watch which bar moves".
        self.channel_levels = (np.abs(data).max(axis=0) * 32767.0).tolist()
        if self.on_levels is not None:
            self.on_levels(self.channel_levels)

        # Vocals first: this is the latency-critical half, and it is cheap -- one peak per
        # channel off the raw block, no filtering and no decimation. A presence gate needs to
        # know "is there a voice", which peak answers immediately; fidelity buys it nothing.
        for i, ch in enumerate(self.vox_channels):
            col = data[:, ch - 1]
            peak = float(np.abs(col).max())
            level_db = 20.0 * np.log10(peak + 1e-12)
            self.vox[i] = self._gates[i].update(level_db, now, peak=peak)
            self.vox_raw[i] = self._gates[i].level_raw
        if self.on_vox is not None:
            self.on_vox(self.vox, self.vox_raw)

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


def _scan_devices(sd, hint):
    for idx, info in enumerate(sd.query_devices()):
        if info["max_input_channels"] > 0 and hint and hint in info["name"].lower():
            return idx, info
    return None


def _find_device(sd, name_hint):
    """Input device whose name contains `name_hint`, else the default input.

    Rescans once through a PortAudio restart if the hint matches nothing. PortAudio enumerates
    the audio devices ONCE, when it initialises, and query_devices() then keeps handing back that
    same snapshot for the life of the process -- so a desk plugged in after the capture child
    started is invisible to it forever, no matter how often the caller retries. Measured live
    2026-09-12: the child retried every 5s for 13 minutes, matched nothing each time, and fell
    back to the built-in microphone ("MacBook Pro Microphone offers 1 input channel, need at
    least 22"). That is the real reason replugging the USB used to need a restart; the retry
    added in 602b98c was necessary but on its own could only rescan a stale list.

    Only on a miss, and only with a hint: terminating PortAudio is not free, and a rig that
    found its desk on the first pass must never pay for it.
    """
    hint = (name_hint or "").lower()
    found = _scan_devices(sd, hint)
    if found is None and hint:
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            pass          # a refusal here just leaves the old list; the caller retries anyway
        found = _scan_devices(sd, hint)
    if found is not None:
        return found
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
