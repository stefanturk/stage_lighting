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


class _MicGate:
    """Per-channel presence: OPEN or SHUT, not a VU meter.

    The brief settled on binary -- "100% white when the threshold is crossed" -- so `value` is
    1.0 the instant the level clears the gate, with no level scaling. An earlier version scaled
    brightness by how loud the voice was, and on a real mic that meant a full-throated singer
    reached 41% white, because the "full voice" reference was set for a hot line feed.

    That older look is still available (SceneEngine's "fade" mic_light_mode), so this also
    publishes `scaled` -- the same envelope, continuous instead of binary. BOTH are computed on
    every block, unconditionally, so choosing between them stays a main-process decision and the
    capture path has exactly one code path to debug.

    Works in RAW int16 units (0..32767), the same units the kick and snare meters use, so the
    threshold can literally BE their threshold rather than a second number that has to be kept
    in agreement with it by hand.

    Attack is instant by construction. Release is a hold (so a light does not drop between words)
    then a smooth decay (so it does not snap off mid-phrase).
    """

    CLOSE_FRAC = 0.7    # shut below 70% of the open level -- one bare threshold chatters for any
                        # voice sitting right on it

    SHUT_EPS = 1e-3     # below this, snap to EXACTLY zero. The decay is exponential, so it
                        # approaches zero without ever arriving, and every consumer asks "is this
                        # gate open" as `> 0.0`. Without the snap a mic light came on at the first
                        # hit and NEVER released -- found live 2026-09-12, with /state showing
                        # mic_env 0.0 (rounded for display) while the lights were still held 15s
                        # into a silent room. 1e-3 of full is far below anything an eye or an LED
                        # can resolve, so the snap is not visible as a jump.

    SCALE_TOP_MULT = 2.0   # `scaled` reaches 1.0 at twice the threshold. Deliberately RELATIVE to
                           # each slot's own threshold rather than an absolute reference level:
                           # an absolute one is what made a quiet mic top out at 41% white, and
                           # this desk's channels differ by ~100x in level (ch21 peaks ~40 raw,
                           # ch9 ~3700). Relative means every channel reaches full on its own
                           # scale the moment it is meaningfully louder than its own gate.

    def __init__(self, hold_s=0.35, release_s=0.45):
        self.hold_s = hold_s
        self.release_s = release_s
        self.value = 0.0           # binary, for "hold" mode
        self.scaled = 0.0          # continuous 0..1, for "fade" mode
        self.level_raw = 0.0       # peak-held, for the meter
        self.open_raw = 0.0        # last threshold used, published for the meter's tick
        self._open_until = 0.0
        self._gate = False
        self._held_scaled = 0.0    # loudest reading of the current phrase, sustained by the hold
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
            span = max(1e-6, open_raw * (self.SCALE_TOP_MULT - 1.0))
            # Sustain at the loudest reading of this phrase rather than tracking every syllable
            # down -- a light that follows the waveform flickers on consonants.
            self._held_scaled = max(self._held_scaled,
                                    min(1.0, max(0.0, (peak_raw - open_raw) / span)))
        elif self._gate and now >= self._open_until and peak_raw < open_raw * self.CLOSE_FRAC:
            self._gate = False

        open_now = self._gate or now < self._open_until
        if not open_now:
            self._held_scaled = 0.0
        target = 1.0 if open_now else 0.0
        target_scaled = self._held_scaled if open_now else 0.0

        # Decay against REAL elapsed time, not a per-call constant -- a per-call decay assumes
        # blocks always arrive on schedule, so a late one would silently change the fade.
        dt = 0.0 if self._last_t is None else max(0.0, now - self._last_t)
        k = min(1.0, dt / max(1e-6, self.release_s))
        if target >= self.value:
            self.value = target                      # attack: instant, on purpose
        else:
            self.value += (target - self.value) * k
            if self.value < self.SHUT_EPS:
                self.value = 0.0
        if target_scaled >= self.scaled:
            self.scaled = target_scaled
        else:
            self.scaled += (target_scaled - self.scaled) * k
            if self.scaled < self.SHUT_EPS:
                self.scaled = 0.0
        self._last_t = now
        return self.value


LEVEL_HOLD_S = 0.4   # how long an input meter holds its peak before bleeding back down. Long
                     # enough that a 30Hz UI poll cannot miss a transient, short enough that the
                     # bar still tracks someone talking rather than smearing into a flat line.

MIC_SLOTS = 4     # "up to 4 instruments could have this light configured (for now, maybe more
                  # later)" -- the shared-memory array is sized 8 wide for headroom, but the
                  # settings shape, the gates and the UI all agree on 4 today.

DEFAULT_MIC_THRESHOLD = 50.0   # Raw int16. Deliberately LOW. The desk's vocal channels measure
                               # 7-8 raw idle and 19-41 raw with someone singing (live-measured
                               # 2026-09-11 and 2026-09-12), so the old 5000/6400 defaults were
                               # ~150x too high and presented as "the light is broken". A
                               # default that never fires is worse than one that fires too
                               # eagerly, because the second one is visibly a tuning job.


def _parse_mic_slots(cfg):
    """{"mic_lights": [{"channel": 21, "threshold": 25}, ...]} -> MIC_SLOTS dicts, padded/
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
                    "threshold": float(d.get("threshold", DEFAULT_MIC_THRESHOLD))})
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
        self.mic_scaled = [0.0] * MIC_SLOTS
        # Set by the capture worker to publish into shared memory; left None when this source is
        # driven standalone (the tuning harness), so the module stays usable without the engine.
        self.on_mic = None
        # Peak level of EVERY input channel the stream offers, published every block regardless
        # of what is currently assigned -- this is what lets the config UI show a live meter next
        # to a channel BEFORE it is chosen, so picking the right one is "watch which bar moves",
        # not trial and error against a running show.
        self.channel_levels = []
        self.on_levels = None
        self._lvl_hold = None      # peak-hold across blocks, see _process
        self._lvl_t = 0.0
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
        mid-hold at the instant of the edit, which would read as a glitch rather than as a
        config change."""
        with self._lock:
            self.mic_slots = _parse_mic_slots({"mic_lights": slots})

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
        n_ch = data.shape[1]
        # Peak-HOLD, not the bare peak of this one block. The gate below sees every block --
        # ~125 of them a second -- while the UI reads channel_levels about 30 times a second,
        # so a bare per-block peak shows the reader a random one block in ten and silently
        # hides the loudest ones. Measured live 2026-09-12: the meter read 5-45 raw on ch21
        # while the gate was being handed 4407 on the same signal, which made the threshold
        # slider unusable -- you tune against a bar that is ~100x below what actually decides.
        # Holding the peak and bleeding it off over LEVEL_HOLD_S makes the bar show what the
        # gate is actually given, which is the entire point of drawing the threshold on it.
        peaks = np.abs(data).max(axis=0) * 32767.0
        hold = self._lvl_hold
        if hold is None or len(hold) != n_ch:
            hold = peaks
        else:
            dt = now - self._lvl_t
            k = 0.0 if dt >= LEVEL_HOLD_S else (1.0 - max(0.0, dt) / LEVEL_HOLD_S)
            hold = np.maximum(peaks, hold * k)
        self._lvl_hold = hold
        self._lvl_t = now
        self.channel_levels = hold.tolist()
        if self.on_levels is not None:
            self.on_levels(self.channel_levels)

        # Mic lights first: this is the latency-critical half, and it is cheap -- one peak
        # per assigned channel off the raw block, no filtering and no decimation. A presence
        # gate needs to know "is this input live", which peak answers immediately; fidelity
        # buys it nothing.
        slots = self.mic_slots        # one read; set_mic_slots swaps the list rather than
                                      # mutating it, so this cannot tear mid-loop
        for i, slot in enumerate(slots):
            ch = slot["channel"]
            if ch is None or ch > n_ch:
                # Unassigned, or pointed past what this stream actually offers. Feed the gate
                # silence rather than skipping it, so a light already mid-hold releases the way
                # it normally would instead of staying stuck on at whatever it last reached.
                self.mic[i] = self._gates[i].update(0.0, now, slot["threshold"])
            else:
                peak_raw = float(np.abs(data[:, ch - 1]).max()) * 32767.0
                self.mic[i] = self._gates[i].update(peak_raw, now, slot["threshold"])
            self.mic_raw[i] = self._gates[i].level_raw
            self.mic_scaled[i] = self._gates[i].scaled
        if self.on_mic is not None:
            self.on_mic(self.mic, self.mic_raw, self.mic_scaled,
                        [s["threshold"] for s in slots])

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
