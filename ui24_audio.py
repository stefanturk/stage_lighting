"""Multichannel capture from a Ui24 (or any multichannel USB interface).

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
import re
import select
import json
import platform
import tempfile
import array
import socket
import struct
import subprocess
import sys
import threading
import time

# 8ms of audio per block at 48kHz, and an exact multiple of the 3:1 decimation ratio so a block
# always yields a whole number of output samples (128). The size is set by the VOCALS, not by
# beat detection: the brief is "like an auto-mute", and a gate that can only re-evaluate every
# 20ms does not feel instant. 8ms does.
BLOCK_FRAMES = 384
CAPTURE_RATE = 48000
# Buffer the sound card may hold before a late reader overflows it. The default was 48 ms: at a loaded Pi's load of 5 one late read
# overflowed it and PortAudio spent ~2.07 s restarting the capture (2026-12-03, UI24-READ max=2066ms). 250 ms rides that out; nothing
# waits on it while the reader keeps up.
CAPTURE_LATENCY_S = 0.25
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


# -- mic-light input filters ------------------------------------------------------------------
#
# WHY. A mic light fires on the peak of one mixer channel. Unfiltered, that peak is whatever is
# loudest on stage -- on a vocal mic that is very often the kick drum, not the singer. Giving
# each slot a band tells the gate WHICH instrument it is aimed at.
#
# WHERE THE FILTERING HAPPENS. On the DECIMATED (16kHz) stream, not the raw 48kHz one. Both
# bands sit far below the 8kHz Nyquist of that stream, and it is ~9x cheaper: a third of the
# samples, and a third of the taps for the same sharpness. The low band and the toms band go
# through a SECOND decimation to 4kHz for the same reason -- a 250Hz corner needs an
# impractically long filter at 16kHz (transition width is ~3.3/ntaps of the sample rate), and
# a perfectly ordinary one at 4kHz.

VOX_BAND_HZ = (300.0, 1500.0)
# 300-1500 is where voice-to-bleed is BEST, which is not the same as where voice is loudest or
# most intelligible. It holds the first formant (the power peak of a sung vowel), sits above
# kick/bass/floor-tom fundamentals, and below snare crack and hi-hat -- and those cymbals are
# usually closer to the vocal mic than the singer's own low end is. A narrower 750-1500 was
# considered and rejected: it throws away the loudest octave of the voice to reject bleed that
# mostly lives below 300 anyway. Proximity effect does boost the voice under 250Hz, but that is
# also the most VARIABLE region (it vanishes the moment the singer backs off the mic), so the
# trigger must not depend on it.

VOX_LOW_HZ = 200.0
# The low-band measurement for the leak test below: everything under 200Hz, flat. Deliberately
# a low-pass rather than a band-pass -- the question is "how big is the thump", and a band-pass
# with a soft bottom edge would answer it differently for a 60Hz kick than for a 150Hz tom.
#
# 200 and not 250, because the low band is only useful where the vox filter's rejection is
# genuinely deep. Measured through these exact taps, vox passes 60Hz at 1/400, 150Hz at 1/480
# and 200Hz at 1/160 -- but 250Hz at only 1/8, which is not leakage any more, it is the filter
# skirt. Content up around 250Hz (a rack tom, a snare's body) therefore CAN open a vox gate;
# that is the honest cost of a 300Hz lower edge, and it is why this is a bleed filter and not a
# voice detector.

VOX_LOW_LEAK_TEST = True
# THE A/B SWITCH. Set this False to make "vox" a plain 300-1500Hz band-pass with no second
# opinion at all -- the low band is then neither measured nor computed, so it also costs less.
# It is here to be flipped on the rig and listened to, because the two settings fail in opposite
# directions and only a real room can say which is worse:
#   True  -- a huge thump on a sensitive threshold cannot trip the light through the filter's
#            skirt, but a genuine low-ish voice sitting just over the threshold might get
#            vetoed along with it.
#   False -- nothing is ever vetoed, so the quietest real voice still opens it, but a loud
#            enough kick can leak its way in.
# Changing it needs a redeploy (it is read per block, but it is a module constant, not config).

VOX_LOW_LEAK_RATIO = 0.03
# The leak test, and the part most easily got backwards. It is NOT "the voice must be louder
# than the drums" -- a cardioid mic is nearly omnidirectional at low frequencies, so a vocal mic
# hears plenty of kick, and that rule would shut the light every time the drummer hit one.
#
# What it actually asks is: is the vocal-band reading MORE than the low band could have leaked?
# A band-pass is a door with a gap under it. A big enough thump seeps a little energy through
# even after filtering, and on a sensitive threshold that seepage alone can trip the gate. So:
# open only if vox_peak >= VOX_LOW_LEAK_RATIO * low_peak.
#
# DERIVED, NOT TUNED BY TASTE: it is the vox band-pass's worst-case stopband leakage (~1/100 at
# 60Hz) with ~3x margin. The right value MOVES if the taps or the band edges move, so
# hil/test_mic_filters.py measures the actual leak through these taps and asserts this constant
# still clears it -- change the filter and that test fails, instead of the rig going quietly
# deaf mid-song.

TOMS_BAND_HZ = (80.0, 400.0)
# Wider and lower than vox, and with NO leak test -- toms ARE the low band, so there is nothing
# to compare them against.

MIC_FILTERS = ("vox", "toms", "none")
DEFAULT_MIC_FILTER = "vox"

MIC_DECIM2 = 4                       # 16kHz -> 4kHz, for the low and toms bands
MIC_RATE2 = OUTPUT_RATE // MIC_DECIM2
MIC_ANTIALIAS2_HZ = 1600.0           # before that second decimation
MIC_TAPS_16K = 255                   # ~207Hz transition at 16kHz. 127 was tried first and is
                                     # not enough: it leaves 200Hz only 17dB down, inside the vox
                                     # skirt rather than in its stopband
MIC_TAPS_4K = 127                    # ~104Hz transition at 4kHz


def _bandpass_taps(np, lo_hz, hi_hz, ntaps, rate):
    """Windowed-sinc band-pass: the difference of two low-pass sincs, Hamming-windowed.

    Same construction as _lowpass_taps, with one difference that matters: a band-pass's taps
    sum to ~0, so normalising by sum() (as the low-pass does) is meaningless here. Normalise by
    the measured gain at the band's geometric centre instead, so a tone in the passband comes
    out at the amplitude it went in at -- the gate's threshold is in raw int16 units and must
    keep meaning the same thing.
    """
    n = np.arange(ntaps) - (ntaps - 1) / 2.0
    fl, fh = lo_hz / rate, hi_hz / rate
    h = (2.0 * fh * np.sinc(2.0 * fh * n)) - (2.0 * fl * np.sinc(2.0 * fl * n))
    h *= np.hamming(ntaps)
    fc = (lo_hz * hi_hz) ** 0.5 / rate
    gain = abs(np.sum(h * np.exp(-2j * np.pi * fc * n)))
    if gain > 0:
        h = h / gain
    return h.astype("float32")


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

    READ_GIVE_UP_S = 2.0       # see read()

    def __init__(self, name):
        self.name = name
        self._r, self._w = os.pipe()
        # Non-blocking WRITE end only. A full pipe must never stall the reader thread, because
        # that thread also serves the other beat feed and every vocal gate -- one wedged consumer
        # would take the whole mixer down with it.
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
            # The rest of a chunk normally arrives within one 8 ms block. When the mixer feed
            # dies mid-chunk (2026-12-19: the mixer unplugged, then both capture threads sat
            # in this read for good, so the rig never fell back to the USB aux dongles) it never
            # will, and a bare blocking read waits for ever. Give up and report it as a closed
            # device (empty read): the capture loop's own recovery then rebuilds the source.
            try:
                if not select.select([self._r], [], [], self.READ_GIVE_UP_S)[0]:
                    return b""
            except (OSError, ValueError):
                break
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
    """Per-channel presence: OPEN or SHUT, nothing in between and nothing held over.

    The brief settled on binary -- "100% white when the threshold is crossed" -- so `value` is
    1.0 the instant the level clears the gate and 0.0 the instant it falls back through the
    hysteresis, with no level scaling. An earlier version scaled brightness by how loud the voice
    was, and on a real mic that meant a full-throated singer reached 41% white, because the "full
    voice" reference was set for a hot line feed.

    This also used to own the hold and the release, as a timed exponential decay of `value`.
    Every consumer asks "is this gate open" as `> 0.0`, so a 0.45s decay meant the light stayed
    FULLY on for about three seconds after the singer stopped -- measured in the simulator
    2026-09-13, and exactly the "stays on for a while without fading" report this replaces. The
    hold and the fade now live in SceneEngine (MIC_HOLD_S / MIC_FADE_S), next to the thing that
    actually renders them, and this answers only the question it can answer honestly: is this
    input over its threshold right now.

    Works in RAW int16 units (0..32767), the same units the kick and snare meters use, so the
    threshold can literally BE their threshold rather than a second number that has to be kept
    in agreement with it by hand.
    """

    CLOSE_FRAC = 0.7    # shut below 70% of the open level -- one bare threshold chatters for any
                        # voice sitting right on it. The hysteresis is the only memory this gate
                        # keeps; everything time-shaped belongs to the engine now.

    def __init__(self):
        self.value = 0.0           # 1.0 open, 0.0 shut -- never anything in between
        self.level_raw = 0.0       # peak-held, for the meter
        self.open_raw = 0.0        # last threshold used, published for the meter's tick
        self._gate = False
        self._raw_t = 0.0

    def update(self, peak_raw, now, open_raw, allow=True):
        """`allow` is the band filter's veto (see MIC_FILTERS in this module).

        Defaults True so every caller that does not filter -- the --sim mixer, the HIL gate
        tests -- is untouched. When it is False the gate is forced shut, but level_raw is still
        updated from peak_raw, because the meter's job is to report what arrived, not what the
        gate decided about it. A meter that went quiet whenever the veto fired would make the
        threshold slider impossible to tune."""
        self.open_raw = open_raw
        # Peak-hold for the meter, same 3s idea the UI uses: a glance while playing should show
        # the loudest recent hit, not whichever instant it happened to sample.
        if peak_raw >= self.level_raw or now - self._raw_t > 3.0:
            self.level_raw = peak_raw
            self._raw_t = now

        if not allow:
            # Rejected by the band filter: whatever this is, it is not the instrument this slot
            # is aimed at. Shut, and shut immediately -- no hysteresis, because hysteresis
            # exists to stop a signal ON the threshold from chattering, not to keep a light lit
            # on bleed.
            self._gate = False
        elif open_raw <= 0:
            # No threshold means no slot -- an unassigned or cleared slot must not stay latched
            # open at whatever it last reached. Neither branch below can reopen OR close it once
            # open_raw is 0, so this case has to be stated outright.
            self._gate = False
        elif peak_raw >= open_raw:
            self._gate = True
        elif self._gate and peak_raw < open_raw * self.CLOSE_FRAC:
            self._gate = False
        self.value = 1.0 if self._gate else 0.0
        return self.value


LEVEL_HOLD_S = 0.4   # how long an input meter holds its peak before bleeding back down. Long
                     # enough that a 30Hz UI poll cannot miss a transient, short enough that the
                     # bar still tracks someone talking rather than smearing into a flat line.

DEFAULT_INPUT_GAIN_DB = 40.0   # 15 -> 30 (2026-11-02) -> 40 (2026-11-03): both inputs raised together
                               # (user's call). At 30 a quiet song read mean ~1150 here.
                               # NOTE (2026-12-12): the MIXER side never actually ran above +20 dB. Ui24Source clamps
                               # input_gain_db to +-20 (since 2026-09-21), so 30 and 40 both land on +20 (x10). The
                               # user wants the mixer left exactly as it has been running, so the clamp stays and +20
                               # IS the mixer's real gain. The aux dongle is not clamped (it has its own ALSA gain).
# Applied to the desk's samples once, before anything looks at them. The mixer feed has always
# run at unity while the aux dongle runs through an ALSA capture control, so the two sources
# arrive at the SAME fixed gate (AUDIO_LEVEL_GATE) and the SAME mic thresholds at levels that
# are nothing like each other. Measured on the rig 2026-09-21 across a live hot-plug switchover,
# same music through both within three minutes:
#
#     aux dongle (/dev/dsp3)   peak 20131  mean 18565  above 100%  no_signal never
#     Ui24 mixer (ch 9/10)      peak 13419  mean  6254  above  75%  no_signal flickering True
#
# ~10dB apart on the mean, which is exactly the trim the owner reports having to add at the mixer to
# make the rig behave, and it is also why the silence detector kept declaring a quiet room in
# the middle of a song on the mixer feed.
#
# Applied to the WHOLE block rather than to the beat feeds alone, deliberately: raising the mic
# channels and then raising their thresholds by the same factor would be a no-op. Leaving the
# thresholds where they are is the whole point.
#
# 10 -> 15dB on the owner's ask, "add 5db more for mixer so they are the same". That is the
# arithmetic of the table above plus the aux dongle's own +5dB (AUDIO_MIC_GAIN 8 -> 23, -9.00dB
# -> -4.00dB): the mixer arrives 10dB down, so 15dB up against the aux's 5dB up puts BOTH sources
# at the same place with the desk's sends left exactly where they are. No re-trim at the mixer,
# which is what he actually wanted -- the earlier 10dB only equalised them if he first pulled
# 10dB back out of the USB sends.
#
# Cost, stated plainly: the desk's loudest measured transient was peak 13419 of 32767 over a 20s
# window (-7.8dBFS), so at x5.6 the top of a hard kick clips. That is the same place the aux
# already sits (-4.2dBFS peak) and onset detection cares about the edge, not the top of the
# peak -- but AUDIO-LEVEL counts clipped chunks, so watch `clip=` there before assuming it is
# harmless.
MIC_SLOTS = 8     # Was 4 ("up to 4 instruments could have this light configured (for now,
                  # maybe more later)"); raised to 8 on request 2026-09-14, all four having
                  # filled up on the live rig. Free, because the shared-memory arrays were
                  # already sized 8 wide as headroom -- see the mic_env comment in
                  # stage_lighting.py. Going PAST 8 is not free: it means widening those
                  # ctypes arrays, and the struct layout has to be identical in both
                  # processes, so that is a deliberate change on both sides, not a constant.

DEFAULT_MIC_THRESHOLD = 5000.0  # Raw int16, and only ever used where the file has no value --
                                # every channel already tuned keeps its own number.
                                #
                                # History, because this has moved twice for opposite reasons. It
                                # was 5000/6400, which was ~150x above what the mixer was then
                                # producing (7-8 raw idle, 19-41 raw with someone singing,
                                # measured 2026-09-11/12), so mic lights presented as "the light
                                # is broken" rather than as a tuning job; it went to 50 on that
                                # evidence. The desk's gain staging has since changed: the four
                                # channels configured on the live rig sit at 1947, 2212, 2353 and
                                # 2500 (read off /state 2026-09-14). A default of 50 against that
                                # is the opposite failure -- it fires on everything, constantly.
                                # 1000 sits under every one of those four and well over idle, so
                                # a fresh channel does something visible and is still worth
                                # tuning. Set on request 2026-09-14.
                                #
                                # 1000 -> 5000 on request 2026-10-01 ("Default Singing threshold
                                # needs to be increased to like 5000"). Since then the band filter
                                # and the +15dB input trim have both landed, and 1000 fired on the
                                # band. Like the last change, a slot already saved keeps its number.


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
        # An unknown filter name falls back to the DEFAULT rather than to "none". A typo in
        # settings.json must not silently turn the filtering off -- that failure would present
        # as "the mic light fires on the drums again", with nothing anywhere saying why.
        filt = d.get("filter", DEFAULT_MIC_FILTER)
        if filt not in MIC_FILTERS:
            filt = DEFAULT_MIC_FILTER
        out.append({"channel": int(ch) if ch is not None else None,
                    "threshold": float(d.get("threshold", DEFAULT_MIC_THRESHOLD)),
                    "filter": filt})
    return out


VIDEO_TAP_PORT = 9410
VIDEO_TAP_MULTITRACK_PORT = 9411     # its own port: video_streamer's stereo relay owns 9410 and must not see 25 KB packets
VST2_HEADER = struct.Struct("<4sIIBBBB")     # magic, seq, rate, channels, bits, source, first_channel = 16 bytes
UDP_MAX_PAYLOAD = 65507
SOURCE_MIXER = 1                     # VST1/VST2 'source' byte: 1 = the mixer, 2 = the aux dongles (VideoTap.AUX)
MAC_UDP_MAX = 9216                   # macOS refuses bigger datagrams (sysctl net.inet.udp.maxdgram): there a block goes as more packets


def pack_s24(np, block):
    """float32 block (frames x channels) -> interleaved 24-bit little-endian bytes, clipped at +/-1.0 (full scale +/-8388607).

    Frame by frame, channel by channel within a frame -- the same order a WAV file stores. Each sample is rounded to an int32,
    viewed as its four little-endian bytes and the top byte dropped."""
    x = np.rint(np.clip(block, -1.0, 1.0) * 8388607.0).astype("<i4")
    frames, nch = x.shape
    return np.ascontiguousarray(x).view(np.uint8).reshape(frames, nch, 4)[:, :, :3].tobytes()


class _S24Scratch(object):
    """Preallocated work buffers for one (frames, channels) block shape, so packing allocates nothing per block (2026-12-11: the 32-channel pack was
    ~18 points of the Pi's audio thread). Output is byte-identical to pack_s24: clip to +/-1, times 8388607 in float32, round half to even,
    to int32, keep the low three little-endian bytes. The three byte planes are copied with flat strided slices, which numpy does far faster than
    tobytes() of a (frames, channels, 3) view."""

    def __init__(self, np, frames, nch):
        self.f32 = np.empty((frames, nch), dtype=np.float32)
        self.i32 = np.empty((frames, nch), dtype="<i4")
        self.packet = bytearray(VST2_HEADER.size + 3 * frames * nch)
        self.out = np.frombuffer(self.packet, dtype=np.uint8, offset=VST2_HEADER.size)
        self.raw = self.i32.reshape(-1).view(np.uint8)

    def pack(self, np, block):
        """Fills self.out (the payload part of self.packet) from block; the caller writes the header."""
        np.clip(block, -1.0, 1.0, out=self.f32)
        self.f32 *= np.float32(8388607.0)
        np.rint(self.f32, out=self.f32)
        self.i32[...] = self.f32
        out, raw = self.out, self.raw
        out[0::3] = raw[0::4]
        out[1::3] = raw[1::4]
        out[2::3] = raw[2::4]


def channel_runs(channels):
    """[1, 2, 11, 12, ..., 32] -> [(1, 2), (11, 22)]: (first channel, count) runs, sorted, deduplicated, 1..255 only, junk ignored.
    A VST2 packet carries one run, so a list with holes costs one packet per run."""
    good = set()
    for c in channels or []:
        try:
            c = int(c)
        except (TypeError, ValueError):
            continue
        if 1 <= c <= 255:
            good.add(c)
    runs = []
    for c in sorted(good):
        if runs and runs[-1][0] + runs[-1][1] == c:
            runs[-1] = (runs[-1][0], runs[-1][1] + 1)
        else:
            runs.append((c, 1))
    return runs


READ_ERRORS_BEFORE_RELEASE = 10     # failed reads in a row (about a second) before the reader lets go of its PCM


def parse_multitrack(cfg):
    """settings.json ui24.video_tap_multitrack: the mixer channels (1-based) to send as 24-bit multitrack. Missing or nonsense = off."""
    raw = cfg.get("video_tap_multitrack") or []
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    for c in raw:
        try:
            out.append(int(c))
        except (TypeError, ValueError):
            pass
    return out


class VideoTap(object):
    """Hands the show's sound to video_streamer on this machine: mixer channels (default 1+2) as 16-bit stereo, or the aux dongle as
    it comes, one UDP packet per block to 127.0.0.1:VIDEO_TAP_PORT (2026-11-19). Fire and forget: a non-blocking socket, every error
    swallowed and counted, so nobody listening (or a full socket) can never slow or stop the lights.

    Packet: b"VST1", seq (u32), rate (u32), channels (u8), source (u8: 1 mixer, 2 aux), then little-endian int16 samples.

    Multitrack (2026-11-21, off unless ui24.video_tap_multitrack names channels): send_multitrack() sends those mixer channels as
    24-bit to 127.0.0.1:VIDEO_TAP_MULTITRACK_PORT for video_streamer's per-channel WAV recorder. Packet: b"VST2", seq (u32, one per
    block, shared by every packet of that block), rate (u32), channels (u8), bits (u8, 24), source (u8), first_channel (u8, 1-based),
    then interleaved 24-bit little-endian samples of channels first_channel .. first_channel+channels-1. One packet per contiguous
    run of channels, split by channel range when a run would not fit one datagram."""

    DESK, AUX = 1, 2

    def __init__(self, port=VIDEO_TAP_PORT, channels=(7, 8)):
        self.addr = ("127.0.0.1", int(port))
        self.channels = [int(c) for c in (channels or []) if int(c) >= 1]
        self.seq = 0
        self.sent = 0
        self.dropped = 0
        self._sock = None
        # The multitrack (VST2) side: off until settings.json names channels. Its own counter, socket and port so the stereo
        # stream above is byte-for-byte what it always was.
        self.mt_addr = ("127.0.0.1", VIDEO_TAP_MULTITRACK_PORT)
        self.mt_max = MAC_UDP_MAX if sys.platform == "darwin" else UDP_MAX_PAYLOAD
        self.mt_seq = 0
        self.mt_sent = 0
        self.mt_dropped = 0
        self._mt_sock = None
        self._mt_list = None
        self._mt_runs = []
        self._scratch = {}                  # (frames, channels) -> _S24Scratch, built on first use
        self._aux_rem = bytearray()         # USB Aux's recording: the part of a burst that is not yet a whole packet
        self._aux_rem_rate = None

    @property
    def multitrack(self):
        return list(self._mt_list or [])

    @multitrack.setter
    def multitrack(self, channels):
        self._mt_list = list(channels or [])
        self._mt_runs = channel_runs(self._mt_list)

    def _send(self, pcm, rate, nch, source):
        try:
            if self._sock is None:
                self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._sock.setblocking(False)
            self._sock.sendto(struct.pack("<4sIIBB", b"VST1", self.seq & 0xFFFFFFFF, int(rate), nch, source) + pcm, self.addr)
            self.sent += 1
        except Exception:
            self.dropped += 1
        self.seq += 1

    def send_desk(self, np, data):
        """One mixer block (float32, frames x channels, as read): the chosen channels, one channel on both sides."""
        if not self.channels:
            return
        idx = [c - 1 for c in self.channels if c - 1 < data.shape[1]][:2]
        if not idx:
            return
        if len(idx) == 1:
            idx = idx * 2
        pcm = (np.clip(data[:, idx], -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        self._send(pcm, CAPTURE_RATE, 2, self.DESK)

    def send_multitrack(self, np, data):
        """One mixer block (float32, frames x channels, as read) -> the configured channels as 24-bit VST2 packets, one per contiguous
        run of channels, all carrying this block's number. A run too big for one UDP packet is split by channel range; a block so long
        that a single channel will not fit is skipped and counted. Never raises, never blocks; off (no runs) costs one test."""
        if not self._mt_runs:
            return
        try:
            frames, width = data.shape
            per = (self.mt_max - VST2_HEADER.size) // (3 * frames) if frames else 0
            if per < 1:
                self.mt_dropped += 1
                return
            for first, count in self._mt_runs:
                count = min(count, width - first + 1)
                if count < 1:
                    continue
                parts = -(-count // per)
                base, extra = divmod(count, parts)          # near-equal pieces: 22 at 7 per packet is 6,6,5,5, not 7,7,7,1
                start = first
                for k in range(parts):
                    n = base + (1 if k < extra else 0)
                    sc = self._scratch.get((frames, n))
                    if sc is None:
                        sc = self._scratch[(frames, n)] = _S24Scratch(np, frames, n)
                    sc.pack(np, data[:, start - 1:start - 1 + n])
                    VST2_HEADER.pack_into(sc.packet, 0, b"VST2", self.mt_seq & 0xFFFFFFFF, CAPTURE_RATE, n, 24, SOURCE_MIXER, start)
                    self._mt_send(bytes(sc.packet))      # a copy of ~7 KB: the buffer is reused by the next piece/block, and a test socket keeps what it is given
                    start += n
        except Exception:
            self.mt_dropped += 1
        self.mt_seq += 1

    def _mt_send(self, pkt):
        try:
            if self._mt_sock is None:
                self._mt_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._mt_sock.setblocking(False)
            self._mt_sock.sendto(pkt, self.mt_addr)
            self.mt_sent += 1
        except Exception:
            self.mt_dropped += 1

    def send_mono(self, raw, rate):
        """One aux dongle chunk: mono S16_LE at the rate the dongle granted."""
        if not self.channels or not raw:
            return
        self._send(bytes(raw), rate, 1, self.AUX)

    def send_aux(self, pcm, rate, nch):
        """USB Aux (the two dongles as one input, 2026-12-02): 1 = mono S16_LE, 2 = stereo frames L,R, at the dongles' rate."""
        if not self.channels or not pcm or nch not in (1, 2):
            return
        self._send(bytes(pcm), rate, nch, self.AUX)
        self._aux_record(pcm, rate, nch)

    AUX_REC_FRAMES = 384                # frames per recorded packet (8 ms at 48 kHz, as the desk's blocks), so block numbers stay even

    def _aux_record(self, pcm, rate, nch):
        """USB Aux for the recorder (2026-12-03, the owner: a 2-channel input is recorded as the stream pair): the same sound as 24-bit
        channels 1+2 (VST2, source aux) in fixed 384-frame packets with consecutive numbers, so video_streamer's multitrack recorder
        writes Ch01/Ch02 like any run of channels. Off with the rest of the multitrack (no channels named). A mono chunk (one dongle
        talking) goes on both channels, so the files never change shape mid-show. Never raises."""
        if not self._mt_runs:
            return
        try:
            if nch == 1:
                a = array.array("h", bytes(pcm))
                both = array.array("h", bytes(4 * len(a)))
                both[0::2] = a
                both[1::2] = a
                pcm = both.tobytes()
            if self._aux_rem_rate != rate:
                self._aux_rem, self._aux_rem_rate = bytearray(), rate
            self._aux_rem += pcm
            step = self.AUX_REC_FRAMES * 4
            while len(self._aux_rem) >= step:
                chunk = bytes(self._aux_rem[:step])
                del self._aux_rem[:step]
                wide = bytearray(len(chunk) // 2 * 3)
                wide[1::3] = chunk[0::2]
                wide[2::3] = chunk[1::2]
                self._mt_send(VST2_HEADER.pack(b"VST2", self.mt_seq & 0xFFFFFFFF, int(rate), 2, 24, self.AUX, 1) + bytes(wide))
                self.mt_seq += 1
            if len(self._aux_rem) > 8 * step:               # nothing is reading: never grow
                self._aux_rem = bytearray()
        except Exception:
            self.mt_dropped += 1


TAP = VideoTap()          # the one the capture child uses (mixer reader thread and aux capture loop)


# A Mac's own microphone in a concert (the owner 2026-12-06: "lower input a lot, maybe 20dB or more"): it gets none of the
# desk's +20 dB, and while it is the input the Mac's input level is held at BUILTIN_MIC_INPUT_VOLUME (of 100) and put back
# when it closes. Whether that level acts before the converter is Apple's business (not documented); it is the only knob.
BUILTIN_MIC_GAIN_DB = 0.0
BUILTIN_MIC_INPUT_VOLUME = 20
_BUILTIN_MIC_HINTS = ("macbook", "imac", "built-in", "studio display", "mac mini", "mac studio")


def is_builtin_mic(name):
    n = (name or "").lower()
    return "microphone" in n and any(h in n for h in _BUILTIN_MIC_HINTS)


# -- Computer output (2026-12-06): the sound this Mac is playing, as an input -------------------------
# Steezy Studio builds a small helper, Contents/MacOS/steezy-tap, that captures what the Mac plays (a Core Audio
# process tap, macOS 14.2+) and writes it to stdout: one header line "STEEZYTAP rate=<hz> ch=2 fmt=f32le\n", then raw
# float32 little-endian interleaved stereo. stderr says "steezy-tap: waiting for System Audio Recording permission" while
# macOS shows its prompt, then "steezy-tap: capturing". Exit 2 = macOS too old, 3 = tap refused, 4/5 = device errors.
# A refused permission is NOT an error: the helper then delivers exact silence, so "never heard anything" is the tell.
COMPUTER_CARD = "Computer output"
COMPUTER_GAIN_DB = 0.0            # already a full-size signal: no boost
TAP_SILENT_AFTER_S = 8.0          # capturing but not one non-zero sample for this long = permission refused (or nothing playing)
TAP_STATUS_PATH = os.path.join(tempfile.gettempdir(), "stage_lighting_computer_output.json")


def is_computer_output(name):
    return (name or "").strip().lower() == COMPUTER_CARD.lower()


def tap_helper_path():
    """Where the helper is, or None: STEEZY_TAP (tests), else beside this Python in the app bundle (Contents/MacOS/steezy-tap).
    An env override skips the macOS version check, so a fake helper can be tested anywhere."""
    env = os.environ.get("STEEZY_TAP")
    if env:
        return env if os.access(env, os.X_OK) else None
    if sys.platform != "darwin":
        return None
    try:
        ver = tuple(int(x) for x in (platform.mac_ver()[0] or "0").split(".")[:2])
    except ValueError:
        ver = (0, 0)
    if ver < (14, 2):
        return None
    for d in (os.path.dirname(os.path.abspath(sys.executable)),
              os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "MacOS")):
        cand = os.path.join(d, "steezy-tap")
        if os.access(cand, os.X_OK):
            return cand
    return None


def write_tap_status(state, heard=False, path=None):
    """state: "waiting" (permission prompt up), "capturing", "silent" (capturing, never heard anything), "unavailable"."""
    try:
        tmp = (path or TAP_STATUS_PATH) + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"state": state, "heard": bool(heard), "t": time.time()}, f)
        os.replace(tmp, path or TAP_STATUS_PATH)
    except OSError:
        pass


def read_tap_status(path=None):
    try:
        with open(path or TAP_STATUS_PATH) as f:
            d = json.load(f)
        return d if isinstance(d, dict) and "state" in d else None
    except (OSError, ValueError):
        return None


class _TapStream(object):
    """The helper's output shaped like a sounddevice InputStream: start(), read(frames) -> (float32 frames x 2, overflow),
    stop(), close(). Resamples to CAPTURE_RATE. While the helper has nothing to give (the permission prompt is up) read() hands
    back silence at the stream's own pace, so the loop that calls it stays alive and no rebuild is triggered."""

    def __init__(self, np, path, rate=CAPTURE_RATE):
        self._np, self._path, self._rate = np, path, rate
        self._proc = None
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._in_rate = None
        self._exit_error = None
        self._started = 0.0
        self._heard = False
        self._state = "waiting"
        self._pos = 0.0                       # fractional read position (input samples) carried between blocks
        self._tail = np.zeros((1, 2), dtype="float32")
        self._closing = False

    def start(self):
        self._proc = subprocess.Popen([self._path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self._started = time.monotonic()
        write_tap_status("waiting")
        threading.Thread(target=self._read_out, name="tap-out", daemon=True).start()
        threading.Thread(target=self._read_err, name="tap-err", daemon=True).start()

    def _set(self, state):
        self._state = state
        write_tap_status(state, self._heard)

    def _read_err(self):
        try:
            for raw in iter(self._proc.stderr.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if "waiting for System Audio Recording permission" in line:
                    self._set("waiting")
                elif "capturing" in line:
                    self._set("capturing")
        except (OSError, ValueError):
            pass

    def _read_out(self):
        np = self._np
        try:
            head = b""
            while not head.endswith(b"\n") and len(head) < 200:
                c = self._proc.stdout.read(1)
                if not c:
                    raise EOFError
                head += c
            m = re.search(rb"rate=(\d+)", head)
            if not head.startswith(b"STEEZYTAP") or not m:
                raise ValueError("bad header %r" % head[:40])
            self._in_rate = int(m.group(1))
            if self._state == "waiting":
                self._set("capturing")
            while True:
                chunk = self._proc.stdout.read(65536)
                if not chunk:
                    break
                with self._lock:
                    self._buf += chunk
                    if len(self._buf) > 8 * 1024 * 1024:       # a stalled reader: drop the oldest, never grow
                        del self._buf[:len(self._buf) - 4 * 1024 * 1024]
        except Exception as e:
            self._exit_error = repr(e)
        rc = self._proc.poll() if self._proc else None
        if rc is None and self._proc is not None:
            try:
                rc = self._proc.wait(timeout=1.0)
            except Exception:
                rc = None
        if self._closing:
            return                                   # we stopped it ourselves: not a failure
        if rc not in (0, None) or self._exit_error:
            msg = "steezy-tap exited %s %s" % (rc, self._exit_error or "")
            self._set("unavailable")                 # before the error is visible, so a reader of both sees them agree
            self._exit_error = msg
        else:
            self._exit_error = self._exit_error or "steezy-tap ended"

    def read(self, frames):
        np = self._np
        step = None
        out = None
        # Like a sound card's read: wait for the audio (it comes in the helper's own chunk size, so a block can be a few ms short).
        # Only a helper that has not started delivering yet (the permission prompt) gets silence at the block's own pace; one that
        # was delivering and stops gets a quarter second of grace first.
        deadline = time.monotonic() + (0.25 if self._in_rate else frames / float(self._rate))
        while out is None:
            if self._exit_error:
                raise RuntimeError(self._exit_error)
            with self._lock:
                rate_in = self._in_rate
                if rate_in:
                    ratio = rate_in / float(self._rate)
                    need_in = int(frames * ratio) + 2
                    if len(self._buf) >= (need_in + 1) * 8:
                        raw = bytes(self._buf[:need_in * 8])
                        step = ratio
                        # consume only what these output frames used
                        used = int(frames * ratio)
                        del self._buf[:used * 8]
                        out = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
                        carry = used
            if out is None:
                if time.monotonic() >= deadline:
                    # Nothing to hand back yet: silence, at the stream's own pace (see class doc).
                    self._maybe_silent()
                    return np.zeros((frames, 2), dtype="float32"), False
                time.sleep(0.002)
        if step == 1.0:
            block = np.array(out[:frames], dtype="float32")
        else:
            x = np.arange(frames) * step
            i0 = x.astype(int)
            fr = (x - i0).astype("float32")[:, None]
            block = (out[i0] * (1.0 - fr) + out[i0 + 1] * fr).astype("float32")
        if not self._heard and float(np.abs(block).max()) > 1e-6:
            self._heard = True
            self._set("capturing")
        self._maybe_silent()
        return block, False

    def _maybe_silent(self):
        if (not self._heard and self._state == "capturing"
                and time.monotonic() - self._started > TAP_SILENT_AFTER_S):
            self._set("silent")

    def stop(self):
        pass

    def close(self):
        self._closing = True
        p, self._proc = self._proc, None
        if p is not None:
            try:
                p.terminate()
                p.wait(timeout=1.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            for f in (p.stdout, p.stderr):
                try:
                    f.close()
                except Exception:
                    pass


def _mac_input_volume(set_to=None, run=None):
    """The Mac's input level (0-100) for the default input, read or set; None when it can't be (not a Mac)."""
    run = run or subprocess.run
    try:
        if set_to is not None:
            run(["osascript", "-e", "set volume input volume %d" % int(set_to)], capture_output=True, timeout=3)
        r = run(["osascript", "-e", "input volume of (get volume settings)"], capture_output=True, text=True, timeout=3)
        return int(r.stdout.strip())
    except Exception:
        return None


class Ui24Source:
    """One input stream, fanned out to beat consumers and mic-light gates."""
    shared_active = False   # True while capturing through ui24.shared_device (dsnoop); shared_error says why it fell back
    shared_error = None
    computer = False        # True for the Computer output card (see __init__); a class default so a bare instance still works

    def __init__(self, cfg):
        self.cfg = cfg
        self.device = cfg.get("device") or "Ui24"
        self.beat_channels = [int(c) for c in cfg.get("beat_channels", [25, 26])]
        self.beat_mode = cfg.get("beat_mode", "split")
        self.mic_slots = _parse_mic_slots(cfg)
        # settings.json's ui24.input_gain_db, so this can be re-trimmed without a deploy.
        try:
            gain_db = float(cfg.get("input_gain_db", DEFAULT_INPUT_GAIN_DB))
        except (TypeError, ValueError):
            gain_db = DEFAULT_INPUT_GAIN_DB
        # Bounded: a typo in settings.json must not be able to hand the detector a signal 60dB
        # hot (every block clipped, every gate open, every mic light stuck on).
        gain_db = max(-20.0, min(20.0, gain_db))
        self.builtin_mic = is_builtin_mic(self.device)
        if self.builtin_mic:
            gain_db = BUILTIN_MIC_GAIN_DB
        self.computer = is_computer_output(self.device)
        if self.computer:
            # The Mac's own sound: a stereo mix at full scale. One mixed-down feed (the snare is derived from it, as for a DJ
            # mix), no mic lights (nobody is on a mic), no boost.
            gain_db = COMPUTER_GAIN_DB
            self.beat_mode = "mix"
            self.beat_channels = [1, 2]
        self._mic_volume_was = None
        self.input_gain_db = gain_db
        self.input_gain = 10.0 ** (gain_db / 20.0)
        # settings.json ui24.video_tap_channels: which mixer channels are the show's sound for the video (1-based; [] = off)
        try:
            TAP.channels = [int(c) for c in cfg.get("video_tap_channels", [7, 8]) if int(c) >= 1]
        except (TypeError, ValueError):
            TAP.channels = [7, 8]
        # settings.json ui24.video_tap_multitrack: mixer channels sent as 24-bit multitrack for recording (VST2, port 9411; [] = off)
        TAP.multitrack = parse_multitrack(cfg)
        self.last_block_at = time.monotonic()   # when the reader last got a block: reads that simply stop (a dead card) never raise
        self.kick = _Consumer("kick")
        # Always a snare consumer (2026-12-11). A single input (Mac mic, computer output, a DJ mix)
        # cannot be split into kick and snare channels, so the same mono feed goes to BOTH and the
        # detector treats them equally; the snare meter then moves with the kick one.
        self.snare = _Consumer("snare")
        self._gates = [_MicGate() for _ in range(MIC_SLOTS)]
        # Optional callable -> float multiplying every slot's threshold (0.5 on the Dim scene).
        # The capture child points it at shared memory; None means 1.0.
        self.thresh_scale = None
        self.mic_needed = None        # callable -> bool: False lets _process skip the mic band filters (switch off, no meter open); None = always run
        self.mic = [0.0] * MIC_SLOTS
        self.mic_raw = [0.0] * MIC_SLOTS
        # The FILTERED live level per slot, peak-held over LEVEL_HOLD_S like channel_levels --
        # not over 3s like mic_raw. This is what the threshold slider has to be drawn against
        # once filtering exists: channel_levels is the raw channel and mic_raw lags a drag by
        # three seconds, so neither of them tells the truth about what the gate is deciding on.
        self.mic_live = [0.0] * MIC_SLOTS
        self._mic_live_t = 0.0
        # Set by the capture worker to publish into shared memory; left None when this source is
        # driven standalone (the tuning harness), so the module stays usable without the engine.
        self.on_mic = None
        # Peak level of EVERY input channel the stream offers, published every block regardless
        # of what is currently assigned -- this is what lets the config UI show a live meter next
        # to a channel BEFORE it is chosen, so picking the right one is "watch which bar moves",
        # not trial and error against a running show.
        self.channel_levels = []
        self.on_levels = None
        self.on_diag = None        # callable(text): slow/overflowing mixer reads, rate limited (see _note_read); None = not logged
        self._rstat = self._new_rstat(time.monotonic())
        self._lvl_hold = None      # peak-hold across blocks, see _process
        self._lvl_t = 0.0
        self.error = None
        self._stream = None
        self._thread = None
        self._stop = threading.Event()
        self._np = None
        self._taps = None
        self._tail = None
        self._vox_taps = None
        self._vox_low_taps = None
        self._toms_taps = None
        self._aa2_taps = None
        self._lock = threading.Lock()   # guards self.mic_slots against a live re-config
        self._close_lock = threading.Lock()
        self._closed = False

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
        try:
            import sounddevice as sd
        except ImportError:
            if not self.computer:
                raise
            sd = None
        self._np = np

        try:
            idx, info, self._stream = self._open_stream(sd, fresh=False)
        except Exception:
            # A miss has already rescanned inside _find_device; doing it again only doubles the
            # PortAudio restart every 5s while the mixer is away.
            if self.computer or not (self.device and _scan_devices(sd, self.device.lower())):
                raise
            # The mixer dropped off USB and came back (or is still away). PortAudio's device list
            # is the one it took at init, and it STILL lists the old "Ui24" entry, so the name
            # matches and _find_device never takes its rescan path -- the open then fails against
            # a card that is gone ("Illegal combination of I/O devices", "Cannot get card index
            # for 5"), every 5s, until someone power-cycles. Seen live 2026-09-25. One forced
            # rescan here fixes it; a mixer that really is away just fails again, as before.
            idx, info, self._stream = self._open_stream(sd, fresh=True)
        if not getattr(self._stream, "active", False):     # the shared-capture path starts its own (see _open_shared)
            self._stream.start()
        if self.builtin_mic and sys.platform == "darwin":
            was = _mac_input_volume()
            if was is not None and was > BUILTIN_MIC_INPUT_VOLUME:
                self._mic_volume_was = was
                _mac_input_volume(BUILTIN_MIC_INPUT_VOLUME)
        self._thread = threading.Thread(target=self._run, name="ui24", daemon=True)
        self._thread.start()
        return self

    def _open_stream(self, sd, fresh):
        np = self._np
        if self.computer:
            path = tap_helper_path()
            if path is None:
                raise RuntimeError("Computer output needs macOS 14.2 or newer and the steezy-tap helper in the app")
            idx, info = -1, {"name": COMPUTER_CARD, "max_input_channels": 2}
        else:
            shared = str(self.cfg.get("shared_device") or "").strip()
            if shared:
                # 2026-12-11: capture through the shared ALSA PCM (dsnoop) so the video app can read the same
                # mixer at the same time. Anything wrong with it -- not listed, will not open, will not start --
                # falls back to the plain device below, exactly as it ran before; the reason is kept for /diag.
                try:
                    return self._open_shared(sd, shared)
                except Exception as e:
                    self.shared_error = repr(e)
                    self.shared_active = False
            idx, info = _find_device(sd, self.device, fresh=fresh)
        self._prepare_filters(info)
        if self.computer:
            return idx, info, _TapStream(np, path)
        return idx, info, self._make_stream(sd, idx, info)

    def _make_stream(self, sd, idx, info):
        return sd.InputStream(device=idx, channels=info["max_input_channels"],
                              samplerate=CAPTURE_RATE, blocksize=BLOCK_FRAMES,
                              dtype="float32", latency=CAPTURE_LATENCY_S)

    def _open_shared(self, sd, name):
        """Open the shared capture PCM `name` (settings ui24.shared_device, e.g. "desk_shared"). Raises on any problem so
        _open_stream can fall back to the plain device. The stream is STARTED here: a PCM that opens but will not start is
        exactly the case that must fall back, and open() skips its own start for a stream that is already active."""
        found = _scan_devices(sd, name.lower())
        if found is None:
            raise RuntimeError("%s is not listed" % name)
        idx, info = found
        self._prepare_filters(info)
        stream = self._make_stream(sd, idx, info)
        try:
            stream.start()
        except Exception:
            try:
                stream.close()
            except Exception:
                pass
            raise
        self.shared_active, self.shared_error = True, None
        return idx, info, stream

    def _prepare_filters(self, info):
        np = self._np
        # Only kick/snare must fit (2026-12-02, sound-card picker): a mic light past a smaller card's channels hears silence
        # (_process feeds its gate 0), so picking a 2-channel interface never fails on the desk's mic slots.
        need = max(self.beat_channels)
        if info["max_input_channels"] < need:
            raise RuntimeError("%s offers %d input channels, need at least %d"
                               % (info["name"], info["max_input_channels"], need))
        self._n_channels = info["max_input_channels"]
        self.channel_levels = [0.0] * self._n_channels
        self._taps = _lowpass_taps(np)
        # Built once per source, not per block. All four run on already-decimated audio: the
        # vox band at 16kHz, and the low/toms bands at 4kHz behind _aa2_taps.
        self._vox_taps = _bandpass_taps(np, VOX_BAND_HZ[0], VOX_BAND_HZ[1],
                                        MIC_TAPS_16K, OUTPUT_RATE)
        self._toms_taps = _bandpass_taps(np, TOMS_BAND_HZ[0], TOMS_BAND_HZ[1],
                                         MIC_TAPS_4K, MIC_RATE2)
        self._vox_low_taps = _lowpass_taps(np, MIC_TAPS_4K, VOX_LOW_HZ, MIC_RATE2)
        self._aa2_taps = _lowpass_taps(np, 33, MIC_ANTIALIAS2_HZ, OUTPUT_RATE)
        # Filter state per decimated feed, so block boundaries do not produce a click that the
        # onset detector would happily report as a drum hit.
        self._tail = {}

    @property
    def feeds_closed(self):
        """True once either beat feed's pipe has been closed.

        A capture loop closes its own handle on the way out -- that is correct for /dev/dsp,
        where the next pass just opens the path again, but a _Consumer cannot be reopened: the
        pipe is gone and only a new Ui24Source can make another one. Without this the caller
        hands the SAME closed pipe back forever and both loops spin on EBADF, which is exactly
        what the 60s silence self-heal did to a live mixer on 2026-09-12. The reader thread is
        still perfectly healthy at that point, so .error says nothing about it."""
        return any(c is not None and c.closed for c in (self.kick, self.snare))

    def stalled(self, limit_s):
        """True when no block has arrived for limit_s. After a mixer unplug PortAudio can spin on the dead card while stream.read() blocks
        forever, so .error never gets set and the dead-source rebuild never starts (2026-11-30, Pi: the show sound stayed dead until
        stage_lighting was restarted)."""
        return not self._closed and time.monotonic() - self.last_block_at > limit_s

    def close(self):
        """Idempotent: the first caller tears down, every later one returns. Two capture threads
        closing the same source at once freed PortAudio's stream twice -- "double free or
        corruption", a glibc abort that killed the whole capture child on a mixer unplug."""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._stop.set()
        if self._mic_volume_was is not None:      # the Mac's mic level back to what it was
            _mac_input_volume(self._mic_volume_was)
            self._mic_volume_was = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        for c in (self.kick, self.snare):
            if c is not None:
                c.close()
        self._release_stream()

    def _release_stream(self):
        """Hand the PCM back (stop + close), at most 2 s spent on it. Used by close() and by the reader after a run of read
        errors, so a mixer that went away (or a shared dsnoop PCM that died) is let go of at once and a replug can open it afresh."""
        stream, self._stream = self._stream, None
        if stream is not None:
            # On a dead card stop()/close() can block inside PortAudio too: give it a thread and 2 s, then abandon it (a leaked
            # handle is better than a capture child that never rebuilds).
            def _teardown():
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
            th = threading.Thread(target=_teardown, name="ui24-teardown", daemon=True)
            th.start()
            th.join(timeout=2.0)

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

    def _decimate2(self, key, mono16k):
        """16kHz -> 4kHz, same shape as _decimate: anti-alias, keep every MIC_DECIM2'th sample.

        The anti-alias corner (1.6kHz) is above the 2kHz Nyquist's worth of transition room, so
        a little of the 2.0-2.4kHz band does fold down -- deliberately ignored, because it folds
        to 1.6-2.0kHz, which both consumers of this stream (the 200Hz low-pass and the 80-400Hz
        toms band) reject by more than 60dB anyway."""
        np = self._np
        ntap = len(self._aa2_taps)
        tail = self._tail.get(key)
        if tail is None:
            tail = np.zeros(ntap - 1, dtype="float32")
        padded = np.concatenate((tail, mono16k))
        filtered = np.convolve(padded, self._aa2_taps, mode="valid")
        self._tail[key] = padded[-(ntap - 1):]
        return filtered[::MIC_DECIM2]

    def _fir(self, key, mono, taps):
        """One FIR, carrying its state across blocks.

        The state is the whole point. Without it every 8ms block starts from silence, and the
        filter's own ramp-up at the seam is a step edge -- which a peak detector reports as a
        hit, 125 times a second, forever. Same self._tail pattern _decimate uses, keyed by
        name so two slots watching one channel cannot stamp on each other."""
        np = self._np
        ntap = len(taps)
        tail = self._tail.get(key)
        if tail is None:
            tail = np.zeros(ntap - 1, dtype="float32")
        padded = np.concatenate((tail, mono))
        out = np.convolve(padded, taps, mode="valid")
        self._tail[key] = padded[-(ntap - 1):]
        return out

    SLOW_READ_S = 0.15          # a mixer read (one 8 ms block) taking this long is a pause the video hears (2026-11-29)
    READ_LOG_EVERY_S = 5.0      # at most one UI24-READ line per this, with the counts since the last one

    def _note_read(self, read_s, work_s, overflow, err=None):
        """Logging only (2026-11-29, video_streamer heard 2 s holes in the mixer feed while the lights' CPU was idle): a slow read,
        an overflow (PortAudio lost input) or a read error goes to on_diag, rate limited. A read that blocks long = the mixer / USB
        stopped delivering; reads that are fast while `work_s` (our own processing between reads) is long = this process was slow."""
        st = getattr(self, "_rstat", None)
        if st is None:
            st = self._rstat = self._new_rstat(time.monotonic())
        st["n"] += 1
        if read_s > self.SLOW_READ_S:
            st["slow"] += 1; st["slow_max"] = max(st["slow_max"], read_s)
        if work_s > self.SLOW_READ_S:
            st["work"] += 1; st["work_max"] = max(st["work_max"], work_s)
        if overflow:
            st["over"] += 1
        if err:
            st["err"] += 1; st["last_err"] = err
        if not (st["slow"] or st["work"] or st["over"] or st["err"]):
            return
        now = time.monotonic()
        if now - st["t"] < self.READ_LOG_EVERY_S:
            return
        cb = getattr(self, "on_diag", None)
        if cb is not None:
            try:
                cb("slow_reads=%d max=%dms slow_work=%d max=%dms overflows=%d errors=%d%s (of %d reads)"
                   % (st["slow"], st["slow_max"] * 1000, st["work"], st["work_max"] * 1000, st["over"], st["err"],
                      (" last=" + st["last_err"][:80]) if st["err"] else "", st["n"]))
            except Exception:
                pass
        self._rstat = self._new_rstat(now)

    @staticmethod
    def _new_rstat(now):
        return {"t": now, "n": 0, "slow": 0, "slow_max": 0.0, "work": 0, "work_max": 0.0, "over": 0, "err": 0, "last_err": ""}

    def _run(self):
        np = self._np
        last_read = None            # when the previous read returned: from then to the next read is our own work on that block
        errs = 0                    # consecutive failed reads
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                stream = self._stream
                if stream is None:
                    raise RuntimeError("stream released after read errors")
                data, _overflow = stream.read(BLOCK_FRAMES)
            except Exception as e:
                self.error = repr(e)
                self._note_read(time.monotonic() - t0, 0.0, False, repr(e))
                last_read = None
                errs += 1
                if errs == READ_ERRORS_BEFORE_RELEASE:
                    # A run of failed reads is a card that is gone: give the PCM back NOW rather than when the caller's
                    # dead-source grace period ends, so a replug finds nothing still holding it (dsnoop keeps a client slot per
                    # open handle). .error stays set, so the caller rebuilds the whole source as before.
                    self._release_stream()
                time.sleep(0.1)
                continue
            errs = 0
            t1 = time.monotonic()
            self.last_block_at = t1
            self._note_read(t1 - t0, (t0 - last_read) if last_read is not None else 0.0, bool(_overflow))
            last_read = t1
            try:
                TAP.send_desk(np, data)     # the show's sound for video_streamer: never raises, never blocks
            except Exception:
                pass
            try:
                TAP.send_multitrack(np, data)    # every input for the multitrack recording: off unless configured, never raises
            except Exception:
                pass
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

        # One multiply, before any measurement, so the meters, the gates and the beat feeds all
        # agree about how loud this block was. See DEFAULT_INPUT_GAIN_DB. Skipped entirely at
        # unity so the no-gain case pays nothing.
        if self.input_gain != 1.0:
            data = data * self.input_gain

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

        # Mic lights first: this is the latency-critical half. A presence gate needs to know "is
        # this input live", which a peak answers immediately; fidelity buys it nothing.
        #
        # Each slot's "filter" decides how that peak is taken (see MIC_FILTERS above):
        #   "none" -- the raw full-band peak, exactly as this loop worked before filters
        #             existed. No decimation, no convolution, no cost.
        #   "vox"  -- the 300-1500Hz peak, vetoed when it is small enough to be nothing but the
        #             low band leaking through the filter skirt.
        #   "toms" -- the 80-400Hz peak, no veto.
        # The decimated streams are cached PER CHANNEL for the block, so two slots watching one
        # channel pay for the decimation once -- and, more importantly, so the filter state
        # kept in self._tail advances exactly once per block per channel rather than twice.
        slots = self.mic_slots        # one read; set_mic_slots swaps the list rather than
                                      # mutating it, so this cannot tear mid-loop
        dt_live = now - self._mic_live_t
        k_live = 0.0 if dt_live >= LEVEL_HOLD_S else (1.0 - max(0.0, dt_live) / LEVEL_HOLD_S)
        self._mic_live_t = now
        dec16, dec4 = {}, {}
        k_thresh = self.thresh_scale() if self.thresh_scale is not None else 1.0
        filters_on = True if self.mic_needed is None else bool(self.mic_needed())
        for i, slot in enumerate(slots):
            ch = slot["channel"]
            allow = True
            if ch is None or ch > n_ch or self.computer:
                # Unassigned, or pointed past what this stream actually offers. Feed the gate
                # silence rather than skipping it, so a gate that was open shuts instead of
                # staying stuck on at whatever it last reached.
                peak_raw = 0.0
            else:
                filt = slot["filter"]
                if filt != "none" and not filters_on:
                    peak_raw = 0.0       # mic lights are off and no meter is open: do not pay for the band filters
                elif filt == "none":
                    peak_raw = float(np.abs(data[:, ch - 1]).max()) * 32767.0
                else:
                    d16 = dec16.get(ch)
                    if d16 is None:
                        d16 = dec16[ch] = self._decimate("mic_ch%d" % ch, data[:, ch - 1])
                    if filt == "toms":
                        d4 = dec4.get(ch)
                        if d4 is None:
                            d4 = dec4[ch] = self._decimate2("mic_d4_%d" % ch, d16)
                        band = self._fir("mic_toms%d" % ch, d4, self._toms_taps)
                        peak_raw = float(np.abs(band).max()) * 32767.0
                    else:
                        band = self._fir("mic_vox%d" % ch, d16, self._vox_taps)
                        peak_raw = float(np.abs(band).max()) * 32767.0
                        if VOX_LOW_LEAK_TEST:
                            d4 = dec4.get(ch)
                            if d4 is None:
                                d4 = dec4[ch] = self._decimate2("mic_d4_%d" % ch, d16)
                            lo = self._fir("mic_low%d" % ch, d4, self._vox_low_taps)
                            low_raw = float(np.abs(lo).max()) * 32767.0
                            allow = peak_raw >= VOX_LOW_LEAK_RATIO * low_raw
            self.mic[i] = self._gates[i].update(peak_raw, now, slot["threshold"] * k_thresh,
                                                allow)
            self.mic_raw[i] = self._gates[i].level_raw
            # Bleed-off peak hold, the same shape channel_levels uses, so the tune bar behaves
            # exactly as it does today -- just on the filtered number the gate actually saw.
            self.mic_live[i] = (peak_raw if peak_raw >= self.mic_live[i]
                                else self.mic_live[i] * k_live)
        if self.on_mic is not None:
            self.on_mic(self.mic, self.mic_raw, [s["threshold"] for s in slots], self.mic_live)

        if self.beat_mode == "split" and len(self.beat_channels) >= 2:
            feeds = (("kick", self.kick, data[:, self.beat_channels[0] - 1]),
                     ("snare", self.snare, data[:, self.beat_channels[1] - 1]))
        else:
            # Single input / DJ / full-song case: the beat cannot be split out of a stereo mix, so
            # sum to mono and hand the SAME signal to the kick AND the snare feed (2026-12-11:
            # "send that audio to both Kick and Snare equally"). Before, the snare consumer did
            # not exist here and the detector derived the snare from the kick buffer, so the snare
            # meter sat still.
            cols = [data[:, c - 1] for c in self.beat_channels] or [data[:, 0]]
            mono = sum(cols) / float(len(cols))
            feeds = (("kick", self.kick, mono), ("snare", self.snare, mono))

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


def _find_device(sd, name_hint, fresh=False):
    """Input device whose name contains `name_hint`, else the default input.

    Rescans once through a PortAudio restart if the hint matches nothing. PortAudio enumerates
    the audio devices ONCE, when it initialises, and query_devices() then keeps handing back that
    same snapshot for the life of the process -- so a mixer plugged in after the capture child
    started is invisible to it forever, no matter how often the caller retries. Measured live
    2026-09-12: the child retried every 5s for 13 minutes, matched nothing each time, and fell
    back to the built-in microphone ("MacBook Pro Microphone offers 1 input channel, need at
    least 22"). That is the real reason replugging the USB used to need a restart; the retry
    added in 602b98c was necessary but on its own could only rescan a stale list.

    Only on a miss, and only with a hint: terminating PortAudio is not free, and a rig that
    found its mixer on the first pass must never pay for it. `fresh` forces the rescan anyway,
    for the one case a miss cannot catch: the stale list still HAS the mixer, at a card that is
    gone (see Ui24Source.open).
    """
    hint = (name_hint or "").lower()
    found = None if fresh else _scan_devices(sd, hint)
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


def desk_on(cfg):
    """Is the mixer input (settings ui24) on? On unless settings say "enabled": false (2026-12-06): a fresh install has
    no ui24 block at all, and it used to stay deaf with the Ui24 plugged in until someone typed the key in by hand."""
    return bool((cfg or {}).get("enabled", True))


def open_source(cfg):
    """Open a Ui24Source, or return (None, reason) when it cannot be used.

    Never raises: a missing library, a missing interface or a mixer that has been unplugged must
    leave the rig running exactly as it would with no dongle attached -- the capture loops
    already poll forever for a device that is not there, which is the correct behaviour here too.
    """
    if not desk_on(cfg):
        return None, "not enabled"
    cfg = cfg or {}
    src = None
    try:
        src = Ui24Source(cfg)
        return src.open(), None
    except ImportError as e:
        _close_quietly(src)
        return None, "missing library: %r" % (e,)
    except Exception as e:
        # 2026-11-19: the half-built source owns two beat pipes. Dropping it without close() leaked 4 handles every 5s retry
        # while the mixer was away, until the capture child hit "Too many open files" and could not open the mixer at all.
        _close_quietly(src)
        return None, repr(e)


def _close_quietly(src):
    if src is None:
        return
    try:
        src.close()
    except Exception:
        pass
