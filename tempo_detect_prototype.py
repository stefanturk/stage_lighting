#!/usr/bin/env python3
"""
Offline test harness for the audio-sensed tempo detector, per
~/.claude/plans/snoopy-mixing-lovelace.md.

Runs the exact algorithm intended for the router (stdlib-only, no numpy) but
reads from a WAV file instead of `arecord`/a USB interface, so the detector
can be tuned before any hardware is wired up.

Usage:
    python3 tempo_detect_prototype.py song.wav
    python3 tempo_detect_prototype.py song.wav --verbose
    python3 tempo_detect_prototype.py stereo_kick_snare.wav --stereo-split

If the WAV is mono, kick and high-band are both derived from the same
samples via filtering (matches "raw full-band mic" mode). If it's stereo,
pass --stereo-split to treat L as kick and R as high-band (matches "kick on
Aux L, snare on Aux R" mode). Needs a real .wav (PCM16) — convert mp3/etc.
first, e.g. `ffmpeg -i song.mp3 song.wav`.
"""

import argparse
import array
import math
import wave
from collections import deque


KICK_LP_HZ = 150.0
HIGH_HP_HZ = 150.0

ENV_FAST_S = 0.008
ENV_SLOW_S = 1.5
THRESH_RATIO = 1.8
THRESH_RATIO_LOW = 1.1  # re-arm floor: must be well BELOW THRESH_RATIO, not just under it
NOISE_FLOOR = 40.0
KICK_REFRACTORY_S = 0.16
HIGH_REFRACTORY_S = 0.05  # high-band events (hats/ghost notes) can be 16ths

PLL_REJECT_WINDOW = 12        # attempts considered for the rolling reject rate
PLL_REJECT_RATE_LIMIT = 0.55  # above this fraction, distrust the lock (not just a streak —
                               # a bad grid rejects every OTHER correct beat, which never
                               # forms a long consecutive streak but is still clearly wrong).
                               # Tuned against 3 real songs, not just synthetic drums: real
                               # mixed audio (bass, other percussion bleeding into the kick
                               # band) throws more off-grid onsets than a clean drum loop
                               # without the lock actually being wrong, so 0.4 was
                               # re-bootstrapping far more than necessary on real material.
PLL_REJECT_MIN_SAMPLES = 8    # don't judge the rate until the window has enough data
PLL_LOCK_TOLERANCE = 0.20     # was 0.15 — same real-song tuning; a touch more slack per onset
                               # keeps genuine beats from tripping the reject-rate counter at all
PLL_PHASE_GAIN = 0.35
PLL_PERIOD_GAIN = 0.15       # starting weight of the 1st accepted period estimate
PLL_PERIOD_GAIN_MIN = 0.03   # floor once locked a while — still tracks real tempo drift
PLL_PERIOD_GAIN_VIRTUAL_N = 1.0 / PLL_PERIOD_GAIN - 1.0  # makes accept_count=1 reproduce PLL_PERIOD_GAIN
PLL_BPM_MIN = 50.0
PLL_BPM_MAX = 220.0

QUANTUM_MIN_S = 60.0 / 400.0 / 4  # ~400bpm 16th notes, upper bound of plausibility
QUANTUM_MAX_S = 60.0 / 50.0 / 2   # ~50bpm 8th notes, lower bound
QUANTUM_STEPS = 60
QUANTUM_WINDOW = 32
QUANTUM_BLEND = 0.08        # starting weight — early on, this is what catches octave errors
QUANTUM_BLEND_MIN = 0.01    # floor once the kick-only lock has plenty of evidence
QUANTUM_BLEND_VIRTUAL_N = 1.0 / QUANTUM_BLEND - 1.0


class OnePole:
    """One-pole IIR, used as either a low-pass or (x - lowpass) high-pass."""

    def __init__(self, cutoff_hz, sample_rate, mode="lp"):
        dt = 1.0 / sample_rate
        rc = 1.0 / (2 * math.pi * cutoff_hz)
        self.alpha = dt / (rc + dt)
        self.mode = mode
        self.y = 0.0

    def process(self, x):
        self.y += self.alpha * (x - self.y)
        return self.y if self.mode == "lp" else x - self.y


class BandFilter:
    """Chains OnePole stages: 'lp' = kick band, 'hp' = high band (HP then LP)."""

    def __init__(self, sample_rate, kind):
        # Two cascaded one-pole stages per band (~12dB/octave) — a single
        # stage's shallow 6dB/octave rolloff let a sharp snare/hi-hat
        # transient's broadband energy bleed through the kick low-pass.
        # High-band deliberately has no upper ceiling: hi-hats carry most of
        # their energy well above 5-8kHz, and per the plan that content is
        # useful (not noise) for period-refinement, so capping it would only
        # throw away the data this channel exists to use.
        if kind == "lp":
            self.stages = [
                OnePole(KICK_LP_HZ, sample_rate, "lp"),
                OnePole(KICK_LP_HZ, sample_rate, "lp"),
            ]
        else:
            self.stages = [
                OnePole(HIGH_HP_HZ, sample_rate, "hp"),
                OnePole(HIGH_HP_HZ, sample_rate, "hp"),
            ]

    def process(self, x):
        for s in self.stages:
            x = s.process(x)
        return x


class OnsetDetector:
    """Envelope-follower drum trigger: fast/slow EMA + adaptive threshold."""

    def __init__(self, sample_rate, label, refractory_s):
        self.label = label
        self.refractory_s = refractory_s
        dt = 1.0 / sample_rate
        self.fast_alpha = dt / (ENV_FAST_S + dt)
        self.slow_alpha = dt / (ENV_SLOW_S + dt)
        self.fast = 0.0
        self.slow = 1e-6
        self.last_onset_t = -1e9
        self.armed = True

    def process(self, sample, t):
        mag = abs(sample)
        self.fast += self.fast_alpha * (mag - self.fast)
        self.slow += self.slow_alpha * (mag - self.slow)
        ratio = self.fast / self.slow if self.slow else 0.0
        # Edge-triggered with hysteresis, not level-triggered: a single hit's decay
        # tail routinely stays above THRESH_RATIO for longer than refractory_s (a
        # kick's envelope doesn't clear 1.8x slow in 160ms), so a naive "fire any
        # sample above threshold, outside refractory" re-fires on that hit's own
        # tail. Only re-arm once the ratio has settled well below threshold
        # (THRESH_RATIO_LOW), then require a fresh rising edge above THRESH_RATIO —
        # refractory_s becomes a secondary minimum spacing, not the sole gate.
        if not self.armed:
            if ratio < THRESH_RATIO_LOW:
                self.armed = True
            return False
        if ratio > THRESH_RATIO and self.fast > NOISE_FLOOR and t - self.last_onset_t >= self.refractory_s:
            self.last_onset_t = t
            self.armed = False
            return True
        return False


class QuantumEstimator:
    """High-band inter-onset-interval clustering -> finest common pulse."""

    def __init__(self):
        self.times = []

    def add(self, t):
        self.times.append(t)
        if len(self.times) > QUANTUM_WINDOW:
            self.times.pop(0)

    def estimate(self):
        if len(self.times) < 4:
            return None
        iois = [b - a for a, b in zip(self.times, self.times[1:]) if b - a > 0.02]
        if len(iois) < 3:
            return None
        # Any submultiple of the true quantum also "explains" the data
        # (perfectly, even) — e.g. 39ms and 58ms both evenly divide a true
        # 117ms 16th-note spacing. Score every candidate, then walk from the
        # largest quantum down and take the first one that explains the
        # intervals well, rather than whichever scores marginally highest.
        candidates = []
        steps = QUANTUM_STEPS
        for i in range(steps):
            q = QUANTUM_MIN_S + (QUANTUM_MAX_S - QUANTUM_MIN_S) * i / (steps - 1)
            per_ioi = []
            for ioi in iois:
                n = round(ioi / q)
                if n < 1:
                    continue
                err = abs(ioi - n * q) / q
                per_ioi.append(max(0.0, 1.0 - err * 4))
            norm_score = sum(per_ioi) / len(iois) if per_ioi else 0.0
            candidates.append((q, norm_score))
        for q, norm_score in sorted(candidates, key=lambda c: -c[0]):
            if norm_score >= 0.85:
                return q
        return max(candidates, key=lambda c: c[1])[0]


class BeatPLL:
    """Kick-anchored phase/period lock, refined by an optional quantum hint."""

    def __init__(self):
        self.period = None
        self.phase = None
        self.last_accepted_t = None
        self.locked = False
        self.pending = []
        self.accept_count = 0
        self.outcomes = deque(maxlen=PLL_REJECT_WINDOW)

    @property
    def bpm(self):
        return 60.0 / self.period if self.period else None

    def _bootstrap(self, t):
        self.pending.append(t)
        if len(self.pending) < 4:
            return
        iois = sorted(b - a for a, b in zip(self.pending, self.pending[1:]))
        median = iois[len(iois) // 2]
        period, bpm = median, (60.0 / median if median > 0 else 0)
        if bpm and bpm < PLL_BPM_MIN:
            # A kick pattern that only hits every 2nd/3rd/4th beat (half-time,
            # "four on the floor but every other bar", etc.) has a kick-to-kick
            # median below any plausible tactus — without this, a bootstrap window
            # that happens to sample pure kicks (no other band's bleed-through
            # onset to shorten the median by luck) rejects forever and never
            # locks, since nothing here ever re-examines subdivisions of the
            # median itself, only the raw value.
            for d in (2, 3, 4):
                cand_period = median / d
                cand_bpm = 60.0 / cand_period
                if PLL_BPM_MIN <= cand_bpm <= PLL_BPM_MAX:
                    period, bpm = cand_period, cand_bpm
                    break
        if PLL_BPM_MIN <= bpm <= PLL_BPM_MAX:
            self.period = period
            self.phase = self.pending[-1]
            self.last_accepted_t = self.pending[-1]
            self.locked = True
        elif len(self.pending) > 8:
            self.pending.pop(0)

    def update_kick(self, t):
        if not self.locked:
            self._bootstrap(t)
            return False
        predicted = (t - self.phase) % self.period
        error = predicted if predicted < self.period / 2 else predicted - self.period
        if abs(error) > self.period * PLL_LOCK_TOLERANCE:
            self.outcomes.append(False)
            # A wrong grid from a bad bootstrap doesn't necessarily reject every
            # beat — e.g. locking to 2/3 of the true period rejects every OTHER
            # correct beat forever (a stable 50% miss rate), which never forms a
            # long consecutive streak. Judge the ROLLING RATE, not a streak: once
            # enough of the recent window has been "syncopated", distrust the lock
            # and re-bootstrap fresh from recent onsets instead of staying stuck.
            if (len(self.outcomes) >= PLL_REJECT_MIN_SAMPLES
                    and sum(1 for ok in self.outcomes if not ok) / len(self.outcomes)
                    > PLL_REJECT_RATE_LIMIT):
                self.locked = False
                self.pending = [t]
                self.accept_count = 0
                self.outcomes.clear()
            return False
        self.outcomes.append(True)
        self.phase += PLL_PHASE_GAIN * error
        if self.last_accepted_t is not None:
            delta = t - self.last_accepted_t
            n = max(1, round(delta / self.period))
            period_est = delta / n
            if PLL_BPM_MIN <= 60.0 / period_est <= PLL_BPM_MAX:
                self.accept_count += 1
                # Running-average gain: starts at PLL_PERIOD_GAIN (respond fast
                # right after lock) and shrinks like 1/n as accepted kicks pile up,
                # so the estimate keeps tightening with evidence instead of
                # orbiting a fixed-EMA noise floor forever. Floored at
                # PLL_PERIOD_GAIN_MIN so a real tempo change (DJ ramp) still gets
                # tracked instead of the estimate ossifying completely.
                gain = max(PLL_PERIOD_GAIN_MIN,
                           1.0 / (PLL_PERIOD_GAIN_VIRTUAL_N + self.accept_count))
                self.period += gain * (period_est - self.period)
        self.last_accepted_t = t
        return True

    def apply_quantum_hint(self, quantum):
        if not self.locked or quantum is None:
            return
        n = round(self.period / quantum)
        if n < 1:
            return
        hinted = quantum * n
        if PLL_BPM_MIN <= 60.0 / hinted <= PLL_BPM_MAX:
            # The quantum grid (coarse, hi-hat-derived) exists to catch octave
            # errors (kick-only period locked to 2x/3x truth), not to fine-tune an
            # already-good kick lock — its own resolution has multi-ms error that,
            # multiplied by n and applied every 2s indefinitely, would out-vote a
            # kick-only estimate that's actually more precise. Same fix as the
            # period gain: fade this hint out as accepted-kick evidence piles up.
            gain = max(QUANTUM_BLEND_MIN,
                       1.0 / (QUANTUM_BLEND_VIRTUAL_N + self.accept_count))
            self.period += gain * (hinted - self.period)


def read_wav(path):
    with wave.open(path, "rb") as wf:
        sample_rate = wf.getframerate()
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
    if sampwidth != 2:
        raise SystemExit(f"Only 16-bit PCM WAV supported (got {sampwidth*8}-bit)")
    samples = array.array("h")
    samples.frombytes(raw)
    return samples, sample_rate, n_channels


def run(path, stereo_split, verbose):
    samples, sample_rate, n_channels = read_wav(path)
    print(f"Loaded {path}: {sample_rate}Hz, {n_channels}ch, "
          f"{len(samples)//max(n_channels,1)/sample_rate:.1f}s")

    if n_channels == 2 and stereo_split:
        kick_raw = samples[0::2]
        high_raw = samples[1::2]
        print("Mode: stereo split (L=kick, R=high-band)")
    elif n_channels == 2:
        kick_raw = high_raw = [(samples[i] + samples[i + 1]) // 2
                                for i in range(0, len(samples) - 1, 2)]
        print("Mode: mono-summed stereo, band-split in software")
    else:
        kick_raw = high_raw = samples
        print("Mode: mono, band-split in software")

    kick_filt = BandFilter(sample_rate, "lp")
    high_filt = BandFilter(sample_rate, "hp")
    kick_onset = OnsetDetector(sample_rate, "KICK", KICK_REFRACTORY_S)
    high_onset = OnsetDetector(sample_rate, "HIGH", HIGH_REFRACTORY_S)
    quantum_est = QuantumEstimator()
    pll = BeatPLL()

    n = len(kick_raw)
    last_report = -1.0
    beat_count = 0
    for i in range(n):
        t = i / sample_rate
        kv = kick_filt.process(kick_raw[i])
        if kick_onset.process(kv, t):
            accepted = pll.update_kick(t)
            beat_count += 1
            if verbose:
                tag = "locked" if pll.locked else "bootstrapping"
                mark = "OK" if accepted or not pll.locked else "reject(syncopated)"
                bpm_s = f"{pll.bpm:.1f}" if pll.bpm else "--"
                print(f"[{t:7.2f}s] KICK  bpm={bpm_s:>6} {tag:12} {mark}")

        if kick_filt is not high_filt or kick_raw is not high_raw:
            hv = high_filt.process(high_raw[i])
            if high_onset.process(hv, t):
                quantum_est.add(t)
                if verbose:
                    print(f"[{t:7.2f}s] high-band onset")

        if pll.locked and t - last_report > 2.0:
            q = quantum_est.estimate()
            if q:
                pll.apply_quantum_hint(q)
            last_report = t
            q_ms = f"{q*1000:.0f}ms" if q else "--"
            print(f"[{t:7.2f}s] BPM={pll.bpm:6.1f}  "
                  f"(high-band quantum={q_ms}, only meaningful once "
                  f"hi-hats/ghost notes give it real 16th-note density)")

    print()
    print(f"Total kick onsets: {beat_count}")
    if pll.locked:
        print(f"Final locked BPM: {pll.bpm:.1f}")
    else:
        print("Never locked — try --verbose, or check the source has a "
              "clear enough kick, or loosen NOISE_FLOOR/THRESH_RATIO at "
              "the top of this file.")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("wav", help="Path to a PCM16 .wav file")
    ap.add_argument("--stereo-split", action="store_true",
                     help="Treat stereo L as kick, R as high-band")
    ap.add_argument("--verbose", action="store_true",
                     help="Print every onset, not just periodic BPM reports")
    args = ap.parse_args()
    run(args.wav, args.stereo_split, args.verbose)


if __name__ == "__main__":
    main()
