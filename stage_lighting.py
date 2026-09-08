#!/usr/bin/env python3
"""
Stage Lighting Controller

Sim mode (default):  python3 stage_lighting.py
Real bulbs:          python3 stage_lighting.py --bulbs 192.168.68.62,192.168.68.x
"""

import argparse
import array
import audioop
import base64
import colorsys
import ctypes
import hmac
import ipaddress
import json
import math
import multiprocessing
import operator
import os
import queue
import random
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import traceback
import time
import urllib.parse
from multiprocessing import sharedctypes as mp_sharedctypes
try:
    import webbrowser
except ImportError:
    webbrowser = None
try:
    import ossaudiodev   # Linux-only stdlib OSS capture — the router's vendor package feed has
except ImportError:      # no arecord/alsa-utils build for its target, so audio capture goes
    ossaudiodev = None   # straight through /dev/dsp instead of shelling out. Absent on macOS.
import socketserver
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


# ── Tap Tempo ─────────────────────────────────────────────────────────────────

class TapTempo:
    DEFAULT_BPM = 100.0
    # 32, not 10. The window is the evidence: with a proper fit (see _fit) accuracy keeps
    # improving for as long as the operator keeps tapping, and a 10-tap cap threw that away —
    # measured, the old estimator stopped improving at 10 taps and then WORSENED as the sliding
    # window re-rolled its two endpoints (0.60 -> 0.66 BPM rms at 100 BPM). 32 taps is ~19s at
    # 100 BPM, and RESET_AFTER still ends the window whenever the operator stops.
    MAX_TAPS = 32
    RESET_AFTER = 4.0
    # Don't act on two taps. One interval is a 6 BPM rms estimate (worst case 23 BPM out at
    # 100 BPM) — handing that to the rig and to the PLL is the single most visible source of
    # "the tempo jumped when I tapped". Three taps is 2.9 rms, four is 2.0, and every tap after
    # that tightens it, so waiting one extra tap costs a moment and buys the whole difference.
    MIN_TAPS = 3
    # Don't let the outlier gate run off a fit that hasn't earned it. A 3-tap window carries ~5%
    # period error, and gating later taps against it with a +-0.22-beat window goes wrong in both
    # directions: it rounds beat indices to the wrong integer (which corrupts the window
    # permanently), or it rejects good taps wholesale (which keeps the window small and the fit
    # bad — a self-sustaining trap). Below this many taps, take the operator at their word and
    # assume consecutive beats; the fit is accurate enough to police itself from here up.
    GATE_MIN_TAPS = 6
    # How far off the fitted grid a new tap has to land to mean "different tempo" rather than
    # "jitter on this one", as a fraction of a beat. Beyond this we restart the window instead
    # of averaging two tempos into a number that is neither. 0.22 because the interesting change
    # to catch — 100 -> 140 BPM — only moves a SINGLE interval by 0.29 of a beat, so a looser
    # threshold silently absorbs a real tempo change into the old grid; against finger jitter
    # (sigma*sqrt(2) ~= 35ms, i.e. 0.06 of a beat) it still sits well over 3 sigma, and the
    # two-consecutive rule below covers the rest.
    OUTLIER_FRACTION = 0.22
    OUTLIER_RUN = 3            # off-grid taps that must agree with each other to mean "new tempo"
    OUTLIER_AGREE = 0.07       # how closely those taps' own intervals must match, relative.
                               # Measured over 24-tap runs: loosening to 0.12 lets three
                               # merely jittery taps pass as a tempo change and throw away
                               # a converged window (worst-case error 12.5 BPM vs 2.1).
                               # Demanding a 4th agreeing tap instead stops REAL changes
                               # being detected at all, so the run stays at 3 and the
                               # agreement test does the work.
    OUTLIER_DISTINCT = 0.08    # ...and how far the new tempo must sit from the current one
    STALL_REJECTS = 5          # consecutive rejections that mean the fit itself is wrong

    def __init__(self):
        self._taps = []
        self._outliers = []         # off-grid taps held back until they agree on a new tempo
        self._rejects = 0           # consecutive rejections, to break a frozen-window deadlock
        self._committed_bpm = None  # last bpm a full window ever produced. Holds the rig steady
                                    # through the first taps of a NEW window, so restarting a tap
                                    # sequence never snaps the tempo to DEFAULT_BPM on the way.
        self._external_bpm = None   # set by AudioTempoDetector while tempo_source == "audio";
                                     # overrides tap-derived bpm without touching _taps, so
                                     # switching back to manual resumes exactly where taps left off

    def set_external_bpm(self, bpm):
        """Audio-tempo mode: override bpm directly from the PLL's lock, bypassing the tap-average
        math (built for human tap timing, not a continuously-updating audio estimate)."""
        self._external_bpm = bpm

    def clear_external_bpm(self):
        """Return to tap-derived bpm — called when audio mode is disabled."""
        self._external_bpm = None

    @staticmethod
    def _fit(taps):
        """Least-squares fit of (beat_index, time) pairs onto a grid t = a + b*k. Returns (a, b).

        The old estimator averaged CONSECUTIVE DELTAS, and that sum telescopes:
        sum(t[i]-t[i-1]) is just t[-1]-t[0], so the mean was (last - first)/(n-1) and every
        tap in between contributed exactly nothing. Tapping longer never converged — it just
        re-rolled the two noisiest samples available. A real fit uses all n taps, and its error
        falls off like n^-1.5 instead of n^-1 (measured: 3x better by 16 taps, and still
        improving where the old one had flat-lined).

        Beat indices are CARRIED with each tap (assigned once, when the tap is accepted) rather
        than re-derived here from a median interval. Re-deriving them is unsound as soon as the
        window has holes — a skipped tap, or one dropped as a slip — because the median interval
        then lands on two beats and every index halves, i.e. the fit reports half tempo. That
        octave error showed up as 49 BPM readings on a 100 BPM tap sequence."""
        n = len(taps)
        if n < 2:
            return None
        mk = sum(k for k, _ in taps) / n
        mt = sum(t for _, t in taps) / n
        denom = sum((k - mk) ** 2 for k, _ in taps)
        if denom <= 0:
            return None
        b = sum((k - mk) * (t - mt) for k, t in taps) / denom
        if b <= 0:
            return None
        return mt - b * mk, b

    @classmethod
    def _tempo_change(cls, taps, current_period):
        """Do these off-grid taps agree with each other on a single new, plausible tempo?"""
        if len(taps) < cls.OUTLIER_RUN:
            return False
        d = [taps[i] - taps[i - 1] for i in range(1, len(taps))]
        mean = sum(d) / len(d)
        if mean <= 0 or not (AUDIO_PLL_BPM_MIN <= 60.0 / mean <= AUDIO_PLL_BPM_MAX):
            return False
        if (max(d) - min(d)) / mean > cls.OUTLIER_AGREE:
            return False
        # And it has to actually be a DIFFERENT tempo. Without this, a run of jittery taps that
        # happen to agree with each other rebuilds the window onto essentially the current tempo
        # — throwing away a converged fit to replace it with a 3-tap one, which showed up as rare
        # 30+ BPM excursions at high tap jitter.
        return abs(mean - current_period) / current_period > cls.OUTLIER_DISTINCT

    def _window_bpm(self):
        """BPM from the current window, or None if it can't yet be trusted."""
        if len(self._taps) < self.MIN_TAPS:
            return None
        fit = self._fit(self._taps)
        if not fit:
            return None
        bpm = 60.0 / fit[1]
        return bpm if AUDIO_PLL_BPM_MIN <= bpm <= AUDIO_PLL_BPM_MAX else None

    def tap(self):
        now = time.time()
        step = 1                       # beats between the previous accepted tap and this one
        # Everything below is judged against the last tap SEEN, held-back outliers included. Using
        # the last ACCEPTED tap instead lets the reference stand still while taps are held back, so
        # the gap keeps growing until it happens to land near a multiple of the old period — at
        # which point a genuine tempo change reads as on-grid and is silently absorbed. That is
        # exactly how a 100 -> 140 change came out as 98.3.
        if ((self._outliers and now - self._outliers[-1] > self.RESET_AFTER)
                or (self._taps and not self._outliers
                    and now - self._taps[-1][1] > self.RESET_AFTER)):
            self._taps = []
            self._outliers = []
            self._rejects = 0
        elif len(self._taps) >= self.GATE_MIN_TAPS:
            # Judge the new tap against the grid the window actually fits, not against a ratio of
            # two recent intervals. The old test (last-3 implying >20% FASTER) was one-sided — it
            # could not see the operator slowing down at all — and it fired on ordinary finger
            # jitter, truncating a good window to 3 taps and throwing away hard-won accuracy.
            #
            # Measure the residual against the PREVIOUS TAP, not by extrapolating from the
            # window's first tap: extrapolating multiplies the fit's own period error by the beat
            # index, so an early (still-inaccurate) window manufactures outliers, which reset the
            # window, which keeps it inaccurate. That cycle fired 16 times per 200 runs at
            # 140 BPM and was the whole reason accuracy stopped improving with more taps.
            fit = self._fit(self._taps)
            if fit:
                b = fit[1]
                # A run of held-back taps that agree on a new tempo wins outright, and is checked
                # BEFORE the on-grid test. Otherwise a tap can pass the on-grid test by landing
                # near a multiple of the OLD period, and a genuine tempo change gets absorbed.
                cand = (self._outliers + [now])[-self.OUTLIER_RUN:]
                if self._tempo_change(cand, b):
                    self._taps = [(i, t) for i, t in enumerate(cand)]
                    self._outliers = []
                    self._rejects = 0
                    return round(self.bpm, 1)
                # Otherwise judge this tap against the grid it would actually JOIN — the accepted
                # window's — using the same gap for the verdict and for the beat index. Judging
                # the verdict against a held-back tap instead let a tap that was off the accepted
                # grid be accepted onto it anyway, with a rounded index that came out one beat
                # wrong; a single wrong index corrupts the fit permanently (observed: a 100 BPM
                # sequence reading 124 after one tap landed on index 6 instead of 5).
                gap = now - self._taps[-1][1]
                step = max(1, round(gap / b))
                resid = gap - step * b
                if abs(resid) > self.OUTLIER_FRACTION * b:
                    # What separates "the operator slipped" from "the operator changed tempo" is
                    # NOT how far off one tap landed — a big residual is ambiguous and a threshold
                    # tuned to catch 100->140 (0.29 of a beat) inevitably also catches ordinary
                    # jitter. What separates them is whether the off-grid taps AGREE WITH EACH
                    # OTHER at some new period. Slips scatter; a tempo change is self-consistent.
                    # So collect off-grid taps and only rebuild once enough of them describe one
                    # coherent new tempo; anything else is noise and gets dropped.
                    self._outliers.append(now)
                    if len(self._outliers) > self.OUTLIER_RUN:
                        self._outliers.pop(0)
                    self._rejects += 1
                    # Anti-deadlock, and it is not optional. A fit that is only slightly wrong
                    # puts every honest tap a hair outside the gate, yet the true tempo is too
                    # CLOSE to the wrong one to pass the distinctness test above — so taps are
                    # rejected forever and the window can never correct itself. Observed: a
                    # 140 BPM sequence frozen at 143.6 for every one of 24 taps. Sustained
                    # rejection is itself the proof the grid is wrong, whatever the residuals
                    # say, so rebuild from the taps we have been throwing away.
                    if self._rejects >= self.STALL_REJECTS and len(self._outliers) >= 2:
                        self._taps = [(i, t) for i, t in enumerate(self._outliers)]
                        self._outliers = []
                        self._rejects = 0
                    return round(self.bpm, 1)
                self._outliers = []
                self._rejects = 0
        self._taps.append(((self._taps[-1][0] + step) if self._taps else 0, now))
        if len(self._taps) > self.MAX_TAPS:
            self._taps = self._taps[-self.MAX_TAPS:]
        bpm = self._window_bpm()
        if bpm is not None:
            self._committed_bpm = bpm
        return round(self.bpm, 1)

    @property
    def first_tap(self):
        return self._taps[0][1] if self._taps else time.time()

    @property
    def tap_bpm(self):
        """BPM from the tap window ALONE — what the operator's fingers actually asked for,
        independent of any audio override. None until there are two taps to measure.

        Callers that want "the tempo the rig is running on" want .bpm; callers acting ON a tap
        want this. Reading .bpm there is a trap: while Auto Tap is driving, it returns the
        AUDIO tempo, so a /tap handler using it feeds the detector back its own current estimate
        and the tap silently does nothing at all.

        None until MIN_TAPS taps: callers act on this, and acting on a two-tap estimate is how
        a tapped tempo used to lurch to a wrong value before settling."""
        return self._window_bpm()

    @property
    def bpm(self):
        if self._external_bpm is not None:
            return self._external_bpm
        # _committed_bpm before DEFAULT_BPM: while a new tap window is still filling, the right
        # tempo to run on is the last one the operator established — not 100.
        return self._window_bpm() or self._committed_bpm or self.DEFAULT_BPM

    @property
    def beat_seconds(self):
        return 60.0 / self.bpm


# ── Audio-sensed tempo (kick-triggered BPM) ─────────────────────────────────────
# Ported from stage_lighting/tempo_detect_prototype.py (offline-validated against a synthetic
# click track — see ~/.claude/plans/snoopy-mixing-lovelace.md for the full design writeup).
# Stdlib-only, O(1) per audio sample — the router's MT7621 MIPS CPU has no numpy/scipy/aubio.

AUDIO_SAMPLE_RATE = 16000     # RETRY of the 2026-08-31 16kHz experiment (see
                               # scratchpad/findings_2026-08-31_capture_rate_latency.md for the
                               # first attempt and its revert). The OSS driver hands out fixed-size
                               # BYTE fragments per read(), not fixed-TIME ones, so a higher rate
                               # genuinely shrinks the fragment-delivery floor (measured live:
                               # 0.512s -> 0.128s, onset detection itself 1.1-1.7s -> 0.664s). The
                               # first attempt broke Auto Dim's undim-exit debounce because
                               # AUDIO_DIM_QUIET_S=0.3s was implicitly relying on the OLD 0.512s
                               # chunk size to smooth over ordinary inter-hit gaps -- at finer
                               # granularity, real gaps (measured up to 0.48s p90 on sparse
                               # material) crossed QUIET_S and repeatedly reset loud_since. Fixed
                               # this time by raising QUIET_S above the measured gap distribution
                               # (see its own comment) and shrinking AUDIO_DIM_ENTER_S by the same
                               # amount so the total dim-IN latency is unchanged -- only the
                               # undim-exit path should get faster. SOUND_S/EXIT_S untouched: the
                               # flapping mechanism only involves QUIET_S (see state-machine
                               # comment at _beat_pulse_loop).
AUDIO_DECIMATED_RATE = 1000    # rate the onset/PLL chain actually runs at, after block-averaging
                               # the captured stream down (see _capture_loop). The router can't
                               # run that chain per-sample at the capture rate — measured at 0.23x
                               # real time before this — and the kick band is under 150Hz, so
                               # there's an order of magnitude of headroom here.
AUDIO_KICK_LP_HZ = 150.0
AUDIO_HIGH_HP_HZ = 150.0
AUDIO_ENV_FAST_S = 0.008
AUDIO_ENV_SLOW_S = 1.5
AUDIO_THRESH_RATIO = 1.8
AUDIO_THRESH_RATIO_LOW = 1.1     # re-arm floor: must be well BELOW THRESH_RATIO, not just under it
AUDIO_NOISE_FLOOR = 40.0
AUDIO_KICK_REFRACTORY_S = 0.16
# The kick trigger used to compare its fast envelope against a slow (1.5s) envelope of recent
# loudness (AUDIO_THRESH_RATIO above) — self-normalizing, so a set that gets louder over the night
# doesn't need retuning, but also means the bar a transient must clear never actually rises with
# the room, so any transient inside louder background music could keep clearing it just as easily
# as before. Kick now instead compares its fast envelope against a FIXED floor that never adapts:
AUDIO_KICK_ABS_THRESH = 1500.0      # fixed fast-envelope floor a kick must clear (of 32767).
                                     # The first cut (6000) was picked by reading code, not by
                                     # measuring the actual envelope this produces — offline replay
                                     # of the repo's own test WAVs through this exact LP+envelope
                                     # chain (150Hz 2-stage LP, 8ms fast EMA) tops out around
                                     # 5700-8800 in the BEST case (full-scale digital file audio);
                                     # the real path is a speaker into the dongle's mic, which this
                                     # codebase has separately confirmed reads substantially quieter
                                     # and lower-contrast than file audio (see AUDIO_SNARE_AGREE
                                     # comment above). 6000 left ~zero margin even on paper and
                                     # never fired for real (kick never onsets -> PLL never updates
                                     # -> confidence stuck at 0%). Use audio_kick_env in /state to
                                     # watch the live envelope against this floor next time it needs
                                     # tuning — don't pick blind again.
AUDIO_KICK_ABS_THRESH_LOW = 800.0   # re-arm floor: must settle well below ABS_THRESH first
AUDIO_HIGH_REFRACTORY_S = 0.05   # high-band events (hats/ghost notes) can be 16ths
AUDIO_PLL_LOCK_TOLERANCE = 0.20      # was 0.15 — tuned against 3 real songs, not just synthetic
                                      # drums: a touch more slack per onset keeps genuine beats
                                      # from tripping the reject-rate counter at all
AUDIO_PLL_PHASE_GAIN = 0.35
AUDIO_PLL_SNARE_PHASE_SCALE = 0.5    # snare-sourced accepts nudge phase at half kick's gain —
                                      # kick stays the primary phase authority; snare reinforces
                                      # without being able to swing the grid as hard on its own
                                      # noisier onsets (see update_kick's source param)
AUDIO_PLL_PERIOD_GAIN = 0.15         # starting weight of the 1st accepted period estimate
AUDIO_PLL_PERIOD_GAIN_MIN = 0.03     # floor once locked a while — still tracks real tempo drift
# TRIED AND REVERTED 2026-08-31: a "trend" gain boost (detect N consecutive bpm_hist entries
# drifting one direction, temporarily raise the period gain) to fix a measured 5-7 BPM lag behind
# a moving tempo (scratchpad/ramp_wav/*.wav, converted from "Speeding Up Beat 100 to 110.mp3" /
# "Slowing Down Beat 100 to 90.mp3"). It reduced the ramp lag only marginally, and REGRESSED
# accuracy on steady material — offline_regression-style scoring on the standard 3-file corpus
# dropped "Long Test Song at 139.618.wav" right% 70.5%->60.3% and added excursions on 2/3 files,
# because ordinary onset-timing noise on real material looks enough like a short trend to
# false-trigger the faster gain. The lag is real and still open; this particular fix isn't it —
# see [[bpm-snare-stability-improvements]] before trying again.
AUDIO_PLL_PERIOD_GAIN_VIRTUAL_N = 1.0 / AUDIO_PLL_PERIOD_GAIN - 1.0
AUDIO_PLL_GAIN_FULL_N = 1.0 / AUDIO_PLL_PERIOD_GAIN_MIN - AUDIO_PLL_PERIOD_GAIN_VIRTUAL_N
                                      # accept_count at which the period gain schedule above
                                      # bottoms out. This is a question about how fast to chase
                                      # tempo DRIFT, and nothing else — confidence used to reuse
                                      # it as "fully converged", which is why it needed ~28
                                      # accepted kicks to mean anything. See _BeatPLL.confidence.
AUDIO_PLL_CONF_WINDOW = 10       # accepted kicks of reported-BPM history behind the confidence
                                 # stability term. Roughly 5s of music at a typical accept rate:
                                 # long enough that onset jitter averages out, short enough that
                                 # confidence reacts within a phrase when the grid starts moving.
AUDIO_PLL_CONF_SPREAD_FULL = 0.10  # relative BPM spread (max-min over mean) across that window at
                                 # which the stability term hits 0. Swept over the repo's five
                                 # known-BPM WAVs (scratchpad/tempo_conf_bench.py): at this pair
                                 # of values the three files the detector genuinely nails settle
                                 # around 0.85 and clear AUDIO_CONF_HIGH within ~7s of locking,
                                 # while the two it does NOT (one hunting between octaves, one
                                 # re-bootstrapping five times in 40s) never exceed 0.23 — under
                                 # AUDIO_CONF_MID, so a bad grid neither earns the faster Beat
                                 # Light nor arms the auto song-change heuristic. Looser than it
                                 # sounds by design: it is a LINEAR ramp, so an ordinary ~3%
                                 # working wobble still costs ~30% of the score. Widening it
                                 # further buys a second or two of lock time but starts eroding
                                 # that margin; a shorter window than 10 erodes it much faster
                                 # (a bad grid can look still for 8 kicks, not for 10).
AUDIO_PLL_REJECT_WINDOW = 12         # attempts considered for the rolling reject rate
AUDIO_PLL_REJECT_RATE_LIMIT = 0.55   # above this fraction, distrust the lock (not just a streak —
                                      # a bad grid rejects every OTHER correct beat, which never
                                      # forms a long consecutive streak but is still clearly wrong).
                                      # Real mixed audio (bass, other percussion bleeding into the
                                      # kick band) throws more off-grid onsets than a clean drum
                                      # loop without the lock actually being wrong, so 0.4 was
                                      # re-bootstrapping far more than necessary on real material.
AUDIO_PLL_REJECT_MIN_SAMPLES = 8     # don't judge the rate until the window has enough data
AUDIO_PLL_TAP_BPM_MIN = 40.0     # a deliberate tap is allowed a WIDER range than the auto
AUDIO_PLL_TAP_BPM_MAX = 300.0    # bootstrap's [PLL_BPM_MIN, PLL_BPM_MAX]: those bounds exist to
                                 # reject nonsense the kick detector inferred on its own, and a
                                 # human tap is not that. Without the wider range, double-time on
                                 # anything above 110 BPM (256 on a 128 track) falls outside and
                                 # the tap is silently ignored — which is exactly the halve/double
                                 # control this is for. Period updates and quantum hints keep the
                                 # narrow bounds, so a tap out there simply freezes the period at
                                 # what was tapped and only the phase keeps tracking.
AUDIO_PLL_OFFBEAT_TOL = 0.05     # how close (as a fraction of the PERIOD) a kick must land to the
                                 # half-beat to read as an off-beat hit rather than a rejection, on
                                 # a tap-seeded grid only — see _on_offbeat_grid. Deliberately much
                                 # tighter than PLL_LOCK_TOLERANCE: measured over a range of
                                 # seed/real tempo pairs, this excuses ~100% of hits from a true
                                 # half/double-time relationship and only ~10% from an unrelated
                                 # tempo. Widening it (or adding a /4 subdivision) starts excusing
                                 # enough of an unrelated tempo's kicks to keep a stale grid alive.
AUDIO_PLL_OCTAVE_MIN_SAMPLES = 4     # rejections needed before calling a pattern an octave error
AUDIO_PLL_OCTAVE_FRACTION = 0.7      # ...and the fraction of them that must be on the half-beat
AUDIO_PLL_INERTIA_KICKS = 16         # accepted kicks before a grid earns full inertia (~8s)
AUDIO_PLL_REJECT_CONF_SCALE = 0.8    # how much of the gap to 100% rejection a fully-confident
                                     # grid earns before it may be abandoned. 0.8 turns the 0.55
                                     # base limit into 0.91 at confidence 1.0 — a settled tempo
                                     # survives a bad passage, a song change still overrides it.
AUDIO_PLL_REJECT_RATE_LIMIT_TAP = 0.50   # re-bootstrap threshold for a tap-seeded grid. LOWER than
                                 # the auto limit, not higher: with the off-beat grace above, a
                                 # correct half/double-time seed rejects almost nothing, while an
                                 # unrelated tempo still rejects ~55% — so tightening the limit is
                                 # what separates them, and a genuinely stale tap grid still gives
                                 # way to the music instead of being protected forever.
AUDIO_PLL_TAP_SEED_CONF = 0.5   # confidence a manual-tap seed starts at (see seed_from_tap) —
                                # well clear of the low/mid tiers, but below AUDIO_CONF_HIGH so
                                # the double-rate Beat Light still has to be earned by real kicks
                                # agreeing with the tapped grid
AUDIO_PLL_TAP_OCTAVE_TOL = 0.12  # how near an exact power of two a candidate tempo must sit before
                                # a manual tap is allowed to fold it. The point of tapping is to
                                # hand the rig the OCTAVE it cannot work out for itself, so while
                                # a tap is in force a candidate that is 2x or 0.5x the tapped
                                # tempo is adopted at the TAPPED octave (see
                                # _BeatPLL._fold_to_tap_octave) rather than rejected: an estimator
                                # insisting on 164 against a tapped 82 gets adopted AS 82, so its
                                # finer tempo tracking is kept and only the octave jump is
                                # forbidden. Rejecting instead would freeze the tempo, trading an
                                # octave error for a slow-motion phase error as the drummer drifts.
                                #
                                # Deliberately NOT a wide "stay near the tapped tempo" band. A
                                # sqrt(2) band would fold anything up to 41% away and so would
                                # pin the rig to the old tempo through a whole next song — it
                                # breaks the stale-tap-yields-to-the-music cases in
                                # tempo_pll_tests.py, which are real (tap 90, band actually
                                # playing 143). Only near-exact octave relationships are folded,
                                # because that is the specific error a human tap is qualified to
                                # settle. 0.12 is loose for what it has to catch — the estimator's
                                # octave errors are structurally exact 2x, not approximate — and
                                # tight enough that the nearest real case (140 tapped against 88
                                # playing, a ratio of 1.59) is 20% off an octave and passes
                                # through untouched.
AUDIO_PLL_TAP_OCTAVE_MAX = 2     # largest fold, in octaves. Beyond 4x/0.25x a disagreement is not
                                # an octave error, it is a different piece of music.
# Bootstrap: how many onsets to gather before proposing a period, and how the candidates are
# scored. MIN=8 costs ~3.5s at a typical onset rate before the first lock, and buys a window big
# enough that a wrong candidate cannot explain it by luck; the old 4-onset median could be
# satisfied by any two coincidental gaps.
AUDIO_PLL_BOOTSTRAP_MIN = 8
AUDIO_PLL_BOOTSTRAP_MAX = 16       # keep at most this many onsets in the bootstrap window
# The second (snare/clap) band costs 826ns per decimated sample against the kick band's 1071ns —
# 45% of the whole per-sample DSP budget — and it feeds nothing but _QuantumEstimator's octave
# cross-check. Measured on the router, the capture loop was running at 0.63-0.72x REAL TIME under
# playback+lighting load, with the clock forced to jump 7-10 times a minute; every one of those
# jumps is a phase discontinuity in the beat grid, which no amount of PLL tuning can survive.
# Dropping this band buys ~1.8x and puts the loop back above real time. It costs ~0.4 percentage
# points of offline tempo accuracy (0.48% -> 0.86% mean), which is a trade worth making: a grid
# built on a timebase that jumps is worth nothing at all. Re-enable once the loop has headroom.
AUDIO_HIGH_BAND = False
AUDIO_PLL_BOOTSTRAP_TOL_S = 0.05   # how near a grid line an onset must land to count, in SECONDS
                                   # (absolute on purpose — see _bootstrap: a period-relative
                                   # window silently rewards half tempo)
AUDIO_PLL_BOOTSTRAP_MIN_SCORE = 0.15   # ABOVE CHANCE, per onset, for a candidate to be trusted.
                                   # Swept against the ROUTER'S OWN CAPTURE as well as the clean
                                   # test files, because they disagree sharply: real wire audio
                                   # puts only ~24% of onsets on the true grid, and thresholds
                                   # that looked fine on files never locked at all off the mic.
AUDIO_PLL_BOOTSTRAP_CONTINUITY = 1.15  # bonus for re-locking onto the period we just lost
AUDIO_PLL_BPM_MIN = 50.0
AUDIO_PLL_BPM_MAX = 220.0
AUDIO_PLL_PREFER_BPM_MAX = 150.0   # absent a tap, most material this rig sees is under this — see
                                   # _BeatPLL._fold_below_preference. AUDIO_TEMPO_PRIOR_BPM (155,
                                   # below) is centered ABOVE this on purpose (it exists to cancel
                                   # autocorrelation's own bias toward the slower octave), which
                                   # means it sits closer in log-space to 200 than to 100 and can
                                   # itself tip an ambiguous ~100 BPM read up to ~200. This fold is
                                   # the cheap fix: it does not touch that tuned prior, it just
                                   # refuses to publish an audio-only (untapped) lock above the
                                   # preference ceiling when halving it is still a valid BPM.

# ---- the tempo estimator (see _TempoEstimator) --------------------------------------------------
# Measured, and this is the whole reason it exists: scoring discrete onset TIMES against candidate
# grids cannot tell the two long test files apart. Onset precision against the true grid is 30% on
# the file that locks 88% of the time and 33% on the file that locks 20% of the time, and widening
# the bootstrap window from 16 onsets to 40 made no difference. The information separating them is
# not in the onset list at all — it is in the strength of the hits and in everything the threshold
# and refractory gate threw away. Autocorrelating the ENVELOPE instead recovers it: 100% of cold
# 8-second windows on all three long files, against 20/88/87% for the shipping bootstrap.
AUDIO_ODF_RATE = 64.0              # onset-detection-function rate. A beat envelope has nothing
                                   # above ~20Hz, so 100Hz is generous; it also sets the lag
                                   # resolution (2% of a beat at 140 BPM, refined by interpolation
                                   # and then by the PLL itself).
AUDIO_ODF_STRIDE = 2               # look at every Nth decimated sample. The ODF wants the rough
                                   # peak of a 10ms block; sampling half of them finds the same
                                   # peak and halves the only per-sample cost this change adds.
AUDIO_ODF_WINDOW_S = 8.0           # autocorrelation window. Shorter loses the slow lags; longer
                                   # costs linearly and smears real tempo changes.
AUDIO_ODF_MIN_S = 4.0              # ...but start estimating from a PARTIAL window this long, with
                                   # the lag range limited to what the data can support. Otherwise
                                   # the old onset bootstrap locks at ~2.3s, before the estimator
                                   # can say anything, and every one of its mistakes then has to be
                                   # corrected later — which is an excursion the operator sees.
AUDIO_ODF_INTERVAL_S = 1.0         # how often to re-estimate the tempo, locked or not. Used to
                                   # back off to a slower "watchdog" cadence once locked+confident
                                   # — removed 2026-08-31, see the removal's own comment at the
                                   # call site (stage_lighting.py's capture loop) for why.
AUDIO_ODF_WARMUP_INTERVAL_S = 3.0  # floor on the above while a capture-backlog warm-up episode
                                   # is active (see _capture_loop's warmup_active tracker): the
                                   # autocorrelation is the single most expensive op in this loop
                                   # and normally runs MOST OFTEN (every AUDIO_ODF_INTERVAL_S)
                                   # exactly while unlocked — i.e. exactly when there is the least
                                   # CPU/GIL margin to spare, which is what let a slow start feed
                                   # its own backlog (2026-08-24 root-cause session). Backing off
                                   # here only during a genuine warm-up (not merely "unlocked",
                                   # which is the ordinary ~1-2s lock-hunt with no backlog problem)
                                   # gives capture more room to actually catch up.
# The band is the complement of the kick low-pass — `s - kick_lp`, which is a high-pass for one
# subtraction and no new filter state, because the kick low-pass value is already computed every
# sample. That matters: a second _BandFilter cost 826ns per decimated sample (45% of the whole DSP
# budget) and is what broke real time last session. Measured against a proper 150Hz two-pole
# high-pass, the free complement is not worse — it is slightly BETTER (100/100/100% of cold windows
# vs 98/100/100%), because onset detection does not need a clean corner.
AUDIO_ODF_MIN_PEAK = 1.6           # peak-to-mean of the scored autocorrelation below which the
                                   # window is called featureless (silence, applause, noise) and
                                   # no tempo is reported at all
# Autocorrelation on its own is hopeless here — 37% of windows, because a two-beat kick/snare
# pattern correlates most strongly at TWO beats and the octave error is structural, not noise.
# Two corrections, and both are needed (prior alone 72%, midpoint test alone 55%, together 92%):
AUDIO_TEMPO_PRIOR_BPM = 155.0      # (1) a perceptual tempo prior. Deliberately FASTER than the
AUDIO_TEMPO_PRIOR_SIGMA = 0.65     # ~120 BPM people usually quote, precisely because it is there
                                   # to cancel autocorrelation's structural bias toward the
                                   # slower level; sigma is in octaves.
AUDIO_TEMPO_MID_RATIO = 0.45       # (2) the metrical test: if the lines a finer grid ADDS carry
AUDIO_TEMPO_OCTAVE_WALK = 2        # at least this fraction of the chosen grid's own envelope
                                   # energy, they are beats too and the finer grid is the real
                                   # one. Halving is checked first (a two-beat kick/snare bar is
                                   # the common case), then the 3:2 case. WALK bounds how many
                                   # levels it may descend. This is the snare doing the job the
                                   # plan wanted it to do — read off the envelope rather than off
                                   # a second onset detector the loop cannot afford to run.
# How far a LOCKED grid may drift from the estimator before the estimator wins. This is not just
# about octaves. Measured on the 118.797 file, the estimator is right in 170 of 170 windows while
# the PLL spends four minutes at 133, 148 and 194 BPM — ratios of 1.12, 1.25 and 1.63, none of them
# an octave — so an octave-only correction fires never and fixes nothing. The PLL still owns fine
# period tracking (its resolution beats a 100Hz autocorrelation); it no longer owns the CHOICE.
AUDIO_TEMPO_ADOPT_TOL = 0.04       # beyond this the two disagree about the tempo, not the decimal
AUDIO_TEMPO_ADOPT_AGREE = 2        # consecutive agreeing estimates before the grid is rebuilt
AUDIO_TEMPO_ADOPT_TAP_AGREE = 5    # ...and the tougher bar for a grid the operator TAPPED in:
                                   # deliberate human input outranks the estimator until the
                                   # estimator has insisted for a good while
# Live-drumming demo 2026-08-31 (two sessions, same night): a real groove around 117 BPM kept
# getting regridded away and back -- 20+ regrids over ~5 minutes of actual continuous playing,
# nowhere near the "at most 1 relock/min" target. First attempt fixed only clean small-integer
# ratios (half/double/2:3/3:2 -- the classic rhythmic-subdivision confusions, e.g. a strong
# backbeat reads as its own tempo) with a much tougher fixed bar. Tracing the SECOND session's full
# recorded log found that wasn't the real shape of the problem: only 8 of 23 regrids were clean
# ratios like that -- the other 15 were just ORDINARY-sized disagreements (6-14%) clearing the same
# low bar constantly. A real drummer's minute-to-minute variation is not a short list of confusable
# fractions, it is noise across the whole range, and a single fixed vote count can't fit both "this
# is definitely spurious" and "this is definitely real" at every distance from the current lock.
#
# So this is a continuous function of HOW FAR the candidate is from the current lock, not a step:
# smaller disagreements clear fast, larger ones need proportionally more sustained agreement before
# they're trusted -- conceptually the same shape as an Allan-deviation confidence curve. A 1% drift
# converges in ~2s; a clean 2:3 (50% away) needs the better part of a minute of the estimator
# insisting before the grid moves. An ordinary DJ ramp is not penalized much by this either way:
# AUDIO_PLL_HINT_PULL_GAIN's continuous pull already tracks it smoothly within
# AUDIO_PLL_HINT_PULL_BOUND=0.20 without ever routing through this vote at all (see its own
# comment) -- by the time a full regrid vote is even relevant, the gap it's voting on has usually
# already been narrowed by the pull, so its own "how far away" input shrinks call over call.
AUDIO_TEMPO_ADOPT_AGREE_PER_PCT = 2.0  # extra consecutive agreeing estimates needed per 1% the
                                   # candidate differs from the current lock (symmetric either
                                   # direction). Chosen so 1% ~= 2s and 10% ~= 20s, per the
                                   # operator's own calibration example.
AUDIO_TEMPO_ADOPT_AGREE_MAX = 30       # ceiling -- even a persistent, genuinely-real large change
                                   # (rare mid-song, common between songs where a fresh bootstrap
                                   # runs instead of this path) still wins eventually rather than
                                   # being stuck forever
AUDIO_TEMPO_CONFIRM_SOUND_S = 1.0  # the estimator may only hold the LOCK up while the level gate
                                   # has heard something this recently — its window is 8s long and
                                   # would otherwise keep confirming a song that already stopped
AUDIO_TEMPO_RECENT = 16            # kick onsets kept for re-deriving phase on a rebuild
AUDIO_PLL_HINT_PULL_GAIN = 0.3     # continuous nudge of the locked period toward the estimator's
                                   # hint, every time apply_tempo_estimate runs -- separate from
                                   # the all-or-nothing ADOPT_TOL regrid above it. That regrid only
                                   # fires on a >4% disagreement, so a moving tempo that's merely a
                                   # couple % behind (which the kick-onset gain schedule alone is
                                   # too slow to close, especially once accept_count is high) just
                                   # sits there "close enough" forever. This closes that gap
                                   # continuously instead, at a gain gentle enough not to fight the
                                   # kick-driven refinement on ordinary material (measured: same or
                                   # better accuracy on 5/5 steady-tempo corpus files, one file's
                                   # error dropped from +2.96 to +0.14 BPM) while cutting tempo-ramp
                                   # lag roughly in half (measured on 2 ramp files, see
                                   # scratchpad/findings_2026-08-31_ramp_tracking_fix.md).
AUDIO_PLL_HINT_PULL_BOUND = 0.20   # ...but only when the hint and the current period already
                                   # roughly agree (within this fraction) -- an octave error is at
                                   # least ~50% off by construction, so this can never pull the
                                   # period toward a wrong octave, only fine-tune it toward a hint
                                   # that's already in the right neighborhood.
AUDIO_PLL_HINT_MIN_SCORE = 0.05    # above chance, per onset, for the kicks to accept the
                                   # estimator's grid. Far lower than the from-scratch threshold
                                   # because the period is not in question here — only the phase.
AUDIO_QUANTUM_MIN_S = 60.0 / 400.0 / 4
AUDIO_QUANTUM_MAX_S = 60.0 / 50.0 / 2
AUDIO_QUANTUM_STEPS = 60
AUDIO_QUANTUM_WINDOW = 32
AUDIO_QUANTUM_BLEND = 0.08          # starting weight — early on, this is what catches octave errors
AUDIO_QUANTUM_BLEND_MIN = 0.01      # floor once the kick-only lock has plenty of evidence
AUDIO_QUANTUM_BLEND_VIRTUAL_N = 1.0 / AUDIO_QUANTUM_BLEND - 1.0
AUDIO_LOCK_DROP_BEATS = 6.0    # no confirmed kick for this many BEATS -> report lock lost (the grid
AUDIO_LOCK_DROP_MIN_S = 2.0    # still free-runs). Beat-relative, because a flat wall-clock timeout
AUDIO_LOCK_DROP_CONF_SCALE = 2.0  # a CONFIDENT lock that can still hear sound gets up to this
                               # much extra patience before the lock is called lost. Six beats is
                               # a drum fill, not a stopped song, and dropping the lock through
                               # one blanks the BPM readout for no reason. Gated on the level so
                               # a real stop is unaffected.
AUDIO_LOCK_DROP_MAX_S = 4.0    # means wildly different things at 60 vs 180 BPM: the old flat 4.0s
                               # was ~8.5 beats at 128 BPM, i.e. two whole bars of flashing on a
                               # lock that had already died. Clamped at both ends so a very slow or
                               # very fast tempo can't make the timeout absurd.
AUDIO_NO_SIGNAL_BEATS = 8.0    # no sound for this many beats -> genuinely silent, not just
AUDIO_NO_SIGNAL_MIN_S = 4.0    # unlocked. Clamped: never faster than MIN (so a gap between
AUDIO_NO_SIGNAL_MAX_S = 8.0    # songs is not mistaken for the end of the night), never slower
                               # than MAX. Was a flat 8s, which left 'the music stopped' as
                               # three separate events seconds apart.
AUDIO_NO_SIGNAL_S = 8.0        # (retained: still the reference for AUDIO_SIGNAL_RECHECK_S)
                               # Deliberately SLOW: this drives scene changes (the Auto Dim
                               # fallback), which must not chatter. The fast "stop the beat light
                               # now" trigger is AUDIO_AUDIBLE_HOLD_S below, not this.
AUDIO_AUDIBLE_HOLD_S = 0.35    # nothing above the level gate for at least this long -> .audible
AUDIO_AUDIBLE_HOLD_BEATS = 2.0 # goes False. The dedicated "the music just stopped" trigger: Beat
AUDIO_AUDIBLE_HOLD_MAX_S = 2.0 # Light goes dark in well under a second instead of riding the
                               # free-running grid for the seconds LOCK_DROP/NO_SIGNAL take.
                               #
                               # Beat-relative, for the same reason the lock drop is — but here the
                               # reason is sharper. The input may well be an isolated kick+snare
                               # send off a mixer, which is MOSTLY SILENCE by construction: the
                               # level collapses between hits, and a half-time backbeat at 80 BPM
                               # puts them 1.5s apart. A flat sub-second hold strobes Beat Light on
                               # and off between drum hits on exactly the cleanest signal we can be
                               # given. Two beats sits through any normal gap; the MAX clamp keeps
                               # a very slow tempo from making "immediate" mean two seconds.
AUDIO_SOUND_FLOOR = 5000       # raw |sample| above this = "something is playing" (of 32767). The
                               # ABSOLUTE half of the level gate — its real job is the
                               # dead-mic/unplugged case; see AUDIO_SILENCE_REL for the half that
                               # actually catches a stop in a loud room.
                               #
                               # Measured on the rig against a REAL kit (scratchpad/rig_watch.py,
                               # 2026-08-19, ~190s of a drummer alternating playing and stopping),
                               # in these units, per 32ms chunk:
                               #
                               #   quiet room, drummer seated   p50 3   p99 89   max 675
                               #   playing                      p50 13700        max 14958
                               #
                               # Four orders of magnitude apart, so the old 200 was not "low", it
                               # was inside the noise: sticks on a rim, a chair, a hand on a head
                               # all land at 160-320 and flipped the toggle red->purple.
                               #
                               # Was 5000 (the MEDIAN of soft solo drumming measured above, chosen
                               # so the gate is comfortably cleared by anything at gig volume), then
                               # lowered to 1000 (still well clear of the quiet-room noise floor —
                               # p99 89, max 675 above — so a dead mic still reads no_signal) after
                               # Auto Dim was found parking the stage on Pulse during real quiet
                               # passages mid-song (a breakdown, a gap between hits) that a
                               # drummer/band would never call "the song stopped." Raised back to
                               # 5000 by explicit user request 2026-08-25 with 1000 in live use for
                               # a while — still four orders of magnitude clear of the quiet-room
                               # floor above, and the new kick/snare level meter (see the UI) now
                               # makes it easy to see when a channel is sitting under this line
                               # instead of just inferring it from Auto Dim's behavior.
                               #
                               # WHAT TO WATCH, since this is the sharp edge: the gate is
                               # max(this, loud_ema * AUDIO_SILENCE_REL), so at gig volume the
                               # relative half computes to ~160-800 and THIS constant is often
                               # still what is actually in force. If Auto Dim now feels too SLOW to
                               # react to a real stop (rather than too eager), this constant is the
                               # first thing to raise back up. Note "unlocked" still reads purple,
                               # not red, for anything above the gate the PLL can't find a beat in.
AUDIO_SILENCE_REL = 0.06       # ...and the RELATIVE half: a chunk also has to clear this fraction
                               # (~-24dB) of the recent music level to count as sound. A fixed
                               # absolute floor cannot detect "the music stopped" at gig volume —
                               # the room's own noise floor sits far above 200/32767 — while a floor
                               # high enough for a loud room would call a quiet studio silent. Gating
                               # on level RELATIVE to what has been playing makes the TIMING of
                               # silence detection work at any volume, which is what actually matters
                               # (see AUDIO_LOUD_DECAY_S).
AUDIO_LOUD_DECAY_S = 6.0       # time constant of the "recent music level" envelope behind
                               # AUDIO_SILENCE_REL. Rises instantly to any new peak (so a quiet intro
                               # can't hold the gate low once the track kicks in) and decays this
                               # slowly, so a genuine stop is measured against how loud things WERE,
                               # not against the silence itself.
AUDIO_SIGNAL_RECHECK_S = 30.0  # once no_signal has held this long, re-apply the mixer gain (and at
                               # 2x this, reopen the device) once each, in case the dongle's gain
                               # collapsed or the capture went deaf. See _capture_loop's self-heal.
AUDIO_REOPEN_SETTLE_S = 0.75   # after (re)opening the capture device, ignore level readings for
                               # this long before letting them register as "sound" for Auto Dim.
                               # Live-confirmed 2026-08-24: the self-heal's "silent 60s, reopening"
                               # path reliably produced a false loud reading right after reopening
                               # (device init garbage / a mixer-gain-reapply pop, not real audio),
                               # which repeatedly un-dimmed the stage in total silence every ~60s.
                               # This never touches real audio — it only delays how soon a genuine
                               # sound right after a reopen can register, by well under a second.
AUDIO_LEVEL_LOG_S = 20.0       # AUDIO-LEVEL diag cadence (0 disables). The only window into what
                               # the mic is actually hearing — without it, "gain collapsed", "floor
                               # too high" and "capture reading zeros" are indistinguishable.
# Auto Dim's own silence clock. It used to ride `no_signal` (4-8s) plus a 2s debounce, so the
# stage took 6-10s to park on Pulse — long enough that the dim trailed the end of a song instead of
# marking it, and far too slow to catch a mid-song break at all. `no_signal` has four other
# consumers (the tap-octave release, the capture self-heal, /state, the UI toggle colour) and is
# deliberately slow for them, so Auto Dim reads the raw number instead: AudioTempoDetector.silent_for,
# seconds since anything last cleared the level gate.
#
# TWO thresholds, not one, with a dead band between them. The state machine in _beat_pulse_loop has
# THREE states on purpose — "not quiet" is NOT the same claim as "sound came back", and conflating
# them made the rig light itself up in a dead room every 60s when the capture self-heal reset
# heard_sound_ever. Each timer advances only on positive evidence of its OWN state; in the band
# between these two, both hold where they are.
AUDIO_DIM_QUIET_S = 0.55       # silence at least this long is positive evidence of QUIET...
                               # Raised from 0.3, 2026-08-31 (2nd 16kHz attempt): at the finer
                               # capture granularity, measured real inter-hit gaps on sparse
                               # (kick-only) material hit p90=0.48s, max ~0.5s excluding outliers
                               # (scratchpad/findings_2026-08-31_capture_rate_latency.md) -- with
                               # QUIET_S=0.3 those normal gaps were crossing the threshold and
                               # resetting loud_since mid-song. 0.55 clears the measured p90 with
                               # margin. AUDIO_DIM_ENTER_S below was cut by the same +0.25s so the
                               # total dim-IN door-to-door time is unchanged.
AUDIO_DIM_SOUND_S = 0.25       # ...and silence shorter than this is positive evidence of SOUND.
                               # Left as-is: the flapping this session's QUIET_S fix addresses
                               # only involves the quiet_since/loud_since=None reset, which is
                               # gated on QUIET_S, not SOUND_S (see the state-machine comment at
                               # _beat_pulse_loop) -- SOUND_S was never the mechanism.
AUDIO_DIM_ENTER_S = 1.15       # quiet must then hold this long before Auto Dim parks on Pulse
                               # (~1.7s door to door total with QUIET_S, unchanged from before this
                               # tick's QUIET_S raise -- on top of the fixed ~0.25-0.5s the capture
                               # pipeline itself costs at 16kHz). Was 1.4 (with QUIET_S=0.3, same
                               # 1.7s sum) — see QUIET_S's comment for why the split moved. History
                               # before that: was 0.4 (~0.7s door to door) — dropped that low once
                               # per an explicit "recognize silence within 1s" requirement, but a
                               # real set found that too eager: ordinary gaps/fills read as "the
                               # song stopped." Raised back up by +1.0s (was 1.5/2.0 = ~3.5s door to
                               # door before THAT, for the same reason) — AUDIO_DIM_
                               # REENTER_COOLDOWN_S below is a separate backstop against repeat
                               # flapping, not a substitute for this debounce actually being long
                               # enough to not fire on a normal fill in the first place.
AUDIO_DIM_EXIT_S = 0.1         # ...and sound must hold this long before it leaves.
                               # Was 0.4 -- traced the actual mechanism 2026-08-31: silent_for is
                               # scanned in 20ms windows against a pure amplitude gate (see the
                               # last_hit_end scan above _capture_loop), no minimum-duration test
                               # at all, so this was never actually distinguishing a real kick from
                               # a single spurious blip by duration -- both set loud_since
                               # identically. What this constant actually buys is only "don't
                               # flip the instant the first loud reading appears"; real music
                               # clears any value up to AUDIO_DIM_QUIET_S trivially (consecutive
                               # hits keep loud_since from ever resetting), so shrinking this only
                               # costs the flat difference in door-to-door undim latency, not any
                               # new click-vulnerability. Dropped to a nominal 0.1s on the
                               # operator's own request (owns the whole signal chain digitally, not
                               # worried about fader/mixer clicks) -- if that ever turns out wrong,
                               # AUDIO_DIM_REENTER_COOLDOWN_S below still bounds how often a false
                               # trigger can repeat.
AUDIO_DIM_REENTER_COOLDOWN_S = 4.0  # after a resume (see _exit_pulse_fallback(resumed=True)), a
                               # new quiet spell is ignored for this long. Without it, the ENTER_S/
                               # EXIT_S pair above only debounces which way an edge reads — nothing
                               # stops the whole quiet->resume cycle from repeating every few
                               # seconds against natural gaps in live playing, and each repeat is a
                               # real full-rig repaint (new scene, new per-light animation thread)
                               # competing for the same CPU/GIL the audio capture thread needs to
                               # stay real-time.
                               #
                               # At 1.5s a one-bar stop-hit at 120 BPM (2.0s) WILL dip the stage to
                               # Pulse and back. That is intended — coming down to Pulse for a
                               # break and jumping to a new scene on the way out is the effect
                               # being bought here — but it is the sharp edge, and ENTER_S is the
                               # single knob if the room says otherwise.
                               # Every resume — brief or long — is treated as a potential change
                               # point in the song (a breakdown lifting, a drop landing): see
                               # _exit_pulse_fallback(resumed=True), which always picks a new scene
                               # (within the currently-earned category) and restarts the 16-bar
                               # confidence window, regardless of how long the park lasted.
AUDIO_WARMUP_CLEAR_S = 3.0     # a capture-backlog "warm-up" episode (see _capture_loop) is only
                               # declared OVER once backlog has read healthy continuously for
                               # this long — a single good read right after a bad patch is not
                               # evidence the episode ended, same reasoning as every other
                               # debounce in this file.
AUTO_MANUAL_PARK_HOLD_S = 10.0  # after the OPERATOR (not Auto Dim) manually picks Pulse or Off,
                               # Auto Dim's own undim (_exit_pulse_fallback(resumed=True)) is held
                               # off for this long even if the room is making plenty of noise —
                               # the operator just chose to park here, and the room simply not
                               # being silent shouldn't immediately reverse that pick. See
                               # request_scene's _manual_park_at stamp and _beat_pulse_loop.
AUDIO_CLOCK_SLEW = 0.3         # fraction of the envelope corrected PER SECOND of wall time (the
                               # correction is dt-scaled at the point of use). Per-second, not
                               # per-read: reads arrive per 0.5s device fragment (fewer when a
                               # backlog is drained in one gulp), and a per-read gain left a
                               # standing error of drift/(gain*reads_per_s) — measured live as the
                               # clock sitting a steady ~0.35s late (dongle under-delivers ~1.3%,
                               # 0.013/(0.02*2) = 0.33s). dt-scaling makes the equilibrium
                               # drift/0.3 = ~45ms at any read cadence.
AUDIO_CLOCK_LEAK = 0.03        # s/s upward creep of the skew's lower envelope. Must exceed the
                               # worst genuine clock drift (measured ~1.3% = 0.013 s/s) so a real
                               # rate shortfall is still followed, while staying far below the
                               # starvation spikes (0.3-2s in well under a second) it exists to
                               # ignore — a 10s GIL convoy can only lift the floor by 0.3s.
AUDIO_CLOCK_RESYNC_S = 1.0     # envelope shift beyond this is a real gap in the audio -> jump, don't slew
AUDIO_CLOCK_LOG_S = 60.0       # AUDIO-CLOCK diag cadence (0 disables). Worth keeping on: a
                               # realtime< 1.0x reading here is the single tell for "the detector
                               # is only hearing part of the audio", which silently stretches
                               # every timeout below and corrupts the tempo — see _capture_loop.
# ── Snare pattern (Beat Light fires on the snare, at the snare's own rate) ────────────────
# The kick band answers "where is the beat"; none of it answers "which beat is the interesting
# one". The snare does, and the 150-500Hz band that used to be called the snare band cannot see
# it: measured through this exact capture path, that band is 0.58x on a snare versus a kick, i.e.
# it is a quieter kick detector. The information lives above 500Hz, which the 8:1 decimation
# destroys before any Python touches the stream.
#
# The way back to it is that the first difference of the RAW 8kHz samples is a +6dB/octave
# high-pass, and audioop computes it entirely in C: two calls per chunk plus one peak per bin.
# Measured on the router, interleaved min-of-9 against the decimation alone: +10.1 ms per second
# of audio, inside the 15 ms/s budget. (The per-8-sample max/min alternative costs +82.7 ms/s and
# scores no better.) On the synthetic it is 14x snare-dominant where the shipping band is 0.67x.
#
# Verified against the real dongle, not just the simulation — the band this depends on is exactly
# where a resampler and a microphone differ most, so the usual "the file matches the wire"
# assumption from the tempo work does not carry over. Same passage, wire vs file: per-beat snare
# strength correlates 0.70 (the kick band itself manages only 0.75 through the same acoustic
# path), and both settle on the same period and slot.
AUDIO_SNARE_ENABLED = True     # kill switch. The snare work is the only thing in this loop that
                               # was added after real time was won back, so it stays switchable:
                               # A/B-ing it on the same box under the same audio is the only
                               # honest way to attribute a change in the AUDIO-CLOCK figure.
AUDIO_SNARE_RESET_TOL = 0.05   # a beat-to-beat period change bigger than this fraction is a real
                               # tempo change, not the ordinary phase re-anchor the accumulator's
                               # rotate() is built to absorb — it wipes the accumulator instead of
                               # rotating it. Found live 2026-09: without this, evidence from a
                               # completely different prior tempo survived an unlock/relock (only
                               # a genuine silence-triggered reset_on_silence ever cleared it) and
                               # produced a confident-looking (period, slot) within ~2s of a fresh
                               # lock — far sooner than AUDIO_SNARE_MIN_BEATS should ever allow.
                               # 5% is comfortably above the PLL's own continuous hint-pull jitter
                               # (a fraction of a percent per poll) and comfortably below even the
                               # smallest real tempo change worth caring about.
AUDIO_SNARE_DECAY = 0.99       # per-beat decay of the slot accumulator — ~50 beats of memory
AUDIO_SNARE_AGREE = 12         # consecutive agreeing estimates before the reported period or
                               # slot changes — about five seconds at 140 BPM. Same idea, and the
                               # same reason, as AUDIO_TEMPO_ADOPT_AGREE: a pattern that is right
                               # 90% of the time but visibly changes its mind is worse in the room
                               # than a slightly duller one that holds.
                               #
                               # Set from the RIG, not from the files. On file audio 4 was enough
                               # (flips already under 0.5/min); played through a speaker into the
                               # dongle the contrast falls to 1.2-1.4, close enough to the
                               # thresholds below that the answer hunted — three changes in the
                               # first minute. 12 costs one point of full-mix accuracy offline
                               # (77% -> 76%, still over the bar) and triples how long a new
                               # answer must persist before the light acts on it.
AUDIO_SNARE_FLOOR = 1.10       # accent ratio below which there is no pattern worth reporting.
                               # Then Beat Light falls back to its ordinary stride: declining is
                               # better than a confident wrong slot.
AUDIO_SNARE_SPLIT = 1.35       # a period may only DOUBLE if the beats it drops are this much
                               # weaker than the ones it keeps. A longer period always fits at
                               # least as well, so it has to earn the subdivision — same trap as
                               # the tempo octave, same shape of fix.
AUDIO_SNARE_MAX_N = 8          # longest reportable period, in beats
AUDIO_SNARE_MIN_BEATS = 16     # beats of accumulation before any pattern is reported
AUDIO_SNARE_WIN_S = 0.070      # +/- window around a beat the snare peak is taken from
AUDIO_SNARE_HOLD_S = 2.0       # snare bins kept, must comfortably exceed AUDIO_SNARE_WIN_S
AUDIO_SNARE_ODF_WEIGHT = 1.0   # scales snare peak into the kick ODF envelope (see ts_buf.append)
AUDIO_SNARE_NORM_SLOW_S = 2.0  # decay for each channel's own recent-flux EMA, used only to decide
                               # which of kick/snare WINS the ts_buf.append merge below — not to
                               # rescale the value that's actually appended. Raw amplitude alone
                               # is not comparable across two independent dongles/mic gains/drums:
                               # a snare that's simply louder in raw terms than the kick would
                               # otherwise win the merge every bin regardless of which one really
                               # had a hit, silently starving the tempo estimator of kick
                               # transients. Judging each channel relative to its OWN recent level
                               # first fixes that without touching AUDIO_MIC_GAIN or ODF units.
AUDIO_SNARE_LEVEL_STALE_S = 1.0  # a snare-dongle peak older than this doesn't count toward the
                               # kick device's silence gate — a wedged/dead snare thread must not
                               # hold that gate open on a stale reading forever
# Snare-hit beat confirmation. Only a kick onset used to call pll.update_kick() — snare content fed
# the tempo ESTIMATOR (AUDIO_SNARE_ODF_WEIGHT above) but never confirmed/strengthened the PLL lock
# itself, even though kick/snare drum patterns share the same quarter-note grid (kick on 1&3, snare
# on 2&4) and update_kick has no kick-specific semantics beyond "a beat happened at time t". These
# let a snare hit confirm the beat too — twice the confirming events per bar on a normal backbeat,
# so confidence builds faster and the lock survives kick-light passages (fills, kick-sparse
# choruses) better. Deliberately separate from AUDIO_KICK_ABS_THRESH/_LOW (different channel,
# different transient shape) and from AUDIO_SNARE_FLOOR/AUDIO_SNARE_SPLIT (_SnarePattern's ratio-
# based ACCENT classification for the beat-light rate feature — a different job; this is a raw
# "did a hit happen" trigger, not "how strong relative to its neighbors"). Start low/conservative —
# same reasoning as AUDIO_KICK_ABS_THRESH's own fix: better to over-trigger and tune down by
# watching audio_snare_onset_env live than ship silent again.
AUDIO_SNARE_ONSET_ABS_THRESH = 1500.0
AUDIO_SNARE_ONSET_ABS_THRESH_LOW = 800.0
AUDIO_SNARE_ONSET_REFRACTORY_S = 0.10   # snare transients are shorter than a kick's; the bin
                                        # stream is already coarse (~16ms) so this mostly guards
                                        # against a single hit's decay tail spanning two bins
# Grid phase alignment. _BeatPLL.phase never used to leave the PLL — only the tempo crossed into
# the engine — so Beat Light flashed at the right BPM with an arbitrary offset that never
# converged. These bound how eagerly that offset is corrected: a grid that jitters every beat is
# worse than one that is quietly wrong.
AUDIO_ALIGN_MIN_ERR_S = 0.015  # ignore residuals under this — below the room's own latency spread
AUDIO_ALIGN_INTERVAL_S = 3.0   # at most one correction this often
# Continuous evidence bar on TOP of the interval above, added 2026-09-01: a live test found the
# whole beat grid (phase_origin, shared by every beat-locked scene, not just Beat Light) silently
# flipping which physical hit it lands on -- a shift near beat_s/2 away is the maximally ambiguous
# correction (two candidate instants a half-beat apart look equally plausible to a slot detector
# that isn't sure) and used to apply on a single read. See _align_to_audio_beat's own comment.
AUDIO_ALIGN_AGREE_PER_PCT = 0.12  # extra consecutive agreeing corrections needed per 1% of a beat
                                   # the proposed shift covers (0..50% since err is pre-folded to
                                   # the nearest alignment) -- calibrated so a near-half-beat shift
                                   # (the flip this was chasing) needs ~1min (0.12*50=6 calls *
                                   # AUDIO_ALIGN_INTERVAL_S=3s), a small few-ms drift still applies
                                   # almost immediately (need~1, unchanged from before this fix).
AUDIO_ALIGN_AGREE_MAX = 8          # ceiling on the above, in consecutive calls (~24s at the
                                   # interval above) -- a persistent real misalignment still
                                   # corrects eventually rather than being stuck forever

AUDIO_CONF_HIGH = 0.8          # confidence at/above this -> autocorrelation watchdog polls slower
                               # (see est_every below) — no longer used by Beat Light's stride,
                               # which is now fixed regardless of confidence.
                               #
                               # Raised from 0.7/0.6 when AUDIO_CONF_FLASH_MIN went to 0.6. These
                               # tiers are the FALLBACK stride, used only when the snare reports no
                               # pattern — and on the live kit that is 100% of the time, so this is
                               # what actually runs. With the floor at 0.6 and the drop also at
                               # 0.6, the every-4th tier was reachable only in [0.6, 0.7) before
                               # the fast tier first latched, after which it was every-2nd until
                               # flashing stopped outright: a two-tier design collapsed to one.
                               # 0.8/0.7 puts a real band back above the floor.
AUDIO_CONF_MID = 0.4           # at/above this: "solid enough" for the auto song-change heuristic
AUDIO_CONF_FLASH_MIN = 0.6     # below this: don't flash at ALL in Auto Tap mode. A lock whose
AUDIO_CONF_FLASH_DROP = 0.5    # reported BPM is still wandering is a lock we shouldn't be lighting
                               # beats on. Only safe since the confidence rewrite — under the old
                               # accept-count metric a fresh lock was structurally 0.0, so any floor
                               # here blanked Beat Light the instant Auto Tap went green.
                               #
                               # Deliberately ABOVE AUDIO_PLL_TAP_SEED_CONF (0.5): tapping the
                               # tempo hands the rig an octave, it does not prove the grid is
                               # right, so a bare tap is not by itself enough to start lighting
                               # beats — real kicks have to confirm it first. Raised from 0.2,
                               # which flashed on locks whose BPM was still hunting.
                               #
                               # DROP is the release half, same hysteresis shape as HIGH/HIGH_DROP
                               # above: 0.6 to START flashing, keeps flashing until below 0.5.
                               # Without the gap the flashing chatters on and off for tracks that
                               # settle near the threshold; with it, a tap landing mid-song
                               # sustains the flashing instead of killing it. And since the flash
                               # DEPTH is the confidence itself (see _pulse_depth), a lock decaying
                               # through this band fades out rather than cutting off.
AUDIO_CONF_LOW = 0.1           # at/above this: worth showing a confidence tint in the UI at all
AUDIO_CAPTURE_CHUNK = 256      # frames per /dev/dsp read
AUDIO_CAPTURE_LAG_S = 0.20     # how far behind the room the capture may fall before samples are
                               # discarded rather than processed — a FLOOR, not the whole answer.
                               # The real threshold is this or twice the device's fragment,
                               # whichever is larger; see AUDIO_CAPTURE_LEARN_ITERS.
                               #
                               # This constant alone was the first version of the drain and it was
                               # wrong: /dev/dsp here hands out one 8192-byte fragment at a time,
                               # i.e. 16 of our 512-byte chunks, 0.5s of audio, all at once. A
                               # 0.20s tolerance is SMALLER than one fragment, so every ordinary
                               # delivery looked like a 0.32s backlog and 10 of every 16 chunks of
                               # perfectly good audio were discarded — 38s dropped per minute, at a
                               # dead-steady rate, while the clock line read a healthy
                               # realtime=0.997x resync=0. Regular is the tell: real lateness is
                               # bursty, a fixed quantum is the hardware talking.
AUDIO_CAPTURE_LEARN_ITERS = 60     # iterations spent measuring the device's delivery granule
                               # before any dropping is allowed. Python's ossaudiodev exposes no
                               # setfragment and bufsize() raises EINVAL on this driver, so the
                               # fragment cannot be asked for — only observed.
AUDIO_CAPTURE_LEARN_MAX_S = 1.0    # clamp on what a granule may be learned to BE, so a genuine
                               # backlog during the learn window cannot teach a useless threshold
AUDIO_CAPTURE_DRAIN_MAX_S = 15.0   # ceiling on how much backlog one iteration will even look at,
                               # so a wedged device cannot spin this loop instead of driving lights
AUDIO_CAPTURE_LAG_LOG_S = 5.0  # min gap between AUDIO-LAG records, so a bad patch logs once
AUDIO_DSP_DEVICE = "/dev/dsp"  # OSS-compat node created by kmod-usb-audio + snd_pcm_oss
AUDIO_DSP_DEVICE_KICK = AUDIO_DSP_DEVICE  # kick capture keeps the historical single-dongle
                               # default — unchanged when only one dongle is plugged in
AUDIO_DSP_DEVICE_SNARE = "/dev/dsp1"  # optional second dongle, dedicated snare feed. When
                               # absent, snare falls back to being derived from the kick
                               # dongle's own buffer exactly as it always has (see
                               # AudioTempo._snare_capture_loop).
AUDIO_MIC_GAIN = 8             # OSS mixer gain (0-100) for the dongle's mic-in. Empirically tuned
                                # against a line-level aux source on the Sabrent adapter: the
                                # OSS default (0, i.e. muted) hears nothing, and typical "loud mic"
                                # gains like 90 clip a line-level signal solid at full-scale. 8
                                # gave a clean ~3.5k-14.5k peak swing (of 32767) with zero clipping.
# Snare dongle reads consistently hotter than kick for comparable hits (user report 2026-08-29:
# "snare generally looks hotter than kick"). AUDIO_MIC_GAIN above is shared hardware mixer gain,
# identical for both dongles — this is a snare-only SOFTWARE trim instead, applied to the raw
# sample buffer in _snare_capture_loop before anything (level meter, silence gate, onset
# detection) derives from it, so the whole snare signal chain sees a uniformly quieter input, the
# same as an actual gain reduction would. Starting guess, tune by ear/eye — negative = quieter.
AUDIO_SNARE_GAIN_TRIM_DB = 0.0
AUDIO_SNARE_GAIN_TRIM = 10 ** (AUDIO_SNARE_GAIN_TRIM_DB / 20.0)


class _OnePole:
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


class _BandFilter:
    """Two cascaded one-pole stages (~12dB/octave) — a single stage's shallow 6dB/octave rolloff
    lets a sharp transient's broadband energy bleed across bands. High-band deliberately has no
    upper ceiling: hi-hats carry most of their energy above 5-8kHz, and that content is useful
    (not noise) for this channel's period-refinement role."""

    def __init__(self, sample_rate, kind):
        if kind == "lp":
            self.stages = [_OnePole(AUDIO_KICK_LP_HZ, sample_rate, "lp"),
                           _OnePole(AUDIO_KICK_LP_HZ, sample_rate, "lp")]
        else:
            self.stages = [_OnePole(AUDIO_HIGH_HP_HZ, sample_rate, "hp"),
                           _OnePole(AUDIO_HIGH_HP_HZ, sample_rate, "hp")]

    def process(self, x):
        for s in self.stages:
            x = s.process(x)
        return x


class _OnsetDetector:
    """Envelope-follower drum trigger: fast/slow EMA + adaptive threshold + refractory gate —
    the "software drum trigger" alternative to FFT/autocorrelation BPM estimation."""

    def __init__(self, sample_rate, refractory_s):
        self.refractory_s = refractory_s
        dt = 1.0 / sample_rate
        self.fast_alpha = dt / (AUDIO_ENV_FAST_S + dt)
        self.slow_alpha = dt / (AUDIO_ENV_SLOW_S + dt)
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
            if ratio < AUDIO_THRESH_RATIO_LOW:
                self.armed = True
            return False
        if (ratio > AUDIO_THRESH_RATIO and self.fast > AUDIO_NOISE_FLOOR
                and t - self.last_onset_t >= self.refractory_s):
            self.last_onset_t = t
            self.armed = False
            return True
        return False


class _QuantumEstimator:
    """High-band inter-onset-interval clustering -> finest common pulse (~16th note), used only
    as a small cross-check on the kick-derived period (see _BeatPLL.apply_quantum_hint)."""

    def __init__(self):
        self.times = []

    def add(self, t):
        self.times.append(t)
        if len(self.times) > AUDIO_QUANTUM_WINDOW:
            self.times.pop(0)

    def estimate(self):
        if len(self.times) < 4:
            return None
        iois = [b - a for a, b in zip(self.times, self.times[1:]) if b - a > 0.02]
        if len(iois) < 3:
            return None
        # Any submultiple of the true quantum also "explains" the data (perfectly, even) — walk
        # candidates from largest quantum down and take the first that explains the intervals
        # well, rather than whichever scores marginally highest (which favors tiny divisors).
        candidates = []
        steps = AUDIO_QUANTUM_STEPS
        for i in range(steps):
            q = AUDIO_QUANTUM_MIN_S + (AUDIO_QUANTUM_MAX_S - AUDIO_QUANTUM_MIN_S) * i / (steps - 1)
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


class _TempoEstimator:
    """Autocorrelation of the onset envelope — the thing that actually knows the tempo.

    Everything else in this file works from discrete onset TIMES. Measured, that list is only
    ~30% on-grid, and it is equally ~30% on-grid on the file that locks and the file that does
    not, so it simply does not contain the answer. This class works from the envelope instead:
    band -> 10ms envelope follower -> half-wave-rectified difference at AUDIO_ODF_RATE -> a ring
    buffer -> autocorrelation. Nothing is thresholded away, and how hard a drum was hit counts.

    Three things make it work:

      * harmonic reinforcement, so a lag is credited with the periodicity of its own multiples;
      * a perceptual tempo prior, because autocorrelation's peak at TWICE the beat is structural
        (a kick/snare pattern really does repeat every two beats) and no amount of evidence
        removes it;
      * the metrical test — if the lines a finer grid ADDS still carry envelope energy, they are
        beats too, so the finer grid is the real one.

    Measured over 17 files spanning 83-195 BPM, per 8-second window: raw autocorrelation 43%,
    plus the prior 92%, plus the metrical test alone 58%, with both 91%. The prior does most of
    the work and the metrical test looks redundant in that average — it is not. It is worth
    nothing between 97 and 166 BPM (identical scores on eleven of these files) and everything
    outside that: on the one file never used for tuning at all, `Test Beat at 177.558 BPM.wav`,
    it takes the estimator from 40% to 80%, because there the prior is actively pulling the wrong
    way. It costs ~10 points on one slowed-down full mix at 98 BPM. That trade is deliberate: a
    prior that is wrong at the edges is exactly what a structural test is for.

    The per-sample cost is one subtract, one abs and one EMA — it reuses the kick low-pass value
    the loop already computes, so it adds no filter state. The autocorrelation itself runs at most
    once a second, and only on a full window.
    """

    def __init__(self, sample_rate):
        self.stride = max(1, int(AUDIO_ODF_STRIDE))
        self.per_bin = max(1, int(round(sample_rate / AUDIO_ODF_RATE / self.stride)))
        self.odf_rate = sample_rate / (self.per_bin * self.stride)
        self.n = int(AUDIO_ODF_WINDOW_S * self.odf_rate)
        self.min_n = int(AUDIO_ODF_MIN_S * self.odf_rate)
        self.lag_min = max(2, int(60.0 / AUDIO_PLL_BPM_MAX * self.odf_rate))
        self.lag_top = int(60.0 / AUDIO_PLL_BPM_MIN * self.odf_rate)
        self.buf = deque(maxlen=self.n)
        self._acc = 0.0
        self._prev = 0.0
        self._i = 0
        self._k = 0
        self.period = None      # last accepted estimate, in seconds
        self.strength = 0.0     # peak-to-mean of the scored autocorrelation

    def process(self, x):
        """One decimated sample. `x` is the band signal (see AUDIO_ODF_MIN_PEAK's note on why the
        caller passes `s - kick_lp` rather than a second filter's output).

        Deliberately the cheapest thing that works: a peak-hold over the block, and only every
        AUDIO_ODF_STRIDE'th sample even looked at. No envelope follower — a max over a ~16ms
        block IS an envelope. Together those two took this from 59ms to 17ms per second of audio
        measured ON THE ROUTER, with no loss of accuracy on any corpus (the first version, with a
        follower and every sample, ran the capture loop down to 0.73x real time with 5 clock
        resyncs, which is the same failure the last session spent itself fixing).
        """
        self._i += 1
        if self._i < self.stride:
            return
        self._i = 0
        v = x if x >= 0 else -x
        if v > self._acc:
            self._acc = v
        self._k += 1
        if self._k >= self.per_bin:
            self._k = 0
            d = self._acc - self._prev
            self.buf.append(d if d > 0.0 else 0.0)
            self._prev = self._acc
            self._acc = 0.0

    def ready(self):
        return len(self.buf) >= self.min_n

    def estimate(self):
        """Best period in seconds, or None if the window has no usable pulse in it."""
        if not self.ready():
            return None
        x = list(self.buf)
        n = len(x)
        mean = sum(x) / n
        if mean <= 0.0:
            return None
        y = [v - mean for v in x]
        # A lag can only be measured if the window holds at least two of it, so on a partial
        # window the slow end of the range simply is not available yet.
        lo, hi = self.lag_min, min(self.lag_top, n // 2)
        if hi <= lo:
            return None
        # sum(map(mul, ...)) keeps the inner product in C. The Python-level loop it replaces is 4x
        # slower, and this runs on the same core that drives the lights.
        ac = {}
        for lag in range(lo, hi + 1):
            ac[lag] = sum(map(operator.mul, y, y[lag:])) / (n - lag)
        sc = {}
        for lag in range(lo, hi + 1):
            s, w = ac[lag], 1.0
            for m in (2, 3, 4):
                ml = lag * m
                if ml in ac:
                    s += ac[ml] / m
                    w += 1.0 / m
            s /= w
            bpm = 60.0 / (lag / self.odf_rate)
            s *= math.exp(-0.5 * (math.log(bpm / AUDIO_TEMPO_PRIOR_BPM, 2)
                                  / AUDIO_TEMPO_PRIOR_SIGMA) ** 2)
            sc[lag] = s
        best = max(sc, key=sc.get)
        peak = sc[best]
        avg = sum(abs(v) for v in sc.values()) / len(sc)
        self.strength = peak / avg if avg > 0 else 0.0
        if self.strength < AUDIO_ODF_MIN_PEAK:
            return None
        # Parabolic interpolation: one lag step is 2% of a beat at 140 BPM, and the PLL inherits
        # whatever error is left here as its starting period.
        f = float(best)
        if lo < best < hi:
            a, b, c = sc[best - 1], sc[best], sc[best + 1]
            den = a - 2 * b + c
            if den:
                adj = 0.5 * (c - a) / den
                if -1.0 < adj < 1.0:
                    f = best - adj
        # The backbeat test: autocorrelation reports the length of the repeating PATTERN, which is
        # routinely a multiple of the beat — a kick/snare bar repeats every two beats, and on the
        # 177.558 BPM test file the winner comes back at exactly 2/3 of the true tempo because the
        # pattern spans three beats. So try the finer grids the metre actually allows and keep the
        # finest one whose EXTRA lines still carry envelope energy. If those lines were empty the
        # grid mean would fall; that they do not is the backbeat (or the triplet) declaring itself.
        for _ in range(AUDIO_TEMPO_OCTAVE_WALK):
            ph, base = self._best_phase(y, f)
            if base <= 0.0:
                break
            bar = AUDIO_TEMPO_MID_RATIO * base
            # Halving first, because a two-beat kick/snare bar is overwhelmingly the common case.
            # The test is on the lines the finer grid ADDS, not on the finer grid's average — the
            # average still contains the strong original lines, so it passes almost anything and
            # subdivides the tempo into nonsense.
            if f / 2.0 >= lo and self._grid_energy(y, f, ph + f / 2.0) >= bar:
                f /= 2.0
                continue
            # Then the 3:2 case. The 177.558 BPM test file lands here: its pattern spans three
            # beats, so the winning lag is 1.5x the beat and the beats it misses sit at a third
            # and two thirds of it. Both of those have to be occupied — one alone is a
            # syncopation, not a metrical level.
            g = f * 2.0 / 3.0
            if g >= lo and 0.5 * (self._grid_energy(y, f, ph + f / 3.0)
                                  + self._grid_energy(y, f, ph + 2.0 * f / 3.0)) >= bar:
                f = g
                continue
            break
        p = (f / self.odf_rate)
        if not (AUDIO_PLL_BPM_MIN <= 60.0 / p <= AUDIO_PLL_BPM_MAX):
            return None
        self.period = p
        return p

    @staticmethod
    def _grid_energy(y, lag, phase):
        n, s, c, p = len(y), 0.0, 0, phase
        while p < n:
            i = int(p + 0.5)
            if 0 <= i < n:
                s += y[i]
                c += 1
            p += lag
        return s / c if c else 0.0

    def _best_phase(self, y, lag):
        best_ph, best_e = 0.0, -1e18
        for i in range(12):
            ph = i * lag / 12.0
            e = self._grid_energy(y, lag, ph)
            if e > best_e:
                best_ph, best_e = ph, e
        return best_ph, best_e


class _SnarePattern:
    """How often the snare is REALLY hit, and on which beat — from the rig's own 8kHz stream.

    Not "assume the backbeat". A loop whose snare lands once every four beats should light once
    every four beats, and one with a snare on every beat should say so rather than invent a
    pattern. So this reports a PERIOD as well as a slot, and is allowed to report neither.

    Every candidate period divides 8, so one decaying accumulator per residue mod 8 serves all of
    them: the mean for (period N, slot k) is the average of the residues congruent to k mod N.
    Eight floats and one multiply-add per beat is the entire running cost.

    Two things that look like details and are not:

      * The period is found by DOUBLING, and each doubling is judged on the beats it DROPS. Going
        from N to 2N keeps one of {k, k+N} and discards the other, so the honest question is
        whether the discarded half is actually weaker — asked directly, of those two sets.
        Comparing the two periods' overall contrasts cannot work, because a longer period always
        fits at least as well. This is the tempo octave problem wearing a different hat.
      * The slot is anchored in ABSOLUTE TIME, not in a beat index. The PLL regrids, and every
        regrid rotates which beat is called zero; a slot named against a rotating index is not a
        slot. `rotate` below is how a regrid is absorbed without throwing the accumulation away.
    """

    def __init__(self):
        self.acc = [0.0] * 8
        self.wt = [0.0] * 8
        self.beats = 0
        self.period = 1        # beats between flashes, 1 = "no pattern, every beat"
        self.slot = 0          # which residue mod `period` carries the snare
        self.contrast = 1.0    # how much louder that slot is than the rest
        self.anchor_t = None   # absolute time of the most recent beat ON the reported slot
        self._cand = None
        self._cand_hits = 0

    def reset(self):
        self.__init__()

    def rotate(self, beats):
        """The grid moved by `beats` whole beats: carry the accumulation across rather than lose
        ~50 beats of evidence every time the PLL re-anchors its phase."""
        r = int(beats) % 8
        if r:
            self.acc = self.acc[r:] + self.acc[:r]
            self.wt = self.wt[r:] + self.wt[:r]

    def update(self, beat_index, strength, t):
        j = beat_index % 8
        for i in range(8):
            self.acc[i] *= AUDIO_SNARE_DECAY
            self.wt[i] *= AUDIO_SNARE_DECAY
        self.acc[j] += strength
        self.wt[j] += 1.0
        self.beats += 1
        if beat_index % max(1, self.period) == self.slot:
            self.anchor_t = t
        if self.beats < AUDIO_SNARE_MIN_BEATS:
            return
        means = [self.acc[i] / self.wt[i] if self.wt[i] > 0 else 0.0 for i in range(8)]
        N, k, c = self._decide(means)
        if (N, k) == (self.period, self.slot):
            self._cand = None
            self._cand_hits = 0
            self.contrast = c
        elif (N, k) == self._cand:
            self._cand_hits += 1
            if self._cand_hits >= AUDIO_SNARE_AGREE:
                self.period, self.slot, self.contrast = N, k, c
                self._cand = None
                self._cand_hits = 0
        else:
            self._cand = (N, k)
            self._cand_hits = 1

    @staticmethod
    def _decide(means):
        """means[] indexed by residue mod 8 -> (period, slot, contrast)."""
        def mean_of(N, k):
            v = [means[i] for i in range(8) if i % N == k]
            return sum(v) / len(v) if v else 0.0

        a, b = mean_of(2, 0), mean_of(2, 1)
        hi = 0 if a >= b else 1
        top, bot = max(a, b), min(a, b)
        if bot <= 0 or top / bot < AUDIO_SNARE_FLOOR:
            return 1, 0, 1.0
        N, k, contrast = 2, hi, top / bot
        while N * 2 <= AUDIO_SNARE_MAX_N:
            m0, m1 = mean_of(N * 2, k), mean_of(N * 2, k + N)
            keep = k if m0 >= m1 else k + N
            kv, dv = max(m0, m1), min(m0, m1)
            if dv <= 0 or kv / dv < AUDIO_SNARE_SPLIT:
                break
            N, k = N * 2, keep
            rest = [mean_of(N, j) for j in range(N) if j != k]
            r = sum(rest) / len(rest) if rest else 0.0
            if r > 0:
                contrast = kv / r
        return N, k, contrast


class _BeatPLL:
    """Kick-anchored phase/period lock, refined by an optional high-band quantum hint. A
    free-running (period, phase) estimate that nudges gently toward agreeing onsets and ignores
    disagreeing ones (syncopation), rather than resetting on every hit — see the plan's Step 3."""

    def __init__(self):
        self.period = None
        self.phase = None
        self.last_accepted_t = None
        # Separate from last_accepted_t on purpose -- see update_kick's period-refinement block.
        # last_accepted_t tracks the most recent accept from EITHER source (bootstrap/tap seeding
        # still use it as-is); this one only ever advances on a KICK accept, so the period
        # estimate is always a kick-to-kick interval, never kick-to-snare or snare-to-snare.
        self.last_kick_accepted_t = None
        self.locked = False
        self.pending = []
        self.accept_count = 0
        self.outcomes = deque(maxlen=AUDIO_PLL_REJECT_WINDOW)
        self.grid_kicks = 0       # kicks THIS grid has accepted — the evidence behind its inertia
        # Were the recent REJECTIONS on the half-beat? Systematically yes = wrong octave.
        self.offbeat_rejects = deque(maxlen=AUDIO_PLL_REJECT_WINDOW)
        # Recent REPORTED bpm, one entry per accepted kick — the whole basis of .confidence.
        # Survives a re-bootstrap on purpose; see the confidence docstring.
        self.bpm_hist = deque(maxlen=AUDIO_PLL_CONF_WINDOW)
        # True while the current lock came from a manual TAP rather than from bootstrapping on
        # kicks — see seed_from_tap and the off-beat grace in update_kick.
        self.tap_seeded = False
        # The period the operator actually tapped, kept as the FIXED anchor of the octave lock for
        # as long as tap_seeded holds. Deliberately not re-centred on each adopted tempo: fine
        # tempo drift is adopted freely, so re-centring would let the anchor walk with it and a
        # genuine 2x would eventually stop looking like one — the exact thing this exists to catch.
        self.tap_period = None
        # A real tap's BPM, kept for _fold_below_preference specifically, surviving a "dim-enter"
        # release (see release_tap_octave) that tap_seeded/tap_period do NOT survive. Auto Dim's
        # dim-enter reaction fires on any brief quiet passage within an ongoing song (by design,
        # ~0.3-1.7s), not just a genuine song change — reusing tap_seeded's fast release for the
        # preference fold would mean a real fast tap gets folded down to half tempo at the very
        # next pause in the music. This only clears on a genuine prolonged "silence" release (the
        # slow no_signal path, same one that already meant "the song actually ended") or a fresh
        # tap, matching release_tap_octave's own documented intent for THAT release reason.
        self._tap_anchor_bpm = None
        # Latest period from _TempoEstimator, plus the running argument between it and a locked
        # grid. See apply_tempo_estimate.
        self.hint_period = None
        self._last_est = None
        self._tempo_votes = 0
        self._tempo_want = None
        # Every kick onset, lock or no lock — the phase reference a rebuild needs. `pending` only
        # fills while UNLOCKED, so it is empty exactly when a locked grid has to be re-anchored.
        self.recent = deque(maxlen=AUDIO_TEMPO_RECENT)

    @property
    def bpm(self):
        return 60.0 / self.period if self.period else None

    @property
    def confidence(self):
        """0-1: how much to trust the current bpm. Two terms, both about the REPORTED TEMPO
        rather than about the PLL's internal churn:

          sufficiency — has the recent-bpm window filled up yet (AUDIO_PLL_CONF_WINDOW accepted
                        kicks)? A grid nobody has tested yet isn't trusted, however plausible.
          stability   — how far has the reported bpm moved across that window, relative to
                        AUDIO_PLL_CONF_SPREAD_FULL? A tempo that has sat still for the last ~5s
                        is known; one still hunting between octaves is not.

        This deliberately does NOT multiply in the recent accept rate any more, and does not
        count accepted kicks against the period-gain schedule's AUDIO_PLL_GAIN_FULL_N (~28). Both
        were measuring the wrong thing, and measurably so — on the repo's five known-BPM WAVs the
        old formula left three of them NEVER reaching AUDIO_CONF_MID, and dipped hard enough
        mid-track to trip _auto_loop's song-change threshold on songs that never changed, all
        while the reported bpm sat within ~3% of truth the whole time. Rejected onsets are mostly
        bass bleed and syncopation, not evidence the tempo is wrong: the detector fires on plenty
        of things that aren't beats, and a healthy lock on real material accepts only ~55-75% of
        them. Since a genuinely bad grid is already torn down by the reject-rate re-bootstrap in
        update_kick, using that same rate again here as a linear multiplier just capped good locks
        below the tiers they should have cleared.

        Note the bpm window is deliberately NOT cleared when update_kick re-bootstraps. It tracks
        the OUTPUT, not the identity of the grid producing it — so re-bootstrapping onto the same
        tempo (common, and harmless) keeps the window tight and confidence high, while landing
        somewhere new widens it and drops confidence, which is exactly the distinction worth
        reporting.

        Deliberately not gated on self.locked either. A re-bootstrap is a statement about the
        GRID, and on real material it fires fairly often on grids that were producing the right
        answer — it then re-locks to the same tempo a second later. Zeroing confidence for that
        gap put a full-depth notch in an otherwise flat trace, which drags the 16-bar auto-scene
        confidence average down for a song that never actually changed. Riding through on the
        retained window reports the truth instead: same tempo back, window still tight, nothing
        happened. Genuine silence is still covered — AudioTempoDetector zeroes its published
        confidence when its own lock drops after AUDIO_LOCK_DROP_S with no kick."""
        if len(self.bpm_hist) < 2:
            return 0.0
        sufficiency = min(1.0, len(self.bpm_hist) / AUDIO_PLL_CONF_WINDOW)
        lo, hi = min(self.bpm_hist), max(self.bpm_hist)
        mean = sum(self.bpm_hist) / len(self.bpm_hist)
        spread = (hi - lo) / mean if mean else 1.0
        stability = max(0.0, 1.0 - spread / AUDIO_PLL_CONF_SPREAD_FULL)
        return sufficiency * stability

    @staticmethod
    def _anchor_phase(p, times):
        """The grid phase for period `p` that most of `times` actually sit on, anchored near the
        latest of them.

        A sweep, not a circular mean. Only ~30% of kick onsets are on the beat in this material,
        and the other 70% drag a mean around; the best-scoring phase out of a sweep ignores them,
        which is the entire point. Anchoring near the newest onset (rather than at the raw offset
        near t=0) keeps the beat index small, so a later period refinement moves the predicted
        grid by microseconds instead of by a fifth of a beat.
        """
        best_off, best_score = 0.0, -1e18
        for k in range(24):
            off = k * p / 24.0
            s = 0.0
            for ot in times:
                d = (ot - off) % p
                err = min(d, p - d)
                if err <= AUDIO_PLL_BOOTSTRAP_TOL_S:
                    s += 1.0 - err / AUDIO_PLL_BOOTSTRAP_TOL_S
            if s > best_score:
                best_off, best_score = off, s
        return best_off + round((times[-1] - best_off) / p) * p

    def _circular_offset(self, p, times=None):
        """The phase that best centres `times` (default: the pending onsets) on a grid of `p`."""
        sin_sum = cos_sum = 0.0
        for ot in (self.pending if times is None else times):
            ang = 2.0 * math.pi * (ot / p)
            sin_sum += math.sin(ang)
            cos_sum += math.cos(ang)
        return math.atan2(sin_sum, cos_sum) / (2.0 * math.pi) * p

    def _fold_to_tap_octave(self, period):
        """Map `period` back to the octave the operator tapped, when — and only when — it sits
        near an exact power of two away from it.

        A no-op unless a tap is currently in force. See AUDIO_PLL_TAP_OCTAVE_TOL for why this
        folds rather than rejects, and why the test is "near an octave" rather than "near the
        tapped tempo"."""
        if not (self.tap_seeded and self.tap_period and period):
            return period
        ratio = period / self.tap_period
        k = round(math.log2(ratio))
        if k == 0 or abs(k) > AUDIO_PLL_TAP_OCTAVE_MAX:
            return period
        # Is it really an octave, or just a tempo that happens to be a long way off? Judged on how
        # near ratio sits to 2**k, so an unrelated tempo falls through untouched and the tap is
        # still allowed to go stale against genuinely different music.
        if abs(ratio / (2.0 ** k) - 1.0) > AUDIO_PLL_TAP_OCTAVE_TOL:
            return period
        return period / (2.0 ** k)

    def _fold_below_preference(self, period):
        """Absent a tap, prefer the octave under AUDIO_PLL_PREFER_BPM_MAX.

        AUDIO_TEMPO_PRIOR_BPM (155) sits deliberately ABOVE most real material specifically to
        cancel autocorrelation's own bias toward the slower octave — but that means, in log-space,
        155 sits closer to 200 than to 100, so on genuinely ~100 BPM material with enough hit
        variance the prior can itself tip an ambiguous read up to the double-time octave instead
        of down. Rather than re-tune that measured, load-bearing prior, refuse to publish an
        audio-only (untapped) answer above the preference ceiling when halving it is still a
        valid tempo. A real tap always wins outright — see _fold_to_tap_octave, called first at
        every one of this method's call sites."""
        if (self.tap_seeded and self.tap_period) or self._tap_anchor_bpm is not None:
            return period
        if not period:
            return period
        bpm = 60.0 / period
        if bpm > AUDIO_PLL_PREFER_BPM_MAX and 60.0 / (period * 2.0) >= AUDIO_PLL_BPM_MIN:
            return period * 2.0
        return period

    def release_tap_octave(self, why):
        """Drop the octave lock. Called when the room goes properly silent — the operator's tap
        described the song that just ended, and the next one may be in any octave.

        `why == "dim-enter"` is Auto Dim's own fast reaction (~0.3-1.7s) to ANY quiet passage, not
        only a genuine song change — a real pause/bridge/fill trips it too. That is fine for THIS
        release (a stale octave anchor briefly not blocking a fresh bootstrap is harmless), but
        _tap_anchor_bpm exists specifically so _fold_below_preference does not treat that same
        brief pause as "there was never a tap" — see its own docstring. Only the slower, more
        deliberate "silence" reason (real no_signal, several seconds) clears it, matching what
        this method's own docstring already says about why a release happens at all."""
        if self.tap_seeded or self.tap_period:
            self.tap_seeded = False
            self.tap_period = None
            _diag_record("AUDIO-TAP", f"octave lock released ({why})")
        if why != "dim-enter":
            self._tap_anchor_bpm = None

    def apply_tempo_estimate(self, period):
        """Take the envelope autocorrelator's answer (see _TempoEstimator).

        Unlocked, it becomes the period the next bootstrap will use. Locked, it settles
        disagreements: the PLL keeps refining the period it is running (finer than a 100Hz
        autocorrelation can), but when the estimator insists on a materially different tempo for
        AUDIO_TEMPO_ADOPT_AGREE estimates in a row, the estimator is right and the grid is rebuilt
        around it. That is the whole fix — before this, a grid that settled on 148 BPM was simply
        never revisited, and it was confidently wrong for minutes at a time.

        The rebuild keeps the lock: phase is re-derived from the recent kick onsets rather than
        thrown away, so the reported BPM steps once to the right value instead of dropping out.
        """
        # One window is not evidence. Two consecutive windows that agree with EACH OTHER are —
        # and the difference is not academic: on the 177.558 BPM file the estimator is right in 11
        # of 13 windows, and it was the two odd ones that got bootstrapped into a wrong grid,
        # because a fresh bootstrap took whatever the latest estimate happened to be.
        prev, self._last_est = self._last_est, period
        if not period:
            self._tempo_votes = 0
            self._tempo_want = None
            return
        if not (prev and abs(prev / period - 1.0) <= AUDIO_TEMPO_ADOPT_TOL):
            return
        # Fold BEFORE hint_period is stored, so every consumer of the estimator's answer — the
        # adoption vote below, _bootstrap's hint path, and the phase-not-tempo re-anchor in
        # update_kick — sees one already-in-octave number rather than each having to fold its own.
        period = self._fold_to_tap_octave(period)
        period = self._fold_below_preference(period)
        self.hint_period = period
        if not self.locked or not self.period:
            # Deliberately do NOT reset the vote here. A grid on the wrong tempo drops in and out
            # of lock constantly — that is what being on the wrong tempo looks like — and clearing
            # the count on every dropout meant 24 disagreements produced exactly one correction.
            return
        if abs(self.period / period - 1.0) <= AUDIO_TEMPO_ADOPT_TOL:
            self._tempo_votes = 0
            self._tempo_want = None
            return
        # Consecutive estimates must agree with EACH OTHER too. A single odd window during a fill
        # should not be able to move a working grid.
        if self._tempo_want and abs(self._tempo_want / period - 1.0) <= AUDIO_TEMPO_ADOPT_TOL:
            self._tempo_votes += 1
        else:
            self._tempo_votes = 1
        self._tempo_want = period
        # Continuous bar, not a step: how far the candidate sits from the current lock (percent,
        # symmetric either direction) scales how much sustained agreement it needs before the grid
        # moves. See AUDIO_TEMPO_ADOPT_AGREE_PER_PCT's own comment for why this replaced a fixed
        # per-ratio list.
        ratio = self.period / period
        pct_away = (max(ratio, 1.0 / ratio) - 1.0) * 100.0
        need = AUDIO_TEMPO_ADOPT_TAP_AGREE if self.tap_seeded else AUDIO_TEMPO_ADOPT_AGREE
        need = max(need, min(AUDIO_TEMPO_ADOPT_AGREE_MAX,
                              AUDIO_TEMPO_ADOPT_AGREE_PER_PCT * pct_away))
        if self._tempo_votes < need:
            return
        old = 60.0 / self.period
        self._tempo_votes = 0
        self._tempo_want = None
        self.period = period
        if self.recent:
            self.phase = self._anchor_phase(period, self.recent)
        self.outcomes.clear()
        self.offbeat_rejects.clear()
        self.bpm_hist.clear()
        self.grid_kicks = 0
        # tap_seeded deliberately SURVIVES. `period` was folded into the tapped octave on the way
        # in, so this regrid is a refinement within the octave the operator asked for, not a
        # departure from it — and clearing the flag here is what used to make a tap a one-shot
        # hint: the first regrid spent the protection and every later doubling was unopposed.
        _diag_record("AUDIO-TEMPO", f"regrid {old:.1f} -> {60.0 / period:.1f} BPM")

    def _bootstrap(self, t):
        """Choose the period that best EXPLAINS the recent onsets, not the median gap between them.

        The median of 4 inter-onset intervals is only meaningful if most onsets are beats. Off the
        wire they are not: measured on this rig, ~35% of intervals land on the true grid and the
        rest are syncopation, bleed and noise. A median over that is close to arbitrary, which is
        why the log filled with bootstraps at 56, 122, 105, 92, 128, 114 BPM on a beat that never
        changed tempo — and every one of them was then rejected and re-bootstrapped seconds later.

        Instead: propose candidate periods from the intervals themselves (and their subdivisions
        and multiples, so half-time kick patterns and double-time hats both reach the tactus), and
        score each by how much of the whole window it explains — an interval counts if it sits
        near an INTEGER multiple of the candidate, weighted by how near. That is a small
        autocorrelation, and it survives a majority of off-grid onsets because the wrong candidates
        explain nothing consistently while the right one explains every real beat in the window."""
        self.pending.append(t)
        if len(self.pending) > AUDIO_PLL_BOOTSTRAP_MAX:
            self.pending.pop(0)
        if len(self.pending) < AUDIO_PLL_BOOTSTRAP_MIN:
            return

        # The envelope autocorrelator knows the PERIOD far better than this scoring ever did (100%
        # of cold windows against 20% on the file that used to fail), so when it has an answer,
        # take it and use the onsets only for PHASE. The scoring below is kept as the fallback for
        # the first few seconds, before the ODF window has filled.
        if self.hint_period:
            # Folded defensively: apply_tempo_estimate already folds what it stores, but a hint
            # banked BEFORE the tap would otherwise re-lock the old octave.
            p = self._fold_to_tap_octave(self.hint_period)
            p = self._fold_below_preference(p)
            phase = self._anchor_phase(p, self.pending)
            best_score = 0.0
            for ot in self.pending:
                d = (ot - phase) % p
                err = min(d, p - d)
                if err <= AUDIO_PLL_BOOTSTRAP_TOL_S:
                    best_score += 1.0 - err / AUDIO_PLL_BOOTSTRAP_TOL_S
            # The kicks still have to agree that SOMETHING is on this grid — the estimator can be
            # confident about a rhythm the kick band cannot see at all — but the bar is low on
            # purpose. It is a sanity check on the PHASE, not a second opinion on the period: the
            # full bootstrap threshold rejected the estimator's (correct) grid 107 times out of
            # 109, and every one of those fell through to the old scoring and locked garbage.
            chance = len(self.pending) * (AUDIO_PLL_BOOTSTRAP_TOL_S / p)
            if best_score - chance >= AUDIO_PLL_HINT_MIN_SCORE * len(self.pending):
                self.period = p
                self.phase = phase
                self.last_accepted_t = self.pending[-1]
                self.locked = True
                self.outcomes.clear()
                self.grid_kicks = 0
                self._tempo_votes = 0
                self._tempo_want = None
            # Either way, stop here. Once the estimator has an answer, guessing a DIFFERENT period
            # off eight onsets is not a fallback, it is the bug this change exists to remove.
            return

        iois = [b - a for a, b in zip(self.pending, self.pending[1:])]

        cands = []
        for d in iois:
            for f in (1.0, 0.5, 1.0 / 3.0, 0.25, 2.0, 3.0):
                p = d * f
                if p > 0 and AUDIO_PLL_BPM_MIN <= 60.0 / p <= AUDIO_PLL_BPM_MAX:
                    cands.append((p, 1.0))
        # The period we were already running carries a bonus. Re-locking onto the tempo we just
        # lost is nearly always right — a lock drop means "stopped hearing beats", not "the song
        # changed key" — and it is what stops the reported BPM jumping every time a fill or a
        # quiet bar knocks the lock out. A real tempo change still wins by explaining more.
        if self.period and AUDIO_PLL_BPM_MIN <= 60.0 / self.period <= AUDIO_PLL_BPM_MAX:
            cands.append((self.period, AUDIO_PLL_BOOTSTRAP_CONTINUITY))

        # Score by how many ONSETS sit on the candidate's grid, not by how many consecutive
        # INTERVALS are integer multiples of it. The interval test looks equivalent and isn't:
        # material that plays eighth notes gives consecutive gaps of half a beat and one and a
        # half beats, neither of them an integer multiple, so the true tempo scores near zero and
        # never locks (measured on the 177.6 BPM test beat: 0.35 against a threshold of 3.15).
        # Onsets landing on a grid is the question actually being asked, and subdivisions simply
        # fail to score instead of poisoning the answer.
        #
        # The grid's offset comes from the circular mean of the onsets modulo the candidate — the
        # phase that best centres them — so each candidate is judged at its own best alignment
        # rather than against an arbitrary starting onset.
        best, best_score = None, 0.0
        for p, bonus in cands:
            sin_sum = cos_sum = 0.0
            for ot in self.pending:
                ang = 2.0 * math.pi * (ot / p)
                sin_sum += math.sin(ang)
                cos_sum += math.cos(ang)
            offset = math.atan2(sin_sum, cos_sum) / (2.0 * math.pi) * p
            score = 0.0
            for ot in self.pending:
                d = (ot - offset) % p
                err = min(d, p - d)
                if err <= AUDIO_PLL_BOOTSTRAP_TOL_S:
                    score += 1.0 - err / AUDIO_PLL_BOOTSTRAP_TOL_S
            # Two opposite biases have to be cancelled or the winner is decided by arithmetic
            # rather than by the music. (1) A tolerance expressed as a FRACTION of the candidate
            # period gives a half-tempo grid twice the absolute catching window, so it scores
            # higher for free — that alone locked a 118.8 BPM track at 62.3. Hence an absolute
            # window. (2) With an absolute window, a SHORTER period has more grid lines, so it
            # catches more onsets by luck — the mirror-image bias toward double tempo. Subtracting
            # the score a random onset train would earn on this candidate (w/p per onset) removes
            # exactly that, leaving how well the grid explains the music beyond chance.
            score = (score - len(self.pending) * (AUDIO_PLL_BOOTSTRAP_TOL_S / p)) * bonus
            if score > best_score:
                best, best_score, best_offset = p, score, offset

        if best and best_score >= AUDIO_PLL_BOOTSTRAP_MIN_SCORE * len(self.pending):
            # best_offset is a grid point of `best`; folding by a factor of two keeps it one
            # (doubling selects a subset of the same lines, halving interleaves extra ones), so
            # the phase anchoring below stays valid without re-deriving the offset.
            best = self._fold_to_tap_octave(best)
            best = self._fold_below_preference(best)
            self.period = best
            # Anchor the phase to a grid point NEAR the most recent onset, not to the raw offset
            # (which sits near t=0). update_kick measures (t - phase) % period, so a phase left
            # hundreds of periods behind gives every later period refinement that many times the
            # leverage: a 0.45ms period nudge moved the predicted grid by 99ms — a fifth of a beat
            # — and every following kick fell outside tolerance until the grid was thrown away.
            # Same trap as fitting a tap window from a distant origin; keep the origin close.
            self.phase = best_offset + round((self.pending[-1] - best_offset) / best) * best
            self.last_accepted_t = self.pending[-1]
            self.locked = True
            self.outcomes.clear()
            self.grid_kicks = 0

    def update_kick(self, t, source="kick"):
        """source distinguishes which detector produced this onset (both kick and snare call
        this into the SAME lock — see stage_lighting.py:2977/:3209). A snare REJECT no longer
        counts toward the reject-rate abandon-and-rebootstrap decision below: offline analysis
        (scratchpad/pll_source_stability.py) measured 99 lock re-acquisitions on a 273s test file
        with snare feeding the PLL vs. 31 kick-only — snare's onset acceptance is noisier than
        kick's, and a noisy snare hit was pushing the shared rolling reject-rate over
        AUDIO_PLL_REJECT_RATE_LIMIT far more often than kick's own evidence would justify,
        live-confirmed to collapse PLL confidence below the 0.6 Beat-Light-flash floor within
        ~15s. Kick stays the sole authority on "is this grid wrong"; snare (accepted OR rejected)
        still refines phase/period/bpm_hist same as before — it just can't force an abandon on
        its own noise."""
        self.recent.append(t)
        if not self.locked:
            self._bootstrap(t)
            return False
        predicted = (t - self.phase) % self.period
        error = predicted if predicted < self.period / 2 else predicted - self.period
        if abs(error) > self.period * AUDIO_PLL_LOCK_TOLERANCE:
            if self.tap_seeded and self._on_offbeat_grid(t):
                # The operator tapped this grid deliberately, and this kick lands squarely on a
                # subdivision of it — an off-beat hit, not evidence the grid is wrong. Ignore it
                # entirely (no outcome recorded) instead of counting it as a rejection.
                #
                # Without this, tapping HALF-time can't stick: every other real kick lands on the
                # half-beat, which reads as a reject, and a steady ~50% miss rate crosses
                # AUDIO_PLL_REJECT_RATE_LIMIT as soon as the window holds an odd number of
                # samples — the PLL then re-bootstraps straight back to the tempo the operator
                # was overriding. Deliberately NOT applied to auto-bootstrapped locks, where a
                # persistent half-miss really does mean the grid is wrong and re-bootstrapping is
                # the correct response.
                return False
            offbeat = self._on_offbeat_grid(t)
            if source == "kick":
                self.outcomes.append(False)
                self.offbeat_rejects.append(offbeat)
            # A wrong grid from a bad bootstrap doesn't necessarily reject every
            # beat — e.g. locking to 2/3 of the true period rejects every OTHER
            # correct beat forever (a stable 50% miss rate), which never forms a
            # long consecutive streak. Judge the ROLLING RATE, not a streak: once
            # enough of the recent window has been "syncopated", distrust the lock
            # and re-bootstrap fresh from recent onsets instead of staying stuck.
            limit = (AUDIO_PLL_REJECT_RATE_LIMIT_TAP if self.tap_seeded
                     else AUDIO_PLL_REJECT_RATE_LIMIT)
            # Confidence buys inertia. Until now this decision ignored confidence entirely, so a
            # grid that had been reporting the same tempo for half a minute was abandoned on
            # exactly the same evidence as one born four seconds ago — which is precisely the
            # "it suddenly decided 100 BPM was really 77" complaint. The bar to abandon a grid now
            # rises with how well that grid has been working: at confidence 0 nothing changes
            # (an unproven grid must still turn on a dime), while a settled one needs the recent
            # window to be almost entirely rejections before it is given up.
            #
            # This cannot wedge a genuinely wrong grid: a real song change rejects ~100% of kicks,
            # which clears the bar at any confidence. And confidence itself decays as soon as the
            # reported tempo starts moving, so a grid that is drifting loses its own protection.
            # Inertia must be EARNED, and confidence alone does not prove it was: seed_from_tap
            # prefills the bpm window, so a tapped tempo starts out looking confident before a
            # single kick has agreed with it. Gating on kicks this grid has actually accepted
            # keeps a WRONG tap yielding to the real tempo (the stale-tap-seed cases) while a grid
            # that has genuinely been working still gets its protection.
            # ...but NOT when the rejections are systematically on the half-beat. That pattern
            # means the grid is at the wrong OCTAVE — locked to half or double the real tempo —
            # and a wrong octave is precisely the grid that must stay easy to abandon. Protecting
            # it would freeze the detector at 59 BPM on a 119 BPM track, which is one of the
            # wrong tempos this rig actually lands on. Noise scatters; an octave error does not.
            systematic_octave = (len(self.offbeat_rejects) >= AUDIO_PLL_OCTAVE_MIN_SAMPLES
                                 and sum(self.offbeat_rejects)
                                 >= AUDIO_PLL_OCTAVE_FRACTION * len(self.offbeat_rejects))
            if not systematic_octave:
                earned = min(1.0, self.grid_kicks / AUDIO_PLL_INERTIA_KICKS)
                limit += ((1.0 - limit) * min(1.0, self.confidence) * earned
                          * AUDIO_PLL_REJECT_CONF_SCALE)
            if (len(self.outcomes) >= AUDIO_PLL_REJECT_MIN_SAMPLES
                    and sum(1 for ok in self.outcomes if not ok) / len(self.outcomes) > limit):
                # Abandoning the grid was the only escape from a wrong tempo before the estimator
                # existed. It no longer is, and it is expensive: every drop is a gap in the
                # reported BPM and a re-lock that has to be paid for again. So when the estimator
                # independently agrees with the PERIOD we are running, the tempo is not what is
                # wrong — the PHASE is. Re-anchor it on the recent kicks and stay locked.
                if (self.hint_period
                        and abs(self.period / self.hint_period - 1.0) <= AUDIO_TEMPO_ADOPT_TOL
                        and len(self.recent) >= 4):
                    self.phase = self._anchor_phase(self.period, self.recent)
                    self.outcomes.clear()
                    self.offbeat_rejects.clear()
                    return False
                self.locked = False
                # The GRID is being abandoned; the tapped OCTAVE is not. _bootstrap folds whatever
                # it settles on, so the re-lock lands back in the octave the operator asked for
                # rather than on the half-time reading that caused this abandon in the first place
                # — which is precisely the case a human tap exists to settle.
                self.pending = [t]
                self.accept_count = 0
                self.grid_kicks = 0
                self.outcomes.clear()
                self.offbeat_rejects.clear()
            return False
        if source == "kick":
            self.outcomes.append(True)
        self.grid_kicks += 1
        phase_gain = (AUDIO_PLL_PHASE_GAIN if source == "kick"
                      else AUDIO_PLL_PHASE_GAIN * AUDIO_PLL_SNARE_PHASE_SCALE)
        self.phase += phase_gain * error
        # Kick-only, same reasoning as the phase-gain/outcome-tracking split above: measured
        # offline (scratchpad/findings_2026-08-31_adopt_tol_bpm_bias.md), feeding snare accepts
        # into this SAME period estimate as kick systematically drifted the tracked tempo off
        # true -- +1.5% from snare alone on one test file, +2.7% combined with the tempo
        # estimator's own (otherwise-accurate) hint never being trusted enough to correct it
        # (AUDIO_TEMPO_ADOPT_TOL's 4% window read the drifted lock as "close enough"). Snare's
        # onset timing isn't wrong, exactly -- it just isn't the same evidence as a kick-to-kick
        # interval, and averaging the two together is what introduced the bias. Kick-only, this
        # same file tracked within 0.3% of true tempo.
        if source == "kick" and self.last_kick_accepted_t is not None and t > self.last_kick_accepted_t:
            # t == last_kick_accepted_t is a real, reachable case, not defensive paranoia: two
            # kick onsets landing in the same processed sample block accept with an identical t.
            # That used to divide by zero here (period_est = 0/n -> 60.0/period_est), which
            # _run's try/except silently swallowed as an "AUDIO-ERR capture loop error" and
            # restarted the capture loop -- a spurious ~3s lock drop on every coincident hit. A
            # same-instant accept carries no new period information, so just skip the refinement,
            # same as any other accept that doesn't change the period evidence.
            delta = t - self.last_kick_accepted_t
            n = max(1, round(delta / self.period))
            period_est = delta / n
            if AUDIO_PLL_BPM_MIN <= 60.0 / period_est <= AUDIO_PLL_BPM_MAX:
                self.accept_count += 1
                # Running-average gain: starts at PLL_PERIOD_GAIN (respond fast
                # right after lock) and shrinks like 1/n as accepted kicks pile up,
                # so the estimate keeps tightening with evidence instead of
                # orbiting a fixed-EMA noise floor forever. Floored at
                # PLL_PERIOD_GAIN_MIN so a real tempo change (DJ ramp) still gets
                # tracked instead of the estimate ossifying completely.
                gain = max(AUDIO_PLL_PERIOD_GAIN_MIN,
                           1.0 / (AUDIO_PLL_PERIOD_GAIN_VIRTUAL_N + self.accept_count))
                self.period += gain * (period_est - self.period)
        if source == "kick":
            self.last_kick_accepted_t = t
        self.last_accepted_t = t
        self.bpm_hist.append(60.0 / self.period)
        return True

    def _on_offbeat_grid(self, t):
        """Does this kick land on the half-beat ('the and') rather than nowhere near the grid at
        all? Used only to tell ordinary off-beat placement apart from a genuinely wrong grid —
        see update_kick."""
        sub = self.period / 2.0
        off = (t - self.phase) % sub
        return min(off, sub - off) <= self.period * AUDIO_PLL_OFFBEAT_TOL

    def seed_from_tap(self, bpm, t):
        """A human tap is worth more than any amount of onset evidence — adopt it outright as the
        new setpoint rather than nudging toward it. Returns True if a full (period+phase) seed
        happened, False if only the phase could be anchored.

        Deliberately octave-honest: tapping half-time HALVES the tempo and tapping double-time
        DOUBLES it, slowing or speeding every beat-driven animation to match, instead of being
        "corrected" back to whatever the kick detector thinks the real tactus is. The tapped
        octave then survives on its own — update_kick's modulo-grid error means kicks at twice
        the seeded rate reject ~50% of the time (under AUDIO_PLL_REJECT_RATE_LIMIT, so no
        re-bootstrap), kicks at half the rate all accept via n = round(delta/period), and
        apply_quantum_hint snaps to the nearest quantum multiple, which is octave-agnostic."""
        # Even a single tap with no interval behind it is a free phase anchor: people tap ON the
        # beat, so t is a beat instant regardless of whether we can derive a period from it.
        self.phase = t
        self.last_accepted_t = t
        if not bpm or not (AUDIO_PLL_TAP_BPM_MIN <= bpm <= AUDIO_PLL_TAP_BPM_MAX):
            return False
        self.period = 60.0 / bpm
        self.locked = True
        self.tap_seeded = True
        self.tap_period = self.period
        self._tap_anchor_bpm = bpm
        # A tap asserts a tempo; it has not yet been confirmed by a single kick. Reset the
        # earned-evidence counter so the new grid must prove itself before it gets inertia.
        self.grid_kicks = 0
        self.pending = []
        self.outcomes.clear()
        # Don't reset accept_count to 0 — a tap IS evidence, and restarting the period-gain
        # schedule from scratch would let the next few kicks drag the tapped period straight off
        # the octave the operator just asked for.
        self.accept_count = int(AUDIO_PLL_GAIN_FULL_N * AUDIO_PLL_TAP_SEED_CONF)
        # Same idea for confidence: fill the bpm window with the tapped tempo so the seed starts
        # at AUDIO_PLL_TAP_SEED_CONF (zero spread, partial window) instead of cratering to 0 on
        # every tap, which would drag down the 16-bar auto-scene confidence window for no reason.
        # Partial, not full: a tap is a claim, and the remaining slots have to be earned by real
        # kicks agreeing with it before confidence can reach AUDIO_CONF_HIGH.
        self.bpm_hist.clear()
        for _ in range(max(2, int(AUDIO_PLL_CONF_WINDOW * AUDIO_PLL_TAP_SEED_CONF))):
            self.bpm_hist.append(bpm)
        return True

    def apply_quantum_hint(self, quantum):
        if not self.locked or quantum is None:
            return
        n = round(self.period / quantum)
        if n < 1:
            return
        hinted = quantum * n
        if AUDIO_PLL_BPM_MIN <= 60.0 / hinted <= AUDIO_PLL_BPM_MAX:
            # The quantum grid (coarse, hi-hat-derived) exists to catch octave
            # errors (kick-only period locked to 2x/3x truth), not to fine-tune an
            # already-good kick lock — its own resolution has multi-ms error that,
            # multiplied by n and applied every 2s indefinitely, would out-vote a
            # kick-only estimate that's actually more precise. Same fix as the
            # period gain: fade this hint out as accepted-kick evidence piles up.
            gain = max(AUDIO_QUANTUM_BLEND_MIN,
                       1.0 / (AUDIO_QUANTUM_BLEND_VIRTUAL_N + self.accept_count))
            self.period += gain * (hinted - self.period)


class _AudioShared(ctypes.Structure):
    """Fields _AudioCaptureWorker publishes from its own OS process and AudioTempoDetector's
    properties read from the main process — see the multiprocessing design note above
    AudioTempoDetector. Plain ctypes, no lock: every field here was already read/written without
    synchronization when this was one thread among several sharing the GIL (a torn read of a
    double/bool on a 32-bit MIPS is not a new risk this refactor introduces), so a
    mp_sharedctypes.RawValue costs nothing extra over that and avoids a lock per field access
    on the router's slowest resource. pll_period/pll_bpm/confirm_count exist only to carry the
    tempo-confirm and beat-align events across the process boundary — see _beat_pulse_loop."""
    _fields_ = [
        ("locked", ctypes.c_bool),
        ("no_signal", ctypes.c_bool),
        ("audible", ctypes.c_bool),
        ("silent_for", ctypes.c_double),
        ("level", ctypes.c_double),
        ("level_raw", ctypes.c_double),
        ("kick_level_raw", ctypes.c_double),   # each dongle's own raw peak, for the level meter —
        ("snare_level_raw", ctypes.c_double),  # level_raw above is max(kick, snare), not per-channel
        ("kick_env", ctypes.c_double),          # peak of the kick onset's own smoothed envelope
                                                 # (ko_fast) reached this chunk, i.e. exactly what
                                                 # gets compared against AUDIO_KICK_ABS_THRESH — a
                                                 # blind fixed floor is how this broke once already,
                                                 # so this is now a live number, not a guess
        ("snare_onset_env", ctypes.c_double),    # peak snare-bin value seen this chunk, compared
                                                  # against AUDIO_SNARE_ONSET_ABS_THRESH — same
                                                  # live-number-not-a-guess reasoning as kick_env
        ("gate", ctypes.c_double),
        ("confidence", ctypes.c_double),
        ("backlog_s", ctypes.c_double),
        ("shed_s", ctypes.c_double),
        ("warmup_active", ctypes.c_bool),
        ("last_warmup_s", ctypes.c_double),
        ("shed_rate_sps", ctypes.c_double),
        ("warmup_flaps", ctypes.c_int),
        ("clock_skew", ctypes.c_double),
        ("clock_skew_lo", ctypes.c_double),
        ("capture_busy_s", ctypes.c_double),
        ("snare_merge_calls", ctypes.c_int),
        ("snare_merge_hits", ctypes.c_int),
        ("snare_period", ctypes.c_int),
        ("snare_contrast", ctypes.c_double),
        ("snare_slot", ctypes.c_int),
        ("snare_has_anchor", ctypes.c_bool),
        ("snare_anchor_t", ctypes.c_double),
        ("pll_period", ctypes.c_double),
        ("pll_bpm", ctypes.c_double),
        ("confirm_count", ctypes.c_ulong),
    ]


class AudioTempoDetector:
    """Main-process handle for the audio capture subsystem, which runs in its own OS process
    (see _audio_capture_entry/_AudioCaptureWorker below) instead of a thread — this is what gets
    it off the GIL the render/HTTP threads share, so a busy scene-render or a /diag poll can no
    longer stall the audio clock (see [[auto-dim-latency-is-cpu-contention-not-timers]] and
    [[router-is-4-core-multiprocessing-plan]] in memory for why this exists). Every property here
    reads straight from shared memory (_AudioShared, no lock — see its docstring), so a read from
    SceneEngine or the /state handler costs about what a plain attribute read used to.

    reset_on_silence/hint_from_tap are the two rare commands that have to run INSIDE the capture
    process (they touch the live _BeatPLL/_SnarePattern objects, which only exist there) — they
    just enqueue onto cmd_q instead of calling straight through. adopt_now is different: it only
    needs to READ the child's current lock (shared.locked/pll_bpm) and then call tap/engine
    directly, both of which live in THIS process, so it needs no round trip at all.

    poll() is the other half of the boundary: SceneEngine._beat_pulse_loop calls it once per
    ~20ms tick to drain the capture process's diag lines into /diag's ring, and to apply the two
    events the capture loop used to fire straight into tap/engine before it was a separate
    process — a fresh confirmed-kick tempo, and a fresh drum-aligned beat."""

    def __init__(self, tap, engine, device=None, snare_device=None):
        self.tap = tap
        self.engine = engine
        self.device = device   # explicit ALSA device (e.g. "plughw:1,0"), else auto-detected
        self.snare_device = snare_device  # optional dedicated snare dongle; None -> auto-detect
        self.shared = mp_sharedctypes.RawValue(_AudioShared)
        # RawValue zero-inits everything (False/0.0), which is right for every field except
        # these two — matching _AudioCaptureWorker's/_SnarePattern's own fresh-start defaults so
        # a read before the child's first published chunk isn't misleading.
        self.shared.gate = AUDIO_SOUND_FLOOR
        self.shared.snare_period = 1
        self.shared.snare_contrast = 1.0
        self.cmd_q = multiprocessing.Queue()
        self.diag_q = multiprocessing.Queue()
        self._proc = None
        self._last_confirm_count = 0   # edge tracker for the confirmed-bpm poll, see poll()
        self._last_restart_attempt = 0.0   # watchdog cooldown, see poll()
        self._poll_tick = 0   # see poll()'s POLL_SLOW_EVERY

    # ── published fields, all backed by shared memory ──────────────────────────────────────
    @property
    def locked(self):
        return bool(self.shared.locked)

    @property
    def confidence(self):
        return self.shared.confidence

    @property
    def no_signal(self):
        return bool(self.shared.no_signal)

    @property
    def audible(self):
        return bool(self.shared.audible)

    @property
    def silent_for(self):
        return self.shared.silent_for

    @property
    def level(self):
        return self.shared.level

    @property
    def level_raw(self):
        return self.shared.level_raw

    @property
    def kick_level_raw(self):
        return self.shared.kick_level_raw

    @property
    def snare_level_raw(self):
        return self.shared.snare_level_raw

    @property
    def kick_env(self):
        return self.shared.kick_env

    @property
    def snare_onset_env(self):
        return self.shared.snare_onset_env

    @property
    def gate(self):
        return self.shared.gate

    @property
    def backlog_s(self):
        return self.shared.backlog_s

    @property
    def shed_s(self):
        return self.shared.shed_s

    @property
    def warmup_active(self):
        return bool(self.shared.warmup_active)

    @property
    def last_warmup_s(self):
        return self.shared.last_warmup_s

    @property
    def shed_rate_sps(self):
        return self.shared.shed_rate_sps

    @property
    def warmup_flaps(self):
        return self.shared.warmup_flaps

    @warmup_flaps.setter
    def warmup_flaps(self, value):
        # SceneEngine._beat_pulse_loop does `at.warmup_flaps += 1` — a plain read-modify-write on
        # shared memory, same non-atomicity this counter already had as a GIL-shared int (it's a
        # diagnostic flap count for one log line, not something a lost increment can hurt).
        self.shared.warmup_flaps = value

    @property
    def clock_skew(self):
        return self.shared.clock_skew

    @property
    def clock_skew_lo(self):
        return self.shared.clock_skew_lo

    @property
    def _capture_busy_s(self):
        return self.shared.capture_busy_s

    @property
    def _snare_merge_calls(self):
        return self.shared.snare_merge_calls

    @property
    def _snare_merge_hits(self):
        return self.shared.snare_merge_hits

    @property
    def snare_period(self):
        """Beats between snare hits, 1 when there is no pattern worth reporting."""
        return self.shared.snare_period if self.shared.locked else 1

    @property
    def snare_anchor_t(self):
        """Absolute time of the most recent beat that carried the snare, or None."""
        return (self.shared.snare_anchor_t
                if (self.shared.locked and self.shared.snare_has_anchor) else None)

    @property
    def snare_contrast(self):
        return self.shared.snare_contrast if self.shared.locked else 1.0

    @property
    def snare_slot(self):
        """Which residue mod `snare_period` carries the snare, or None when there is no pattern."""
        return (self.shared.snare_slot
                if (self.shared.locked and self.shared.snare_period > 1) else None)

    # ── lifecycle ────────────────────────────────────────────────────────────────────────────
    def start(self):
        if self._proc is not None:
            return
        # Construct + .start() BEFORE assigning to self._proc — not after. _watchdog() runs
        # concurrently on _pulse_thread from the moment SceneEngine.__init__ returns, well before
        # main() ever calls this. If self._proc were assigned first (as it briefly was), there was
        # a real window where self._proc was non-None but .is_alive() still returned False (true
        # for any Process object before .start() has run) — exactly _watchdog()'s "died, relaunch"
        # signal. That race spawned a SECOND live audio-capture child on ~every boot (confirmed
        # live on the router: two children, same parent, PIDs a moment apart, right after a clean
        # reboot with zero deploys) — doubling the audio DSP pipeline's memory/CPU footprint on a
        # router that's already ~118MB-tight, and very likely the dominant contributor to the
        # chronic OOM-killer pattern. Assigning only after .start() means _watchdog() only ever
        # observes self._proc as None (not yet started) or already-alive (fully started) — never
        # the in-between state that fooled it.
        proc = multiprocessing.Process(
            target=_audio_capture_entry,
            args=(self.shared, self.cmd_q, self.diag_q, self.device, self.snare_device),
            daemon=True)
        proc.start()
        self._proc = proc

    def terminate_child(self):
        """Called right before the deploy-restart os.execv (see the /deploy handler) — os.execv
        replaces THIS process's image but does nothing to a separate child process, which would
        otherwise be silently orphaned still holding /dev/dsp open (OSS capture devices are
        exclusive-open) and block the freshly execv'd process from ever capturing again."""
        proc = self._proc
        if proc is not None and proc.is_alive():
            proc.terminate()
            proc.join(timeout=2.0)

    # ── commands, run inside the capture process (see _AudioCaptureWorker._run_commands) ──────
    def reset_on_silence(self, why="dim-enter"):
        try:
            self.cmd_q.put_nowait(("reset_on_silence", why))
        except Exception:
            pass

    def hint_from_tap(self, bpm, t):
        try:
            self.cmd_q.put_nowait(("hint_from_tap", bpm, t))
        except Exception:
            pass

    def adopt_now(self):
        """Push whatever the background listener is currently locked to straight into the rig's
        tempo — called when Auto Tap is switched ON, so the BPM snaps immediately instead of
        waiting for the next confirmed kick (which may be most of a bar away, or never if the
        track is mid-breakdown). No-op if there's no lock to adopt. Reads the child's shared state
        directly rather than round-tripping through cmd_q — tap/engine live in THIS process, so
        there's nothing the child needs to do here."""
        if not self.shared.locked or not self.shared.pll_bpm:
            return
        old_beat_s = self.tap.beat_seconds
        self.tap.set_external_bpm(round(self.shared.pll_bpm, 1))
        self.engine._rephase_on_tempo_change(old_beat_s, self.tap.beat_seconds)

    def _watchdog(self):
        """Relaunch the capture child if it dies unexpectedly (e.g. OOM-killed — the router's
        ~118MB RAM is tight enough that this happens for real) instead of leaving kick/snare
        silently dead until someone notices and manually restarts the whole service. start() only
        launches once (self._proc stays a dead-but-non-None Process object forever after), so this
        is the only thing that notices. 2s cooldown between attempts so a crash-loop (e.g.
        genuinely out of memory system-wide) retries at a sane rate instead of hammering fork()
        every ~20ms tick."""
        if self._proc is None or self._proc.is_alive():
            return
        now = time.time()
        if now - self._last_restart_attempt < 2.0:
            return
        self._last_restart_attempt = now
        _crash_log(f"AUDIO-CAPTURE-DIED exitcode={self._proc.exitcode} — relaunching")
        # Until now a relaunch left no counted trace anywhere — the child would die (OOM is the
        # usual cause on this box) and come back with only a crash.log line to show for it.
        _tm_event("AUDIO-RESTART",
                  f"capture child died (exit {self._proc.exitcode}) — relaunched", sev=3, gap=0)
        # Same start()-before-assign ordering as start() above, for the same reason.
        proc = multiprocessing.Process(
            target=_audio_capture_entry,
            args=(self.shared, self.cmd_q, self.diag_q, self.device, self.snare_device),
            daemon=True)
        proc.start()
        self._proc = proc

    # _watchdog()'s is_alive() and diag_q draining both cost a real syscall each (multiprocessing
    # primitives, not free in-process checks) — measured live 2026-08-28 at ~0.5-1.1ms and
    # ~2-3ms respectively, EVEN WHEN THE QUEUE IS EMPTY (get_nowait() on a multiprocessing.Queue
    # still polls the underlying pipe). At every-tick (~20ms/50Hz) cadence that was the dominant
    # cost of _beat_pulse_loop (see [[chronic-cpu-load-strip-flush-beat-pulse]]). Neither needs
    # that cadence: the watchdog's own restart has a 2s cooldown regardless, and diag_q only
    # feeds the human-facing /diag debug log. Only every POLL_SLOW_EVERY'th tick pays this cost;
    # the actual real-time beat-sync reads below (confirm_count/snare_anchor, plain shared-memory
    # ctypes reads, no syscall) still run every tick, unchanged.
    POLL_SLOW_EVERY = 5   # ~100ms cadence at the loop's nominal 20ms tick

    def poll(self):
        """Called once per SceneEngine._beat_pulse_loop tick (~20ms, see there)."""
        self._poll_tick += 1
        if self._poll_tick % self.POLL_SLOW_EVERY == 0:
            self._watchdog()
            n = 0
            while n < 50:
                try:
                    ts, kind, text, data = self.diag_q.get_nowait()
                except queue.Empty:
                    break
                with _DIAG_LOCK:
                    _DIAG_RING.append({"ts": ts, "kind": kind, "text": text, "data": data})
                # Mirror the ones that mean "the audio path was hurting" onto the session
                # timeline. This reuses the queue the child already writes to — the drain
                # costs 2-3ms per call even when empty (which is why POLL_SLOW_EVERY exists),
                # so a second IPC channel for this would be a real regression.
                if kind in _TM_AUDIO_EVENT_KINDS:
                    _tm_event(kind, text, sev=_TM_AUDIO_EVENT_KINDS[kind])
                n += 1

        confirm_count = self.shared.confirm_count
        if confirm_count != self._last_confirm_count:
            self._last_confirm_count = confirm_count
            # Only DRIVE the rig's tempo while Auto Tap is the selected source — the detector
            # itself runs continuously (see AudioTempoDetector.start) so the lock is already warm
            # whenever the user flips the toggle on (see adopt_now).
            if self.engine.tempo_source == "audio":
                old_beat_s = self.tap.beat_seconds
                self.tap.set_external_bpm(round(self.shared.pll_bpm, 1))
                self.engine._rephase_on_tempo_change(old_beat_s, self.tap.beat_seconds)

        if self.shared.snare_has_anchor and self.engine.tempo_source == "audio":
            # _align_to_audio_beat rate-limits itself (AUDIO_ALIGN_INTERVAL_S) — safe to call
            # every tick with whatever the child last published.
            self.engine._align_to_audio_beat(self.shared.snare_anchor_t, self.shared.pll_period,
                                             self.shared.confidence)


def _audio_capture_entry(shared, cmd_q, diag_q, device, snare_device):
    """multiprocessing.Process target: runs _AudioCaptureWorker for the life of the child
    process. Rebinds this PROCESS's own copy of the module-level _diag_record so every existing
    _diag_record(...) call inside the worker (unchanged from before this refactor) transparently
    crosses into the main process's /diag ring via diag_q, instead of writing into a _DIAG_RING
    only this process can ever see. Only rebinding a global, not a call-site change, is what
    keeps the DSP code below byte-for-byte the logic it always was."""
    global _diag_record
    def _child_diag_record(kind, text, data=None, to_disk=True):
        ts = time.time()
        try:
            diag_q.put_nowait((ts, kind, text, data or {}))
        except Exception:
            pass   # a full/broken queue must never crash the audio process
        if to_disk:
            _diag_write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))} {kind} {text}")
    _diag_record = _child_diag_record
    worker = _AudioCaptureWorker(shared, cmd_q, device, snare_device)
    worker.run_forever()


class _AudioCaptureWorker:
    """Runs in its OWN OS process (see _audio_capture_entry/AudioTempoDetector.start below),
    captures mono audio from /dev/dsp, and runs it through kick/high-band onset detection and a
    phase-locked beat clock. Everything below is unchanged from when this ran as a thread in the
    main process EXCEPT: published fields go through self.shared (an _AudioShared struct in
    shared memory, see there) instead of plain instance attributes, and the direct calls into
    TapTempo/SceneEngine on a confirmed kick / aligned beat are replaced with writes to
    shared.confirm_count/pll_bpm/snare_anchor_t — SceneEngine._beat_pulse_loop polls those once
    per ~20ms tick and makes the actual tap.set_external_bpm/_rephase_on_tempo_change/
    _align_to_audio_beat calls itself, since tap/engine live in the main process, not here.

    Listening runs CONTINUOUSLY from startup, regardless of engine.tempo_source; only the output
    is gated on tempo_source == "audio" (now checked by the main-process poller, not here). That
    way flipping Auto Tap on adopts a lock the detector has already had for the whole song
    (adopt_now) instead of bootstrapping from cold every time."""

    def __init__(self, shared, cmd_q, device=None, snare_device=None):
        self.shared = shared
        self.cmd_q = cmd_q
        self.device = device   # explicit ALSA device (e.g. "plughw:1,0"), else auto-detected
        self.snare_device = snare_device  # optional dedicated snare dongle; None -> auto-detect
                                  # AUDIO_DSP_DEVICE_SNARE, and if that's absent too, snare stays
                                  # derived from the kick device's own buffer (today's behavior)
        self._enabled = True   # the worker's own life IS the child process's life — nothing in
                                  # the codebase ever calls the old stop()/start() toggle (grepped
                                  # 2026-08-25), so this only ever needs to be True; kept as a flag
                                  # (not `while True`) purely so the existing loop bodies below
                                  # didn't need touching.
        self._thread = None
        self._proc = None
        self._snare_thread = None   # second capture thread, only runs when a snare dongle exists
        self._snare_proc = None
        self._cmd_thread = None
        self._snare_bins_ext = deque()  # (time, peak) fed by _snare_capture_loop, consumed by
                                  # _capture_loop exactly like its own local snare_bins deque
        self._snare_level_raw = 0     # raw broadband peak from the snare dongle's own chunk, so
        self._snare_level_t = 0.0     # _capture_loop's silence gate can hear it too (see there)
        self._snare_lag_max_chunks = None   # learned backlog threshold, snare dongle's own
        self._pll = None          # live _BeatPLL while capturing — see _capture_loop/hint_from_tap
        self._tap_confirm_t = 0.0 # wall time of the last manual-tap seed — see hint_from_tap
        self.heard_sound_ever = False  # has the mic EVER cleared the gate since capture started?
                                  # The honest "is this mic alive" test. Without it, a dead or
                                  # unplugged dongle reports no_signal 8s after boot and would drag
                                  # the rig into the Auto Dim fallback forever. Worker-local only —
                                  # nothing outside this process ever reads it.
        self._benign_reopen = False  # see _capture_loop's self-heal `break` and _run: True only
                                  # for the routine "silent 60s+, reopening the device" self-heal,
                                  # never for a real capture error — lets _run preserve
                                  # heard_sound_ever across it instead of wiping it (see _run).
        self._snare = None        # live _SnarePattern while capturing
        self._lag_max_chunks = None   # learned capture-backlog threshold; see _capture_loop
        self._learn_bursts = []       # partial granule-learning progress (see _capture_loop) —
                                  # an instance attribute, not a function-local, so a device
                                  # reopen mid-measurement RESUMES instead of restarting from
                                  # zero. Under real sustained load the outer capture loop can
                                  # iterate slowly enough that AUDIO_CAPTURE_LEARN_ITERS takes
                                  # much longer than the ~60s self-heal reopen interval, and a
                                  # local list used to lose all progress on every single one of
                                  # those reopens — live-confirmed 2026-08-24: a ~6+ minute live
                                  # drum test never once learned lag_max_chunks, so backlog grew
                                  # past 6s with shed staying frozen at 0 the entire time.
        self.warmup_started_at = None   # worker-local; only last_warmup_s/shed_rate_sps (in
                                  # `shared`) are published once an episode completes
        self._warmup_shed_at_start = 0.0
        self._warmup_last_behind_wall = 0.0

    def run_forever(self):
        """Child-process entry point (see _audio_capture_entry): starts the kick-capture,
        snare-capture, and command-drain loops as threads WITHIN this one process — exactly the
        two capture threads that used to run in the main process, now sharing a GIL only with
        each other and with nothing that renders light or serves HTTP."""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._snare_thread = threading.Thread(target=self._run_snare, daemon=True)
        self._snare_thread.start()
        self._run_commands()   # blocks forever on the main thread of this process

    def _run_commands(self):
        """Drains the rare main->child commands (a manual TAP, Auto Dim's reset_on_silence) —
        see AudioTempoDetector.hint_from_tap/reset_on_silence in the main process, which just
        enqueue onto cmd_q rather than calling these methods directly, since self._pll/self._snare
        live only in this process."""
        while True:
            try:
                msg = self.cmd_q.get(timeout=0.5)
            except queue.Empty:
                continue
            kind = msg[0]
            if kind == "hint_from_tap":
                self.hint_from_tap(msg[1], msg[2])
            elif kind == "reset_on_silence":
                self.reset_on_silence(msg[1])

    def hint_from_tap(self, bpm, t):
        """A manual TAP while the listener is running: hand it to the PLL as an authoritative
        setpoint (see _BeatPLL.seed_from_tap). Works in manual mode too — it primes the lock so
        Auto Tap is already on the right tempo when it gets switched on."""
        pll = self._pll
        if pll is None:
            return
        if pll.seed_from_tap(bpm, t):
            # A tap counts as a beat confirmation for the lock-drop timer too, otherwise the
            # capture loop tears the fresh lock down on its very next chunk whenever the room is
            # quiet (last_confirmed still sitting back before the silence started).
            self._tap_confirm_t = t
            self.shared.locked = True
            self.shared.confidence = pll.confidence
            _diag_record("AUDIO-SEED", f"tap seeded bpm={bpm:.1f}")

    def reset_on_silence(self, why="dim-enter"):
        """Called the moment Auto Dim genuinely parks the stage (SceneEngine._enter_pulse_fallback)
        — the room has, by that already-tuned judgment, actually gone quiet, not just paused
        between hits.

        Without this, the room going quiet DIDN'T stop the detector trusting its old read: `locked`
        and `confidence` only zero out after AUDIO_LOCK_DROP_S (up to ~12s at high confidence, via
        AUDIO_LOCK_DROP_CONF_SCALE) — several times slower than Auto Dim's own ~3.5s door-to-door
        silence judgment — and even then, `_BeatPLL.bpm_hist` (the whole basis of `.confidence`,
        see its docstring) is deliberately NOT cleared on an ordinary re-bootstrap, so a kick or two
        after the room comes back can snap confidence straight back to whatever it was before the
        gap, on whatever grid — right or an octave off — that was last playing. Measured live:
        after a real stop, the very next lock reported high confidence within a couple of seconds,
        and twice re-locked onto double the true tempo right after.

        This does not touch `pll.period`/`.phase` — the free-running grid stays as a reasonable
        starting guess for what's about to resume (per _BeatPLL's own docstring, it's built to
        persist gently rather than reset on every hit) — but it has to EARN its confidence back
        through fresh bpm_hist evidence instead of inheriting trust from before the gap, and the
        tap octave anchor is released exactly as it already is on the slower no_signal path (the
        operator's tap described the song that just ended)."""
        self.shared.locked = False
        self.shared.confidence = 0.0
        pll = self._pll
        if pll is not None:
            pll.bpm_hist.clear()
            pll.release_tap_octave(why)
        snare = self._snare
        if snare is not None:
            snare.reset()

    def _find_device(self):
        """Detect whether the USB audio dongle's OSS-compat /dev/dsp node is present (created by
        kmod-usb-audio + snd_pcm_oss once the dongle is plugged in)."""
        if ossaudiodev is None:
            return None
        device = self.device or AUDIO_DSP_DEVICE_KICK
        return device if os.path.exists(device) else None

    def _find_snare_device(self):
        """Detect the optional dedicated snare dongle. Absent -> callers fall back to deriving
        the snare signal from the kick device's own buffer, exactly as before this dongle
        existed."""
        if ossaudiodev is None:
            return None
        device = self.snare_device or AUDIO_DSP_DEVICE_SNARE
        return device if os.path.exists(device) else None

    def _run(self):
        while self._enabled:
            device = self._find_device()
            if not device:
                time.sleep(5)   # no dongle plugged in yet — keep polling, never crash the rig
                continue
            self._benign_reopen = False
            try:
                self._capture_loop(device)
            except Exception as e:
                _diag_record("AUDIO-ERR", f"capture loop error: {e!r}")
                self._benign_reopen = False   # a real crash always re-earns heard_sound_ever
            if self.shared.locked:
                self.shared.locked = False
                _diag_record("AUDIO-DROP", "capture stopped")
            self.shared.no_signal = False
            self.shared.audible = False
            # Deliberately NOT resetting self.silent_for to 0.0 here. It used to be, on EVERY
            # capture-loop restart including the routine "silent 60s+, reopening" self-heal —
            # which handed Auto Dim's _beat_pulse_loop a fake "sound just happened" reading
            # (silent_for==0.0, satisfying `sound = silent_for < AUDIO_DIM_SOUND_S`) every time
            # the device reopened, even in total silence. Live-confirmed 2026-08-24: this alone
            # explained a spurious dim-exit-resumed every ~60-90s, always right around a
            # "reopening" log line, always with the SCENE line's own level snapshot at noise
            # floor. A restart is not news about the room (same principle as heard_sound_ever
            # below and the quiet_since/loud_since hold already applied elsewhere) — silent_for
            # simply carries over whatever it already was; the capture loop's own first real
            # read will correct it either way within one chunk.
            # The routine "silent 60s+, reopening the device" self-heal already proves the room
            # was quiet — it is not news, and must not erase that evidence. Only a genuine error
            # or a real device loss (the "device closed/unplugged" break) should force re-earning
            # heard_sound_ever; wiping it on every benign reopen instead silently prevented Auto
            # Dim from ever arming during a long quiet spell (each ~60s reopen reset the clock
            # before the 1.4s entry debounce could ever complete), live-confirmed 2026-08-24.
            if not self._benign_reopen:
                self.heard_sound_ever = False
            self.shared.level = 0.0
            self.shared.confidence = 0.0
            if self._enabled:
                time.sleep(3)   # dongle may have been unplugged/replugged — keep retrying

    def _run_snare(self):
        """Sibling of _run() for the optional dedicated snare dongle. Idles harmlessly forever
        if none is ever plugged in — _capture_loop falls back to deriving the snare signal from
        the kick device's own buffer whenever _find_snare_device() comes back empty, exactly as
        it always did before this dongle existed."""
        while self._enabled:
            device = self._find_snare_device()
            if not device:
                time.sleep(5)
                continue
            try:
                self._snare_capture_loop(device)
            except Exception as e:
                _diag_record("AUDIO-ERR", f"snare capture loop error: {e!r}")
            if self._enabled:
                time.sleep(3)

    @staticmethod
    def _mixer_for_dsp(dsp_device):
        """OSS pairs /dev/dspN with /dev/mixerN (N omitted for card 0) — the two dongles need
        their OWN mixer node, or setting gain on one after opening the other just hits whichever
        card /dev/mixer happens to default to."""
        return dsp_device.replace("/dsp", "/mixer", 1) if dsp_device else "/dev/mixer"

    def _apply_mixer_gain(self, dsp_device=None):
        """Set the dongle's OSS MIC gain to AUDIO_MIC_GAIN and return what the mixer reports back,
        or None if this dongle has no MIC control. The read-back is the point: it's the difference
        between "we asked for gain 8" and "the hardware is actually at gain 8", which is one of the
        few things that can silently turn a working capture deaf. Also used by the self-heal path
        in _capture_loop/_snare_capture_loop after a long silence. `dsp_device` picks which
        dongle's mixer to touch — omit for the kick dongle (matches the historical default)."""
        try:
            mixer = ossaudiodev.openmixer(self._mixer_for_dsp(dsp_device))
            try:
                mixer.set(ossaudiodev.SOUND_MIXER_MIC, (AUDIO_MIC_GAIN, AUDIO_MIC_GAIN))
                return mixer.get(ossaudiodev.SOUND_MIXER_MIC)[0]
            finally:
                mixer.close()
        except OSError:
            return None   # some dongles have no MIC mixer control — capture still works either way

    def _mixer_gain_readback(self, dsp_device=None):
        """What the mixer currently reports for MIC gain, without changing it. For AUDIO-LEVEL."""
        try:
            mixer = ossaudiodev.openmixer(self._mixer_for_dsp(dsp_device))
            try:
                return mixer.get(ossaudiodev.SOUND_MIXER_MIC)[0]
            finally:
                mixer.close()
        except OSError:
            return None

    def _snare_capture_loop(self, device):
        """Sibling of _capture_loop for the optional dedicated snare dongle. Produces the exact
        same (bin_end_time, peak) pairs _capture_loop's inline snare proxy always has —
        identical audioop first-difference math, ~+6dB/octave high-pass at 8kHz — just reading
        a device of its own instead of borrowing the kick device's buffer. See _capture_loop for
        the rationale behind the backlog-drain/lag-learning and sample-counted, wall-clock-slewed
        timeline duplicated below: this is a second, independently-clocked USB dongle, so it
        needs its own instance of that machinery to keep its bin timestamps on the same real-time
        basis the kick loop's PLL grid uses. No kick filter/onset/PLL/tempo-estimator work
        happens here — that stays exactly where it was, on the kick dongle."""
        dsp = ossaudiodev.open(device, "r")
        self._snare_proc = dsp
        try:
            dsp.setfmt(ossaudiodev.AFMT_S16_LE)
            dsp.channels(1)
            capture_rate = float(dsp.speed(AUDIO_SAMPLE_RATE)) or float(AUDIO_SAMPLE_RATE)
            self._apply_mixer_gain(device)

            t0 = time.time()
            skew_lo = None
            skew_lo_wall = t0
            last_slew_wall = t0
            samples_seen = 0
            chunk_bytes = AUDIO_CAPTURE_CHUNK * 2
            chunk_s = AUDIO_CAPTURE_CHUNK / capture_rate
            drain_max_chunks = max(2, int(AUDIO_CAPTURE_DRAIN_MAX_S / chunk_s))
            learn_cap = max(2, int(AUDIO_CAPTURE_LEARN_MAX_S / chunk_s))
            lag_max_chunks = self._snare_lag_max_chunks
            learn_iters = 0 if lag_max_chunks else AUDIO_CAPTURE_LEARN_ITERS
            learn_bursts = []
            learn_burst = 1
            lag_dropped_s = 0.0
            lag_events = 0
            lag_logged_t = 0.0
            carry = array.array("h")
            snare_last = b"\x00\x00"
            # Same target ~64Hz bin rate as _capture_loop's snare_per_bin*decim, computed
            # directly since this loop has no decimated `rate` of its own to derive it from.
            snare_raw_per_bin = max(1, int(round(capture_rate / AUDIO_ODF_RATE)))
            loud_ema = 0.0
            silence_started = None
            healed_gain = healed_reopen = False
            settle_until = t0 + AUDIO_REOPEN_SETTLE_S   # see AUDIO_REOPEN_SETTLE_S / _capture_loop

            while self._enabled:
                ready, _, _ = select.select([dsp], [], [], 0.5)
                if not ready:
                    continue
                raw = dsp.read(chunk_bytes)
                if not raw:
                    break   # device closed/unplugged

                pending = [raw]
                while len(pending) < drain_max_chunks:
                    more, _, _ = select.select([dsp], [], [], 0.0)
                    if not more:
                        break
                    nxt = dsp.read(chunk_bytes)
                    if not nxt:
                        break
                    pending.append(nxt)
                if learn_iters > 0:
                    learn_bursts.append(min(len(pending), learn_cap))
                    learn_iters -= 1
                    if learn_iters == 0:
                        learn_bursts.sort()
                        learn_burst = learn_bursts[len(learn_bursts) // 5]
                        lag_max_chunks = max(int(AUDIO_CAPTURE_LAG_S / chunk_s), 6 * learn_burst)
                        self._snare_lag_max_chunks = lag_max_chunks
                        _diag_record("AUDIO-LAG-SNARE",
                                     f"granule {learn_burst * chunk_s:.3f}s "
                                     f"({learn_burst} chunks, p20 of {len(learn_bursts)}); "
                                     f"dropping past {lag_max_chunks * chunk_s:.2f}s")
                elif len(pending) > lag_max_chunks:
                    gone_frames = sum(len(g) for g in pending[:-lag_max_chunks]) // 2
                    pending = pending[-lag_max_chunks:]
                    samples_seen += gone_frames
                    carry = array.array("h")
                    snare_last = b"\x00\x00"
                    lag_dropped_s += gone_frames / capture_rate
                    lag_events += 1
                    if time.time() - lag_logged_t > AUDIO_CAPTURE_LAG_LOG_S:
                        lag_logged_t = time.time()
                        _diag_record("AUDIO-LAG-SNARE",
                                     f"behind the room, dropped {gone_frames / capture_rate:.2f}s "
                                     f"({lag_dropped_s:.1f}s total over {lag_events} events)")
                raw = b"".join(pending) if len(pending) > 1 else pending[0]

                raw_buf = carry
                raw_buf.frombytes(raw[: len(raw) - (len(raw) % 2)])
                carry = array.array("h")   # no decimation here, so nothing is ever left over
                if not raw_buf:
                    continue

                # Snare-only gain trim (see AUDIO_SNARE_GAIN_TRIM) — applied here, before peak,
                # silence-gate, and onset/crack detection all derive from raw_buf below, so every
                # downstream consumer sees the same uniformly-quieter signal a real gain change
                # would produce. audioop.mul is the existing cheap-bulk-sample-math idiom already
                # used for the snare crack proxy just below — no per-sample Python loop.
                if AUDIO_SNARE_GAIN_TRIM != 1.0:
                    trimmed = array.array("h")
                    trimmed.frombytes(audioop.mul(raw_buf.tobytes(), 2, AUDIO_SNARE_GAIN_TRIM))
                    raw_buf = trimmed

                wall = time.time()
                skew = wall - (t0 + (samples_seen + len(raw_buf)) / capture_rate)
                if skew_lo is None:
                    skew_lo = skew
                else:
                    skew_lo = min(skew, skew_lo + AUDIO_CLOCK_LEAK * max(0.0, wall - skew_lo_wall))
                skew_lo_wall = wall
                if abs(skew_lo) > AUDIO_CLOCK_RESYNC_S:
                    t0 += skew_lo
                    skew_lo = 0.0
                    last_slew_wall = wall
                else:
                    adj = skew_lo * min(1.0, AUDIO_CLOCK_SLEW * max(0.0, wall - last_slew_wall))
                    t0 += adj
                    skew_lo -= adj
                last_slew_wall = wall

                peak = max(max(raw_buf), -min(raw_buf))
                # Don't publish a fresh (re)open's own settle-window transient (see
                # AUDIO_REOPEN_SETTLE_S) — the kick loop's combined silence check
                # (using_ext_snare branch) would otherwise treat it as a real snare hit.
                if wall >= settle_until:
                    self._snare_level_raw = peak   # published for _capture_loop's silence gate
                    self._snare_level_t = wall
                loud_ema = max(float(peak),
                               loud_ema * (1.0 - (len(raw_buf) / capture_rate) / AUDIO_LOUD_DECAY_S))
                gate = max(AUDIO_SOUND_FLOOR, loud_ema * AUDIO_SILENCE_REL)
                if peak > gate:
                    silence_started = None
                    healed_gain = healed_reopen = False
                elif silence_started is None:
                    silence_started = wall

                # Identical first-difference "snare crack" proxy to _capture_loop's — see that
                # method for the accuracy rationale (peak vs rms, the 8kHz high-pass argument).
                if AUDIO_SNARE_ENABLED:
                    rb = raw_buf.tobytes()
                    dbytes = audioop.add(rb, audioop.mul(snare_last + rb[:-2], 2, -1.0), 2)
                    snare_last = rb[-2:] if rb else snare_last
                    step = snare_raw_per_bin * 2
                    for bi0 in range(0, len(dbytes) - step + 1, step):
                        t_bin = t0 + (samples_seen + bi0 // 2 + snare_raw_per_bin) / capture_rate
                        self._snare_bins_ext.append(
                            (t_bin, float(audioop.max(dbytes[bi0:bi0 + step], 2))))
                    cutoff = t0 + samples_seen / capture_rate - AUDIO_SNARE_HOLD_S
                    while self._snare_bins_ext and self._snare_bins_ext[0][0] < cutoff:
                        self._snare_bins_ext.popleft()

                samples_seen += len(raw_buf)

                if silence_started is not None:
                    quiet_for = wall - silence_started
                    if not healed_gain and quiet_for > AUDIO_SIGNAL_RECHECK_S:
                        healed_gain = True
                        _diag_record("AUDIO-HEAL-SNARE",
                                     f"silent {quiet_for:.0f}s, re-applying mixer gain -> "
                                     f"{self._apply_mixer_gain(device)}")
                    elif not healed_reopen and quiet_for > 2 * AUDIO_SIGNAL_RECHECK_S:
                        healed_reopen = True
                        _diag_record("AUDIO-HEAL-SNARE",
                                     f"silent {quiet_for:.0f}s, reopening {device}")
                        break   # _run_snare reopens the device on the next pass
        finally:
            self._snare_proc = None
            try:
                dsp.close()
            except OSError:
                pass

    def _capture_loop(self, device):
        dsp = ossaudiodev.open(device, "r")
        self._proc = dsp
        try:
            dsp.setfmt(ossaudiodev.AFMT_S16_LE)
            dsp.channels(1)
            # The rate the driver actually GRANTED, not the one we asked for. Feeding a wrong rate
            # into the filters/clock scales every derived tempo and timeout by the same factor —
            # the return value used to be discarded, which made a silent rate substitution
            # indistinguishable from a working capture.
            capture_rate = float(dsp.speed(AUDIO_SAMPLE_RATE)) or float(AUDIO_SAMPLE_RATE)
            # Decimate before any of the DSP runs. The router's CPU cannot run this loop's
            # per-sample filter/onset chain at the capture rate — measured live, it managed
            # 0.23x real time, i.e. it was deriving the tempo from under a quarter of the audio
            # and every seconds-scale timeout below stretched by ~4x (the "4s lock-drop takes 20s"
            # report). Block-averaging N raw samples into one is both an anti-alias filter and an
            # N-fold cost cut, and costs nothing musically: the kick band is under 150Hz, so
            # AUDIO_DECIMATED_RATE has an order of magnitude of headroom over it. The high band
            # drops from hi-hats to snare/clap territory, which only feeds _QuantumEstimator's
            # octave cross-check — a fair trade for a detector that actually hears every beat.
            decim = max(1, int(round(capture_rate / AUDIO_DECIMATED_RATE)))
            rate = capture_rate / decim
            if abs(capture_rate - AUDIO_SAMPLE_RATE) > 1:
                _diag_record("AUDIO-RATE",
                             f"asked {AUDIO_SAMPLE_RATE}Hz, granted {capture_rate:.0f}Hz")
            self._apply_mixer_gain()

            kick_filt = _BandFilter(rate, "lp")
            high_filt = _BandFilter(rate, "hp")
            kick_onset = _OnsetDetector(rate, AUDIO_KICK_REFRACTORY_S)
            high_onset = _OnsetDetector(rate, AUDIO_HIGH_REFRACTORY_S)
            quantum_est = _QuantumEstimator()
            tempo_est = _TempoEstimator(rate)
            pll = _BeatPLL()
            self._pll = pll

            # Per-sample hot-path state, hoisted out of the kick_filt/kick_onset/tempo_est
            # objects into plain locals. Measured on the router: the per-sample loop (kick
            # filter + onset + tempo feed, AUDIO_HIGH_BAND is off so no high-band cost) was
            # costing ~400-700us of WALL TIME per decimated sample under sustained playback —
            # object/method dispatch overhead on this MIPS core, not the arithmetic itself,
            # which is a handful of multiply-adds. Same math, no object calls in the hot loop.
            # kick_filt is two cascaded one-pole LP stages at the same cutoff (see _BandFilter),
            # so one alpha covers both.
            kf_alpha = kick_filt.stages[0].alpha
            kf_y1 = kf_y2 = 0.0
            ko_fast_alpha = kick_onset.fast_alpha
            ko_refractory = kick_onset.refractory_s
            ko_fast = 0.0
            ko_armed = True
            ko_last_onset_t = -1e9
            ts_stride = tempo_est.stride
            ts_per_bin = tempo_est.per_bin
            ts_buf = tempo_est.buf
            ts_i = ts_k = 0
            ts_acc = ts_prev = 0.0
            ts_snare_prev = 0.0   # last raw snare_bins peek, so the merge compares a delta to a
                                  # delta (td is bin-over-bin, not a raw magnitude) — see the
                                  # instrumented finding in tempo_fix_plan.md before "fixing" this
            ts_bin_dt = 1.0 / tempo_est.odf_rate
            ts_norm_alpha = ts_bin_dt / (AUDIO_SNARE_NORM_SLOW_S + ts_bin_dt)
            kick_flux_slow = 0.0
            snare_flux_slow = 0.0
            t0 = time.time()
            t_start = t0          # fixed; t0 itself gets slewed below, so it can't measure elapsed
            skew_lo = None        # leaky-min envelope of the clock skew — see the slew block below
            skew_lo_wall = t0
            last_slew_wall = t0
            samples_seen = 0
            last_confirmed = t0
            # Carries self.silent_for (now held across a restart by _run, not reset to 0.0)
            # forward instead of restarting the count at t0. Without this, EVERY capture-loop
            # entry — including the routine self-heal reopen — recomputed silent_for as
            # (~0 + this chunk's duration) the instant it processed its first chunk, silently
            # undoing _run's own fix the moment real capture resumed: live-confirmed 2026-08-24,
            # a spurious dim-exit-resumed still landed a few seconds after every reopen even
            # after that fix, always at noise-floor level. On a genuine first boot self.silent_for
            # is 0.0 (its __init__ default), so this is a no-op there.
            last_sound_t = t0 - self.shared.silent_for
            settle_until = t0 + AUDIO_REOPEN_SETTLE_S   # see AUDIO_REOPEN_SETTLE_S
            trace_had_hit = self.shared.silent_for < AUDIO_DIM_QUIET_S   # edge-tracking, see below
            trace_quiet_logged = self.shared.silent_for >= AUDIO_DIM_QUIET_S
            last_quantum_apply = 0.0
            last_tempo_est = 0.0
            last_clock_log = t0
            last_level_log = t0
            # Rolling "how loud has the music been" envelope, in raw sample units. Jumps straight to
            # any new peak and decays with AUDIO_LOUD_DECAY_S; the relative half of the level gate
            # is measured against it. Starts at 0 so the gate is purely absolute until the mic has
            # actually heard something.
            loud_ema = 0.0
            # AUDIO-LEVEL accumulators, reset each log window.
            lvl_peak = lvl_sum = lvl_sumsq = 0.0
            lvl_chunks = lvl_above = lvl_clipped = 0
            # Bounded self-heal for a capture that has gone deaf (see AUDIO_SIGNAL_RECHECK_S): each
            # step fires at most once per silence, and both are logged so the log says which worked.
            healed_gain = healed_reopen = False
            silence_started = None
            cpu0 = time.process_time()
            # Per-window clock health. The cumulative realtime figure below averages away exactly
            # the thing that hurts: a BURST of dropped samples splices the stream, and because
            # onset times are sample-counted (t = t0 + samples_seen/rate) that splice is a phase
            # jump in the beat grid, not just a lost beat. Cumulative 0.94x can't tell a steady
            # 6% shortfall (harmless — the slew turns it into a smooth rate correction) from
            # 6% arriving as one gap a minute (ruinous). These three say which.
            clock_samples0 = 0
            clock_skew_max = 0.0
            clock_resyncs = 0
            # Wall time actually spent doing DSP work (per-sample chain + the periodic
            # autocorrelation) this AUDIO-CLOCK window, vs. process-wide cpu% which can't
            # separate "this thread is genuinely busy" from "this thread isn't scheduled" —
            # the router's Python has no thread_time() to do that split directly (see the
            # AUDIO-CLOCK cpu% comment below).
            capture_busy_accum = 0.0
            chunk_bytes = AUDIO_CAPTURE_CHUNK * 2
            # Backlog thresholds in CHUNKS, derived from the rate the driver actually granted and
            # the chunk size actually read — never from the nominal constants, which is the same
            # discipline the snare bin rate needs and for the same reason.
            chunk_s = AUDIO_CAPTURE_CHUNK / capture_rate
            drain_max_chunks = max(2, int(AUDIO_CAPTURE_DRAIN_MAX_S / chunk_s))
            # The device delivers in fragments, not in the chunk size we ask for, and the fragment
            # cannot be queried on this driver — so watch how much actually turns up at once and
            # only call something a backlog when it exceeds twice that. Until the granule is
            # learned, `lag_max_chunks` is None and NOTHING is dropped: an unmeasured threshold
            # dropping real audio is worse than a few seconds of lag at startup.
            # Learned ONCE per process, not per _capture_loop call. The device reopens after 60s
            # of declared silence (AUDIO-HEAL), which re-enters this function — and re-learning
            # each time meant the counter reset every ~60s while the loop needed longer than that
            # to finish, so on an idle rig the granule was never learned at all and nothing was
            # ever dropped. The fragment is a property of the dongle and the driver; it does not
            # change when the file descriptor does.
            learn_cap = max(2, int(AUDIO_CAPTURE_LEARN_MAX_S / chunk_s))
            lag_max_chunks = self._lag_max_chunks
            # self._learn_bursts (not a fresh list) so a reopen mid-measurement resumes instead
            # of restarting — see its declaration in __init__ for why this matters under load.
            learn_bursts = self._learn_bursts
            learn_iters = 0 if lag_max_chunks else max(0, AUDIO_CAPTURE_LEARN_ITERS - len(learn_bursts))
            learn_burst = 1
            lag_dropped_s = 0.0
            lag_events = 0
            lag_logged_t = 0.0
            carry = array.array("h")   # raw samples left over from the last chunk's decimation
            # Snare signal (see _SnarePattern). `snare_bins` holds (bin_end_time, value) at the
            # raw rate / snare_raw_per_bin; `snare_last` is the LAST raw sample of the previous
            # chunk, so the first difference is continuous across the chunk boundary rather than
            # inventing a step there.
            snare = _SnarePattern()
            self._snare = snare
            # A dedicated snare dongle (see _snare_capture_loop) feeds snare_bins itself, on its
            # own clock — this loop then only CONSUMES it, exactly like it always consumed its
            # own locally-computed deque. Absent one, fall back to the historical single-buffer
            # behavior unchanged.
            using_ext_snare = self._find_snare_device() is not None
            snare_bins = self._snare_bins_ext if using_ext_snare else deque()
            snare_last = b"\x00\x00"
            # Derived from the integer divisor actually used, never from the nominal constant:
            # 1000/64 rounds to 16, so the real bin rate is 62.5 Hz. Indexing beats at 64 walks
            # the measurement window clean off the hit within ~15 beats, and that single mistake
            # produced four wrong conclusions before it was found.
            snare_per_bin = max(1, int(round(rate / AUDIO_ODF_RATE)))
            snare_raw_per_bin = snare_per_bin * decim
            snare_next_beat = None     # next grid time a snare strength is due at
            snare_beat_i = 0           # our own beat counter — see _SnarePattern.rotate
            snare_grid = None          # (phase, period) the counter was built against
            # snare_last_period/snare_was_unlocked: SURVIVE an unlock (unlike snare_grid, which
            # gets wiped below the instant pll.locked goes False) — see the reset-vs-rotate
            # decision where the grid is re-established, and its comment for why this needs to
            # be a genuine lock-state discontinuity, not just "the period changed".
            snare_last_period = None
            snare_was_unlocked = False
            # Snare-onset beat-confirmation state (see AUDIO_SNARE_ONSET_ABS_THRESH above) — same
            # edge-triggered/hysteresis shape as kick's ko_armed/ko_fast, just over the already-
            # computed per-bin snare value (~16ms cadence) instead of a per-sample envelope.
            so_armed = True
            so_last_onset_t = -1e9
            so_last_seen_t = -1e9      # cursor: bins newer than this haven't been checked yet
            while self._enabled:
                # Poll with a timeout instead of a bare blocking read, so this loop notices
                # _enabled going False (set by stop()) within half a second even during genuine
                # silence, rather than sitting in read() until the next sample arrives.
                ready, _, _ = select.select([dsp], [], [], 0.5)
                if not ready:
                    continue
                raw = dsp.read(chunk_bytes)
                if not raw:
                    break   # device closed/unplugged

                # ---- catch up with the room -------------------------------------------------
                # /dev/dsp buffers whatever this loop was too slow to collect, and until this
                # existed NOTHING ever emptied it. The clock correction below moves t0 to match
                # the sample count, which RELABELS a backlog as "now" rather than discarding it,
                # and the only true flush is the device reopen after 60s of declared silence — so
                # at a gig the lag accumulated while music played and never cleared between songs.
                # Measured with rig_lag_probe.py (steady noise, half-plateau crossing): 1.5s behind
                # after a 5s burst, 7.4s after 14s, 7.9s after 40s. It scales with playback
                # duration, which no threshold or hold constant in the detector can produce.
                #
                # A chunk ALREADY waiting when we finish the previous one is a chunk we are late
                # for. Collect every one of them. While the total is inside AUDIO_CAPTURE_LAG_S it
                # is simply appended, which is lossless and splice-free — the samples are
                # contiguous, so one long read is exactly equivalent to several short ones — and
                # costs only the DSP work we already owed. That covers ordinary jitter (a scene
                # change, a Govee flush) without dropping a sample.
                #
                # Past that we are not going to catch up by working harder, because working is
                # what put us behind. The OLDEST audio goes, `samples_seen` advances by what went
                # so the clock stays honest, and `carry`/`snare_last` are cleared: both exist to
                # make the stream continuous across a chunk boundary, and after a drop there is a
                # real discontinuity there. Keeping them would splice stale samples onto fresh
                # ones and hand the snare's first-difference a step edge that never happened.
                pending = [raw]
                while len(pending) < drain_max_chunks:
                    more, _, _ = select.select([dsp], [], [], 0.0)
                    if not more:
                        break
                    nxt = dsp.read(chunk_bytes)
                    if not nxt:
                        break
                    pending.append(nxt)
                if learn_iters > 0:
                    # Learning: measure, never drop. One fragment arriving intact is the common
                    # case and must not be mistaken for lateness.
                    #
                    # A LOW PERCENTILE, not the max and not the median. What we want is the
                    # device's delivery granule, and the only thing that separates it from
                    # backlog is that backlog is never NEGATIVE: bursts are one fragment when the
                    # loop is keeping up and two or more when it is not, so the small end of the
                    # distribution is the hardware and the large end is load. Measured directly
                    # on this dongle with nothing else running (no filter, no onset detector, no
                    # lighting engine, so a burst can only be the device): 16 chunks = 0.512s,
                    # 97% of bursts, every 513ms.
                    #
                    # The max taught 0.99s against a true 0.51s — the startup backlog. The median
                    # taught 0.51s at idle but 0.99s again when it re-learned after a device
                    # reopen while the rig was under polling load. The 20th percentile is below
                    # anything load can add and still well above noise.
                    learn_bursts.append(min(len(pending), learn_cap))
                    learn_iters -= 1
                    if learn_iters == 0:
                        learn_bursts.sort()
                        learn_burst = learn_bursts[len(learn_bursts) // 5]
                        # SIX granules. 2x was chosen when it "shed nothing measurable", but
                        # measured again 2026-08-20 under an ordinary disco at 40fps the backlog
                        # sat pinned AT the 2-granule ceiling and shed ~0.5s of audio per 75s —
                        # every shed being beats the detector never hears. Since onset times are
                        # sample-counted and the clock now slews on the skew's lower envelope,
                        # a deep backlog costs only correction latency (the PLL learns about a
                        # beat a few seconds late), not timestamp accuracy — so continuous audio
                        # wins: live drumming with the lights + UI busy (2026-08-20) still shed
                        # ~1s/min at a 4-granule ceiling, with scheduling gaps of 2-3s.
                        # and the ceiling moves out to where only a real stall can hit it.
                        lag_max_chunks = max(int(AUDIO_CAPTURE_LAG_S / chunk_s),
                                             6 * learn_burst)
                        self._lag_max_chunks = lag_max_chunks
                        _diag_record("AUDIO-LAG",
                                     f"granule {learn_burst * chunk_s:.3f}s "
                                     f"({learn_burst} chunks, p20 of {len(learn_bursts)}); "
                                     f"dropping past {lag_max_chunks * chunk_s:.2f}s")
                elif len(pending) > lag_max_chunks:
                    gone_frames = sum(len(g) for g in pending[:-lag_max_chunks]) // 2
                    pending = pending[-lag_max_chunks:]
                    samples_seen += gone_frames // decim
                    carry = array.array("h")
                    snare_last = b"\x00\x00"
                    # The discarded audio may well have held a hit that would have refreshed
                    # last_sound_t -- silent_for = t_now - last_sound_t, and t_now keeps advancing
                    # with the wall clock regardless of what got dropped, so leaving last_sound_t
                    # alone here quietly counts every shed second as evidence the room went quiet.
                    # It didn't; the detector just never saw it. Same "detector knows nothing"
                    # principle Auto Dim already applies to a capture restart (see _beat_pulse_loop)
                    # -- advance last_sound_t by exactly what was dropped so silent_for HOLDS at
                    # whatever it already was across the gap, instead of growing through it.
                    last_sound_t += gone_frames / capture_rate
                    lag_dropped_s += gone_frames / capture_rate
                    lag_events += 1
                    if time.time() - lag_logged_t > AUDIO_CAPTURE_LAG_LOG_S:
                        lag_logged_t = time.time()
                        _diag_record("AUDIO-LAG",
                                     f"behind the room, dropped {gone_frames / capture_rate:.2f}s "
                                     f"({lag_dropped_s:.1f}s total over {lag_events} events)")
                self.shared.backlog_s = len(pending) * chunk_s  # /state: how far behind this read found us
                self.shared.shed_s = lag_dropped_s              # /state: total audio dropped to catch up

                # Warm-up episode tracker. "Behind" is set at HALF the shed ceiling
                # (lag_max_chunks) so an episode starts before anything is actually being
                # dropped yet — a future throttle (Phase 2) can react to "getting behind"
                # without waiting for the first real shed. Ending an episode needs a
                # SUSTAINED good read (AUDIO_WARMUP_CLEAR_S), not one lucky chunk, same
                # debounce discipline as everything else silence-adjacent in this file.
                now_wu = time.time()
                behind_now = (bool(lag_max_chunks)
                              and self.shared.backlog_s > chunk_s * max(1, lag_max_chunks // 2))
                if behind_now:
                    if not self.shared.warmup_active:
                        self.shared.warmup_active = True
                        self.warmup_started_at = now_wu
                        self._warmup_shed_at_start = self.shared.shed_s
                        self.shared.warmup_flaps = 0
                    self._warmup_last_behind_wall = now_wu
                elif (self.shared.warmup_active
                        and now_wu - self._warmup_last_behind_wall > AUDIO_WARMUP_CLEAR_S):
                    dur = now_wu - self.warmup_started_at
                    shed_amt = self.shared.shed_s - self._warmup_shed_at_start
                    self.shared.last_warmup_s = dur
                    self.shared.shed_rate_sps = shed_amt / dur if dur > 0 else 0.0
                    _diag_record("AUDIO-WARMUP",
                                 f"{dur:.1f}s, shed {shed_amt:.2f}s "
                                 f"({self.shared.shed_rate_sps:.3f}s/s), {self.shared.warmup_flaps} "
                                 f"Auto Dim flap(s)")
                    self.shared.warmup_active = False
                    self.warmup_started_at = None

                raw = b"".join(pending) if len(pending) > 1 else pending[0]
                # -----------------------------------------------------------------------------

                raw_buf = carry
                raw_buf.frombytes(raw[: len(raw) - (len(raw) % 2)])
                # Block-average down to `rate`. The slicing sum runs in C, so the raw-rate cost is
                # one C-level pass instead of a Python-level iteration; only the decimated stream
                # goes through the (expensive) per-sample filter/onset chain below. Whatever
                # doesn't fill a whole block carries into the next chunk, so no sample is dropped
                # or double-counted across the boundary.
                usable = (len(raw_buf) // decim) * decim
                if decim == 1:
                    buf, carry = raw_buf, array.array("h")
                else:
                    buf = array.array("h", (sum(raw_buf[i:i + decim]) // decim
                                            for i in range(0, usable, decim)))
                    carry = raw_buf[usable:]
                if not buf:
                    continue

                # High-frequency summary of the band the decimation throws away, computed only
                # with audioop so nothing here is a per-sample Python cost: first difference of
                # the RAW samples (a +6dB/octave high-pass at 8kHz, which is what separates a
                # snare's crack from a kick), then one PEAK per bin. Measured on the router at
                # +10.1 ms per second of audio.
                #
                # Peak rather than rms: same cost, same signal, and it is the difference between
                # clearing the target on the full mix and missing it. Scored against the
                # reference labeller, rms gives 92/100/92% on pattern and 92/85/71% on landing
                # the flash on accented snares — that 71% is under the 75% bar. The peak gives
                # 94/92/96% and 92/88/77%. A snare is a transient; its peak says more about it
                # than its energy over 16ms does, and in a mix the energy is what the other
                # instruments contribute to.
                if AUDIO_SNARE_ENABLED and not using_ext_snare:
                    rb = raw_buf.tobytes()
                    dbytes = audioop.add(rb, audioop.mul(snare_last + rb[:-2], 2, -1.0), 2)
                    snare_last = rb[-2:] if rb else snare_last
                    step = snare_raw_per_bin * 2
                    for bi0 in range(0, len(dbytes) - step + 1, step):
                        t_bin = t0 + (samples_seen
                                      + (bi0 // 2 + snare_raw_per_bin) / decim) / rate
                        snare_bins.append(
                            (t_bin, float(audioop.max(dbytes[bi0:bi0 + step], 2))))
                    cutoff = t0 + samples_seen / rate - AUDIO_SNARE_HOLD_S
                    while snare_bins and snare_bins[0][0] < cutoff:
                        snare_bins.popleft()

                # Snare-hit beat confirmation (see AUDIO_SNARE_ONSET_ABS_THRESH above) — runs for
                # BOTH sources: by this point in the chunk, snare_bins already holds every bin
                # newly arrived this chunk, whether appended locally just above (mono) or by
                # _snare_capture_loop's own thread (using_ext_snare — self._snare_bins_ext is
                # shared within this one process, same as the existing read of it above). Walk
                # only the bins newer than the cursor so a hit is never double-counted across
                # chunks.
                if AUDIO_SNARE_ENABLED:
                    so_env_peak = 0.0
                    # list(...) first: when using_ext_snare, the snare dongle's own thread is
                    # concurrently appending/popleft-ing this same deque (see the other snare_bins
                    # read further below for the same reasoning) -- iterating it directly raises
                    # RuntimeError('deque mutated during iteration') under exactly that race. This
                    # site was missing the guard the other one already has; found live 2026-08-31
                    # (AUDIO-ERR, caught by _run's outer try/except and self-recovered, ~3s hiccup)
                    # after a capture-rate change shifted chunk timing enough to hit the window.
                    for tb, v in list(snare_bins):
                        if tb <= so_last_seen_t:
                            continue
                        if v > so_env_peak:
                            so_env_peak = v
                        onset = False
                        if not so_armed:
                            if v < AUDIO_SNARE_ONSET_ABS_THRESH_LOW:
                                so_armed = True
                        elif (v > AUDIO_SNARE_ONSET_ABS_THRESH
                              and tb - so_last_onset_t >= AUDIO_SNARE_ONSET_REFRACTORY_S):
                            so_last_onset_t = tb
                            so_armed = False
                            onset = True
                        if onset:
                            confirmed = pll.update_kick(tb, source="snare")
                            self.shared.confidence = pll.confidence
                            if confirmed:
                                last_confirmed = tb
                                self.shared.pll_bpm = pll.bpm
                                self.shared.confirm_count += 1
                                if not self.shared.locked:
                                    self.shared.locked = True
                                    _diag_record("AUDIO-LOCK", f"bpm={pll.bpm:.1f}")
                        so_last_seen_t = tb
                    self.shared.snare_onset_env = so_env_peak

                # Sample-counted time, slewed onto the wall clock. A pure sample counter (what
                # this used to be) silently runs SLOW whenever the driver drops samples we never
                # got, or the granted rate isn't the requested one — and every wall-clock-intended
                # constant below (LOCK_DROP_S, NO_SIGNAL_S) then stretches by that same factor.
                # That's the "4s lock-drop takes 20s" bug. Slewing keeps the clock strictly
                # monotonic (so onset refractory/PLL phase math stays sane) while pinning its
                # long-run RATE to real time; a skew too big to slew away is a genuine gap in the
                # audio, so it's jumped rather than smeared over the next minute.
                wall = time.time()
                # Measured at the END of the just-read burst, not the start: samples_seen hasn't
                # counted this buf yet, so the old form read (true offset + the whole burst's
                # duration) — and the device delivers in 0.5s fragments, so even a promptly
                # serviced read measured +0.5s and the slew equilibrated the clock a full
                # fragment late (worse under load, where a drained backlog is multiple seconds
                # of burst). Anchored at the end of the burst, a prompt read measures only the
                # fragment-complete -> processed delay: milliseconds, at any backlog depth.
                skew = wall - (t0 + (samples_seen + len(buf)) / rate)
                # Correct toward the LOWER ENVELOPE of the skew, not the instantaneous value.
                # The instantaneous skew is (true clock offset) + (capture-servicing backlog),
                # and the backlog term is strictly one-sided: a starved reader only ever makes
                # skew MORE positive, by 0.3-1s whenever the render/HTTP threads hold the GIL
                # (measured live 2026-08-20: skew p50 +0.39s under an ordinary disco at 40fps,
                # ~0.00s with the stage idle — and every excursion past 1s was a resync, i.e. a
                # full-second jump in every subsequent onset timestamp and therefore in the beat
                # grid the lights fire on). Onsets are sample-counted, so backlog does NOT make
                # their timestamps wrong — only this slew ever let it corrupt t0. The leaky min
                # rides the bottom of the skew (true offset, visible every time the reader gets
                # one prompt wakeup) and creeps up at AUDIO_CLOCK_LEAK so a genuine rate
                # shortfall — the thing the slew exists for — is still followed and absorbed.
                if skew_lo is None:
                    skew_lo = skew
                else:
                    skew_lo = min(skew, skew_lo + AUDIO_CLOCK_LEAK * max(0.0, wall - skew_lo_wall))
                skew_lo_wall = wall
                if abs(skew_lo) > AUDIO_CLOCK_RESYNC_S:
                    t0 += skew_lo
                    skew_lo = 0.0
                    last_slew_wall = wall
                    clock_resyncs += 1
                else:
                    adj = skew_lo * min(1.0, AUDIO_CLOCK_SLEW * max(0.0, wall - last_slew_wall))
                    t0 += adj
                    skew_lo -= adj
                last_slew_wall = wall
                clock_skew_max = max(clock_skew_max, abs(skew))
                self.shared.clock_skew = skew          # published raw for /state (realtime probe)
                self.shared.clock_skew_lo = skew_lo    # the envelope actually driving the clock

                # "Do I hear anything at all" is a raw-level question, answered once per 32ms
                # chunk — NOT the kick detector's job. Driving no_signal off kick onsets (as this
                # used to) left the toggle red through any intro without strong sub-150Hz content,
                # however loud the room was.
                #
                # The gate is absolute OR relative, whichever is higher. AUDIO_SOUND_FLOOR alone
                # answers "is the mic alive"; it cannot answer "did the music stop", because at gig
                # volume the room's own noise floor sits far above it and the gate never closes.
                # AUDIO_SILENCE_REL measures against how loud things have actually BEEN, so the
                # timing of a stop is right at any absolute level — which is what matters, since
                # studio and live volumes differ by more than any fixed floor could span.
                chunk_dt = len(buf) / rate
                peak = max(max(buf), -min(buf)) if buf else 0
                self.shared.kick_level_raw = peak   # this device's own peak, for the level meter —
                                                     # published before the cross-channel max below
                # A dedicated snare dongle hears a different part of the kit (see _capture_loop's
                # using_ext_snare setup below) — a real kit can be loud on one dongle and near-
                # floor on the other from one beat to the next (toms, rims, hats panned toward
                # whichever mic), so "is anything happening" has to listen to both, not just the
                # kick device. AUDIO_SNARE_LEVEL_STALE_S guards against a wedged/dead snare thread
                # silently keeping this gate open forever on a stale peak.
                snare_fresh = (using_ext_snare
                               and wall - self._snare_level_t < AUDIO_SNARE_LEVEL_STALE_S)
                self.shared.snare_level_raw = self._snare_level_raw if snare_fresh else 0.0
                if snare_fresh:
                    peak = max(peak, self._snare_level_raw)
                loud_ema = max(float(peak), loud_ema * (1.0 - chunk_dt / AUDIO_LOUD_DECAY_S))
                gate = max(AUDIO_SOUND_FLOOR, loud_ema * AUDIO_SILENCE_REL)
                self.shared.level = peak / 32767.0
                self.shared.level_raw = peak   # raw int16 peak, same units as AUDIO_SOUND_FLOOR
                self.shared.gate = gate        # current effective silence threshold, same units
                lvl_chunks += 1
                lvl_peak = max(lvl_peak, float(peak))
                lvl_sum += peak
                lvl_sumsq += float(peak) * peak
                if peak > 32000:
                    lvl_clipped += 1
                # last_sound_t has to be stamped at WHERE in this (possibly backlogged) buffer the
                # gate was last crossed, not simply "now" whenever ANY sample anywhere in buf was
                # loud: under backlog, buf can hold seconds of already-played audio, so a batch that
                # starts loud and ends quiet was stamping "sound right now" for as long as that old
                # audio sat in the queue — measured live, this cost Auto Dim's silence side several
                # extra seconds after the room actually went quiet. Scanning in small windows and
                # keeping the LAST one over gate still catches a transient anywhere in a big batch
                # (unlike checking only the newest slice, which can miss a hit that lands in a
                # quiet gap between two reads) while stamping the recency accurately either way.
                win = max(1, int(0.02 * rate))
                last_hit_end = None
                for wi in range(0, len(buf), win):
                    seg = buf[wi:wi + win]
                    if max(seg) > gate or -min(seg) > gate:
                        last_hit_end = wi + len(seg)
                # The scan above only ever looks at buf — this device's OWN raw samples — so a
                # hit that registered mainly on the snare dongle (folded into `peak`/self.level_raw
                # above via the max() at the top of this block, which is what the operator actually
                # SEES) never reset last_sound_t: the number shown could be well above gate while
                # this device's own buffer stayed quiet, and Auto Dim would just never un-dim.
                # Live-reported 2026-08-24: "I still see higher number and no un-dim." We don't
                # know exactly when inside the last second the snare fired (only that it was
                # recent enough to pass AUDIO_SNARE_LEVEL_STALE_S), so treat it as "just now" —
                # the end of this batch — same coarseness that timestamp already carries.
                if (using_ext_snare and wall - self._snare_level_t < AUDIO_SNARE_LEVEL_STALE_S
                        and self._snare_level_raw > gate):
                    last_hit_end = len(buf)
                # A freshly (re)opened device can produce one false-loud read before its buffer
                # actually settles (device init garbage, or the mixer-gain-reapply pop that
                # accompanies a self-heal reopen) — see AUDIO_REOPEN_SETTLE_S. Never let that
                # count as "sound": self.level_raw/gate above still update normally so the UI
                # shows whatever the mic actually read, but last_sound_t/heard_sound_ever/
                # no_signal below must not react to it.
                if wall < settle_until:
                    last_hit_end = None
                if last_hit_end is not None:
                    lvl_above += 1
                    last_sound_t = t0 + (samples_seen + last_hit_end) / rate
                    self.heard_sound_ever = True
                    if self.shared.no_signal:
                        self.shared.no_signal = False
                # Auto Dim's whole reaction time rides on this number, so it is written HERE —
                # before the per-sample kick/onset/PLL chain below, not after. That chain's cost
                # scales with len(buf), and under backlog buf can hold seconds of audio; measured
                # live, a backlogged chunk took long enough to grind through that a concurrent
                # /state poll saw no_signal already False while this (computed after the chain,
                # as it used to be) still reported silence for 2+ more seconds. Auto Dim's own
                # debounce (AUDIO_DIM_SOUND_S/QUIET_S) has nothing to do with onset detection, so
                # it should never be waiting on it.
                self.shared.silent_for = (t0 + (samples_seen + len(buf)) / rate) - last_sound_t

                # Edge-triggered trace for the latency investigation: exactly when the capture
                # thread itself first notices sound resuming / silence becoming provable, in wall
                # time, independent of _beat_pulse_loop's own 20ms poll. Cheap (fires once per
                # state edge, not per chunk) — correlate against AUDIO-DIM-DECIDE below and
                # SCENE-T to see where the gap between "mic heard it" and "light changed" is.
                had_hit = last_hit_end is not None
                if had_hit and not trace_had_hit:
                    _diag_record("AUDIO-DIM-TRACE",
                                 f"sound onset peak={peak:.0f} gate={gate:.0f}")
                    trace_quiet_logged = False
                elif (not had_hit and not trace_quiet_logged
                        and self.shared.silent_for >= AUDIO_DIM_QUIET_S):
                    _diag_record("AUDIO-DIM-TRACE",
                                 f"silence proven silent_for={self.shared.silent_for:.3f}s")
                    trace_quiet_logged = True
                trace_had_hit = had_hit

                _busy_t0 = time.time()
                ko_fast_peak = 0.0
                for s in buf:
                    t = t0 + samples_seen / rate
                    samples_seen += 1

                    # Inlined _BandFilter(kick_filt).process(s) — two cascaded one-pole LP
                    # stages, same math as _OnePole.process, no object/method dispatch.
                    kf_y1 += kf_alpha * (s - kf_y1)
                    kf_y2 += kf_alpha * (kf_y1 - kf_y2)
                    kv = kf_y2

                    # Inlined _TempoEstimator.process(s - kv) — see that method for the
                    # original, commented version; identical logic, plain locals instead of
                    # self.* attributes.
                    ts_i += 1
                    if ts_i >= ts_stride:
                        ts_i = 0
                        tv = s - kv
                        tv = tv if tv >= 0 else -tv
                        if tv > ts_acc:
                            ts_acc = tv
                        ts_k += 1
                        if ts_k >= ts_per_bin:
                            ts_k = 0
                            td = ts_acc - ts_prev
                            td = td if td > 0.0 else 0.0
                            kick_flux_slow += ts_norm_alpha * (td - kick_flux_slow)
                            if using_ext_snare and snare_bins:
                                self.shared.snare_merge_calls += 1
                                sd_raw = snare_bins[-1][1]
                                sd = (sd_raw - ts_snare_prev) * AUDIO_SNARE_ODF_WEIGHT
                                sd = sd if sd > 0.0 else 0.0
                                ts_snare_prev = sd_raw
                                snare_flux_slow += ts_norm_alpha * (sd - snare_flux_slow)
                                # Decide the winner on each channel's OWN recent scale, not raw
                                # amplitude (see AUDIO_SNARE_NORM_SLOW_S) — a channel that's just
                                # louder in absolute terms must not out-vote the other by default.
                                # The value actually appended below stays whichever channel's raw
                                # magnitude won; only the comparison is normalized.
                                td_n = td / kick_flux_slow if kick_flux_slow > 1e-9 else 0.0
                                sd_n = sd / snare_flux_slow if snare_flux_slow > 1e-9 else 0.0
                                if sd_n > td_n:
                                    td = sd
                                    self.shared.snare_merge_hits += 1
                            ts_buf.append(td)
                            ts_prev = ts_acc
                            ts_acc = 0.0

                    # Edge-triggered w/ hysteresis against a FIXED floor (AUDIO_KICK_ABS_THRESH),
                    # not a ratio against recent loudness — see the constant's comment above for
                    # why. Was: _OnsetDetector(kick_onset).process(kv, t), ratio-based.
                    mag = kv if kv >= 0 else -kv
                    ko_fast += ko_fast_alpha * (mag - ko_fast)
                    if ko_fast > ko_fast_peak:
                        ko_fast_peak = ko_fast
                    onset = False
                    if not ko_armed:
                        if ko_fast < AUDIO_KICK_ABS_THRESH_LOW:
                            ko_armed = True
                    elif (ko_fast > AUDIO_KICK_ABS_THRESH
                          and t - ko_last_onset_t >= ko_refractory):
                        ko_last_onset_t = t
                        ko_armed = False
                        onset = True

                    if onset:
                        confirmed = pll.update_kick(t)
                        self.shared.confidence = pll.confidence
                        if confirmed:
                            last_confirmed = t
                            # Only DRIVE the rig's tempo while Auto Tap is the selected source —
                            # the detector itself runs continuously (see run_forever/_run) so the
                            # lock is already warm whenever the user flips the toggle on. That
                            # gate now lives in the MAIN process (_beat_pulse_loop), since
                            # tempo_source/tap/engine all live there, not in this child process —
                            # this just publishes the confirmed bpm unconditionally (cheap, once
                            # per confirmed beat) and bumps a counter so the poller can tell a
                            # fresh confirmation from a stale one.
                            self.shared.pll_bpm = pll.bpm
                            self.shared.confirm_count += 1
                            if not self.shared.locked:
                                self.shared.locked = True
                                _diag_record("AUDIO-LOCK", f"bpm={pll.bpm:.1f}")

                    if AUDIO_HIGH_BAND:
                        hv = high_filt.process(s)
                        if high_onset.process(hv, t):
                            quantum_est.add(t)
                self.shared.kick_env = ko_fast_peak
                capture_busy_accum += time.time() - _busy_t0

                # Per-chunk, not per-sample: these are all coarse (seconds-scale) timeouts, and at
                # 8kHz the old per-sample versions ran ~8000x more often than they could ever
                # change anything — pure CPU burn on a core that's also driving the lights.
                t_now = t0 + samples_seen / rate

                # ── Snare pattern, once per beat of the PLL's grid ──────────────────────────
                # Driven off the grid rather than off onsets: the question is "how strong is the
                # snare ON this beat", which needs a value for every beat, including the ones the
                # snare skips. A beat is only scored once the bins covering its window have
                # arrived, so a hit landing slightly late is still caught.
                if (AUDIO_SNARE_ENABLED and pll.locked and pll.period
                        and pll.phase is not None):
                    if snare_grid != (pll.phase, pll.period):
                        # Reset the accumulator only across a genuine LOCK-STATE gap (audio_lock
                        # actually went False since the last grid, tracked in snare_was_unlocked —
                        # NOT snare_grid's own old period, which is already wiped to None the
                        # instant pll.locked drops, below) AND only when the tempo on the other
                        # side of that gap turns out to differ materially. Two things this must
                        # NOT do, on purpose:
                        #   - reset on an ordinary same-tempo dropout (a drummer's brief pause):
                        #     that's exactly what rotate() below exists to survive without losing
                        #     ~50 beats of good evidence.
                        #   - reset on an in-song tempo EVOLUTION while never unlocking, however
                        #     large a single regrid step ends up being once the continuous
                        #     tempo-adopt vote-gate finally approves it — that curve exists
                        #     specifically so a real tempo change is absorbed smoothly, and this
                        #     must not undercut it by wiping snare evidence out from under it.
                        # Found live 2026-09: a confident-looking (period=8) read appeared within
                        # ~2s of a fresh lock, far faster than AUDIO_SNARE_MIN_BEATS should allow,
                        # because a PRIOR lock at a very different BPM (~127 vs ~101) had left
                        # real (now-irrelevant) evidence sitting in the accumulator — an ordinary
                        # unlock never called snare.reset(), only a genuine silence-triggered
                        # reset_on_silence did, and that didn't fire between these two takes.
                        if (snare_was_unlocked and snare_last_period and pll.period
                                and abs(pll.period / snare_last_period - 1.0) > AUDIO_SNARE_RESET_TOL):
                            snare.reset()
                            snare_beat_i = 0
                            snare_next_beat = None
                        snare_was_unlocked = False
                        if snare_next_beat is None:
                            snare_next_beat = pll.phase + math.ceil(
                                (t_now - pll.phase) / pll.period) * pll.period
                        else:
                            # The PLL re-anchored at (near enough) the SAME period. Keep the
                            # accumulated evidence and rotate it by however many whole beats the
                            # grid moved — throwing away ~50 beats of history on every re-anchor
                            # would mean never settling on anything.
                            shifted = pll.phase + round(
                                (snare_next_beat - pll.phase) / pll.period) * pll.period
                            moved = round((shifted - snare_next_beat) / pll.period)
                            if moved:
                                snare.rotate(-moved)
                            snare_next_beat = shifted
                            if snare_next_beat < t_now:
                                snare_next_beat += pll.period * math.ceil(
                                    (t_now - snare_next_beat) / pll.period)
                        snare_grid = (pll.phase, pll.period)
                        snare_last_period = pll.period
                    while (snare_next_beat is not None
                           and snare_bins and snare_bins[-1][0] >= snare_next_beat + AUDIO_SNARE_WIN_S):
                        bt = snare_next_beat
                        # list(...) first: when using_ext_snare, the snare dongle's own thread is
                        # concurrently appending/popleft-ing this same deque, and iterating a
                        # deque while another thread mutates it raises RuntimeError.
                        vals = [v for (tb, v) in list(snare_bins) if abs(tb - bt) <= AUDIO_SNARE_WIN_S]
                        if vals:
                            snare.update(snare_beat_i, max(vals), bt)
                        snare_beat_i += 1
                        snare_next_beat += pll.period
                    # Publish the pattern snapshot every pass through this branch (chunk rate, not
                    # sample rate — cheap). SceneEngine._beat_pulse_loop reads these through
                    # AudioTempoDetector's properties (which reapply the `and self.locked` gate at
                    # read time — see there) and, when snare_has_anchor, calls
                    # engine._align_to_audio_beat itself: that call has to happen in the main
                    # process, since it hands the engine an absolute time to slide its OWN beat
                    # grid onto (tap/engine live there, not in this child process). Hand the
                    # engine an absolute time known to sit on the reported slot, so the beat GRID
                    # can be aligned to the drums rather than to whenever capture began.
                    self.shared.snare_period = snare.period
                    self.shared.snare_contrast = snare.contrast
                    self.shared.snare_slot = snare.slot
                    if snare.anchor_t is not None:
                        self.shared.snare_anchor_t = snare.anchor_t
                        self.shared.pll_period = pll.period
                        self.shared.snare_has_anchor = True
                else:
                    # Not locked right now — mark the gap (every pass through here, not just the
                    # first) so whenever a grid is next re-established, the reset-vs-rotate check
                    # above knows a genuine lock-state discontinuity happened, not just a period
                    # change while remaining continuously locked.
                    snare_was_unlocked = True
                    if snare_grid is not None:
                        snare_grid = None
                        snare_next_beat = None

                # The autocorrelation is the one genuinely expensive thing in this loop, so it runs
                # on a timer rather than per chunk. Used to back off further once locked+confident
                # (a 4x/8x slower "watchdog" tier, on the theory that a settled grid only needs
                # occasional policing) -- removed 2026-08-31: measured offline, a real tempo RAMP
                # can keep the PLL looking self-consistent enough to hold AUDIO_CONF_HIGH for many
                # seconds while it quietly lags several BPM behind the true, moving tempo (2 test
                # files, up to -7.7/+4.6 BPM by the end of an ~18s ramp) -- confidence measures
                # internal stability, not absolute accuracy, so it doesn't reliably "speed back up
                # by itself" the way the backed-off design assumed. A single constant interval
                # measured equal-or-better on every steady-tempo corpus file too (one file's error
                # dropped from +2.96 to +0.14 BPM), so this is a straight simplification, not a
                # tradeoff -- see scratchpad/findings_2026-08-31_ramp_tracking_fix.md.
                est_every = AUDIO_ODF_INTERVAL_S
                if self.shared.warmup_active:
                    est_every = max(est_every, AUDIO_ODF_WARMUP_INTERVAL_S)
                if tempo_est.ready() and t_now - last_tempo_est >= est_every:
                    last_tempo_est = t_now
                    _busy_t0 = time.time()
                    est_p = tempo_est.estimate()
                    capture_busy_accum += time.time() - _busy_t0
                    pll.apply_tempo_estimate(est_p)
                    # Continuous fine-tune toward the hint, every poll, independent of whether
                    # apply_tempo_estimate's own all-or-nothing regrid fired this tick -- that
                    # regrid only acts on a >AUDIO_TEMPO_ADOPT_TOL disagreement, so a period that's
                    # merely a couple % behind (the kick-onset gain schedule alone is too slow to
                    # close this, especially once accept_count is high) sits there "close enough"
                    # forever, even on a genuinely moving tempo. Bounded so it can only nudge
                    # toward a hint already in the right neighborhood -- an octave error is at
                    # least ~50% off by construction, well outside AUDIO_PLL_HINT_PULL_BOUND -- so
                    # this can never pull toward a wrong octave, only fine-tune within the right
                    # one. See AUDIO_PLL_HINT_PULL_GAIN's own comment for the measured effect.
                    if pll.locked and pll.hint_period and pll.period:
                        ratio = pll.period / pll.hint_period
                        if abs(ratio - 1.0) < AUDIO_PLL_HINT_PULL_BOUND:
                            pll.period += AUDIO_PLL_HINT_PULL_GAIN * (pll.hint_period - pll.period)
                    # Hearing the tempo IS confirmation of it. Off the wire the kick detector
                    # misses runs of beats — fills, quiet bars, a hat-heavy passage — and six
                    # missed beats was dropping the reported lock every fifteen seconds or so
                    # while the BPM on screen stayed perfectly correct. The autocorrelator can
                    # still see the pulse through all of that, so let it hold the lock up.
                    #
                    # Gated on the LEVEL, not on the estimator alone: the ODF window is 8s long,
                    # so for 8s after the music stops it still contains music and would happily
                    # keep confirming a tempo that is no longer playing. The level gate answers
                    # "is there sound right now" in 32ms and is the right authority for that.
                    if (est_p and pll.locked and pll.period
                            and abs(pll.period / est_p - 1.0) <= AUDIO_TEMPO_ADOPT_TOL
                            and t_now - last_sound_t < AUDIO_TEMPO_CONFIRM_SOUND_S):
                        last_confirmed = t_now

                if AUDIO_HIGH_BAND and pll.locked and t_now - last_quantum_apply > 2.0:
                    q = quantum_est.estimate()
                    if q:
                        pll.apply_quantum_hint(q)
                    last_quantum_apply = t_now

                if self._tap_confirm_t > last_confirmed:
                    last_confirmed = self._tap_confirm_t   # a manual tap confirms the beat too
                # Beat-relative, not wall-clock: AUDIO_LOCK_DROP_BEATS of missed beats means the
                # same musical thing at every tempo, where a flat timeout does not.
                # A grid that has been right for a while has earned patience. Six missed beats is
                # a fill, not a reason to blank the BPM readout: measured on the rig, a settled
                # correct lock at 118 BPM was being dropped and re-announced several times a
                # minute while the number on screen never changed. Confidence buys up to
                # AUDIO_LOCK_DROP_CONF_SCALE times longer — but only while the level gate still
                # hears something, so a hard STOP still drops the lock on the short timeout
                # rather than leaving a stale tempo up for ten seconds.
                slack = 1.0
                if (t_now - last_sound_t < AUDIO_TEMPO_CONFIRM_SOUND_S
                        and pll.confidence >= AUDIO_CONF_MID):
                    slack = 1.0 + AUDIO_LOCK_DROP_CONF_SCALE * min(1.0, pll.confidence)
                drop_beats = AUDIO_LOCK_DROP_BEATS * slack
                drop_after = min(AUDIO_LOCK_DROP_MAX_S * slack,
                                 max(AUDIO_LOCK_DROP_MIN_S,
                                     drop_beats * (pll.period or 0.5)))
                if self.shared.locked and t_now - last_confirmed > drop_after:
                    self.shared.locked = False
                    self.shared.confidence = 0.0
                    # The pattern belonged to whatever was playing. Keeping it across a lock drop
                    # would carry one song's backbeat into the next one's intro, which is exactly
                    # the sort of confidently-wrong behaviour the floor exists to prevent.
                    snare.reset()
                    snare_grid = None
                    snare_next_beat = None
                    _diag_record("AUDIO-DROP", f"no confirmed kick for {drop_after:.1f}s "
                                               f"({drop_beats:.0f} beats)")

                # The FAST silence trigger. Independent of no_signal (8s, drives scene changes) and
                # of the lock drop (a few beats, and a lock legitimately free-runs through fills) —
                # this one exists purely so Beat Light stops within a third of a second of the music
                # stopping, which no timeout on the musical timescale can do.
                hold = min(AUDIO_AUDIBLE_HOLD_MAX_S,
                           max(AUDIO_AUDIBLE_HOLD_S,
                               AUDIO_AUDIBLE_HOLD_BEATS * (pll.period or 0.5)))
                audible = t_now - last_sound_t < hold
                if audible != self.shared.audible:
                    self.shared.audible = audible
                # The raw number the two booleans are thresholds of. Auto Dim reads this rather
                # than either of them — it wants its own ~1.5s answer, where `audible` is 0.35-2s
                # (Beat Light) and `no_signal` is 4-8s (the tap-octave release, the self-heal).
                # Written unconditionally: unlike the flags there is no edge to debounce, and a
                # stale value here is what a consumer polling at 20 Hz would trip over.
                self.shared.silent_for = t_now - last_sound_t

                # Refresh the published confidence every chunk, not only on a kick onset. The
                # onset branch alone left it frozen at whatever the last kick happened to leave
                # — through fills, through quiet passages, and through the whole
                # AUDIO_LOCK_DROP_S window — so the UI reading was stale exactly when it was
                # most interesting. pll.confidence is two arithmetic ops; at one chunk (32ms)
                # this is free.
                self.shared.confidence = pll.confidence if self.shared.locked else 0.0

                # Beat-relative, like the lock drop and the audible hold, so "the music stopped"
                # is ONE event rather than three scattered across ten seconds: at 120 BPM this
                # lands at ~4s, just after Beat Light goes dark (~2s) and the lock drops (~3s),
                # instead of trailing them by five. Floored so a gap between songs still can't
                # trigger Auto Dim, which only acts after a further AUDIO_DIM_ENTER_S.
                quiet_after = min(AUDIO_NO_SIGNAL_MAX_S,
                                  max(AUDIO_NO_SIGNAL_MIN_S,
                                      AUDIO_NO_SIGNAL_BEATS * (pll.period or 0.5)))
                if not self.shared.no_signal and t_now - last_sound_t > quiet_after:
                    self.shared.no_signal = True
                    # The one release condition for the tap octave lock, alongside a fresh tap.
                    # "Until the next tap or complete silence" is the operator-facing rule, and
                    # this flag is the rig's existing definition of the room having actually
                    # stopped — the same one Auto Dim rides on. A lock drop or a quiet fill
                    # deliberately does NOT release it; those are the moments the lock is for.
                    pll.release_tap_octave("silence")
                    _diag_record("AUDIO-SILENCE",
                                 f"no sound for {quiet_after:.1f}s (gate={gate:.0f} "
                                 f"peak={peak} loud_ema={loud_ema:.0f})")

                # Bounded self-heal for a capture that has gone deaf. A dongle whose mixer gain has
                # collapsed, or a capture stream that is alive but delivering zeros, is
                # indistinguishable from a genuinely quiet room from the outside — so try the two
                # cheap recoveries once each, log both, and let the log say which one worked. Both
                # re-arm as soon as any sound is heard.
                if self.shared.no_signal:
                    if silence_started is None:
                        silence_started = t_now
                    quiet_for = t_now - silence_started
                    if not healed_gain and quiet_for > AUDIO_SIGNAL_RECHECK_S:
                        healed_gain = True
                        _diag_record("AUDIO-HEAL", f"silent {quiet_for:.0f}s, re-applying mixer "
                                                   f"gain -> {self._apply_mixer_gain()}")
                    elif not healed_reopen and quiet_for > 2 * AUDIO_SIGNAL_RECHECK_S:
                        healed_reopen = True
                        self._benign_reopen = True   # tell _run this wasn't a real error
                        _diag_record("AUDIO-HEAL", f"silent {quiet_for:.0f}s, reopening {device}")
                        break   # _run reopens the device on the next pass
                else:
                    silence_started = None
                    healed_gain = healed_reopen = False

                if AUDIO_LEVEL_LOG_S and wall - last_level_log >= AUDIO_LEVEL_LOG_S and lvl_chunks:
                    # The only window into what the mic is actually hearing. peak/mean/rms are raw
                    # sample units out of 32767; above% is the fraction of chunks that cleared the
                    # gate, i.e. how much of the window counted as "sound" at all.
                    _diag_record("AUDIO-LEVEL",
                                 f"peak={lvl_peak:.0f} mean={lvl_sum / lvl_chunks:.0f} "
                                 f"rms={(lvl_sumsq / lvl_chunks) ** 0.5:.0f} "
                                 f"above={100.0 * lvl_above / lvl_chunks:.0f}% "
                                 f"gate={gate:.0f} clip={lvl_clipped} "
                                 f"mic_gain={self._mixer_gain_readback()} "
                                 f"no_signal={self.shared.no_signal}")
                    last_level_log = wall
                    lvl_peak = lvl_sum = lvl_sumsq = 0.0
                    lvl_chunks = lvl_above = lvl_clipped = 0

                if AUDIO_CLOCK_LOG_S and wall - last_clock_log >= AUDIO_CLOCK_LOG_S:
                    span = wall - last_clock_log
                    cpu1 = time.process_time()
                    # realtime<1.0 means samples are arriving/being processed slower than real
                    # time (driver overruns or a CPU-bound loop) — that shortfall is exactly what
                    # the slew above absorbs. cpu% is the WHOLE process (3.6 has no thread_time),
                    # so it includes the light-driver threads, not just this loop. busy% is this
                    # thread's OWN wall-clock time spent inside the per-sample chain plus the
                    # periodic estimate() call, this window — the split cpu% can't give: low
                    # busy% with a bad realtime%/lag means this thread is ready but not being
                    # SCHEDULED (GIL/other threads), not that its own work got expensive.
                    self.shared.capture_busy_s = capture_busy_accum / span * 100.0
                    _diag_record("AUDIO-CLOCK",
                                 f"rate={rate:.0f} skew={skew:+.3f}s lo={skew_lo:+.3f}s "
                                 f"realtime={(samples_seen / rate) / max(1e-6, wall - t_start):.3f}x "
                                 f"win={((samples_seen - clock_samples0) / rate) / span:.3f}x "
                                 f"skewmax={clock_skew_max:.3f}s resync={clock_resyncs} "
                                 f"lag={lag_dropped_s:.2f}s/{lag_events} "
                                 f"cpu={(cpu1 - cpu0) / span * 100:.0f}% "
                                 f"busy={self.shared.capture_busy_s:.0f}%")
                    last_clock_log = wall
                    cpu0 = cpu1
                    clock_samples0 = samples_seen
                    clock_skew_max = 0.0
                    clock_resyncs = 0
                    capture_busy_accum = 0.0

                    # Per-window like the rest of this line: "did we fall behind during THIS
                    # minute" is the actionable question. A cumulative total would average away a
                    # bad patch exactly the way `realtime=` averaged away the backlog itself.
                    lag_dropped_s = 0.0
                    lag_events = 0
        finally:
            self._pll = None
            self._proc = None
            try:
                dsp.close()
            except Exception:
                pass


# ── Drivers ───────────────────────────────────────────────────────────────────

class VirtualDriver:
    """Tracks the state of N virtual lights for the browser simulation."""

    def __init__(self, n=4):
        self._lights = [{"r": 0, "g": 0, "b": 0, "on": False} for _ in range(n)]
        self._lock = threading.Lock()
        # Beat Light: self._lights always holds the TRUE color (set_all/set_light/apply_frame are
        # untouched by pulsing). .state() applies pulse_blend live at read time instead — so a
        # scene writing concurrently during a flash is read back boosted consistently with
        # whatever's currently mid-ramp, rather than racing a separately-boosted cached copy.
        self.pulse_blend = 1.0   # 1.0 = normal (no effect); 0.0 = full flash peak
        self.pulse_cap = 5.0     # max peak multiplier; None = uncapped (Beat Light "hard" mode)

    def set_all(self, r, g, b, on=True):
        with self._lock:
            self._lights = [{"r": r, "g": g, "b": b, "on": on}] * len(self._lights)

    def set_light(self, index, r, g, b, on=True):
        with self._lock:
            if 0 <= index < len(self._lights):
                self._lights[index] = {"r": r, "g": g, "b": b, "on": on}

    def apply_frame(self, states):
        """Replace entire light state atomically. states: list of {r,g,b,on} dicts."""
        with self._lock:
            self._lights = list(states)

    def resize(self, n):
        with self._lock:
            self._lights = [{"r": 0, "g": 0, "b": 0, "on": False} for _ in range(n)]

    def state(self):
        with self._lock:
            if self.pulse_blend == 1.0:
                return list(self._lights)
            out = []
            for d in self._lights:
                if d["on"]:
                    orig = (d["r"], d["g"], d["b"])
                    r, g, b = _pulse_blend(orig, _pulse_peak(*orig, self.pulse_cap), self.pulse_blend)
                    out.append({"r": r, "g": g, "b": b, "on": True})
                else:
                    out.append(dict(d))
            return out


def _pulse_peak(r, g, b, cap=3.0):
    """Downbeat pulse peak: scale (r,g,b) up so its brightest channel hits 255, preserving hue —
    an actual "snap to full brightness", not a fixed multiply. A fixed factor (e.g. x1.7) barely
    moves an already-bright pixel and clips unevenly across channels for saturated colors; scaling
    to the pixel's own headroom makes every lit pixel hit true full brightness at the peak (a
    pixel already at max channel 255 is returned unchanged — physically can't go brighter). Near-
    black is also passed through unboosted (threshold 2, not 0) — GoveeDriver stores "off" bulbs
    as (1,1,1), not (0,0,0), and normalizing THAT to max would flash every off bulb full white.

    `cap` bounds how many times brighter than its own current value a pixel can be pushed —
    without it, a very dim pixel (e.g. (5,5,20)) gets scaled ~12x to near-full-white, an absolute
    swing so much bigger than what a bright pixel gets that the decay ramp (see _fire_pulse_flash)
    reads as a glitchy wobble on dim segments while barely showing on bright ones. `cap=None`
    reproduces the original uncapped scale-to-255 behavior (used by Beat Light's "hard" mode);
    capping at ≤ the natural scale always keeps every channel ≤255 already, so no extra clamping
    is needed here — that's handled downstream by _pulse_blend regardless."""
    mx = max(r, g, b)
    if mx <= 2:
        return (r, g, b)
    scale = 255.0 / mx
    if cap is not None:
        scale = min(scale, cap)
    return (r * scale, g * scale, b * scale)


def _pulse_blend(orig, peak, blend):
    """Interpolate from `peak` (blend=0, the flash) back down to `orig` (blend=1, the scene's
    true color), clamped/rounded to int RGB."""
    r = peak[0] * (1 - blend) + orig[0] * blend
    g = peak[1] * (1 - blend) + orig[1] * blend
    b = peak[2] * (1 - blend) + orig[2] * blend
    return (min(255, max(0, int(r))), min(255, max(0, int(g))), min(255, max(0, int(b))))


_PULSE_KEEP = object()
"""Sentinel for SceneEngine's strip pulse queue: "leave this field alone". Can't use None —
pulse_cap=None is itself a meaningful value (uncapped peak, Beat Light "hard" mode)."""


# Device simulation: None = off (normal operation), "loopback" or "drop" = on. Set once at
# startup (--sim) or by POST /sim, and read on every packet — see _sendto_safe below and the
# _SIM_IPS/_sim_enable machinery. Deliberately a module global rather than engine state: the
# interception point is a module-level function that has no engine reference.
_SIM_WIRE = None
_SIM_IPS: set = set()
_TX_STRIP_FRAMES = 0     # cumulative razer frames sent to strips (see StripDriver._send_razer)


def _sendto_safe(sock, pkt, ip, port, kind):
    """Send one UDP packet with one immediate retry on OSError, then log-and-drop.
    Used by every Govee send site so failures are visible in bulb_diag.log instead
    of silently vanishing — the retry heals a one-off transient error (e.g. a bridge
    hiccup); if the retry also fails, the packet is dropped exactly like today, but
    now recorded (rate-limited) so a burst of failures shows up in forensics.

    This is also the device-simulation intercept, and it is the ONLY one, because it is the
    single choke point every real light packet passes through (the exceptions are the
    discovery scans and the mapping chase, both of which sim disables outright). Intercepting
    here means everything upstream still runs byte-for-byte: the JSON/razer packet build, the
    base64 and XOR checksum, both driver locks, the rate caps and keepalives, StripDriver's
    _last_wire dedupe, the 40Hz flush loop's per-strip work, and _diag_tx accounting. That is
    the point — a simulated rig has to cost what a real one costs, or it proves nothing. A
    SimGoveeDriver subclass would have had to override exactly this one call anyway, across
    six construction sites plus a StripDriver that is built inside SceneEngine.__init__ and
    never injected: strictly more code for strictly less fidelity."""
    if _SIM_WIRE is not None and ip in _SIM_IPS:
        if _SIM_WIRE == "drop":
            return True
        # "loopback": do a REAL sendto to a discard port. The syscall, the buffer copy and the
        # kernel path are genuinely part of the load being measured, so keeping them keeps
        # tx_pps honest. Failures here are swallowed rather than routed to _diag_tx_fail: a
        # kernel that surfaces the ICMP port-unreachable asynchronously would otherwise
        # manufacture a TXFAIL storm and poison the very telemetry this exists to gather.
        try:
            sock.sendto(pkt, ("127.0.0.1", 9))
        except OSError:
            pass
        return True
    try:
        sock.sendto(pkt, (ip, port))
        return True
    except OSError as e:
        try:
            sock.sendto(pkt, (ip, port))
            return True
        except OSError as e2:
            _diag_tx_fail(ip, kind, str(e2))
            return False


class GoveeDriver:
    PORT = 4003
    KEEPALIVE_S = 1.0   # re-send an unchanged color at most this often (heals dropped UDP)
    # Ceiling per bulb — a newer frame always carries the latest color shortly after a dropped one.
    # Forced sends (on/off, color changes) bypass this and always land.
    MIN_SEND_S = 0.05  # 50 ms → ≤20 packets/sec/bulb
    # Beat Light reassert nudges skip wire changes smaller than this many counts (~2% brightness)
    # — see _send_ip's min_delta. Keeps the decay tail from bursting the whole fleet per step.
    NUDGE_MIN_DELTA = 6

    def __init__(self, ips):
        self._ips = list(ips)
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.min_send_s = type(self).MIN_SEND_S
        # Dirty-tracking: skip a send when the bulb is already at that color.
        self._last = {}     # ip -> (r, g, b) last actually TRANSMITTED (post pulse_blend)
        self._last_t = {}   # ip -> monotonic time of last send
        # Beat Light: the last TRUE color requested by a caller (scene code or a pulse reassert),
        # before any pulse_blend transform. Kept separate from self._last (which holds whatever
        # was actually put on the wire) so a pulse ramp always re-derives its flash from the real
        # target — never from its own previous boosted output, and never stomped by a scene's
        # concurrent write landing between two ramp ticks (both paths go through _send_ip, which
        # applies whatever pulse_blend currently is to this same true value).
        self._last_true = {}   # ip -> (r, g, b, on)
        self.pulse_blend = 1.0   # 1.0 = normal (no effect); 0.0 = full flash peak
        self.pulse_cap = 5.0     # max peak multiplier; None = uncapped (Beat Light "hard" mode)

    @property
    def bulb_ips(self):
        return [ip for ip in self._ips if ip is not None]

    @staticmethod
    def _pkt(r, g, b):
        return json.dumps({"msg": {"cmd": "colorwc", "data": {
            "color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0,
        }}}).encode()

    def _send_ip(self, ip, r, g, b, on, force=False, min_delta=0):
        """Unicast one bulb, skipping redundant sends. Caller must hold self._lock.
        `min_delta` (Beat Light reassert nudges only) additionally skips a send whose wire bytes
        moved by less than that many counts per channel — an ease-out decay's tail is a train of
        1-6-count steps, each imperceptible but each a full fleet-wide packet burst; the ramp's
        forced final step still lands the exact true color, so skipped tail packets cost at most
        a ~2% brightness snap at the end."""
        if ip is None:
            return
        self._last_true[ip] = (r, g, b, on)
        if not on:
            r, g, b = 1, 1, 1
        elif self.pulse_blend != 1.0:
            r, g, b = _pulse_blend((r, g, b), _pulse_peak(r, g, b, self.pulse_cap), self.pulse_blend)
        r, g, b = int(r), int(g), int(b)
        now = time.monotonic()
        if not force:
            last = self._last.get(ip)
            same = last == (r, g, b)
            since = now - self._last_t.get(ip, 0.0)
            if same and since < self.KEEPALIVE_S:
                return  # already at this color and keepalive not yet due
            if not same and since < self.min_send_s:
                return  # rate cap: a newer frame will carry the latest color in <min_send_s
            if min_delta and not same and last is not None and \
               max(abs(r - last[0]), abs(g - last[1]), abs(b - last[2])) < min_delta:
                return  # sub-perceptual nudge — not worth a packet (see docstring)
        if not _sendto_safe(self._sock, self._pkt(r, g, b), ip, self.PORT, "colorwc"):
            return
        self._last[ip] = (r, g, b)
        self._last_t[ip] = now
        _diag_tx(ip, r, g, b)   # forensics: count the real on-wire packet

    def set_all(self, r, g, b, on=True, force=False, spread_s=0.0):
        """Unicast to each known IP — broadcast goes via WAN on multi-interface router.

        `spread_s` smears a big forced full-stage burst across a short window instead of firing all
        N packets in one tight loop — at 70–80 bulbs a synchronized burst is the worst case for the
        shared 2.4 GHz airtime (the trigger for Govee BLE-fallback drops). Off (0.0) by default, so
        small rigs send exactly as before."""
        if not self._ips:
            return
        live = [ip for ip in self._ips if ip is not None]
        if spread_s > 0 and len(live) > 40:
            gap = spread_s / len(live)
            for ip in self._ips:
                with self._lock:
                    self._send_ip(ip, r, g, b, on, force)
                if gap:
                    time.sleep(gap)
            return
        with self._lock:
            for ip in self._ips:
                self._send_ip(ip, r, g, b, on, force)

    def set_light(self, index, r, g, b, on=True, force=False):
        """Set one light. on=False dims to near-black to keep bulb powered."""
        if index < 0 or index >= len(self._ips) or self._ips[index] is None:
            return
        with self._lock:
            self._send_ip(self._ips[index], r, g, b, on, force)

    def clear_rate_cap(self):
        """Forget when each bulb was last sent to, so the very next frame goes out immediately
        instead of being swallowed by MIN_SEND_S. Only for a scene change out of a scene that
        just did a FORCED full-fleet write — Strobe's off-half is the case this exists for: it
        leaves every bulb at near-black with a fresh _last_t stamp, so the incoming scene's first
        (unforced) frame is dropped by the rate cap and the stage stays dark until a later frame
        gets through. Deliberately does NOT touch _last: dirty-tracking still suppresses genuinely
        redundant packets, so this can't cause a burst on a stage that is already correct."""
        with self._lock:
            self._last_t.clear()

    def pulse_reassert(self, final=False):
        """Beat Light: re-send every bulb's TRUE target (self._last_true) through the normal send
        path, so it picks up whatever self.pulse_blend currently is. Runs UNFORCED mid-ramp — the
        dirty check + per-bulb rate cap in _send_ip stay in charge, so a bulb whose post-blend
        wire bytes haven't changed gets no packet at all, and one that just took a scene write
        isn't pushed past min_send_s (a dropped step is retried by the next one). The old forced
        version was the soft-mode strobe: a forced full-fleet burst on every ramp step put 91% of
        all packets into synchronized 13-17-packet bursts at 20 bursts/sec (measured offline),
        the exact load Govee firmware answers with BLE-fallback drops — bulbs then render stale
        peaks late and skip decay steps, which reads as an on/off strobe for the whole decay
        window. `final=True` (a ramp's last step, hard mode's edges) forces past the caps so the
        peak/true-color restore is always guaranteed to land."""
        with self._lock:
            for ip, (r, g, b, on) in list(self._last_true.items()):
                if ip not in self._ips:
                    continue
                self._send_ip(ip, r, g, b, on, force=final,
                              min_delta=0 if final else self.NUDGE_MIN_DELTA)


class StripDriver:
    """Per-segment AND whole-device color for Govee RGBIC strips over LAN. Keyed by IP — one
    instance drives every strip.

    Per-segment uses RAZER STREAMING (DreamView/Chroma mode): activate once, then each UDP packet
    carries the WHOLE strip as one raw RGB frame (`BB 00 FA B0 00 <count> <r,g,b × count> <XOR>`,
    base64 in a `razer` cmd). Frames are replace-latest — the firmware renders the newest frame and
    a dropped packet self-heals on the next one. HARDWARE-PROVEN on the H618F at 40 FPS (2026-07-07).
    The old `ptReal 33 05 15 01` opcode path was removed: the MCU services those from a tiny buffer
    and silently DROPS commands under burst (measured: 60-opcode burst lost its final marker), which
    was the root cause of the multi-segment lag/desync.

    A whole-device `fill` is the universal fallback (one colorwc/frame) used by every non-segment
    scene — never send colorwc while razer mode is active (unknown interaction); exit razer first
    (razer_exit). Every send is try/except-wrapped: a strip error can never take down the show."""
    PORT = 4003
    MIN_SEND_S = 0.07   # rate-cap for fill() only; frame() paces itself (flush loop 25ms = throttle)
    # Re-send an unchanged fill/frame at most this often (heals drops).
    KEEPALIVE_S = 1.0
    # Tightened resend for strips reached over a wifi bridge (e.g. HomeNet) only — added
    # 2026-08-28 after the HomeNet strip sat frozen through a real, sustained bout of packet
    # loss on a contended wifi hop (see _strip_watchdog_loop's docstring). A bridge hop is the
    # only population that actually needs faster healing; applying 0.35s to every strip
    # (including strips with zero wifi contention, the common case) measurably raised
    # _strip_flush_loop's idle CPU cost (~3x more razer resends/sec across every strip, all the
    # time) — see [[chronic-cpu-load-strip-flush-beat-pulse]]. Callers pass this in via
    # frame()'s `keepalive` override for ips under settings.bridge_prefixes; local strips keep
    # the plain KEEPALIVE_S above.
    BRIDGE_KEEPALIVE_S = 0.35
    # Defensive periodic re-assertion of the razer-ON bit, for bridge strips only — added
    # 2026-08-29 after root-causing the "HomeNet strip stuck on one color, ignoring every
    # command, until a fresh deploy" recurrence (happening ~1-2x/week, 5GHz move alone didn't
    # fully fix it). Root cause: the physical strip can silently exit streaming mode (trigger
    # not fully pinned down — link tested clean this time via ping, so likely a brief bridge-hop
    # blip too short to show in a snapshot) while our _razer_t bookkeeping still believes it's
    # armed; frame() only sends razer-ON once per arming BY DESIGN (a redundant one visibly
    # re-inits streaming on the H61D3 rope), and the only watchdog (_strip_watchdog_loop) probes
    # discovery (port 4001/4002), which stays reachable the whole time — it can never detect a
    # device that dropped streaming while staying otherwise alive. Confirmed live: manually
    # replaying razer-OFF/ON re-synced a stuck strip instantly with zero restart. Confirmed via
    # a live A/B (4 redundant razer-ON pulses, 5s apart, strip solid-on) that THIS strip's SKU
    # (H618F) — unlike the H61D3 — shows no visible blink on a redundant activation. So unlike a
    # blind global re-arm (rejected for the H61D3 case), a periodic defensive resend scoped to
    # ONLY bridge strips is safe here and bounds how long a silent drop can persist instead of
    # requiring a manual restart. See _strip_watchdog_loop for where this fires.
    BRIDGE_RAZER_REARM_S = 10.0
    # Send-rate cap for CHANGED frames to bridge strips only — added 2026-09-02 to test a live
    # report ("strip goes green a LOT during active play, never during Auto Dim/pulse, briefly
    # correct right after a scene change"). Root-cause theory: _strip_flush_loop sends a fresh
    # razer frame to EVERY strip on EVERY 40Hz tick whenever its color changed (frame()'s dirty
    # check only throttles UNCHANGED frames, via `keepalive` above) — during colorful/animated
    # scenes that's ~40 UDP packets/sec continuously to this one device over the HomeNet
    # double-hop bridge, vs. ~3/sec (BRIDGE_KEEPALIVE_S) during Auto Dim's near-static pulse
    # color. That 13x traffic swing lines up exactly with when the symptom appears/disappears —
    # the strip's own onboard fallback (looked green) kicking in when it hasn't gotten a valid
    # frame in a while, which fits a bridge link overloaded by our own send rate better than a
    # true silent razer-mode exit (the thing BRIDGE_RAZER_REARM_S above already guards). Capped
    # to 12Hz here — still smooth for a strip animation, ~70% less traffic to this one ip.
    BRIDGE_MIN_SEND_S = 1.0 / 12.0
    # Razer activation is sent ONCE per arming (first frame after start/rearm/razer_exit), never
    # periodically: a redundant razer-ON mid-stream makes some SKUs visibly re-init streaming mode
    # (the H61D3 rope blinked once per re-send, forever — confirmed by tcpdump + live A/B).
    # Power-cycle recovery is handled by the engine's strip watchdog (_strip_watchdog_loop), which
    # probes armed strips and calls rearm() when one drops and returns. A power-cycled strip drops out of
                         # streaming mode and would otherwise ignore frames until a mode change
    RAZER_ON_PT = "uwABsQEK"    # BB 00 01 B1 01 0A — enter streaming mode
    RAZER_OFF_PT = "uwABsQAL"   # BB 00 01 B1 00 0B — leave streaming mode

    def __init__(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._lock = threading.Lock()
        # Both caches hold the TRUE requested target (pre pulse_blend transform), not whatever was
        # actually transmitted — dirty-tracking compares against the true target (so a scene
        # repeating the same true color still dedupes normally), and Beat Light's pulse_reassert()
        # re-sends from these so it always re-derives from the real target, never from its own
        # previous boosted output, and is never stomped by a scene's concurrent write (both paths
        # go through fill()/frame(), which apply whatever pulse_blend currently is).
        self._last_frame = {}  # ip -> [(r,g,b) per segment] last razer frame requested
        self._last_fill = {}   # ip -> (r,g,b,on) last whole-device color requested
        # ...and the POST-pulse_blend bytes actually transmitted, which is what the dirty checks
        # compare: a Beat Light blend change makes an otherwise-unchanged frame/fill genuinely
        # dirty (so the 40 Hz flush loop propagates the blend by itself, no extra resends), and a
        # true-color change that doesn't alter the wire bytes sends nothing.
        self._last_wire = {}       # ip -> [(r,g,b) per segment] last razer frame TRANSMITTED
        self._last_fill_wire = {}  # ip -> (r,g,b) last whole-device color TRANSMITTED
        self._last_t = {}      # ip -> monotonic time of last actual send
        self._razer_t = {}     # ip -> monotonic time razer activation was last sent
        self.pulse_blend = 1.0   # 1.0 = normal (no effect); 0.0 = full flash peak
        self.pulse_cap = 5.0     # max peak multiplier; None = uncapped (Beat Light "hard" mode)

    def _send_razer(self, ip, pt_b64):
        msg = json.dumps({"msg": {"cmd": "razer", "data": {"pt": pt_b64}}}).encode()
        # Counted separately from the bulbs' _TX_PKTS: strip frames were never counted at all,
        # and they are exactly the traffic the "Sparkle defeats the _last_wire dedupe, so every
        # 40Hz flush emits a full frame instead of throttling to the 1Hz keepalive" theory is
        # about. Without this the theory is untestable. Plain += under the GIL, no lock — this
        # is per-strip-per-flush-tick.
        global _TX_STRIP_FRAMES
        _TX_STRIP_FRAMES += 1
        _sendto_safe(self._sock, msg, ip, self.PORT, "razer")

    @staticmethod
    def frame_packet(colors):
        """One razer frame: the whole strip's colors in a single packet (LedFx 'pre_dreams' header)."""
        pkt = [0xBB, 0x00, 0xFA, 0xB0, 0x00, len(colors)]
        for (r, g, b) in colors:
            pkt += [int(r) & 0xFF, int(g) & 0xFF, int(b) & 0xFF]
        c = 0
        for x in pkt:
            c ^= x
        pkt.append(c)
        return bytes(pkt)

    def fill(self, ip, r, g, b, on=True, force=False):
        """Whole-device single color (the universal fallback). on=False → near-black (keeps the
        strip powered, like the floods). Dirty-tracked + rate-capped, mirroring GoveeDriver."""
        if ip is None:
            return
        if not on:
            r, g, b = 1, 1, 1
        r, g, b = int(r), int(g), int(b)
        now = time.monotonic()
        with self._lock:
            sr, sg, sb = (r, g, b)
            if on and self.pulse_blend != 1.0:
                sr, sg, sb = _pulse_blend((r, g, b), _pulse_peak(r, g, b, self.pulse_cap), self.pulse_blend)
            sr, sg, sb = int(sr), int(sg), int(sb)
            same = self._last_fill_wire.get(ip) == (sr, sg, sb)   # wire bytes — see __init__ note
            since = now - self._last_t.get(ip, 0.0)
            if not force:
                if same and since < self.KEEPALIVE_S:
                    return
                if not same and since < self.MIN_SEND_S:
                    return
            pkt = json.dumps({"msg": {"cmd": "colorwc", "data": {
                "color": {"r": sr, "g": sg, "b": sb},
                "colorTemInKelvin": 0}}}).encode()
            if not _sendto_safe(self._sock, pkt, ip, self.PORT, "colorwc"):
                return
            self._last_fill[ip] = (r, g, b, on)   # true target — see __init__ note
            self._last_fill_wire[ip] = (sr, sg, sb)
            self._last_frame.pop(ip, None)   # a whole-device fill invalidates the frame cache
            self._last_wire.pop(ip, None)
            self._last_t[ip] = now

    def frame(self, ip, colors, force=False, keepalive=None, min_interval=None):
        """Stream one whole-strip razer frame. `colors` is a list of (r,g,b), one per resolved
        segment (its length IS the device's segment count — never hardcoded). Activates razer
        mode on the first frame after arming only: brightness → activate → brief settle, the
        LedFx wake ritual. Never re-sent mid-stream — a redundant razer-ON visibly re-inits
        streaming on some SKUs (H61D3 blinked once per re-send); a strip that power-cycles is
        re-armed by the engine's strip watchdog via rearm(). Identical frames are skipped until
        `keepalive` seconds (default KEEPALIVE_S; callers pass BRIDGE_KEEPALIVE_S for strips
        reached over a wifi bridge), then re-sent once — an idempotent refresh that heals any
        dropped frame (no per-segment dirty tracking needed). `min_interval` additionally caps
        how often CHANGED frames may send at all (normally uncapped, up to the flush loop's own
        40Hz) — callers pass BRIDGE_MIN_SEND_S for bridge strips, see that constant."""
        if ip is None or not colors:
            return 0
        if keepalive is None:
            keepalive = self.KEEPALIVE_S
        now = time.monotonic()
        with self._lock:
            if ip not in self._razer_t:
                # pin firmware brightness before activating — dimming is done in color math,
                # so the strip's own brightness must stay 100 no matter what the Govee app did
                msg = json.dumps({"msg": {"cmd": "brightness", "data": {"value": 100}}}).encode()
                _sendto_safe(self._sock, msg, ip, self.PORT, "brightness")
                # The settle exists to let real firmware wake without flickering. There is no
                # firmware in sim, and paying it there would be actively harmful: these sleeps
                # are held UNDER self._lock, so N simulated strips serialize 0.2s x N on the
                # first flush tick — 8 strips = 1.6s of wedged flush loop, which would show up
                # as a fake stall and discredit the very telemetry being validated.
                # (Holding the global lock across these is arguably wrong for real hardware
                # too — the ritual only needs per-IP serialization — but that is a separate
                # change, and frame_late_flush spiking on every real re-arm is now visible
                # evidence for it rather than a hunch.)
                _settle = 0.0 if _SIM_WIRE else 0.1
                if _settle:
                    time.sleep(_settle)
                self._send_razer(ip, self.RAZER_ON_PT)
                self._razer_t[ip] = now
                if _settle:
                    time.sleep(_settle)
            colors = [(int(c[0]), int(c[1]), int(c[2])) for c in colors]
            send_colors = colors
            if self.pulse_blend != 1.0:
                send_colors = [_pulse_blend((r, g, b), _pulse_peak(r, g, b, self.pulse_cap), self.pulse_blend)
                               for (r, g, b) in colors]
            same = self._last_wire.get(ip) == send_colors   # wire bytes — see __init__ note
            since = now - self._last_t.get(ip, 0.0)
            if not force and same and since < keepalive:
                return 0
            if not force and min_interval and since < min_interval:
                return 0
            self._send_razer(ip, base64.b64encode(self.frame_packet(send_colors)).decode())
            self._last_frame[ip] = colors   # true target — see __init__ note
            self._last_wire[ip] = send_colors
            self._last_fill[ip] = None   # a razer frame invalidates the whole-device cache
            self._last_fill_wire.pop(ip, None)
            self._last_t[ip] = now
        return 1

    def rearm(self, ip):
        """Forget an ip's razer-activation state so the next frame() redoes the full first-time
        activation (brightness pin → razer ON → settle → repaint). Called by the engine's strip
        watchdog when an armed strip was observed to drop and come back (power cycle / Wi-Fi
        drop) — its razer mode died with it, and blind periodic re-activation is not an option
        (it visibly blinks some SKUs mid-stream, see frame())."""
        with self._lock:
            self._razer_t.pop(ip, None)
            self._last_frame.pop(ip, None)
            self._last_wire.pop(ip, None)
            self._last_t.pop(ip, None)

    def razer_exit(self, ip):
        """Leave streaming mode (so colorwc works again) and forget razer state. Harmless if the
        strip was never in razer mode — used when a strip stops being driven per-segment (e.g. its
        SKU toggles out of sku_per_segment) and after scans as restart insurance (a server restart
        must not strand a strip ignoring colorwc)."""
        if ip is None:
            return
        with self._lock:
            self._send_razer(ip, self.RAZER_OFF_PT)
            self._razer_t.pop(ip, None)
            self._last_frame.pop(ip, None)
            self._last_wire.pop(ip, None)

    def invalidate(self, ip):
        """Forget all cached per-segment / whole-device state for an ip so the next send repaints
        it from scratch. Used when a strip stops being driven per-segment so a later return to
        strip mode can't be silently skipped by a stale dirty cache."""
        with self._lock:
            self._last_frame.pop(ip, None)
            self._last_fill.pop(ip, None)
            self._last_wire.pop(ip, None)
            self._last_fill_wire.pop(ip, None)
            self._last_t.pop(ip, None)

    def pulse_reassert(self, final=False):
        """Beat Light: nudge strips toward the current pulse_blend. Razer-frame strips are
        deliberately NOT resent mid-ramp — the 40 Hz flush loop re-derives every frame under the
        live blend by itself (frame()'s dirty check compares post-blend wire bytes), so an extra
        resend per blend step only pushed the frame rate past the hardware-proven 40 FPS (55+ fps
        with back-to-back sub-4ms doubles, measured — part of the packet-burst overload that made
        soft mode strobe; see GoveeDriver.pulse_reassert). Fills have no flush loop, so they're
        re-sent here through fill()'s own dirty check + rate cap. `final=True` (a ramp's last
        step, hard mode's edges) forces both paths so the peak/true-color restore lands
        immediately instead of waiting out a flush tick or a rate-cap window."""
        if final:
            for ip, colors in list(self._last_frame.items()):
                if colors:
                    self.frame(ip, colors, force=True)
        for ip, last in list(self._last_fill.items()):
            if last:
                r, g, b, on = last
                self.fill(ip, r, g, b, on, force=final)

_discovery_lock = threading.Lock()
_last_scan_devices: dict = {}  # {ip: sku} populated by each discover_govee call
_last_scan_ids: dict = {}      # {ip: govee_device_id} stable hardware ID, survives IP drift
_engine_ref = [None]           # set by main() once the engine exists; lets discover_govee reach it

def _rearm_all_strips(reason):
    """Best-effort: forget every strip's razer-activation state so the flush loop redoes the
    full first-time activation (brightness pin -> razer ON -> settle) on its very next frame.

    Why this exists: pairing a brand-new Govee device via the Govee app appears to trigger an
    account-wide LAN-control/streaming-session resync on Govee's side — every OTHER strip stays
    on Wi-Fi and keeps answering discovery probes throughout, so the engine's Wi-Fi-drop-based
    strip watchdog (_strip_watchdog_loop) never notices anything is wrong, yet the strips
    silently stop obeying frames (confirmed live 2026-07-16: tcpdump showed frames still
    streaming at 40Hz to every strip while none of them were lighting up; a full service
    restart — which wipes this same in-memory state — fixed it instantly). This re-triggers
    that same recovery automatically instead of requiring an SSH restart.

    Deliberately NOT a periodic/blind re-arm: a redundant razer-ON sent to an already-obeying
    strip visibly re-inits streaming mode on some SKUs (H61D3 blinked once per re-send, see
    StripDriver.frame). Only fires on the specific, rare event most likely to cause the
    account-wide resync — a genuinely new device IP showing up on the LAN — not on a timer."""
    engine = _engine_ref[0]
    if engine is None:
        return
    try:
        ips = list(engine.strips._razer_t)
    except Exception:
        return
    if not ips:
        return
    print(f"[Strips] {reason} — re-arming {len(ips)} strip(s) as a precaution")
    for ip in ips:
        engine.strips.rearm(ip)

# ── Bulb forensics (drop-cause diagnostics) ───────────────────────────────────
# Records what we SAY to each bulb (UDP packet rate) next to what the AP HEARS from
# it (SNR, Wi-Fi lease, association) — sampled every few seconds and flushed to disk
# — so when a bulb "falls off the Wi-Fi" we can reconstruct the seconds before the
# drop and tell WHY: a healthy SNR + high packet rate at the moment of the drop means
# WE flooded it (firmware/wifi-stack wedge); a decaying SNR means RF/interference.
# Pure instrumentation: never affects the show, and never raises — a diagnostic must
# not be able to crash the server. Exposed via GET /diag (JSON) and /diag?file=1 (raw).
DIAG_LOG = Path(__file__).parent / "bulb_diag.log"
DIAG_MAX_BYTES = 2_000_000           # rolling cap; keep the most-recent tail past this
DIAG_SAMPLE_S = 5.0                  # how often the sampler snapshots every bulb
_DIAG_LOCK = threading.Lock()
_TX_PKTS: dict = {}                  # ip -> cumulative UDP color packets we've sent it
_TX_LAST: dict = {}                  # ip -> "r,g,b" of the last packet sent
_DIAG_RING: deque = deque(maxlen=900)    # recent samples + events for GET /diag (~75 min)

def _diag_tx(ip, r, g, b):
    """Record one outbound UDP color packet to a bulb. Called from GoveeDriver on
    every actual sendto (after the dirty-check), so it measures the REAL on-wire rate
    — keepalives included, redundant sends excluded."""
    with _DIAG_LOCK:
        _TX_PKTS[ip] = _TX_PKTS.get(ip, 0) + 1
        _TX_LAST[ip] = f"{r},{g},{b}"

_TX_FAIL_LAST: dict = {}   # ip -> monotonic time of last TXFAIL record (rate-limit)
TX_FAIL_LOG_S = 5.0        # min gap between TXFAIL log entries per ip

def _diag_tx_fail(ip, kind, reason):
    """Record a UDP send that failed even after _sendto_safe's retry. Rate-limited per ip
    so a sustained outage doesn't spam the ring/log — first failure and periodic
    follow-ups land in GET /diag and the on-disk log."""
    now = time.monotonic()
    with _DIAG_LOCK:
        last = _TX_FAIL_LAST.get(ip, 0.0)
        if now - last < TX_FAIL_LOG_S:
            return
        _TX_FAIL_LAST[ip] = now
    _diag_record("TXFAIL", f"{ip} {kind}: {reason}", {"ip": ip, "kind": kind, "reason": reason})
    _tm_event("TXFAIL", f"{ip} {kind}: {reason}", sev=2)

def _diag_write(line):
    """Append one line to the on-disk forensic log; rotate at the cap; never raises."""
    try:
        if DIAG_LOG.exists() and DIAG_LOG.stat().st_size > DIAG_MAX_BYTES:
            tail = DIAG_LOG.read_bytes()[-(DIAG_MAX_BYTES // 2):]
            DIAG_LOG.write_bytes(tail)
        with open(DIAG_LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass

def _diag_record(kind, text, data=None, to_disk=True):
    """Push a structured entry to the /diag ring AND the on-disk log (durable backup
    that survives a restart / an offline period — no internet needed to write it).

    `to_disk=False` keeps it in the ring only. For anything that fires per BEAT — the router's
    storage is flash, and an open/append/close at 1-2 Hz all night is both a real cost on a MIPS
    core and avoidable wear. Ring-only records are still served by GET /diag (JSON); they just
    don't survive a restart, which is the correct trade for a trace you collect during a run."""
    ts = time.time()
    with _DIAG_LOCK:
        _DIAG_RING.append({"ts": ts, "kind": kind, "text": text, "data": data or {}})
    if to_disk:
        _diag_write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))} {kind} {text}")

# ── Session metrics ───────────────────────────────────────────────────────────
# A memory-only, fixed-size record of how this session has been running: one numeric sample
# per second plus discrete events (audio drops, stalls, slow scene switches, user actions),
# served to the UI's Health panel by GET /metrics. Reset on every restart by design — this
# answers "what broke during tonight's set", not "what happened last week".
#
# THIS CODE NEVER TOUCHES FLASH, and _tm_event deliberately has no disk code path at all —
# not even a to_disk=False call into _diag_record. That is not paranoia: temporary
# instrumentation that called _diag_record() at ~4Hz WITH its default to_disk=True once drove
# this router's load average to 23 and wedged the HTTP server in D-state I/O wait, and the fix
# could not be pushed over HTTP because /deploy was part of what had stopped answering
# (recovery needed SSH scp). A future edit can flip a default back; it cannot invent a code
# path that was never written. Keep it that way.
#
# It also keeps its own lock. _DIAG_LOCK is taken by _diag_tx on EVERY outbound packet, so
# sharing it would put telemetry bookkeeping behind the hottest lock in the program.
TM_SAMPLE_S = 1.0                 # audio backlog/shed move on ~1s timescales; finer buys nothing
TM_WINDOW_S = 6 * 3600            # default ring depth (see _metrics_init for the 12h upgrade)
TM_WINDOW_S_MAX = 12 * 3600
TM_WINDOW_MEM_KB = 40_000         # MemAvailable needed before taking the full 12h window
TM_EVENTS_MAX = 2000
TM_EVENT_GAP_S = 1.0              # default min gap between same-kind events (storms collapse)
TM_MAX_POINTS = 2000              # server-side decimation ceiling for a full history dump

# Series names, in payload order. All are already-computed numbers; this is plumbing, not
# new measurement — except frame_late_*/late_ms_max, see _PACE below.
TM_SERIES = (
    "cpu_load1", "proc_cpu_pct", "mem_avail_mb", "audio_backlog_s", "audio_shed_rate", "audio_skew",
    "audio_capture_busy", "audio_level", "frame_late_flush", "frame_late_pulse",
    "frame_late_scene", "late_ms_max", "tx_pps", "strip_fps", "flush_hz", "threads", "http_reqs",
    "state_build_ms", "scene_switch_ms", "sample_slip_ms",
    # Per-loop CPU, as a percent of one core. These are what turn "the process is at 112%"
    # into "and here is the loop responsible".
    "cpu_flush", "cpu_scene", "cpu_pulse", "cpu_roll",
)
# Series where a decimation bucket must report its MAX, not its mean: these are spike
# detectors, and averaging a 400ms stall across a 20-sample bucket erases the thing we
# built the panel to find.
TM_SERIES_MAX = frozenset((
    "audio_shed_rate", "frame_late_flush", "frame_late_pulse", "frame_late_scene",
    "late_ms_max", "state_build_ms", "scene_switch_ms", "sample_slip_ms",
))

# Diag kinds from the audio capture CHILD that belong on the timeline, and their severity.
# Everything else the child emits stays in _DIAG_RING only — this panel is for "what broke",
# not for the full DSP trace.
_TM_AUDIO_EVENT_KINDS = {
    "AUDIO-DROP": 3, "AUDIO-LAG": 3, "AUDIO-LAG-SNARE": 2, "AUDIO-WARMUP": 2,
    "AUDIO-ERR": 3, "AUDIO-HEAL": 1, "AUDIO-SILENCE": 1, "AUDIO-LOCK": 1,
}

# POST routes the action recorder skips, because they are already represented on the timeline
# as INTERVALS (a hold that lasts 20s must read as one bar, not as the 14 keepalive POSTs the
# browser happens to send during it — see set_highlight / _tapchase).
_TM_QUIET_ROUTES = frozenset(("/highlight", "/tapchase/start", "/tapchase/stop"))

_TM_LOCK = threading.Lock()
_TM_T0_MONO = time.monotonic()
_TM_T0_WALL = time.time()
_TM_EVENTS: deque = deque(maxlen=TM_EVENTS_MAX)
_TM_EVENT_LAST: dict = {}         # kind -> (t_rel, entry) for storm collapsing
_TM = None                        # the _SessionMetrics ring; None until _metrics_init()

# Lock-free counters written from hot paths. Plain int/float updates on a plain dict: a lost
# increment under the GIL is irrelevant, a lock in the 40Hz strip flush loop is not (I4).
# The frame_late_* ones are incremented ONLY inside branches that had already decided the tick
# was late, so the steady-state cost of this instrumentation is exactly zero.
_PACE = {
    "flush_late": 0, "pulse_late": 0, "scene_late": 0, "late_ms": 0.0,
    "http_reqs": 0, "state_build_ms": 0.0, "scene_switch_ms": 0.0, "flush_ticks": 0,
}

# Per-LOOP CPU attribution: name -> cumulative CPU seconds burned by that loop's own thread.
#
# proc_cpu_pct says the process is using 112% of a core; it cannot say WHICH loop. Reading
# /proc/<pid>/task/*/stat over SSH gets per-thread numbers but no names — CPython doesn't set
# OS thread names — so a hot thread can only be identified by guessing at creation order.
# CLOCK_THREAD_CPUTIME_ID answers it directly from inside the loop that owns the thread. It is
# a vDSO read (tens of ns), called once per iteration at 40-50Hz, so the instrument costs
# nothing measurable against what it measures.
_LOOP_CPU = {}


def _loop_cpu(name):
    """Stamp the calling thread's cumulative CPU against `name`. Call once per loop iteration."""
    try:
        _LOOP_CPU[name] = time.clock_gettime(time.CLOCK_THREAD_CPUTIME_ID)
    except (AttributeError, OSError):
        pass


def _tm_rel(now=None):
    """Seconds since telemetry start, on the MONOTONIC clock. Everything on the timeline uses
    this. _DIAG_RING uses time.time(), which is wrong here — the router's wall clock steps
    when NTP lands, and a timeline that jumps is worse than no timeline."""
    return (now if now is not None else time.monotonic()) - _TM_T0_MONO


def _tm_event(kind, text, sev=1, dur=0.0, gap=TM_EVENT_GAP_S):
    """Record one timeline event. Returns the entry (a LIST, so callers holding an open
    interval — a hold, a tapchase — can patch its duration in place when it ends).

    Never writes to disk. Never raises. See the module comment above for why both matter.

    A repeat of the same `kind` within `gap` seconds bumps the previous entry's count instead
    of appending, so a burst of 47 TXFAILs reads as one row saying x47 rather than flooding
    the ring and pushing out the events that explain it. Pass gap=0 for kinds where every
    occurrence is individually meaningful (actions, scene switches)."""
    t = _tm_rel()
    entry = [round(t, 3), kind, sev, text, dur, 1, 0]
    with _TM_LOCK:
        if gap > 0:
            prev = _TM_EVENT_LAST.get(kind)
            if prev is not None and t - prev[0] < gap:
                prev[1][5] += 1
                return prev[1]
        _TM_EVENTS.append(entry)
        _TM_EVENT_LAST[kind] = (t, entry)
    return entry


def _tm_close(entry, now=None):
    """Close an open interval event (hold, tapchase, mapping): stamp its real duration."""
    if entry is None:
        return
    entry[4] = round(max(0.0, _tm_rel(now) - entry[0]), 3)
    entry[6] = 0


class _SessionMetrics:
    """Fixed-size numeric history: one array.array('f') ring per series.

    Deliberately NOT a list of tuples or a deque of dicts. A boxed Python float costs ~24
    bytes plus an 8-byte pointer, so a full-window store built that way runs to several MB —
    on a box that was measured with 12-14MB of MemAvailable and no swap. array('f') is a flat
    4 bytes per value and its __setitem__ is a C-level store.

    There is no per-sample timestamp. Samples live on a fixed grid (t = i * sample_s); when
    the sampler thread can't run on time, that lateness is recorded AS A SERIES
    (sample_slip_ms) instead. That is both cheaper and strictly more useful: "the 1Hz sampler
    itself couldn't get scheduled" is the single best whole-box health signal available, and
    it tells the reader which seconds of every OTHER series to distrust."""

    def __init__(self, window_s, sample_s=TM_SAMPLE_S):
        self.sample_s = float(sample_s)
        self.n = max(60, int(window_s / self.sample_s))
        self.window_s = self.n * self.sample_s
        self.names = TM_SERIES
        # array * n allocates the whole ring once, up front, with no big temporary list —
        # important on a no-swap box where a late large allocation is an OOM, not a slowdown.
        self._buf = {name: array.array('f', [0.0]) * self.n for name in self.names}
        self.seq = 0          # total samples ever written; index = seq % n
        self._lock = threading.Lock()

    def bytes_used(self):
        return len(self.names) * self.n * 4

    def add_sample(self, vals):
        i = self.seq % self.n
        with self._lock:
            for name in self.names:
                v = vals.get(name)
                # -1.0 is the explicit "not available" marker (e.g. MemAvailable off Linux).
                # A None reaching array.__setitem__ raises, and an exception here would kill
                # the sampler thread and silently end telemetry for the session.
                self._buf[name][i] = float(v) if isinstance(v, (int, float)) else -1.0
            self.seq += 1

    def snapshot(self, since=0, max_points=TM_MAX_POINTS):
        """Samples with global index in [since, seq) — i.e. `since` is the first index the
        caller has NOT seen, which is exactly the `next` value handed back last time. Passing
        `next` straight back therefore yields no overlap and no gap.

        `since=0` means the whole ring: the only expensive call, and the only one decimated."""
        with self._lock:
            seq, n = self.seq, self.n
            first = max(int(since), seq - n, 0)
            count = seq - first
            if count <= 0:
                return {"first": seq, "next": seq, "stride": 1,
                        "series": {name: [] for name in self.names}}
            idx = [(first + k) % n for k in range(count)]
            raw = {name: [buf[j] for j in idx] for name, buf in self._buf.items()}
        stride = 1
        if count > max_points:
            stride = int(math.ceil(count / float(max_points)))
            for name in self.names:
                vals = raw[name]
                pick = max if name in TM_SERIES_MAX else (lambda b: sum(b) / len(b))
                raw[name] = [pick(vals[k:k + stride]) for k in range(0, count, stride)]
        return {"first": first, "next": seq, "stride": stride,
                "series": {k: [round(x, 4) for x in v] for k, v in raw.items()}}


def _metrics_init():
    """Allocate the ring, sized against real free memory.

    12h at 1Hz is 2.94MB across 17 series. The live rig was measured at 12-14MB MemAvailable
    with no swap, so taking a quarter of the headroom by default is not a reasonable thing to
    do to a machine that is also running the show — hence 6h (1.47MB) unless there is room to
    spare. The chosen window ships in every payload, so the UI never has to assume."""
    global _TM
    if _TM is not None:
        return _TM
    window = TM_WINDOW_S
    avail = _mem_available_kb()
    if avail is not None and avail >= TM_WINDOW_MEM_KB:
        window = TM_WINDOW_S_MAX
    _TM = _SessionMetrics(window)
    print("[metrics] session ring: %.0fh @ %.0fs, %d series, %.2f MB"
          % (_TM.window_s / 3600.0, _TM.sample_s, len(_TM.names),
             _TM.bytes_used() / 1048576.0))
    return _TM


def _metrics_sampler(engine):
    """One sample per second. Budget is under 1ms — getloadavg, one small procfs read, a
    handful of free shared-memory loads off the audio child's ctypes struct, and 17 array
    stores. Deliberately NOT merged into _diag_sampler, which runs at 5s and does per-bulb
    work: coupling them would either slow this to 5s or make that five times more expensive.

    Wrapped so that no single bad sample can end telemetry for the session."""
    at = engine.audio_tempo
    tx_prev = float(sum(_TX_PKTS.values()))
    strip_prev = float(_TX_STRIP_FRAMES)
    cpu_prev, wall_prev = time.process_time(), time.monotonic()
    loop_prev = dict(_LOOP_CPU)
    shed_prev = float(getattr(at, "shed_s", 0.0) or 0.0)
    next_tick = time.monotonic() + TM_SAMPLE_S
    while True:
        time.sleep(max(0.0, next_tick - time.monotonic()))
        now = time.monotonic()
        slip_ms = max(0.0, (now - next_tick) * 1000.0)
        next_tick += TM_SAMPLE_S
        if now - next_tick > TM_SAMPLE_S:      # fell more than a full period behind; re-anchor
            next_tick = now + TM_SAMPLE_S
        try:
            tx_now = float(sum(_TX_PKTS.values()))
            strip_now = float(_TX_STRIP_FRAMES)
            cpu_now, wall_now = time.process_time(), time.monotonic()
            loop_now = dict(_LOOP_CPU)
            wall_dt = max(1e-6, wall_now - wall_prev)

            def _loop_pct(name):
                a, b = loop_prev.get(name), loop_now.get(name)
                if a is None or b is None:
                    return 0.0
                # A scene thread is replaced on every switch, and its successor's clock starts
                # at 0 — so a negative delta means "new thread", not "negative CPU".
                return max(0.0, (b - a)) / wall_dt * 100.0
            shed_now = float(getattr(at, "shed_s", 0.0) or 0.0)
            mem_kb = _mem_available_kb()
            # Read-and-zero: each sample reports the interval since the last one.
            pace = dict(_PACE)
            _PACE["flush_late"] = _PACE["pulse_late"] = _PACE["scene_late"] = 0
            _PACE["late_ms"] = 0.0
            _PACE["http_reqs"] = 0
            _PACE["state_build_ms"] = 0.0
            _PACE["scene_switch_ms"] = 0.0
            _PACE["flush_ticks"] = 0
            _TM.add_sample({
                "cpu_load1": os.getloadavg()[0],
                # THIS process's own CPU, as a percent of one core. cpu_load1 is a 1-minute
                # average and physically cannot respond inside a 10-20s test phase — measured
                # during bring-up, it reported a difference between phases that was really
                # just the tail of the previous one. Anything asking "did that gesture cost
                # CPU?" must read this series, not load1.
                "proc_cpu_pct": 100.0 * (cpu_now - cpu_prev) / max(1e-6, wall_now - wall_prev),
                "mem_avail_mb": (mem_kb / 1024.0) if mem_kb is not None else -1.0,
                "audio_backlog_s": getattr(at, "backlog_s", 0.0),
                # A RATE, not the cumulative counter: seconds of audio dropped per second is
                # the number that plots meaningfully and reads as "are we losing audio NOW".
                "audio_shed_rate": max(0.0, shed_now - shed_prev) / TM_SAMPLE_S,
                "audio_skew": getattr(at, "clock_skew", 0.0),
                "audio_capture_busy": getattr(at, "_capture_busy_s", 0.0),
                "audio_level": getattr(at, "level", 0.0),
                "frame_late_flush": pace["flush_late"],
                "frame_late_pulse": pace["pulse_late"],
                "frame_late_scene": pace["scene_late"],
                "late_ms_max": pace["late_ms"],
                "tx_pps": max(0.0, tx_now - tx_prev) / TM_SAMPLE_S,
                # Strip frames/sec, kept separate from bulb packets: this is the one that
                # should step up when a hold lands on a scene whose per-frame randomness
                # defeats StripDriver's unchanged-frame throttle.
                "strip_fps": max(0.0, strip_now - strip_prev) / TM_SAMPLE_S,
                "flush_hz": pace["flush_ticks"] / TM_SAMPLE_S,
                "threads": threading.active_count(),
                "http_reqs": pace["http_reqs"],
                "state_build_ms": pace["state_build_ms"],
                "scene_switch_ms": pace["scene_switch_ms"],
                "sample_slip_ms": slip_ms,
                "cpu_flush": _loop_pct("flush"),
                "cpu_scene": _loop_pct("scene"),
                "cpu_pulse": _loop_pct("pulse"),
                "cpu_roll": _loop_pct("roll"),
            })
            tx_prev, strip_prev, shed_prev = tx_now, strip_now, shed_now
            cpu_prev, wall_prev = cpu_now, wall_now
            loop_prev = loop_now
        except Exception:
            pass


def _metrics_payload(since=0, events_only=False):
    """The GET /metrics body. Incremental by default — at 1Hz sampling and a 2s poll this is
    two samples of 17 floats, regardless of how deep the ring is."""
    now = time.monotonic()
    out = {
        "t0_wall": round(_TM_T0_WALL, 3),
        "now_rel": round(_tm_rel(now), 3),
        "uptime_s": round(_tm_rel(now), 1),
        "sample_s": _TM.sample_s if _TM else TM_SAMPLE_S,
        "window_s": _TM.window_s if _TM else TM_WINDOW_S,
        "names": list(TM_SERIES),
        "sim_devices": bool(_SIM_WIRE),
    }
    with _TM_LOCK:
        # Open intervals are serialized with their duration SO FAR, flagged so the UI can
        # draw them as still running rather than as a finished bar of the wrong length.
        events = []
        for e in _TM_EVENTS:
            if e[6]:
                events.append(e[:4] + [round(max(0.0, _tm_rel(now) - e[0]), 3), e[5], 1])
            else:
                events.append(list(e))
    out["events"] = events
    if not events_only and _TM is not None:
        out.update(_TM.snapshot(since))
    return out


def _diag_bulb_trend(ip, n=8):
    """Compact 'last n samples' trend for one bulb pulled from the ring: SNR history
    and packets/sec history. Lets a DROP line carry its own before-picture."""
    snrs, pps = [], []
    with _DIAG_LOCK:
        for e in list(_DIAG_RING)[-80:]:
            if e.get("kind") != "SAMPLE":
                continue
            b = e.get("data", {}).get("bulbs", {}).get(ip)
            if not b:
                continue
            snrs.append(b.get("snr"))
            pps.append(b.get("pps"))
    snrs, pps = snrs[-n:], pps[-n:]
    fmt = lambda xs: "→".join("?" if x is None else str(x) for x in xs) or "—"
    return f"snr[{fmt(snrs)}] tx/s[{fmt(pps)}]"

def _ip_to_mac():
    """ip -> mac, from DHCP leases first then the ARP table — so we can still name a
    bulb that answers LAN while holding no current lease (a key drop signature)."""
    m = {ip: mac for mac, ip in _dhcp_leases()}
    try:
        with open("/proc/net/arp") as f:
            for line in f:
                p = line.split()
                if len(p) >= 4 and p[2] == "0x2" and not p[0].startswith("127."):
                    m.setdefault(p[0], p[3].lower())
    except OSError:
        pass
    return m

def _net_snapshot():
    """Router-only ground truth of who is ACTUALLY on the AP: DHCP leases, the LAN
    ARP table, and the association list of EVERY wifi interface. Explains a bulb that
    answers LAN but shows no lease/SNR — associated to a different radio, a static IP,
    or only a stale ARP entry. Read-only; adds no 2.4 GHz traffic of its own."""
    snap = {"on_router": _on_router(), "leases": [], "arp": [], "wifi": {}, "ifaces": []}
    if not _on_router():
        return snap
    snap["leases"] = [{"mac": m, "ip": ip} for m, ip in _dhcp_leases()]
    try:
        with open("/proc/net/arp") as f:
            for line in list(f)[1:]:
                p = line.split()
                if len(p) >= 6 and p[0].startswith("192.168.8."):
                    snap["arp"].append({"ip": p[0], "flags": p[2],
                                        "mac": p[3].lower(), "dev": p[-1]})
    except OSError:
        pass
    try:
        out = subprocess.check_output(["iwinfo"], universal_newlines=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
        ifaces = re.findall(r'^(\S+)\s+ESSID', out, re.MULTILINE)
    except (OSError, subprocess.SubprocessError):
        ifaces = []
    snap["ifaces"] = ifaces or [_wifi_iface()]
    for ifc in snap["ifaces"]:
        try:
            al = subprocess.check_output(["iwinfo", ifc, "assoclist"],
                                         universal_newlines=True,
                                         stderr=subprocess.DEVNULL, timeout=5)
            snap["wifi"][ifc] = [m.lower() for m in
                                 re.findall(r'^([0-9A-Fa-f:]{17})', al, re.MULTILINE)]
        except (OSError, subprocess.SubprocessError):
            snap["wifi"][ifc] = []
    return snap

def _ap_log_for_mac(mac, lines=400):
    """Router-only: pull recent hostapd/kernel log lines mentioning a bulb's MAC
    (deauth/disassoc reason codes, auth failures) — the AP's side of the story when
    a bulb drops. Empty off-router or on error."""
    if not mac or not _on_router():
        return []
    try:
        out = subprocess.check_output(["logread", "-l", str(lines)],
                                      universal_newlines=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    m = mac.lower()
    return [ln.strip() for ln in out.splitlines() if m in ln.lower()][-12:]

def _iface_broadcasts():
    """Return list of (src_ip, broadcast_ip) for all active non-loopback IPv4 interfaces."""
    results = []
    try:
        out = subprocess.check_output(['ip', 'addr', 'show'], universal_newlines=True,
                                      stderr=subprocess.DEVNULL)
        for m in re.finditer(r'inet (\d+\.\d+\.\d+\.\d+)/\d+ brd (\d+\.\d+\.\d+\.\d+)', out):
            src, brd = m.group(1), m.group(2)
            if not src.startswith('127.'):
                results.append((src, brd))
    except Exception:
        pass
    if not results:
        # macOS fallback
        try:
            out = subprocess.check_output(['ifconfig'], universal_newlines=True,
                                          stderr=subprocess.DEVNULL)
            for m in re.finditer(r'inet (\d+\.\d+\.\d+\.\d+).*broadcast (\d+\.\d+\.\d+\.\d+)', out):
                src, brd = m.group(1), m.group(2)
                if not src.startswith('127.'):
                    results.append((src, brd))
        except Exception:
            pass
    if not results:
        results.append(('', '255.255.255.255'))
    return results

def _lan_iface():
    """Return (src_ip, broadcast_ip, prefix) for the travel router LAN interface
    (br-lan on the GL.iNet router), or None when it can't be found (e.g. running
    off-router in dev). Used to scope discovery to the LAN so we never broadcast
    to, grab, or spray bulbs on the WAN/house side. `prefix` is e.g. "192.168.8.".
    Honors settings.lan_iface (default "br-lan")."""
    name = load_settings().get('lan_iface', 'br-lan')
    try:
        out = subprocess.check_output(['ip', 'addr', 'show', name],
                                      universal_newlines=True, stderr=subprocess.DEVNULL)
        m = re.search(r'inet (\d+\.\d+\.\d+\.\d+)/\d+ brd (\d+\.\d+\.\d+\.\d+)', out)
        if m:
            src, brd = m.group(1), m.group(2)
            return src, brd, src.rsplit('.', 1)[0] + '.'
    except Exception:
        pass
    return None

def _bridge_iface_prefixes(name=None):
    """Auto-detect the subnet(s) of the router's wireless-uplink interface — the "bridge" to
    whatever other wifi its Govee bulbs happen to live on (a different venue's home network,
    someone else's router, etc.) — as dotted-octet prefixes discover_govee() already understands
    (e.g. ["192.168.68.", "192.168.69."] for a /22). No one has to type a subnet in: this reads
    the interface's live IP/CIDR instead. Honors settings.bridge_iface (default "wlan-sta0", the
    GL.iNet client-mode radio). Returns [] if that interface doesn't exist/isn't up (no bridge
    right now, or running off-router in dev) or spans wider than a /16 (almost certainly not a
    home LAN — bail rather than accidentally scanning a huge range)."""
    name = name or load_settings().get('bridge_iface', 'wlan-sta0')
    try:
        out = subprocess.check_output(['ip', '-4', 'addr', 'show', name],
                                      universal_newlines=True, stderr=subprocess.DEVNULL)
        m = re.search(r'inet (\d+\.\d+\.\d+\.\d+)/(\d+)', out)
        if not m:
            return []
        ip_str, bits = m.group(1), int(m.group(2))
        if bits < 16:
            return []
        if bits >= 24:
            return ['.'.join(ip_str.split('.')[:3]) + '.']
        net = ipaddress.ip_network(f"{ip_str}/{bits}", strict=False)
        prefixes = []
        cur = int(net.network_address)
        last = int(net.broadcast_address)
        while cur <= last:
            prefixes.append('.'.join(str(ipaddress.ip_address(cur)).split('.')[:3]) + '.')
            cur += 256
        return prefixes
    except Exception:
        return []

def _ensure_bridge_prefixes_detected():
    """Merge any newly-detected bridge subnet (see _bridge_iface_prefixes) into
    settings.bridge_prefixes so a router freshly bridged to a different wifi — a new venue, a
    friend's network — gets its bulbs found on the next Map session without anyone typing a
    subnet in by hand. Call at the start of a mapping session. No-op (no extra write) if nothing
    new was detected."""
    detected = _bridge_iface_prefixes()
    if not detected:
        return
    existing = [p for p in load_settings().get('bridge_prefixes', ["192.168.68."]) if p]
    new = [p for p in detected if p not in existing]
    if not new:
        return
    print(f"[Map] Detected new bridge subnet(s) {new} — adding to bridge_prefixes")
    def _merge(data):
        data['bridge_prefixes'] = existing + new
    mutate_settings(_merge)

def _arp_ips():
    """Return IPs of complete ARP entries (flags=0x2) — recently-seen LAN devices."""
    ips = []
    try:
        with open('/proc/net/arp') as f:
            for line in f:
                parts = line.split()
                # Format: IP HW_type Flags HW_addr Mask Device
                if len(parts) >= 6 and parts[2] == '0x2' and not parts[0].startswith('127.'):
                    ips.append(parts[0])
    except Exception:
        pass
    return ips

DHCP_LEASES = "/tmp/dhcp.leases"

def _dhcp_leases():
    """Return list of (mac_lower, ip) from the router's DHCP lease file.
    Empty off-router (file absent)."""
    out = []
    try:
        with open(DHCP_LEASES) as f:
            for line in f:
                p = line.split()
                if len(p) >= 3:
                    out.append((p[1].lower(), p[2]))
    except OSError:
        pass
    return out

def govee_lan_off(discovered_ips):
    """Govee bulbs that hold a DHCP lease (on Wi-Fi) but did NOT answer the LAN
    scan — i.e. LAN Control is turned off in the Govee app. Bulbs are identified
    by MAC OUI prefix from settings.govee_ouis (default 5c:e7:53). Returns a list
    of {"ip", "mac"}. Empty when off-router or when no OUIs configured."""
    ouis = [o.lower() for o in load_settings().get('govee_ouis', ['5c:e7:53'])]
    if not ouis:
        return []
    on_lan = set(discovered_ips or [])
    seen, result = set(), []
    for mac, ip in _dhcp_leases():
        if ip in on_lan or ip in seen:
            continue
        if any(mac.startswith(o) for o in ouis):
            seen.add(ip)
            result.append({"ip": ip, "mac": mac})
    return result

def _wifi_iface():
    """The AP's 2.4 GHz interface for signal readings (override settings.wifi_iface)."""
    return load_settings().get('wifi_iface', 'wlan0')

# First line of each station block in `iwinfo <iface> assoclist`, e.g.
#   5C:E7:53:FA:5D:14  -58 dBm / -82 dBm (SNR 24)  4000 ms ago
_ASSOC_RE = re.compile(
    r'^([0-9A-Fa-f:]{17})\s+(-?\d+)\s*dBm\s*/\s*(-?\d+)\s*dBm(?:\s*\(SNR\s*(\d+)\))?',
    re.MULTILINE)

def read_wifi_signal(iface=None):
    """Return {mac_lower: snr_db} from the AP's station table. SNR is the margin
    above the noise floor (signal - noise) — our "signal level". Reads the AP's
    existing association list, so it adds NO 2.4 GHz traffic. Empty off-router
    (iwinfo absent) or on error."""
    iface = iface or _wifi_iface()
    try:
        out = subprocess.check_output(['iwinfo', iface, 'assoclist'],
                                      universal_newlines=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {}
    sig = {}
    for mac, signal_dbm, noise_dbm, snr in _ASSOC_RE.findall(out):
        try:
            snr_db = int(snr) if snr else int(signal_dbm) - int(noise_dbm)
        except ValueError:
            continue
        sig[mac.lower()] = snr_db
    return sig

def discover_govee(timeout=3.0, hint_ips=None, on_found=None, broadcast=True):
    """Discover Govee bulbs on the travel router LAN via UDP scan. Returns list of IPs.
    hint_ips: previously known IPs to unicast in addition to the broadcast/ARP scan.
    on_found: optional callback(count) called each time a new bulb is found.
    broadcast: when False, skip the broadcast sweep + ARP probe and only unicast the
        hint_ips (a light, targeted health check — far less 2.4 GHz traffic).
    Scoped to the LAN subnet (br-lan) when it can be identified, so it never finds,
    probes, or accepts WAN/house bulbs — EXCEPT subnets opted in via settings.bridge_prefixes
    (e.g. ["192.168.68."]), which are swept and accepted too (for lights reachable across a
    bridge). Serialized via _discovery_lock to prevent port 4002 conflicts. Filters by
    sku_whitelist from settings.json when non-empty."""
    global _last_scan_devices, _last_scan_ids
    SCAN_MSG = json.dumps({"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}).encode()
    whitelist = load_settings().get('sku_whitelist', [])
    ips_before_scan = set(_last_scan_devices.keys())
    found = []
    if not _discovery_lock.acquire(timeout=5.0):
        print("  Discovery skipped — another scan in progress.")
        return found
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except AttributeError:
            pass
        sock.settimeout(0.3)
        sock.bind(('', 4002))

        # LAN scoping: when we can identify br-lan, broadcast ONLY there and accept
        # only responders on its subnet — never the WAN/house side. Off-router (dev)
        # `lan` is None and we fall back to all-interface behavior.
        # Bridge support: settings.bridge_prefixes (e.g. ["192.168.68."]) opt-in extra
        # subnets reachable across a wireless/physical bridge — discovery also sweeps and
        # accepts those, so a known light on the home net (e.g. the LED strip) is reachable
        # while the default guard still blocks every OTHER off-LAN bulb.
        lan = _lan_iface()
        lan_prefix = lan[2] if lan else None
        # Default covers the Venue B bridge subnet even if settings.json is missing/fresh
        # (e.g. after a router firmware reset wipes it) — settings.json can still override.
        bridge_prefixes = [p for p in load_settings().get('bridge_prefixes', ["192.168.68."]) if p]
        # The set of subnet prefixes we'll broadcast to / accept responders from. Empty only
        # off-router with no bridge configured → no filter (dev: accept all).
        allowed_prefixes = ([lan_prefix] if lan_prefix else []) + bridge_prefixes

        # Broadcast sweep (skipped for a targeted health check)
        if broadcast:
            bcasts = [(lan[0], lan[1])] if lan else _iface_broadcasts()
            # Extend the sweep to each bridged subnet via the local interface that lives on it
            # (e.g. the router's WAN address on the home net), so a directed broadcast actually
            # reaches that segment instead of only br-lan.
            if bridge_prefixes:
                for src_ip, brd_ip in _iface_broadcasts():
                    if any(src_ip.startswith(p) for p in bridge_prefixes) \
                            and (src_ip, brd_ip) not in bcasts:
                        bcasts.append((src_ip, brd_ip))
            for src_ip, brd_ip in bcasts:
                try:
                    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    if src_ip:
                        tx.bind((src_ip, 0))
                    tx.sendto(SCAN_MSG, (brd_ip, 4001))
                    tx.close()
                except OSError:
                    pass

        # Unicast targets: known IPs always; ARP-cached LAN devices only on a full
        # scan. Filter to the LAN subnet so we never probe WAN/house bulbs.
        unicast_targets = set(_arp_ips()) if broadcast else set()
        if hint_ips:
            unicast_targets.update(hint_ips)
        if allowed_prefixes:
            unicast_targets = {ip for ip in unicast_targets
                               if any(ip.startswith(p) for p in allowed_prefixes)}
        for ip in unicast_targets:
            try:
                tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                tx.sendto(SCAN_MSG, (ip, 4001))
                tx.close()
            except OSError:
                pass

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
                try:
                    msg_data = json.loads(data).get('msg', {}).get('data', {})
                    ip = msg_data.get('ip', addr[0])
                    sku = msg_data.get('sku', '')
                    device_id = msg_data.get('device', '')
                except (json.JSONDecodeError, KeyError):
                    ip = addr[0]
                    sku = ''
                    device_id = ''
                if allowed_prefixes and not any(ip.startswith(p) for p in allowed_prefixes):
                    continue  # ignore WAN/house responders outside the LAN + bridged subnets
                if ip not in found:
                    _last_scan_devices[ip] = sku
                    if device_id:
                        _last_scan_ids[ip] = device_id
                    # Bridged-subnet responders bypass sku_whitelist: bridge_prefixes is
                    # itself an opt-in list of trusted subnets, and each bulb there only
                    # answers because its owner explicitly flipped LAN Control on for it
                    # in the Govee app — that's the real gate, not the SKU. Without this,
                    # every newly-added bridged bulb model needs a manual whitelist edit
                    # before mapping can see it. The local LAN side keeps the SKU filter
                    # (any device can join that wifi, so it's the only real guard there).
                    is_bridged = bool(bridge_prefixes) and any(ip.startswith(p) for p in bridge_prefixes)
                    if whitelist and sku and sku not in whitelist and not is_bridged:
                        pass  # filtered out by whitelist
                    else:
                        found.append(ip)
                        if on_found:
                            on_found(len(found))
            except socket.timeout:
                pass  # keep polling until deadline
        sock.close()
    except OSError as e:
        print("  Discovery error: {}".format(e))
    finally:
        _discovery_lock.release()
    # Plug-and-play: resolve the segment count for any SKU we've never seen, so a brand-new
    # strip/multi-zone device integrates itself (zero-touch with a Govee API key; else it stays
    # a safe single-zone flood until manually set). Best-effort + backgrounded — never blocks.
    try:
        _resolve_unknown_segments([_last_scan_devices.get(ip, "") for ip in found])
    except Exception:
        pass
    # A brand-new device IP showing up (not just a new SKU — a second device of an already-known
    # SKU counts too) on a real broadcast sweep is the best available proxy for "something was
    # just paired via the Govee app", the event that appears to silently knock every OTHER strip
    # out of streaming mode. Skip the very first scan of a fresh process (ips_before_scan empty)
    # so a normal startup never triggers a pointless rearm of not-yet-armed strips.
    if broadcast and ips_before_scan:
        new_ips = [ip for ip in found if ip not in ips_before_scan]
        if new_ips:
            try:
                _rearm_all_strips(f"new device(s) joined LAN: {new_ips}")
            except Exception:
                pass
    return found


# ── Self-supervision & crash instrumentation ───────────────────────────────────
# A dead lighting server means host.local returns 502 mid-show. Two safeguards:
#   1) procd must never permanently give up respawning us (init.d retry=0). We
#      patch the live init script so this lands without re-running setup.sh / SSH.
#   2) when the process *does* die, record WHY (traceback, or kernel OOM-kill) so
#      the next start can surface it on /state — diagnosable remotely, no SSH.

CRASH_LOG   = Path(__file__).parent / "crash.log"
INIT_SCRIPT = "/etc/init.d/stage_lighting"
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ")
_LAST_EXIT = {"ts": None, "reason": None, "detail": None, "oom": False, "restarts": 0}

def _on_router():
    """True only on the OpenWrt router (root + procd init present). Everything
    that touches /etc or the kernel log no-ops on the dev Mac."""
    try:
        return sys.platform != "darwin" and os.geteuid() == 0 and os.path.isdir("/etc/init.d")
    except (AttributeError, OSError):
        return False

def _mem_available_kb():
    """/proc/meminfo's MemAvailable (kernel's own free+reclaimable estimate — a better OOM-risk
    signal than raw MemFree, same number `free` shows as available). Added after finding this
    router's OOM-killer had been firing across restarts with no way to see memory pressure over
    HTTP — only via SSH, which is exactly what stops responding under the load we're trying to
    diagnose. Returns None if unreadable (non-Linux dev machine, permissions)."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None

def _stage_lighting_process_count():
    """How many /proc entries are actually running this script — should be exactly 2 (this
    process + its one audio-capture child) once fully started. A count of 3+ is the direct,
    HTTP-visible signature of the start()/_watchdog() race that used to double-spawn the audio
    capture child on every boot (see AudioTempoDetector.start(), [[audio-capture-double-spawn-
    race-fixed]] — already fixed). NOT cheap on this router despite the old assumption here:
    listing /proc and opening every PID's cmdline measured ~180-320ms live (once 1044ms) — the
    same category of mistake as StripDriver's old "iwinfo is local/free" comment. Called from
    SceneEngine._signal_monitor at its own slow cadence, cached in engine._cached_proc_count;
    /state reads the cache instead of calling this inline."""
    n = 0
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as f:
                    if b"stage_lighting.py" in f.read():
                        n += 1
            except OSError:
                continue
    except OSError:
        return None
    return n


def _crash_log(line):
    """Append a timestamped record to the crash log; never raises. A record's
    first line carries the timestamp; embedded newlines (tracebacks) do not."""
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(CRASH_LOG, "a") as f:
            f.write(f"{ts} {line}\n")
    except OSError:
        pass
    _refresh_last_exit()

def _refresh_last_exit():
    """Parse the crash log into the cached /state.last_exit summary. Called only
    when something is logged (not on every poll), so it's cheap."""
    try:
        text = CRASH_LOG.read_text()
    except OSError:
        return
    records, cur = [], None
    for ln in text.splitlines():
        if _TS_RE.match(ln):
            if cur is not None:
                records.append(cur)
            cur = ln
        elif cur is not None:
            cur += "\n" + ln
    if cur is not None:
        records.append(cur)
    _LAST_EXIT["restarts"] = sum(1 for r in records if r[20:].startswith("STARTED"))
    _LAST_EXIT.update({"ts": None, "reason": None, "detail": None, "oom": False})
    # Only genuine failures count — STARTED and informational records (e.g. the
    # init.d patch note) must never mask the real last crash.
    FAIL = ("EXIT", "THREAD-DEATH", "OOM")
    for r in reversed(records):           # most recent failure wins
        body = r[20:]
        if not body.startswith(FAIL):
            continue
        _LAST_EXIT["ts"]     = r[:19]
        _LAST_EXIT["oom"]    = body.startswith("OOM")
        _LAST_EXIT["reason"] = body.split("\n", 1)[0][:200]
        _LAST_EXIT["detail"] = "\n".join(r.splitlines()[-12:])[-1200:]
        break

def _read_recent_oom():
    """Look for a recent kernel OOM-kill of our python process. An OOM SIGKILL
    leaves no Python traceback, so this is the only way to confirm it. Router-only.
    Decodes with errors='replace' — kernel logs carry non-UTF-8 bytes — and never
    raises, so a diagnostic can never take down the server it's diagnosing."""
    if not _on_router():
        return None
    for cmd in (["logread"], ["dmesg"]):
        try:
            out = subprocess.check_output(cmd, text=True, errors="replace",
                                          stderr=subprocess.DEVNULL, timeout=5)
            hits = [ln for ln in out.splitlines()
                    if "Out of memory" in ln
                    or ("Killed process" in ln and "python" in ln.lower())]
            if hits:
                return hits[-1].strip()[:300]
        except Exception:
            continue
    return None

def _install_crash_hooks():
    """Capture fatal exceptions to the crash log. Daemon-thread deaths are
    otherwise completely silent, which hides slow failures that precede a crash."""
    import traceback as _tb
    _prev = sys.excepthook
    def _sys_hook(et, ev, tb):
        if et is not KeyboardInterrupt:
            _crash_log("EXIT main-thread exception\n"
                       + "".join(_tb.format_exception(et, ev, tb)).rstrip())
        _prev(et, ev, tb)
    sys.excepthook = _sys_hook
    def _thread_hook(args):
        if args.exc_type not in (SystemExit, KeyboardInterrupt):
            _crash_log(f"THREAD-DEATH {args.thread.name}\n"
                       + "".join(_tb.format_exception(
                           args.exc_type, args.exc_value, args.exc_traceback)).rstrip())
    try:
        threading.excepthook = _thread_hook   # Python 3.8+
    except (AttributeError, TypeError):
        pass

def _ensure_supervision():
    """Make procd respawn us forever (retry=0) instead of giving up after 5
    crashes. Patches the live init script in place; no-op off-router or if already
    patched. Takes effect on the next service restart/reboot."""
    if not _on_router():
        return
    try:
        with open(INIT_SCRIPT) as f:
            content = f.read()
    except OSError:
        return
    if "respawn_retry:-5" not in content:
        return
    try:
        with open(INIT_SCRIPT, "w") as f:
            f.write(content.replace("respawn_retry:-5", "respawn_retry:-0"))
        _crash_log("init.d patched: procd respawn retry 5 -> 0 (never give up)")
    except OSError:
        pass

def record_startup():
    """Note this start, then scan for prior-death OOM evidence OFF the critical
    path. The OOM scan shells out to logread/dmesg (slow, and historically the
    one place that could raise) — never let it delay or break the HTTP bind."""
    _crash_log(f"STARTED pid={os.getpid()}")
    def _scan():
        try:
            oom = _read_recent_oom()
            if oom:
                _crash_log(f"OOM prior-death? {oom}")
        except Exception:
            pass
    threading.Thread(target=_scan, daemon=True).start()


# ── Secrets (gitignored, must exist identically on both the router and the Mac —
# the router has been fully wiped before, so this file's the recovery artifact,
# not something regenerated) ────────────────────────────────────────────────────

SECRETS_PATH = Path(__file__).parent / "secrets.local.json"

def _load_secrets():
    try:
        return json.loads(SECRETS_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {}

_SECRETS = _load_secrets()
# Gates /deploy (arbitrary-code-push) and /diag (info leak) — the only two routes
# the live iPad UI never calls, so gating them can't brick control mid-event.
# Missing token = fail closed (both routes 401) rather than fail open.
DEPLOY_AUTH_TOKEN = _SECRETS.get("deploy_auth_token", "")

def _check_deploy_auth(handler):
    if not DEPLOY_AUTH_TOKEN:
        return False
    token = handler.headers.get("X-Auth-Token", "")
    if not token:
        m = re.search(r"[?&]key=([^&]+)", handler.path)
        token = m.group(1) if m else ""
    return hmac.compare_digest(token, DEPLOY_AUTH_TOKEN)


# ── Settings Persistence ───────────────────────────────────────────────────────

SETTINGS_PATH = Path(__file__).parent / "settings.json"

# Serializes every read-modify-write of settings.json so concurrent savers
# (light_map vs. presets) can't clobber each other's keys.
_settings_write_lock = threading.Lock()
_presets_timer = None
_presets_timer_lock = threading.Lock()

def load_settings():
    """Load persisted light_map from disk."""
    try:
        return json.loads(SETTINGS_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

def _write_settings_durably(data):
    """Persist settings so they survive a HARD power-cut, not just a graceful restart.

    A plain write_text() leaves the data in the router's page cache; on a power yank
    (e.g. cycling the modem/power strip) the unflushed write is lost and the bulbs come
    back with default speeds/drifts — even though a graceful os.execv restart kept them.
    Fix: write a temp file, fsync it, atomically rename over the real file, then fsync
    the directory so the rename itself is durable on flash."""
    tmp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
    with open(tmp, "w") as f:
        f.write(json.dumps(data, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, SETTINGS_PATH)
    dfd = os.open(str(SETTINGS_PATH.parent), os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)

def save_settings(light_map):
    """Persist light_map to disk, preserving other settings keys."""
    def _write():
        try:
            with _settings_write_lock:
                try:
                    data = json.loads(SETTINGS_PATH.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                data['light_map'] = light_map
                _write_settings_durably(data)
        except OSError as e:
            print(f"[settings] Save failed: {e}")
    threading.Thread(target=_write, daemon=True).start()

def save_presets(scene_speeds, scene_drifts, delay=10.0):
    """Debounced persist of per-scene speed/drift presets. Rapid slider moves
    coalesce into a single write ~delay seconds after the last change, so the
    last value always wins and the mixer comes back with your tuned presets."""
    global _presets_timer
    speeds = dict(scene_speeds)
    drifts = dict(scene_drifts)

    def _write():
        try:
            with _settings_write_lock:
                try:
                    data = json.loads(SETTINGS_PATH.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                data['scene_speeds'] = speeds
                data['scene_drifts'] = drifts
                _write_settings_durably(data)
        except OSError as e:
            print(f"[settings] Preset save failed: {e}")

    with _presets_timer_lock:
        if _presets_timer is not None:
            _presets_timer.cancel()
        _presets_timer = threading.Timer(delay, _write)
        _presets_timer.daemon = True
        _presets_timer.start()

def save_brightness(bri_min_strip, bri_max_strip, bri_min_bulb, bri_max_bulb):
    """Persist both brightness windows (strip + bulb, split 2026-09) as top-level settings
    keys. Infrequent (a knob you set occasionally), so write straight through on a daemon
    thread — durable, same fsync path as the presets."""
    bmin_s, bmax_s = float(bri_min_strip), float(bri_max_strip)
    bmin_b, bmax_b = float(bri_min_bulb), float(bri_max_bulb)

    def _write():
        try:
            with _settings_write_lock:
                try:
                    data = json.loads(SETTINGS_PATH.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                data['bri_min_strip'] = bmin_s
                data['bri_max_strip'] = bmax_s
                data['bri_min_bulb'] = bmin_b
                data['bri_max_bulb'] = bmax_b
                # Legacy shared keys removed on write now that the two are independent — leaving
                # them would let a future downgrade/rollback read stale, pre-split values.
                data.pop('bri_min', None)
                data.pop('bri_max', None)
                _write_settings_durably(data)
        except OSError as e:
            print(f"[settings] Brightness save failed: {e}")
    threading.Thread(target=_write, daemon=True).start()


def mutate_settings(fn):
    """Locked, durable, SYNCHRONOUS read-modify-write of settings.json: `fn(data)` mutates the
    loaded dict in place. Use this (not a bare read + write_text) for any handler that edits the
    file and then acts on the result — it takes _settings_write_lock so a concurrent debounced
    save_presets/save_brightness can't clobber the keys we just merged, and it fsyncs so the edit
    survives a power-cut like every other saver."""
    with _settings_write_lock:
        try:
            data = json.loads(SETTINGS_PATH.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        fn(data)
        _write_settings_durably(data)


# Keys that older builds wrote but nothing reads any more. Pruned once at startup so the file
# describes exactly the state we actually keep — no fossils. Add to this list when a persisted
# feature is removed (send_hz died with the Send knob; sawtooth_on died when the sawtooth
# brightness envelope became unconditional).
DEAD_SETTINGS_KEYS = ("send_hz", "sawtooth_on")


def prune_dead_settings():
    """Drop DEAD_SETTINGS_KEYS from settings.json if present. Returns the list pruned."""
    found = [k for k in DEAD_SETTINGS_KEYS if k in load_settings()]
    if found:
        def _drop(data):
            for k in found:
                data.pop(k, None)
        mutate_settings(_drop)
    return found


def save_settings_keys(**kwargs):
    """Durably persist arbitrary top-level settings keys (merged into the existing file) on a
    daemon thread. Used for the stage-map config (row_layout, row_variant, grid_cols) so every
    device that reads /state — or rejoins mid-show — sees the same calibrated grid."""
    def _write():
        try:
            with _settings_write_lock:
                try:
                    data = json.loads(SETTINGS_PATH.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                data.update(kwargs)
                _write_settings_durably(data)
        except OSError as e:
            print(f"[settings] Save failed: {e}")
    threading.Thread(target=_write, daemon=True).start()


# ── Segment-count discovery (plug-and-play) ────────────────────────────────────
# A strip / multi-zone device extends the stage grid by N render points; a plain flood is
# N == 1. The segment count is the SINGLE source of truth: >1 ⇒ multi-zone (extends the
# grid), 1 ⇒ a normal flood. It is NOT on the LAN scan wire (the scan returns only ip+sku),
# so we resolve it through a layered system that LEARNS and caches per-SKU forever:
#   1. learned cache  settings["sku_segments"][sku]   (written by cloud fetch OR manual entry)
#   2. built-in seed table SKU_SEGMENTS               (known devices, fully offline)
#   3. default 1 (single-zone flood)                  (safe — an unknown device is never
#                                                       mis-driven; it works as one whole-device
#                                                       color and upgrades to spatial the moment
#                                                       its count resolves)
# Zero-touch upgrade: discovery does ONE background HTTPS call to the Govee Developer API that
# resolves every unknown SKU at once and caches it — so internet (router WAN) is only needed the
# first time a new device is onboarded. The key lives in secrets.local.json (gitignored, not
# committed) — see SECRETS_PATH above. Empty means Govee cloud lookup is silently skipped.
GOVEE_API_KEY = _SECRETS.get("govee_api_key", "")
SKU_SEGMENTS = {
    "H618F": 15, "H7057": 4, "H14A1": 1,
    "H61D3": 15, "H619Z": 15, "H3511": 42,   # this rig's own hardware — real, resolved via cloud
                                              # since day one; hardcoded here too as a safety net
                                              # in case settings.json's learned cache is ever reset
    # Confirmed real specs (not the GUESS_SEGMENTS fallback) for guest-owned SKUs seen bridged in
    # at the 2026-07 event, sourced from Govee/retail listings since the cloud API can never see
    # another account's devices (see GUESS_SEGMENTS below). Every one of these was previously
    # silently defaulting to the guessed 15, which is why several strips lit unevenly/incompletely.
    "H61A9": 42,   # RGBIC neon rope light, 10ft — listing states "42 controllable segments"
    "H70A1": 20,   # Outdoor Strip Lights Pro, 32.8ft — confirmed via real device capture (ic=20)
    "H7052": 15,   # Outdoor Ground/Pathway Lights 2, 50ft — 15 discrete stake pucks
    "H7053": 30,   # Outdoor Ground/Pathway Lights 2, 100ft — 30 discrete stake pucks
    "H3501": 8,    # Outdoor Pathway Lights 2 Lite, 8-pack — 8 discrete stake heads
    "H706A": 60,   # Permanent Outdoor Lights Pro, 100ft — 60 discrete eave lights
    "H7037": 15,   # Outdoor String Lights 2, 48ft — 15 discrete bulbs
    "H6056": 12,   # Flow Plus/Pro light bars (2-bar set) — real usable range is 0..11 (6 segs/bar);
                   # the API's elementRange advertises up to 15 but segments 12-14 are "phantom"
                   # (200 OK, nothing lights) — confirmed via a dedicated reverse-engineering repo
                   # for this exact SKU (jbaruch/govee-h6056). H61A8/H7087 stay unresolved (guessed)
                   # — no source found trustworthy enough to hardcode.
    # These three do NOT expose Govee's segmentedColorRgb capability at all (confirmed via two
    # independent reverse-engineered LAN libraries — govee-local-api and hypercolor — which both
    # register them with 0 segments, plus LedFx's own hands-on test notes for H6811 explicitly
    # recording "Govee Seg: NA"). They only ever accept ONE whole-device color, never per-segment
    # — driving them as a 15-zone strip (the guess) sent commands for zones they can't address,
    # which is exactly why they lit unevenly/partially. 1 = flood (matches SEG_MIN, whole-device).
    "H6810": 1,    # LED Net Lights, 2.8x4.7ft — no segment API, continuous mesh, whole-device only
    "H6811": 1,    # LED Net Lights, 2.8x9.4ft — no segment API, continuous mesh, whole-device only
    "H608D": 1,    # RGBIC String Downlights, 32.8ft — no segment API, whole-device only

    # Everything below is from a broader crawl of open-source LAN-control libraries
    # (Galorhallen/govee-local-api, hyperb1iss/hypercolor, wez/govee2mqtt) covering Govee's whole
    # flood/strip/string/rope catalog, NOT specifically devices this rig has seen — pre-loaded so
    # an unfamiliar SKU at a future gig resolves correctly on sight instead of guessing 15 and
    # waiting for someone to notice it's wrong. Less certain than the hand-verified entries above
    # (a couple of SKUs in the source crawl — H6056, H619Z — had a stale segment number despite a
    # correct product-type match; a Python dict keeps the LAST assignment for a repeated key, so
    # any SKU already hardcoded above is deliberately NOT repeated here, leaving the verified value
    # in effect). Still: a researched, form-factor-aware guess beats the blind GUESS_SEGMENTS=15
    # fallback in nearly every case — an actual flood mis-guessed as a 15-zone strip fails the same
    # way H6810/H6811/H608D did above. Full reference w/ per-SKU confidence: see the "Govee LAN
    # Device Field Reference" artifact from this session.
    "H7060": 1, "H7061": 1, "H7062": 1, "H7065": 1,
    "H6039": 12, "H6062": 1, "H6065": 1, "H6069": 20, "H6088": 6, "H608B": 15, "H60A4": 11,
    "H60B1": 3, "H60B2": 3, "H60C1": 3, "H610A": 1, "H610B": 1, "H610E": 7, "H610F": 7, "H6117": 1,
    "H612C": 10, "H612D": 20, "H612F": 5, "H6141": 1, "H6159": 1, "H615E": 1, "H6163": 1,
    "H6167": 12, "H6169": 15, "H616D": 15, "H6172": 1, "H6173": 1, "H6176": 1, "H617E": 1,
    "H618A": 15, "H618C": 15, "H618E": 15, "H619A": 10, "H619B": 10, "H619C": 10, "H619D": 10,
    "H619E": 10, "H61A0": 1, "H61A1": 1, "H61A2": 1, "H61A3": 1, "H61A5": 1, "H61B3": 15,
    "H61B8": 40, "H61E1": 1, "H61E5": 12, "H61E6": 15, "H61F2": 4, "H61F5": 10, "H61F6": 20,
    "H6609": 18, "H6640": 14, "H6641": 14,
    "H7012": 1, "H7013": 1, "H7021": 1, "H7025": 15, "H7026": 30, "H7028": 1, "H702A": 15,
    "H702B": 1, "H7039": 45, "H7041": 1, "H7042": 1, "H705D": 9, "H705E": 18, "H705F": 27,
    "H7076": 15, "H7078": 4, "H7093": 2, "H70A2": 20, "H70A3": 15, "H70B5": 3, "H70C4": 10,
    "H70C5": 10, "H70C7": 10, "H70D1": 10, "H70D2": 10, "H805C": 9, "H8072": 8, "H808A": 5,
    "H80A1": 14, "H80C5": 10, "H80D1": 1,
}
SEG_MIN, SEG_MAX = 1, 56

def device_segments(sku):
    """Resolve a SKU's addressable-segment count. >1 ⇒ multi-zone device that extends the
    grid; 1 ⇒ a plain flood. Precedence: learned cache > seed table > 1. Clamped [1, 56]."""
    if not sku:
        return 1
    n = load_settings().get("sku_segments", {}).get(sku)
    if n is None:
        n = SKU_SEGMENTS.get(sku, 1)
    try:
        n = int(n)
    except (TypeError, ValueError):
        n = 1
    return max(SEG_MIN, min(SEG_MAX, n))


def _segments_from_cloud(api_key, skus):
    """One Govee Developer-API call resolving the segment count for every SKU it knows about.
    Returns {sku: count}. Fully best-effort: ANY failure returns {} and never raises — discovery
    and the show must never break on a cloud hiccup.

    Shells out to curl rather than using urllib/ssl: this embedded Python 3.6 build's _ssl module
    is broken (ImportError relocating _ssl.cpython-36.so — OpenSSL/Python mismatch on this OpenWrt
    image), so urlopen("https://...") can never succeed here even though the network path is fine.
    curl links its own OpenSSL and works.

    Govee describes a device's segment field in one of two shapes depending on model: an enum with
    an explicit `options` list (e.g. H618F), or an `Array` with `size.max` / `elementRange` bounds
    (e.g. the H61D3 rope light — elementRange 0..14 = 15 addressable segments). Both are handled;
    a device with no segmentedColorRgb capability at all is a single-zone flood (1)."""
    try:
        proc = subprocess.run(
            ["curl", "-s", "-m", "6",
             "-H", f"Govee-API-Key: {api_key}",
             "-H", "Content-Type: application/json",
             "https://openapi.api.govee.com/router/api/v1/user/devices"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8.0)
        data = json.loads(proc.stdout.decode())
    except Exception as e:            # curl/subprocess/json/timeout — never let it escape
        print(f"[segments] cloud fetch skipped ({e})")
        return {}
    out = {}
    for dev in (data.get("data") or []):
        sku = dev.get("sku")
        if not sku:
            continue
        count = 1
        for cap in (dev.get("capabilities") or []):
            if cap.get("instance") != "segmentedColorRgb":
                continue
            for field in (((cap.get("parameters") or {}).get("fields")) or []):
                if field.get("fieldName") != "segment":
                    continue
                opts = field.get("options") or []
                if opts:
                    count = len(opts)
                else:
                    size_max = (field.get("size") or {}).get("max")
                    if size_max:
                        count = int(size_max)
                    else:
                        er = field.get("elementRange") or {}
                        if "min" in er and "max" in er:
                            count = int(er["max"]) - int(er["min"]) + 1
        out[sku] = count
    return out


GUESS_SEGMENTS = 15  # auto-guess for a SKU the cloud can't resolve. The Govee Developer API only
                      # ever returns devices registered to the baked-in key's OWN account — a
                      # bridged guest's bulbs (a different house's own Govee account) can never
                      # appear there no matter how long we wait, so there's no amount of retrying
                      # that turns them into a real answer. 15 matches this rig's own known strips
                      # (H618F/H61D3/H619Z are all exactly 15), a reasonable default for "probably
                      # a strip" rather than silently mis-driving it as a single flood forever.

def _resolve_unknown_segments(skus):
    """If any SKU isn't yet resolved (cache ∪ seed table), fetch counts for ALL of them in one
    background call using the baked-in Govee API key, then auto-guess GUESS_SEGMENTS for whatever
    the cloud still couldn't resolve (out-of-account devices) — never left stuck at the unresolved
    default. All already known → no-op. Cached forever via sku_segments, so this only ever runs
    once per new SKU."""
    s = load_settings()
    key = GOVEE_API_KEY
    learned = s.get("sku_segments", {})
    unknown = [k for k in set(skus) if k and k not in learned and k not in SKU_SEGMENTS]
    if not unknown:
        return

    def _go():
        counts = _segments_from_cloud(key, unknown)
        for k in unknown:
            counts.setdefault(k, GUESS_SEGMENTS)
        merged = dict(load_settings().get("sku_segments", {}))
        merged.update({k: int(v) for k, v in counts.items()})
        save_settings_keys(sku_segments=merged)
        print(f"[segments] resolved: {counts}")
        # Self-heal the mapping-comet race: if the operator is still sitting on the device
        # whose SKU just resolved (and hasn't manually overridden its segment count since),
        # restart its identify chase so it picks up the real segment count instead of the
        # is_strip=False it locked in on first visit. Mirrors the restart pattern already
        # used by _apply_per_segment_toggle_to_mapping when segment info changes mid-session.
        engine = _engine_ref[0]
        if engine is not None:
            try:
                if (engine._mapping_active and not engine._mapping_awaiting_depopulate
                        and engine._mapping_current < len(engine._mapping_ips)):
                    disc_idx = engine._mapping_current
                    sku = _last_scan_devices.get(engine._mapping_ips[disc_idx], "")
                    if sku in counts and disc_idx not in engine._mapping_segs:
                        engine._light_mapping_bulb(disc_idx)
                else:
                    # Not in mapping: this resolve landed for the LIVE stage (e.g. boot-time
                    # scan of a device new this session, like "Venue A" defaulting to a single
                    # light until its cloud segment count came back). _resolve_seg_counts()
                    # rebuilt _strip_indices/_seg_counts synchronously at boot using the
                    # not-yet-resolved default, and nothing else ever revisits that — previously
                    # only opening mapping (which reruns its own scan+resolve) fixed it. Re-run
                    # it now so the strip is correctly classified without a manual mapping trip.
                    engine._resolve_seg_counts()
            except Exception:
                pass
    threading.Thread(target=_go, daemon=True).start()


def save_row_layout(layout, variant=None, grid_cols=None):
    """Persist the stage-map row layout (1–4 rows) and, for a 3-row stage, which outer row is
    present (variant: 'audience' or 'background'), plus the grid column count. Shared via /state
    so EVERY device shows the same configuration — a phone joining mid-show reads it and doesn't
    have to re-calibrate or guess."""
    n = int(layout) if int(layout) in (1, 2, 3, 4) else 2
    keys = {'row_layout': n}
    if variant is not None:
        keys['row_variant'] = 'background' if str(variant) == 'background' else 'audience'
    if grid_cols is not None:
        keys['grid_cols'] = int(grid_cols)
    save_settings_keys(**keys)


def apply_layout_from_body(engine, body, grid_size=None):
    """Read row_layout / row_variant / grid_cols out of a request body onto the engine and persist
    them. `grid_size` (if given) is used to derive cols when the body omits them. Returns the
    normalized (layout, variant, cols)."""
    layout = int(body.get('layout', engine.row_layout) or engine.row_layout)
    layout = layout if layout in (1, 2, 3, 4) else 2
    engine.row_layout = layout
    if 'variant' in body:
        engine.row_variant = 'background' if str(body.get('variant')) == 'background' else 'audience'
    cols = int(body.get('cols', 0) or 0)
    if cols <= 0 and grid_size and layout >= 1:
        cols = max(1, -(-int(grid_size) // layout))   # ceil so every light fits in a row
    if cols > 0:
        engine.grid_cols = cols
    save_row_layout(engine.row_layout, engine.row_variant, engine.grid_cols)
    engine._resolve_disabled_rows()   # row membership may have just shifted
    return engine.row_layout, engine.row_variant, engine.grid_cols


# ── Scene Engine ──────────────────────────────────────────────────────────────

# Named stage rows, ordered BACK → FRONT (low light-index = backmost row, matching the
# historical n//2 front/back split). The two middle slots are the original 2-row "Stage";
# Background extends behind it and Audience in front. A row layout selects a contiguous subset:
#   1 → single row · 2 → [Stage Back, Stage Front] · 3-Background → [Background, Stage Back,
#   Stage Front] · 3-Audience → [Stage Back, Stage Front, Audience] · 4 → all four.
SLOT_BACKGROUND  = 'background'
SLOT_STAGE_BACK  = 'stage_back'
SLOT_STAGE_FRONT = 'stage_front'
SLOT_AUDIENCE    = 'audience'
FRONT_SIDE_SLOTS = frozenset({SLOT_STAGE_FRONT, SLOT_AUDIENCE})
BACK_SIDE_SLOTS  = frozenset({SLOT_STAGE_BACK, SLOT_BACKGROUND})
STAGE_SLOTS      = frozenset({SLOT_STAGE_BACK, SLOT_STAGE_FRONT})


def _hsv_lerp_rgb(c1, c2, frac):
    """Interpolate two 0-255-scale (r,g,b) colors at fraction `frac` [0,1] through HSV space, hue
    via shortest arc — same idiom as _glide_loop's drift-return fade. Straight RGB lerp dips a
    red->blue transition through a muddy/desaturated midpoint; this instead travels the hue wheel.
    Saturation/value still lerp linearly (no perceptual win there, hue is what reads as muddy).
    Returns floats (not rounded) — callers doing a running per-frame ease (_slew_toward) must keep
    accumulating in float, same reason _strip_wire holds floats: rounding every frame stair-steps
    a slow fade. Callers with a fixed start/end snapshot each frame (_crossfade_in) can round once
    at the point they hand off to _set_light."""
    h1, s1, v1 = colorsys.rgb_to_hsv(c1[0] / 255, c1[1] / 255, c1[2] / 255)
    h2, s2, v2 = colorsys.rgb_to_hsv(c2[0] / 255, c2[1] / 255, c2[2] / 255)
    dh = ((h2 - h1 + 0.5) % 1.0) - 0.5   # shortest way around the hue wheel
    h = (h1 + dh * frac) % 1.0
    s = s1 + (s2 - s1) * frac
    v = v1 + (v2 - v1) * frac
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return r * 255, g * 255, b * 255


class SceneEngine:
    # Generic entry-cascade pace multiplier on _rollout_step(), indexed by the scene's speed
    # slider (slow→ultra). Keeps the one-at-a-time reveal STYLE for the geometric scenes
    # (split/checkers/shift/disco) but makes ultra roll out ~6x faster than slow — the roll-out
    # used to be pure-beat and ignore the slider entirely.
    ROLLOUT_SPEED = [1.0, 0.6, 0.33, 0.15]
    # Size-aware entry cascade (8→100 bulbs). A roll-out's TOTAL time grows gently (∝√count) but is
    # capped, and every step stays on the BPM grid (½…1⁄16 beat); past the 1⁄16-beat floor we reveal
    # bulbs in groups so a big stage doesn't crawl (was linear in count → 10–40 s). See _cascade_plan.
    CASCADE_GRID = [0.5, 0.25, 0.125, 0.0625]            # musical step sizes, coarse→fine (1⁄16 floor)
    CASCADE_BUDGET_K = 0.6                                # beats; budget = K·√zone, clamped below
    CASCADE_BUDGET_MIN, CASCADE_BUDGET_MAX = 2.0, 6.0    # ≤~16-bulb zones stay UNCHANGED at the min
    # A strip's own immediate internal reveal (see _strip_reveal_beats): bucketed by segment
    # count rather than a continuous curve, so a ~50-segment strip and a 4-segment strip each get
    # a deliberately tuned pace instead of one speed "optimized for 15" stretched or squashed to
    # fit. (max_segments, total_beats) pairs, first match wins, ascending. Starting points — tune
    # live on the rig.
    STRIP_REVEAL_BUCKETS = [(7, 1.2), (15, 2.0), (32, 3.0), (64, 4.2), (float("inf"), 5.5)]
    # Steady-state density so big stages stay lively / refresh often.
    # Disco/Sparkle: how many bulbs change per beat-tick. One more each time the bulb count passes a
    # threshold, so it ramps 1→2→3→4→5→6 through every step instead of jumping. Tweak these to taste.
    DENSITY_STEPS = [16, 28, 44, 60, 84]
    # Location cascade: beat fractions per light (front/back/ocean).  Default idx=2 → 0.25 beats/light
    SPEED_LOCATION = [1.0, 0.5, 0.25, 0.08]
    SPEED_BEATS   = [8.0, 4.0, 2.0, 1.0]   # halved 2026-08-27 (was [16,8,4,2]) — user reported the
                                            # beat-flash cadence (Ocean/heartbeat/Subdivide's beat-
                                            # locked cycle length) read as too slow at every one of
                                            # the 4 speed presets; halving beats/cycle doubles the
                                            # flash/cycle rate at all four while keeping them in the
                                            # same relative ratio to each other.
    SPEED_SPLIT   = [2.0, 1.0, 0.5, 0.25]   # beats per ping-pong step (slow→ultra); halved = 2x faster
    # Ultra re-anchored to the OLD Med value (2026-07: Chase at Ultra read as too frantic vs.
    # Sparkle); Slow held fixed and Med/Fast re-spaced geometrically between them so all four
    # levels stay distinct and monotonic — was a flat halving [2.0,1.0,0.5,0.25].
    SPEED_CHASE   = [2.0, 1.587, 1.26, 1.0]
    SPEED_CHASE_MIN = [0.30, 0.20, 0.10, 0.0]   # background floor, inversely ∝ speed (slow→ultra)
    # Strip-blob drift multiplier on the base (2.5,5.0) cells/sec range. Briefly compressed the
    # same way as SPEED_CHASE above (Ultra = old Med) AND shared with Sparkle's old strip comet-
    # lines (since replaced, see SPARKLE_ON_BEATS/OFF_BEATS) — but with only 2 levels between a
    # fixed Slow and an Ultra pinned at old-Med, the whole range collapsed to 0.3->0.5 (1.67x),
    # which measured as barely-perceptible live (tcpdump: the brightest strip segment moved ~1-3
    # cells over 1.5s at BOTH Slow and Ultra). Restored to its original full range.
    SPEED_CHASE_STRIP = [0.3, 0.5, 0.85, 1.4]
    # Sparkle (2026-09 ground-up rewrite): beats a slot stays lit / dark, Slow->Ultra. Faster
    # speeds mean shorter on/off spans, so slots turn over more often — "sparklier." See
    # _sparkle_loop.
    SPARKLE_ON_BEATS  = [3.0, 2.0, 1.2, 0.6]
    SPARKLE_OFF_BEATS = [5.0, 3.2, 2.0, 1.0]
    SPEED_STROBE     = [4.0, 2.0, 1.0, 0.5]
    SPEED_EVERYWHERE = [4, 2, 1, 0.5]   # beats per location switch (slow→ultra)
    SPEED_PULSE   = [64.0, 32.0, 16.0, 8.0]   # 2x'd across the board — was too fast for a breathing scene
    # beats per pulse cycle (== spread): Slow = 2 bars, Med = 1 bar (kept — the "right ratio"
    # reference), Fast = half a bar, Ultra = every beat. Slow raised from 6->8 beats so comets
    # launch more often instead of leaving long dark gaps between them.
    # 2026-08-27: halved across the board (user request, "reduce the speed of fireworks and
    # sparkle by 2x") — this is beats-per-blast, so bigger == slower; doubled from [8,4,2,1].
    # Shared by both the bulb blast cycle and _fireworks_strips' comet spawn/tail pacing.
    SPEED_EXPLODE = [16.0, 8.0, 4.0, 2.0]
    SPEED_DISCO   = [0.5, 1.0, 2.0, 4.0]   # changes per beat (bigger = faster) — 2x'd across Slow-Ultra
    # Beats per full hue cycle (2026-08: was flat wall-clock seconds — doubled from the old
    # second values so a ~120bpm beat (0.5s) reproduces the prior feel, now scales with tempo).
    SPEED_RAINBOW = [120.0, 80.0, 40.0, 20.0]
    # Aurora: seconds for one full oscillator cycle at a slot's base rate (each slot jitters ±30%
    # around this) — smaller = faster wander. Same "seconds per cycle, slow→ultra shrinks"
    # convention as SPEED_RAINBOW. Deliberately left as wall-clock — Aurora's whole design is
    # independent, asynchronous per-slot drift, not something to tie to the beat grid.
    SPEED_AURORA = [50.0, 32.0, 20.0, 12.0]
    # Mirror: beats per full ripple cycle (2026-08: was flat wall-clock seconds — doubled from the
    # old second values so a ~120bpm beat (0.5s) reproduces the prior feel, now scales with tempo).
    # 2026-08-27: quartered (user request, "make Mirror 4x faster") — was
    # [100.0, 64.0, 40.0, 24.0].
    SPEED_MIRROR = [25.0, 16.0, 10.0, 6.0]
    # Subdivide: multiplier on each zone's beat-subdivision stride (bigger = slower/rarer
    # flashes everywhere at once, same "beats per step" convention as SPEED_CHASE).
    # 2026-08-27: halved (user request, "make subdivide speed 2x faster") — was
    # [32.0, 25.6, 19.2, 12.8]. 2026-08-28: halved again (user request, "make subdivides speed
    # twice as fast") — was [16.0, 12.8, 9.6, 6.4].
    SPEED_SUBDIVIDE = [8.0, 6.4, 4.8, 3.2]
    # Drift color-change speed is WALL-CLOCK (independent of BPM) but DOES scale with the
    # slow→ultra speed slider: DRIFT_HUE_PER_SEC is the slow-end rate, multiplied by
    # DRIFT_SPEED_MULT[speed] (ultra = 4x slow). Drift AMOUNT sets only how FAR the hue wanders
    # (max_dev), so at max drift the hue reaches the whole spectrum — at slow a full sweep takes
    # ~100s, at ultra ~25s. (Mainly visible on the location scenes + All, whose only color motion
    # is the drift; other scenes have their own animation speed too.)
    DRIFT_HUE_PER_SEC = 0.01                  # slow-end hue units/sec (full wheel ~100s at "slow")
    DRIFT_SPEED_MULT  = [1.0, 2.0, 3.0, 4.0]  # slow→ultra multiplier on the drift rate
    DRIFT_TICK_S      = 0.25                  # drift update / push interval in seconds
    DRIFT_RETURN_S    = 3.0                   # ease back to the chosen color over this long when drift→0
    # All/Everywhere are flat color washes with nothing but drift to give them motion, so the
    # base drift rate above (tuned for the slower location scenes) reads as barely moving on
    # them — bump their drift rate specifically instead of touching the shared base rate.
    # (Was 8x/16x — dialed back down 16x from there per feedback that it was too fast, especially
    # now that Everywhere locks each side's color at flash-time instead of tracking live drift.)
    DRIFT_RATE_SCENE_MULT = {"all": 2.0, "everywhereallatonce": 8.0}
    # Everywhere's speed slider controls how often the lit location switches (SPEED_EVERYWHERE)
    # — color drift rate is pinned to Ultra always, independent of that slider.
    DRIFT_SPEED_PIN = {"everywhereallatonce": 3}
    # Global brightness window (min/max), applied as a final value-remap at the output choke
    # points so it caps/floors EVERY scene without rewriting their render loops. BRI_REF_MIN is
    # the authored baseline floor the scenes were tuned in AND the hard bottom of the live window:
    # the two thumbs (0..1) are remapped into [BRI_REF_MIN..1] before scaling, so the min thumb at
    # 0 yields a 5% floor (NOT black) and the slider physically can't author lows below 5%. min
    # thumb 1 → 100%, max thumb 1 → 100% (the ceiling). The default window (min=0, max=1) is the
    # identity [0.05→1.0] — today's look unchanged. Scenes that need true black do it via on=False
    # cells (strobe off-beats, location inactive zones, the off scene), which bypass the remap.
    BRI_REF_MIN = 0.05
    # Strips live OFF-stage and author 0..1 directly (NO BRI_REF_MIN crush — a strip scene's dim end IS 0):
    # a lit strip pixel floors at STRIP_REF_MIN (1%, vs the bulbs' 5%) and the min-brightness knob
    # lifts that floor only gently (STRIP_MIN_GAIN). Strips read brighter than bulbs at low level by
    # design — at min thumb 0.10 the floor is 0.01+0.50*0.10 = 6% (bulbs come up to ~14%). Genuine
    # gaps (on=False) still go fully black. See _bri_apply(strip=True).
    STRIP_REF_MIN  = 0.01
    STRIP_MIN_GAIN = 0.50
    # Completely-dark segments in these scenes breathe gently instead of sitting at true black
    # (user request 2026-09) — Sparkle/Fireworks/Chase leave most segments unlit at any given
    # instant by design, and total black there reads as dead rather than deliberate. Peaks at
    # DARK_BREATHE_PEAK of the CURRENT brightness ceiling (not a flat 255), so it always tracks
    # wherever the strip/bulb max thumb is set. Runs on a fixed wall-clock period, not tempo, so it
    # still animates while unlocked/manual. See _bri_apply/_dark_breathe_rgb.
    #
    # DARK_BREATHE_FLOOR (2026-09): this ISN'T just cosmetic. Beat Light's flash (_pulse_peak)
    # deliberately skips pixels whose brightest channel is <=2/255 — real "off" bulbs are stored as
    # (1,1,1), and boosting that would flash every dark bulb. Before this floor, the breathe's own
    # cosine dipped to 0 for most of its cycle, so a dark segment only got caught by a beat flash
    # by coincidence, whenever the breathe's own (beat-unrelated) crest happened to overlap. The
    # floor guarantees every dark segment always sits just above that exclusion, so the EXISTING
    # per-beat pulse_blend wire transform (already correct, already active during
    # chase/sparkle/fireworks) picks it up and flashes it in sync every time, same as any other lit
    # pixel — no new beat-aware code needed. At DARK_BREATHE_FLOOR fraction of a typical brightness
    # ceiling this peaks the wire channel around 7-8/255: safely above the mx<=2 cutoff, still
    # imperceptible at rest.
    DARK_BREATHE_SCENES = frozenset({"pulse", "sparkle", "fireworks", "chase"})
    DARK_BREATHE_PERIOD_S = 4.0
    DARK_BREATHE_PEAK = 0.50
    DARK_BREATHE_FLOOR = 0.03
    # Location scenes' off-zone floor (used only by _rest_dim_rgb) — kept separate from BRI_REF_MIN
    # (which many other scenes' brightness math shares) so this can be tuned on its own.
    LOCATION_REST_MIN = 0.10
    # (Razer streaming needs no pacing/drain machinery: one whole-strip frame per flush tick,
    # replace-latest semantics on the device — see StripDriver.)
    # Strip watchdog (event-driven razer re-arm — see _strip_watchdog_loop):
    STRIP_WATCH_S = 1.5            # unicast liveness-probe cadence for razer-armed strips
    STRIP_WATCH_MISSES = 2         # consecutive missed probes before a strip counts as "was down"
    # A strip reached over settings.bridge_prefixes (e.g. the HomeNet strip) sits on a second
    # wifi hop the local rig's strips never cross — real-world contention there proved able to
    # silently starve its razer stream for minutes while still answering this exact liveness probe
    # the whole time (2026-08-28: the router's own AP and the bridge uplink were sharing one 2.4GHz
    # radio — see the wireless config, now split across radios). That's now fixed at the network
    # layer, but a bridged strip is structurally the one link this rig has no local-radio guarantee
    # over, so it still gets a twitchier watchdog than a directly-attached strip: one missed probe
    # (not two) is enough to call it "was down" and rearm — rearm() is a cheap, safe response to a
    # probe that already proved something's wrong, not a blind periodic action.
    STRIP_WATCH_MISSES_BRIDGE = 1
    BRI_EASE_S  = 3.0              # ease the min/max scalars to new targets over this long
    # Signal (SNR margin) monitor: sample cadence, EMA smoothing, and dB thresholds.
    # 2.0s until 2026-08-29: "iwinfo is local/free" turned out to be false on this router (its
    # subprocess fork cost scales with this process's RSS, measured ~30-40ms/call) — SNR is only
    # ever displayed in the Signals modal, not part of normal operation, so halving the cadence
    # halves that tax with no loss anyone will see day-to-day.
    SIGNAL_SAMPLE_S = 4.0
    SIGNAL_EMA_ALPHA = 0.25        # smoothing — ~10 samples (~20s) to settle
    SIGNAL_WEAK_DB = 12            # below this margin = "too far / weak" warning
    SIGNAL_FAIR_DB = 20            # 12–20 = fair, ≥20 = good
    # Scene-stall watchdog: if a running (non-off) scene sends no frame to the bulbs
    # for this long, the loop is dead/wedged — auto-restart it. Must exceed the
    # slowest scene's inter-frame gap (disco-slow can be several seconds at low BPM).
    STALL_S = 10.0
    # Hold-to-highlight keepalive: the UI re-POSTs the held set ~every 1.5s while a finger
    # is down, so a genuine hold survives indefinitely (incl. across auto scene changes). If
    # the client drops the release POST (network blip / Safari app-switch mid-touch), no
    # refresh arrives and the highlight auto-clears after this long instead of stranding a
    # bulb at full brightness forever.
    HIGHLIGHT_TTL_S = 4.0
    HIGHLIGHT_FADE_S = 0.4   # ease-in/out for hold-to-highlight boost & release (0.3-0.5s target)
    # Hold-to-highlight on a single BULB (not a strip/segment) shows this fixed warm white instead
    # of a value-maxed version of whatever color it was already showing — user request 2026-08-27:
    # identifying a bulb by touch reads better as a plain, familiar "work light" than as its own
    # (possibly hard-to-place) scene color turned all the way up. Strips/segments are unaffected —
    # see the `warm=` param on _highlight_color/_highlight_blend and its call site in _set_light.
    HIGHLIGHT_BULB_WARM_WHITE = (255, 196, 137)   # ~2700-3000K warm white
    # Hold-current-scene tap chase: holding the scene button that's ALREADY playing sweeps a
    # beat-synced tap down the stage (see _tapchase_loop) instead of the plain recolor-on-hold.
    TAP_FADE_S = 0.5   # bulb on-time per tap (peak-to-off)
    TAP_STRIP_HOLD_S = 0.4   # dwell before releasing a strip's turn — wide/slow enough for the
                              # travelling band to actually read as a band (was 0.12s = ~2 segments,
                              # far too quick to see on anything longer than a couple segments)
    # Off's Speed slider didn't drive anything before — it now scales the tap-chase step rate when
    # you hold Off while Off is already playing (the "comets" sweep). The un-slidered rate everyone
    # was already used to IS "Fast" (index 2), so this multiplies OUT from there: Ultra = 2x Fast,
    # Med = Fast/2, Slow = Fast/4 — not an independent [slow..ultra] curve like the other tables.
    SPEED_OFF_TAPCHASE = [0.25, 0.5, 1.0, 2.0]
    # Hold-a-strip rollout: pressing a continuous ("Strip" checked) multi-segment strip fires a
    # full-brightness wave from segment 1 outward — each segment ignites HL_ROLL_STEP_S after the
    # one before it and holds until release, when a matching dark wave chases it back down. A short
    # tap sends a fixed-width bright band shooting down the line (band width = segments lit at
    # release). Constant velocity (fixed per-segment step, not fixed total) so the wave looks the
    # same speed on a short strip and a long one. See set_highlight / _roll_tick / _roll_seg_boosted.
    HL_ROLL_STEP_S = 0.06

    # Auto mode (server-side cycler). Lives on the engine — NOT per-browser — so it is
    # a single shared toggle and only ONE thing ever cycles the rig. (Previously each
    # browser ran its own auto timer, so a backgrounded/forgotten tab kept firing scene
    # changes nobody could see = "phantom" changes.) Lists mirror the UI's SCENE_GROUPS
    # and the non-noDrift swatch PRESETS — keep in sync with ui/index.html.
    # Energy-level groupings for the 16-bar confidence state machine (see _auto_choose_group /
    # _auto_loop): CHILL/SOLID/CRAZY are picked from based on how confidently the PLL has been
    # tracking a beat over the last 16 bars, not by blind rotation. AUTO_SCENES is the flat union,
    # kept for code that just needs "any auto-eligible scene" (SONG_START's SOLID pick below is
    # the only place group matters).
    SCENE_GROUPS = {
        "CHILL": ["aurora", "mirror", "rainbow", "ocean"],
        "SOLID": ["split", "checkers", "subdivide", "disco"],
        "CRAZY": ["chase", "sparkle", "heartbeat", "fireworks"],
    }
    AUTO_SCENES = SCENE_GROUPS["CHILL"] + SCENE_GROUPS["SOLID"] + SCENE_GROUPS["CRAZY"]

    # Scenes whose STRIPS ease (soft ~0.5s fade) instead of hard-cutting — the abrupt all-at-once
    # looks (a solid flood, the checkers 2-beat swap, a location zone, everywhere). off/strobe stay
    # sharp (the hard cut IS the effect) and the animated scenes (split/rainbow/chase/…) already
    # smooth themselves, so they snap (slew 0). See _slew_toward / _set_scene_locked.
    # Every scene name _set_scene_locked can actually paint. A name outside this set used to be
    # accepted anyway: set_scene stored it in self.current, no dispatch branch matched, nothing
    # repainted, and the stage froze on the previous scene's last frame — lit, colourful, and
    # completely unresponsive. That is what the old "blackout" alias did, and removing the aliases
    # made it reachable from any stale bookmark or shortcut still sending /scene/white, so the
    # names are now checked instead of trusted.
    #
    # KEEP IN SYNC with the dispatch chain in _set_scene_locked. scratchpad/scene_name_tests.py
    # cross-checks this set against both the dispatch source and the UI's SCENES list, so drift is
    # caught offline rather than on stage.
    SCENE_NAMES = frozenset({
        "off", "all", "strobe", "pulse",
        "front", "back", "left", "right", "center", "centerfront", "everywhereallatonce",
        "rainbow", "ocean", "split", "checkers",
        "sparkle", "chase", "fireworks", "disco",
        "aurora", "mirror", "subdivide", "heartbeat",
        "shift",          # engine-only: no UI button
    })
    # Scenes the operator has PINNED by hand. Nothing automatic may move them, flash on them, or
    # park over them: picking one of these is an explicit statement that the rig should stop
    # deciding things, so Auto Scene, Auto Colour and Beat Light all stand down until another
    # scene is picked (Auto Scene's own periodic rotation/colour picks — _auto_loop — never touch
    # a held scene). The one exception is Off + Auto Dim's silence/wake machinery: see
    # _enter_pulse_fallback/_exit_pulse_fallback — with Auto Scene AND Auto Dim both on, Off is
    # treated like the operator's own Pulse (armed for wake-on-music), which is the one way an
    # automatic process may still lift the stage off Off.
    #
    MANUAL_HOLD_SCENES = {"off", "all"}
    # What Beat Light additionally skips — deliberately NOT the same set as MANUAL_HOLD_SCENES.
    # "All" used to be on this list too (a manual hold implied muting Beat Light), but Beat Light
    # should keep flashing on All — only Off (nothing lit to flash), Strobe, and Pulse (each has
    # its own continuous flash/breathing animation that visually conflicts with Beat Light's own
    # flash) mute it. Strobe/Pulse are here for that visual-conflict reason only and are NOT a
    # manual hold: the auto-cycler may still rotate away from either.
    PULSE_MUTE_SCENES = {"off", "strobe", "pulse"}
    SLEW_SCENES = {"all", "off", "front", "back", "left", "right",
                   "center", "centerfront", "checkers", "everywhereallatonce"}
    STRIP_SLEW_S = 0.5
    # Scene ENTRY is smoothed separately from steady state: for the first window after most scene
    # switches the flush loop eases each strip from whatever is physically on its LEDs toward the
    # new scene, then the per-scene steady-state slew above takes over (0 again for sawtooth/
    # animated scenes, so their sharpness returns). Hold/preview (_instant) and Strobe skip this
    # window and cut instantly instead (see _set_scene_locked). Off used to skip it too (a hard
    # instant cut, added 2026-08-27 alongside the STRIP_ENTRY_FADE_S removal below) but that read
    # as "too fast" once compared side-by-side with All's own small fade — Off is now in
    # SLEW_SCENES like All, so it settles over the same STRIP_SLEW_S (~0.5s) instead of snapping.
    # (Was silently shadowed 0.8s by a same-named Fireworks-local constant lower in this class,
    # cutting the real window to 0.8s everywhere and causing Mirror's 3-phase entry glitch — fixed
    # 2026-08-26 by renaming that one to FIREWORKS_STRIP_ENTRY_FADE_S; 2.0s is now the real value.)
    STRIP_ENTRY_FADE_S = 2.0
    # Mirror/Subdivide paint per-slot color VARIANCE from frame one, but the generic entry ease
    # above starts every segment from whatever flat color the PREVIOUS scene left on the strip —
    # so for a while, small per-segment deltas away from that shared, already-bright starting
    # color don't register, and the whole strip reads as one flat color until the ease is most
    # of the way done. Fix is not a shorter fade (that just reads as a hard cut) but a different
    # STARTING point: these two ease in from BLACK instead of the leftover scene color (see the
    # STRIP_ENTRY_FROM_BLACK reset in _set_scene_locked), so hue variety is visible in proportion
    # from the first frame — a true multicolor bloom over the same ~2s window, not a flat wash
    # that resolves late. Aurora instead gets its own bespoke entry fade (see _aurora_loop,
    # matching Rainbow's approach) since it needed a real prior color to blend from, not black.
    # Emptied 2026-08-28: Mirror's removal (below) turned out to be the actual fix for its
    # "starts at low brightness" report — this dim-then-2s-rise was meant as a companion to a
    # reveal gate (so a not-yet-revealed strip wouldn't sit at flat black), but on Mirror it was
    # just an exposed low-brightness artifact with nothing to accompany once its gate went away.
    # User's call after confirming that: neither scene needs this dim-down at all, gate or no gate.
    # Mirror: {"kind": "converge", "gate_strips": True},   -- restored below without this pairing
    # Subdivide: {"kind": "converge", "gate_strips": True} -- kept, still doesn't use this either
    STRIP_ENTRY_FROM_BLACK = set()
    # How long the STRIP_ENTRY_FROM_BLACK dim-down itself takes to ease in, BEFORE the (much
    # longer) STRIP_ENTRY_FADE_S rise-back-up begins. Short on purpose — the dim floor is meant to
    # register almost immediately (only its previous incarnation was an literal same-tick snap,
    # visible as an instant hardware "flash to low light" the moment the button was pressed) — see
    # the dim-ease block in _set_scene_locked and _slew_toward.
    STRIP_DIM_EASE_S = 0.15
    # How EVERY scene ENTERS (its spatial rollout), independent of the previous scene — ONE
    # place naming the rollout for every scene that has one, so "how does X roll in" always has
    # a single spot to look at and tune. Two families still EXECUTE differently, though:
    #   kind in (dissolve, bloom, converge) — the REVEAL GATE (_entry_gate / _build_entry_gate):
    #     these scenes' loops paint every slot every frame, and the gate simply holds each slot
    #     at its prior displayed state until its reveal time.
    #       dissolve — slots adopt the new scene in shuffled order (random replacement)
    #       bloom    — center-out reveal (Euclidean from the grid center, like the fireworks blast)
    #       converge — from the SIDES in (left/right edges first, center last) — reverse bloom
    #   kind == "location" / "author" — the location scenes, checkers and split instead run
    #     their OWN hand-authored cascade functions (_location_entry, _checkers_entry, the
    #     boustrophedon rollout inside _split_loop); "direction" here is read by that scene's own
    #     dispatch code (see _set_scene_locked) rather than by _build_entry_gate. Unifying these
    #     onto the reveal-gate mechanism too is a separate, larger project — this table is step
    #     one (one place to name/tune every rollout), not a full merge of the execution paths.
    # "gate_strips" (default False, only set True below): should the reveal-gate cascade above
    # stagger strip segments the same way it staggers bulbs? Most scenes' strip animation is
    # already independent/continuous by design (Sparkle's comet pools, Chase's blob tracks,
    # Heartbeat's whole-strip units) — for those, gating strip segments only produces the
    # "strip doesn't light until the reveal reaches it" bug (2026-08-26), so they're exempt: a
    # strip segment ALWAYS renders live from the scene's very first frame, regardless of the
    # bulb-only reveal order it still runs alongside. Ocean/Mirror/Subdivide are a genuinely
    # different case — a single continuous spatial field painted across bulbs AND segments
    # together, where the reveal literally IS the wave/ripple physically arriving — so they keep
    # segments in the combined cascade. Disco's staggered dissolve is likewise meant to visibly
    # include strip segments joining one shuffle together with the bulbs. See _build_entry_gate /
    # _gateable_slots / _set_slot for where this flag is read.
    # Every unlisted scene enters by plain fade (bulb hardware fade + the strip entry window above).
    SCENE_ROLLOUT = {
        "disco":       {"kind": "dissolve", "gate_strips": True},
        "fireworks":   {"kind": "bloom"},
        "ocean":       {"kind": "bloom", "gate_strips": True},
        # Sparkle: no entry here at all (falls through to "every unlisted scene enters by plain
        # fade") — the 2026-09 ground-up rewrite (_sparkle_loop) seeds its shuffle-bag twinkle
        # with staggered random start offsets instead of a hard cut, so there's no separate
        # rollout treatment to add back the way earlier band/comet-era experiments needed. See
        # sparkle-strips-dark-and-mirror-dark-rollout memory for that history (superseded).
        "mirror":      {"kind": "converge", "gate_strips": True},
        "subdivide":   {"kind": "converge", "gate_strips": True},
        "heartbeat":   {"kind": "bloom"},
        # front/back: sweep along the stage's DEPTH (back-to-front row order — see _rows_for),
        # not left/right. "front" always reveals front-most row first, receding toward the back;
        # "back" always reveals back-most row first, receding toward the front — deterministic,
        # no longer a random.choice([1, -1]) coin flip per press. On a flat 2-row rig (no real
        # depth in a single "front" or "back" row) this just fixes a consistent left/right order.
        "front":       {"kind": "location", "direction": "front_to_back"},
        "back":        {"kind": "location", "direction": "back_to_front"},
        "left":        {"kind": "location", "direction": "forward"},   # natural left-array order
        "right":       {"kind": "location", "direction": "reverse"},   # right-to-left
        "center":      {"kind": "location", "direction": "converge"},  # outside-in, both edges
        "centerfront": {"kind": "location", "direction": "converge"},
        "split":       {"kind": "author", "direction": "random"},      # random corner each entry
        "checkers":    {"kind": "author", "direction": "random"},      # random column direction
    }
    # Back-compat view for _build_entry_gate's existing "kind" lookup — derived from
    # SCENE_ROLLOUT so the gate-driven scenes' entry style still has exactly one source of truth.
    SCENE_ENTRY = {name: cfg["kind"] for name, cfg in SCENE_ROLLOUT.items()
                   if cfg["kind"] in ("dissolve", "bloom", "converge")}
    # Live crossfade rollout (soft handoff): switching INTO a SCENE_ENTRY scene keeps the
    # outgoing scene's thread alive so it keeps animating not-yet-revealed slots instead of
    # freezing them; each slot then blends from the outgoing scene's live color to the
    # incoming scene's color over BLEND_S right as the reveal front reaches it.
    # How long the stage takes to melt into Pulse, in beats. Pulse is where Auto Dim parks when the
    # room goes quiet, so this fade is the visual for "the music stopped" — at the original 2.0
    # beats (~1.2s at 100 BPM) it read as a cut rather than a settle. Both halves of the entry read
    # this ONE constant (the blocking bulb crossfade and the companion strip fade in _pulse_loop);
    # they must stay equal or the strips arrive somewhere the bulbs have not reached yet.
    #
    # Tied to the Auto Dim timing, and cut from 6.0 when that went to ~1.5s: _crossfade_in BLOCKS,
    # so at 6 beats (~3s at 120 BPM) the fade was twice the dim it was supposed to be illustrating
    # and became the dominant delay. It also made the point of the faster dim unreachable — coming
    # down to Pulse for a break and jumping to a new scene on the way out cannot happen inside a 3s
    # melt. If this is raised again, raise AUDIO_DIM_ENTER_S with it.
    # Default MID-SCENE color-change reapply for scenes with no bespoke choreography of their
    # own (see _live_color_eased): a quick wall-clock melt, not beat-tied, so it always feels
    # immediate regardless of tempo instead of a harsh snap on the very next render frame.
    COLOR_REAPPLY_FADE_S = 0.35
    BLEND_S = 0.2           # crossfade duration per slot, like a DJ's cross-fader
    # Chase/Sparkle-only entry blend (2026-09): both scenes skip the generic ~2s
    # STRIP_ENTRY_FADE_S rollout (see _set_scene_locked) — a separate STRIP-only mechanism (never
    # applied to bulbs in the first place). The plain BLEND_S=0.2s every scene's bulbs get was too
    # short to read as a fade at all (looked like an abrupt pop to full brightness) — bumped to
    # 0.5s, then per user request reverted back to the original 2s feel, just via this shorter/
    # simpler per-slot mechanism instead of the old STRIP_ENTRY_FADE_S machinery.
    CHASE_SPARKLE_BLEND_S = 2.0
    # Sawtooth brightness envelope: on these mostly-one-color scenes, each light/segment snaps to
    # full the instant it gets a new color, then decays linearly toward the min-thumb floor over the
    # time until it's next due to change — highlighting the active change and dimming stale lights.
    # Rides INSIDE the brightness window (authors value in [BRI_REF_MIN..1] before _set_slot, so the
    # flash hits the max thumb and the floor hits the min thumb). Always on.
    SAWTOOTH_SCENES = {"split", "checkers", "disco"}
    AUTO_COLORS = [(204, 0, 0), (255, 60, 0), (255, 140, 0), (255, 220, 0),
                   (0, 200, 60), (0, 110, 30), (0, 200, 200), (0, 68, 255),
                   (180, 0, 255), (255, 0, 160)]
    # Color used to change on its OWN 32-beat cadence, independent of the 64-beat scene-switch
    # window — so a color change could land mid-scene instead of alongside a scene change. User
    # asked (2026-08-26) for color to change only when the scene does; _auto_pick_color() is now
    # called directly from the scene-switch site in _auto_loop instead of on a separate timer.
    # 16-bar confidence window: every AUTO_WINDOW_BEATS (16 bars @ 4 beats/bar), Auto Scene
    # averages the audio tempo confidence sampled over that window (PLL-unlocked ticks count as 0
    # — see _auto_loop) and picks the next scene GROUP from the average, instead of rotating
    # blindly on a timer. A prolonged loss of lock naturally drags the average down to CHILL with
    # no separate "how long has it been unlocked" timer needed. See _auto_choose_group.
    AUTO_WINDOW_BEATS = 64
    # 2026-09: raised from 0.30/0.60 — tracking got good enough that confidence sat above 0.60
    # almost all the time, so CHILL had effectively stopped firing. Shifted the whole scheme up:
    # CHILL now needs genuinely uncertain tracking (<0.70) to fire, and CRAZY only becomes
    # reachable once tracking is quite confident (>=0.85 first-decision-guaranteed; 0.70-0.85 is
    # a coin flip between SOLID/CRAZY, giving CRAZY a real chance starting right at ~70%).
    AUTO_CONF_CHILL_MAX = 0.70   # window average below this -> CHILL
    AUTO_CONF_SOLID_MAX = 0.85   # below this -> SOLID; at/above -> CRAZY (first decision after a
                                 # song start) or random(SOLID, CRAZY) (every decision after that)
    # How long a gap after the last tap means "that was the final tap of the sequence" (see
    # note_tap_tempo_tap). Well under TapTempo.RESET_AFTER (4.0s, which starts a whole new tap
    # window) — this only needs to outlast the operator's own tapping rhythm, not their patience.
    AUTO_TAP_SETTLE_S = 1.2

    def __init__(self, virtual: VirtualDriver, real, tap: TapTempo):
        self.virtual = virtual
        self.real = real
        self.tap = tap
        self._stop = threading.Event()
        self._scene_lock = threading.Lock()
        self._thread = None
        # Scene-loop generation guard. Each _start() bumps _gen and swaps in a fresh
        # _stop event; a loop captures its generation in thread-local _tls.gen and runs
        # only while it matches _gen. This makes an abandoned loop (one whose join timed
        # out) exit on its next check instead of resurrecting when _stop is reused —
        # the root cause of two loops "stepping on each other" over the bulbs.
        self._gen = 0
        self._tls = threading.local()
        # Live crossfade rollout: on a soft handoff into a SCENE_ENTRY scene, the outgoing
        # scene's thread is kept alive (not killed) until the incoming scene's own entry gate
        # finishes revealing every slot (gate["until"], itself bounded by _cascade_plan's beat
        # budget) so it keeps animating the not-yet-revealed slots instead of freezing them. See
        # _is_current(), _set_scene_locked, _set_slot.
        self._outgoing_thread = None
        self._outgoing_gen = -1
        self._outgoing_deadline = 0.0
        self._outgoing_stop = None       # the outgoing generation's OWN stop Event — see
                                  # _retire_outgoing/_start's _runner. self._stop is reassigned
                                  # to a fresh Event on every _start(), so the moment a new scene
                                  # starts, an outgoing crossfade thread's *live* `self._stop`
                                  # lookups would silently start reading the WRONG (incoming)
                                  # generation's Event — nothing would ever wake it early, and it
                                  # could only notice it had been retired once its current
                                  # wait() call happened to time out on its own (which, for a
                                  # beat-quantized wait, can be hundreds of ms). Measured live
                                  # 2026-08-25: every crossfade retire hit _retire_outgoing's own
                                  # 0.15s join ceiling, because of exactly this — nothing was
                                  # rendering during that whole window, which is the "one scene
                                  # just freezes" symptom. Each thread now captures its OWN stop
                                  # Event once, in thread-local storage, at start time (see
                                  # _start), and _retire_outgoing signals THIS one directly.
        self._handoff_gen = -1          # the incoming gen a soft handoff was performed for
        self._reveal_claimed = set()    # slots the incoming scene has claimed this switch
        self._reveal_claimed_at = {}    # slot -> monotonic time of claim, for the blend window
        self._outgoing_live_color = (180, 0, 255)   # outgoing scene's frozen live_color/drift_amount
        self._outgoing_drift_amount = 0.5           # (see the live_color/drift_amount properties)
        self._strip_seg_outgoing = set()   # (ip, seg) still owned by the outgoing generation —
                                            # exempt from the entry-fade slew, see _slew_toward
        self._drift_gen = 0
        self._last_frame_t = time.monotonic()   # monotonic time of last send to bulbs
        self._stall_count = 0                    # scene-stall auto-restarts (diagnostics)
        self._last_stall = None                  # wall-clock ts of last stall
        self._last_stall_mono = 0.0              # monotonic ts of last stall (cooldown)
        self.current = "off"
        self.staged_color = (180, 0, 255)   # purple on startup (was white)
        self.live_color = (180, 0, 255)
        self.scene_speeds = {}
        self.scene_drifts = {}
        # Stage-map row layout: number of rows, 1–4 (see SLOT_* and _row_slots). 1 = single row,
        # 2 = front/back (the original Stage). 3/4 add the Background and/or Audience rows. Shared
        # via /state so every device shows the same config; persisted in settings.json.
        self.row_layout = 2
        # For a 3-row stage, which outer row is present: 'audience' (front) or 'background' (back).
        # 3 is just 4 with one outer row dropped. Ignored for 1/2/4-row layouts.
        self.row_variant = 'audience'
        # Columns per row for a true R×C grid (R ≥ 3). 0 → derive from the light count (n // rows).
        # Required for column-aligned waves once there are 3–4 rows; set when the grid is mapped.
        self.grid_cols = 0
        # Smoothness controls (live-tunable via /fps, persisted). target_fps = how fast the animation
        # loops compute frames (sim smoothness + sampling resolution; CPU-only, no bulb risk).
        # Was 24 (a conservative original default, never actually measured against real CPU
        # headroom). Live-tested 2026-08-27 on the router with the two heaviest effects (Ocean's
        # per-pixel colorsys, Fireworks' many-segment animation) running for 90s each: cpu_load1
        # stayed ~2.8-3.0 at both 24 and 40, audio_backlog_s/shed_rate unchanged — 40 costs nothing
        # measurable on this hardware, so it's now the default instead of something to manually crank.
        self.target_fps = 40.0
        # Brightness windows — live (eased) values + their ease targets. See BRI_REF_MIN /
        # BRI_EASE_S and _bri_apply(). Persisted as top-level keys in settings.json.
        # Split into independent strip/bulb pairs (2026-09 request, was one shared pair) — each
        # device type now has its own slider, so bulbs no longer need the "half rate" ceiling
        # compensation the old shared control required (see _bri_apply's old comment, removed).
        self.bri_min_strip = 0.0    # 0 → STRIP_REF_MIN floor after the strip remap (see _bri_apply)
        self.bri_max_strip = 1.0
        self.bri_min_bulb = 0.0     # 0 → BRI_REF_MIN floor after the [BRI_REF_MIN..1] remap
        self.bri_max_bulb = 1.0
        self.bri_min_strip_target = 0.0
        self.bri_max_strip_target = 1.0
        self.bri_min_bulb_target = 0.0
        self.bri_max_bulb_target = 1.0
        self._bri_gen = 0
        self._bri_stop = threading.Event()
        self._bri_thread = None
        self.beat_sync = False
        self.phase_origin = time.time()
        self._last_align_t = 0.0   # rate limit for _align_to_audio_beat
        self._align_want = None    # last err _align_to_audio_beat is accumulating agreement toward
        self._align_votes = 0      # consecutive calls _align_want has agreed with itself
        # Output-latency compensation. The Govee bulbs physically change ~this long AFTER we
        # send a frame, so beat-aligned scenes fire each beat's frame this much EARLY so the
        # visible change lands ON the beat (not ~100ms late). Tunable via settings.json
        # "beat_latency_s" — refine on the rig. Applied as a phase shift in _next_beat_wait,
        # so tapping still feels live (a constant offset, no per-tap glitch).
        self.beat_latency = 0.10
        self.pending_scene = None
        self.pending_reason = "?"   # provenance tag carried to the beat-synced switch
        self._switch_timer = None
        # An async scene-switch worker (queue + background thread) used to live here, added
        # because a switch's cost (~0.3-0.5s: thread joins, entry setup, first sends) ran INSIDE
        # the single-threaded HTTP handler and held up every other request for that long. Removed
        # 2026-08-28: the server is threaded now (ThreadingHTTPServerImpl), so a request_scene()
        # call blocking its own handler thread no longer blocks anyone else — and the worker's
        # single latest-wins slot had become a genuine race once two /scene POSTs could actually
        # run concurrently (see the HTTP handler's /scene/ comment for the "undo" bug this caused).
        # The HTTP handler now calls request_scene() directly; concurrent presses serialize through
        # self._scene_lock (in set_scene) instead of an unguarded shared dict write.
        self.drift_amount = 0.5
        self._drift_anchor_h = 0.0
        self._drift_stop = threading.Event()
        self._drift_thread = None
        self._drift_lock = threading.Lock()   # serializes _stop_drift/_restart_drift/_start_return_glide —
        # the drift slider's `input` event posts /drift on every pixel of drag with no debounce, so
        # concurrent HTTP handler threads used to race on self._drift_thread unguarded. Confirmed cause
        # of a real crash (AttributeError: 'NoneType' object has no attribute 'join' when one thread's
        # _stop_drift() nulled _drift_thread out from under another thread's in-flight check-then-join),
        # and the likely trigger for a rarer CPython 3.6.5 crash where a burst of concurrent
        # Thread.start()/join() calls hit an internal KeyError in threading._bootstrap that took down
        # the whole process (seen twice: 2026-08-30 and 2026-08-31).
        self._gliding = False          # True while a drift→0 return-glide thread is running
        self._prev_staged = None
        self._prev_live = None   # actual on-screen color (may be mid-drift) at the moment of change
        self._color_changed_at = None
        # Set on a discrete user/auto color change; a scene's maintenance loop sees it and
        # flows the new color in via the scene's own sequence (instead of an all-at-once
        # snap), then clears it. Drift ticks leave it alone — only big jumps flow in.
        self._color_dirty = False
        # Indices the active location scene owns. The scene's maintenance loop and the
        # drift/color-change push both write THIS set (flat) so they never paint
        # conflicting frames over each other. Empty = no location scene running.
        self._active_indices = []

        # Hold-to-highlight: stage indices the user is pressing. While held, _set_light
        # pins them to full brightness (hue preserved) so they spotlight whatever the
        # scene is painting, without dimming/strobing/going off with the rest.
        self._highlight = set()
        self._tm_hold = None       # open HOLD timeline interval, if any (see _tm_track_hold)
        self._tm_hold_peak = 0
        self._tm_hold_changes = 0
        self._tm_tapchase = None   # open TAPCHASE timeline interval, if any
        self._highlight_ts = 0.0   # monotonic time of the last non-empty highlight refresh
        self._highlight_fade = {}  # dev -> {'mode': 'in'|'out', 't0': monotonic, 'from': (r,g,b)}
        # Per-segment ("Strip" unchecked) holds: (dev, seg 1-based) tuples the user is pressing on
        # individual segment circles — each boosts JUST that segment (the naive bulb-hold, applied
        # to whichever segment was tapped). No rollout; the tapped segment is the only one lit.
        self._highlight_segs = set()
        # Hold-a-strip rollout state for continuous strips: dev -> {'t0': press monotonic,
        # 'rel': release monotonic|None, 'n': segment count}. Created on press, 'rel' stamped on
        # release, retired by the roll pump once the dark wave has passed the last segment. Governs
        # the rollout INDEPENDENTLY of self._highlight so the reverse wave keeps animating after
        # the finger lifts (dev leaves self._highlight the instant the release POST lands).
        self._strip_roll = {}
        # Persistent rollout pump: idles cheaply until a strip is rolling, then repaints its
        # segments at ~30 Hz so the bright/dark waves advance even on a static scene. A persistent
        # thread (vs. spawn-on-demand) avoids a start/stop race that could strand a fresh rollout.
        self._roll_pump_thread = threading.Thread(target=self._roll_pump_loop, daemon=True)
        self._roll_pump_thread.start()

        # Hold/preview: when a scene button is HELD (and on release back to the prior scene),
        # the UI sets the scene "instant" so it snaps straight to its steady pattern with no
        # entry roll-out. Hold (to or from) is the ONLY thing that skips roll-outs.
        self._instant = False

        # Auto mode (server-side shared cycler) — see class constants above. Targets are
        # beat INDICES (from the tap-tempo grid, see _beat_index), not wall-clock times,
        # so changes land exactly on a beat instead of drifting within a poll window.
        self.auto_on = False
        self._auto_window_next_beat = 0
        self._auto_window_conf_sum = 0.0   # 16-bar confidence-window accumulator (see _auto_loop)
        self._auto_window_conf_n = 0
        # True from a song start (SONG_START, Auto-Dim resume) or an Auto Scene enable until the
        # FIRST window-boundary decision fires; only changes which branch a high-confidence
        # average takes (CRAZY outright vs random(SOLID, CRAZY) on every decision after). See
        # _auto_choose_group.
        self._auto_first_decision = True
        # Last group a window boundary actually decided on ("CHILL"/"SOLID"/"CRAZY"), None before
        # the first decision. Published in /state (see _auto_state_readout) so the UI can show
        # what Auto Scene is doing, not just that it's on.
        self._auto_current_group = None
        # Whether the room is currently "silent" for Auto Scene's own purposes — set/cleared in
        # _beat_pulse_loop off the SAME quiet_since/loud_since debounce Auto Dim uses, but
        # deliberately independent of silence_fallback_enabled: Auto Scene's own readout and its
        # "any silence resets to normal" rule must work whether or not Auto Dim is switched on.
        self._auto_silent_active = False
        self._tap_settle_timer = None   # see note_tap_tempo_tap: fires once tapping goes quiet
        self._auto_scene_history = []   # last few scenes, to avoid immediate repeats
        self._auto_color_history = []   # last few color indices, to avoid immediate repeats
        # Global (no per-user/session concept in this app) set of scenes Auto Scene is allowed to
        # pick — every other AUTO_SCENES member stays manually selectable, just excluded from the
        # random rotation. Defaults to everything favorited so a fresh install behaves exactly like
        # today until the operator un-favorites something. See _set_favorite/_auto_pick_scene.
        self.favorite_scenes = set(load_settings().get("favorite_scenes", list(self.AUTO_SCENES)))
        self._auto_thread = threading.Thread(target=self._auto_loop, daemon=True)
        self._auto_thread.start()

        # Hold-current-scene tap chase (see class constants above). A pure overlay on top of
        # whatever scene is already running — never kills/restarts it. Direction is chosen fresh
        # each time the hold starts and held constant for the whole press.
        self._tapchase_active = False
        self._tapchase_dir = 1
        self._tapchase_pos = 0
        self._tapchase_last_half = None
        self._tapchase_thread = threading.Thread(target=self._tapchase_loop, daemon=True)
        self._tapchase_thread.start()

        # Strips / multi-zone devices. A strip is a spatial EXTENSION of the 2D grid: segment 1
        # sits on its mapped cell, segments 2..N march outward along an axis set by its row, so a
        # scene flows continuously off the floods into the strip. The user still sees ONE cell per
        # device (a square); the N segments + grid extension are entirely under the hood.
        self.strips = StripDriver()    # one instance drives every strip (keyed by IP)
        self._seg_counts = {}          # stage_idx -> segment count N (1 = flood; >1 = multi-zone)
        self._strip_indices = set()    # mapped indices whose device has >1 segment
        self._comet_strip_indices = set()  # subset of _strip_indices NOT per-segment placed —
                                            # only these get continuous-strip comet/blob animation
        self._strip_dir = {}           # stage_idx -> +1/-1 (which end is segment 1); persisted
        # Per-segment ("Strip" unchecked) placement: a multi-segment device whose SKU is in
        # sku_per_segment isn't a single grid-extension square — each segment is an individually
        # mapped light (N circles). _seg_placements[ip] = [cell per segment] (seg 1 first); the
        # device still streams ONE ordered razer frame, only each segment's (x,y) is user-chosen.
        self._per_segment_skus = set() # SKUs placed per-segment (loaded in _resolve_seg_counts)
        # A "string of discrete bulbs" SKU (permanent outdoor eave lights, pathway stake lights,
        # etc. — physically separate fixtures on one addressable line, not a continuous flexible
        # strip) still anchors/places and comets like any other strip, but its brightness should
        # floor/curve like a BULB (STRIP_REF_MIN's 1% floor reads as basically off on a single
        # discrete fixture, unlike a dense continuous strip where 1% of many adjacent LEDs still
        # glows visibly). See sku_bulb_string (settings) / _bulb_string_indices.
        self._bulb_string_skus = set()  # SKUs in sku_bulb_string (loaded in _resolve_seg_counts)
        self._bulb_string_indices = set()  # mapped stage indices whose SKU is in the set above
        self._seg_placements = {}      # ip -> [stage_idx per segment]  (loaded in _resolve_seg_counts)
        # ip -> {0-based segment indices "don't use this light" excluded}. Those indices' cell in
        # _seg_placements is a BACKFILLED alias of a real neighboring segment (kept only so the
        # per-segment color-array protocol stays the right length) — they must never actually be
        # driven, or the real, working LED at that physical segment lights up live even though the
        # map shows nothing there. Enforced in _strip_flush_loop. (loaded in _resolve_seg_counts)
        self._seg_disabled = {}
        # Slot space (see _build_slots): the expanded render array. Empty until a map resolves.
        self._slots = []               # list of (device_idx, seg)  seg=0 flood, 1..N strip segment
        self._slot_xy = []             # parallel (x, y) per slot
        self._dev_anchor = {}          # device_idx -> its representative slot (for the UI square)
        self._slot_seg_pos = {}        # strip slot_idx -> spatial index within its device
        self._dev_slot_lists = {}      # device_idx -> [slot_idx, ...] (filled by _build_slots; empty
                                       # pre-map so _dev_slot_list's device-space fallback works)
        self._per_seg_cell_slot = {}   # stage cell -> render slot, for per-segment placed segments —
                                       # device-space code routes these cells to their segment slot so
                                       # each placed segment behaves as its own bulb (see _set_cell)
        self._per_seg_dev_cells = {}   # device_idx -> [cell per segment] for per-segment devices
        # Strip output buffer: scenes write the latest per-segment colors here (never straight to the
        # wire); a steady flush thread streams each strip's buffer as ONE whole-strip razer frame per
        # tick. This decouples wire cadence from scene write cadence — killing the stale/laggy desync
        # the old per-call StripDriver.fill (1 s keepalive + rate cap) produced when a scene touched
        # the strip index only intermittently.
        self._strip_buf = {}           # ip -> [(r,g,b) | None per segment]  latest pending colors
        self._strip_raw_buf = {}       # slot -> (r,g,b,on) RAW pre-_bri_apply target, for entry blends
        # Strip slew (soft transition): on the abrupt all-at-once scenes (all/checkers/everywhere/
        # location) a strip should EASE to its new colors over ~_strip_slew_s instead of hard-cutting.
        # The flush loop ramps a per-ip "wire" color toward the buffer target. 0 = snap (exact old
        # behavior — off/strobe and the self-smoothing animated scenes keep it 0). Set per scene in
        # _set_scene_locked. Bulbs are untouched (they already cascade and are command-rate-limited).
        self._strip_slew_s = 0.0       # 0 = instant; >0 = ease-to-target seconds (~full fade)
        self._strip_entry_until = 0.0  # monotonic deadline of the scene-entry fade window (see STRIP_ENTRY_FADE_S)
        self._strip_dim_until = 0.0    # monotonic deadline of the brief STRIP_ENTRY_FROM_BLACK dim-down
                                       # ease (see _set_scene_locked / STRIP_DIM_EASE_S) — 0 = inactive
        self._strip_dim_target = {}    # ip -> [(r,g,b) floats] the dim-down ease's target, while active
        self._entry_gate = None        # active reveal gate {'reveal': {slot: t}, 'until': t} or None (see SCENE_ENTRY)
        self._gate_strips_flag = False  # does the current scene's entry gate also stagger strip
                                        # segments (True) or leave them always-live (False)? — see
                                        # SCENE_ROLLOUT's "gate_strips" key and _build_entry_gate
        self._strip_wire = {}          # ip -> [(r,g,b) floats]  currently-displayed color (flush-thread)
        self._strip_n = {}             # ip -> resolved segment count (from _build_slots)
        self._strip_lock = threading.Lock()
        self._strip_mapping_suppress = set()  # IPs the flush loop must skip during the mapping chase
        self._strip_flush_stop = threading.Event()
        self._strip_flush_thread = threading.Thread(target=self._strip_flush_loop, daemon=True)
        self._strip_flush_thread.start()
        # Liveness watchdog for razer-armed strips (event-driven re-arm — see _strip_watchdog_loop):
        self._strip_watch_stop = threading.Event()
        self._strip_watch_thread = threading.Thread(target=self._strip_watchdog_loop, daemon=True)
        self._strip_watch_thread.start()
        # Per-device output delay (calibrated in the Devices menu, see _resolve_device_delays):
        # multi-segment strips default to DEVICE_DELAY_DEFAULT_STRIP_S since they visibly react
        # faster than the bulbs on the same rig; every other device defaults to 0 (no queue, no
        # extra latency) unless explicitly overridden per-SKU.
        self._dev_delay = {}           # device_idx -> delay seconds (bulbs + strips alike)
        self._strip_delay = {}         # ip -> delay seconds (strip flush loop keys by ip)
        # ips currently under settings.bridge_prefixes — refreshed by _strip_watchdog_loop
        # (already reloads bridge_prefixes every STRIP_WATCH_S), read by _strip_flush_loop to
        # pick each strip's keepalive without ever touching disk from the 40Hz hot loop.
        self._bridge_strip_ips = set()
        # _stage_lighting_process_count()'s own docstring called it "cheap enough to check every
        # /state poll since /proc is small on this router" — measured live 2026-08-29 as false,
        # the same category of mistake as "iwinfo is local/free": listing /proc and opening every
        # PID's cmdline costs ~180-320ms on this router (spiked to 1044ms once), the dominant cost
        # left in /state's rebuild after the strip-flush/beat-pulse fixes (see
        # [[chronic-cpu-load-strip-flush-beat-pulse]]). The double-spawn race this exists to catch
        # is already fixed (see [[audio-capture-double-spawn-race-fixed]]), so real-time
        # per-request freshness was never actually needed — _signal_monitor (runs every
        # SIGNAL_SAMPLE_S) refreshes this instead; /state just reads it.
        self._cached_proc_count = 2
        # signal_levels() used to call _ip_to_mac() (reads DHCP leases + /proc/net/arp) fresh on
        # every /state rebuild — measured 2026-08-29 at 18-50ms per call, the new dominant cost
        # once the KEEPALIVE_S/poll/proc-scan fixes landed. Same fix shape as _cached_proc_count
        # above: _signal_monitor already calls _ip_to_mac() itself every SIGNAL_SAMPLE_S for its
        # own EMA bookkeeping, so it stashes the result here instead of /state recomputing it.
        self._cached_ip_to_mac = {}
        self._bulb_delay_buf = {}      # device_idx -> deque[(ts, r, g, b, on, force)]
        self._delay_flush_stop = threading.Event()
        self._delay_flush_thread = threading.Thread(target=self._bulb_delay_flush_loop, daemon=True)
        self._delay_flush_thread.start()
        # Beat Light rides that same delay line on strips — see _set_pulse_blend. Blend/cap
        # changes destined for self.strips queue here and land _pulse_strip_lag seconds late,
        # so the flash hits at the same instant as the scene color it's flashing.
        self._pulse_q = deque()        # (due_monotonic, blend, cap, force)
        self._pulse_q_lock = threading.Lock()
        self._pulse_q_stop = threading.Event()
        self._pulse_q_thread = threading.Thread(target=self._pulse_delay_loop, daemon=True)
        self._pulse_q_thread.start()
        # In-progress mapping of a multi-zone device (only meaningful while mapping that bulb):
        self._mapping_seg = 1          # resolved segment count of the bulb being placed
        self._mapping_dir = 1          # +1/-1 direction of its traveling-light chase
        self._mapping_dirs = {}        # disc_idx -> chosen direction, carried into _finish_mapping
        self._mapping_segs = {}        # disc_idx -> chosen segment count (live override, no disk race)
        # Per-segment placement walks one device's N segments one at a time: _mapping_current_seg is
        # the 1-based segment being placed now; _mapping_seg_cells[disc_idx] accumulates its cells.
        self._mapping_current_seg = 1
        self._mapping_seg_cells = {}   # disc_idx -> [stage_idx placed per segment so far]
        self._mapping_seg_holes = {}   # disc_idx -> [stage_idx disabled via a segment-skip depopulate]
        self._mapping_seg_excluded_idx = {}   # disc_idx -> {0-based segment indices skipped}, survives
                                               # into _finish_mapping to build self._seg_disabled

        # Light mapping
        self.light_map = []            # ordered list of IPs by stage position
        self.offline_indices = set()   # stage indices confirmed not responding (debounced)
        self.lan_off = []              # confirmed-fault bulbs still holding a Wi-Fi lease
        self.dropped = []              # confirmed-fault bulbs that lost their Wi-Fi lease
        self._miss_counts = {}         # ip -> consecutive failed probe cycles (hysteresis)
        self.requires_remap = False
        self._simulated = False        # True when running a virtual grid with no real lights
        # Distinct from _simulated on purpose. _simulated means "no driver at all", and every
        # one of its guards DISABLES work — which is exactly why it can't be used to stress
        # anything. _sim_devices means "fake devices, real drivers": everything still runs,
        # only the final sendto is diverted. See sim_devices().
        self._sim_devices = False
        self._health_started = False   # guards start_health_monitor() (idempotent)
        self.signal_ema = {}           # mac_lower -> smoothed SNR (dB margin); see signal monitor

        # Calibration state (only valid while _mapping_active is True)
        self._mapping_active = False
        self._mapping_scanning = False
        self._mapping_error = None     # "no_lights" or None
        self._mapping_found_count = 0  # live count during scan
        self._mapping_lan_off_entries = []  # [{"ip","mac"}] on Wi-Fi w/ LAN Control off (last scan)
        self._mapping_ips = []         # IPs discovered at mapping start
        self._mapping_current = 0      # discovery index currently being assigned
        self._mapping_assignments = [] # list of (disc_idx, stage_idx) tuples
        self._mapping_assigned_positions = set()
        self._mapping_old_map = []     # backup for cancel
        self._mapping_stop = threading.Event()
        self._mapping_thread = None
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()   # disc_idx marked "don't use this light" — never placed
        self._mapping_awaiting_depopulate = False   # waiting for a tap: which slot should go empty
        self._mapping_seg_depopulate = False   # the pending depopulate is for ONE segment, not the whole device
        # True once this mapping session actually left the pre-mapping state (a grid was confirmed
        # and the identify chase started, or Simulate was entered) — see cancel_mapping(). Opening
        # the overlay just to flip a Rows/Devices checkbox never sets this.
        self._mapping_touched_lights = False

        # Row enable/disable (see _resolve_disabled_rows): a whole physical row (front/back/
        # audience) can be frozen at its last color without a remap — independent of the
        # mapping/calibration state machine entirely, so toggling it never touches light_map
        # and is unaffected by mapping cancel.
        self._disabled_rows = set()          # row indices (0-based, per _row_slots() order)
        self._disabled_row_indices = set()   # expanded stage indices, recomputed on change
        self._resolve_disabled_rows()

        # SKU-level device disable (Devices panel, sku_whitelist): same live freeze treatment
        # as row-disable — see _resolve_disabled_skus. Unlike rows, this IS sticky into a fresh
        # mapping scan (discover_govee filters by sku_whitelist directly).
        self._disabled_sku_indices = set()
        self._disabled_sku_ips = set()
        self._resolve_disabled_skus()

        # Audio-sensed tempo (optional alternative to manual tap-tempo, see AudioTempoDetector).
        # Mode only is persisted in settings.json — never the BPM itself, which always relocks
        # live from audio rather than resuming a stale value.
        self.tempo_source = "manual"   # "manual" | "audio"
        self.audio_tempo = AudioTempoDetector(tap, self)

        # Beat Light ("Beat Light" toggle): a brightness-only flash on every beat, layered on top
        # of whatever scene is currently showing — see _beat_pulse_loop/flash_boost. Orthogonal
        # to tempo_source: works with manual tap-tempo or audio tempo, whichever is driving bpm.
        self.pulse_enabled = False
        # Flash style: "soft" (long tail + a barely-there pre-rise before the beat), "medium"
        # (default — eases each flash back down over the beat gap, peak capped at 3x a pixel's
        # own brightness, see _pulse_peak), "hard" (old uncapped scale-to-255 peak, a single
        # instant with no decay ramp at all), "reverse" (builds up across the beat gap instead of
        # decaying from a peak, then snaps back with virtually no tail). Persisted independent of
        # pulse_enabled so the choice survives Beat Light being toggled off/on — see
        # _fire_pulse_flash.
        self.pulse_style = "medium"
        # Rate multiplier on top of whatever stride _pulse_stride would otherwise return (the
        # fixed every-4th-beat fallback, or a detected snare pattern's own period) — 0.5 halves
        # the flash rate, 2/4 double/quadruple it, all on the SAME PLL beat grid, inheriting the
        # same confidence/lock gating. See _pulse_stride.
        self.pulse_rate = 1
        self._pulse_gen = 0   # ramp-generation token — see _fire_pulse_flash
        # "soft" style's pre-rise claims _pulse_gen for the beat it's armed for, so the later
        # peak call knows to reuse that token instead of superseding it — see
        # _fire_pulse_soft_rise/_fire_pulse_flash.
        self._pulse_soft_rise_gen = 0
        self._pulse_soft_rise_bi = None
        # "reverse" style's build-up runs during the WHOLE gap leading up to the beat it's armed
        # for (so the peak lands exactly ON that beat, not after it — mirror of soft's rise, but
        # spanning virtually the whole gap instead of a short pre-rise window), claiming
        # _pulse_gen the same way — see _fire_pulse_reverse_build/_fire_pulse_reverse_release.
        self._pulse_reverse_build_gen = 0
        self._pulse_reverse_build_bi = None
        self._pulse_fallback_scene = None   # scene to restore once sound comes back — see
                                             # _enter_pulse_fallback/_exit_pulse_fallback
        # Whether the rig is CURRENTLY parked in the Auto Dim fallback. Tracked as an explicit flag
        # rather than inferred from `self.current == "pulse"`, because with beat_sync on
        # request_scene defers via a threading.Timer to the next measure — so an exit could observe
        # a scene the enter hadn't applied yet and strand the rig in Pulse permanently.
        self._pulse_fallback_active = False
        self._pulse_fallback_entered_at = None   # time.time() when parked
        self._dim_resumed_t = 0.0           # stamped by _exit_pulse_fallback(resumed=True) — see
                                             # AUDIO_DIM_REENTER_COOLDOWN_S
        self._manual_park_at = 0.0          # stamped by request_scene on a manual (reason="user")
                                             # pick of Pulse/Off — see AUTO_MANUAL_PARK_HOLD_S
        # ...and the same for the flash floor itself (AUDIO_CONF_FLASH_MIN/_FLASH_DROP): whether
        # Beat Light is currently in its "flashing" state, so the decision to STOP needs a lower
        # confidence than the decision to START.
        self._pulse_flash_on = False
        # Whether Beat Light would flash AT ALL right now, and a monotonic count of flashes that
        # have actually happened. Both are published in /state: the UI cannot re-derive either one,
        # because the stride/phase decision lives here (see _pulse_stride, _pulse_phase) and
        # depends on lock, audibility, confidence, the snare period, the current scene and Auto
        # Dim. A browser animating its own guess of the beat grid would drift away from what the
        # lamps are really doing, which is exactly the thing worth being able to see.
        self._pulse_firing = False
        self._pulse_fire_seq = 0
        # "On Silence": when the room goes genuinely quiet (nothing above the level gate for
        # AUDIO_DIM_QUIET_S/_ENTER_S), fall back to the Pulse scene until sound returns —
        # armed from boot, with no requirement that the mic has ever heard anything first (see
        # _beat_pulse_loop). Independent of Beat Light, and of the tempo source: the detector
        # listens continuously, so "the room went quiet" is one rule in both manual and Auto Tap
        # mode.
        self.silence_fallback_enabled = False
        # Beat/silence watcher runs for the server's whole lifetime (not just while Beat Light is
        # on) — it's what lets Beat Light pause flashing on an ordinary lock loss (and resume on its
        # own on relock, no re-toggle) and keeps watching for a real silence to restore/switch the
        # scene from. See _beat_pulse_loop.
        self._pulse_thread = threading.Thread(target=self._beat_pulse_loop, daemon=True)
        self._pulse_thread.start()

    def _update_staged_color(self, r, g, b):
        # A return-glide (drift→0) is the only drift thread that should be cancelled by a color
        # change — normal drift (>0) re-centers on the new color below without restarting.
        if self._gliding:
            self._stop_drift()
        self._prev_staged = self.staged_color
        self._prev_live = self.live_color   # actual on-screen color right now (may be mid-drift)
        self._color_changed_at = time.time()
        self._color_dirty = True   # let the running scene flow the new color in via its sequence
        self.staged_color = (int(r), int(g), int(b))
        self._drift_anchor_h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        self.live_color = self.staged_color

    def _live_color_eased(self):
        """live_color, eased from the color that was showing at the moment of the last color
        change over COLOR_REAPPLY_FADE_S. Default mid-scene reapply for scenes with no bespoke
        color-change choreography of their own (checkers/shift/pulse/the location scenes/all
        each handle this themselves) — melts a swatch press in instead of snapping on the very
        next render frame. Only ever engages briefly right after an actual /color POST (drift
        ticks don't stamp _color_changed_at), and is a plain passthrough to live_color the rest
        of the time."""
        if self._prev_live is None or self._color_changed_at is None:
            return self.live_color
        e = (time.time() - self._color_changed_at) / self.COLOR_REAPPLY_FADE_S
        if e >= 1.0:
            return self.live_color
        pr, pg, pb = self._prev_live
        r, g, b = self.live_color
        return (int(pr + (r - pr) * e), int(pg + (g - pg) * e), int(pb + (b - pb) * e))

    def set_drift(self, amount):
        self.drift_amount = max(0.0, min(1.0, float(amount)))
        if self.drift_amount == 0.0:
            # Ease back to the chosen color instead of snapping — unless we're already there.
            if self.live_color != self.staged_color:
                self._start_return_glide()
            else:
                self._stop_drift()
                self.live_color = self.staged_color
        else:
            self._restart_drift()

    def _stop_drift(self):
        with self._drift_lock:
            if self._drift_thread and self._drift_thread.is_alive():
                self._drift_stop.set()
                self._drift_thread.join(timeout=1)
            # Do not clear/reuse the event — _restart_drift swaps in a fresh one, so any
            # straggler keeps seeing its old event set and its generation superseded.
            self._drift_thread = None
            self._gliding = False

    def _restart_drift(self):
        self._stop_drift()
        with self._drift_lock:
            self._drift_stop = threading.Event()
            self._drift_gen += 1
            gen = self._drift_gen
            r, g, b = self.live_color
            h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
            self._drift_anchor_h = h
            self._drift_thread = threading.Thread(target=lambda: self._drift_loop(gen), daemon=True)
            self._drift_thread.start()

    def _drift_loop(self, gen):
        offset = 0.0
        direction = random.choice([-1.0, 1.0])
        while not self._drift_stop.is_set() and self._drift_gen == gen:
            self._drift_stop.wait(self.DRIFT_TICK_S)
            if self._drift_stop.is_set():
                break
            max_dev = self.drift_amount * 1.0
            if max_dev < 0.001:
                continue
            # Wall-clock hue velocity (independent of BPM) scaled by the slow→ultra speed slider
            # (ultra = 8x slow), NOT by the drift amount — the amount sets only how FAR the hue
            # wanders (max_dev), so at max drift the hue reaches the whole spectrum. Clamp the
            # per-tick step to half the range so a small drift can't overshoot and buzz.
            speed = self.DRIFT_SPEED_PIN.get(
                self.current, max(0, min(3, self.scene_speeds.get(self.current, 1))))
            rate = (self.DRIFT_HUE_PER_SEC * self.DRIFT_SPEED_MULT[speed]
                     * self.DRIFT_RATE_SCENE_MULT.get(self.current, 1.0))
            step = rate * self.DRIFT_TICK_S * random.uniform(0.8, 1.2)
            step = min(step, max_dev * 0.5)
            offset += step * direction
            # Reverse only at the bounds — a steady sweep that reliably reaches the full range
            # (so max drift can hit any hue). The 0.8-1.2 speed jitter keeps it from feeling
            # metronomic; mid-flight random flips were removed because they made the walk too
            # diffusive to reliably reach the extremes within ~30-60s.
            if abs(offset) >= max_dev:
                offset = max_dev * (1.0 if offset > 0 else -1.0)
                direction *= -1
            new_h = (self._drift_anchor_h + offset) % 1.0
            # Preserve staged_color's saturation and value — only drift the hue
            _, s0, v0 = colorsys.rgb_to_hsv(
                self.staged_color[0] / 255,
                self.staged_color[1] / 255,
                self.staged_color[2] / 255,
            )
            nr, ng, nb = colorsys.hsv_to_rgb(new_h, s0, v0)
            self.live_color = (int(nr * 255), int(ng * 255), int(nb * 255))
            self._apply_drift_to_scene(from_color_change=False)

    def _start_return_glide(self):
        # Drift→0: ease live_color from its current (drifted) color back to the chosen color
        # over DRIFT_RETURN_S instead of snapping. Reuses the single drift thread slot + the
        # _drift_gen guard, so a scene change, a re-raise of drift, or a color change cancels it.
        self._stop_drift()
        self._drift_stop = threading.Event()
        self._drift_gen += 1
        gen = self._drift_gen
        start = self.live_color
        self._gliding = True
        self._drift_thread = threading.Thread(
            target=lambda: self._glide_loop(gen, start), daemon=True)
        self._drift_thread.start()

    def _glide_loop(self, gen, start_rgb):
        sh, ss, sv = colorsys.rgb_to_hsv(start_rgb[0] / 255, start_rgb[1] / 255, start_rgb[2] / 255)
        th, ts, tv = colorsys.rgb_to_hsv(
            self.staged_color[0] / 255, self.staged_color[1] / 255, self.staged_color[2] / 255)
        dh = ((th - sh + 0.5) % 1.0) - 0.5   # shortest way around the hue wheel
        t0 = time.monotonic()
        while not self._drift_stop.is_set() and self._drift_gen == gen:
            frac = (time.monotonic() - t0) / self.DRIFT_RETURN_S
            if frac >= 1.0:
                break
            h = (sh + dh * frac) % 1.0
            s = ss + (ts - ss) * frac
            v = sv + (tv - sv) * frac
            nr, ng, nb = colorsys.hsv_to_rgb(h, s, v)
            self.live_color = (int(nr * 255), int(ng * 255), int(nb * 255))
            self._apply_drift_to_scene(from_color_change=False)
            self._drift_stop.wait(self.DRIFT_TICK_S)
        # Settle exactly on the chosen color only if we finished (weren't cancelled).
        if self._drift_gen == gen and not self._drift_stop.is_set():
            self.live_color = self.staged_color
            self._apply_drift_to_scene(from_color_change=False)
            self._gliding = False

    def _crossfade_in(self, target, beats=2.0):
        """Freeze whatever colors are currently on stage and blend them into `target` (a list of
        (r,g,b) per global light index) over `beats` beats — a smooth cinematic entry for the wave
        scenes (rainbow/ocean) instead of a staccato one-at-a-time cascade. The musical length is
        fixed (not slider-scaled). A hold/preview entry (self._instant) snaps straight to the target
        with no fade — hold is the ONLY thing that skips roll-outs. Bails cleanly if the scene is
        stopped/superseded mid-fade; settles exactly on the target when it finishes.

        Strip devices are SKIPPED here — _set_light floods a strip device as one whole-device color
        (_strip_fill), so fading it toward target (typically dark) over `beats` would visibly dim the
        ENTIRE physical strip to black before the scene's own continuous per-segment loop ever runs.
        The strip just keeps showing its prior content through the bulb crossfade, then the caller's
        _strip_reset() + main loop take over within one flush tick (~25ms) — no lingering blackout."""
        n = self._n()
        m = min(n, len(target))
        bulb_idx = [i for i in range(m) if i not in self._strip_indices]
        if self._instant:
            for i in bulb_idx:
                self._set_light(i, *target[i])
            return
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]
        dur = max(0.2, beats * self.tap.beat_seconds)
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            frac = (time.monotonic() - t0) / dur
            if frac >= 1.0:
                break
            e = frac * frac * (3 - 2 * frac)   # smoothstep ease in/out
            for i in bulb_idx:
                start = prev[i] if i < len(prev) else (0, 0, 0)
                nr, ng, nb = _hsv_lerp_rgb(start, target[i], e)
                self._set_light(i, int(nr), int(ng), int(nb))
            self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider)
        if not self._tls.stop.is_set() and self._is_current():
            for i in bulb_idx:
                self._set_light(i, *target[i])

    LOCATION_SCENES = frozenset({'front', 'back', 'left', 'right', 'center', 'centerfront'})

    def _apply_drift_to_scene(self, from_color_change=False):
        # Location scenes: push the SAME flat frame the maintenance loop paints, over the
        # exact index set the running thread owns. Single pattern from both writers = no
        # flicker. Skip while _active_indices is empty (mid-switch) so we never blank all.
        # A user color change is a one-shot push in a static scene — force it so the
        # per-bulb rate cap can't drop it and leave the wrong color showing (drift ticks
        # are periodic, so they don't need to bypass the cap).
        # A discrete user/auto color change no longer snaps location/all flat — the scene's
        # maintenance loop flows it in via its sequence (it watches self._color_dirty). And a
        # drift tick must NOT flat-push while that flow-in is pending, or it would snap the new
        # color before the sweep runs. So bail in both cases; drift ticks otherwise push flat as
        # before for smooth hue wander.
        if from_color_change or self._color_dirty:
            return
        if self.current in self.LOCATION_SCENES:
            if self._active_indices:
                self._set_indices(self._active_indices, *self.live_color)
        elif self.current == 'all':
            self._set_all(*self.live_color)
        # rainbow / ocean / other animated scenes read live_color dynamically — no push needed

    def _rollout_step(self):
        """Half-beat step time for breathing/sequence entry cascades, scaled by the current
        scene's speed slider so ultra rolls out fast (was pure-beat, ignored the slider). Min 40ms."""
        speed = max(0, min(3, self.scene_speeds.get(self.current, 1)))
        return max(0.04, 0.5 * self.tap.beat_seconds * self.ROLLOUT_SPEED[speed])

    def _rollout_step_beats(self):
        """The generic roll-out step expressed in BEATS (not seconds) — the base step for
        _cascade_plan on the geometric/disco entries. Fixed at the Slow tier for every scene
        (no longer scaled by the scene's own speed slider — most scenes read as barely
        different from each other across Slow/Med/Fast/Ultra, so the entry roll-out is now one
        deliberate, consistent pace matching Chase/Rainbow's plain-fade entries), EXCEPT Disco,
        which gets its own dedicated 2x-Ultra pace so its generic reveal gate doesn't
        bottleneck the faster fill-in _disco_loop already does on its own (see SPEED_DISCO)."""
        if self.current == "disco":
            return 0.5 * (self.ROLLOUT_SPEED[3] / 2)
        return 0.5 * self.ROLLOUT_SPEED[0]

    def _density(self, n):
        """Bulbs changed per beat-tick for Disco/Sparkle: 1, then +1 each time n passes a
        DENSITY_STEPS threshold (ramps 1→6 across the stage sizes). ≤16 bulbs → 1 (unchanged)."""
        return 1 + sum(n > t for t in self.DENSITY_STEPS)

    def _speed_tier(self, n):
        """Power-of-2 MOTION multiplier for sweep scenes (Split/Shift): 1× up to 15 bulbs, then
        doubling each time the count doubles past 8 — 16→2×, 32→4×, 64→8×, 128→16×… No cap; the
        per-step 0.03s floors at the call sites keep a giant rig from outrunning the send cap.
        Powers of 2 keep the faster step on the BPM grid (½→¼→⅛…). Small rigs are unchanged."""
        if n < 16:
            return 1
        return 2 ** int(math.floor(math.log2(n / 8.0)))

    def _entry_wait(self, step_t):
        """Pause between steps of an entry roll-out — but skip it when the scene was entered
        instantly (a hold/preview), so the scene snaps straight to its steady pattern with no
        build-up. Hold (to or from) is the ONLY thing that skips roll-outs."""
        if self._instant:
            return
        self._tls.stop.wait(step_t)

    def _cascade_plan(self, zone_len, base_step_beats):
        """Size-aware entry-cascade timing. Returns (step_beats, bulbs_per_step) for revealing
        `zone_len` bulbs whose normal per-bulb step is `base_step_beats` (in beats).

        Small zones are UNCHANGED (one bulb per step at the scene's own step). When the straight
        sweep would exceed a gently-growing time budget (∝√count, capped), we first SUBDIVIDE the
        step down the musical grid (½→1⁄16 beat) — staying locked to the BPM — and only past the
        1⁄16-beat floor do we CHUNK (reveal several bulbs per step). Total roll-out then eases from
        ~2 beats (small) to ~3 beats (100) instead of growing linearly to 25+ beats."""
        if zone_len <= 1:
            return base_step_beats, 1
        budget = min(self.CASCADE_BUDGET_MAX,
                     max(self.CASCADE_BUDGET_MIN, self.CASCADE_BUDGET_K * math.sqrt(zone_len)))
        if zone_len * base_step_beats <= budget:
            return base_step_beats, 1          # small rig → unchanged
        for g in self.CASCADE_GRID:            # coarsest grid step whose full sweep fits the budget
            if zone_len * g <= budget:
                return g, 1
        floor = self.CASCADE_GRID[-1]          # past the 1⁄16-beat floor → chunk
        k = max(1, math.ceil(zone_len * floor / budget))
        return floor, k

    def _flyby_slots(self, ordered_devs, base_step_beats):
        """Reveal schedule for a DEVICE-sequential rollout where a strip "flies by": the sweep
        spends ONE device-step on a whole strip — its segments revealed at sub-step offsets
        inside that step — instead of a full step per segment (which made a 15-seg strip stall
        the sweep ~15× longer than a bulb). Timing is planned on DEVICE count, so a strip
        doesn't inflate the cascade budget either. Returns (sched, total_s): sched is
        [(offset_s, slot), ...] sorted by offset; total_s is when the last step ends."""
        if not ordered_devs:
            return [], 0.0
        step_beats, k = self._cascade_plan(len(ordered_devs), base_step_beats)
        step_t = max(0.03, step_beats * self.tap.beat_seconds)
        sched = []
        for di, dev in enumerate(ordered_devs):
            t_dev = (di // k) * step_t
            # _cell_slots, not _dev_slot_list: a per-segment strip's placed cell is ONE bulb-like
            # step (just its segment), never the whole strip riding its anchor cell's turn.
            slots = self._cell_slots(dev)
            for j, slot in enumerate(slots):
                sched.append((t_dev + step_t * j / len(slots), slot))
        sched.sort(key=lambda e: e[0])
        total = (((len(ordered_devs) - 1) // k) + 1) * step_t
        return sched, total

    def _strip_reveal_beats(self, seg_count, base_step_beats):
        """Total beats for a strip's OWN immediate internal reveal (see _location_entry /
        _repaint_or_sweep) — bucketed by segment count via STRIP_REVEAL_BUCKETS rather than
        scaled continuously, so tiers can be tuned independently on the rig. Falls back to
        base_step_beats (unbucketed) if seg_count is degenerate."""
        if seg_count <= 1:
            return base_step_beats
        for cap, beats in self.STRIP_REVEAL_BUCKETS:
            if seg_count <= cap:
                return beats
        return self.STRIP_REVEAL_BUCKETS[-1][1]

    def _gateable_slots(self):
        """Slots the entry-gate reveal cascade staggers this scene entry. When the current scene's
        gate_strips flag (SCENE_ROLLOUT) is off — the default — this is bulb (flood) slots only:
        every strip segment is exempt from the reveal gate entirely and renders live from frame
        one (see _set_slot), so a strip's own animation never waits for "stage order" to reach it.
        When the flag is on (Ocean/Mirror/Subdivide/Disco — scenes whose visual identity is a
        single field or dissolve spanning bulbs AND segments together), every slot participates,
        exactly as before this flag existed."""
        if not self._slots:
            return list(range(self._n()))
        if self._gate_strips_flag:
            return list(range(len(self._slots)))
        return [i for i, (dev, seg) in enumerate(self._slots) if seg == 0]

    def _build_entry_gate(self, kind):
        """Build the reveal gate for a SCENE_ENTRY kind: every GATEABLE render slot (see
        _gateable_slots) gets a reveal time, and _set_slot silently drops writes to a slot before
        its time — so the previous displayed state (bulb color / strip wire) persists there until
        the new scene "reaches" it. Timing rides _cascade_plan, so the reveal paces exactly like
        the location cascades (beat-synced, √count-budgeted). Returns {'reveal': {slot: t_mono},
        'until': t_mono}."""
        order = self._gateable_slots()
        n = len(order)
        if kind == "dissolve":
            random.shuffle(order)
        else:
            # Center over the real stage points: mapped device cells, plus every user-placed cell
            # of a per-segment ("Strip" unchecked) device — those segments ARE the stage, each one
            # a bulb in its own right. Grid-EXTENSION strip cells stay excluded so a strip marching
            # off to one side doesn't drag the center toward itself.
            dev_pts = []
            for dev, ip in enumerate(self.light_map):
                if ip is None:
                    continue
                placed = self._dev_seg_placement(dev, ip, self._seg_counts.get(dev, 1))
                dev_pts.extend(placed if placed else [self._cell(dev)])
            if not dev_pts:
                min_x, min_y, max_x, max_y, _, _ = self._field_extents()
            else:
                min_x, max_x = min(p[0] for p in dev_pts), max(p[0] for p in dev_pts)
                min_y, max_y = min(p[1] for p in dev_pts), max(p[1] for p in dev_pts)
            cx, cy = (min_x + max_x) / 2.0, (min_y + max_y) / 2.0
            if kind == "bloom":     # center-out, Euclidean (the fireworks blast shape)
                order.sort(key=lambda s: math.hypot(self._cell_slot(s)[0] - cx,
                                                    self._cell_slot(s)[1] - cy))
            else:                   # converge: from the SIDES in — x-distance, farthest first
                order.sort(key=lambda s: -abs(self._cell_slot(s)[0] - cx))
        step_beats, k = self._cascade_plan(n, self._rollout_step_beats())
        step_t = max(0.03, step_beats * self.tap.beat_seconds)
        t0 = time.monotonic()
        reveal = {slot: t0 + (i // k) * step_t for i, slot in enumerate(order)}
        return {"reveal": reveal, "until": t0 + (((n - 1) // k) + 1) * step_t}

    def _cascade(self, ordered, r, g, b, base_step_beats):
        """Reveal `ordered` bulbs as a beat-synced entry cascade in a single uniform color, scaled
        for big stages via _cascade_plan. Honors the hold/preview instant-skip. Returns False if
        interrupted."""
        step_beats, k = self._cascade_plan(len(ordered), base_step_beats)
        step_t = max(0.03, step_beats * self.tap.beat_seconds)
        for s in range(0, len(ordered), k):
            if self._tls.stop.is_set():
                return False
            for i in ordered[s:s + k]:
                self._set_light(i, r, g, b)
            self._entry_wait(step_t)
        return True

    def _repaint_or_sweep(self, zone, flat, step_mult=1.0):
        """A location/all maintenance repaint. Normally just calls `flat` (a flat snap that also
        re-asserts non-zone lights off). But when a discrete color change is pending
        (self._color_dirty), wash the new color across the zone one light at a time so it flows
        in via the scene's order instead of snapping the whole stage. The flag stays set for the
        duration so drift ticks don't snap the remainder mid-sweep; it's cleared once the wash
        completes. Returns early (flag intact, reset on the next scene change) if interrupted.
        step_mult scales the reveal pace for this call only (e.g. the "all" scene runs its own
        wash 8x faster than the shared ROLLOUT_SPEED table used by front/back/left/right/etc,
        without touching that table's speed for those other callers)."""
        if not self._color_dirty:
            flat()
            return
        # Wash the new color across the zone as a device sweep for bulbs; a continuous strip is
        # pulled OUT of that device-turn order and starts its own segment reveal at t=0 instead —
        # waiting for the sweep to reach its device turn stalled a big strip's whole change behind
        # one step. A flood = 1 slot = unchanged. See _location_entry for the matching entry-time
        # fix and _strip_reveal_beats for the segment-count-aware pace.
        zone = zone[::random.choice([1, -1])]
        base_step_beats = self._rollout_step_beats() / 2 * step_mult
        bulb_devs = [d for d in zone if len(self._cell_slots(d)) <= 1]
        strip_devs = [d for d in zone if len(self._cell_slots(d)) > 1]
        sched, _ = self._flyby_slots(bulb_devs, base_step_beats)
        beat_s = self.tap.beat_seconds
        for dev in strip_devs:
            slots = self._cell_slots(dev)
            strip_t = max(0.03, self._strip_reveal_beats(len(slots), base_step_beats) * beat_s)
            for j, s in enumerate(slots):
                sched.append((strip_t * j / len(slots), s))
        sched.sort(key=lambda e: e[0])
        t0 = time.monotonic()
        for off, slot in sched:
            if self._tls.stop.is_set() or not self._is_current():
                return
            dt = off - (time.monotonic() - t0)
            if dt > 0:
                self._tls.stop.wait(dt)
                if self._tls.stop.is_set() or not self._is_current():
                    return
            self._set_slot(slot, *self.live_color)
        self._color_dirty = False

    def _scene_intro(self, indices, r, g, b, delay=0.035):
        """Cascade lights on one-at-a-time, random L→R or R→L. Returns False if interrupted."""
        ordered = indices[::random.choice([1, -1])]
        for i in ordered:
            if self._tls.stop.is_set():
                return False
            self._set_light(i, r, g, b)
            time.sleep(delay)
        return True

    def _n(self):
        return len(self.virtual._lights)

    FPS_MIN, FPS_MAX = 6.0, 40.0

    def _frame_dt(self):
        """Source frame interval for the free-running animation loops. Driven by the user's
        target_fps slider (CPU/sim only — the driver's hardcoded MIN_SEND_S gates the wire).
        Clamped to [FPS_MIN, FPS_MAX]."""
        fps = min(self.FPS_MAX, max(self.FPS_MIN, float(self.target_fps or 24.0)))
        return 1.0 / fps

    def _frame_wait_dt(self):
        """Same target rate as _frame_dt(), but tracks a running deadline (per-thread, via
        self._tls) instead of hanging every loop iteration off a fixed sleep duration. A fixed
        `wait(period)` lets each frame's own processing time add directly to the period, so under
        load the actual rate drifts below target instead of holding steady — the same class of
        issue already diagnosed and fixed for the audio clock (see
        audio-clock-envelope-and-rt-instrumentation). Drop-in replacement for every old
        `self._tls.stop.wait(self._frame_dt())` call site: same signature, just pass this instead.
        Resets its own deadline (rather than trying to catch up) if a caller falls more than one
        frame behind — e.g. a genuine stall — so a bad tick doesn't trigger a rapid-fire burst."""
        # Every scene render loop funnels through here once per frame, so this one call
        # attributes whatever scene is currently running. They are separate threads over time,
        # but only one is live at once, so a single "scene" bucket is the right granularity.
        _loop_cpu("scene")
        period = self._frame_dt()
        now = time.monotonic()
        next_tick = getattr(self._tls, 'next_tick', None)
        if next_tick is None:
            next_tick = now + period            # first tick of a scene thread — not lateness
        elif now - next_tick > period:
            _PACE["scene_late"] += 1            # see _PACE — zero cost unless already late
            _PACE["late_ms"] = max(_PACE["late_ms"], (now - next_tick) * 1000.0)
            next_tick = now + period
        else:
            next_tick += period
        self._tls.next_tick = next_tick
        return max(0.0, next_tick - now)

    def set_speed_controls(self, target_fps=None):
        """Live-tune the animation frame rate (CPU/sim only — does not affect bulb wire rate)."""
        if target_fps is not None:
            self.target_fps = min(self.FPS_MAX, max(self.FPS_MIN, float(target_fps)))
        return self.target_fps

    def _two_rows(self):
        """Whether the stage is exactly a 2-row (front/back) layout. Driven by the explicit,
        persisted row_layout (not a light-count guess) so a 1×8 reads as a single row — left/right/
        center run along the one row and there is no bogus front/back split. False for 3–4 rows
        (those take the _multi_row grid paths)."""
        return self.row_layout == 2 and self._n() >= 2

    # ── (row, col) grid model (R ≥ 3) ───────────────────────────────────────────
    # R ≤ 2 keeps the historical n//2 front/back split untouched — the byte-for-byte safety
    # contract for the proven rigs. The helpers below add named-row, column-aligned geometry so a
    # 3–4-row stage can run real depth/diagonal/2D waves.

    def _multi_row(self):
        """3- or 4-row stage → use the generalized grid paths."""
        return self.row_layout >= 3 and self._n() >= 3

    def _row_slots(self):
        """Named row slots present, ordered back → front (see SLOT_*). 3-row is 4-row with one
        outer row dropped, chosen by row_variant ('audience' keeps the front row, 'background'
        the back row)."""
        R = self.row_layout
        if R <= 1:
            return [SLOT_STAGE_FRONT]
        if R == 2:
            return [SLOT_STAGE_BACK, SLOT_STAGE_FRONT]
        if R == 3:
            if self.row_variant == 'background':
                return [SLOT_BACKGROUND, SLOT_STAGE_BACK, SLOT_STAGE_FRONT]
            return [SLOT_STAGE_BACK, SLOT_STAGE_FRONT, SLOT_AUDIENCE]
        return [SLOT_BACKGROUND, SLOT_STAGE_BACK, SLOT_STAGE_FRONT, SLOT_AUDIENCE]

    def _cols(self):
        """Columns per row for the R×C grid. A stored grid_cols is honored ONLY if it's wide enough
        to hold every light (grid_cols × R ≥ n); otherwise it's stale/too-small (e.g. persisted from
        a smaller rig) and would orphan most lights into no row — so fall back to the minimum that
        fits, ceil(n / R). This keeps an intentionally-wide grid (4×25 with trailing nulls) while
        never collapsing a grown rig down to a sliver."""
        R = max(1, self.row_layout)
        need = -(-self._n() // R)   # ceil(n / R) — min cols to fit all lights
        if self.grid_cols and self.grid_cols >= need:
            return self.grid_cols
        return max(1, need)

    def _rows(self):
        """Active rows as lists of global light indices, back → front, row-major by column. R ≤ 2
        reproduces the historical split exactly (back = [0, n//2), front = [n//2, n))."""
        n = self._n()
        if not self._multi_row():
            if not self._two_rows():
                return [list(range(n))]
            return [list(range(0, n // 2)), list(range(n // 2, n))]
        C = self._cols()
        return [list(range(r * C, min((r + 1) * C, n))) for r in range(self.row_layout)]

    def _resolve_disabled_rows(self):
        """(Re)compute which stage indices are frozen from the persisted `disabled_rows` (a set of
        row indices into _rows()'s back→front order). Call after mapping/row-layout changes and on
        load, same pattern as _resolve_seg_counts. A stale row index (row layout shrank since the
        row was disabled) is simply ignored rather than erroring."""
        s = load_settings()
        self._disabled_rows = {int(r) for r in s.get("disabled_rows", [])}
        rows = self._rows()
        indices = set()
        for r in self._disabled_rows:
            if 0 <= r < len(rows):
                indices.update(rows[r])
        self._disabled_row_indices = indices
        self._disabled_row_ips = {self.light_map[i] for i in indices
                                   if i < len(self.light_map) and self.light_map[i] is not None}

    def _resolve_disabled_skus(self):
        """(Re)compute which currently-mapped stage indices belong to a SKU the Devices panel
        has excluded (sku_whitelist) — same live-freeze treatment as _resolve_disabled_rows, so
        unchecking a device type in Devices actually stops commands to it, not just future
        discovery. Reuses _last_scan_devices (ip->sku), already used elsewhere for light_map SKU
        lookups (e.g. per-segment resolution)."""
        whitelist = load_settings().get('sku_whitelist', [])
        indices = set()
        if whitelist:
            for i, ip in enumerate(self.light_map):
                if ip is not None and _last_scan_devices.get(ip, "") not in whitelist:
                    indices.add(i)
        self._disabled_sku_indices = indices
        self._disabled_sku_ips = {self.light_map[i] for i in indices}

    # ── Strips as spatial grid extensions ───────────────────────────────────────
    # The segment count (device_segments) is the single source of truth: an index whose device
    # has >1 segment is in _strip_indices and extends the grid by N render points. A strip on a
    # MIDDLE row extends HORIZONTALLY (lengthens that row); a strip on the top/bottom rows
    # (Audience/Background) extends VERTICALLY, adding a Y/depth dimension the 4-row cap can't
    # reach. Segment 1 sits on the mapped cell; 2..N march outward along that axis (direction
    # flippable + persisted). The user still sees ONE cell — the points are under the hood.

    def _resolve_seg_counts(self):
        """(Re)compute each mapped index's segment count from its SKU and refresh the strip set.
        Called after mapping and after scans. Defaults to a flood (1) for anything unrecognized.

        Every strip is always driven per-segment now (Single Light mode — forcing a strip's SKU
        to report 1 segment and be driven as one whole-device color — was removed 2026-09)."""
        counts, strips = {}, set()
        s = load_settings()
        # "Strip" unchecked → per-segment placement. A per-segment SKU stays MULTI-segment (still
        # razer-streamed per segment), just user-placed at independent stage positions instead of
        # marching outward as one continuous fixture — see _dev_seg_placement/_comet_strip_indices
        # below. Load both the SKU set and the ip→[cells] placements once so _build_slots can read
        # them without disk hits.
        self._per_segment_skus = set(s.get("sku_per_segment", []))
        self._seg_placements = {ip: list(cells)
                                for ip, cells in (s.get("seg_placements", {}) or {}).items()}
        # ip -> {0-based segment indices "don't use this light" excluded} — those cells in
        # _seg_placements are backfilled aliases of a real segment, never to be driven live.
        self._seg_disabled = {ip: set(idxs)
                              for ip, idxs in (s.get("seg_disabled", {}) or {}).items()}
        self._bulb_string_skus = set(s.get("sku_bulb_string", []))
        bulb_string_idx = set()
        for idx, ip in enumerate(self.light_map):
            if ip is None:
                continue
            sku = _last_scan_devices.get(ip, "")
            n = device_segments(sku)
            counts[idx] = n
            if n > 1:
                strips.add(idx)
                if sku in self._bulb_string_skus:
                    bulb_string_idx.add(idx)
        self._seg_counts = counts
        self._strip_indices = strips
        self._bulb_string_indices = bulb_string_idx
        # Per-segment ("Strip" unchecked) devices are still multi-slot hardware (stay in
        # _strip_indices for addressing/output purposes above), but each of their segments is
        # user-placed at its own independent stage position — so scene ANIMATION should treat
        # them like separate bulbs, not drive them as one continuous strip with an order-based
        # comet/chase running end-to-end across segment index 1..N regardless of where each
        # segment actually sits. _comet_strip_indices is the subset that should still get the
        # "one continuous fixture" comet/blob treatment; per-segment devices are excluded so
        # scenes fall through to their normal per-slot/position-based bulb logic instead.
        self._comet_strip_indices = {i for i in strips
                                      if _last_scan_devices.get(self.light_map[i], "")
                                      not in self._per_segment_skus}
        self._build_slots()
        self._resolve_device_delays()
        self._resolve_disabled_rows()   # light_map/row_layout may have just changed underneath it
        self._resolve_disabled_skus()   # ditto for SKU whitelist vs. light_map contents

    DEVICE_DELAY_DEFAULT_STRIP_S = 0.1   # multi-segment strips react faster than bulbs by default
    _pulse_strip_lag = 0.0   # class default so a pulse can never precede _resolve_device_delays

    def _resolve_device_delays(self):
        """(Re)compute each mapped device's output delay: DEVICE_DELAY_DEFAULT_STRIP_S for
        multi-segment strips (they react faster than bulbs), else 0 (no queue, no added latency)."""
        dev_delay, strip_delay = {}, {}
        for idx, ip in enumerate(self.light_map):
            if ip is None:
                continue
            delay = self.DEVICE_DELAY_DEFAULT_STRIP_S if idx in self._strip_indices else 0.0
            dev_delay[idx] = delay
            if idx in self._strip_indices:
                strip_delay[ip] = delay
        self._dev_delay = dev_delay
        self._strip_delay = strip_delay
        # Beat Light's strip lag (see _set_pulse_blend). Scalar, not per-ip: pulse_blend is one
        # attribute on the single shared StripDriver, so a per-strip lag isn't expressible —
        # every strip shares the same default delay today, so the max is exact in practice.
        self._pulse_strip_lag = max(strip_delay.values(), default=0.0)
        self._bulb_delay_buf = {k: v for k, v in self._bulb_delay_buf.items() if k in dev_delay}

    # ── Slot space: the expanded render array ────────────────────────────────────
    # The grid scenes iterate is the SLOT array: a flood is ONE slot at its cell; an N-segment
    # strip is N slots at explicit (x, y) marching outward (via _strip_coords). The browser
    # `virtual` driver and /state stay DEVICE-sized (one square per device — what the user sees);
    # the strip's segments live only in the slot array + the strip output buffer. With no strip
    # present the slot array is 1:1 with devices, so every device-space helper and the no-strip
    # render path are byte-for-byte unchanged.

    def _dev_seg_placement(self, dev, ip, n):
        """The user-placed (x,y) list for a per-segment ("Strip" unchecked) device, or None if this
        device isn't per-segment / has no valid placement. Valid = its SKU is in sku_per_segment and
        _seg_placements[ip] has exactly N cells. Segment 1 sits on the device's own light_map cell."""
        if ip is None or n <= 1:
            return None
        if _last_scan_devices.get(ip, "") not in self._per_segment_skus:
            return None
        cells = self._seg_placements.get(ip)
        if not cells or len(cells) != n:
            return None
        return [self._cell(c) for c in cells]

    def _segment_occupied_cells(self):
        """Every grid cell consumed by a per-segment device's segments (incl. segment 1's own cell).
        light_map only holds the device once (at segment 1); segments 2..N live at these extra cells,
        which mapping must treat as occupied and /state must not report as empty."""
        cells = set()
        for dev, ip in enumerate(self.light_map):
            if ip is None or self._seg_counts.get(dev, 1) <= 1:
                continue   # skip a device with only 1 segment (a bulb, or a non-strip SKU)
            placement = self._seg_placements.get(ip)
            if placement and _last_scan_devices.get(ip, "") in self._per_segment_skus:
                cells.update(placement)
        return cells

    def _segment_lights_state(self):
        """Per-cell colors for per-segment ("Strip" unchecked) devices, so the UI can draw each
        segment as its own circle showing its own live color. { cell_idx(str): {r,g,b,on} } sourced
        from the strip output buffer (_strip_buf[ip], per-segment (r,g,b))."""
        out = {}
        with self._strip_lock:
            bufs = {ip: list(buf) for ip, buf in self._strip_buf.items()}
        for dev, ip in enumerate(self.light_map):
            if ip is None or self._seg_counts.get(dev, 1) <= 1:
                continue   # skip a device with only 1 segment (a bulb, or a non-strip SKU)
            placement = self._seg_placements.get(ip)
            if not placement or _last_scan_devices.get(ip, "") not in self._per_segment_skus:
                continue
            buf = bufs.get(ip)
            for k, cell in enumerate(placement):
                col = buf[k] if (buf and k < len(buf) and buf[k] is not None) else (0, 0, 0)
                r, g, b = col
                out[str(cell)] = {"r": r, "g": g, "b": b, "on": bool(r or g or b)}
        return out

    def _strip_square_colors(self):
        """Full per-segment color list for grid-extension ("Strip" checked, single-square) devices,
        so the UI can paint the square as a blur of its N segments instead of one flat color.
        { dev_idx(str): [[r,g,b], ...] } sourced from the same _strip_buf the physical strip gets."""
        out = {}
        with self._strip_lock:
            bufs = {ip: list(buf) for ip, buf in self._strip_buf.items()}
        for dev in self._strip_indices:
            ip = self.light_map[dev] if dev < len(self.light_map) else None
            if ip is None or self._seg_counts.get(dev, 1) <= 1:
                continue
            placement = self._seg_placements.get(ip)
            if placement and _last_scan_devices.get(ip, "") in self._per_segment_skus:
                continue   # per-segment devices already get individual circles
            buf = bufs.get(ip)
            if not buf:
                continue
            # Spatial order, not wire order: _strip_buf is indexed by PHYSICAL segment, so on a
            # flipped strip a straight dump paints the UI square's blur running the opposite way
            # to the real stage. Walk the device's slots (already spatial) and pull each one's own
            # segment out of the buffer instead.
            out[str(dev)] = [list(buf[sg - 1]) if 0 < sg <= len(buf) and buf[sg - 1] is not None
                             else [0, 0, 0]
                             for sg in (self._slots[s][1] for s in self._dev_slot_list(dev))]
        return out

    def _build_slots(self):
        """Build the slot table from the current light_map + resolved segment counts. Each slot is
        (device_idx, seg) where seg=0 is a flood and seg∈[1..N] a strip segment; _slot_xy holds the
        matching (x, y). Also caches per-strip segment count (_strip_n, keyed by IP) and each
        device's anchor slot (the seg-1 slot whose color mirrors to the UI square)."""
        slots, xy, anchor, strip_n = [], [], {}, {}
        per_seg_cell_slot, per_seg_dev_cells, seg_pos = {}, {}, {}
        for dev, ip in enumerate(self.light_map):
            n = self._seg_counts.get(dev, 1)
            if dev in self._strip_indices and n > 1 and ip is not None:
                # Per-segment ("Strip" unchecked): each segment's cell is user-chosen. Otherwise the
                # strip is a grid-extension square marching outward from its mapped cell.
                placed = self._dev_seg_placement(dev, ip, n)
                coords = placed if placed is not None else self._strip_coords(dev, n)
                # Which physical segment each spatial point drives. Per-segment placement is 1..N
                # by construction (the operator placed each segment individually, so there is
                # nothing to flip — and the UI hides Flip ⇄ for those); a grid-extension strip
                # takes the flip here. See _strip_seg_order.
                seg_nums = (list(range(1, n + 1)) if placed is not None
                            else self._strip_seg_order(dev, n))
                strip_n[ip] = n
                mapped = self._cell(dev)   # the UI square mirrors whichever segment sits on the cell
                anchor_k = 0 if placed is not None else next(
                    (k for k in range(n) if coords[k] == mapped), 0)
                if placed is not None:
                    cells = self._seg_placements[ip]   # valid: _dev_seg_placement checked len == n
                    per_seg_dev_cells[dev] = list(cells)
                    for k in range(n):
                        per_seg_cell_slot[cells[k]] = len(slots) + k
                for k in range(n):
                    if k == anchor_k:
                        anchor[dev] = len(slots)
                    # k is the SPATIAL index along the strip (0 = nearest the mapped cell). Kept
                    # separately from the segment number because a flip makes them differ, and the
                    # hold/rollout wave below wants to travel across the STAGE, not along the wire.
                    seg_pos[len(slots)] = k
                    slots.append((dev, seg_nums[k]))
                    xy.append(coords[k])
            else:
                anchor[dev] = len(slots)
                slots.append((dev, 0))
                xy.append(self._cell(dev))
        dev_lists = {}
        for s, (dev, _) in enumerate(slots):
            dev_lists.setdefault(dev, []).append(s)
        self._slots = slots
        self._slot_xy = xy
        self._dev_anchor = anchor
        self._strip_n = strip_n
        # device_idx -> [slot_idx, ...] in SPATIAL order along the strip (nearest the mapped cell
        # first). Equals physical segment order only on an unflipped strip — see _strip_seg_order.
        self._dev_slot_lists = dev_lists
        self._slot_seg_pos = seg_pos       # strip slot_idx -> its spatial index within the device
        self._per_seg_cell_slot = per_seg_cell_slot
        self._per_seg_dev_cells = per_seg_dev_cells
        # Drop any strip that is no longer rendered per-segment (e.g. its manual sku_segments
        # override dropped to 1): the flush loop drives EVERY ip that still has a buffer, so a
        # stale buffer would keep streaming razer frames and fight the new whole-device color,
        # leaving it "stuck" in multi. Purging here + razer_exit lets the colorwc flood path take
        # over cleanly (colorwc is ignored/undefined while razer streaming is active). A device
        # coming back to strip mode re-activates and repaints fresh.
        dropped = []
        with self._strip_lock:
            for ip in [ip for ip in self._strip_buf if ip not in strip_n]:
                self._strip_buf.pop(ip, None)
                dropped.append(ip)
        # Restart insurance: a physically multi-segment device NOT driven per-segment right now
        # (e.g. a manual sku_segments override) must not be stranded in razer mode by an earlier
        # run — the server's razer state dies with the process, the strip's doesn't. razer_exit is
        # one harmless UDP
        # packet, so sweep every such ip on each rebuild, not just the freshly-dropped ones.
        if self.real:
            for idx, ip in enumerate(self.light_map):
                if ip is None or ip in strip_n:
                    continue
                if device_segments(_last_scan_devices.get(ip, "")) > 1:
                    self.strips.razer_exit(ip)
                    if ip not in dropped:
                        continue
                    self.strips.invalidate(ip)
                    # Snap the just-dropped strip to a whole-device color right now, so it can't
                    # freeze on its last frame if the running scene doesn't repaint that cell
                    # immediately. The next flood frame (GoveeDriver colorwc) refines it.
                    r, g, b = self.live_color
                    self.strips.fill(ip, r, g, b, on=True, force=True)

    def _n_slots(self):
        # Falls back to device space before the slot table is first built (e.g. the pre-map idle
        # animation on the virtual grid), so a scene always has cells to paint.
        return len(self._slots) if self._slots else self._n()

    def _cell_slot(self, slot):
        """The (x, y) grid coordinate of a render slot (slot space). Mirrors _cell for floods."""
        return self._slot_xy[slot] if slot < len(self._slot_xy) else self._cell(slot)

    def _field_extents(self):
        """(min_x, min_y, max_x, max_y, max_d, span_x) over every slot cell — the normalization
        span a continuous-field scene samples across, so floods + strip segments share one field.
        With no strip this is just the flood grid's extents."""
        pts = self._slot_xy or [(0, 0)]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        max_d = max((max_x - min_x) + (max_y - min_y), 1)
        return min_x, min_y, max_x, max_y, max_d, max(max_x - min_x, 1)

    def _dev_seg_slot(self, dev, seg):
        """The render slot driving PHYSICAL segment `seg` (1-based) of `dev`, or None. Position
        within _dev_slot_list is spatial order, which equals segment order only on an unflipped
        grid-extension strip — so a per-segment tap/hold must look the segment up, not index it."""
        for s in self._dev_slot_list(dev):
            if s < len(self._slots) and self._slots[s][1] == seg:
                return s
        return None

    def _dev_slot_list(self, dev):
        """Slot indices for a device in segment order. One entry for a flood; N entries (seg 1..N)
        for a strip. Fast: precomputed in _build_slots. Falls back to a direct anchor lookup."""
        lst = self._dev_slot_lists.get(dev)
        if lst is not None:
            return lst
        a = self._dev_anchor.get(dev, dev)
        return [a]

    def _live_slot_list(self):
        """Render slots that can actually light up: the device is mapped, and (for a strip
        segment) it isn't a "don't use this light" alias (_seg_disabled — the flush loop forces
        those black). The counting scenes (Disco/Sparkle) draw their update orders from THIS
        rather than every slot, so a beat-tick never lands on an empty cell or a dead segment
        and visibly changes nothing — which read as a randomly skipped beat. Pre-map (no slot
        table) falls back to device space, same as _n_slots."""
        if not self._slots:
            return list(range(self._n()))
        out = []
        for slot, (dev, seg) in enumerate(self._slots):
            ip = self.light_map[dev] if dev < len(self.light_map) else None
            if ip is None:
                continue
            if seg > 0 and (seg - 1) in self._seg_disabled.get(ip, ()):
                continue
            out.append(slot)
        return out

    def _cell_slots(self, cell):
        """Render slots that physically live at a stage CELL — the location-scene view, where a
        per-segment strip's placed cell is one independent bulb: that cell -> just its one segment
        slot (never the whole device); a device's own cell -> all its slots (a continuous strip
        still 'flies by' as one fixture); an empty cell -> nothing. Pre-map (no slot table) falls
        back to device space, where slot index == cell."""
        if not self._slots:
            return [cell]
        s = self._per_seg_cell_slot.get(cell)
        if s is not None:
            return [s]
        if self.light_map and cell < len(self.light_map) and self.light_map[cell] is not None:
            return self._dev_slot_list(cell)
        return []

    def _set_cell(self, cell, r, g, b, on=True, force=False):
        """Device-space paint that honors per-segment placement: a per-segment strip's placed cell
        routes to that one segment's render slot (so location scenes light/darken each segment by
        its own stage position, like a bulb); every other cell falls through to _set_light
        (bulbs, whole continuous strips, empty cells)."""
        s = self._per_seg_cell_slot.get(cell)
        if s is not None:
            self._set_slot(s, r, g, b, on, force=force)
            return
        self._set_light(cell, r, g, b, on, force=force)

    def _device_extents(self):
        """(min_x, min_y, max_x, max_y) from device cells only — ignores strip segment extensions.
        Used so geometry that should reflect the real stage size (explosion center, etc.) isn't
        skewed by a strip that extends far off to one side."""
        pts = [self._cell(i) for i in range(self._n())
               if self.light_map and i < len(self.light_map) and self.light_map[i] is not None]
        if not pts:
            return 0, 0, 0, 0
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def _rows_slots(self):
        """The expanded grid as rows of SLOT indices for 2D scenes, split by each slot's REAL
        (x, y) — never by device order, since a per-segment strip's segments can be placed across
        both rows while sharing one device index. Multi-row → bucket by y (a horizontal strip
        lengthens its row; a vertical strip adds depth rows); 2-row → back/front by y, with a
        vertical extension folded into its nearer row so the layout stays exactly two rows;
        1-row → one row. With no strip this equals _rows() exactly (slots are 1:1 with devices),
        so the no-strip 2D look is unchanged."""
        if not self._strip_indices:
            return self._rows()
        if self._multi_row():
            buckets = {}
            for s, (x, y) in enumerate(self._slot_xy):
                buckets.setdefault(y, []).append((x, s))
            return [[s for _, s in sorted(buckets[y])] for y in sorted(buckets)]
        if self._two_rows():
            back, front = [], []
            for s, (x, y) in enumerate(self._slot_xy):
                (back if y < 0.5 else front).append((x, s))
            return [[s for _, s in sorted(back)], [s for _, s in sorted(front)]]
        return [list(range(len(self._slots)))]

    # ── Strip output buffer + flush thread ───────────────────────────────────────
    def _strip_fill(self, ip, r, g, b, on=True):
        """Buffer a whole-device color for a strip (every segment the same) — the universal path
        for every scene that treats the strip as one coherent color. off → genuinely black: unlike
        the bulb driver's near-black-keeps-it-powered trick (there's no real power opcode either
        way — colorwc is always what's sent, see GoveeDriver._send_ip), a strip's many LEDs made
        (1,1,1) visibly glow as a line of light even though a single flood bulb at the same value
        read as off — so Off (and any other on=False write) goes to true (0,0,0) here."""
        if ip is None:
            return
        n = self._strip_n.get(ip, 1)
        col = (int(r), int(g), int(b)) if on else (0, 0, 0)
        with self._strip_lock:
            self._strip_buf[ip] = [col] * n

    def _note_fill_raw(self, dev, r, g, b, on):
        """Mirror a whole-device write into _strip_raw_buf (PRE-window color). _set_slot keeps this
        buffer honest for per-segment scenes, but the whole-device paths (_strip_fill /
        _strip_highlight_write callers) used to skip it — so after Off or a flood, everything that
        reads it as "what the strip currently shows" (entry blends, hold rollouts, per-segment
        holds) resurrected the previous scene's pattern. Call with the same pre-window color the
        fill was derived from, right where the fill happens."""
        for slot in self._dev_slot_list(dev):
            self._strip_raw_buf[slot] = (r, g, b, on)

    def _strip_write_seg(self, ip, seg, r, g, b, on=True):
        """Buffer one segment's color (the per-segment field path: rainbow, fireworks, …)."""
        if ip is None:
            return
        n = self._strip_n.get(ip, 1)
        if seg < 1 or seg > n:
            return
        col = (int(r), int(g), int(b)) if on else (0, 0, 0)
        with self._strip_lock:
            buf = self._strip_buf.get(ip)
            if buf is None or len(buf) != n:
                buf = [(0, 0, 0)] * n
                self._strip_buf[ip] = buf
            buf[seg - 1] = col

    def _strip_reset(self):
        """Snap every mapped strip to dark for a clean scene handoff: overwrite its buffer with black
        so the very next flush tick (≤25 ms) streams an all-dark razer frame. No colorwc, no drain —
        a razer frame replaces the previous one instantly, so there is no backlog to clear (that was
        the ptReal era). Call ONCE at a strip-driving scene's entry (not per frame)."""
        if not self.real:
            return
        with self._strip_lock:
            for dev in list(self._strip_indices):
                ip = self.light_map[dev] if dev < len(self.light_map) else None
                if ip is None:
                    continue
                self._strip_buf[ip] = [(0, 0, 0)] * self._strip_n.get(ip, 1)

    def _slew_toward(self, ip, target, dt):
        """Ease a strip's displayed color toward `target` over ~_strip_slew_s — the soft transition for
        the abrupt all-at-once scenes (all/checkers/everywhere/location) and Update-color. Returns the
        per-segment color list to actually stream. When slew ≤ 0 (off/strobe and the self-smoothing
        animated scenes) or the segment count changed, it snaps to `target` and returns it byte-for-byte
        — exact pre-slew behavior, so identical frames still get skipped downstream. Flush-thread only
        (no lock needed); `_strip_wire` holds float precision so slow ramps don't stair-step.

        During the scene-entry window (_strip_entry_until) the entry fade wins over the scene's
        steady-state slew: _strip_wire survives scene switches, so the ease starts from the colors
        physically on the LEDs — no snapshot of the previous scene needed.

        EXCEPT for a segment still owned by a live crossfade rollout's OUTGOING generation
        (_strip_seg_outgoing) — that segment isn't "entering" anything, it's the old scene still
        mid-motion, and chasing its constantly-moving target with a ~STRIP_ENTRY_FADE_S time
        constant just makes it visibly lag behind its own animation. Those segments keep the
        scene's normal steady-state slew instead, per-segment.

        A brief STRIP_ENTRY_FROM_BLACK dim-down (_strip_dim_until/_strip_dim_target, set by
        _set_scene_locked) preempts everything else below for its short window: eases `wire`
        toward the dim target over STRIP_DIM_EASE_S instead of toward `target`, so even the
        dim-down itself is a fade, not the instant same-tick snap this used to be. Once that
        window closes, normal entry/steady-state easing (toward `target`, above) resumes exactly
        where the dim-ease left `wire` — no seam."""
        wire = self._strip_wire.get(ip)
        if wire is None or len(wire) != len(target):
            self._strip_wire[ip] = [(float(r), float(g), float(b)) for (r, g, b) in target]
            return target
        now = time.monotonic()
        dim_target = self._strip_dim_target.get(ip) if now < self._strip_dim_until else None
        if dim_target is not None and len(dim_target) == len(target):
            out = []
            alpha = min(1.0, (dt / self.STRIP_DIM_EASE_S) * 3.0)
            for i, (dr, dg, db) in enumerate(dim_target):
                cr, cg, cb = wire[i]
                cr += (dr - cr) * alpha
                cg += (dg - cg) * alpha
                cb += (db - cb) * alpha
                wire[i] = (cr, cg, cb)
                out.append((int(round(cr)), int(round(cg)), int(round(cb))))
            return out
        entry_active = now < self._strip_entry_until
        base_slew = self._strip_slew_s
        if not entry_active and base_slew <= 0:
            self._strip_wire[ip] = [(float(r), float(g), float(b)) for (r, g, b) in target]
            return target
        # Exponential ease: ~3 time-constants across `slew` ≈ a full fade in ~slew seconds, and it
        # stays smooth when the target MOVES mid-fade (the checkers 2-beat swap, a location cascade
        # revealing one segment at a time). alpha caps at 1.0 so a long dt (stall) just snaps, no overshoot.
        out = []
        for i, (tr, tg, tb) in enumerate(target):
            seg = i + 1
            if entry_active and (ip, seg) not in self._strip_seg_outgoing:
                slew = max(base_slew, self.STRIP_ENTRY_FADE_S)
            else:
                slew = base_slew
            cr, cg, cb = wire[i]
            if slew <= 0:
                cr, cg, cb = float(tr), float(tg), float(tb)
            else:
                # Plain RGB lerp, NOT the HSV shortest-arc blend used elsewhere: this runs in the
                # 40Hz flush loop for EVERY segment of every strip on EVERY tick, unconditionally
                # (not gated by scene or fade activity) — two colorsys conversions per segment here
                # measurably spiked cpu_load1 (~3 -> 18+ climbing) live on the router. RGB muddiness
                # is a much smaller visual cost than that. See [[scene-smoothness-hsv-crossfade]].
                alpha = min(1.0, (dt / slew) * 3.0)
                cr += (tr - cr) * alpha
                cg += (tg - cg) * alpha
                cb += (tb - cb) * alpha
            wire[i] = (cr, cg, cb)
            out.append((int(round(cr)), int(round(cg)), int(round(cb))))
        return out

    def _strip_flush_loop(self):
        """Steady ~40 Hz streaming flush (razer streaming is hardware-proven at 40 FPS on the
        H618F): send each strip's latest buffered colors as ONE whole-strip razer frame. StripDriver.frame skips unchanged frames (with a KEEPALIVE_S idempotent refresh
        that heals dropped packets) and handles razer activation/re-arming itself — so this loop is
        just buffer → frame. No pacing, drain, or per-segment healing: razer frames are replace-latest
        on the device, the whole reason the ptReal lane (queue + drops) was abandoned. Always running,
        fully guarded — a strip error can never take down the show.

        Each ip may carry a calibrated output delay (self._strip_delay, from the Devices menu —
        see _resolve_device_delays); a delay-line queue holds recent frames and releases the newest
        one old enough to satisfy it, so a strip can be made to lag the bulbs on purpose instead of
        reacting faster than them. delay==0 (the common case once a device isn't a strip) skips the
        queue entirely and sends straight through, unchanged from before this existed."""
        delay_hist = {}   # ip -> deque[(monotonic_ts, colors)]
        prev_t = time.monotonic()
        next_tick = prev_t + 0.025
        while not self._strip_flush_stop.is_set():
            try:
                # Iterations/sec, so "the strips update less often" can be split into its two
                # very different causes: a flush loop running slower than its 40Hz target
                # (flush_hz falls) versus a loop keeping pace but sending nothing because
                # StripDriver.frame is deduping or throttling (flush_hz holds, strip_fps falls).
                _PACE["flush_ticks"] += 1
                _loop_cpu("flush")
                with self._strip_lock:
                    suppress = self._strip_mapping_suppress | self._disabled_row_ips | self._disabled_sku_ips
                    snap = {ip: list(self._strip_buf[ip]) for ip in self._strip_buf
                            if ip not in suppress}
                now = time.monotonic()
                dt = now - prev_t
                prev_t = now
                for ip, buf in snap.items():
                    colors = [c if c is not None else (0, 0, 0) for c in buf]
                    colors = self._slew_toward(ip, colors, dt)   # soft fade on abrupt scenes (0 = snap)
                    off_idx = self._seg_disabled.get(ip)
                    if off_idx:
                        # "Don't use this light" on one segment of this strip — its cell in the
                        # array above is a backfilled alias of a real neighbor (kept only so this
                        # array stays the right length), so force it black here, AFTER slew, or
                        # the real, working LED at that physical segment lights up live even
                        # though the map shows nothing there.
                        for k in off_idx:
                            if 0 <= k < len(colors):
                                colors[k] = (0, 0, 0)
                    is_bridge = ip in self._bridge_strip_ips
                    keepalive = (StripDriver.BRIDGE_KEEPALIVE_S if is_bridge
                                 else None)   # None -> StripDriver.frame's own KEEPALIVE_S default
                    min_interval = StripDriver.BRIDGE_MIN_SEND_S if is_bridge else None
                    delay = self._strip_delay.get(ip, 0.0)
                    if delay <= 0:
                        delay_hist.pop(ip, None)
                        self.strips.frame(ip, colors, keepalive=keepalive, min_interval=min_interval)
                        continue
                    dq = delay_hist.setdefault(ip, deque())
                    dq.append((now, colors))
                    send = None
                    while dq and dq[0][0] <= now - delay:
                        send = dq.popleft()
                    while len(dq) > 200:   # safety cap if delay is set very large
                        dq.popleft()
                    if send is not None:
                        self.strips.frame(ip, send[1], keepalive=keepalive, min_interval=min_interval)
            except Exception:
                pass
            # Deadline-based pacing, not a fixed wait(0.025): a fixed sleep lets each tick's own
            # processing time add directly to the period, so the real rate silently drifts below
            # 40Hz under load instead of holding steady — same class of fix as _frame_wait_dt()
            # (stage_lighting.py ~6282) for the per-scene render loops, applied here since this
            # loop doesn't use that thread-local mechanism (single always-on thread, not one of the
            # per-scene worker threads _frame_wait_dt is scoped to). Resets rather than tries to
            # catch up if a tick falls more than one period behind (a genuine stall), so a bad tick
            # doesn't trigger a rapid-fire burst.
            now = time.monotonic()
            if now - next_tick > 0.025:
                # This tick was already late enough to give up catching up. Until now that
                # fact was discarded; record it (see _PACE) — for a held strip under Sparkle
                # this loop is the thing that actually falls behind, so this counter is the
                # direct measurement of "how behind are we".
                _PACE["flush_late"] += 1
                _PACE["late_ms"] = max(_PACE["late_ms"], (now - next_tick) * 1000.0)
                next_tick = now + 0.025
            else:
                next_tick += 0.025
            self._strip_flush_stop.wait(max(0.0, next_tick - time.monotonic()))

    def _strip_watchdog_loop(self):
        """Event-driven razer re-arm: every STRIP_WATCH_S, unicast the same harmless discovery
        probe the health monitor uses to each razer-armed strip (proven not to disturb the light
        path — unlike a blind periodic razer-ON, which visibly re-inits streaming on some SKUs:
        the H61D3 rope blinked once per re-send, forever). A strip that misses its miss-threshold
        probes in a row and then answers again has power-cycled or dropped Wi-Fi — its razer state
        died with it while ours lived on — so rearm() it: the very next flush tick redoes the full
        first-activation and it rejoins the stream, roughly as fast as the old blind 3s re-arm did.
        Skipped while mapping (mapping owns discovery and the strips). A false positive (probe UDP
        lost that many times in a row) costs one redundant activation blink — rare and
        self-limiting.

        A strip whose ip falls under settings.bridge_prefixes uses STRIP_WATCH_MISSES_BRIDGE (1)
        instead of STRIP_WATCH_MISSES (2) — see that constant's comment. 2026-08-28: the HomeNet
        strip sat frozen, mid-show, for the length of a whole contention episode on the router's
        wifi, while this exact probe kept answering the whole time (proven live via /diag: `lan=Y`
        never flipped) — so on its own this loop would never have called rearm() at all, since a
        probe that never registers a miss never crosses ANY threshold. The root cause there was
        the router's AP and its HomeNet bridge uplink sharing one radio (now split), which this
        loop can't detect or fix by itself — no Govee LAN command round-trips the exact channel
        colorwc/razer frames use, so a probe reply can never fully prove frames are landing. A
        tighter threshold for exactly the one population that crosses a second wifi hop is the
        honest version of "detect this faster next time": it shortens the window before any GENUINE
        reachability blip on that link gets treated as trouble, without guessing at delivery this
        loop has no way to actually confirm.

        2026-08-29: even the tightened bridge threshold above only catches a strip that goes
        UNreachable and comes back — it does nothing for a strip that silently exits streaming
        mode while staying fully reachable the whole time (proven live: `lan=Y` never flipped,
        ping had 0% loss, yet the strip was frozen). No probe can distinguish "still obeying
        razer frames" from "still on the LAN" (see StripDriver's BRIDGE_RAZER_REARM_S comment for
        the live A/B that proved this is safe for the HomeNet strip's SKU). So bridge strips
        additionally get an unconditional defensive razer-ON resend on that cadence, independent
        of the miss-counter above — the only way to bound how long a SILENT drop can persist
        without a manual restart."""
        misses = {}
        bridge_razer_last = {}
        while not self._strip_watch_stop.is_set():
            self._strip_watch_stop.wait(self.STRIP_WATCH_S)
            try:
                now = time.monotonic()
                bridge_prefixes = [p for p in load_settings().get('bridge_prefixes', ["192.168.68."]) if p]
                # Refresh _strip_flush_loop's bridge-ip cache here (this loop already pays the
                # load_settings() disk read every STRIP_WATCH_S) so the 40Hz flush loop never
                # touches disk to pick a strip's keepalive. Covers every mapped strip, not just
                # currently-armed ones.
                self._bridge_strip_ips = {ip for ip in self._strip_delay
                                           if any(ip.startswith(p) for p in bridge_prefixes)}
                # _sim_devices: the probe is a real unicast that a simulated strip can't answer,
                # so every one would look permanently unarmed and get re-armed forever.
                if self._simulated or self._mapping_active or self._sim_devices:
                    misses.clear()
                    continue
                with self.strips._lock:
                    armed = list(self.strips._razer_t)
                if not armed:
                    misses.clear()
                    continue
                found = set(discover_govee(timeout=1.0, hint_ips=armed, broadcast=False))
                for ip in armed:
                    threshold = (self.STRIP_WATCH_MISSES_BRIDGE
                                 if any(ip.startswith(p) for p in bridge_prefixes)
                                 else self.STRIP_WATCH_MISSES)
                    if ip in found:
                        if misses.get(ip, 0) >= threshold:
                            print(f"[Strips] {ip} back after {misses[ip]} missed probes — razer re-armed")
                            _diag_record("REARM", f"{ip} back after {misses[ip]} missed probes")
                            self.strips.rearm(ip)
                        misses[ip] = 0
                    else:
                        misses[ip] = misses.get(ip, 0) + 1
                    # Defensive re-assertion for bridge strips only (see docstring above and
                    # StripDriver.BRIDGE_RAZER_REARM_S) — fires regardless of the miss counter,
                    # since a silent streaming-mode exit never registers a miss at all.
                    if any(ip.startswith(p) for p in bridge_prefixes) \
                            and now - bridge_razer_last.get(ip, 0) >= StripDriver.BRIDGE_RAZER_REARM_S:
                        self.strips._send_razer(ip, StripDriver.RAZER_ON_PT)
                        bridge_razer_last[ip] = now
            except Exception:
                pass

    def _dispatch_real(self, index, r, g, b, on, force=False):
        """Write to the real driver, honoring this device's fixed output delay (resolved per-SKU
        into self._dev_delay — see _resolve_device_delays). delay==0 — the default for every
        device except a multi-segment strip — writes straight through with no added latency.

        A row flagged disabled (see _resolve_disabled_rows) or a device whose SKU is excluded
        in the Devices panel (see _resolve_disabled_skus) is frozen at whatever it was last
        showing — every further write is dropped here, the single common sink every bulb write
        (_set_light, _set_indices, _set_all) funnels through. Mapping's own direct UDP sends
        bypass this entirely (by design — a disabled row still has to be usable for calibration)."""
        if index in self._disabled_row_indices or index in self._disabled_sku_indices:
            return
        delay = self._dev_delay.get(index, 0.0)
        if delay <= 0:
            self.real.set_light(index, r, g, b, on, force=force)
            return
        dq = self._bulb_delay_buf.setdefault(index, deque())
        dq.append((time.monotonic(), r, g, b, on, force))
        while len(dq) > 400:
            dq.popleft()

    def _bulb_delay_flush_loop(self):
        """Companion to _dispatch_real: releases queued bulb writes once they're old enough to
        satisfy their device's delay. Nothing queues here at all unless a device's delay has been
        explicitly calibrated above 0 in the Devices menu."""
        while not self._delay_flush_stop.is_set():
            try:
                now = time.monotonic()
                for dev, dq in list(self._bulb_delay_buf.items()):
                    delay = self._dev_delay.get(dev, 0.0)
                    send = None
                    while dq and dq[0][0] <= now - delay:
                        send = dq.popleft()
                    if send is not None:
                        _, r, g, b, on, force = send
                        self.real.set_light(dev, r, g, b, on, force=force)
            except Exception:
                pass
            self._delay_flush_stop.wait(0.03)

    def _set_slot(self, slot, r, g, b, on=True, force=False, raw=False):
        """Paint ONE render slot (slot space). A flood slot delegates to _set_light (byte-for-byte —
        with no strip the slot index IS the device index). A strip segment mirrors segment 1 to the
        UI square and buffers its windowed color for the flush thread. raw=True writes the segment
        color EXACTLY (bypasses the brightness window) — the location rest floor is authored raw,
        same as _set_raw does for bulbs; only strip segments honor it (floods go through _set_raw)."""
        my_gen = getattr(self._tls, 'gen', -1)
        dev, seg = self._slots[slot] if slot < len(self._slots) else (slot, 0)
        # Strip-segment gate exemption (see SCENE_ROLLOUT's gate_strips / _gateable_slots): most
        # scenes' strip animation is independent/continuous by design and was never meant to wait
        # for the bulb-side reveal cascade to reach it — gating it anyway produced the 2026-08-26
        # "strip doesn't sparkle until stage order gets there" bug. A strip segment whose scene
        # doesn't opt into combined gating skips BOTH the crossfade-generation arbitration and the
        # reveal-gate check below entirely and always paints — it is never "not yet revealed."
        # Bulb slots (seg == 0), and every slot when gate_strips is on, keep the exact checks below.
        if seg != 0 and not self._gate_strips_flag:
            pass
        # Live crossfade rollout arbitration (see _set_scene_locked / _is_current): while a
        # soft handoff is in progress, the OUTGOING generation and the INCOMING generation
        # can both be calling _set_slot concurrently. The reveal gate below is the INCOMING
        # scene's own rollout pacing — it must NOT also gate the outgoing writer, or the
        # outgoing scene never gets to paint the not-yet-revealed slots it's being kept
        # alive for in the first place (the whole point of the crossfade). So generation
        # arbitration runs FIRST: the outgoing generation bypasses the gate entirely and
        # backs off only once the incoming scene has actually claimed a slot; the incoming
        # generation is the one the gate still applies to, exactly as before.
        elif my_gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline:
            if slot in self._reveal_claimed:
                return
        else:
            # Scene-entry reveal gate: before this slot's reveal time, drop the write — the
            # previous displayed state persists until the entry (dissolve/bloom/converge)
            # reaches it. Forced writes (holds, releases, off-restores) always pass.
            gate = self._entry_gate
            if gate is not None:
                g_now = time.monotonic()
                if g_now >= gate["until"]:
                    if self._entry_gate is gate:   # don't clobber a newer gate a scene switch just built
                        self._entry_gate = None
                elif not force and g_now < gate["reveal"].get(slot, 0.0):
                    return
        if my_gen == self._gen and my_gen == self._handoff_gen and not force:
            t0 = self._reveal_claimed_at.get(slot)
            if t0 is None:
                # First write for this slot since the new scene claimed it — blend FROM the
                # outgoing scene's current color starting now (elapsed 0), not just from the
                # second write onward, so there's no one-frame pop to the raw target first.
                t0 = time.monotonic()
                self._reveal_claimed.add(slot)
                self._reveal_claimed_at[slot] = t0
            elapsed = time.monotonic() - t0
            blend_s = self.CHASE_SPARKLE_BLEND_S if self.current in ("chase", "sparkle") else self.BLEND_S
            if elapsed < blend_s:
                pr, pg, pb = self._slot_last_color(slot)
                e = elapsed / blend_s
                e = e * e * (3 - 2 * e)   # smoothstep, same ease as _rainbow_loop's entry fade
                r = int(pr + (r - pr) * e)
                g = int(pg + (g - pg) * e)
                b = int(pb + (b - pb) * e)
        if seg == 0:
            self._set_light(dev, r, g, b, on, force=force)
            return
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        if ip is None:
            return
        # Track whether THIS write belongs to the live crossfade rollout's outgoing generation,
        # so the flush loop's entry-fade slew (_slew_toward) can exempt it — see _strip_seg_outgoing.
        if my_gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline:
            self._strip_seg_outgoing.add((ip, seg))
        else:
            self._strip_seg_outgoing.discard((ip, seg))
        # Cache the RAW (pre-boost, pre-window) scene color FIRST — the roll pump, per-segment holds,
        # and entry blends (Chase/Sparkle) all read this as "what the scene wants this segment to
        # show". Kept pre-boost so a segment drops back to the scene color (not the spotlight) the
        # moment a hold/rollout lets go of it; kept pre-window so an entry blend windows the *result*
        # once (not an already-windowed value, which would double-apply the strip curve).
        pre = (r, g, b, on)
        # Hold spotlight — three cases, in priority order:
        #   • continuous strip mid-rollout → the bright/dark wave decides this segment (full snap);
        #   • per-segment ("Strip" unchecked) hold → boost just the tapped segment;
        #   • per-segment tap-chase flash → eased in/out via _highlight_blend, keyed (dev, seg)
        #     instead of a bare dev so it only touches THIS segment (see _seg_tap_flash);
        #   • legacy fallback → only segment 1 boosts, eased in/out via _highlight_blend.
        roll = self._strip_roll.get(dev)
        held = False
        if roll is not None:
            # Spatial index, not seg - 1: on a flipped strip the two run opposite ways, and the
            # rollout's bright/dark wave should sweep across the STAGE, not backwards along the wire.
            if self._roll_seg_boosted(roll, self._slot_seg_pos.get(slot, seg - 1), time.monotonic()):
                r, g, b, on = self._highlight_color(r, g, b)
                held = True
        elif (dev, seg) in self._highlight_segs:
            r, g, b, on = self._highlight_color(r, g, b)
            held = True
        elif (dev, seg) in self._highlight_fade:
            r, g, b, on = self._highlight_blend((dev, seg), r, g, b, on)
            held = True
        elif ((dev in self._highlight or dev in self._highlight_fade)
              and self._slot_seg_pos.get(slot, seg - 1) == 0):
            r, g, b, on = self._highlight_blend(dev, r, g, b, on)
            held = True
        if seg == 1:
            self.virtual.set_light(dev, r, g, b, on)   # UI square = segment 1's color
        if self.real:
            self._last_frame_t = time.monotonic()
            self._strip_raw_buf[slot] = pre   # pre-boost scene color (see note above)
            if held:
                rr, rg, rb, ron = r, g, b, on   # spotlight bypasses the brightness cap → full 100%
            elif raw:
                rr, rg, rb, ron = r, g, b, on   # location rest floor: exact authored level
            else:
                # A bulb-string device (discrete fixtures, e.g. eave/pathway lights) uses the
                # bulb brightness floor/curve instead of the strip one — see _bulb_string_indices.
                rr, rg, rb, ron = self._bri_apply(r, g, b, on, strip=dev not in self._bulb_string_indices)
            self._strip_write_seg(ip, seg, rr, rg, rb, ron)

    def _slot_last_color(self, slot):
        """What this slot is showing RIGHT NOW, for the crossfade rollout's blend source —
        the strip raw buffer for a strip segment (kept live by the still-animating outgoing
        thread), or the virtual/UI state for a flood. Not the gate's frozen concept; this is
        read fresh at blend time so the fade genuinely starts from the outgoing scene's
        current frame, not a snapshot taken at switch time."""
        dev, seg = self._slots[slot] if slot < len(self._slots) else (slot, 0)
        if seg != 0:
            pre = self._strip_raw_buf.get(slot)
            if pre is not None:
                r, g, b, on = pre
                return (r, g, b) if on else (0, 0, 0)
        st = self.virtual.state()
        if dev < len(st):
            d = st[dev]
            return (d["r"], d["g"], d["b"]) if d.get("on", True) else (0, 0, 0)
        return (0, 0, 0)

    @staticmethod
    def _saw_frac(t0, tau, now):
        """Sawtooth freshness for the brightness envelope: 1.0 the instant a light changed (at t0),
        falling linearly to 0.0 at t0+tau (its next due change), clamped. Instant attack + linear
        release = the sawtooth. tau<=0 → always full (no decay)."""
        if tau <= 0:
            return 1.0
        x = (now - t0) / tau
        if x <= 0.0:
            return 1.0
        return 0.0 if x >= 1.0 else (1.0 - x)

    def _set_slot_env(self, slot, r, g, b, frac, on=True, peak=1.0):
        """Paint a slot at sawtooth-freshness `frac` (1.0 = just-changed flash, 0.0 = fully decayed).
        Authors the color's VALUE into [BRI_REF_MIN..peak] (hue preserved) BEFORE _set_slot, so the
        global window then maps the flash to the max thumb and the floor to the min thumb — the two
        brightness thumbs double as the envelope's ceiling/floor, no extra depth control needed.
        `peak` lowers the flash ceiling for colors that read too hot (near-white drives all three
        RGB channels, so checkers caps its complement group below full)."""
        m = max(r, g, b)
        if m > 0:
            f = 0.0 if frac < 0.0 else (1.0 if frac > 1.0 else frac)
            target_v = self.BRI_REF_MIN + (peak - self.BRI_REF_MIN) * f
            scale = (target_v * 255.0) / m
            r = int(r * scale); g = int(g * scale); b = int(b * scale)
        self._set_slot(slot, r, g, b, on)

    def _cell(self, i):
        """Grid cell (col, row) of a flood index. Multi-row uses divmod(i, C); 2-row is the real
        back/front grid (back = [0, half) on row 0, front = [half, n) on row 1 — same model as
        _grid_pos / the UI map), so distance/center math never spans both rows on one flat axis;
        1-row is a flat single axis (col=i, row=0)."""
        if self._multi_row():
            C = self._cols()
            row, col = divmod(i, C)
            return (col, row)
        if self._two_rows():
            half = self._n() // 2
            return (i, 0) if i < half else (i - half, 1)
        return (i, 0)

    def _grid_pos(self, idx):
        """User-visible (col, row, n_cols, n_rows) of a device — the grid as drawn in the UI. R≥3 is
        the true C×R grid; R==2 the historical back/front split (2 rows); R==1 a single row. Used to
        place the strip's POSITIONAL arrow (see _strip_arrow)."""
        R = max(1, self.row_layout)
        n = self._n()
        if self._multi_row():
            C = self._cols()
            row, col = divmod(idx, C)
            return col, row, C, R
        if self._two_rows():
            half = n // 2                      # back = [0, half), front = [half, n)
            if idx < half:
                return idx, 0, max(half, 1), 2
            return idx - half, 1, max(n - half, 1), 2
        return idx, 0, max(n, 1), 1

    def _row_edge_weight(self, si, row_len):
        """0.0 at a row's center slot, 1.0 at its outer ends — left/right distance from
        center, in SLOT space (works identically whether the row is bulbs, strip segments,
        or a mix, and for both 1-row and multi-row rigs since it's computed per-row). Used
        by Subdivide to lerp stride/decay/brightness by position instead of a hard zone cut."""
        if row_len <= 1:
            return 0.0
        center = (row_len - 1) / 2.0
        return min(1.0, abs(si - center) / center)

    def _row_depth_weight(self, ri, n_rows):
        """0.0 at the middle row (by depth/index), 1.0 at the front-most/back-most row —
        same shape as _row_edge_weight but along the row axis (depth) instead of the
        within-row axis (left/right). Used by Subdivide's front/back-vs-center split."""
        if n_rows <= 1:
            return 0.0
        center = (n_rows - 1) / 2.0
        return min(1.0, abs(ri - center) / center)

    def _strip_arrow(self, idx):
        """A strip's extension axis + direction — PURELY positional, independent of the flip toggle.
        Edge column → horizontal outward (col 0 → -1 left, last col → +1 right); interior column →
        vertical by row half (upper half → -1 up, lower half & exact-center row → +1 down). A single-
        column grid (C<2) has no sideways room → vertical. Returns ('h'|'v', +1|-1) where +1 = right
        for 'h' / down for 'v'."""
        col, row, C, R = self._grid_pos(idx)
        if C >= 2 and col == 0:
            return 'h', -1
        if C >= 2 and col == C - 1:
            return 'h', 1
        center = (R - 1) / 2.0
        return 'v', (-1 if row < center else 1)

    def _strip_flipped(self, idx):
        """Whether the flip toggle is set — swaps which physical end is segment 1 WITHOUT moving the
        positional arrow. Persisted in settings['strip_dir'] reinterpreted as a flip flag: -1 =
        flipped, +1/absent = default (segment 1 on the mapped cell)."""
        return self._strip_dir.get(idx, 1) < 0

    def _strip_coords(self, idx, n_seg=None):
        """The N (x, y) render points of a grid-extension strip in SPATIAL order: the mapped cell
        plus (n-1) cells marching OUTWARD in its positional arrow direction (see _strip_arrow).
        Purely positional — the arrow never moves, and this list is never reversed. Which physical
        segment each of these points drives is _strip_seg_order's job."""
        col, row = self._cell(idx)
        n = n_seg if n_seg is not None else self._seg_counts.get(idx, 1)
        axis, d = self._strip_arrow(idx)
        return [((col + j * d, row) if axis == 'h' else (col, row + j * d)) for j in range(n)]

    def _strip_seg_order(self, idx, n):
        """The physical segment number (1..N) driven by each of _strip_coords' spatial points, i.e.
        which end of the real strip is nearest the mapped cell. Default 1..N; flipped N..1.

        This is where the FLIP lives, and it is deliberately NOT a reversal of _strip_coords.
        Root cause of "Flip ⇄ doesn't change the strip's segment order" (2026-09-07, found after an
        earlier ordering fix in _finish_mapping turned out not to be the whole story): the flip used
        to reverse the COORDINATE list while _build_slots kept appending slots in physical segment
        order, so the flip was only ever visible to scenes that read _slot_xy. Scenes that walk
        _slot_rows() never saw it at all — and on a ONE-ROW rig _slot_rows() returns
        `list(range(len(self._slots)))`, raw slot build order, ignoring _slot_xy completely. This
        rig is one row of 5, so on it the flip was a total no-op for every row-ordered scene (chase,
        sparkle, split, shift, mirror, subdivide...). Reversing the segment NUMBERS instead keeps
        slot build order equal to spatial order for everyone, and reverses the thing the operator
        actually asked to reverse: which physical LED the point nearest the mapped cell lights."""
        return list(range(n, 0, -1)) if self._strip_flipped(idx) else list(range(1, n + 1))

    def _rows_for(self, slots):
        """Row index-lists whose named slot is in `slots`, back → front order."""
        rows = self._rows()
        names = self._row_slots()
        return [rows[r] for r in range(min(len(rows), len(names))) if names[r] in slots]

    def _stage_rows(self):
        """The Stage rows (Stage Back + Stage Front). center/mid live only here, never on the
        Audience/Background rows."""
        return self._rows_for(STAGE_SLOTS)

    def _front(self):
        if not self._multi_row():
            n = self._n()
            return list(range(n)) if not self._two_rows() else list(range(n // 2, n))
        out = []
        for row in self._rows_for(FRONT_SIDE_SLOTS):
            out += row
        return out

    def _back(self):
        if not self._multi_row():
            n = self._n()
            return [] if not self._two_rows() else list(range(0, n // 2))
        out = []
        for row in self._rows_for(BACK_SIDE_SLOTS):
            out += row
        return out

    def _live(self, indices):
        """Filter indices to cells with a real physical light — a mapped device, OR a cell holding
        a per-segment strip's placed segment (each segment counts as its own bulb, so a zone made
        mostly of segments isn't collapsed down to just the mapped anchors)."""
        if not self.light_map:
            return indices
        return [i for i in indices
                if i in self._per_seg_cell_slot
                or (i < len(self.light_map) and self.light_map[i] is not None)]

    @staticmethod
    def _center_slice(row, count):
        if count <= 0 or not row:
            return []
        n = len(row)
        start = (n - count) // 2
        return row[start : start + count]

    def _center_width(self):
        """Shared center-column band width used by both center and mid so they match in X (the
        center third — same proportion as the historical 1/3 reveal)."""
        C = self._cols()
        return max(1, C - 2 * (C // 3))

    def _center(self):
        if not self._multi_row():
            front = self._front()
            back  = self._back()
            bf = len(front) // 3
            cf = front[bf : len(front) - bf]
            if not back:
                return cf or front[:1]
            bb = len(back) // 3
            cb = back[bb : len(back) - bb]
            return (cf + cb) or front[:1]
        w = self._center_width()
        out = []
        for row in self._stage_rows():
            out += self._center_slice(row, w)
        return out or self._front()[:1]

    def _mid(self):
        """Center of the front row; falls back to back center if front center is all disabled.
        On a 3–4-row stage: the center band of just Stage Front, widened to match center's X
        width (it used to be only ~2 lights)."""
        if not self._multi_row():
            front_row = self._front()
            fc = 2 if len(front_row) % 2 == 0 else 1
            front_center = self._center_slice(front_row, fc) or front_row[:1]
            if not self._live(front_center):
                back_row = self._back()
                if back_row:
                    bc = 2 if len(back_row) % 2 == 0 else 1
                    return self._center_slice(back_row, bc) or back_row[:1]
            return front_center
        stage = self._stage_rows()   # [Stage Back, Stage Front], back first
        if not stage:
            return self._front()[:1]
        w = self._center_width()
        front_center = self._center_slice(stage[-1], w)   # Stage Front = last stage row
        if self._live(front_center):
            return front_center
        return self._center_slice(stage[0], w) or front_center

    def _left(self):
        if not self._multi_row():
            front = self._front()
            back  = self._back()
            bf = len(front) // 3
            lf = front[:bf + 1]
            lb = back[:len(back) // 3 + 1] if back else []
            return lf + lb
        k = self._cols() // 3 + 1
        out = []
        for row in self._rows():
            out += row[:k]
        return out

    def _right(self):
        if not self._multi_row():
            front = self._front()
            back  = self._back()
            bf = len(front) // 3
            rf = front[len(front) - 1 - bf:]
            rb = back[len(back) - 1 - len(back) // 3:] if back else []
            return rf + rb
        k = self._cols() // 3 + 1
        out = []
        for row in self._rows():
            out += row[max(0, len(row) - k):]
        return out

    def _circle(self):
        if not self._multi_row():
            n = self._n()
            front = list(range(n // 2, n))
            back = list(range(n // 2 - 1, -1, -1))
            return front + back
        front = self._front()
        back = self._back()
        return front + back[::-1]

    def _rest_dim_rgb(self, frac=1.0):
        """The dim 'rest' color for the off-zone of a location scene: live_color scaled to the
        brightness-window FLOOR (eff_min = LOCATION_REST_MIN + (1-LOCATION_REST_MIN)·bri_min). So at
        min thumb 0 the off-zone sits at the LOCATION_REST_MIN floor and rises with the min thumb,
        always ≤ the active zone (which sits at eff_max, still keyed off BRI_REF_MIN). `frac` ramps
        it 0→floor for the entry fade.

        Keyed off the BULB brightness window: location scenes (front/back/left/right/center) are
        a bulb concept and LOCATION_REST_MIN was tuned against BRI_REF_MIN's bulb curve, from
        back when there was only one shared bri_min — simplification, not re-verified per-type."""
        win = 1.0 - self.LOCATION_REST_MIN
        level = (self.LOCATION_REST_MIN + win * self.bri_min_bulb) * frac
        r, g, b = self.live_color
        return int(r * level), int(g * level), int(b * level)

    def _set_indices(self, indices, r, g, b, on=True, force=False):
        """Set `indices` to `color` (through the brightness window); every OTHER light gets the dim
        location 'rest' floor (live_color at the window floor eff_min, written RAW so it sits at a
        flat 30%-and-up level regardless of authored value). Light-map gaps stay off. Location only."""
        on_set = set(indices)
        n = self._n()
        rr, rg, rb = self._rest_dim_rgb(1.0)
        rest_on = bool(rr or rg or rb)
        def _gap(i):
            return bool(self.light_map) and i < len(self.light_map) and self.light_map[i] is None
        new_frame = []
        for i in range(n):
            if _gap(i):
                new_frame.append({"r": 0, "g": 0, "b": 0, "on": False})
            elif i in on_set:
                new_frame.append({"r": r, "g": g, "b": b, "on": on})
            else:
                new_frame.append({"r": rr, "g": rg, "b": rb, "on": rest_on})
        # Held/fading bulbs show full-bright in the UI mirror too (parity with _set_light).
        # Device keys only: _highlight_fade also carries (dev, seg) TUPLE keys (per-segment
        # tap-chase flashes, see _seg_tap_flash) which _set_slot handles itself — comparing one
        # against an int index below would TypeError and kill the scene thread.
        held_or_fading = set(self._highlight) | {k for k in self._highlight_fade
                                                 if not isinstance(k, tuple)}
        if held_or_fading:
            for i in held_or_fading:
                if i < n:
                    base = (r, g, b) if i in on_set else (rr, rg, rb)
                    hr, hg, hb, hon = self._highlight_blend(i, *base, warm=i not in self._strip_indices)
                    new_frame[i] = {"r": hr, "g": hg, "b": hb, "on": hon}
        self.virtual.apply_frame(new_frame)
        if self.real:
            self._last_frame_t = time.monotonic()
            # Per-segment ("Strip" unchecked) devices: each placed segment is its own bulb — in the
            # zone if ITS cell is, at the rest floor otherwise. Never a whole-device fill keyed off
            # the anchor cell (which lit/darkened the entire strip by segment 1's position alone).
            for dev, cells in self._per_seg_dev_cells.items():
                slots_d = self._dev_slot_lists.get(dev, [])
                for k, c in enumerate(cells[:len(slots_d)]):
                    if c in on_set:
                        self._set_slot(slots_d[k], r, g, b, on)
                    else:
                        self._set_slot(slots_d[k], rr, rg, rb, rest_on, raw=True)
            for i in range(n):
                if i in self._per_seg_dev_cells:
                    continue   # per-segment anchor: its segments were painted above
                held = i in held_or_fading
                if held:
                    base = (r, g, b) if i in on_set else (rr, rg, rb)
                    cr, cg, cb, con = self._highlight_blend(i, *base, warm=i not in self._strip_indices)
                elif _gap(i):
                    cr, cg, cb, con = 0, 0, 0, False
                elif i in on_set:
                    # active zone: windowed — strip= per index so a comet strip floors at its own
                    # STRIP_REF_MIN instead of silently inheriting the bulb floor (see _bri_apply).
                    # A bulb-string device is excluded — it wants the bulb floor/curve, not the
                    # strip one (see _bulb_string_indices).
                    cr, cg, cb, con = self._bri_apply(r, g, b, on,
                        strip=i in self._strip_indices and i not in self._bulb_string_indices)
                else:
                    cr, cg, cb, con = rr, rg, rb, rest_on                 # rest: raw, bypasses window
                if i in self._strip_indices:
                    # Raw mirror: the zone color for active indices, the rest floor otherwise —
                    # both pre-window (the rest floor is authored raw by design).
                    if i in on_set:
                        self._note_fill_raw(i, r, g, b, on)
                    else:
                        self._note_fill_raw(i, rr, rg, rb, rest_on)
                    if held or i in self._strip_roll:
                        self._strip_highlight_write(i, cr, cg, cb, con)
                    else:
                        self._strip_fill(self.light_map[i], cr, cg, cb, con)
                else:
                    self._dispatch_real(i, cr, cg, cb, con, force=force)

    def _set_raw(self, index, r, g, b, on=True, force=False):
        """Write an EXACT color to a single light, bypassing the brightness window (_bri_apply) — used
        for the location 'rest' dim floor, whose level is authored directly from the min thumb. Honors
        light-map gaps and hold-to-highlight, like _set_light. A per-segment strip's placed cell is
        one bulb here: only that segment gets the rest floor, never the whole strip."""
        s = self._per_seg_cell_slot.get(index)
        if s is not None:
            self._set_slot(s, r, g, b, on, force=force, raw=True)
            return
        if self.light_map and index < len(self.light_map) and self.light_map[index] is None:
            self.virtual.set_light(index, 0, 0, 0, False)
            return
        raw = (r, g, b, on)   # pre-boost — for the strip raw mirror below
        held = bool(self._highlight and index in self._highlight) or index in self._highlight_fade
        if held:
            # warm=True only for a genuine single bulb (not a strip/segment device) — see
            # HIGHLIGHT_BULB_WARM_WHITE/_highlight_color.
            r, g, b, on = self._highlight_blend(index, r, g, b, on, warm=index not in self._strip_indices)
        self.virtual.set_light(index, r, g, b, on)
        if self.real:
            self._last_frame_t = time.monotonic()
            if index in self._strip_indices:
                self._note_fill_raw(index, *raw)
                if held or index in self._strip_roll:
                    self._strip_highlight_write(index, r, g, b, on)
                else:
                    self._strip_fill(self.light_map[index], r, g, b, on)
            else:
                self._dispatch_real(index, r, g, b, on, force=force)

    def _location_entry(self, ordered, r, g, b, base_step_beats, reverse_segments=False):
        """Entry for a location scene: reveal the active zone (`ordered`, device indices in reveal
        order) as a beat-synced cascade while SIMULTANEOUSLY fading every OTHER light from its prior
        color down to the dim rest level — so the off-zone darkens DURING the roll-out, not after it.

        Bulbs run in SLOT space via _flyby_slots, one step per device turn, unchanged. A continuous
        STRIP is pulled OUT of that device-turn order entirely: waiting for the stage sweep to
        reach a strip's turn before it started its own segment reveal read as "the strip doesn't
        roll out with everything else." Instead every strip starts revealing its own segments at
        t=0, the same instant the bulb cascade starts, paced by _strip_reveal_beats (segment-count
        bucketed). A flood = 1 slot = unchanged either way. The off-zone rest-fade stays in device
        space and times off the combined (bulb, strip) total.
        Honors hold/preview (_instant snaps). Returns False if interrupted."""
        n = self._n()
        zone_devs = set(ordered)
        rest_cells = [i for i in range(n) if i not in zone_devs]
        tr, tg, tb = self._rest_dim_rgb(1.0)
        rest_on = bool(tr or tg or tb)
        if self._instant:
            for dev in ordered:
                for s in self._cell_slots(dev):
                    self._set_slot(s, r, g, b)
            for i in rest_cells:
                self._set_raw(i, tr, tg, tb, on=rest_on)
            return True
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]

        def _prev_of(i):
            # A per-segment cell's prior color lives in the strip raw buffer, not the virtual
            # frame (whose square for that cell is a light-map gap) — fade from what it showed.
            s = self._per_seg_cell_slot.get(i)
            if s is not None and s in self._strip_raw_buf:
                return self._strip_raw_buf[s][:3]
            return prev[i] if i < len(prev) else (0, 0, 0)
        bulb_devs = [d for d in ordered if len(self._cell_slots(d)) <= 1]
        strip_devs = [d for d in ordered if len(self._cell_slots(d)) > 1]
        sched, total = self._flyby_slots(bulb_devs, base_step_beats)
        beat_s = self.tap.beat_seconds
        for dev in strip_devs:
            # _cell_slots is spatial (near the mapped cell first). When the CALLER reversed its
            # device order to sweep the other way, a strip must reveal its own segments the other
            # way too, or the rope fills left-to-right inside a right-to-left cascade — the same
            # backwards-at-the-boundary look Split had. Only the two genuinely directional callers
            # ("front", "right", which reverse to roll a fixed way) pass this; the others sweep in
            # a random or non-directional order where it doesn't read as anything.
            slots = self._cell_slots(dev)
            if reverse_segments:
                slots = slots[::-1]
            strip_t = max(0.03, self._strip_reveal_beats(len(slots), base_step_beats) * beat_s)
            for j, s in enumerate(slots):
                sched.append((strip_t * j / len(slots), s))
            total = max(total, strip_t)
        sched.sort(key=lambda e: e[0])
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            el = time.monotonic() - t0
            frac = min(1.0, el / total) if total > 0 else 1.0
            e = frac * frac * (3 - 2 * frac)         # smoothstep ease for the rest fade
            nrev = 0                                 # zone slots revealed by now
            while nrev < len(sched) and sched[nrev][0] <= el:
                nrev += 1
            for _, s in sched[:nrev]:
                self._set_slot(s, r, g, b)
            for i in rest_cells:
                pr, pg, pb = _prev_of(i)
                self._set_raw(i, int(pr + (tr - pr) * e),
                              int(pg + (tg - pg) * e), int(pb + (tb - pb) * e), on=True)
            if frac >= 1.0 and nrev >= len(sched):
                break
            self._tls.stop.wait(self._frame_wait_dt())
        if self._tls.stop.is_set() or not self._is_current():
            return False
        for _, s in sched:                           # settle exactly on the target
            self._set_slot(s, r, g, b)
        for i in rest_cells:
            self._set_raw(i, tr, tg, tb, on=rest_on)
        return True

    def _set_two_groups(self, group_a, ra, ga, ba, group_b, rb, gb, bb):
        """Set two groups of lights to different colors; turn off any light in neither group."""
        covered = set(group_a) | set(group_b)
        for i in group_a:
            self._set_light(i, ra, ga, ba)
        for i in group_b:
            self._set_light(i, rb, gb, bb)
        for i in range(self._n()):
            if i not in covered:
                self._set_light(i, 0, 0, 0, False)

    def _align_to_audio_beat(self, anchor_t, period_s, confidence):
        """Slide the engine's beat grid onto a beat the drums actually played.

        Until this existed, `_BeatPLL.phase` never left the PLL — only the TEMPO crossed into the
        engine (set_external_bpm + _rephase_on_tempo_change), and _rephase_on_tempo_change
        deliberately preserves grid continuity rather than snapping to a drum hit. So Beat Light
        ran at exactly the right BPM with an arbitrary offset that never converged: it could flash
        precisely between the beats for a whole song and nothing in the system would notice.
        Choosing WHICH beat to flash on is meaningless until this is fixed.

        Deliberately reluctant. `phase_origin` is shared by every beat-locked scene and by the
        auto-cycler, whose triggers are beat-index thresholds — so moving it moves `bi`, and a
        backward shift can re-fire a scene change while a forward shift can skip one. Hence: only
        while the lock is worth believing, never more than half a beat (always to the NEAREST
        alignment), never for a residual smaller than the room's own latency spread, at most once
        every AUDIO_ALIGN_INTERVAL_S, and the cycler's pending beat targets are moved by the same
        delta so it neither fires a burst nor skips a turn.
        """
        if not anchor_t or period_s <= 0 or confidence < AUDIO_CONF_MID:
            return
        now = time.time()
        if now - self._last_align_t < AUDIO_ALIGN_INTERVAL_S:
            return
        # period_s, not self.tap.beat_seconds: found investigating the round-3 kick<->snare flip
        # (see beat-light-phase-flip memory) that this used to read tap.beat_seconds here, which
        # is a STALE, ROUNDED shadow of the real tempo -- it only updates on a confirmed onset
        # (SceneEngine.poll's confirm_count check) and even then to round(pll_bpm, 1), a full
        # 0.1 BPM of quantization. Meanwhile the CHILD PROCESS's own pll.period (this function's
        # period_s argument, fresh every poll) is continuously fine-tuned every ODF window via the
        # hint-pull nudge (see apply_tempo_estimate's neighbor) and is what anchor_t was actually
        # scheduled against. Any gap between the two isn't noise -- it's a small, systematic rate
        # mismatch, so err computed against the stale tap.beat_seconds walks LINEARLY over time
        # rather than jittering around zero. A slow, consistent walk is exactly what the
        # consecutive-agreement vote gate added last session is bad at rejecting (it rewards
        # consistency), so it eventually crosses the half-beat wrap point and gets applied as a
        # genuine "ambiguous" correction -- which flips the grid's parity even though nothing
        # about the actual drums changed. Likely the dominant cause of the observed flip, not just
        # a real ambiguity in _SnarePattern's own slot pick (offline replay of this file, once the
        # separately-found stale ODF-interval bug in tempo_lab.py was fixed to match production,
        # shows _SnarePattern settling once and never re-switching for the rest of the song).
        beat_s = max(0.05, period_s)
        # Where the engine thinks the beat containing anchor_t started, minus where the drums say
        # it did. beat_latency is already baked into the grid's reference (see _beat_index), so
        # this must use the same reference or the correction would double-count it.
        ref = self.phase_origin - self.beat_latency
        err = (anchor_t - ref) % beat_s
        if err > beat_s / 2:
            err -= beat_s          # nearest alignment: never move more than half a beat
        if abs(err) < AUDIO_ALIGN_MIN_ERR_S:
            self._last_align_t = now
            self._align_want = None
            self._align_votes = 0
            return
        self._last_align_t = now
        # Continuous evidence bar, same shape as _BeatPLL.apply_tempo_estimate's tempo-adopt curve
        # (see its own comment) and for the identical reason: a real live test found Beat Light
        # silently flipping which physical hit it lands on (snare<->kick) with EVERY other
        # telemetry field (lock, confidence, snare_period, snare_slot, BPM) unchanged across the
        # flip -- this is the one place that can move it, and it used to apply on a SINGLE read of
        # a possibly-ambiguous anchor. A shift near beat_s/2 away is the maximally ambiguous case
        # (ANY two candidate instants a half-beat apart look equally plausible to a slot detector
        # that isn't sure) and must not move the grid on one noisy reading; a small few-ms drift
        # correction is safe to apply almost immediately, same as before this fix. So: require more
        # consecutive agreeing calls (each AUDIO_ALIGN_INTERVAL_S apart) the closer the proposed
        # shift sits to a half beat.
        pct_of_beat = abs(err) / beat_s * 100.0   # 0..50, since err is already folded to nearest
        need = min(AUDIO_ALIGN_AGREE_MAX, 1.0 + AUDIO_ALIGN_AGREE_PER_PCT * pct_of_beat)
        if self._align_want is not None and abs(err - self._align_want) < beat_s * 0.1:
            self._align_votes += 1
        else:
            self._align_votes = 1
        self._align_want = err
        if self._align_votes < need:
            return
        self._align_votes = 0
        self._align_want = None
        old_bi = self._beat_index(beat_s)
        self.phase_origin += err
        half_beat_flip = abs(abs(err) - beat_s / 2.0) < beat_s * 0.15
        _diag_record("AUDIO-ALIGN",
                     f"phase_origin shifted {err * 1000:+.1f}ms (beat_s={beat_s * 1000:.1f}ms"
                     f"{', HALF-BEAT FLIP' if half_beat_flip else ''}, conf={confidence:.2f})")
        delta = self._beat_index(beat_s) - old_bi
        if delta:
            self._auto_window_next_beat += delta

    def _rephase_on_tempo_change(self, old_beat_s, new_beat_s):
        """Re-anchor phase_origin so the beat GRID stays continuous across a tempo change —
        only the rate at which future beats accrue changes, the current beat position doesn't
        jump. Naively re-anchoring to "now" each tap (or to the tap window's oldest tap) resets
        the beat count to ~0 every time — for any scene whose swap cycle spans more than one
        raw tap-beat (i.e. almost all speed tiers), that meant the grid never accumulated a full
        cycle between taps, so it froze on whatever pattern was showing when tapping began.
        Called once per tap, with the beat_seconds in effect just before/after tap.tap()."""
        if old_beat_s <= 0 or new_beat_s <= 0:
            self.phase_origin = time.time()
            return
        now = time.time()
        elapsed_old = now - self.phase_origin + self.beat_latency
        self.phase_origin = now + self.beat_latency - new_beat_s * (elapsed_old / old_beat_s)

    def _beat_index(self, beat_s):
        """Which beat-grid slot we're in right now — same phase reference as _next_beat_wait. Lets a
        frame-rate render loop step a beat-quantized animation (it advances when this increments)."""
        if beat_s <= 0:
            return 0
        elapsed = time.time() - (self.phase_origin - self.beat_latency)
        return int(elapsed // beat_s)

    def _beat_frac(self, beat_s):
        """Fractional progress (0..1) through the current beat-grid slot — the sub-beat companion
        to _beat_index, for smoothly interpolating motion between beat-quantized steps."""
        if beat_s <= 0:
            return 0.0
        elapsed = time.time() - (self.phase_origin - self.beat_latency)
        return (elapsed / beat_s) % 1.0

    def _next_beat_wait(self, beat_s):
        """Wait until the next multiple of beat_s from phase_origin.
        Exits early if the scene stops or the speed for the current scene changes."""
        # Pull the phase reference EARLIER by beat_latency so every beat-aligned frame is
        # sent that much ahead — the bulbs' physical change then lands on the beat.
        elapsed = time.time() - (self.phase_origin - self.beat_latency)
        wait = beat_s - (elapsed % beat_s)
        if wait < 0.02:
            wait += beat_s
        deadline = time.time() + wait
        initial_speed = self.scene_speeds.get(self.current, 1)
        initial_phase_origin = self.phase_origin
        while time.time() < deadline:
            if self._tls.stop.is_set():
                break
            if not self._is_current():
                # Retired mid-wait (scene switch / outgoing-handoff cutoff). Without this, a
                # thread parked here only noticed at the NEXT BEAT boundary — and since
                # _retire_outgoing/_kill block the scene switch on joining this thread, every
                # rapid button press paid up to a full beat (~0.5-0.6s measured at 100 BPM,
                # the bulk of a ~770ms press round-trip) waiting for a wait loop that had
                # nothing left to wait for.
                break
            if self.scene_speeds.get(self.current, 1) != initial_speed:
                break  # speed changed — apply on next iteration
            if self.phase_origin != initial_phase_origin:
                break  # tap tempo changed — re-align on next iteration
            self._tls.stop.wait(min(0.05, deadline - time.time()))

    # Beat Light ("Beat Light" toggle) — brightness-only flash on every beat, independent of
    # whichever scene thread is running. Composited via each driver's live .pulse_blend + a
    # pulse_reassert() call — NOT by snapshotting-and-resending our own boosted copy, which raced
    # against the scene's own concurrent writes (a scene's true-color write landing between two
    # of our timed resends looked identical to the wire as a strobe, since neither side knew about
    # the other). blend=0 is the flash PEAK (every lit pixel snapped toward full brightness via
    # _pulse_peak, capped at pulse_cap in medium/soft mode), blend=1 is back to the scene's true
    # color. Decay duration tracks the current beat interval (see _fire_pulse_medium) rather than
    # a fixed length — it fills almost the entire gap between beats, so a pixel only reaches its true
    # color right as the NEXT beat's peak hits, maximizing dynamic range at every tempo instead of
    # settling early and sitting flat until the next hit.
    #
    # SOFT-MODE STROBE, RESOLVED (2026-08-17): the glitch was never a wrong VALUE on the wire
    # (both value-semantics fixes — the 3x cap, the snapshot/200ms redesign — changed nothing);
    # it was wire OVERLOAD. The old pulse_reassert() force-sent the whole fleet on every ramp
    # step, bypassing every rate cap: measured offline, 91% of all packets landed in
    # synchronized 13-17-packet bursts 20x/sec, strips hit 55 fps (proven max 40) with
    # back-to-back sub-4ms doubles, and 96% of the scene's own bulb writes were starved out by
    # the rate cap. Govee firmware's documented answer to exactly that load is BLE-fallback
    # packet drops — bulbs render stale peaks late and skip decay steps, i.e. the on/off strobe,
    # worst on busy scenes (max combined traffic), invisible in hard mode (2 bursts/beat, not
    # 10-20). Fix: reasserts run UNFORCED mid-ramp (dirty check + rate cap in charge, no-change
    # packets never sent), strip frames aren't reasserted at all mid-ramp (the 40 Hz flush loop
    # propagates the blend itself via frame()'s post-blend wire-byte dirty check), and only a
    # ramp's final step / hard's edges force. Full narrative: SESSION_NOTES.md.
    PULSE_DECAY_FRACTION = 0.92   # of beat_seconds — margin avoids racing the next beat's peak
    PULSE_DECAY_MIN_S = 0.05
    PULSE_DECAY_STEPS = 10        # ceiling — see PULSE_STEP_MIN_S
    # Floor on ramp-step spacing, just above GoveeDriver.MIN_SEND_S (0.05): an unforced reassert
    # step that lands inside a bulb's rate-cap window is silently dropped, so steps are spaced to
    # clear it — fast tempos get fewer, still-evenly-spaced steps instead of dropped ones.
    PULSE_STEP_MIN_S = 0.055
    # "Hard" mode: no decay ramp at all, just the old uncapped scale-to-255 peak held briefly then
    # released. 40ms is long enough for the UDP packet to land and the bulb to visibly register
    # full brightness, short enough to still read as an instant strobe rather than a held flash.
    # How old the snare anchor may be and still be used to choose which beat to flash on. Beyond
    # this the grid it was measured against has probably been re-based (see _pulse_phase).
    PULSE_ANCHOR_MAX_AGE_S = 4.0
    PULSE_HARD_HOLD_S = 0.04
    # Bulbs need markedly longer than strips: a bulb only visibly reaches a value if it's HELD
    # there a while, so the strip-length hold reads weak on them. 5x, clamped per beat to
    # PULSE_HARD_HOLD_BULB_MAX_FRAC of the beat so fast tempos keep a dark gap between hits
    # instead of smearing into a constant on.
    PULSE_HARD_HOLD_BULB_S = 0.20
    PULSE_HARD_HOLD_BULB_MAX_FRAC = 0.4
    # "Soft" mode: same ramp-thread mechanics as medium's decay, but fills virtually the whole
    # beat gap (vs. medium's 0.92 margin) and eases MUCH more gently (low exponent: a
    # 1-(1-x)**p curve gets slower/longer-held the LOWER p goes — see _fire_pulse_soft), so it
    # stays close to peak brightness almost the whole gap and only gives way right at the very
    # end — as long a tail as the gap between beats allows (it's still superseded the instant the
    # NEXT beat's pre-rise claims the token, same as before, see _beat_pulse_loop).
    PULSE_SOFT_DECAY_FRACTION = 0.995
    PULSE_SOFT_DECAY_EXPONENT = 0.55
    # Pre-rise: starts this far ahead of the beat, easing blend from 1.0 (true color) toward
    # PULSE_SOFT_RISE_TARGET (not a full peak — "barely, gradual") so the flash has a dulled
    # onset instead of medium/hard's instant snap-to-peak. Scheduled from _beat_pulse_loop (it
    # has to start before the beat lands, so it can't live inside _fire_pulse_soft itself).
    PULSE_SOFT_RISE_S = 0.10
    PULSE_SOFT_RISE_TARGET = 0.75
    # "Reverse" mode: builds UP across most of the beat gap (opposite of every other mode, which
    # decays FROM a peak) then snaps back near-instantly — reuses hard mode's snap-back mechanics
    # for that release, see _fire_pulse_reverse_build/_fire_pulse_reverse_release. FRACTION pushed
    # close to the full gap (a longer
    # build), EXPONENT brought down from a pure square so the climb is noticeable sooner instead
    # of sitting nearly flat for the first chunk of the beat (still an ease-in overall — rises
    # faster than it decays away, since there's no matching decay leg here at all).
    PULSE_REVERSE_RISE_FRACTION = 0.97
    PULSE_REVERSE_RISE_EXPONENT = 1.4
    # Shifts the whole build+release animation earlier relative to the beat by a flat amount
    # (user report 2026-08-29: reverse read as landing right on the beat when it should anticipate
    # it a bit) — applied to the build's rise_s (peak arrives this much sooner) and used as the
    # release's own early-fire window in _beat_pulse_loop (see there), so both halves shift by the
    # same fixed offset instead of scaling with the beat period.
    PULSE_REVERSE_LEAD_S = 0.1

    def start_pulse(self):
        self.pulse_enabled = True

    def stop_pulse(self):
        self.pulse_enabled = False
        # Strips: drop anything still in flight on the lag queue and restore with NO lag —
        # going off should be instant everywhere, and a pending step must not re-flash after.
        self._clear_strip_pulse_queue()
        self._strip_pulse_now(blend=1.0, cap=5.0)
        self._set_pulse_blend(1.0, strips=False)   # defensive: don't leave any driver stuck mid-flash
        self._set_pulse_cap(5.0, strips=False)     # defensive: don't leave any driver stuck uncapped
        # ...and push the true colors back out now, so toggling Beat Light off mid-flash can't
        # leave a slow-writing scene's bulbs sitting boosted until their next natural write.
        if self.real is not None:
            self.real.pulse_reassert(final=True)
        self.strips.pulse_reassert(final=True)

    def _set_pulse_blend(self, blend, bulbs=True, strips=True, force=False):
        """Set the live flash blend on the drivers.

        Bulbs (and the UI's virtual driver) take it immediately; STRIPS take it
        _pulse_strip_lag seconds later. Strips run their scene colors through an output
        delay line (_strip_flush_loop, see _resolve_device_delays) so they stop out-running
        the bulbs — but the blend is applied at send time inside StripDriver.frame()/fill(),
        so before this lag existed the flash landed a full delay-line AHEAD of the scene
        change it was flashing (very visible against Checkers' beat-quantized swap).

        force=True makes the strip's delayed application an explicit forced reassert — used
        for hard mode's two edges, whose ~40ms window is too short to rely on the 40 Hz flush
        loop sampling it. Soft mode leaves it False: the flush loop's post-blend dirty check
        carries the ramp with no extra packets (see pulse_reassert's burst-overload notes).

        Known gap: a BULB with a calibrated delay above 0 would have the same misalignment,
        and unlike strips has no continuous carrier to heal a forced restore sent early. Every
        non-strip device's delay is 0 today, so this isn't built."""
        if bulbs:
            if self.real is not None:
                self.real.pulse_blend = blend
            self.virtual.pulse_blend = blend
        if strips:
            self._apply_strip_pulse(blend=blend, force=force)

    def _set_pulse_cap(self, cap, bulbs=True, strips=True):
        """Peak-multiplier cap — same immediate-bulbs / lagged-strips split as _set_pulse_blend."""
        if bulbs:
            if self.real is not None:
                self.real.pulse_cap = cap
            self.virtual.pulse_cap = cap
        if strips:
            self._apply_strip_pulse(cap=cap)

    def _apply_strip_pulse(self, blend=_PULSE_KEEP, cap=_PULSE_KEEP, force=False):
        """Queue a strip blend/cap change for _pulse_strip_lag seconds from now (applied inline
        when the lag is 0 — a rig with no strips mapped behaves exactly as it did before)."""
        if self._pulse_strip_lag <= 0:
            self._strip_pulse_now(blend, cap, force)
            return
        with self._pulse_q_lock:
            self._pulse_q.append((time.monotonic() + self._pulse_strip_lag, blend, cap, force))

    def _strip_pulse_now(self, blend=_PULSE_KEEP, cap=_PULSE_KEEP, force=False):
        # cap before blend: the peak edge raises the cap first, so a frame sent between the two
        # is never blended against a stale cap.
        if cap is not _PULSE_KEEP:
            self.strips.pulse_cap = cap
        if blend is not _PULSE_KEEP:
            self.strips.pulse_blend = blend
        if force:
            self.strips.pulse_reassert(final=True)

    def _clear_strip_pulse_queue(self):
        """Drop every pending strip blend change — Beat Light going off must not be followed by
        one last lagged flash."""
        with self._pulse_q_lock:
            self._pulse_q.clear()

    def _pulse_delay_loop(self):
        """Companion to _apply_strip_pulse: applies each queued strip blend/cap once it's old
        enough to satisfy the strips' output delay. Idle (and empty) whenever no strip is mapped."""
        while not self._pulse_q_stop.is_set():
            try:
                now = time.monotonic()
                due = []
                with self._pulse_q_lock:
                    while self._pulse_q and self._pulse_q[0][0] <= now:
                        due.append(self._pulse_q.popleft())
                for _, blend, cap, force in due:
                    self._strip_pulse_now(blend, cap, force)
                # Sleep to the next due entry (hard mode's ~40ms strip window can't afford a
                # fixed coarse tick at both edges), but idle cheaply when nothing is queued.
                nap = 0.025
                with self._pulse_q_lock:
                    if self._pulse_q:
                        nap = min(nap, max(0.001, self._pulse_q[0][0] - time.monotonic()))
            except Exception:
                nap = 0.025
            self._pulse_q_stop.wait(nap)

    def _enter_pulse_fallback(self):
        """Genuine silence (nothing above the level gate, on a mic that has heard something at some
        point): park the stage on the ambient 'pulse' scene instead of continuing to show a
        stale/frozen tempo. Independent of Beat Light. No-op if already in fallback.

        Three scenes are special:

          all — never parked over. The operator pinned the stage there.

          pulse / off — the operator may already be sitting there, in which case there is no scene
            to park over and nothing to restore. It still ARMS the fallback (pulse gated on
            auto_on alone; off additionally requires Auto Dim itself — silence_fallback_enabled —
            since parking there in the first place already required it, see _beat_pulse_loop), so
            that the room coming back lifts them out of it into a real scene. Without this,
            choosing Pulse in a quiet room, or sitting on Off, was a one-way door: the enter bailed
            on "already there", so the exit never had an armed state to act on and the stage sat
            put through the whole set. Pulse is deliberately only reachable through SILENCE —
            picking it while music is playing never arms, so it stays exactly where it was put."""
        if self._pulse_fallback_active:
            return
        # The room genuinely went quiet by Auto Dim's own (already-tuned) judgment — reset the
        # tempo detector's confidence/lock/octave-anchor now rather than let it keep trusting
        # whatever it last had, however stale, until its own much slower timers catch up. See
        # AudioTempoDetector.reset_on_silence. Unconditional on scene, unlike the rest of this
        # method below — the audio-side reset should happen whether or not the stage visually
        # parks (a manual-hold scene or the operator's own Pulse/Off still means the room went
        # quiet).
        self.audio_tempo.reset_on_silence("dim-enter")
        if self.current == "all":
            # Never parked over, but still ARM — same reasoning as pulse/off below. Without this,
            # _pulse_fallback_active never becomes True while pinned on "all", so the guard above
            # (line 8269) never engages: every single audio-tempo tick re-enters this method and
            # re-fires the reset_on_silence() call above, for as long as the room stays quiet —
            # confirmed live 2026-08-31, ~9 minutes of continuous re-resets (one per tick, not
            # once), which starves real scene-paint calls of CPU/GIL time badly enough that
            # nothing was reaching the bulbs. No restore target (nothing was parked over), so the
            # exit path's `else` branch just clears the flag silently — matching "all" pinned
            # scenes never being auto-restored to anything.
            self._pulse_fallback_scene = None
            self._pulse_fallback_active = True
            self._pulse_fallback_entered_at = time.time()
            return
        if self.current in ("pulse", "off"):
            if not self.auto_on:
                return
            # No restore target: there was no scene here before, so the exit takes its
            # resumed path from the full rotation instead of excluding one.
            self._pulse_fallback_scene = None
            self._pulse_fallback_active = True
            self._pulse_fallback_entered_at = time.time()
            _diag_record("SCENE", f"{self.current} armed for dim-exit (operator's own {self.current})")
            return
        self._pulse_fallback_scene = self.current
        self._pulse_fallback_active = True
        self._pulse_fallback_entered_at = time.time()
        # instant=True: this switch must never sit in the shared beat-quantized
        # pending_scene/_switch_timer slot (see request_scene) where an unrelated caller —
        # most plausibly Auto Scene's own rotation firing its window boundary a beat later —
        # can silently cancel and overwrite it before it lands. That used to leave
        # _pulse_fallback_active stuck True forever with the stage never actually reaching
        # Pulse (armed/green shown, scene never changes). Landing atomically the instant the
        # room goes quiet matters more here than a beat-synced crossfade into the fallback.
        self.request_scene("pulse", reason="dim-enter", instant=True, visual_instant=False)

    def _exit_pulse_fallback(self, resumed=False):
        """Leave the Auto Dim fallback. The two ways out are deliberately NOT the same:

          resumed=True  — the music came back. Switch to a DIFFERENT scene than the one showing
                          before the silence, so a relock feels like something happened.
          resumed=False — nothing musical happened; the user turned Auto Tap or Auto Dim off, or
                          the detector stopped. Restore exactly the scene that was showing before
                          the dim. Randomising here was the "turning Auto Tap off takes me to a
                          different scene" bug: `silent` includes the mode, so flipping the toggle
                          made it false and ran the came-back path.

        Either way, only if the user hasn't since picked something else — self.current would no
        longer match what it was armed on in that case, so leave their choice alone. `restore` is
        None when the fallback was armed directly on Pulse or Off themselves (see
        _enter_pulse_fallback) rather than by parking over some other scene — in that case the
        "user picked something else" check is current != the scene it was armed on (Pulse or Off),
        not just != 'pulse': an operator who was parked-over from some other scene (restore is
        set) and then manually presses Off mid-silence must NOT be lifted back out by this
        method — Off is a manual hold — even though self.current now happens to read 'off'.

        The resumed path does not need a restore target — it picks from the whole rotation — but
        the restore path has nowhere to go if there wasn't one, so it leaves them where they were
        parked/picked."""
        if not self._pulse_fallback_active:
            return
        restore = self._pulse_fallback_scene
        entered_at = self._pulse_fallback_entered_at
        if self.current == "pulse":
            pass
        elif self.current == "off" and restore is None:
            pass
        else:
            # The user has since manually picked something else — the armed state is stale
            # and irrelevant now, so clear it (nothing left to exit into).
            self._pulse_fallback_scene = None
            self._pulse_fallback_entered_at = None
            self._pulse_fallback_active = False
            return
        if not restore and not resumed:
            # The operator's own Pulse/Off (see _enter_pulse_fallback), and this was a non-
            # musical exit (Auto Dim itself switched off) with nothing to restore into.
            # Crucially, do NOT clear _pulse_fallback_active here: this is "not ready to act
            # yet," not "done acting" — clearing it here used to permanently strand the rig on
            # Off/Pulse the first time the room got loud, since nothing would ever call this
            # again with the flag already wiped. Stay armed so a later tick (a real
            # resumed=True) can still act.
            #
            # Auto Dim's own wake-up is NOT gated on auto_on (Auto Scene) any more — that
            # coupling meant turning Auto Scene off silently disabled Auto Dim's ability to
            # ever leave a Pulse/Off it parked itself on, however loud the room got. Auto Dim
            # is a distinct feature from Auto Scene and must be able to wake itself up on its
            # own; below, `self.auto_on` still gates ONLY what Auto Scene's own machinery does
            # in response (the color pick, and which pool a scene is chosen from) — Auto Scene
            # controls its own wake-up behavior, it does not gate whether one happens at all.
            return
        # Committing to the exit now.
        self._pulse_fallback_scene = None
        self._pulse_fallback_entered_at = None
        self._pulse_fallback_active = False
        if resumed:
            # Arms AUDIO_DIM_REENTER_COOLDOWN_S — a quiet spell reappearing right after a resume
            # (a live drummer's next natural gap) must not immediately park the stage again.
            self._dim_resumed_t = time.time()
            if not self.auto_on and restore:
                # Auto Scene is OFF and there's a real scene to go back to: the operator wants
                # manual control, so a resumed exit restores exactly what was showing before
                # Auto Dim parked it — same target as the non-musical (resumed=False) exit below
                # — instead of picking a random relock scene. User report 2026-08-27: "if auto
                # scene is off, auto dim should go back to the scene and color it was before it
                # came to pulse on an autodim. Currently it seems to randomize scene." The random-
                # pick path below still applies when auto_on is True (deliberate relock variety,
                # see this method's docstring) or when restore is None (armed directly on the
                # operator's own Pulse/Off — there's nothing to restore, so it still has to pick
                # something to wake into).
                # visual_instant=True (2026-09-02 fix): False here let the normal gate-eligible
                # reveal cascade run (disco/fireworks/ocean/mirror/subdivide/heartbeat), and bulbs
                # are frequently the LAST slots that cascade reveals — so they sat on
                # _outgoing_live_color (the frozen Dim-scene color) for several seconds while
                # strips already showed the new scene's color ("bulbs come on the wrong color"
                # user report). True skips the gate/handoff entirely so every slot renders the
                # incoming scene from frame one, matching strips immediately.
                self.request_scene(restore, reason="dim-exit-resumed-restore", instant=True, visual_instant=True)
                return
            # Every resume — a brief dip or a long pause — is a potential change point in the
            # song (a breakdown lifting, a drop landing): pick a NEW scene, and reset to the
            # normal (SOLID) energy tier rather than staying wherever the window average left
            # off — explicit user call 2026-08-25: any length of silence defaults back to
            # normal, not just the momentum from before the gap — and restart the 16-bar
            # confidence window fresh from here.
            if self.auto_on:
                self._auto_pick_color()
            group = "SOLID"
            pool = self._favorite_pool(group)
            candidates = [s for s in pool if s != restore] or pool
            bi = self._beat_index(max(0.05, self.tap.beat_seconds))
            self._auto_window_next_beat = bi + self.AUTO_WINDOW_BEATS
            self._auto_window_conf_sum = 0.0
            self._auto_window_conf_n = 0
            self._auto_first_decision = True
            self._auto_current_group = group
            # instant=True, same reasoning as _enter_pulse_fallback's dim-enter call: this must
            # not sit in the shared beat-quantized pending_scene/_switch_timer slot. Un-dimming
            # used to wait for the next measure boundary under whatever tap.beat_seconds
            # happened to be AT THAT MOMENT — before a fresh lock, that's a stale/slow default
            # period, so the actual scene change could lag the loud_since debounce by several
            # seconds and only land once a real lock supplied a sane period. That made it look
            # like tempo lock was gating the un-dim, when the only things that should are the
            # level (loud_since/AUDIO_DIM_EXIT_S) and the Auto Dim switch itself (explicit user
            # direction 2026-08-24: "no lock or auto scene is necessary").
            # visual_instant=True (2026-09-02 fix) — see the comment on the restore branch above;
            # same bulb-lags-behind-strips symptom, same fix, for the random-relock path.
            self.request_scene(random.choice(candidates), reason="dim-exit-resumed", instant=True, visual_instant=True)
        else:
            self.request_scene(restore, reason="dim-exit-restore", instant=True, visual_instant=True)

    def _pulse_depth(self):
        """How far toward the flash peak this beat is allowed to travel, 0-1 — the confidence
        itself, with no scaling constant in between.

        The blend axis every style already ramps along runs 0.0 (full peak, every lit pixel snapped
        toward full brightness by _pulse_peak) to 1.0 (the scene's true colour, no flash). Depth `d`
        rescales that axis: a ramp value `b` becomes `1.0 - d * (1.0 - b)`. That is a LINEAR remap
        of the axis, not a change to any curve, so medium's squared ease-out, soft's 0.55 exponent
        and reverse's ease-in all keep their exact shape — the envelope is simply compressed toward
        the true colour. `b == 1.0` maps to 1.0 under any depth, so every flash still lands back on
        the scene's true colour and nothing can be left stranded part-lit.

        Why confidence directly, rather than a floor plus a ramp: AUDIO_CONF_FLASH_MIN (0.6) is
        already the floor on flashing at all, so in practice this only ever ranges 0.6 -> 1.0, and a
        separate depth-minimum constant would be a second knob describing the same edge. Confidence
        0.6 flashes at 60% (peak blend 0.40); 0.99 flashes at 99% (peak blend 0.01).

        The point is that a shaky lock should look TENTATIVE rather than wrong: if the grid is
        slightly off, a shallow flash on the wrong beat is a far smaller mistake than a full-depth
        one. Timing is untouched — same beats, same length, same curve, less amplitude.

        Manual tap is always 1.0: a hand-tapped tempo is authoritative by definition, the same
        principle _pulse_stride applies to the stride."""
        if self.tempo_source != "audio":
            return 1.0
        return max(0.0, min(1.0, self.audio_tempo.confidence))

    def _fire_pulse_flash(self, bi=None):
        # Covers "hard"/"medium"/"soft" — "reverse" is handled entirely separately
        # (_fire_pulse_reverse_build/_fire_pulse_reverse_release, called directly from
        # _beat_pulse_loop) since its build-up has to run during the WHOLE gap before the beat
        # rather than being kicked off here at the beat itself.
        #
        # A ramp generation token: if this beat's ramp/flash is still mid-flight when the NEXT
        # beat fires, the newer one claims the token and the older one abandons its remaining
        # steps instead of the two racing to set pulse_blend out of order.
        #
        # "soft" style is the one exception: its pre-rise (_fire_pulse_soft_rise, scheduled early
        # from _beat_pulse_loop — see there) already claimed a token for THIS beat before we got
        # here, and bumping again here would immediately supersede the rise ramp we just started.
        # `bi` (passed only for style=="soft") lets us detect that and reuse its token instead.
        if (self.pulse_style == "soft" and bi is not None
                and self._pulse_soft_rise_bi == bi):
            my_gen = self._pulse_soft_rise_gen
        else:
            self._pulse_gen += 1
            my_gen = self._pulse_gen

        if self.pulse_style == "hard":
            self._fire_pulse_hard(my_gen)
        elif self.pulse_style == "soft":
            self._fire_pulse_soft(my_gen)
        else:
            self._fire_pulse_medium(my_gen)

    def _fire_pulse_hard(self, my_gen):
        # Hard mode: the old uncapped scale-to-255 peak, held for one instant with no decay ramp
        # at all — a crisp strobe rather than an eased fade.
        # Strips and bulbs release independently: the strip keeps its crisp PULSE_HARD_HOLD_S
        # window, the bulb holds ~5x that so it has time to physically reach full brightness.
        beat_s = max(0.05, self.tap.beat_seconds)
        bulb_hold = min(self.PULSE_HARD_HOLD_BULB_S, self.PULSE_HARD_HOLD_BULB_MAX_FRAC * beat_s)
        bulb_hold = max(self.PULSE_HARD_HOLD_S, bulb_hold)

        def _flash():
            # Every edge is `final` (forced), strips included (see _set_pulse_blend's force=):
            # a strobe edge that waits out a rate cap or a flush tick wouldn't read as an
            # instant hit, and 2 full bursts per beat is the load hard mode has always produced
            # and the hardware demonstrably tolerates.
            self._set_pulse_cap(None)
            # Confidence-scaled peak (see _pulse_depth). The cap stays None — a shallow flash still
            # travels toward the same UNCAPPED peak, it just doesn't go all the way there.
            self._set_pulse_blend(1.0 - self._pulse_depth(), force=True)
            if self.real is not None:
                self.real.pulse_reassert(final=True)
            time.sleep(self.PULSE_HARD_HOLD_S)
            if my_gen != self._pulse_gen:
                return   # superseded by the next beat — let it own pulse_blend/pulse_cap
            self._set_pulse_cap(5.0, bulbs=False)          # strips release first...
            self._set_pulse_blend(1.0, bulbs=False, force=True)
            time.sleep(bulb_hold - self.PULSE_HARD_HOLD_S)
            if my_gen != self._pulse_gen:
                return
            self._set_pulse_blend(1.0, strips=False)       # ...bulbs (and the UI) hold longer
            self._set_pulse_cap(5.0, strips=False)
            if self.real is not None:
                self.real.pulse_reassert(final=True)
        threading.Thread(target=_flash, daemon=True).start()

    def _fire_pulse_medium(self, my_gen):
        # A tempo-scaled ease-out: instant (capped) peak, then steps easing back to the true
        # color over almost the whole beat gap (see PULSE_DECAY_* above). Each step sets the live
        # blend on every driver, then nudges via pulse_reassert() — UNFORCED, so each driver's
        # own dirty check / rate cap decides what actually goes on the wire (a bulb the scene
        # just wrote, or whose post-blend bytes didn't change, gets no packet; razer strips get
        # nothing at all mid-ramp — the 40 Hz flush loop carries the blend itself). Only the
        # last step (blend=1.0) forces, guaranteeing every light lands back on its true color.
        beat_s = max(0.05, self.tap.beat_seconds)
        decay_s = max(self.PULSE_DECAY_MIN_S, beat_s * self.PULSE_DECAY_FRACTION)
        # Step count adapts so spacing stays ≥ PULSE_STEP_MIN_S (clears the bulbs' rate cap),
        # capped at PULSE_DECAY_STEPS so slower tempos keep the original granularity.
        n = max(4, min(self.PULSE_DECAY_STEPS, int(decay_s / self.PULSE_STEP_MIN_S) + 1))
        d = self._pulse_depth()   # once per beat, never per step — see _pulse_depth
        ramp = [(decay_s * i / (n - 1), 1.0 - d * (1.0 - i / (n - 1)) ** 2) for i in range(n)]

        def _ramp():
            t0 = time.time()
            for k, (delay, blend) in enumerate(ramp):
                wait = t0 + delay - time.time()
                if wait > 0:
                    time.sleep(wait)
                if not self.pulse_enabled:
                    self._clear_strip_pulse_queue()
                    self._strip_pulse_now(blend=1.0)   # instant on the way out, no lag
                    self._set_pulse_blend(1.0, strips=False)
                    if self.real is not None:
                        self.real.pulse_reassert(final=True)
                    self.strips.pulse_reassert(final=True)
                    return
                if my_gen != self._pulse_gen:
                    return   # superseded by the next beat's ramp — let it own pulse_blend
                final = k == n - 1   # last step: force the true-color restore onto the wire
                # The strips' forced restore rides the lag queue (force=) rather than firing
                # here — a direct reassert would land a full delay-line before the blend it's
                # meant to carry.
                self._set_pulse_blend(blend, force=final)
                if self.real is not None:
                    self.real.pulse_reassert(final=final)
                # VirtualDriver needs no reassert — .state() applies pulse_blend live at read time.
        threading.Thread(target=_ramp, daemon=True).start()

    def _fire_pulse_soft_rise(self, bi, time_to_next):
        """Pre-rise half of "soft" style, scheduled from _beat_pulse_loop ~PULSE_SOFT_RISE_S
        before beat `bi` lands (has to start before the beat, so it can't live in
        _fire_pulse_soft, which only runs AT the beat). Eases blend from 1.0 (true color) toward
        PULSE_SOFT_RISE_TARGET — barely, gradual, not a full peak — over the `time_to_next`
        seconds remaining. Claims _pulse_gen itself so the PREVIOUS beat's long tail
        (_fire_pulse_soft) is superseded right here, not later at this beat's peak — i.e. the
        tail only ends when the next beat's rise comes on, per the request."""
        self._pulse_gen += 1
        my_gen = self._pulse_gen
        self._pulse_soft_rise_gen = my_gen
        self._pulse_soft_rise_bi = bi

        n = 4
        d = self._pulse_depth()
        ramp = [(time_to_next * i / (n - 1),
                 1.0 - d * (1.0 - self.PULSE_SOFT_RISE_TARGET) * (i / (n - 1))) for i in range(n)]

        def _ramp():
            t0 = time.time()
            for delay, blend in ramp:
                wait = t0 + delay - time.time()
                if wait > 0:
                    time.sleep(wait)
                if not self.pulse_enabled:
                    self._clear_strip_pulse_queue()
                    self._strip_pulse_now(blend=1.0)
                    self._set_pulse_blend(1.0, strips=False)
                    if self.real is not None:
                        self.real.pulse_reassert(final=True)
                    self.strips.pulse_reassert(final=True)
                    return
                if my_gen != self._pulse_gen:
                    return   # superseded — the beat's own peak call (or a later rise) owns it now
                self._set_pulse_blend(blend)   # unforced — same dirty-check/rate-cap convention
                if self.real is not None:      # as every other mid-ramp step in the file
                    self.real.pulse_reassert(final=False)
        threading.Thread(target=_ramp, daemon=True).start()

    def _fire_pulse_soft(self, my_gen):
        # Peak+decay half of "soft" style — the pre-rise that leads into this is scheduled
        # separately (_fire_pulse_soft_rise/_beat_pulse_loop). Identical ramp-thread mechanics to
        # _fire_pulse_medium, just tuned for a much longer, gentler tail: PULSE_SOFT_DECAY_FRACTION
        # fills virtually the whole beat gap (vs. medium's 0.92 margin) and PULSE_SOFT_DECAY_EXPONENT
        # (well under medium's 2) keeps it close to peak brightness almost the whole way, only
        # dropping right at the very end.
        beat_s = max(0.05, self.tap.beat_seconds)
        decay_s = max(self.PULSE_DECAY_MIN_S, beat_s * self.PULSE_SOFT_DECAY_FRACTION)
        n = max(4, min(self.PULSE_DECAY_STEPS, int(decay_s / self.PULSE_STEP_MIN_S) + 1))
        d = self._pulse_depth()
        ramp = [(decay_s * i / (n - 1),
                 1.0 - d * (1.0 - i / (n - 1)) ** self.PULSE_SOFT_DECAY_EXPONENT) for i in range(n)]

        def _ramp():
            t0 = time.time()
            for k, (delay, blend) in enumerate(ramp):
                wait = t0 + delay - time.time()
                if wait > 0:
                    time.sleep(wait)
                if not self.pulse_enabled:
                    self._clear_strip_pulse_queue()
                    self._strip_pulse_now(blend=1.0)
                    self._set_pulse_blend(1.0, strips=False)
                    if self.real is not None:
                        self.real.pulse_reassert(final=True)
                    self.strips.pulse_reassert(final=True)
                    return
                if my_gen != self._pulse_gen:
                    return
                final = k == n - 1
                self._set_pulse_blend(blend, force=final)
                if self.real is not None:
                    self.real.pulse_reassert(final=final)
        threading.Thread(target=_ramp, daemon=True).start()

    def _fire_pulse_reverse_build(self, bi, time_to_next):
        """Build half of "reverse" style, scheduled from _beat_pulse_loop as soon as the PREVIOUS
        beat lands (so it has virtually the whole `time_to_next` gap to work with) rather than
        waiting for beat `bi` itself — that's what makes the peak land ON `bi` instead of the
        build only starting there. Ease-in ramp, blend 1.0 -> 0.0 (true color -> uncapped peak,
        same as hard) via PULSE_REVERSE_RISE_EXPONENT — accelerating toward the peak, but a
        low-enough exponent that the climb is noticeable from early on rather than sitting nearly
        flat at first. PULSE_REVERSE_RISE_FRACTION leaves a small margin so the peak (and the
        forced wire write that carries it) lands slightly BEFORE `bi`, not after. Reuses medium's
        safe step-thread mechanics (only the final step forces) rather than forcing every step,
        which is the exact wire-overload mistake documented above _fire_pulse_medium's constants.
        Claims _pulse_gen itself so _fire_pulse_reverse_release can reuse the same token instead
        of racing it — see there."""
        self._pulse_gen += 1
        my_gen = self._pulse_gen
        self._pulse_reverse_build_gen = my_gen
        self._pulse_reverse_build_bi = bi

        rise_s = max(self.PULSE_DECAY_MIN_S, time_to_next * self.PULSE_REVERSE_RISE_FRACTION)
        # Pull the peak's landing time earlier by a flat PULSE_REVERSE_LEAD_S (see its own comment)
        # rather than baking it into RISE_FRACTION, which would scale with the beat period instead
        # of shifting by a constant amount.
        rise_s = max(self.PULSE_DECAY_MIN_S, rise_s - self.PULSE_REVERSE_LEAD_S)
        n = max(4, min(self.PULSE_DECAY_STEPS, int(rise_s / self.PULSE_STEP_MIN_S) + 1))
        d = self._pulse_depth()
        ramp = [(rise_s * i / (n - 1),
                 1.0 - d * (i / (n - 1)) ** self.PULSE_REVERSE_RISE_EXPONENT) for i in range(n)]

        def _ramp():
            t0 = time.time()
            self._set_pulse_cap(None)   # uncapped peak, same as hard
            for k, (delay, blend) in enumerate(ramp):
                wait = t0 + delay - time.time()
                if wait > 0:
                    time.sleep(wait)
                if not self.pulse_enabled:
                    self._clear_strip_pulse_queue()
                    self._strip_pulse_now(blend=1.0, cap=5.0)
                    self._set_pulse_blend(1.0, strips=False)
                    self._set_pulse_cap(5.0, strips=False)
                    if self.real is not None:
                        self.real.pulse_reassert(final=True)
                    self.strips.pulse_reassert(final=True)
                    return
                if my_gen != self._pulse_gen:
                    return
                final = k == n - 1   # last step reaches the peak (blend 1.0-d) and forces it out
                self._set_pulse_blend(blend, force=final)
                if self.real is not None:
                    self.real.pulse_reassert(final=final)
        threading.Thread(target=_ramp, daemon=True).start()

    def _fire_pulse_reverse_release(self, bi):
        """Release half of "reverse" style, called AT beat `bi` from _beat_pulse_loop. If the
        build (above) reached peak in time for this exact beat, blend is already sitting at the
        build's peak (1.0 - _pulse_depth(), forced) — this just snaps it back to true color
        near-instantly, hard mode's exact
        release mechanics ("virtually no tail" is exactly what that already does). Reuses the
        build's own _pulse_gen token (rather than bumping a fresh one) so a build still finishing
        its last step or two isn't cut off out from under itself.

        If no build reached this beat (the very first "reverse" beat after switching styles, or
        a stride change meant nothing was armed in time) there's nothing to release — fall back
        to an ordinary hard flash instead, since there's no time left to build one now."""
        if self._pulse_reverse_build_bi != bi:
            self._pulse_gen += 1
            self._fire_pulse_hard(self._pulse_gen)
            return
        my_gen = self._pulse_reverse_build_gen
        beat_s = max(0.05, self.tap.beat_seconds)
        bulb_hold = min(self.PULSE_HARD_HOLD_BULB_S, self.PULSE_HARD_HOLD_BULB_MAX_FRAC * beat_s)
        bulb_hold = max(self.PULSE_HARD_HOLD_S, bulb_hold)

        def _release():
            time.sleep(self.PULSE_HARD_HOLD_S)
            if my_gen != self._pulse_gen:
                return
            self._set_pulse_cap(5.0, bulbs=False)
            self._set_pulse_blend(1.0, bulbs=False, force=True)
            time.sleep(bulb_hold - self.PULSE_HARD_HOLD_S)
            if my_gen != self._pulse_gen:
                return
            self._set_pulse_blend(1.0, strips=False)
            self._set_pulse_cap(5.0, strips=False)
            if self.real is not None:
                self.real.pulse_reassert(final=True)
        threading.Thread(target=_release, daemon=True).start()

    def _pulse_stride(self, audio_active):
        """How many beat-grid slots apart Beat Light flashes right now, or 0 for "don't flash".
        Every-4th beat, always (scaled by pulse_rate below) — the flash COUNT per measure is a
        fixed constant, not derived from how the drums are actually arranged, so two songs at the
        same BPM flash at the same rate regardless of snare density (2026-08-31, see _pulse_phase
        for where the actual drum pattern still gets a say — WHICH beat, not how many). Never from
        confidence either; confidence instead scales the flash's brightness alone (see
        _pulse_depth). Used both at the beat itself and a beat ahead of time (by "soft" style's
        pre-rise, see _beat_pulse_loop) to decide whether a beat is going to fire.

        Auto Tap is held to a deliberately conservative standard: flash only while the PLL HOLDS a
        lock, something is currently audible, and the reported tempo is stable enough to believe
        (AUDIO_CONF_FLASH_MIN). Flashing on a beat grid that is merely free-running is flashing
        with false confidence — and `audible` in particular is what makes the flashing stop within
        a third of a second of the music stopping, rather than riding the grid through the seconds
        a lock drop takes. Manual tap mode is unaffected: a hand-tapped tempo is authoritative by
        definition, and always flashes every 4th beat.

        The FLOOR (AUDIO_CONF_FLASH_MIN/_FLASH_DROP) gets hysteresis: at that threshold the
        alternative to flashing is not flashing, so chatter there is a light switching on and off
        rather than a cadence changing."""
        if audio_active:
            at = self.audio_tempo
            floor = AUDIO_CONF_FLASH_DROP if self._pulse_flash_on else AUDIO_CONF_FLASH_MIN
            if not (at.locked and at.audible and at.confidence >= floor):
                self._pulse_flash_on = False
                return 0
            self._pulse_flash_on = True
            # Flash COUNT per measure is fixed (every-4th-beat, i.e. once/measure, scaled by
            # pulse_rate below) and never comes from _SnarePattern's detected period. It used to:
            # a loop whose snare lands every 2 beats flashed twice a measure, one landing every 4
            # flashed once — so two songs at the SAME BPM could flash at different rates depending
            # purely on arrangement, which read as inconsistent (2026-08-31, user request). Snare
            # detection still controls WHICH beat(s) within this fixed cadence get the flash — see
            # _pulse_phase, which reads snare_period/snare_anchor_t independently of this stride.
            base = 4
            return max(1, round(base / self.pulse_rate))
        # Manual tap: always flashes, and clears the hysteresis latch on the way past. The latch
        # means "already flashing, so use the lower release threshold", which is a claim about the
        # AUDIO path only — leaving it set would let a round trip through manual mode hand Auto Tap
        # the release threshold as its start threshold.
        self._pulse_flash_on = False
        return max(1, round(4 / self.pulse_rate))

    def _pulse_phase(self, stride):
        """Which residue of the beat index Beat Light fires on.

        Aligning the grid (see _align_to_audio_beat) puts beat BOUNDARIES on the drums, which is
        alignment modulo one beat — it cannot say which of the next `stride` beats carries the
        snare. That is this: the detector reports an absolute time known to sit on the snare, and
        its beat index modulo the stride is the residue to fire on. Zero (today's behaviour) when
        there is nothing to go on, so manual tap and an unlocked detector are unchanged.
        """
        if stride <= 1 or self.tempo_source != "audio":
            return 0
        # No pattern, no slot. _SnarePattern reports period 1 for "no opinion", and in that case
        # the stride came from the confidence tiers, not from the drums — so there is no snare slot
        # to honour and the residue must be 0 (today's behaviour, flash on the plain beat).
        # Reading the anchor anyway returns a residue derived from a beat the detector never
        # claimed was a snare, and `bi % stride` then waits for a beat that need never come round.
        if self.audio_tempo.snare_period <= 1:
            return 0
        anchor = self.audio_tempo.snare_anchor_t
        if not anchor:
            return 0
        beat_s = max(0.05, self.tap.beat_seconds)
        ref = self.phase_origin - self.beat_latency
        # The residue is only meaningful if `ref` is the SAME grid the anchor was measured
        # against. phase_origin is re-based whenever the tempo moves (measured live: jumps of
        # +19.4s, +6.0s and -103.8s inside a single minute while the PLL was settling), and an
        # anchor timed against the old origin produces a residue against the new one that is
        # essentially arbitrary and different every beat. `bi % stride == phase` then has no
        # reason to ever come true — which is exactly what happened: Beat Light stopped firing
        # entirely, not rarely, from the commit that introduced this.
        #
        # So the anchor has to be RECENT relative to the grid it is being read against. Stale, and
        # we fall back to residue 0 — today's behaviour, the light on the plain beat — because a
        # Beat Light that flashes on the wrong beat is a bad night and one that never flashes at
        # all is a broken feature.
        age = time.time() - anchor
        if not (-beat_s <= age <= self.PULSE_ANCHOR_MAX_AGE_S):
            return 0
        return int(math.floor((anchor - ref) / beat_s)) % stride

    def _beat_pulse_loop(self):
        """Runs for the server's whole lifetime (started once in __init__), independent of
        pulse_enabled — it has to keep watching for a relock (to resume flashing) and for real
        silence (to enter/exit the Pulse fallback) at all times, not just while Beat Light is on."""
        last_beat = None
        # Debounce edges for the Auto Dim state machine below. Its evidence (at.silent_for against
        # AUDIO_DIM_QUIET_S/_SOUND_S) is recomputed per chunk with no hysteresis of its own, so
        # audio hovering at the level gate can toggle it — and every false edge is a scene change.
        # Note the machine deliberately does NOT consult tempo_source: the detector listens from
        # boot whether or not Auto Tap is driving the tempo, so Auto Dim works with Auto Tap off.
        quiet_since = None
        loud_since = None
        manual_held_prev = False  # tracks the manual-park-hold (red) edge — see below
        # Upcoming beat index "soft" style's pre-rise has already fired for — armed once per
        # beat so a few poll ticks landing inside the rise window don't restart it.
        soft_rise_armed_bi = None
        # Beat index "reverse" style's build-up is currently aimed at — armed once per beat, same
        # idea as soft_rise_armed_bi.
        reverse_build_armed_bi = None
        # Beat index "reverse" style's release has already early-fired for (see the
        # PULSE_REVERSE_LEAD_S check below) — armed once per beat so the once-per-beat fallback
        # further down doesn't also fire it a second time.
        reverse_release_armed_bi = None
        # This loop drives BOTH Beat Light and Auto Dim. It is a daemon thread started once for the
        # server's lifetime, so ONE unhandled exception silently ends both features for good — and
        # /state keeps reporting pulse_enabled, lock and confidence as if all were well, because
        # those are written by other threads. That is exactly how this hid: Beat Light never fired
        # a single time and Auto Dim never parked the stage, with every gate in /state healthy.
        # A crash here must be loud and must not be fatal.
        fail_logged = False
        next_tick = time.monotonic() + 0.02
        while True:
          try:
            _loop_cpu("pulse")
            beat_s = max(0.05, self.tap.beat_seconds)
            bi = self._beat_index(beat_s)
            audio_active = self.tempo_source == "audio"
            # Auto Dim, as one explicit debounced state machine.
            #
            # The question it answers is "has the room gone quiet", and nothing else. It used to
            # additionally require Auto Tap to be the tempo source AND to have locked a beat at
            # some point since — so turning Auto Tap on during a quiet moment, or playing something
            # the PLL never locked to, meant silence never dimmed anything. The detector listens
            # continuously regardless of tempo_source.
            #
            # Deliberately NOT gated on heard_sound_ever any more (was: "is this mic alive at
            # all", to stop a dead/unplugged dongle from silently parking the rig in Pulse right
            # after boot). Explicit user call 2026-08-24: silence is silence — Auto Dim should be
            # armed and ready from boot without first needing to prove the mic works, even at the
            # cost of a genuinely dead dongle also parking on Pulse (a graceful, visible fallback,
            # not a worse outcome than freezing on whatever scene booted).
            #
            # Note this is about SCENES and stays deliberately slow. Beat Light's own reaction to
            # silence is separate and fast — see audio_tempo.audible in _pulse_stride.
            now = time.time()
            at = self.audio_tempo
            # Drain the audio capture process's diag lines into /diag, and apply the confirmed-
            # bpm/beat-align events it published since the last tick — see AudioTempoDetector.poll
            # for why these live here instead of firing straight from the capture loop itself
            # (which now runs in a separate OS process, see [[router-is-4-core-multiprocessing-
            # plan]] in memory).
            at.poll()
            # Manual-park-hold (red) -> armed (green) is a DETERMINISTIC edge, not a race with
            # the quiet debounce below. User-specified behavior (2026-08-24): the moment the
            # AUTO_MANUAL_PARK_HOLD_S countdown ends, if the operator is still sitting on their
            # own Pulse/Off pick, it must go green right then — not depend on separately
            # winning the ordinary quiet_since/AUDIO_DIM_ENTER_S race afterward, which could
            # leave it looking permanently unarmed (measured live: stuck purple indefinitely,
            # even once playing resumed, because nothing was ever armed to exit). If the
            # operator has since picked a different scene, this is skipped and it correctly
            # stays unarmed for that scene — this is the ONLY new mechanism; the ordinary
            # quiet-triggered arming path below is unchanged and can still arm it early.
            manual_held = (now - self._manual_park_at) < AUTO_MANUAL_PARK_HOLD_S
            if (manual_held_prev and not manual_held
                    and self.current in ("pulse", "off")
                    and not self._pulse_fallback_active):
                self._enter_pulse_fallback()
            manual_held_prev = manual_held
            # Backstop for the "armed in place" branch of _enter_pulse_fallback (current is
            # already Pulse/Off, so it sets the flag directly with no request_scene call for
            # _set_scene_locked's own reconciliation to catch): if that flag is somehow True
            # while _pulse_fallback_scene is None (its signature — a parked-over target scene
            # is never None) AND self.current is no longer Pulse/Off, the premise it was armed
            # on is stale and nothing will ever un-stick it on its own. Live-confirmed 2026-08-24
            # (boot-time only, root cause not fully pinned down): silence_active stuck True with
            # the scene sitting on the post-boot default, for the rest of a long quiet stretch,
            # until an unrelated manual pick incidentally cleared it via _set_scene_locked.
            if (self._pulse_fallback_active and self._pulse_fallback_scene is None
                    and self.current not in ("pulse", "off")):
                self._pulse_fallback_active = False
            # THREE states, not two. "Not quiet" is NOT the same claim as "sound came back", and
            # conflating them made the rig light itself up in a dead room every 60 seconds:
            #
            #   21:59:25  SCENE      chase -> pulse (dim-enter)          <- correct, room went quiet
            #   22:00:23  AUDIO-HEAL silent 60s, reopening /dev/dsp
            #   22:00:24  SCENE      pulse -> disco (dim-exit-resumed)   <- 1s later, still silent
            #
            # The capture self-heal (see _capture_loop's AUDIO-HEAL block) reopens the device after
            # 60s of silence, which returns through _run and resets heard_sound_ever — correct on
            # its own terms, since that flag means "cleared the gate SINCE CAPTURE STARTED" and
            # capture just restarted. But the old `loud_since = None if quiet else (loud_since or
            # now)` treated the resulting not-quiet as positive evidence of sound, so one second
            # later the resumed path fired and jumped to a random scene. That jump ignores
            # auto_on, so it looked exactly like Auto Scene running with Auto Scene switched off,
            # and it repeated every 60s for as long as the room stayed silent.
            #
            # So each timer now advances only on POSITIVE evidence of its own state, and the
            # detector-knows-nothing case (any restart: heal, dongle replug, capture error) holds
            # both timers where they are. Holding is the right answer, not a default to either
            # side: a restart is not news about the room, so whatever was true before it stays
            # true until the mic actually reports something.
            #
            # The evidence is at.silent_for, NOT at.no_signal: no_signal is deliberately slow (4-8s)
            # for its other consumers, and riding it put Auto Dim 6-10s behind the music. Reading
            # the raw number lets this pick its own pair of thresholds with a dead band between
            # them, which is also what keeps the three states above genuinely three — in the band
            # neither `quiet` nor `sound` is true and both timers hold, exactly as they must when
            # the detector has restarted and knows nothing.
            quiet = at.silent_for >= AUDIO_DIM_QUIET_S
            sound = at.silent_for < AUDIO_DIM_SOUND_S
            if quiet:
                quiet_since, loud_since = (quiet_since or now), None
            elif sound:
                quiet_since, loud_since = None, (loud_since or now)
            # `or self.current == "pulse"`: arming the operator's OWN Pulse for a wake-up is a
            # scene choice, not a dim, so it is gated on Auto Scene (checked inside
            # _enter_pulse_fallback) rather than on Auto Dim. Folded into this condition rather
            # than added as a fourth branch so the disable path below keeps working — with Auto
            # Dim switched off mid-silence on any OTHER scene this is still False, and the
            # un-park branch still runs.
            if ((self.silence_fallback_enabled or self.current == "pulse")
                    and quiet_since is not None
                    and now - quiet_since >= AUDIO_DIM_ENTER_S
                    and now - self._dim_resumed_t >= AUDIO_DIM_REENTER_COOLDOWN_S
                    # Any manual pick (not just Pulse/Off — see request_scene) buys
                    # AUTO_MANUAL_PARK_HOLD_S of protection from being yanked straight back
                    # into Pulse by an already-in-progress quiet_since debounce.
                    and now - self._manual_park_at >= AUTO_MANUAL_PARK_HOLD_S):
                # _enter_pulse_fallback() itself is a no-op once already parked (see its
                # docstring), and this whole condition stays true for as long as the room stays
                # quiet — so log the edge only, not every ~20ms tick this branch is taken.
                if not self._pulse_fallback_active:
                    _diag_record("AUDIO-DIM-DECIDE",
                                 f"dim-enter fired, quiet_since age={now - quiet_since:.3f}s "
                                 f"silent_for={at.silent_for:.3f}s")
                self._enter_pulse_fallback()
            elif (loud_since is not None and now - loud_since >= AUDIO_DIM_EXIT_S
                    and now - self._manual_park_at >= AUTO_MANUAL_PARK_HOLD_S):
                if self._pulse_fallback_active:
                    _diag_record("AUDIO-DIM-DECIDE",
                                 f"undim-exit fired, loud_since age={now - loud_since:.3f}s "
                                 f"silent_for={at.silent_for:.3f}s")
                self._exit_pulse_fallback(resumed=True)   # the music genuinely came back
            elif not self.silence_fallback_enabled:
                self._exit_pulse_fallback(resumed=False)  # feature switched off — restore, no jump
            # Auto Scene's OWN silence tracking, off the same quiet_since/loud_since debounce as
            # Auto Dim's enter/exit above but not gated on silence_fallback_enabled — so the
            # SILENCE readout and the "any length of silence resets to normal" rule below both
            # work with Auto Dim switched off (reported live 2026-08-25: with Auto Dim off, the
            # readout stayed on a stale "CHILL n/16" through a genuinely silent room instead of
            # showing SILENCE, and never reset the group when sound came back).
            if not self._auto_silent_active and quiet_since is not None \
                    and now - quiet_since >= AUDIO_DIM_ENTER_S:
                self._auto_silent_active = True
            elif self._auto_silent_active and loud_since is not None \
                    and now - loud_since >= AUDIO_DIM_EXIT_S:
                self._auto_silent_active = False
                # Any length of silence -> the next pick defaults back to the normal (SOLID)
                # energy tier rather than resuming wherever the window average left off. When
                # Auto Dim is managing this same edge, _exit_pulse_fallback(resumed=True) above
                # already did this and picked the actual scene; this just makes the same reset
                # happen unconditionally, including with Auto Dim off (where nothing else does).
                self._auto_current_group = "SOLID"
                self._auto_window_next_beat = bi + self.AUTO_WINDOW_BEATS
                self._auto_window_conf_sum = 0.0
                self._auto_window_conf_n = 0
                self._auto_first_decision = True
            # `silent` gates Beat Light's scene-level pausing only; the per-beat decision is
            # _pulse_stride's, which is stricter still.
            silent = self._pulse_fallback_active

            # "soft" style's pre-rise has to start BEFORE the beat lands (see PULSE_SOFT_RISE_S),
            # so it can't be scheduled from _fire_pulse_flash (which only runs AT the beat) — this
            # loop already polls at 0.02s resolution and has beat_s/bi in scope, so it just checks
            # how close the upcoming beat is (via _beat_frac, same phase reference as _beat_index)
            # and fires the rise early once it's within the window. Only arms for beats that will
            # actually fire (same stride/enabled/silent/scene gating as the real fire below) so
            # a stride-skipped beat (lower confidence tiers) doesn't get a rise with no peak after it.
            if (self.pulse_style == "soft" and self.pulse_enabled and not silent
                    and self.current not in self.PULSE_MUTE_SCENES):
                next_bi = bi + 1
                stride = self._pulse_stride(audio_active)
                if (stride and next_bi % stride == self._pulse_phase(stride)
                        and next_bi != soft_rise_armed_bi):
                    time_to_next = (1.0 - self._beat_frac(beat_s)) * beat_s
                    if time_to_next <= self.PULSE_SOFT_RISE_S:
                        soft_rise_armed_bi = next_bi
                        self._fire_pulse_soft_rise(next_bi, time_to_next)

            # "reverse" style's release also has to land BEFORE the beat now (PULSE_REVERSE_LEAD_S),
            # same reasoning as the soft-rise block above: the once-per-beat block below only
            # notices once bi itself has advanced, which is too late to fire early. armed_bi's
            # target is set a beat ahead in the once-per-beat block, so this just watches how close
            # that armed beat is and fires the release once it's within the lead window.
            if (self.pulse_style == "reverse" and reverse_build_armed_bi is not None
                    and reverse_build_armed_bi != reverse_release_armed_bi):
                time_to_target = (reverse_build_armed_bi - bi - self._beat_frac(beat_s)) * beat_s
                if time_to_target <= self.PULSE_REVERSE_LEAD_S:
                    reverse_release_armed_bi = reverse_build_armed_bi
                    self._fire_pulse_reverse_release(reverse_build_armed_bi)

            if bi != last_beat:
                last_beat = bi
                stride = self._pulse_stride(audio_active)
                # Split into "is Beat Light live at all" and "is THIS the beat". The first half is
                # what the toggle reports (see _pulse_firing above): the whole gate minus the
                # per-beat phase test. bi is the absolute beat-grid index, so this stays in sync
                # with the grid regardless of when Beat Light was toggled on/off or the stride
                # changed. Evaluated once per beat, so `firing` can be at most one beat stale; bi
                # keeps advancing on the free-running grid even in silence, so it always catches up
                # rather than latching. `firing` is tested FIRST so a 0 stride short-circuits
                # before `bi % stride` can divide by zero.
                #
                # Strobe's own flash already conflicts visually with Beat Light's — skip firing
                # while it's current (not a full disable: resumes instantly on any other scene).
                firing = (bool(stride) and self.pulse_enabled and not silent
                          and self.current not in self.PULSE_MUTE_SCENES)
                self._pulse_firing = firing
                should_fire = firing and bi % stride == self._pulse_phase(stride)
                if should_fire:
                    self._pulse_fire_seq += 1
                    # How late past the compensated grid tick this fire is running — the
                    # scheduling half of "is the flash on the beat" (/state: pulse_off_ms).
                    self._pulse_fire_off = self._beat_frac(beat_s) * beat_s
                # When the light ACTUALLY fires, stamped on the same clock the audio is. This is
                # the only measurement that can tell "the detector found the right snare" from
                # "the light landed on it" — the two are different claims and only the second one
                # is what the room sees. Scored offline against snare_ref.py's labels; without it
                # this feature can only be graded on how it looks, which is how this project
                # previously shipped a detector that scored 20% on its main test file.
                if should_fire:
                    _diag_record("PULSE", f"bi={bi} stride={stride} "
                                          f"phase={self._pulse_phase(stride)} "
                                          f"style={self.pulse_style} beat_s={beat_s:.3f}",
                                 data={"bi": bi, "stride": stride,
                                       "phase": self._pulse_phase(stride)},
                                 to_disk=False)
                if self.pulse_style == "reverse":
                    # Unlike every other style, "reverse"'s peak has to land almost exactly ON the
                    # beat (PULSE_REVERSE_LEAD_S early — see the per-tick early-fire check above),
                    # which means its build-up ramp needs virtually the WHOLE gap leading up to
                    # it — so building starts here, right as the gap begins, rather than at the
                    # beat that will end it (see _fire_pulse_reverse_build's docstring for why).
                    # The early-fire check above normally already released this beat before we get
                    # here — this is only a fallback for the very first reverse beat after
                    # switching styles, when nothing was armed in time to fire early.
                    if should_fire and reverse_release_armed_bi != bi:
                        self._fire_pulse_reverse_release(bi)
                    # Arm the build toward whichever beat fires NEXT (search forward past any
                    # stride-skipped beats — bounded, stride maxes out at 8) so a lower-confidence
                    # cadence still gets its peak on the right beat instead of a skipped one.
                    if self.pulse_enabled and not silent and self.current not in self.PULSE_MUTE_SCENES:
                        next_stride = self._pulse_stride(audio_active)
                        if next_stride:
                            nb = bi + 1
                            while nb % next_stride != self._pulse_phase(next_stride):
                                nb += 1
                            if nb != reverse_build_armed_bi:
                                reverse_build_armed_bi = nb
                                time_to_next = (nb - bi - self._beat_frac(beat_s)) * beat_s
                                self._fire_pulse_reverse_build(nb, time_to_next)
                elif should_fire:
                    self._fire_pulse_flash(bi if self.pulse_style == "soft" else None)
            # Deadline-based pacing (see _strip_flush_loop's identical fix, same session, for the
            # full rationale): a fixed sleep(0.02) lets each tick's own processing time add
            # directly to the period, so the real cadence drifts under load instead of holding
            # steady — this loop drives Beat Light phase AND Auto Dim's timing, so cadence drift
            # here is exactly the kind of thing worth removing. Resets rather than catches up if a
            # tick falls more than one period behind (a genuine stall).
            now = time.monotonic()
            if now - next_tick > 0.02:
                _PACE["pulse_late"] += 1        # see _PACE — zero cost unless already late
                _PACE["late_ms"] = max(_PACE["late_ms"], (now - next_tick) * 1000.0)
                next_tick = now + 0.02
            else:
                next_tick += 0.02
            time.sleep(max(0.0, next_tick - time.monotonic()))
          except Exception as e:
            if not fail_logged:
                fail_logged = True
                _diag_record("PULSE-ERR", f"{type(e).__name__}: {e} | "
                                          + traceback.format_exc().replace(chr(10), " ~ ")[-700:])
            next_tick = time.monotonic() + 0.2
            time.sleep(0.2)

    def set_scene(self, name, instant=False, reason="?"):
        t_req = time.monotonic()
        with self._scene_lock:
            t_lock = time.monotonic()
            self._set_scene_locked(name, instant=instant, reason=reason)
            t_done = time.monotonic()
        # Ring-only switch timing forensics: how long a button press actually spends waiting
        # for the scene lock vs inside the switch itself (joins, entry setup, first sends).
        _diag_record("SCENE-T", f"{name} lock={1000*(t_lock-t_req):.0f}ms "
                                f"switch={1000*(t_done-t_lock):.0f}ms ({reason})",
                     to_disk=False)
        # Same numbers onto the session timeline. The series always gets the cost; only a
        # genuinely slow switch earns an event, so a normal set doesn't crowd out the drops.
        total_ms = 1000 * (t_done - t_req)
        _PACE["scene_switch_ms"] = max(_PACE["scene_switch_ms"], total_ms)
        if total_ms > 150:
            _tm_event("SCENE-SLOW", f"{name} took {total_ms:.0f}ms ({reason})", sev=1, gap=0)

    def _set_scene_locked(self, name, instant=False, reason="?"):
        # Refuse rather than freeze. Every caller funnels through here, so this catches an HTTP
        # request, a typo in AUTO_SCENES and a stale persisted name alike — and leaves the stage
        # on whatever it was already showing, which is always a better outcome than a dead scene.
        if name not in self.SCENE_NAMES:
            _diag_record("SCENE", f"refused unknown scene {name!r} ({reason})")
            return
        # Provenance: every scene change is attributable. Without this, a scene that changes on
        # its own is indistinguishable in the log from one the operator pressed — and the whole
        # class of "why did it jump?" bugs (Auto Dim, the auto-cycler, a stall restart) can only
        # be told apart by WHO called. Cheap: one line per change, and scene changes are rare.
        if name != self.current:
            # Every scene change funnels through here — the one place that can reconcile
            # _pulse_fallback_active (the armed/dimming, purple/green indicator) against
            # reality instead of trusting whoever set it earlier. If something OTHER than
            # Auto Dim's own machinery (a manual pick, Auto Scene's rotation, a stall-restart)
            # is moving the stage away from its parked target, that armed flag is now stale —
            # clear it immediately rather than leaving it lying until some later trigger
            # happens to call _exit_pulse_fallback. This was the root of the long-hunted
            # color/scene desync bug: a manual pick while parked went straight through
            # set_scene, never touching _pulse_fallback_active, so the indicator kept
            # claiming "dimming" long after the stage had moved on.
            if self._pulse_fallback_active and reason not in (
                    "dim-enter", "dim-exit-resumed", "dim-exit-restore"):
                self._pulse_fallback_active = False
                self._pulse_fallback_scene = None
                self._pulse_fallback_entered_at = None
            # Auto Dim flaps used to be legible only by correlating this line's timestamp
            # against a separately-polled /state snapshot (done externally all night on
            # 2026-08-24) — attach the audio state AT THE MOMENT of the flap instead, so
            # /diag alone answers "why did it flap right then." Also counts the flap toward
            # the current warm-up episode, if one is running (see _capture_loop).
            snap = ""
            if reason in ("dim-enter", "dim-exit-resumed", "dim-exit-restore"):
                at = self.audio_tempo
                snap = (f" [silent_for={at.silent_for:.2f} level={at.level_raw:.0f} "
                        f"backlog={at.backlog_s:.2f} shed={at.shed_s:.2f}]")
                if at.warmup_active:
                    at.warmup_flaps += 1
            _diag_record("SCENE", f"{self.current} -> {name} ({reason})"
                                  + (" instant" if instant else "") + snap)
        # Live crossfade rollout: switching into a SCENE_ENTRY scene (not instant, >1 slot —
        # same eligibility as the reveal gate below) keeps the CURRENT thread alive as the
        # "outgoing" generation instead of hard-killing it, so it keeps animating whatever
        # slots the new scene hasn't revealed yet. Every other switch is an instant hard cut,
        # unchanged from before.
        #
        # Also excluded during a capture-backlog warm-up episode (Phase 2 of the CPU/backlog
        # root-cause fix, 2026-08-24): running two generations side by side (this switch's
        # thread join/spawn plus the outgoing thread's own retire-join, both GIL work) is
        # exactly the kind of extra contention the capture thread can least afford while it's
        # already behind — a warm-up episode's own SCENE-T lines showed a 151ms retire-join
        # stall the same night. A plain hard cut costs less right when it matters most; the
        # crossfade only affects how a switch LOOKS, never whether Auto Dim/Auto Scene work.
        handoff = (bool(self.SCENE_ENTRY.get(name)) and not instant and self._n_slots() > 1
                   and self._thread is not None and self._thread.is_alive()
                   and not self.audio_tempo.warmup_active)
        if handoff:
            self._retire_outgoing()   # only one outgoing generation alive at a time
            # Freeze the color/drift the OUTGOING scene was actually using, before the
            # lines below overwrite live_color/drift_amount for the incoming scene — see
            # the live_color/drift_amount properties.
            self._outgoing_live_color = self.live_color
            self._outgoing_drift_amount = self.drift_amount
            self._outgoing_thread = self._thread
            self._outgoing_gen = self._gen
            self._outgoing_stop = self._stop   # this generation's OWN Event, captured before
                                  # _start() below reassigns self._stop for the incoming scene —
                                  # see its declaration in __init__ and _retire_outgoing.
            self._thread = None       # handed off — _start()'s own _kill() below is a no-op
            self._handoff_gen = self._gen + 1   # the incoming gen _start() is about to create
        else:
            self._kill()
        self._reveal_claimed = set()
        self._reveal_claimed_at = {}
        self._strip_seg_outgoing = set()
        self._instant = instant   # hold/preview → scenes skip their entry roll-out
        # Leaving Strobe: drop the per-bulb rate cap so the incoming scene's first frame lands at
        # once. Strobe is the only scene that ends its every half-period with a FORCED full-fleet
        # write (_set_all_reliable, twice), so on the half where that write was the off-half every
        # bulb is sitting at near-black with a just-refreshed _last_t — and the incoming scene's
        # first frames are unforced, so the cap drops them and the stage stays black for the rest
        # of MIN_SEND_S plus however long it takes a surviving packet to get through. That is the
        # "sizable everything-off moment when the old scene comes back" from the 2026-09-07 report.
        # Only on the way OUT of strobe, so nothing else changes.
        if self.current == "strobe" and name != "strobe":
            self.real.clear_rate_cap()
        self.current = name
        # Off used to force pulse_enabled off (and persist that) here, on the theory that Beat
        # Light flashing on a dark stage makes no sense. Removed 2026-09 (user request): the ONLY
        # way to disable Beat Light is now the explicit toggle — picking Off no longer touches
        # pulse_enabled at all, so the operator's preference always sticks until they change it
        # themselves. This doesn't bring back flashing-on-a-dark-stage: PULSE_MUTE_SCENES (which
        # includes "off") already independently suppresses the actual flash at every real firing
        # site, regardless of pulse_enabled — so Beat Light simply stays silently armed while
        # parked on Off and resumes flashing the moment a non-muted scene is picked, with no
        # re-toggle needed. (This block used to also carry a same-session fix gating it on
        # whether this was a genuine transition into Off, to stop a redundant /scene/off from
        # re-disabling+re-saving Beat Light — moot now that the whole block is gone.)
        # for the diag/pulse_fallback logic it originally served.)
        # Strip transition softness: the abrupt all-at-once scenes ease their strips over ~0.5s
        # (the flush loop ramps toward the buffer); everything else snaps. Hold/preview also snaps
        # so the held-color preview lands instantly. Set before the scene branches so the very first
        # frames of the new scene fade in from what the strip was already showing.
        self._strip_slew_s = 0.0 if instant else (self.STRIP_SLEW_S if name in self.SLEW_SCENES else 0.0)
        # A sawtooth scene authors its own per-frame envelope, so the flush-loop slew would only
        # smear the flash and blunt the beat — snap instead (checkers is the only sawtooth scene in
        # SLEW_SCENES; split/disco are already 0).
        if name in self.SAWTOOTH_SCENES:
            self._strip_slew_s = 0.0
        # Every scene switch (hold/preview excepted) opens the ENTRY fade window: the flush loop
        # eases strips from what they physically show into the new scene, regardless of the scene's
        # steady-state slew above. This is what keeps Off→Checkers / Disco→Checkers (slew 0) and
        # scene→Off soft without smearing their steady state.
        # Strobe re-triggers every half-beat right out of the gate, so the 0.5s entry window above
        # would ease several of its earliest on/off toggles instead of snapping them — reads as a
        # "glitchy" strobe for about a second before it settles, worst at ultra speed where several
        # toggles land inside that window. Strobe wants the same instant, all-at-once cut as Off
        # (its steady-state slew is already 0 via SLEW_SCENES exclusion); just skip the entry fade too.
        # Off itself also skips the entry fade (2026-08-27 user request: Off should cut the strips
        # dark instantly, exactly like All, not spend STRIP_ENTRY_FADE_S/2s easing down to black).
        # Chase and Sparkle skip it too (2026-09 user request: both scenes' own twinkle/chase
        # machinery already eases things in on its own terms — this generic 2s window on top of
        # that just read as an unwanted slow "rollout" before the real animation kicked in).
        self._strip_entry_until = (0.0 if (instant or name in ("strobe", "off", "chase", "sparkle"))
                                    else time.monotonic() + self.STRIP_ENTRY_FADE_S)
        # Mirror/Subdivide ease in from a DIMMED version of the leftover color, not full black —
        # see STRIP_ENTRY_FROM_BLACK's comment for why a flat leftover color needed dimming down
        # in the first place (per-segment hue variance needs to show through immediately, not
        # resolve late). Full black read as "the strip briefly goes dark before the rollout
        # kicks in" (user report 2026-08-26) even though the ripple underneath was already
        # running fine — DIM_FRAC keeps just enough residual brightness that the ease-in never
        # reads as a blackout while still leaving plenty of headroom for the variance to pop.
        # (Not deleting the entry — _slew_toward snaps instead of easing when an ip has no entry
        # at all — only this entry's STARTING value changes; steady state is untouched.)
        # Root cause found 2026-08-26: this used to write the dimmed value straight into
        # _strip_wire — the flush loop's OWN "currently displayed" state — synchronously, with no
        # easing at all; the very next ~25ms flush tick streamed it to real hardware as an instant
        # snap ("phase 1" of the reported 3-phase glitch), before anything about this scene switch
        # had actually eased. _strip_dim_until/_strip_dim_target instead record a short-lived
        # target that _slew_toward eases wire toward over STRIP_DIM_EASE_S (quick, but not an
        # instant cut) before the normal, much longer STRIP_ENTRY_FADE_S rise-back-up takes over
        # exactly where the dim-ease left off.
        if name in self.STRIP_ENTRY_FROM_BLACK and not instant:
            DIM_FRAC = 0.15
            self._strip_dim_until = time.monotonic() + self.STRIP_DIM_EASE_S
            self._strip_dim_target = {
                ip: [(wr * DIM_FRAC, wg * DIM_FRAC, wb * DIM_FRAC) for (wr, wg, wb) in wire]
                for ip, wire in self._strip_wire.items()
            }
        else:
            self._strip_dim_until = 0.0
        # Spatial reveal gate (dissolve/bloom/converge) for the SCENE_ENTRY scenes. Always cleared
        # first so a mid-entry scene change can't leave a stale gate suppressing the new scene.
        self._entry_gate = None
        gate_kind = self.SCENE_ENTRY.get(name)
        # Does this scene's reveal gate (if any) also stagger strip segments, or leave them
        # always-live? See SCENE_ROLLOUT's "gate_strips" comment / _gateable_slots.
        self._gate_strips_flag = self.SCENE_ROLLOUT.get(name, {}).get("gate_strips", False)
        if gate_kind and not instant and self._n_slots() > 1:
            self._entry_gate = self._build_entry_gate(gate_kind)
        if handoff:
            # Root cause found 2026-08-26: OUTGOING_MAX_S (3.0s) could cut the outgoing thread
            # off BEFORE the entry gate's own "until" deadline on a strip-heavy rig — _n_slots()
            # counts every strip segment, so _cascade_plan's budget (up to CASCADE_BUDGET_MAX=6
            # beats) routinely computes a gate["until"] past 3 real seconds (6 beats is already
            # 3.6s+ at 100bpm, more at slower tempo). Once the outgoing thread hit that artificial
            # 3s cap and stopped, but the incoming scene's reveal gate hadn't finished yet, NEITHER
            # thread wrote the not-yet-revealed slots for the rest of the gate window — a real
            # dead zone, not just a brief flicker. Comet strips land at the far end of bloom/
            # converge reveal order by construction (_strip_coords places segments marching
            # outward, i.e. away from center), so they were the slots most likely to fall in that
            # gap — explaining both "Sparkle's strips never light" and "Mirror still goes dark
            # before rollout" as the SAME bug. gate["until"] is already bounded by
            # CASCADE_BUDGET_MAX in beats, so no separate wall-clock cap is needed here.
            self._outgoing_deadline = self._entry_gate["until"]
        # phase_origin is intentionally left untouched here — it's the tap-tempo beat
        # clock, not a property of the scene. Resetting it on every switch used to
        # decouple the show from the tapped groove each time you changed scenes.
        self._color_dirty = False   # don't let a pending flow-in leak into the new scene
        self._active_indices = []   # cleared until a location thread publishes its zone
        r, g, b = self.staged_color

        # Restore per-scene drift
        saved_drift = self.scene_drifts.get(name, 0.5)
        self.drift_amount = saved_drift
        self.live_color = self.staged_color
        # ...and drop the mid-scene color-reapply ease along with it (2026-09-07). The reset
        # above already put live_color back on the chosen swatch, but _live_color_eased would
        # keep interpolating from _prev_live — the DRIFTED color captured at the last /color
        # POST — for up to COLOR_REAPPLY_FADE_S, so the incoming scene still opened on the
        # drifted hue and only slid to the chosen one afterwards ("the new scene is based on
        # the drifted color instead of the chosen one"). That ease exists to melt a swatch
        # press into a scene that is already running; across a scene change there is nothing
        # to melt from, so it should be a straight passthrough from the very first frame.
        # Note the outgoing scene is unaffected: a soft handoff froze its own color into
        # _outgoing_live_color further up, before any of this ran.
        self._prev_live = None
        self._color_changed_at = None
        if saved_drift > 0:
            self._restart_drift()
        else:
            self._stop_drift()

        # ── Static scenes ──────────────────────────────────────────────────
        if name == "off":
            # Every scene name MUST have a branch here. The old "blackout" alias had none, so
            # set_scene("blackout") set self.current, nothing repainted, and the stage froze on
            # the previous scene's last frame (colorful, not dark) instead of going dark. The
            # alias is gone now — one name per scene — but the hazard is structural, so a name
            # added above without a branch here fails the same silent way.
            self._set_all_reliable(0, 0, 0, on=False)
        elif name == "all":
            self._set_all_reliable(r, g, b)
            def _all_thread():
                while not self._tls.stop.is_set() and self._is_current():
                    self._repaint_or_sweep(list(range(self._n())),
                                           lambda: self._set_all(*self.live_color),
                                           step_mult=0.125)
                    # Poll every source frame (target_fps), same cadence Rainbow/Ocean/etc use for
                    # their smooth color updates — not the beat grid. Beat-quantized waiting (even
                    # at 1/8 beat) still added up to tens/hundreds of ms of dead latency before a
                    # pending color change (_color_dirty) was even noticed, which swamped the wash
                    # speedup below. Frame-rate polling picks it up within ~1 frame (~25-40ms).
                    self._tls.stop.wait(self._frame_wait_dt())
            self._start(_all_thread)
        elif name == "front":
            def _front_thread():
                self._stop_drift()   # cascade owns the zone; drift would snap it all on at once
                front = self._live(self._front()) or self._live(self._back()) or self._front()
                self._active_indices = front
                r2, g2, b2 = self.staged_color
                # Entry pace is fixed at Slow (not read from scene_speeds) — see
                # _rollout_step_beats's comment; the speed slider no longer affects this scene's
                # one-shot entry, only kept around as a (now inert) UI control.
                spd = 0
                # front/back rows come back in back->front order (_rows_for); "front_to_back"
                # (SCENE_ROLLOUT) means reveal the front-most row first, so reverse it. Fixed,
                # not random.choice([1, -1]) — front always rolls the same way now.
                if not self._location_entry(front[::-1], r2, g2, b2,
                                            self.SPEED_LOCATION[spd], reverse_segments=True):
                    return
                if self.drift_amount > 0:
                    self._restart_drift()
                while not self._tls.stop.is_set() and self._is_current():
                    self._next_beat_wait(self.tap.beat_seconds)
                    if self._tls.stop.is_set():
                        return
                    self._repaint_or_sweep(front, lambda: self._set_indices(front, *self.live_color))
            self._start(_front_thread)
        elif name == "back":
            def _back_thread():
                self._stop_drift()   # cascade owns the zone; drift would snap it all on at once
                back = self._live(self._back()) or self._live(self._front()) or self._back() or self._front()
                self._active_indices = back
                r2, g2, b2 = self.staged_color
                # Entry pace fixed at Slow — see the matching comment in "front" above.
                spd = 0
                # back's natural order is already back->front (_rows_for) — exactly
                # SCENE_ROLLOUT's "back_to_front" direction, so no reversal needed. Fixed, not
                # random.choice([1, -1]) — back always rolls the same way now.
                if not self._location_entry(back, r2, g2, b2,
                                            self.SPEED_LOCATION[spd]):
                    return
                if self.drift_amount > 0:
                    self._restart_drift()
                while not self._tls.stop.is_set() and self._is_current():
                    self._next_beat_wait(self.tap.beat_seconds)
                    if self._tls.stop.is_set():
                        return
                    self._repaint_or_sweep(back, lambda: self._set_indices(back, *self.live_color))
            self._start(_back_thread)
        elif name == "left":
            def _left_thread():
                self._stop_drift()   # cascade owns the zone; drift would snap it all on at once
                left = self._left()
                self._active_indices = left
                r2, g2, b2 = self.staged_color
                # Entry pace fixed at Slow — see the matching comment in "front" above.
                spd = 0
                if not self._location_entry(list(left), r2, g2, b2, self.SPEED_LOCATION[spd]):
                    return
                if self.drift_amount > 0:
                    self._restart_drift()
                while not self._tls.stop.is_set() and self._is_current():
                    self._next_beat_wait(self.tap.beat_seconds)
                    if self._tls.stop.is_set():
                        return
                    self._repaint_or_sweep(left, lambda: self._set_indices(left, *self.live_color))
            self._start(_left_thread)
        elif name == "right":
            def _right_thread():
                self._stop_drift()   # cascade owns the zone; drift would snap it all on at once
                right = self._right()
                self._active_indices = right
                r2, g2, b2 = self.staged_color
                # Entry pace fixed at Slow — see the matching comment in "front" above.
                spd = 0
                if not self._location_entry(right[::-1], r2, g2, b2, self.SPEED_LOCATION[spd],
                                            reverse_segments=True):
                    return
                if self.drift_amount > 0:
                    self._restart_drift()
                while not self._tls.stop.is_set() and self._is_current():
                    self._next_beat_wait(self.tap.beat_seconds)
                    if self._tls.stop.is_set():
                        return
                    self._repaint_or_sweep(right, lambda: self._set_indices(right, *self.live_color))
            self._start(_right_thread)
        elif name == "center":
            def _center_thread():
                self._stop_drift()   # cascade owns the zone; drift would snap it all on at once
                r2, g2, b2 = self.staged_color
                center = self._center()
                self._active_indices = center
                # Cascade center on from both sides in; the off-zone holds prior, then fades to rest.
                # Entry pace fixed at Slow — see the matching comment in "front" above.
                spd = 0
                # Build outside-in traversal: interleave left and right edges toward center
                lo, hi = 0, len(center) - 1
                outside_in = []
                while lo <= hi:
                    outside_in.append(center[lo])
                    if lo != hi:
                        outside_in.append(center[hi])
                    lo += 1; hi -= 1
                if not self._location_entry(outside_in, r2, g2, b2, self.SPEED_LOCATION[spd] * 2):
                    return
                if self.drift_amount > 0:
                    self._restart_drift()
                while not self._tls.stop.is_set() and self._is_current():
                    self._next_beat_wait(self.tap.beat_seconds)
                    if self._tls.stop.is_set():
                        return
                    self._repaint_or_sweep(center, lambda: self._set_indices(center, *self.live_color))
            self._start(_center_thread)
        elif name == "centerfront":
            def _mid_thread():
                self._stop_drift()   # cascade owns the zone; drift would snap it all on at once
                mid = self._mid()
                self._active_indices = mid
                r2, g2, b2 = self.staged_color
                # Entry pace fixed at Slow — see the matching comment in "front" above.
                spd = 0
                lo, hi = 0, len(mid) - 1
                outside_in = []
                while lo <= hi:
                    outside_in.append(mid[lo])
                    if lo != hi:
                        outside_in.append(mid[hi])
                    lo += 1; hi -= 1
                if not self._location_entry(outside_in, r2, g2, b2, self.SPEED_LOCATION[spd] * 2):
                    return
                if self.drift_amount > 0:
                    self._restart_drift()
                while not self._tls.stop.is_set() and self._is_current():
                    self._next_beat_wait(self.tap.beat_seconds)
                    if self._tls.stop.is_set():
                        return
                    self._repaint_or_sweep(mid, lambda: self._set_indices(mid, *self.live_color))
            self._start(_mid_thread)
        elif name == "everywhereallatonce":
            EVERYWHERE_FLASH_S = 0.2   # each switch snaps to a full-bright highlight, then eases to the live color
            def _everywhere_thread():
                if self._back():
                    CYCLE = ['left', 'right', 'front', 'back', 'center',
                             'right', 'left', 'back', 'front', 'center']
                else:
                    # Single row: front and back are the same lights — skip back.
                    CYCLE = ['left', 'right', 'front', 'center',
                             'right', 'left', 'front', 'center']

                def _dim_of(rgb):
                    # Same rest-floor scale as _rest_dim_rgb, but applied to a GIVEN color instead
                    # of the current (possibly since-drifted) live_color — used to dim a side down
                    # to the floor while freezing the hue it actually held while lit.
                    win = 1.0 - self.LOCATION_REST_MIN
                    level = self.LOCATION_REST_MIN + win * self.bri_min_bulb
                    r, g, b = rgb
                    return int(r * level), int(g * level), int(b * level)

                def get_indices(loc):
                    if loc == 'front':
                        return self._live(self._front()) or self._live(self._back()) or self._front()
                    if loc == 'back':
                        return self._live(self._back()) or self._live(self._front()) or self._front()
                    if loc == 'left':
                        return self._live(self._left()) or self._live(self._right()) or self._left()
                    if loc == 'right':
                        return self._live(self._right()) or self._live(self._left()) or self._right()
                    if loc == 'center':
                        return self._live(self._center()) or self._center()
                    return self._mid()

                seq_idx = 0
                cur_loc = CYCLE[seq_idx % len(CYCLE)]
                seq_idx += 1
                cur_set = set(get_indices(cur_loc))
                rv, gv, bv = self.live_color
                dr, dg, db = self._rest_dim_rgb(1.0)   # dark side sits at a dim floor, not truly off
                fr, fg, fb = self._highlight_color(rv, gv, bv)[:3]   # flash peak for the switch-on moment
                switch_t0 = time.time()
                # Double-write on/off so a dropped UDP packet can't leave a bulb
                # stuck in the wrong zone (cf. all/strobe via _set_all_reliable).
                for _ in range(2):
                    for i in cur_set:
                        self._set_cell(i, fr, fg, fb, force=True)
                    for i in range(self._n()):
                        if i not in cur_set:
                            self._set_cell(i, dr, dg, db, bool(dr or dg or db), force=True)

                # Phase-locked to the shared beat grid via _beat_index (same idiom Checkers/Disco
                # use) instead of a fresh wall-clock deadline computed each cycle — a live tempo
                # change now takes effect immediately (not just at the next switch), and switches
                # stay in sync with other on-beat scenes/taps instead of drifting from whenever
                # this scene happened to start.
                spd = self.scene_speeds.get('everywhereallatonce', 2)
                last_tick = self._beat_index(max(0.05, self.tap.beat_seconds * self.SPEED_EVERYWHERE[spd]))
                while not self._tls.stop.is_set() and self._is_current():
                    spd = self.scene_speeds.get('everywhereallatonce', 2)
                    interval = max(0.05, self.tap.beat_seconds * self.SPEED_EVERYWHERE[spd])
                    tick = self._beat_index(interval)

                    # Hold current location at the color captured when it flashed on (rv, gv, bv,
                    # set at the switch below) — locked for the whole hold, NOT re-sampled from
                    # live_color each frame, so a side reads as one deliberate color chosen at its
                    # flash instead of continuously drifting like Rainbow. The first
                    # EVERYWHERE_FLASH_S after a switch eases from the highlight flash down to
                    # that locked color (smoothstep) instead of snapping straight to it.
                    since = time.time() - switch_t0
                    if since < EVERYWHERE_FLASH_S:
                        e = since / EVERYWHERE_FLASH_S
                        e = e * e * (3 - 2 * e)
                        pr = int(fr + (rv - fr) * e)
                        pg = int(fg + (gv - fg) * e)
                        pb = int(fb + (bv - fb) * e)
                    else:
                        pr, pg, pb = rv, gv, bv
                    for i in cur_set:
                        self._set_cell(i, pr, pg, pb)

                    if tick == last_tick:
                        self._tls.stop.wait(self._frame_wait_dt())
                        continue
                    last_tick = tick

                    # Switch: advance to next step in cycle
                    cur_loc = CYCLE[seq_idx % len(CYCLE)]
                    seq_idx += 1
                    next_set = set(get_indices(cur_loc))
                    off_set = cur_set - next_set
                    # The outgoing side dims down to the floor at the SAME hue it just held (not a
                    # fresh live_color sample) — only the newly-lit side actually gets recolored.
                    dr, dg, db = _dim_of((rv, gv, bv))
                    rv, gv, bv = self.live_color
                    fr, fg, fb = self._highlight_color(rv, gv, bv)[:3]
                    switch_t0 = time.time()
                    # Double-write the on/off frame so a dropped packet can't strand a
                    # bulb in the old zone (cf. all/strobe via _set_all_reliable).
                    for _ in range(2):
                        for i in next_set:
                            self._set_cell(i, fr, fg, fb, force=True)
                        for i in off_set:
                            self._set_cell(i, dr, dg, db, bool(dr or dg or db), force=True)

                    cur_set = next_set
            self._start(_everywhere_thread)

        # ── Animated scenes ────────────────────────────────────────────────
        elif name == "split":
            self._start(lambda: self._split_loop(r, g, b))
        elif name == "rainbow":
            self._start(lambda: self._rainbow_loop(r, g, b))
        elif name == "checkers":
            self._start(lambda: self._checkers_loop(r, g, b))
        elif name == "ocean":
            def _ocean_thread():
                front = self._front()
                back  = self._back() or self._front()
                HUE_SPREAD = 0.10   # base per-column hue spread; wave height adds a small extra shift
                DIM_BASE   = 0.30   # minimum brightness fraction — sits on the 30% floor (scales with the min thumb)
                MAX_V      = 1.0    # ceiling — full brightness (the max fader caps it if you want less)
                swing = MAX_V - DIM_BASE

                strip_slots = {s for dev in self._strip_indices for s in self._dev_slot_list(dev)}
                # Strip brightness (only) gets a short EMA — the wave itself is smooth in time, but
                # the ocean thread's ~24fps writes land against the strip flush loop's independent
                # 40Hz sample, and the strip's much wider dynamic range (5%..100%, vs bulbs' 30%..100%
                # band) makes any producer/consumer beat between those two rates read as an abrupt
                # brightness jump — "glitchy like a strobe" on the wide-swing strip trace, not seen on
                # bulbs. Settles to the target in ~STRIP_BRI_TAU seconds; hue/color is untouched.
                STRIP_BRI_TAU = 0.18
                # Bulbs get the same treatment now, with a shorter tau (2026-09-07). They were
                # left raw originally because the producer/consumer beat that motivated the strip
                # EMA doesn't apply to them — but "sudden and glitchy" is also just what a raw
                # multi-sine sum looks like when Speed drives it fast, and a bulb's own 20Hz send
                # cap decimates that into visible steps. Kept well under the strip's tau so the
                # wave still arrives on the bulbs promptly; this rounds the corners off the peaks
                # rather than slowing the swell down.
                BULB_BRI_TAU = 0.09
                _v_ema = {}

                # Ocean-only strip floor: the shared STRIP_REF_MIN (1%, see _bri_apply) is every
                # other strip scene's trough too, so raising it globally would brighten Chase/
                # Sparkle/Fireworks' dark ends as a side effect. Instead the wave's OWN authored
                # low end is lifted before it ever reaches _bri_apply's window — troughs on a
                # strip now bottom out around 30% instead of 1%, same as the bulb DIM_BASE floor,
                # nothing else about the strip brightness pipeline changes (2026-07-16 request).
                OCEAN_STRIP_MIN = 0.30

                def _slot_v(slot, hh, dt=0.0):
                    """Brightness fraction fed to the hsv value for one slot at wave height hh.
                    Bulbs ride the 30% floor band (DIM_BASE..MAX_V, unchanged); STRIP slots author
                    OCEAN_STRIP_MIN..1 (gentle gamma) so their troughs breathe down to ~30% instead
                    of true black — the wave still rolls through them at the same phase (extent),
                    only the per-type floor differs."""
                    w = 0.5 + 0.5 * hh
                    if slot in strip_slots:
                        target = OCEAN_STRIP_MIN + (1.0 - OCEAN_STRIP_MIN) * (w ** 1.4)
                        tau = STRIP_BRI_TAU
                    else:
                        target = DIM_BASE + swing * w
                        tau = BULB_BRI_TAU
                    prev = _v_ema.get(slot, target)
                    alpha = min(1.0, (dt / tau) * 3.0) if dt > 0 else 1.0
                    v = prev + (target - prev) * alpha
                    _v_ema[slot] = v
                    return v

                # How much of the CHOP (the two faster components in _wave) survives, per Speed
                # button. Added 2026-09-07: "Ocean's brightness dynamics feel sudden and glitchy,
                # especially at higher speeds like fast and ultra." The whole wave field is
                # advanced by dt/beat_s, so Speed scales every component's TEMPORAL frequency
                # together — at Ultra (SPEED_BEATS 1.0) the 1.05-cycle component alone swings a
                # slot through the full 30%->100% band about 2-3 times a second, and summing three
                # sines makes those peaks steeper than any one sine's. That is genuinely sudden
                # rather than a rendering artifact: bulbs are capped at 20 packets/sec each
                # (GoveeDriver.MIN_SEND_S), so lowering the frame rate would only decimate the
                # same fast wave further, not calm it. Rolling the chop off instead keeps Ultra a
                # fast SWELL — the fundamental still travels at full speed, it just stops carrying
                # sharp ripple on top.
                WAVE_CHOP = [1.0, 1.0, 0.55, 0.30]   # slow, med, fast, ultra

                def _wave(x, t, chop=1.0):
                    # Three traveling components at different wavelength/speed/amplitude, summed —
                    # reads as real chop riding a slow swell instead of one metronomic sine pulse.
                    # Coefficients are all multiples of 0.05 so t can wrap every 20.0 with zero
                    # phase discontinuity. At chop 1.0 the amplitudes sum to 1.0, so the result is
                    # in [-1, 1] and the full 30%->100% band is used, exactly as before.
                    #
                    # `chop` scales the two faster components WITHOUT renormalizing, and that is
                    # deliberate. Renormalizing (the first attempt at this) restored the fundamental
                    # to full swing, which put the peak slope straight back where it started —
                    # measured 4.23 -> 3.96 per wave-unit, a 6% improvement for a completely
                    # rebuilt waveform. Letting the total amplitude fall is what actually calms the
                    # dynamics: the sum stays centred on 0, so the brightness band compresses
                    # symmetrically about its midpoint rather than skewing dark or bright, and the
                    # swell keeps travelling at full Speed — it just stops slamming the whole
                    # 30%->100% range 2-3 times a second.
                    h  = 0.55 * math.sin(2 * math.pi * (1.0 * x - 0.60 * t))
                    h += 0.30 * chop * math.sin(2 * math.pi * (1.8 * x - 1.05 * t) + 1.7)
                    h += 0.15 * chop * math.sin(2 * math.pi * (3.1 * x - 0.35 * t) + 4.1)
                    return h

                # Strip segments are ordinary render slots with real (x, y) coords, so they flow
                # through the same wave field as bulbs — no separate strip render path. Razer
                # streaming made per-segment repaint free (the old 4-block hack is gone).
                if self._multi_row():
                    # A rolling wave along the depth axis: each row samples _wave at its own depth
                    # position, so a crest visibly travels from the back row to the front (and a strip
                    # mounted along that axis continues the same wavefront through its segments).
                    def _depth_frame_slots(rv, gv, bv, t, spread, dt=0.0, chop=1.0):
                        h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
                        sr = self._rows_slots()
                        out = {}
                        for ri, row in enumerate(sr):
                            x = ri / max(len(sr) - 1, 1)
                            n_r = max(len(row) - 1, 1)
                            hh = _wave(x, t, chop)
                            for ci, slot in enumerate(row):
                                hue = (h + (ci / n_r - 0.5) * spread + hh * HUE_SPREAD * 0.5) % 1.0
                                r2, g2, b2 = colorsys.hsv_to_rgb(hue, s, v * _slot_v(slot, hh, dt))
                                out[slot] = (int(r2 * 255), int(g2 * 255), int(b2 * 255))
                        return out

                    # Entry: the generic converge reveal gate ("from the sides in", SCENE_ENTRY)
                    # replaces the old rows-outside-in tier cascade — the loop below paints every
                    # slot every frame and the gate holds each one until the reveal reaches it.
                    wave_t = 0.0
                    prev_t = time.time()
                    while not self._tls.stop.is_set() and self._is_current():
                        now = time.time()
                        dt = now - prev_t
                        speed = self.scene_speeds.get('ocean', 1)
                        beat_s = self.tap.beat_seconds * self.SPEED_BEATS[speed]
                        wave_t = (wave_t + dt / beat_s) % 20.0
                        prev_t = now
                        rv, gv, bv = self._live_color_eased()
                        spread = 0.05 + self.drift_amount * 0.15
                        for slot, rgb in _depth_frame_slots(rv, gv, bv, wave_t, spread, dt,
                                                            WAVE_CHOP[speed]).items():
                            self._set_slot(slot, *rgb)
                        self._tls.stop.wait(self._frame_wait_dt())
                    return

                # 1–2 rows: back and front sample the same wave field at two fixed depth positions,
                # so they still "trade" brightness as the wave passes through, but with the organic
                # multi-component shape above instead of a fixed quarter-cycle sine offset.
                X_BACK, X_FRONT = 0.15, 0.85

                def _row_colors(row, x_row, t, spread, rv, gv, bv, dt=0.0, chop=1.0):
                    h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
                    n_r = max(len(row) - 1, 1)
                    out = {}
                    for si, slot in enumerate(row):
                        # Small per-slot spatial jitter breaks up synchronized pulsing
                        stagger = (si / n_r - 0.5) * 0.08
                        hh = _wave(x_row + stagger, t, chop)
                        hue = (h + (si / n_r - 0.5) * spread + hh * HUE_SPREAD * 0.5) % 1.0
                        r2, g2, b2 = colorsys.hsv_to_rgb(hue, s, v * _slot_v(slot, hh, dt))
                        out[slot] = (int(r2 * 255), int(g2 * 255), int(b2 * 255))
                    return out

                sr = self._rows_slots()
                front_slots = sr[-1] if sr else []
                # A genuine second row exists only when len(sr) >= 2 — a 1-row rig must NOT fall
                # back to re-using front_slots here: that used to sample the SAME slots twice per
                # tick (once at X_FRONT, once at X_BACK), each write clobbering the other's target
                # for that segment's per-slot EMA (_slot_v) — two out-of-phase wave samples racing
                # on the same LEDs read as fast, non-monotonic flicker instead of one coherent wave
                # (confirmed live via tcpdump: single-row strip segment brightness swinging up/down
                # by 50-160/255 counts between consecutive frames). None (not a slot-list fallback)
                # lets the loop below skip the back pass entirely for a 1-row rig.
                back_slots = sr[0] if len(sr) >= 2 else None

                # Entry: the generic converge reveal gate handles the both-ends-inward roll-out
                # (same look as the old tier cascade here, now shared via SCENE_ENTRY).
                wave_t = 0.0
                prev_t = time.time()
                while not self._tls.stop.is_set() and self._is_current():
                    now = time.time()
                    dt = now - prev_t
                    speed = self.scene_speeds.get('ocean', 1)
                    beat_s = self.tap.beat_seconds * self.SPEED_BEATS[speed]
                    wave_t = (wave_t + dt / beat_s) % 20.0
                    prev_t = now

                    rv, gv, bv = self._live_color_eased()
                    spread = 0.05 + self.drift_amount * 0.15
                    chop = WAVE_CHOP[speed]
                    for slot, rgb in _row_colors(front_slots, X_FRONT, wave_t, spread, rv, gv, bv, dt, chop).items():
                        self._set_slot(slot, *rgb)
                    if back_slots is not None:
                        for slot, rgb in _row_colors(back_slots, X_BACK, wave_t, spread, rv, gv, bv, dt, chop).items():
                            self._set_slot(slot, *rgb)
                    self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider); driver has its own hardcoded rate cap
            self._start(_ocean_thread)
        elif name == "pulse":
            self._start(lambda: self._pulse_loop(r, g, b))
        elif name == "chase":
            self._start(lambda: self._chase_loop(r, g, b))
        elif name == "fireworks":
            self._start(lambda: self._fireworks_loop(r, g, b))
        elif name == "sparkle":
            self._start(lambda: self._sparkle_loop(r, g, b))
        elif name == "aurora":
            self._start(lambda: self._aurora_loop(r, g, b))
        elif name == "mirror":
            self._start(lambda: self._mirror_loop(r, g, b))
        elif name == "subdivide":
            self._start(lambda: self._subdivide_loop(r, g, b))
        elif name == "heartbeat":
            self._start(lambda: self._heartbeat_loop(r, g, b))
        elif name == "shift":
            self._start(lambda: self._shift_loop(r, g, b))
        elif name == "disco":
            self._start(lambda: self._disco_loop(r, g, b))
        elif name == "strobe":
            self._start(self._strobe_loop)

    def request_scene(self, name, instant=False, visual_instant=None, reason="?"):
        # ANY manual pick (not just Pulse/Off) buys a grace window against Auto Dim — holding
        # off both its own undim (see the Pulse/Off case in _exit_pulse_fallback) AND, via the
        # same timestamp, its ENTRY into Pulse in the first place (see _beat_pulse_loop's
        # entry condition). Without this, picking any other scene during a quiet room could get
        # yanked straight back to Pulse the moment quiet_since finished its ordinary debounce —
        # the operator just acted, and that is exactly as strong a signal as picking Pulse/Off
        # itself. Only a genuine manual pick counts (reason == "user"), not the dim machinery's
        # own internal request_scene("pulse", ...).
        if reason == "user":
            self._manual_park_at = time.time()
        # `instant` controls ONLY whether this bypasses the beat-quantized switch-timer queue
        # below. `visual_instant` controls whether the landed scene snaps with no roll-out
        # (STRIP_ENTRY_FADE_S/PULSE_ENTRY_FADE_S/_crossfade_in/reveal gates all key off it inside
        # _set_scene_locked). They default to the same value so ordinary callers (hold/preview)
        # are unaffected, but Auto Dim's dim-enter/dim-exit calls need the queue bypass WITHOUT
        # forcing the visual snap — see _enter_pulse_fallback/_exit_pulse_fallback.
        if visual_instant is None:
            visual_instant = instant
        if instant or not self.beat_sync:
            self.set_scene(name, instant=visual_instant, reason=reason)
            return
        if self._switch_timer:
            self._switch_timer.cancel()
        self.pending_scene = name
        self.pending_reason = reason
        measure_s = self.tap.beat_seconds * 4
        elapsed = time.time() - self.phase_origin
        wait = measure_s - (elapsed % measure_s)
        self._switch_timer = threading.Timer(wait, self._apply_pending)
        self._switch_timer.daemon = True
        self._switch_timer.start()

    def _apply_pending(self):
        if self.pending_scene:
            self.set_scene(self.pending_scene, reason=getattr(self, "pending_reason", "?"))
            self.pending_scene = None

    # ── Auto mode (server-side shared cycler) ──────────────────────────────
    def set_auto(self, on):
        on = bool(on)
        if on and not self.auto_on:
            # Snap the change targets to "the next beat grid position + a full interval"
            # so the first auto change is a full interval away, landing on a beat.
            bi = self._beat_index(self.tap.beat_seconds)
            self._auto_window_next_beat = bi + self.AUTO_WINDOW_BEATS
            self._auto_window_conf_sum = 0.0
            self._auto_window_conf_n = 0
            self._auto_first_decision = True
            self._auto_scene_history = []
            self._auto_color_history = []
            self._auto_current_group = None
        self.auto_on = on

    def note_user_activity(self):
        """Reset the auto-cycler's idle countdown whenever the user does something,
        so an auto change never lands a beat after a manual tweak. Auto effectively
        pauses while the user is active and resumes a full interval after they stop.
        A manual scene pick is this same "reset the window" case (see the auto-scene state
        machine's Manual Scene Override) — it does NOT touch the accumulated confidence's
        meaning, just starts a fresh window from now, so _auto_first_decision is untouched.
        No-op when auto is off (targets get snapped fresh in set_auto on enable)."""
        if not self.auto_on:
            return
        bi = self._beat_index(self.tap.beat_seconds)
        self._auto_window_next_beat = bi + self.AUTO_WINDOW_BEATS
        self._auto_window_conf_sum = 0.0
        self._auto_window_conf_n = 0

    def note_tap_tempo_tap(self):
        """Called on EVERY /tap. Reschedules the "operator has stopped tapping" timer, pushing
        it back on each new tap — so it only ever fires AUTO_TAP_SETTLE_S after the operator's
        actual final tap, once the tempo grid has had a moment to steady rather than on their
        first, roughest guess. That firing is what used to happen synchronously on the first tap
        of a fresh sequence; see note_tap_tempo_start for what it does once it fires."""
        if self._tap_settle_timer:
            self._tap_settle_timer.cancel()
        t = threading.Timer(self.AUTO_TAP_SETTLE_S, self.note_tap_tempo_start)
        t.daemon = True
        self._tap_settle_timer = t
        t.start()

    def note_tap_tempo_start(self):
        """Fires AUTO_TAP_SETTLE_S after the operator's last tap (see note_tap_tempo_tap) — a
        strong operator signal that a real song is under way, now that the grid has steadied
        rather than on their very first, unreliable tap. Seeds the 16-bar confidence window at
        0.50 (the same benefit-of-the-doubt TapTempo itself gives a brand new tap window) instead
        of 0, and starts counting the window from THIS moment, per the auto-scene state
        machine's Tap Tempo Override. Sets _auto_first_decision False (this is normal mid-song
        operation, not a song start) — the CRAZY-outright branch is reserved for a real
        SONG_START. No-op when auto is off; the window is meaningless without Auto Scene
        running."""
        self._tap_settle_timer = None
        if not self.auto_on:
            return
        bi = self._beat_index(max(0.05, self.tap.beat_seconds))
        self._auto_window_next_beat = bi + self.AUTO_WINDOW_BEATS
        self._auto_window_conf_sum = 0.5
        self._auto_window_conf_n = 1
        self._auto_first_decision = False

    def _auto_pick_color(self):
        idx, tries = 0, 0
        while True:
            idx = random.randrange(len(self.AUTO_COLORS))
            tries += 1
            if idx not in self._auto_color_history or tries >= 20:
                break
        self._auto_color_history.append(idx)
        if len(self._auto_color_history) > 3:
            self._auto_color_history.pop(0)
        r, g, b = self.AUTO_COLORS[idx]
        self._update_staged_color(r, g, b)
        self._apply_drift_to_scene(from_color_change=True)

    def _auto_choose_group(self):
        """Which scene GROUP the just-finished 16-bar window earns, per the auto-scene state
        machine spec: a low average confidence (PLL mostly unlocked) means CHILL, a middling
        one means SOLID, and a confidently-tracked window means CRAZY on the very first
        decision after a song start — but only a coin flip between SOLID and CRAZY on every
        decision after that, so a confident song doesn't get stuck rotating CRAZY forever."""
        n = self._auto_window_conf_n
        avg = (self._auto_window_conf_sum / n) if n else 0.0
        if avg < self.AUTO_CONF_CHILL_MAX:
            return "CHILL"
        if avg < self.AUTO_CONF_SOLID_MAX:
            return "SOLID"
        if self._auto_first_decision:
            return "CRAZY"
        return random.choice(("SOLID", "CRAZY"))

    def _auto_state_readout(self):
        """Compact snapshot of the 16-bar state machine for the UI's readout under Auto Tap's
        confidence %: the group the last window decision landed on (None before Auto Scene has
        ever decided), how far into the current window we are (1-indexed bar / total bars), and
        the running average confidence so far this window — the same average _auto_choose_group
        will judge against AUTO_CONF_CHILL_MAX/AUTO_CONF_SOLID_MAX at the next boundary.

        SILENCE pre-empts the normal readout while the room is silent: _auto_loop keeps rolling
        the window's beat targets forward the whole time it's silent, so the group/average below
        would otherwise just be a frozen leftover from the instant silence began, not a live
        number. Keyed on _auto_silent_active rather than _pulse_fallback_active so this still
        works with Auto Dim switched off — reported live 2026-08-25: with Auto Dim off, this kept
        showing a stale "CHILL n/16" through a genuinely quiet room instead of SILENCE. There is
        deliberately no separate "NEW SONG" state here — coming back from any length of silence
        forces the group to SOLID (see _exit_pulse_fallback and _beat_pulse_loop) exactly like a
        real SOLID decision would, and behaves identically from here on (same scene pool, same
        _auto_first_decision-gated CRAZY-outright rule in _auto_choose_group); the only thing a
        resume does differently is already done by the time this reads _auto_current_group, so
        there's nothing distinct left to show the operator."""
        total_bars = self.AUTO_WINDOW_BEATS // 4
        if self._auto_silent_active:
            return {
                "auto_group": "SILENCE",
                "auto_window_bar": 0,
                "auto_window_bars": total_bars,
                "auto_window_conf": 0.0,
            }
        bi = self._beat_index(max(0.05, self.tap.beat_seconds))
        start = self._auto_window_next_beat - self.AUTO_WINDOW_BEATS
        bar = min(total_bars, max(0, int((bi - start) // 4)) + 1)
        n = self._auto_window_conf_n
        avg = (self._auto_window_conf_sum / n) if n else 0.0
        group = self._auto_current_group
        if group is None:
            # No real decision has landed yet this window (fresh boot / toggle-on / SONG_START).
            # Preview which tier the average is currently sitting in rather than showing nothing —
            # but CRAZY is a random bonus _auto_choose_group only grants at the actual boundary
            # (first-decision-outright, or a coin flip after that), so a live preview would flicker
            # between SOLID and CRAZY every poll if it called that logic early. Collapse the top
            # tier to SOLID here — CRAZY only ever appears once really earned at the boundary.
            group = "CHILL" if avg < self.AUTO_CONF_CHILL_MAX else "SOLID"
        return {
            "auto_group": group,
            "auto_window_bar": bar,
            "auto_window_bars": total_bars,
            "auto_window_conf": round(avg, 3),
        }

    def _favorite_pool(self, group):
        """SCENE_GROUPS[group] filtered down to favorited scenes. The `or` fallback is a
        defensive backstop only — _set_favorite refuses to empty a category — but random.
        randrange(0) would crash outright if that invariant were ever violated some other way."""
        return [s for s in self.SCENE_GROUPS[group] if s in self.favorite_scenes] or self.SCENE_GROUPS[group]

    def set_favorite(self, scene, favorite):
        """Toggle a scene's Auto Scene eligibility. Un-favoriting the last favorited scene in its
        chill/solid/crazy category is refused — Auto Scene must always have at least one pick per
        category — everything else (manual selection via /scene/<name>) is unaffected either way."""
        group = next((g for g, names in self.SCENE_GROUPS.items() if scene in names), None)
        if group is None:
            return False, "unknown scene"
        if not favorite:
            remaining = [s for s in self.SCENE_GROUPS[group]
                         if s in self.favorite_scenes and s != scene]
            if not remaining:
                return False, "at least one favorite per category is required"
        if favorite:
            self.favorite_scenes.add(scene)
        else:
            self.favorite_scenes.discard(scene)
        mutate_settings(lambda data: data.__setitem__("favorite_scenes", sorted(self.favorite_scenes)))
        return True, None

    def _auto_pick_scene(self, group):
        pool = self._favorite_pool(group)
        name, tries = self.current, 0
        while True:
            name = pool[random.randrange(len(pool))]
            tries += 1
            if name not in self._auto_scene_history or tries >= 20:
                break
        self._auto_scene_history.append(name)
        if len(self._auto_scene_history) > 3:
            self._auto_scene_history.pop(0)
        self.request_scene(name, reason="auto")

    def _auto_loop(self):
        """Single server-side auto-cycler. Runs for the engine's whole life; gated on
        self.auto_on so it's the ONE place auto changes originate (no per-browser timers).
        Triggers are beat-INDEX thresholds (see _beat_index) rather than elapsed wall
        time, so a change always lands exactly on a beat, in sync with tap tempo and
        beat-locked scenes — not just "roughly every N beats" within a poll window.
        A transient exception must never kill it (would silently freeze auto), so the
        body is guarded and the loop keeps ticking."""
        while True:
            try:
                if self.auto_on:
                    bi = self._beat_index(max(0.05, self.tap.beat_seconds))
                    # Auto Dim has parked the stage on 'pulse' because the room went quiet.
                    # Auto Scene must not fight it: rotating here switches away from Pulse, which
                    # both undoes the dim visually AND corrupts the restore (_exit_pulse_fallback
                    # bails on `self.current != "pulse"` but has already cleared the flag, so the
                    # pre-silence scene is never restored). Keep the beat targets rolling forward
                    # while parked so the rotation resumes with a FULL interval instead of firing
                    # a burst of catch-up changes the moment the music comes back. Per b8f5318
                    # (2026-08-23), every park — brief or long — counts here now: the old
                    # short/long distinction (AUDIO_DIM_SONG_START_MIN_S) was deliberately removed
                    # from _exit_pulse_fallback's resume logic in that commit (every resume is now
                    # treated as a potential change point), but this usage was missed, left
                    # referencing a deleted constant — NameError on every tick Auto Dim was
                    # parked, since 2026-08-23, silently skipping this push (caught by the loop's
                    # blanket try/except) and letting the exact "stuck on SOLID forever" class of
                    # bug that commit fixed creep back in for the Auto-Dim-parked case specifically.
                    #
                    # A MANUAL HOLD (Off / All) stands the whole cycler down the same way, and for
                    # a stronger reason: the operator pinned the stage there by hand, so neither a
                    # scene nor a COLOUR change may fire. Rolling the targets forward rather than
                    # just skipping the checks means leaving the hold resumes with a full interval
                    # instead of a burst of catch-up changes. That one applies immediately — there's
                    # no "short manual hold" concept to protect against.
                    parked = self._pulse_fallback_active
                    held = self.current in self.MANUAL_HOLD_SCENES
                    if parked or held:
                        self._auto_window_next_beat = bi + self.AUTO_WINDOW_BEATS
                    # 16-bar confidence window (see the auto-scene state machine spec and
                    # _auto_choose_group): sample the instantaneous tempo confidence every tick,
                    # counting an unlocked PLL as 0, so a prolonged loss of lock drags the
                    # window's average down toward CHILL on its own — no separate lock-loss
                    # timer needed. Only sampled while a song is actually deemed to be playing
                    # (not parked/held), same gate the old relock logic used.
                    if self.tempo_source == "audio":
                        if not parked and not held:
                            locked = self.audio_tempo.locked
                            sample = self.audio_tempo.confidence if locked else 0.0
                            self._auto_window_conf_sum += sample
                            self._auto_window_conf_n += 1
                        # Gated on `not parked and not held` too: the comment above says Auto
                        # Scene must not fight a park, but until this fix that was only true
                        # once a park had run long enough to count as parked_long — a SHORT
                        # park (the common case: Auto Dim just entered Pulse a beat ago) left
                        # this window-boundary pick unguarded, so it could land its own
                        # request_scene(reason="auto") in the same shared pending-switch slot
                        # Auto Dim just used, silently taking the stage off Pulse without ever
                        # going through _exit_pulse_fallback (armed flag stuck True, scene
                        # elsewhere — the color/scene desync bug). Skipping the pick outright
                        # while parked/held (window boundary just retries next tick) closes
                        # that hole; parked_long above already keeps the window from piling up
                        # a catch-up burst once the park ends.
                        if bi >= self._auto_window_next_beat and not parked and not held:
                            group = self._auto_choose_group()
                            self._auto_current_group = group
                            self._auto_pick_scene(group)
                            # Color now changes IN LOCKSTEP with the scene, not on its own
                            # separate 32-beat timer — a color change used to land mid-scene,
                            # unrelated to the scene switch, which read as two independent
                            # things happening instead of one deliberate "new look."
                            self._auto_pick_color()
                            self._auto_first_decision = False
                            self._auto_window_next_beat = bi + self.AUTO_WINDOW_BEATS
                            self._auto_window_conf_sum = 0.0
                            self._auto_window_conf_n = 0
            except Exception as e:
                _crash_log(f"auto_loop tick error (continuing): {e!r}")
            time.sleep(0.05)

    # ── Hold-current-scene tap chase ────────────────────────────────────────
    def tapchase_start(self):
        """Begin the sweep. A no-op if already running (a re-fired hold-timer or a stray
        double POST shouldn't restart the direction/position mid-sweep). Same bright tap sweep
        for every scene, including "All" — no inversion."""
        if self._tapchase_active:
            return
        self._tapchase_dir = random.choice((1, -1))
        self._tapchase_pos = 0
        self._tapchase_last_half = None
        self._tapchase_active = True
        # An interval, not a point: holding the scene button is a gesture with a duration, and
        # the whole reason it's on the timeline is to line it up against what happened during it.
        self._tm_tapchase = _tm_event("TAPCHASE", "scene-button hold (%s)" % self.current,
                                      sev=0, gap=0)
        self._tm_tapchase[6] = 1

    def tapchase_stop(self):
        """Stop advancing. The in-flight tap (bulb fade-out / strip release wave) is left to
        finish on its own — no need to force-clear it, it's short and self-cleaning."""
        self._tapchase_active = False
        _tm_close(self._tm_tapchase)
        self._tm_tapchase = None

    def _tapchase_order(self):
        """Stage positions to sweep, in light_map's authoritative left-to-right order (or its
        reverse), skipping empty slots. A per-segment ("Strip" unchecked) device expands into one
        entry per physical segment — (dev, seg) — so each mapped segment gets its own beat-tap,
        exactly like a bunch of separate bulbs, instead of a single (dev, None) entry that only
        ever touched segment 1 (_set_slot only honors a bare-dev _highlight_fade on seg==1)."""
        order = []
        for dev, ip in enumerate(self.light_map):
            if ip is None:
                continue
            n = self._seg_counts.get(dev, 1)
            placed = self._dev_seg_placement(dev, ip, n) if dev in self._strip_indices else None
            if placed is not None:
                order.extend((dev, seg) for seg in range(1, n + 1))
            else:
                order.append((dev, None))
        if self._tapchase_dir < 0:
            order.reverse()
        return order

    def _tapchase_step(self):
        """Tap the next stage position in the sweep. Continuous strips get the same rollout burst
        a manual tap/hold on the calibration map produces (fires via set_highlight so it's
        dispatched exactly like a real touch); bulbs and per-segment strip segments get a much
        quicker flash (see _tap_flash / _seg_tap_flash) so half-beat-apart taps read as distinct
        hits."""
        order = self._tapchase_order()
        if not order:
            return
        dev, seg = order[self._tapchase_pos % len(order)]
        self._tapchase_pos += 1
        if seg is not None:
            self._seg_tap_flash(dev, seg)
        elif self._dev_is_mode_a_strip(dev):
            # A short strip order (as few as one strip and nothing else) can cycle back to the
            # SAME device before its previous band has traveled to the end — a fresh press here
            # would reset t0 and restart the wave from segment 1, so it never completes a full
            # run. Skip re-pressing while a rollout from this device's last turn is still in
            # flight (pressed or draining); its own release/roll-pump cleanup lets it finish
            # untouched, and this device becomes eligible again next time its slot comes up.
            if dev not in self._strip_roll:
                # Scale the wave's actual travel rate (roll_step) AND the dwell before release by
                # the same factor, so the comet's band WIDTH stays put while its speed changes —
                # otherwise a faster tap rate only stacks more simultaneous comets at the same
                # crawl speed instead of actually moving them faster.
                mult = self._tapchase_off_mult()
                self.set_highlight(self._highlight | {dev}, roll_step=self.HL_ROLL_STEP_S / mult)

                def _release(dev=dev, hold_s=self.TAP_STRIP_HOLD_S / mult):
                    time.sleep(hold_s)
                    self.set_highlight(self._highlight - {dev})

                threading.Thread(target=_release, daemon=True).start()
        else:
            self._tap_flash(dev)

    def _tap_flash(self, idx):
        """Quick beat-tap flash for one bulb (or continuous strip/single-light device) slot: jump
        straight to the highlight color, then ease back toward the natural live color over
        TAP_FADE_S. Reuses _highlight_fade/_highlight_blend (via a per-entry 'dur' override) rather
        than a parallel mechanism, so it
        inherits the exact same reliable-cleanup pump pattern as a manual highlight release."""
        now = time.monotonic()
        from_color = self._highlight_color(*self.live_color)[:3]
        self._highlight_fade[idx] = {'mode': 'out', 't0': now, 'from': from_color, 'dur': self.TAP_FADE_S}
        off_scene = self.current == 'off'

        def _pump(idx=idx, off_scene=off_scene, t0=now):
            t_end = t0 + self.TAP_FADE_S
            while True:
                if off_scene:
                    self._set_light_reliable(idx, 0, 0, 0, on=False)
                else:
                    self._set_light(idx, *self.live_color, force=True)
                if time.monotonic() >= t_end:
                    break
                time.sleep(0.02)

        threading.Thread(target=_pump, daemon=True).start()

    def _seg_tap_flash(self, dev, seg):
        """Quick beat-tap flash for ONE segment of a per-segment ("Strip" unchecked) device — the
        segment-level counterpart to _tap_flash. Keyed by the (dev, seg) tuple in _highlight_fade
        (see the matching branch in _set_slot) instead of a bare dev index, so only THIS segment's
        slot eases in/out — a bare-dev key would only ever affect segment 1 (the legacy fallback
        _set_slot uses for a plain highlight/hold on the device's own cell). The pump repushes the
        segment's own current scene color (_strip_raw_buf), not self.live_color, so it fades back
        to whatever that segment is actually showing (e.g. a per-segment rainbow) rather than a
        flat whole-device color."""
        key = (dev, seg)
        now = time.monotonic()
        from_color = self._highlight_color(*self.live_color)[:3]
        self._highlight_fade[key] = {'mode': 'out', 't0': now, 'from': from_color, 'dur': self.TAP_FADE_S}
        off_scene = self.current == 'off'
        slot = self._dev_seg_slot(dev, seg)
        if slot is None:
            del self._highlight_fade[key]
            return

        def _pump(slot=slot, off_scene=off_scene, t0=now):
            t_end = t0 + self.TAP_FADE_S
            while True:
                if off_scene:
                    self._set_slot(slot, 0, 0, 0, on=False, force=True)
                else:
                    raw = self._strip_raw_buf.get(slot)
                    r, g, b, on = raw if raw is not None else (*self.live_color, True)
                    self._set_slot(slot, r, g, b, on, force=True)
                if time.monotonic() >= t_end:
                    break
                time.sleep(0.02)

        threading.Thread(target=_pump, daemon=True).start()

    def _tapchase_off_mult(self):
        """Off's Speed multiplier for the hold-comet tap chase (see SPEED_OFF_TAPCHASE), or 1.0 for
        every other scene. Shared by _tapchase_loop (how often a comet launches) and _tapchase_step
        (how fast an already-launched comet actually travels down a strip) so both scale together —
        otherwise a faster tap rate just stacks MORE simultaneous comets at the same crawl speed."""
        if self.current != 'off':
            return 1.0
        speed = max(0, min(3, self.scene_speeds.get('off', 2)))
        return self.SPEED_OFF_TAPCHASE[speed]

    def _tapchase_loop(self):
        """Persistent daemon (same pattern as _auto_loop): idles cheaply until a hold engages
        tapchase, then steps once per half-beat using the same beat-grid primitive every other
        beat-locked scene uses, so taps land in sync with tap tempo (and any live tempo change)
        rather than drifting within a poll window. A transient exception must never kill it."""
        while True:
            try:
                if self._tapchase_active:
                    beat_s = max(0.05, self.tap.beat_seconds)
                    step_s = (beat_s / 2.0) / self._tapchase_off_mult()
                    hi = self._beat_index(step_s)
                    if hi != self._tapchase_last_half:
                        self._tapchase_last_half = hi
                        self._tapchase_step()
                else:
                    self._tapchase_last_half = None
            except Exception as e:
                _crash_log(f"tapchase_loop tick error (continuing): {e!r}")
            time.sleep(0.02)

    def _set_light(self, index, r, g, b, on=True, force=False):
        if self.light_map and index < len(self.light_map) and self.light_map[index] is None:
            self.virtual.set_light(index, 0, 0, 0, False)
            return
        # Hold-to-highlight boost (also mirrored in _set_all / _set_indices, which
        # write the real driver directly and would otherwise bypass this).
        raw = (r, g, b, on)   # pre-boost, pre-window — for the strip raw mirror below
        held = bool(self._highlight and index in self._highlight) or index in self._highlight_fade
        if held:
            # warm=True only for a genuine single bulb (not a strip/segment device) — see
            # HIGHLIGHT_BULB_WARM_WHITE/_highlight_color.
            r, g, b, on = self._highlight_blend(index, r, g, b, on, warm=index not in self._strip_indices)
        self.virtual.set_light(index, r, g, b, on)
        if self.real:
            self._last_frame_t = time.monotonic()
            if held:
                rr, rg, rb, ron = r, g, b, on   # hold bypasses the brightness cap → full 100%
            else:
                # A bulb-string device wants the bulb floor/curve, not the strip one — see
                # _bulb_string_indices.
                rr, rg, rb, ron = self._bri_apply(r, g, b, on,
                    strip=index in self._strip_indices and index not in self._bulb_string_indices)
            # A strip/multi-zone device renders as one coherent whole-device color here (the
            # universal fallback for every scene except Rainbow, which paints it per-segment) —
            # UNLESS it's held/fading, in which case only its first segment takes the boost so
            # the rest of a multi-segment strip keeps showing whatever the active scene paints.
            if index in self._strip_indices:
                self._note_fill_raw(index, *raw)
                if held or index in self._strip_roll:
                    self._strip_highlight_write(index, rr, rg, rb, ron)
                else:
                    self._strip_fill(self.light_map[index], rr, rg, rb, ron)
            else:
                self._dispatch_real(index, rr, rg, rb, ron, force=force)

    def _highlight_color(self, r, g, b, warm=False):
        """Full-brightness version of a frame's color: hue/saturation preserved, value
        maxed (brightest channel → 255). If the scene handed us something with no usable
        hue — black, or a near-black animation floor that's collapsed to grey (e.g. chase
        dims its background to (1,1,1), which would otherwise scale up to WHITE) — fall
        back to the live scene color so a held bulb stays on-hue at full brightness.

        `warm=True` (single bulbs only — see _set_light's call to _highlight_blend) skips all of
        that and always returns HIGHLIGHT_BULB_WARM_WHITE instead: identifying a bulb by touch
        should read as a plain warm work light, not as its own color maxed out."""
        if warm:
            wr, wg, wb = self.HIGHLIGHT_BULB_WARM_WHITE
            return wr, wg, wb, True
        m = max(r, g, b)
        chroma = m - min(r, g, b)
        if m <= 0 or chroma <= 2:   # off, or greyscale (no hue to preserve)
            r, g, b = self.live_color
            m = max(r, g, b)
        if m <= 0:
            return 255, 255, 255, True   # nothing to scale from — white spotlight
        scale = 255.0 / m
        return int(r * scale), int(g * scale), int(b * scale), True

    def _highlight_blend(self, dev, r, g, b, on, warm=False):
        """Ease a held device's boost in, and its release back down, instead of snapping —
        HIGHLIGHT_FADE_S in both directions. `dev`'s natural (unboosted) color for this tick is
        (r,g,b,on); while engaging we blend that toward the full-bright highlight color, and while
        releasing we blend the last-shown highlight color back down toward the current natural
        color (which keeps tracking the live scene, so release lands wherever the scene has moved
        to by the time the fade completes). `warm` is passed straight through to _highlight_color —
        see there."""
        now = time.monotonic()
        held = bool(self._highlight and dev in self._highlight)
        fade = self._highlight_fade.get(dev)
        if held:
            hr, hg, hb, hon = self._highlight_color(r, g, b, warm=warm)
            if fade and fade['mode'] == 'in':
                e = min(1.0, (now - fade['t0']) / self.HIGHLIGHT_FADE_S)
                if e >= 1.0:
                    del self._highlight_fade[dev]
                    return hr, hg, hb, hon
                ee = e * e * (3 - 2 * e)
                return (int(r + (hr - r) * ee), int(g + (hg - g) * ee),
                        int(b + (hb - b) * ee), True)
            return hr, hg, hb, hon
        if fade and fade['mode'] == 'out':
            dur = fade.get('dur', self.HIGHLIGHT_FADE_S)
            e = min(1.0, (now - fade['t0']) / dur)
            if e >= 1.0:
                del self._highlight_fade[dev]
                return r, g, b, on
            fr, fg, fb = fade['from']
            ee = e * e * (3 - 2 * e)
            return (int(fr + (r - fr) * ee), int(fg + (g - fg) * ee),
                    int(fb + (b - fb) * ee), True)
        return r, g, b, on

    def _strip_highlight_write(self, dev, r, g, b, on):
        """Held/rolling strip → paint per segment (whole-device scene paths: _set_light / _set_all /
        _set_raw). A continuous strip mid-rollout lights the moving bright band — each boosted
        segment gets a full-brightness spotlight derived from its OWN scene color, the rest keep the
        scene's windowed color so the pattern survives behind the wave. With no active rollout this
        falls back to the legacy segment-1-only boost. A single-segment (or unmapped) device still
        gets the old whole-device fill, since that IS its only segment.

        Note: for a rolling strip the passed (r,g,b) is ignored — the band + resting colors are
        derived per segment from _strip_raw_buf (the scene's last per-segment color, or the live
        color for a whole-device scene that never painted per segment)."""
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        if dev not in self._strip_indices:
            self._strip_fill(ip, r, g, b, on)
            return
        roll = self._strip_roll.get(dev)
        if roll is None:
            self._strip_write_seg(ip, 1, r, g, b, on)
            return
        now = time.monotonic()
        for slot in self._dev_slot_list(dev):
            seg = self._slots[slot][1]
            raw = self._strip_raw_buf.get(slot)
            if raw is None:
                nr, ng, nb, non = self.live_color[0], self.live_color[1], self.live_color[2], True
            else:
                nr, ng, nb, non = raw
            # Spatial index, not seg - 1 — same reason as the _set_slot copy of this check: the
            # rollout wave travels across the stage, and on a flipped strip the wire runs the
            # other way.
            if self._roll_seg_boosted(roll, self._slot_seg_pos.get(slot, seg - 1), now):
                br, bg, bb, bon = self._highlight_color(nr, ng, nb)
                self._strip_write_seg(ip, seg, br, bg, bb, bon)
            else:
                wr, wg, wb, won = self._bri_apply(nr, ng, nb, non,
                    strip=dev not in self._bulb_string_indices)
                self._strip_write_seg(ip, seg, wr, wg, wb, won)

    def _bri_apply(self, r, g, b, on, strip=False):
        """Remap a frame pixel's brightness (value) into the live global window
        [bri_min, bri_max] — the final transform before the real driver, so the window
        caps/floors EVERY scene without touching their render loops.

        strip=True uses the off-stage strip rule: strip scenes AUTHOR 0..1 directly (their dim
        end is a real 0), so there is NO BRI_REF_MIN crush — the authored value maps straight into
        [eff_min, eff_max]. A lit strip pixel floors at STRIP_REF_MIN (1%) instead of the bulbs'
        5%, and the min thumb lifts that floor only gently (STRIP_MIN_GAIN). Strips therefore
        read brighter than bulbs at the same low level; full brightness still reaches 100% at
        max thumb 1 (eff_max = bri_max, decoupled from the floor). Genuine gaps stay black below.

        The explicit off SCENE bypasses this and stays truly dark (a deliberate
        go-dark command), and any cell a scene turns OFF (on=False) stays truly dark too —
        the floor only lifts dim *lit* pixels, never gaps. The two thumbs (0..1) are remapped
        into the [BRI_REF_MIN..1] band first, so the WHOLE controllable window lives in
        5%–100%: the min thumb at 0 gives a 5% floor (never black), 10% gives ~14%, and
        the lows can't be driven below 5% no matter where the slider sits. That's exactly
        "every scene except strobe/off keeps a 5% floor" with no per-scene code — strobe's
        off-beats and Off go dark via on=False above. At the default window (min=0, max=1)
        this is the identity [0.05→1.0] — today's look is unchanged until the knob moves."""
        if self.current == 'off':
            return r, g, b, on
        # The current brightness CEILING for this device type — needed for the normal remap
        # below, and ALSO for DARK_BREATHE_SCENES' "don't go fully black" substitution, so it's
        # computed once up front regardless of which path this cell takes.
        if strip:
            eff_max_ceiling = self.bri_max_strip
        else:
            eff_max_ceiling = self.BRI_REF_MIN + (1.0 - self.BRI_REF_MIN) * self.bri_max_bulb
        # A cell the scene explicitly turned OFF is normally truly dark — this is what lets
        # strobe off-beats and chase gaps go fully black no matter where the min thumb sits.
        # (Location scenes light their off-zone via _set_raw at the window floor, so it never
        # reaches here.) EXCEPT in Pulse/Sparkle/Fireworks (user request 2026-09): those scenes
        # deliberately leave most segments unlit at any instant, and total black there reads as
        # dead rather than deliberate, so a completely-dark cell breathes gently instead.
        if not on:
            if self.current in self.DARK_BREATHE_SCENES:
                br, bg, bb = self._dark_breathe_rgb(eff_max_ceiling)
                return br, bg, bb, bool(br or bg or bb)
            return 0, 0, 0, False
        m = max(r, g, b)
        v = m / 255.0
        if strip:
            # Strips author 0..1 directly — no BRI_REF_MIN crush. Map the authored value straight
            # into [eff_min, eff_max]: a lit pixel floors at STRIP_REF_MIN (5%) lifted gently by
            # the min thumb, and the ceiling follows the max thumb (full at 1.0). eff_min is
            # decoupled from eff_max so lows stay low while the top still reaches 100%.
            eff_min = self.STRIP_REF_MIN + self.STRIP_MIN_GAIN * self.bri_min_strip
            eff_max = max(eff_max_ceiling, eff_min)
            new_v = eff_min + (eff_max - eff_min) * v
        else:
            # Bulbs: remap the two thumbs (0..1) into the [BRI_REF_MIN..1] band, THEN scale the
            # authored band [BRI_REF_MIN..1] onto that window. So min thumb 0 → a 5% floor (not
            # black), min thumb 1 → 100%; the lows can never be driven below 5%.
            span = 1.0 - self.BRI_REF_MIN
            norm = (v - self.BRI_REF_MIN) / span if span > 0 else 0.0
            norm = 0.0 if norm < 0.0 else (1.0 if norm > 1.0 else norm)
            win = 1.0 - self.BRI_REF_MIN
            # Bulbs now have their OWN slider (2026-09 — was a shared strip/bulb control, where
            # this branch deliberately reduced bulbs at HALF the rate the shared thumb reduced
            # strips, since physical bulbs read disproportionately dimmer than strips at the same
            # nominal level). With independent sliders that compensation is no longer needed —
            # the bulb max thumb now maps straight to bulbs' own ceiling, same as strips do.
            eff_min = self.BRI_REF_MIN + win * self.bri_min_bulb
            eff_max = eff_max_ceiling
            new_v = eff_min + (eff_max - eff_min) * norm
        if new_v <= 0.001:
            if self.current in self.DARK_BREATHE_SCENES:
                br, bg, bb = self._dark_breathe_rgb(eff_max_ceiling)
                return br, bg, bb, bool(br or bg or bb)
            return 0, 0, 0, False        # min pulled to 0 → genuine off stays off
        chroma = m - min(r, g, b)
        if m <= 0 or chroma <= 2:        # off, or greyscale (no hue) — borrow the scene color
            r, g, b = self.live_color
            m = max(r, g, b)
            if m <= 0:
                r = g = b = 255
                m = 255
        scale = (new_v * 255.0) / m
        return int(r * scale), int(g * scale), int(b * scale), True

    def _dark_breathe_rgb(self, eff_max_ceiling):
        """The gentle ambient glow a completely-dark segment shows instead of true black, in
        DARK_BREATHE_SCENES (see _bri_apply). A smooth 0→1→0 breathe on a fixed wall-clock
        period (not tempo — this must keep animating even unlocked/manual), peaking at
        DARK_BREATHE_PEAK of `eff_max_ceiling` (the CURRENT brightness ceiling for this device
        type, so it always tracks wherever the strip/bulb max thumb is set). Uses live_color's
        hue so the glow matches whatever the stage is actually showing.

        Floored at DARK_BREATHE_FLOOR rather than 0 (see the constant's comment) so this never
        dips low enough for Beat Light's _pulse_peak to exclude it — every dark segment stays
        eligible for the normal per-beat flash the whole time, not just near the breathe's own
        (beat-unrelated) crest."""
        phase = (time.time() % self.DARK_BREATHE_PERIOD_S) / self.DARK_BREATHE_PERIOD_S
        frac = 0.5 - 0.5 * math.cos(2 * math.pi * phase)   # 0 -> 1 -> 0, smooth
        level = eff_max_ceiling * self.DARK_BREATHE_PEAK * frac
        level = max(level, eff_max_ceiling * self.DARK_BREATHE_FLOOR)
        if level <= 0.001:
            return 0, 0, 0
        r, g, b = self.live_color
        m = max(r, g, b)
        if m <= 0:
            r = g = b = 255
            m = 255
        scale = (level * 255.0) / m
        return int(r * scale), int(g * scale), int(b * scale)

    def set_brightness(self, bmin, bmax, kind="strip"):
        """Set one device type's brightness-window targets (kind: 'strip' or 'bulb') and ease
        its live scalars toward them over BRI_EASE_S. Clamps to [0,1] and keeps the thumbs
        ≥0.20 apart (server-side defense — the UI enforces it too). Split into independent
        strip/bulb pairs 2026-09 (was one shared pair, one set_brightness call) — a single
        easing loop still drives both pairs together (see _brightness_ease_loop) so setting
        one kind doesn't need its own thread; the other pair just eases toward its unchanged
        target, a no-op."""
        bmin = max(0.0, min(1.0, float(bmin)))
        bmax = max(0.0, min(1.0, float(bmax)))
        if bmax - bmin < 0.20:
            bmax = min(1.0, bmin + 0.20)
            if bmax - bmin < 0.20:       # bmin too high to fit the gap below 1.0
                bmin = max(0.0, bmax - 0.20)
        if kind == "bulb":
            self.bri_min_bulb_target = bmin
            self.bri_max_bulb_target = bmax
        else:
            self.bri_min_strip_target = bmin
            self.bri_max_strip_target = bmax
        self._start_brightness_ease()

    def _start_brightness_ease(self):
        if self._bri_thread and self._bri_thread.is_alive():
            self._bri_stop.set()
            self._bri_thread.join(timeout=1)
        self._bri_stop = threading.Event()
        self._bri_gen += 1
        gen = self._bri_gen
        self._bri_thread = threading.Thread(
            target=lambda: self._brightness_ease_loop(gen), daemon=True)
        self._bri_thread.start()

    def _brightness_ease_loop(self, gen):
        # Ramp all four scalars (strip min/max, bulb min/max) to their targets over BRI_EASE_S
        # together — whichever pair didn't just change simply eases toward its own unchanged
        # target (a no-op), so one thread/loop covers both sliders. Scenes read bri_min_strip/
        # bri_max_strip/bri_min_bulb/bri_max_bulb live each frame via _bri_apply, so they pick
        # the change up on their own re-push; _apply_drift_to_scene re-pushes the slow-repaint
        # scenes (location / all) each tick so they ease smoothly instead of stepping a beat at
        # a time. Own thread + generation guard so it never fights the drift/glide thread (which
        # owns _drift_thread).
        start = (self.bri_min_strip, self.bri_max_strip, self.bri_min_bulb, self.bri_max_bulb)
        t0 = time.monotonic()
        while not self._bri_stop.is_set() and self._bri_gen == gen:
            frac = (time.monotonic() - t0) / self.BRI_EASE_S
            if frac >= 1.0:
                break
            self.bri_min_strip = start[0] + (self.bri_min_strip_target - start[0]) * frac
            self.bri_max_strip = start[1] + (self.bri_max_strip_target - start[1]) * frac
            self.bri_min_bulb  = start[2] + (self.bri_min_bulb_target  - start[2]) * frac
            self.bri_max_bulb  = start[3] + (self.bri_max_bulb_target  - start[3]) * frac
            self._apply_drift_to_scene(from_color_change=False)
            self._bri_stop.wait(self.DRIFT_TICK_S)
        if self._bri_gen == gen and not self._bri_stop.is_set():
            self.bri_min_strip, self.bri_max_strip = self.bri_min_strip_target, self.bri_max_strip_target
            self.bri_min_bulb, self.bri_max_bulb = self.bri_min_bulb_target, self.bri_max_bulb_target
            self._apply_drift_to_scene(from_color_change=False)

    def _tm_track_hold(self, held, now):
        """Collapse a hold gesture into ONE timeline interval.

        The browser dedupes /highlight on the union key and re-POSTs every 1.5s while any
        finger is down (see _updateHeartbeat in the UI), so a 20-second hold arrives as ~14
        requests and five fingers cost exactly as many requests as one. Recorded per-request,
        one gesture would scatter a dozen marks across the timeline and bury the audio drop it
        caused. So: start an interval when the held set goes empty -> non-empty, keep the peak
        size and a change count while it lives, and stamp its duration when it empties.

        This lives in the engine rather than the HTTP handler because the engine is what knows
        a rollout is genuinely live — /highlight also arrives from _tapchase_step, not just
        from a finger."""
        try:
            if held and self._tm_hold is None:
                self._tm_hold = _tm_event("HOLD", "hold %d" % len(held), sev=0, gap=0)
                self._tm_hold[6] = 1          # open — the UI draws it as a running bar
                self._tm_hold_peak = len(held)
                self._tm_hold_changes = 0
            elif held and self._tm_hold is not None:
                self._tm_hold_changes += 1
                self._tm_hold_peak = max(self._tm_hold_peak, len(held))
            elif not held and self._tm_hold is not None:
                self._tm_hold[3] = ("hold %d cell%s · %d changes · %s"
                                    % (self._tm_hold_peak,
                                       "" if self._tm_hold_peak == 1 else "s",
                                       self._tm_hold_changes, self.current))
                _tm_close(self._tm_hold, now)
                self._tm_hold = None
        except Exception:
            pass

    def set_highlight(self, indices, roll_step=None):
        """Set which grid cells are being held. Three kinds of hold, resolved per incoming cell:
          • a continuous ("Strip" checked) strip → fire / release its brightness ROLLOUT;
          • a per-segment ("Strip" unchecked) segment circle → boost just that segment;
          • a bulb / single-light device → the classic full-brightness spotlight.
        Pushes changed lights immediately so hold/release feels instant even on a static scene.
        `roll_step` overrides HL_ROLL_STEP_S for a freshly-started rollout (e.g. the Off tap chase
        scaling how fast its comet actually travels, not just how often one launches); a manual
        touch hold omits it and gets the normal constant rate."""
        now = time.monotonic()
        # Partition incoming cells. A per-segment cell resolves to (dev, seg) and is checked FIRST
        # so tapping segment 1's own cell boosts just that segment (not the whole device).
        seg_new, dev_new = set(), set()
        for raw_i in indices:
            try:
                i = int(raw_i)
            except (TypeError, ValueError):
                continue
            ds = self._cell_to_dev_seg(i)
            if ds is not None:
                seg_new.add(ds)
            elif 0 <= i < len(self.light_map):
                dev_new.add(i)

        # ── Per-segment ("Strip" unchecked) holds ──────────────────────────────────
        seg_added = seg_new - self._highlight_segs
        seg_removed = self._highlight_segs - seg_new
        self._highlight_segs = seg_new
        for (dev, seg) in seg_added:
            self._push_seg_hold(dev, seg, boost=True)
        for (dev, seg) in seg_removed:
            self._push_seg_hold(dev, seg, boost=False)

        # ── Device holds: bulbs, single-light devices, and continuous-strip rollouts ─
        new = dev_new
        added = new - self._highlight
        removed = self._highlight - new
        # Continuous strips: press starts (or a mid-release re-press restarts) the rollout; release
        # stamps the reverse wave. The rollout is governed by _strip_roll, not _highlight, so it keeps
        # animating after the finger lifts — hence we skip the fade/restore machinery for these below.
        for i in added:
            if self._dev_is_mode_a_strip(i):
                entry = self._strip_roll.get(i)
                if entry is None:
                    self._strip_roll[i] = {'t0': now, 'rel': None,
                                           'n': len(self._dev_slot_list(i)),
                                           'step': roll_step if roll_step is not None else self.HL_ROLL_STEP_S}
                elif entry['rel'] is not None:
                    entry['t0'], entry['rel'] = now, None
                    entry['step'] = roll_step if roll_step is not None else self.HL_ROLL_STEP_S
        for i in removed:
            entry = self._strip_roll.get(i)
            if entry is not None and entry['rel'] is None:
                entry['rel'] = now
        # Fade seeding + immediate push for the non-rollout devices only.
        for i in added:
            if i in self._strip_roll:
                continue
            self._highlight_fade[i] = {'mode': 'in', 't0': now}
        for i in removed:
            if i in self._strip_roll:
                continue
            hr, hg, hb, _ = self._highlight_color(*self.live_color)
            self._highlight_fade[i] = {'mode': 'out', 't0': now, 'from': (hr, hg, hb)}
        self._highlight = new
        self._tm_track_hold(new | {d for d, _ in seg_new}, now)
        if new or seg_new:
            self._highlight_ts = now   # keepalive: see _highlight_check
        # Force the push: in a static scene no frame follows, so a rate-capped drop here would
        # leave a released bulb stuck bright (or a grabbed one un-lit). Rollout strips are driven
        # by the roll pump instead, so exclude them.
        bulb_added = {i for i in added if i not in self._strip_roll}
        bulb_removed = {i for i in removed if i not in self._strip_roll}
        for i in bulb_added:
            self._set_light(i, *self.live_color, force=True)
        # Released: restore the scene's resting state. On a static dark scene that means OFF — so
        # letting go of a bulb in 'off' turns it back off, not on.
        if self.current == 'off':
            for i in bulb_removed:
                self._set_light_reliable(i, 0, 0, 0, on=False)
        else:
            for i in bulb_removed:
                self._set_light(i, *self.live_color, force=True)
        # Pump extra frames through the fade window so a STATIC scene (no natural per-tick repaint)
        # still eases in/out. Time-based blend → re-pushing is idempotent for a given instant.
        if bulb_added or bulb_removed:
            off_scene = self.current == 'off'

            def _pump(added=bulb_added, removed=bulb_removed, off_scene=off_scene):
                t_end = time.monotonic() + self.HIGHLIGHT_FADE_S
                while time.monotonic() < t_end:
                    time.sleep(0.03)
                    for i in added:
                        self._set_light(i, *self.live_color, force=True)
                    for i in removed:
                        if off_scene:
                            self._set_light_reliable(i, 0, 0, 0, on=False)
                        else:
                            self._set_light(i, *self.live_color, force=True)

            threading.Thread(target=_pump, daemon=True).start()

    def _cell_to_dev_seg(self, cell):
        """If `cell` is a grid cell owned by a per-segment ("Strip" unchecked) device's segment,
        return (device_idx, seg 1-based); else None. Lets a hold on one segment circle boost just
        that segment. Segment 1's own cell is included, so every segment is handled the same way."""
        if not self._seg_placements:
            return None
        for dev, ip in enumerate(self.light_map):
            if ip is None or self._seg_counts.get(dev, 1) <= 1:
                continue
            placement = self._seg_placements.get(ip)
            if not placement or _last_scan_devices.get(ip, "") not in self._per_segment_skus:
                continue
            try:
                k = placement.index(cell)
            except ValueError:
                continue
            return (dev, k + 1)
        return None

    def _dev_is_mode_a_strip(self, dev):
        """A continuous grid-extension strip ("Strip" checked, multi-segment) — the only device kind
        eligible for the hold rollout. Excludes per-segment ("Strip" unchecked) devices and bulbs."""
        if dev not in self._strip_indices:
            return False
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        if ip is None:
            return False
        if ip in self._seg_placements and _last_scan_devices.get(ip, "") in self._per_segment_skus:
            return False   # per-segment (mode B)
        return True

    def _push_seg_hold(self, dev, seg, boost):
        """Force-write one held/released per-segment segment now (static scenes don't repaint). The
        boost/restore decision lives in _set_slot via self._highlight_segs (already updated by the
        caller); here we just push a frame. Off restores → dark, else the scene color."""
        slot = self._dev_seg_slot(dev, seg)
        if slot is None:
            return
        if not boost and self.current == 'off':
            raw = (0, 0, 0, False)
        else:
            raw = self._strip_raw_buf.get(slot)
            if raw is None:
                raw = (self.live_color[0], self.live_color[1], self.live_color[2], True)
        self._set_slot(slot, raw[0], raw[1], raw[2], raw[3], force=True)

    def _roll_seg_boosted(self, entry, k, now):
        """True if segment k (0-based) is in a hold rollout's bright band right now. The forward
        (bright) wave from t0 lights every k<=front and holds them; after release a dark wave from
        rel un-lights k<=back, so the lit band is back < k <= front — its width stays fixed at the
        number of segments lit when the finger lifted, and it shoots down the strip and off the end."""
        step = entry.get('step', self.HL_ROLL_STEP_S)
        front = (now - entry['t0']) / step
        if k > front:
            return False
        if entry['rel'] is None:
            return True
        back = (now - entry['rel']) / step
        return k > back

    def _roll_pump_loop(self):
        """Persistent daemon: while any strip is mid-rollout, drive a frame every ~30 ms so the
        bright/dark waves advance even on a static scene; idle-polls cheaply the rest of the time."""
        while True:
            _loop_cpu("roll")
            if self._strip_roll:
                try:
                    self._roll_tick()
                except Exception as e:
                    _crash_log(f"roll_tick error (continuing): {e!r}")
                time.sleep(0.03)
            else:
                time.sleep(0.1)

    def _roll_tick(self):
        """One rollout frame: retire finished strips, then repaint each rolling strip's segments via
        _set_slot (its per-segment boost decision paints the band; the rest show the scene color)."""
        now = time.monotonic()
        for dev in list(self._strip_roll.keys()):
            entry = self._strip_roll.get(dev)
            if entry is None:
                continue
            if entry['rel'] is not None:
                back = (now - entry['rel']) / entry.get('step', self.HL_ROLL_STEP_S)
                if back >= entry['n'] - 1:   # dark wave has passed the last segment
                    self._strip_roll.pop(dev, None)
                    self._roll_restore(dev)
                    continue
            for slot in self._dev_slot_list(dev):
                raw = self._strip_raw_buf.get(slot)
                if raw is None:
                    raw = (self.live_color[0], self.live_color[1], self.live_color[2], True)
                self._set_slot(slot, raw[0], raw[1], raw[2], raw[3], force=True)

    def _roll_restore(self, dev):
        """Repaint a strip once with the scene's resting colors after its rollout finishes (the
        _strip_roll entry is already gone, so _set_slot renders normally). Off → dark."""
        off = self.current == 'off'
        for slot in self._dev_slot_list(dev):
            if off:
                raw = (0, 0, 0, False)
            else:
                raw = self._strip_raw_buf.get(slot)
                if raw is None:
                    raw = (self.live_color[0], self.live_color[1], self.live_color[2], True)
            self._set_slot(slot, raw[0], raw[1], raw[2], raw[3], force=True)

    def _highlight_check(self):
        """Expire a stranded hold: if something is held but the UI keepalive has gone silent for
        HIGHLIGHT_TTL_S (dropped release POST / crashed client), release everything so it doesn't
        sit stuck at full brightness. set_highlight([]) restores bulbs/segments and stamps the
        reverse wave on any rolling strip. Called from the signal-monitor loop with _stall_check."""
        if (self._highlight or self._highlight_segs) and \
                time.monotonic() - self._highlight_ts > self.HIGHLIGHT_TTL_S:
            self.set_highlight([])

    def _set_light_reliable(self, index, r, g, b, on=True):
        """Double-write one light, bypassing dirty-tracking — for on/off transitions
        where a single dropped UDP packet leaves a bulb out of sync (cf. _set_all_reliable)."""
        self._set_light(index, r, g, b, on, force=True)
        self._set_light(index, r, g, b, on, force=True)

    def _set_all(self, r, g, b, on=True, force=False):
        self.virtual.set_all(r, g, b, on)
        for i, ip in enumerate(self.light_map):
            if ip is None:
                self.virtual.set_light(i, 0, 0, 0, False)
        # Held/fading bulbs show full-bright in the UI mirror too (parity with _set_light).
        # Device keys only — _highlight_fade's (dev, seg) tuple keys (per-segment tap-chase)
        # belong to _set_slot; an int comparison against one would TypeError (see _set_indices).
        held_or_fading = set(self._highlight) | {k for k in self._highlight_fade
                                                 if not isinstance(k, tuple)}
        if held_or_fading:
            for i in held_or_fading:
                if i < len(self.light_map) and self.light_map[i] is not None:
                    hr, hg, hb, hon = self._highlight_blend(i, r, g, b, on, warm=i not in self._strip_indices)
                    self.virtual.set_light(i, hr, hg, hb, hon)
        if self.real:
            self._last_frame_t = time.monotonic()
            if held_or_fading or self._strip_indices:
                # A held bulb needs the full-bright boost and a strip needs a whole-device fill;
                # set_all can't override per index, so fan out by index whenever either is present
                # (held = rare/only during a touch; strips = whenever the rig has one). Two
                # pre-windowed flavors so a strip floors at its own STRIP_REF_MIN instead of
                # silently inheriting the bulb floor (see _bri_apply / _set_indices' same fix).
                rr, rg, rb, ron = self._bri_apply(r, g, b, on)
                sr, sg, sb, son = self._bri_apply(r, g, b, on, strip=True)
                for i, ip in enumerate(self.light_map):
                    if ip is None:
                        continue
                    held = i in held_or_fading
                    if held:
                        cr, cg, cb, con = self._highlight_blend(i, r, g, b, on,   # bypass cap
                                                                 warm=i not in self._strip_indices)
                    elif i in self._strip_indices and i not in self._bulb_string_indices:
                        cr, cg, cb, con = sr, sg, sb, son
                    else:
                        cr, cg, cb, con = rr, rg, rb, ron
                    if i in self._strip_indices:
                        self._note_fill_raw(i, r, g, b, on)
                        if held or i in self._strip_roll:
                            self._strip_highlight_write(i, cr, cg, cb, con)
                        else:
                            self._strip_fill(ip, cr, cg, cb, con)
                    else:
                        self._dispatch_real(i, cr, cg, cb, con, force=force)
            else:
                rr, rg, rb, ron = self._bri_apply(r, g, b, on)
                # Spread a forced full-stage burst (zone change, on/off, reliable resend) across a
                # short window on big rigs so we don't slam the AP with N simultaneous packets.
                spread = 0.12 if (force and len(self.light_map) > 40) else 0.0
                self.real.set_all(rr, rg, rb, ron, force=force, spread_s=spread)

    def _set_all_reliable(self, r, g, b, on=True):
        """Send twice with a short gap — for commands where a missed packet is visible.
        force=True bypasses dirty-tracking so the redundant resend actually goes out."""
        self._set_all(r, g, b, on, force=True)
        time.sleep(0.015)
        self._set_all(r, g, b, on, force=True)

    def _kill(self):
        t = self._thread
        if t and t.is_alive():
            self._stop.set()
            t0 = time.monotonic()
            t.join(timeout=2)
            dt = time.monotonic() - t0
            if dt > 0.1:
                _diag_record("SCENE-T", f"kill join {dt*1000:.0f}ms", to_disk=False)
        # Do not clear/reuse self._stop — _start swaps in a fresh event and bumps the
        # generation, so even a loop that didn't exit in time is now superseded and
        # cannot resurrect when a new loop starts.
        self._thread = None
        # A handoff _set_scene_locked just set up for the generation _start() (our caller) is
        # about to create must NOT be retired here — that killed the crossfade's own outgoing
        # thread within milliseconds of its creation, defeating the entire soft-handoff
        # mechanism (found 2026-08-26: this is why Mirror's not-yet-revealed slots went dark
        # instead of continuing to animate during the converge cascade — every SCENE_ENTRY-gated
        # scene's handoff was silently broken this way, just most visible on Mirror because its
        # "converge" reveal exposes nearly the whole stage at once, compounded by the strip
        # entry-dim). self._handoff_gen == self._gen + 1 iff _set_scene_locked just computed it
        # for the very switch this _kill() call belongs to (checked before _start() below bumps
        # self._gen) — _set_scene_locked's own explicit _retire_outgoing() call already retired
        # any OLDER outgoing generation before setting this one up, so skipping here just once
        # is safe; a later hard switch's _kill() will retire this one normally once the guard no
        # longer matches.
        if self._handoff_gen == self._gen + 1:
            return
        self._retire_outgoing()

    def _retire_outgoing(self):
        """Force-stop any lingering soft-handoff outgoing thread (see _set_scene_locked /
        live crossfade rollout). Called by _kill() (hard switches must leave no lingering
        thread) and before starting a new soft handoff (only one outgoing generation is
        ever kept alive at a time)."""
        t = self._outgoing_thread
        if t and t.is_alive():
            self._outgoing_deadline = 0.0   # _is_current() now rejects that generation
            # Wake it up NOW instead of waiting for it to notice on its own. Previously this
            # relied on the thread reaching its own next loop-top check, but that check only
            # happens once its CURRENT self._stop.wait(...) call returns — and every scene loop
            # body reads `self._stop` live, which _start() had already reassigned to the
            # INCOMING scene's fresh Event by the time we get here. So the outgoing thread was
            # actually blocked waiting on the WRONG Event (one nothing here ever sets) and could
            # only exit once ITS OWN wait() timed out on its own — hundreds of ms for a
            # beat-quantized wait. Live-measured 2026-08-25: this made the join below hit its
            # ceiling on essentially every crossfade, with nothing rendering in the meantime —
            # that dead window was misread as GIL scheduling pressure (see the file history of
            # this timeout shrinking from 0.5s to 0.15s) rather than fixed at the source. Now
            # each thread captures its own stop Event once at start time (self._tls.stop, see
            # _start) and _set_scene_locked captures it again as self._outgoing_stop right
            # before handing off — so THIS call reaches the exact Event the thread is actually
            # sleeping on.
            if self._outgoing_stop is not None:
                self._outgoing_stop.set()
            t0 = time.monotonic()
            # Now genuinely just a safety-net join — the thread should already be exiting.
            t.join(timeout=0.15)
            dt = time.monotonic() - t0
            if dt > 0.1:
                where = ""
                if t.is_alive():
                    frm = sys._current_frames().get(t.ident)
                    stack = []
                    while frm is not None and len(stack) < 6:
                        stack.append(f"{frm.f_code.co_name}:{frm.f_lineno}")
                        frm = frm.f_back
                    where = " stuck at " + " < ".join(stack)
                _diag_record("SCENE-T", f"retire join {dt*1000:.0f}ms{where}", to_disk=False)
        self._outgoing_thread = None
        self._outgoing_stop = None

    def _is_current(self):
        """A scene loop is current while its captured generation matches _gen, OR it's the
        outgoing generation of a live crossfade rollout (soft handoff) still inside its
        grace window. Lets an abandoned loop exit even if its join timed out, so at most
        two generations ever drive the bulbs at once (incoming + one outgoing)."""
        gen = getattr(self._tls, 'gen', -1)
        if gen == self._gen:
            return True
        return gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline

    def _outgoing_active(self):
        """True for the calling thread while it's the outgoing generation of a live
        crossfade rollout still inside its grace window — see _set_scene_locked."""
        gen = getattr(self._tls, 'gen', -1)
        return gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline

    @property
    def live_color(self):
        """The color a scene loop should render ITSELF in. Generation-aware: many scene
        loops (disco, fireworks, ocean, sparkle) read this every frame so a live color
        tweak updates mid-scene — but that means the OUTGOING thread of a soft handoff
        would instantly start rendering the INCOMING scene's color the moment
        _set_scene_locked writes it below, defeating the point of keeping it alive to show
        the old scene still animating. The outgoing thread gets its own frozen snapshot
        instead (see _outgoing_live_color)."""
        if self._outgoing_active():
            return self._outgoing_live_color
        return self._live_color_val

    @live_color.setter
    def live_color(self, value):
        self._live_color_val = value

    @property
    def drift_amount(self):
        """Same generation-aware treatment as live_color, and for the same reason — several
        of the same scene loops read this every frame too."""
        if self._outgoing_active():
            return self._outgoing_drift_amount
        return self._drift_amount_val

    @drift_amount.setter
    def drift_amount(self, value):
        self._drift_amount_val = value

    def _start(self, fn):
        self._kill()
        self._stop = threading.Event()
        stop_event = self._stop   # captured now, not re-read inside _runner — see _tls.stop below
        self._gen += 1
        gen = self._gen
        def _runner():
            self._tls.gen = gen
            # This thread's OWN stop Event, captured once — never re-read from self._stop, which
            # a LATER _start() call will reassign out from under a thread that's still running as
            # an outgoing crossfade generation (see _outgoing_stop/_retire_outgoing for why that
            # used to silently break early-wakeup). Every self._stop.wait()/.is_set() in scene
            # loop bodies now goes through self._tls.stop instead, so each thread keeps listening
            # to the Event it actually started with, for its whole life.
            self._tls.stop = stop_event
            self._last_frame_t = time.monotonic()
            fn()   # a crash here is logged by threading.excepthook; the stall
                   # watchdog then auto-restarts the scene within STALL_S.
        self._thread = threading.Thread(target=_runner, daemon=True)
        self._thread.start()

    def _rainbow_loop(self, r, g, b):
        # ONE continuous field across every render SLOT — floods AND strip segments. A flood is one
        # slot at its cell; a strip is N slots marching outward (via the slot table), so the rainbow
        # flows off the floods straight into the strip with no special path. With NO strip the slot
        # array is 1:1 with the devices and _set_slot delegates to _set_light, so this is byte-for-
        # byte the original flat/multi rainbow — the proven-rig safety contract.
        n = self._n_slots()
        start_h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        # Strip segments are ordinary render slots with real (x, y) coords (_cell_slot / _strip_coords),
        # so they flow through light_rgb() below exactly like a flood — no separate strip path needed.
        # Razer streaming made per-segment repaint free, so the old 4-block hack (see git history) is gone.
        # The SPEED buttons (slow→fast) drive BOTH the hue-change rate (SPEED_RAINBOW) AND how fast
        # the BRIGHT WAVE roams across the stage (WAVE_ROAM_S, indexed by the same speed). So one
        # "speed" control makes the whole rainbow move faster — the drift slider stays plain color
        # drift and no longer touches the roam.
        # Beats per roam sweep per SPEED button (slow → fast); doubled from the old wall-clock
        # seconds so a ~120bpm beat reproduces the prior feel, now scales with tempo.
        WAVE_ROAM_S = [48.0, 28.0, 16.0, 8.0]
        wave_pos = 0.0   # initialized before rollout so entry matches main loop
        wave_dir = 1.0

        # Hue spreads LINEARLY along the lights — the pre-strips bulb rainbow, restored exactly:
        # the whole stage is ONE ordered rainbow (start_h → start_h+SPREAD) marching with time,
        # adjacent cells a small ordered hue step apart. (The drift-gated ±sin() fold that briefly
        # replaced this made hue non-monotonic across the stage — neighbors landed on opposite
        # slopes of the sine and the "rainbow" read as low-light disco. See git history.)
        # On a 3–4-row stage the hue spreads along the DIAGONAL (col + row) so the rainbow travels
        # diagonally across the yard; on 1–2 rows it's the original flat-index spread.
        multi = self._multi_row()
        C = self._cols() if multi else max(n, 1)
        # How much of the hue wheel the stage spans at one instant. >1.0 means MORE than a full
        # 360°, so the stage always shows a complete rainbow with the ends wrapping past each
        # other — e.g. blue at the left, orange in the middle, blue again at the right. Raised
        # 2026-09-07 (was 0.22 flat / 0.85 multi): 0.22 is only ~79° of the wheel, so a 1-2 row
        # rig showed a single red->green ramp rather than a rainbow. This is purely the SPATIAL
        # span — the roam wave, the hue-change rate and the drift slider are all untouched.
        SPREAD = 1.15
        # Normalize the diagonal by the FULL slot field (bulbs + strip segments), so the total
        # span is always exactly SPREAD — one rainbow across everything, never a second wrap
        # where a strip extends the grid. Bulbs-only rigs: identical to the old stage-extents
        # normalization (d_min 0, d_range (C-1)+(Rn-1)).
        if multi:
            dvals = [self._cell_slot(s)[0] + self._cell_slot(s)[1] for s in range(n)]
            d_min = min(dvals) if dvals else 0.0
            d_range = max((max(dvals) - d_min) if dvals else 1.0, 1e-6)
        # NOTE: 1–2 rows intentionally keeps the RAW slot-array index for position (not each
        # segment's real stage cell) — tried mapping a per-segment strip's segments to their true
        # placed cell (matching the chase/checkers fix below), but rainbow's hue is a CONTINUOUS
        # cyclic value along the physical wire, not a discrete per-zone color: real-cell mapping
        # put a big color SEAM exactly where the strip wraps from the back row to the front row
        # (physically adjacent segments, but far apart in flat cell-index terms), which read as
        # "destroyed" on hardware. Segment-order keeps the strip's own gradient smooth (just
        # possibly a narrower slice of the overall spread), which looks right for a continuous LED
        # run even though it isn't literally "this segment's real (x,y)".

        # Strip segments flow through the SAME field as the floods (seam EXTEND): one continuous
        # rainbow rolls off the bulbs straight into the strip via each segment's real (x,y) —
        # a side strip shows just its SLICE of the stage gradient (e.g. mostly blue/purple),
        # scrolling continuously with the field. Same brightness band as the bulbs too: authored
        # 0.30→1.0, which _bri_apply(strip=True) maps to ~33%→100% — the strip rides the roaming
        # wave with the bulbs instead of crushing near-black at the trough.

        def light_rgb(i, phase, wp):
            if multi:
                col, row = self._cell_slot(i)
                light_phase = (phase + ((col + row - d_min) / d_range) * SPREAD) % 1.0
                x = col / max(C - 1, 1)
            else:
                light_phase = (phase + i / max(n, 1) * SPREAD) % 1.0
                x = i / max(n - 1, 1)
            hue = (start_h + light_phase) % 1.0
            rv, gv, bv = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
            dist = abs(x - wp)
            wb = max(0.0, math.cos(math.pi * min(dist, 0.5) * 2))
            value = 0.30 + 0.70 * wb   # fixed wave depth (30%→100%), bulbs and strips alike
            return (int(rv * 255 * value), int(gv * 255 * value), int(bv * 255 * value))

        def frame_color(slot, phase, wp):
            return light_rgb(slot, phase, wp)

        # Entry: same smooth fade-in Chase uses for its background — every light eases from its
        # PRIOR color to its live rainbow target over ~2 beats, all together, instead of a
        # staggered tier-by-tier cascade sweeping across the stage. The rainbow itself (hue cycle +
        # roaming brightness wave) starts moving immediately at t=0, same as Chase's dots.
        self._stop_drift()
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]
        fade_dur = 0.0 if self._instant else max(1.0, 2.0 * self.tap.beat_seconds)
        if self.drift_amount > 0:
            self._restart_drift()

        phase = 0.0
        prev_t = time.time()
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            if self._color_dirty:
                # A color change was otherwise invisible here: start_h was captured once at
                # scene entry and never re-read, so a swatch press while Rainbow was running had
                # no effect until the scene was re-entered. Re-anchor the traveling hue cycle to
                # the newly picked color instead, no separate crossfade needed — the whole field
                # is already a continuously moving spread of every hue, so an instant re-anchor
                # doesn't read as a harsh solid-color snap the way it would elsewhere.
                start_h, _, _ = colorsys.rgb_to_hsv(*(c / 255 for c in self.live_color))
                self._color_dirty = False
            speed = self.scene_speeds.get('rainbow', 1)
            cycle_s = self.tap.beat_seconds * self.SPEED_RAINBOW[speed]
            now = time.time()
            dt = now - prev_t
            phase = (phase + dt / cycle_s) % 1.0
            prev_t = now

            # Roam speed from the SPEED button: slow button → slow roam, fast button → fast roam.
            # Tempo-scaled like the hue cycle above, so the whole rainbow moves with the music.
            sweep_s = self.tap.beat_seconds * WAVE_ROAM_S[speed]
            wave_pos += wave_dir * dt / sweep_s
            if wave_pos >= 1.0:
                wave_pos = 1.0; wave_dir = -1.0
            elif wave_pos <= 0.0:
                wave_pos = 0.0; wave_dir = 1.0

            e = 1.0 if fade_dur <= 0 else min(1.0, (time.monotonic() - t0) / fade_dur)
            e = e * e * (3 - 2 * e)                 # smoothstep ease for the entry fade
            for i in range(n):
                tr, tg, tb = frame_color(i, phase, wave_pos)
                if e >= 1.0:
                    self._set_slot(i, tr, tg, tb)
                else:
                    dev = self._slots[i][0] if i < len(self._slots) else i
                    pr, pg, pb = prev[dev] if dev < len(prev) else (0, 0, 0)
                    self._set_slot(i, int(pr + (tr - pr) * e),
                                   int(pg + (tg - pg) * e), int(pb + (tb - pb) * e))

            self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider) — was hardcoded RAINBOW_STEP (~8 FPS)

    def _faded_complement(self, base, value=0.40):
        """The secondary (background) tint for split & checkers: the complement of `base`
        (opposite hue on the color wheel) faded hard toward a dim white, so it reads as a soft
        tint of the opposite color rather than a saturated clash. Greyscale input → dim white.
        The soft tint is then rescaled to `value` (default 40%) so the secondary reads dimmer
        than the full-bright primary — more contrast, and it scales with the min thumb like the
        rest of the band."""
        r, g, b = base
        h, s, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        cr, cg, cb = colorsys.hsv_to_rgb((h + 0.5) % 1.0, s, 1.0)   # complement at full value
        FADE = 0.50             # pull 50% toward dim white (was 0.75 — read too close to plain
                                 # white/off-white; still softened, but the complement hue reads
                                 # clearly now) — shared by Split and Checkers
        DIM_WHITE = 175        # dim-white target the complement fades into
        mixed = [c * 255 * (1 - FADE) + DIM_WHITE * FADE for c in (cr, cg, cb)]
        m = max(mixed) or 1.0
        scale = (value * 255.0) / m   # rescale the soft tint down to the target value, hue preserved
        return tuple(int(c * scale) for c in mixed)

    def _checkers_entry(self, ordered_devs, slot_parity, r, g, b, sec):
        """Entry for Checkers: reveal the board as a beat-synced device sweep. A STRIP starts its
        own reveal at t=0 (all strips together), segments fanning out down its own line, instead
        of waiting on its device-index turn in the bulb sweep — matching _location_entry /
        _repaint_or_sweep. Each slot lands directly on its final alternating color (primary or
        faded complement), so no cell is painted twice. Honors hold/preview (_instant skips the
        waits). Returns False if interrupted."""
        base_step_beats = self._rollout_step_beats()
        bulb_devs = [d for d in ordered_devs if len(self._cell_slots(d)) <= 1]
        strip_devs = [d for d in ordered_devs if len(self._cell_slots(d)) > 1]
        sched, _ = self._flyby_slots(bulb_devs, base_step_beats)
        beat_s = self.tap.beat_seconds
        for dev in strip_devs:
            slots = self._cell_slots(dev)
            strip_t = max(0.03, self._strip_reveal_beats(len(slots), base_step_beats) * beat_s)
            for j, slot in enumerate(slots):
                sched.append((strip_t * j / len(slots), slot))
        sched.sort(key=lambda e: e[0])
        t0 = time.monotonic()
        for off, slot in sched:
            if self._tls.stop.is_set():
                return False
            if not self._instant:
                dt = off - (time.monotonic() - t0)
                if dt > 0:
                    self._tls.stop.wait(dt)
                    if self._tls.stop.is_set():
                        return False
            if slot_parity.get(slot, 0) == 0:
                self._set_slot(slot, r, g, b)
            else:
                self._set_slot(slot, *sec)
        return True

    def _checkers_loop(self, r, g, b):
        if self._multi_row():
            # True checkerboard: primary / faded-complement by (row + col) parity, swapping each
            # 2-beat cycle. Uses slot rows so strip segments alternate within the strip.
            rows = self._rows_slots()
            C = self._cols()
            group_a, group_b = [], []
            for ri, row in enumerate(rows):
                for ci, slot in enumerate(row):
                    (group_a if (ri + ci) % 2 == 0 else group_b).append(slot)
            r, g, b = self.staged_color
            sec = self._faded_complement((r, g, b))
            # Entry: sweep device-columns, revealing each slot's final alternating color as it lands.
            dev_rows = self._rows()
            slot_parity = {}
            for slot in group_a: slot_parity[slot] = 0
            for slot in group_b: slot_parity[slot] = 1
            cols = list(range(C))[::random.choice([1, -1])]
            # Column sweep order in DEVICE space — _checkers_entry expands each device to its
            # slots itself, sweeping a strip's segments within the device's single step.
            ordered_devs = [drow[ci] for ci in cols for drow in dev_rows if ci < len(drow)]
            if not self._checkers_entry(ordered_devs, slot_parity, r, g, b, sec):
                return
            phase = -1
            swap_t = time.time()
            while not self._tls.stop.is_set() and self._is_current():
                speed = self.scene_speeds.get('checkers', 1)
                beat_s = self.tap.beat_seconds * self.SPEED_BEATS[speed]
                bi = self._beat_index(beat_s)
                if bi != phase:                 # new beat → swap groups (refresh color each 2 beats)
                    phase = bi
                    swap_t = time.time()
                    if phase % 2 == 0:
                        r, g, b = self.live_color
                sec = self._faded_complement((r, g, b))
                # Colored group holds a constant brightness; the complement (white) group flashes on
                # the swap and decays to the floor over the beat — accentuating each beat. The flash
                # peaks at 70%, not full: near-white drives all three RGB channels, so at 100% it
                # visibly outshone the colored cells.
                prim, comp = (group_a, group_b) if phase % 2 == 0 else (group_b, group_a)
                for slot in prim:
                    self._set_slot(slot, r, g, b)
                frac = self._saw_frac(swap_t, beat_s, time.time())
                for slot in comp:
                    self._set_slot_env(slot, sec[0], sec[1], sec[2], frac, peak=0.70)
                self._tls.stop.wait(self._frame_wait_dt())
            return

        # 1–2 row: even/odd slot positions alternate, strip segments counted individually.
        # _cell_slots (not _dev_slot_list): a per-segment strip's placed cell contributes its OWN
        # one segment slot at that cell's stage position, instead of the whole device dumping all
        # its segments, in segment order, at wherever the anchor cell falls in front/back.
        front = self._front(); back = self._back()
        all_slots = [s for dev in (back + front) for s in self._cell_slots(dev)]
        even_slots = all_slots[0::2]
        odd_slots  = all_slots[1::2]
        r, g, b = self.staged_color
        sec = self._faded_complement((r, g, b))
        # Entry: sweep device-columns, each slot reveals its final alternating color.
        slot_parity = {}
        for slot in even_slots: slot_parity[slot] = 0
        for slot in odd_slots:  slot_parity[slot] = 1
        if back:
            col_devs = [[back[i], front[i]] for i in range(min(len(back), len(front)))]
        else:
            col_devs = [[i] for i in front]
        col_devs = col_devs[::random.choice([1, -1])]
        ordered_devs = [dev for col in col_devs for dev in col]
        if not self._checkers_entry(ordered_devs, slot_parity, r, g, b, sec):
            return
        phase = -1
        swap_t = time.time()
        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('checkers', 1)
            beat_s = self.tap.beat_seconds * self.SPEED_BEATS[speed]
            bi = self._beat_index(beat_s)
            if bi != phase:                     # new beat → swap groups (refresh color each 2 beats)
                phase = bi
                swap_t = time.time()
                if phase % 2 == 0:
                    r, g, b = self.live_color
            sec = self._faded_complement((r, g, b))
            prim, comp = (even_slots, odd_slots) if phase % 2 == 0 else (odd_slots, even_slots)
            for slot in prim:
                self._set_slot(slot, r, g, b)
            frac = self._saw_frac(swap_t, beat_s, time.time())
            for slot in comp:
                self._set_slot_env(slot, sec[0], sec[1], sec[2], frac, peak=0.70)   # white caps at 70% (see multi-row note)
            self._tls.stop.wait(self._frame_wait_dt())

    def _split_corner_track(self, prev=None):
        """A boustrophedon ("U-turn") track over the stage starting from a random corner.
        Two rows → snake one row then the other in the opposite direction (e.g. front L→R,
        back R→L), one of the 4 corner orientations; one row → either end. The color fills
        along this track and recedes back along it, so a 2×4 reads e.g. 5-8,4-1 then 1-4,8-5.
        `prev` (the last track) is excluded so two consecutive cycles never start at the same
        corner.

        Returns SLOT indices, not device indices. Every strip is expanded into the track BEFORE
        any reversal — that ordering is the whole point. This used to hand back a DEVICE track
        which _split_loop expanded afterwards, so a right-to-left leg visited the devices 4,3,2,1
        but still walked each strip's own segments near-end-first. On a row of ropes that means
        the wipe reaches the far end of a strip and then jumps back to its near end to start the
        next one: the color crosses one boundary smoothly and the next one backwards, which is
        the 2026-09-07 report ("spreads the color from one rope to another the correct way
        sometimes, but not when the color is going the other way"). Reversing the already-flat
        slot list instead makes a leg run backwards THROUGH each strip as well as between them,
        so the color travels the row continuously in both directions."""
        def exp(devs):
            if not self._strip_indices:
                return list(devs)
            return [s for dev in devs for s in self._cell_slots(dev)]

        if self._multi_row():
            # One continuous boustrophedon snake over ALL rows. The primary fills along it and
            # recedes back (the ping-pong in _split_loop is unchanged); the faded complement fills
            # behind. Four corner orientations so consecutive cycles start at different corners.
            rows = [exp(row) for row in self._rows()]

            def snake(rows_order, flip_first):
                out = []
                for ri, row in enumerate(rows_order):
                    out += row if ((ri % 2 == 0) != flip_first) else row[::-1]
                return out

            rev = list(reversed(rows))
            tracks = [snake(rows, False), snake(rows, True), snake(rev, False), snake(rev, True)]
            tracks = [t for t in tracks if t]
            if prev and tracks:
                tracks = [t for t in tracks if t[0] != prev[0]] or tracks
            return random.choice(tracks) if tracks else []

        front = exp(self._front())
        back  = exp(self._back())
        if back:
            tracks = [
                front + back[::-1],     # front-left  start (e.g. 5-8, 4-1)
                front[::-1] + back,     # front-right start (e.g. 8-5, 1-4)
                back + front[::-1],     # back-left   start (e.g. 1-4, 8-5)
                back[::-1] + front,     # back-right  start (e.g. 4-1, 5-8)
            ]
        else:
            # One row only: use it directly (don't duplicate indices — they'd overwrite each
            # other each frame). Either end so it can start from either corner.
            tracks = [front, front[::-1]]
        if prev:
            tracks = [t for t in tracks if t[0] != prev[0]] or tracks   # never repeat the start corner
        return random.choice(tracks)

    def _split_loop(self, r, g, b):
        """Boustrophedon color wipe. The steady-state ping-pong is the ORIGINAL, unchanged
        per-light model (a strip's segments are individual positions in the wave, same as
        before) — only the ENTRY rollout is device-paced (_flyby_slots, same helper
        _checkers_entry/_location_entry already use elsewhere): a strip flies by in one
        device-step, its segments revealed at sub-step offsets, instead of costing one step
        per segment — so the NEXT device's entry starts one bulb-length later, not one whole
        strip later. Simpler alternatives that also tried to slow/rebalance the ongoing wipe's
        pace (see git history) made it in various ways glitchy/unpredictable; this is the
        minimal fix for the one actual complaint (rollout blocking on the next device)."""
        def _devs_of(slot_track):
            """The devices the track visits, in first-appearance order — the entry rollout below
            still paces by DEVICE turn (a strip flies by in one step). Derived from the slot track
            rather than kept alongside it, so there is exactly one source of truth for direction."""
            out, seen = [], set()
            for s in slot_track:
                d = self._slots[s][0] if s < len(self._slots) else s
                if d not in seen:
                    seen.add(d)
                    out.append(d)
            return out

        all_lights = self._split_corner_track()
        dev_track = _devs_of(all_lights)
        n = len(all_lights)
        if n == 0:
            return
        period = 2 * n
        rv, gv, bv = self.live_color

        # Per-slot secondary color (the faded complement). A slot's secondary only updates when the
        # primary wave overwrites it — so when the primary color changes, slots currently showing
        # secondary keep their OLD complement until the new primary actually sweeps over them.
        bulb_sec = {idx: self._faded_complement((rv, gv, bv)) for idx in all_lights}
        # Secondary brightness aging (2026-09 request): a segment's faded-complement background
        # starts DIM right when the wipe front passes it (reverting it from primary) and brightens
        # gradually over SPLIT_SEC_RAMP_BEATS the longer it then sits untouched, instead of a flat
        # value — reads as a subtle "coming alive" glow rather than a static backdrop. Only
        # recomputed _faded_complement while a slot is actively ramping (bulb_dim_since holds an
        # entry); once the ramp finishes the entry is dropped and the slot falls back to the
        # cheap cached bulb_sec lookup exactly as before this feature, same cost as today at
        # steady state.
        bulb_sec_base = dict.fromkeys(all_lights, (rv, gv, bv))  # base color each secondary fades from
        bulb_dim_since = {}                        # idx -> time.time() a slot last became secondary
        was_secondary = dict.fromkeys(all_lights, False)   # this slot's classification last frame
        SPLIT_SEC_VALUE = 0.40      # steady-state ceiling — same flat value _faded_complement used
        SPLIT_SEC_FLOOR = 0.15      # fresh-secondary floor, right as the front passes
        SPLIT_SEC_RAMP_BEATS = 4.0  # beats to climb from floor to ceiling

        # Entry rollout: sweep primary color across the DEVICE track before starting ping-pong —
        # bulbs stagger by device turn (_flyby_slots); every strip starts revealing its own
        # segments at t=0, the same instant the bulb cascade starts, instead of costing one step
        # per segment or waiting on its device-index turn (matches _location_entry).
        base_step_beats = self._rollout_step_beats()
        bulb_devs = [d for d in dev_track if len(self._cell_slots(d)) <= 1]
        strip_devs = [d for d in dev_track if len(self._cell_slots(d)) > 1]
        sched, _ = self._flyby_slots(bulb_devs, base_step_beats)
        beat_s = self.tap.beat_seconds
        # A strip's own segments reveal in the order THIS track walks them, not always near-end
        # first — otherwise a right-to-left cycle's entry ran every strip left-to-right internally,
        # the same backwards-at-the-boundary look the steady-state wave had.
        track_pos = {slot: i for i, slot in enumerate(all_lights)}
        for dev in strip_devs:
            slots = sorted(self._cell_slots(dev), key=lambda s: track_pos.get(s, 0))
            strip_t = max(0.03, self._strip_reveal_beats(len(slots), base_step_beats) * beat_s)
            for j, slot in enumerate(slots):
                sched.append((strip_t * j / len(slots), slot))
        sched.sort(key=lambda e: e[0])
        t0 = time.monotonic()
        for off, slot in sched:
            if self._tls.stop.is_set():
                return
            if not self._instant:
                dt = off - (time.monotonic() - t0)
                if dt > 0:
                    self._tls.stop.wait(dt)
                    if self._tls.stop.is_set():
                        return
            self._set_slot(slot, rv, gv, bv)

        pos_f = float(n)   # continuous position, starts at full-color (== old step=n)
        prev_cyc = pos_f % period
        prev_t = time.time()

        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('split', 1)
            # Size-aware: the wave still advances one slot/step, but the step ticks at a faster beat
            # fraction on big rigs (power-of-2 tier) so a full ping-pong stays ~the same duration at
            # 8 or 100 slots. Floor keeps it from outrunning the send cap. ≤15 slots → unchanged.
            beat_s = max(0.03, self.tap.beat_seconds * self.SPEED_SPLIT[speed] / self._speed_tier(n))

            now = time.time()
            dt = now - prev_t
            prev_t = now
            pos_f += dt / beat_s   # continuous "steps" per beat_s seconds — same wall-clock rate as before

            cyc = pos_f % period
            # At each full-cycle boundary (all dim): pick up the new color AND re-pick the
            # starting corner, so every cycle the U-turn can begin at a different corner.
            if cyc < prev_cyc:
                rv, gv, bv = self._live_color_eased()
                all_lights = self._split_corner_track(prev=all_lights)
                dev_track = _devs_of(all_lights)
                n = len(all_lights)
                period = 2 * n
                # Do NOT reset bulb_sec here: every slot is currently showing the OLD secondary
                # (a full rollout+rollback just completed), and it must keep showing it until the
                # NEW primary's own rollout physically sweeps that slot (line below, j < b_int) —
                # not the instant this new cycle starts. setdefault only seeds slots with no entry
                # yet; bulb_sec is keyed by physical light index, which _split_corner_track just
                # reorders, so existing entries stay valid across the re-pick.
                for idx in all_lights:
                    bulb_sec.setdefault(idx, self._faded_complement((rv, gv, bv)))
                    bulb_sec_base.setdefault(idx, (rv, gv, bv))
                cyc = pos_f % period
            prev_cyc = cyc

            boundary = cyc if cyc <= n else period - cyc
            sec = self._faded_complement((rv, gv, bv))   # complement of the CURRENT primary
            b_int = int(boundary)
            b_frac = boundary - b_int

            ramp_s = SPLIT_SEC_RAMP_BEATS * max(0.05, self.tap.beat_seconds)
            for j, light_idx in enumerate(all_lights):
                is_secondary_now = j > b_int
                if is_secondary_now and not was_secondary.get(light_idx, False):
                    bulb_dim_since[light_idx] = now   # just reverted — start the aging clock fresh
                was_secondary[light_idx] = is_secondary_now

                if j < b_int:
                    if n - j > 0:
                        # Freshness = time since the wipe front passed this slot (cyc==j) over how long
                        # it stays primary before the returning front reverts it (cyc==2n-j): a comet
                        # trail brightest just behind the front, decaying to the floor by revert.
                        frac = 1.0 - (cyc - j) / (2.0 * (n - j))
                        self._set_slot_env(light_idx, rv, gv, bv, frac)
                    else:
                        self._set_slot(light_idx, rv, gv, bv)
                    bulb_sec[light_idx] = sec   # overwritten by primary → adopt new complement
                    bulb_sec_base[light_idx] = (rv, gv, bv)
                elif j == b_int:
                    # Anti-alias the wipe edge: blend primary/secondary by the fractional position
                    # instead of a hard per-segment snap — this is what makes the wipe glide.
                    s_r, s_g, s_b = bulb_sec.get(light_idx, sec)
                    self._set_slot(light_idx,
                        int(s_r + (rv - s_r) * b_frac),
                        int(s_g + (gv - s_g) * b_frac),
                        int(s_b + (bv - s_b) * b_frac))
                else:
                    since = bulb_dim_since.get(light_idx)
                    if since is not None:
                        age = now - since
                        if age < ramp_s:
                            value = SPLIT_SEC_FLOOR + (SPLIT_SEC_VALUE - SPLIT_SEC_FLOOR) * (age / ramp_s)
                            base = bulb_sec_base.get(light_idx, (rv, gv, bv))
                            bulb_sec[light_idx] = self._faded_complement(base, value=value)
                        else:
                            del bulb_dim_since[light_idx]   # ramp done — cached bulb_sec is final
                    self._set_slot(light_idx, *bulb_sec.get(light_idx, sec))

            self._tls.stop.wait(self._frame_wait_dt())

    def _pulse_loop(self, r, g, b):
        # Authored so that through a FULL-range brightness window (bri_min=0, bri_max=1) the lights
        # swing 10%→40% — deliberately dimmer than every other scene. At the default window
        # _bri_apply's bulb path is an identity map (BRI_REF_MIN=0.05, thumbs at 0/1), so the
        # authored v IS the displayed percentage.
        MIN_V = 0.15   # floor of the steady pulse oscillation at full range — bumped from 0.10
                       # 2026-09-02 (user report: bulbs read as "seemingly zero" at the old floor)
        MAX_V = 0.40   # ceiling of the steady pulse oscillation at full range
        n = self._n()
        phase = 0.0
        prev_t = time.time()
        # Mid-scene color change: fade smoothly from whatever color is ACTUALLY on screen right now
        # (which may be mid-drift, e.g. red drifted to blue) to the new color — every light moves
        # together, no per-light stagger, since Pulse breathes in sync and has no spatial story to
        # tell. cfade_from is None except while a fade is in flight. Two earlier attempts at this
        # both anchored on self._prev_staged (the OLD AUTHORED primary, e.g. "red") instead of the
        # actual live/drifted color ("blue") — so the fade visibly snapped BACK to red for an
        # instant before easing to the new color. self._prev_live (set in _update_staged_color,
        # captured before live_color is overwritten) is the fix: the true on-screen color.
        cfade_from, cfade_t0 = None, 0.0
        def _begin_fade(frm):
            nonlocal cfade_from, cfade_t0
            cfade_from, cfade_t0 = frm, time.time()
        # Cinematic entry: melt the prior stage into Pulse's phase-0 (full-bright) frame over ~2 beats,
        # like Ocean/Rainbow, instead of snapping the new color on. Honors hold/preview (_instant snaps).
        # _crossfade_in is bulb-only and BLOCKS for the full ~2 beats — a strip would otherwise sit
        # completely frozen on its prior color for that whole window, then jump instantly the moment
        # the block returns. Run a short-lived companion thread that fades the strips' own prior color
        # toward the same target over the same window, concurrently with the blocking bulb fade.
        rv0, gv0, bv0 = self.live_color
        target = [(max(1, int(rv0 * MAX_V)), max(1, int(gv0 * MAX_V)), max(1, int(bv0 * MAX_V)))] * n
        # Flat wall-clock fade-in duration (not tempo-scaled beats like the rest of the scene's
        # steady-state timing). History: 2 beats -> 4s (dominant-color-hold tried & reverted) ->
        # settled back to 2s once the real strip-flattening bug was fixed (2026-08-26).
        PULSE_ENTRY_FADE_S = 2.0
        entry_dur = 0.0 if self._instant else PULSE_ENTRY_FADE_S
        entry_beats = entry_dur / max(0.05, self.tap.beat_seconds)
        if entry_dur > 0 and self._strip_indices:
            # PER-SEGMENT hold, not per-device: the previous version keyed strip_prev by DEVICE
            # and read only ONE representative "anchor" slot's color (_dev_anchor, picked for the
            # UI square) per whole strip, then FLOODED the entire physical strip with that single
            # color via _set_light — so a strip showing, say, Checkers' alternating red/white
            # pattern collapsed to one flat color (whichever the anchor segment happened to be)
            # on the very first frame, before any fade had even progressed. That flattening is
            # what looked like "everything snaps to white instantly, then fades to red" (user
            # report 2026-08-26). Now every segment keeps and fades its OWN true prior color via
            # _set_slot, exactly like the bulb crossfade above.
            strip_prev = {slot: self._strip_raw_buf.get(slot, (0, 0, 0, False))[:3]
                          for dev in self._strip_indices for slot in self._dev_slot_list(dev)}
            tr, tg, tb = target[0]
            fade_t0 = time.time()
            my_stop = self._tls.stop   # this spawns its own raw thread below, which never runs
                                  # through _start()'s _runner — thread-locals don't inherit
                                  # across threads, so self._tls.stop would be unset there; close
                                  # over this generation's Event explicitly instead.

            def _strip_entry_fade():
                while not my_stop.is_set() and time.time() - fade_t0 < entry_dur:
                    e = min(1.0, (time.time() - fade_t0) / entry_dur)
                    e = e * e * (3 - 2 * e)
                    for slot, (pr, pg, pb) in strip_prev.items():
                        self._set_slot(slot, int(pr + (tr - pr) * e), int(pg + (tg - pg) * e),
                                        int(pb + (tb - pb) * e))
                    time.sleep(0.03)

            threading.Thread(target=_strip_entry_fade, daemon=True).start()
        # _crossfade_in BLOCKS for the whole window, so this is also how long the pulse thread
        # takes to reach its steady loop — it bails on _stop / scene supersession, so an impatient
        # scene change still cuts straight through.
        self._crossfade_in(target, beats=entry_beats)
        if self._tls.stop.is_set():
            return
        prev_t = time.time()   # restart the clock after the fade so phase advances from 0 cleanly
        while not self._tls.stop.is_set() and self._is_current():
            now = time.time()
            speed = self.scene_speeds.get('pulse', 1)
            beat_s = self.tap.beat_seconds * self.SPEED_PULSE[speed]
            phase = (phase + (now - prev_t) / beat_s) % 1.0
            prev_t = now
            if self._color_dirty:
                _begin_fade(self._prev_live if self._prev_live is not None else self.live_color)
                self._color_dirty = False
            rv, gv, bv = self.live_color
            # +cos so phase 0 starts at MAX and pulses down, not up from the floor — exactly where
            # _crossfade_in just landed the stage, so the entry is continuous by construction. (The
            # old post-fade "ease from incoming stage brightness" ramp predated the crossfade and
            # yanked brightness back down to a pre-fade snapshot — the startup glitch.)
            v = MIN_V + (MAX_V - MIN_V) * (0.5 + 0.5 * math.cos(2 * math.pi * phase))
            if cfade_from is not None:
                fade_dur = max(0.25, beat_s)
                frac = min(1.0, (now - cfade_t0) / fade_dur)
                frac = frac * frac * (3 - 2 * frac)   # smoothstep — eases in/out instead of linear
                fr, fg, fb = cfade_from
                cr = fr + (rv - fr) * frac
                cg = fg + (gv - fg) * frac
                cb = fb + (bv - fb) * frac
                for i in range(n):
                    self._set_light(i, max(1, int(cr * v)), max(1, int(cg * v)), max(1, int(cb * v)))
                if frac >= 1.0:
                    cfade_from = None
            else:
                for i in range(n):
                    self._set_light(i, max(1, int(rv * v)), max(1, int(gv * v)), max(1, int(bv * v)))
            self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider); driver has its own hardcoded rate cap

    @staticmethod
    def _disperse(dots, L):
        """Bounce dots apart: on a length-L loop, if two neighbours close to within min_gap, reverse
        whichever is heading toward the other. Keeps Chase dots naturally spread instead of clumping,
        and re-spaces them at the lap seam (the old random reverse). No-op for a single dot.
        `dots` is a list of [position, direction] pairs, mutated in place."""
        D = len(dots)
        if D < 2 or L <= 0:
            return
        min_gap = max(1, L // (2 * D))
        order = sorted(range(D), key=lambda k: dots[k][0])
        for ai in range(D):
            a = dots[order[ai]]
            b = dots[order[(ai + 1) % D]]
            gap = (b[0] - a[0]) % L
            if gap < min_gap:
                if a[1] > 0:   # the trailing dot is closing in → send it back
                    a[1] = -1
                if b[1] < 0:   # the leading dot is backing into it → send it forward
                    b[1] = 1

    TAIL_LEN   = 5      # cells behind a dot's head that still glow (comet tail length)
    TAIL_DECAY = 0.55   # per-cell brightness falloff along the tail

    CHASE_STRIP_BLOB_LEN = 2.0   # full-bright core width (cells) — a short blob, not a one-sided tail
    CHASE_STRIP_EDGE_W   = 2.0   # soft falloff on BOTH sides (sparkle-style symmetric smoothstep edge)

    def _chase_loop(self, r, g, b):
        # BULBS: a bright DOT runs over a dim 30%-floor background with a decaying COMET TAIL behind
        # it. The dot color tracks live_color (picks up drift/color changes) and is value-maxed to
        # FULL brightness so it's always a crisp point regardless of how dim the chosen color is. The
        # head position is continuous (interpolated between beat steps via _beat_frac), so motion
        # glides instead of jumping cell-to-cell. Dot COUNT scales with the total light count (N//8 +
        # 1, no cap); dots stay spread via proximity repulsion (_disperse) as a floor, PLUS per-dot
        # random speed jitter and an occasional random direction flip, so multi-dot tracks don't settle
        # into a fixed bouncing pattern. ON ENTRY the dots START CHASING IMMEDIATELY while the non-dot
        # cells fade from their prior color down to the floor over ~2 beats.
        #
        # STRIPS run a DIFFERENT, dedicated model (see _chase_strip_blobs below): short soft-edged
        # "blobs" — like a shorter Sparkle band — that drift continuously and re-pick a random direction
        # (and speed) every ~0.4-1.6s, independent of the beat grid and independent of each other, so
        # multiple blobs on one strip don't bounce in a predictable mirrored pattern the way the bulb
        # dot model would. Strip segments still fade in from their own prior buffered color (not an
        # instant blackout), using the SAME fade_dur/entry curve as the bulbs below.
        disabled = {i for i, ip in enumerate(self.light_map) if ip is None} if self.light_map else set()

        def floor_rgb():
            """The 30%-ish background floor of the CURRENT live color at the CURRENT chase speed."""
            r, g, b = self._live_color_eased()
            bg = max(self.SPEED_CHASE_MIN[self.scene_speeds.get('chase', 1)], self.BRI_REF_MIN)
            return int(r * bg), int(g * bg), int(b * bg)

        def dot_rgb():
            """The crisp full-brightness dot color (value-maxed live color)."""
            r, g, b = self._live_color_eased()
            m = max(r, g, b)
            if m <= 0:
                return r, g, b
            hs = 255.0 / m
            return int(r * hs), int(g * hs), int(b * hs)

        # Bulb tracks in SLOT space, STRIPS EXCLUDED — each strip runs as its OWN track below so it
        # chases from t=0 (concurrent with the stage), instead of only lighting when the shared snake
        # reaches it. 3–4 rows ride one boustrophedon snake; 1–2 rows use per-row/perimeter tracks.
        # A per-segment ("Strip" unchecked) strip is ALSO excluded here and gets its own single track
        # below (built in wire/segment order via _dev_slot_list, not split across the front/back
        # tracks by _cell_slots) — its 15 segments are one continuous physical LED run, and giving
        # its back-placed and front-placed segments to two INDEPENDENTLY-animated tracks put two
        # unrelated dot/tail chases driving adjacent physical LEDs, which read as a jumpy glitch
        # right where the wire crosses from back to front placement (confirmed on hardware; see
        # git history — the _cell_slots-per-track version tried first).
        def _expand_devs(devs):
            return [s for dev in devs
                    if dev not in self._comet_strip_indices and dev not in self._per_seg_dev_cells
                    for s in self._dev_slot_list(dev)]

        if self._multi_row():
            snake = []
            for ri, row in enumerate(self._rows()):
                cells = [i for i in row
                         if i not in self._comet_strip_indices and i not in self._per_seg_dev_cells]
                expanded = [s for dev in cells for s in self._dev_slot_list(dev)]
                snake += expanded if ri % 2 == 0 else expanded[::-1]
            tracks = [snake]
        elif self._two_rows():
            tracks = [_expand_devs(self._front()), _expand_devs(self._back())]
        else:
            tracks = [_expand_devs(self._front() + self._back()[::-1])]

        # Each per-segment strip rides its OWN track, in wire order, concurrent with the bulb
        # tracks above (same "chases from t=0" treatment continuous strips get via strip_blobs).
        for dev in self._per_seg_dev_cells:
            if dev in disabled:
                continue
            segs = self._dev_slot_list(dev)
            if segs:
                tracks.append(segs)

        tracks = [t for t in tracks if t]
        live_comet_strips = self._comet_strip_indices - disabled
        if not tracks and not live_comet_strips:
            return
        seen = set()
        for t in tracks:
            seen.update(t)
        n_all = len(seen)
        # Comet strips animate via strip_blobs below, not the seen/off-stage blanking loop just
        # below this — excluding them here would hard-cut them to black for one frame before their
        # own fade-in ever runs (see strip_blobs' entry-fade use of strip_prev).
        for dev in live_comet_strips:
            seen.update(self._dev_slot_list(dev))

        # Dot count scales with the TOTAL light count (N//8 + 1, no cap), distributed across the
        # tracks in proportion to their length (≥1 each). Each track (incl. every strip) gets its OWN
        # random rotation offset and each dot a RANDOM direction AND speed jitter, so no two tracks
        # (or dots) run in lockstep. [pos, dir, speed_mult] — speed_mult is re-rolled on every beat
        # step and a small per-beat chance flips direction outright, on top of _disperse's collision
        # floor, so multi-dot tracks don't settle into a fixed bouncing pattern.
        total = n_all // 8 + 1
        dots = []
        for track in tracks:
            Dt = min(len(track), max(1, round(total * len(track) / max(1, n_all))))
            off = random.randrange(len(track))
            dots.append([[((len(track) * k) // Dt + off) % len(track), random.choice([1, -1]),
                          random.uniform(0.75, 1.25)] for k in range(Dt)])
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]
        # strip_prev holds each segment's RAW (pre-window) prior target, not the windowed _strip_buf
        # value — blending raw-with-raw and letting _set_slot's single _bri_apply window the result
        # is what avoids double-windowing (and the visible rollout dip that caused).
        strip_prev = {s: self._strip_raw_buf.get(s, (0, 0, 0, False))[:3]
                      for dev in self._comet_strip_indices for s in self._dev_slot_list(dev)}
        # Per-slot hue jitter — Chase was otherwise the exact same single color (floor, tail, and
        # dot alike) everywhere, which read as flat compared to every other scene. Each slot keeps
        # a fixed random UNIT direction (picked once, so a given cell's tint doesn't change scene-
        # to-scene-frame), scaled live each frame by Color Drift like every other scene's variance
        # knob — small even at drift 0 so it's never perfectly flat. History: 0.06 -> 0.18 in
        # 2026-08 (tripled on request, to match the Sparkle of the day, which back then stacked a
        # wide per-comet hue offset on top of this same jitter). Sparkle has since been rewritten
        # without that comet offset, and 0.18 read as too much color spread on Chase specifically
        # — halved to 0.09 (both ends, so the whole drift curve scales down together) on 2026-09-07
        # request, "Chase needs half as much instantaneous color variance."
        CHASE_HUE_VARIANCE_BASE, CHASE_HUE_VARIANCE_MAX = 0.01, 0.09
        slot_hue_unit = {s: random.uniform(-1.0, 1.0) for s in range(len(self._slots))}
        for slot in range(len(self._slots)):
            if slot not in seen:
                self._set_slot(slot, 0, 0, 0, False)   # off-stage cells stay dark

        # Strip blobs: short, soft-edged (both sides), continuously-positioned, each independently
        # re-picking a random direction/speed on its own timer — see class docstring above.
        # Per-segment ("Strip" unchecked) devices are excluded — their segments already ride the
        # normal position-based dot chase above via _comet_strip_indices, like independent bulbs.
        strip_blobs = {}
        for dev in self._comet_strip_indices:
            if dev in disabled:
                continue
            slots_d = self._dev_slot_list(dev)
            if not slots_d:
                continue
            nb = max(1, len(slots_d) // 6)
            now_m = time.monotonic()
            smult = self.SPEED_CHASE_STRIP[self.scene_speeds.get('chase', 1)]
            blobs = [{"pos": random.uniform(0, len(slots_d)), "dir": random.choice((1, -1)),
                      "speed": random.uniform(2.5 * smult, 5.0 * smult),
                      "next_turn": now_m + random.uniform(0.4, 1.6)}
                     for _ in range(nb)]
            strip_blobs[dev] = {"slots": slots_d, "blobs": blobs}

        # Per-segment strip cells ride the SAME dot/tail math as bulbs above (each cell is its own
        # track slot), but their color still lands on the strip via the razer flush loop's own
        # independent ~40Hz sample — same producer/consumer beat as Ocean had (see ocean/
        # _ocean_thread's _strip_v_ema comment): the tail's continuously-changing per-frame factor
        # beats against that independent sample rate and reads as a glitchy strobe pulse instead of
        # a smooth chase, especially over the strip's wider dynamic range. Same fix: a short EMA on
        # these slots' color before it's sent, settling to the true target in ~STRIP_BRI_TAU.
        strip_cell_slots = set(self._per_seg_cell_slot.values())
        _strip_c_ema = {}
        STRIP_BRI_TAU = 0.18

        def _set_track_slot(slot, r, g, b):
            if slot not in strip_cell_slots:
                self._set_slot(slot, r, g, b)
                return
            pr, pg, pb = _strip_c_ema.get(slot, (r, g, b))
            alpha = min(1.0, (dt / STRIP_BRI_TAU) * 3.0) if dt > 0 else 1.0
            nr = pr + (r - pr) * alpha
            ng = pg + (g - pg) * alpha
            nb = pb + (b - pb) * alpha
            _strip_c_ema[slot] = (nr, ng, nb)
            self._set_slot(slot, int(nr), int(ng), int(nb))

        # 2026-08-27: Chase had the same rollout problem Sparkle did — a fixed fade-in from the
        # prior scene's colors before the dot/tail/floor animation took over (user request, "Chase
        # had the same problem that sparkle had. Just remove the rollout I guess" — mirrors
        # Sparkle's own entry_e_for() fix, which cut its equivalent fade-in the same way).
        # e stays pinned at 1.0 below (fade_dur <= 0), so every `if e < 1.0:` entry-blend branch
        # in this loop is now permanently skipped — the dots/floor/blobs render live from frame one.
        fade_dur = 0.0
        t0 = time.monotonic()
        last_beat = self._beat_index(self.tap.beat_seconds *
                                     self.SPEED_CHASE[self.scene_speeds.get('chase', 1)])
        FLIP_PROB = 0.08   # per-beat chance a dot flips direction on its own (not just on collision)
        prev_t = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            now_m = time.monotonic()
            dt = now_m - prev_t
            prev_t = now_m
            e = 1.0 if fade_dur <= 0 else min(1.0, (now_m - t0) / fade_dur)
            e = e * e * (3 - 2 * e)                 # smoothstep ease for the background fade-in
            hue_variance = CHASE_HUE_VARIANCE_BASE + self.drift_amount * (CHASE_HUE_VARIANCE_MAX - CHASE_HUE_VARIANCE_BASE)
            hr, hg, hb = dot_rgb()
            fr, fg, fb = floor_rgb()
            beat_s = self.tap.beat_seconds * self.SPEED_CHASE[self.scene_speeds.get('chase', 1)]
            frac = self._beat_frac(beat_s)
            for ti, track in enumerate(tracks):
                L = len(track)
                # Continuous head position: glides from d[0] toward d[0]+d[1] over this beat, at the
                # dot's own jittered speed (clamped so a fast dot arrives early and holds, never
                # overshoots past the next beat step).
                heads = [((d[0] + d[1] * min(1.0, frac * d[2])) % L, d[1]) for d in dots[ti]]
                for ci, slot in enumerate(track):
                    dev = self._slots[slot][0] if slot < len(self._slots) else slot
                    factor = 0.0
                    for head, dirn in heads:
                        k = (dirn * (head - ci)) % L   # cells behind this dot's head along its travel
                        if k < self.TAIL_LEN:
                            factor = max(factor, self.TAIL_DECAY ** k)
                    br = fr + (hr - fr) * factor
                    bg = fg + (hg - fg) * factor
                    bb = fb + (hb - fb) * factor
                    if e < 1.0:   # entry: ease from prior color to the floor/dot blend above, so the
                                  # dot itself glides in too instead of snapping straight to full —
                                  # same smoothstep entry rainbow uses, not just the background floor.
                        pr, pg, pb = prev[dev] if dev < len(prev) else (0, 0, 0)
                        br = pr + (br - pr) * e
                        bg = pg + (bg - pg) * e
                        bb = pb + (bb - pb) * e
                    br, bg, bb = self._hue_shift_rgb(int(br), int(bg), int(bb),
                                                      slot_hue_unit.get(slot, 0.0) * hue_variance)
                    _set_track_slot(slot, br, bg, bb)

            smult = self.SPEED_CHASE_STRIP[self.scene_speeds.get('chase', 1)]
            for dev, sb in strip_blobs.items():
                slots_d, blobs = sb["slots"], sb["blobs"]
                L = len(slots_d)
                for blob in blobs:
                    if now_m >= blob["next_turn"]:
                        blob["dir"] = random.choice((1, -1))
                        blob["speed"] = random.uniform(2.5 * smult, 5.0 * smult)
                        # Turn interval scaled by the live beat length (not a fixed wall-clock
                        # range) so the "organic" random re-picks stay tempo-relative instead of
                        # drifting away from the beat as BPM changes. Multiplier range chosen so a
                        # ~120bpm beat (0.5s) reproduces the old 0.4-1.6s wall-clock feel.
                        blob["next_turn"] = now_m + random.uniform(0.8, 3.2) * self.tap.beat_seconds
                    blob["pos"] = (blob["pos"] + blob["dir"] * blob["speed"] * dt) % max(L, 1)
                half = self.CHASE_STRIP_BLOB_LEN / 2.0
                for ci, slot in enumerate(slots_d):
                    best = 0.0
                    for blob in blobs:
                        d = abs(ci - blob["pos"])
                        d = min(d, L - d)
                        if d <= half:
                            f = 1.0
                        elif d <= half + self.CHASE_STRIP_EDGE_W:
                            e2 = 1.0 - (d - half) / self.CHASE_STRIP_EDGE_W
                            f = e2 * e2 * (3 - 2 * e2)   # smoothstep: no corner at the edge
                        else:
                            f = 0.0
                        if f > best:
                            best = f
                    # Author 0..1 (gamma) against the shared full-bright color: blob core -> full,
                    # dim edge -> 5% floor via _bri_apply, and a TRUE gap (no blob) -> on=False so it
                    # goes all the way to black (bypasses the floor).
                    v = best * best
                    cr, cg, cb = hr * v, hg * v, hb * v
                    on = True
                    if e < 1.0:
                        pr, pg, pb = strip_prev.get(slot, (0, 0, 0))
                        cr = pr + (cr - pr) * e
                        cg = pg + (cg - pg) * e
                        cb = pb + (cb - pb) * e
                    elif v <= 0.001:
                        on = False   # true gap → black
                    cr, cg, cb = self._hue_shift_rgb(int(cr), int(cg), int(cb),
                                                      slot_hue_unit.get(slot, 0.0) * hue_variance)
                    self._set_slot(slot, cr, cg, cb, on)

            bi = self._beat_index(beat_s)
            for _ in range(min(4, max(0, bi - last_beat))):   # step on each beat boundary crossed
                for ti, track in enumerate(tracks):
                    for d in dots[ti]:
                        d[0] = (d[0] + d[1]) % len(track)
                        if random.random() < FLIP_PROB:
                            d[1] *= -1
                        d[2] = random.uniform(0.75, 1.25)
                    self._disperse(dots[ti], len(track))
            last_beat = bi
            self._tls.stop.wait(self._frame_wait_dt())

    def _fireworks_loop(self, r, g, b):
        # A blast IGNITES at the dead center of each row and a shockwave races outward to both
        # edges: the middle flashes to full FIRST, then after a short delay each ring out to the
        # rim flashes in turn — a clean center-out explosion. The whole expansion happens in the
        # first ARRIVAL_SPAN of the cycle (a snappy burst), then everything decays toward an ember
        # floor — the core lingers (long decay) while the edges flash and fade fast — until the
        # next blast re-ignites the middle. No previous-blast tail bleeds onto the edges (that used
        # to light the rim up at t=0 and read backwards, edges-first). Distances are normalized per
        # row, so the look is identical on a 2×4, 2×6, or a single row. Within one blast the hue
        # sweeps core→rim by a fixed amount (a fireball gradient even at zero drift); drift widens
        # it. Each blast's start hue rides live_color (chosen color + global drift).
        ARRIVAL_SPAN  = 0.30   # the shockwave reaches the rim by 30% of the cycle → middle-first, short delay to sides
        LINGER_CENTER = 2.0    # center decay length — core fades slowly (sustained bright core)
        LINGER_EDGE   = 0.6    # outer cells decay fast — a quick flash as the shockwave passes
        EXPLODE_FLOOR = 0.30   # cells never fall below this — an always-on ember glow between blasts
        EDGE_MAX      = 1.0    # every bulb peaks at full brightness (no center→edge taper; the center-out timing still reads as a blast)
        BACK_DELAY    = 0.0    # front & back blast together (no trailing offset)
        SWEEP_FIXED   = 0.07   # core→rim hue sweep at drift=0 — outer cells shift further off the core
        SWEEP_DRIFT   = 0.18   # extra core→rim sweep added at full drift
        BLAST_HUE_JITTER = 0.06   # each new blast wobbles off live_color's hue by up to this much

        def _next_blast_color():
            # A small per-blast hue wobble around the live/drifting color — reads as "fireworks in
            # your color" with blast-to-blast variety, not independent random colors.
            rv, gv, bv = self._live_color_eased()
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            h = (h + random.uniform(-BLAST_HUE_JITTER, BLAST_HUE_JITTER)) % 1.0
            nr, ng, nb = colorsys.hsv_to_rgb(h, s, v)
            return (int(nr * 255), int(ng * 255), int(nb * 255))

        self._fw_blast_color = self.live_color   # committed color for the in-flight blast; read by _fireworks_strips too

        disabled = {i for i, ip in enumerate(self.light_map) if ip is None} if self.light_map else set()
        slots = self._slots
        # Fade each strip's prior colors down instead of hard-cutting to black — _strip_reset() used
        # to snap every segment dark at entry, which read as a blackout before comets took over.
        strip_prev_fw = {s: self._strip_raw_buf.get(s, (0, 0, 0, False))[:3]
                         for dev in self._comet_strip_indices for s in self._dev_slot_list(dev)}
        self._fw_entry = {'t0': time.monotonic(), 'prev': strip_prev_fw}
        self._fw_comets = {}   # dev -> comet pool state for _fireworks_strips, fresh each scene entry

        def _dev_of(idx):
            return slots[idx][0] if idx < len(slots) else idx

        if self._multi_row():
            # True 2D blast: one shockwave ignites at the grid's center cell and races outward in
            # both width AND depth (Euclidean radius), so the explosion rings expand across the
            # whole yard. Renders over the SLOT grid (_rows_slots) and measures distance from each
            # slot's real (x, y) (_cell_slot) — so a strip's segments are true cells the shockwave
            # travels through, not one fat flash. With no strip the slots are the floods (byte-for-
            # byte: _cell_slot == the old (col,row), _set_slot delegates to _set_light).
            rows = self._rows_slots()
            R = self.row_layout
            C = self._cols()
            cy = (R - 1) / 2.0
            cx = (C - 1) / 2.0
            # max_d spans ALL slots (floods + strip segments) so the shockwave can reach them.
            # Center stays in device space so a strip on one side can't shift the origin.
            max_d = max((math.hypot(y - cy, x - cx) for x, y in self._slot_xy),
                        default=math.hypot(cy, cx)) or 1.0
            committed = [[None] * len(row) for row in rows]
            stale     = [[True] * len(row) for row in rows]
            prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]

            def _fall2(x, length):
                return 0.0 if x < 0 else max(0.0, 1.0 - x / length)

            phase = 0.0
            prev_t = time.time()
            while not self._tls.stop.is_set() and self._is_current():
                now = time.time()
                speed = self.scene_speeds.get('fireworks', 1)
                spread_s = self.tap.beat_seconds * self.SPEED_EXPLODE[speed]
                phase_prev = phase
                phase = (phase + (now - prev_t) / spread_s) % 1.0
                prev_t = now
                wrapped = phase < phase_prev
                if wrapped:                            # new blast → re-commit from center out
                    self._fw_blast_color = _next_blast_color()
                    for ri in range(len(rows)):
                        for ci in range(len(stale[ri])):
                            if stale[ri][ci]:
                                committed[ri][ci] = self._fw_blast_color
                            stale[ri][ci] = True
                sweep = SWEEP_FIXED + self.drift_amount * SWEEP_DRIFT
                for ri, row in enumerate(rows):
                    for ci, idx in enumerate(row):
                        if _dev_of(idx) in disabled:
                            continue
                        if (idx < len(self._slots) and self._slots[idx][1] != 0
                                and _dev_of(idx) in self._comet_strip_indices):
                            continue   # real strip segment — driven as its own comet (_fireworks_strips)
                        x, y = self._cell_slot(idx)
                        d = math.hypot(y - cy, x - cx) / max_d
                        arrival = d * ARRIVAL_SPAN
                        if stale[ri][ci] and phase >= arrival:
                            committed[ri][ci] = self._fw_blast_color
                            stale[ri][ci] = False
                        cc_col = committed[ri][ci]
                        if cc_col is None:
                            pc = prev[_dev_of(idx)] if _dev_of(idx) < len(prev) else (0, 0, 0)
                            self._set_slot(idx, *pc, on=any(pc))
                            continue
                        base_h, s0, _ = colorsys.rgb_to_hsv(cc_col[0] / 255, cc_col[1] / 255, cc_col[2] / 255)
                        linger = LINGER_EDGE + (LINGER_CENTER - LINGER_EDGE) * (1.0 - d) ** 2
                        inten = _fall2(phase - arrival, linger)
                        cap = 1.0 - (1.0 - EDGE_MAX) * d
                        inten = EXPLODE_FLOOR + (cap - EXPLODE_FLOOR) * inten
                        h = (base_h + sweep * d) % 1.0
                        rr, gg, bb = colorsys.hsv_to_rgb(h, s0, inten)
                        self._set_slot(idx, int(rr * 255), int(gg * 255), int(bb * 255))
                self._fireworks_strips(phase, wrapped)
                self._tls.stop.wait(self._frame_wait_dt())
            return

        # Front/back as SLOT rows so a horizontal strip lengthens its row and the blast travels
        # through its segments; with no strip these are exactly the old _front()/_back() index lists.
        sr = self._rows_slots()
        if len(sr) >= 2:
            back, front = sr[0], sr[-1]
        else:
            front, back = (sr[0] if sr else []), []    # 1-row → single centered blast, no trailing row

        # Per-cell committed base color. A cell stays None (rendered off) until the blast
        # wavefront first reaches it → the first blast spreads onto a dark stage (build-up, no
        # instant ember floor). Each new blast (on phase wrap) re-stales every cell, so the wave
        # re-commits the current live_color from the center outward — drift, and any color change,
        # bloom out of the middle with the blast rather than the whole stage flipping at once; the
        # old color lingers in the ember floor until the front re-reaches each cell.
        committed = [[None] * len(front), [None] * len(back)]
        stale     = [[True] * len(front), [True] * len(back)]
        # Build-up: hold whatever color was already on each light until the first blast reaches it
        # (don't black the edges out before the wave arrives). Snapshot the displayed colors at entry.
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]

        def _fall(x, length):
            return 0.0 if x < 0 else max(0.0, 1.0 - x / length)

        phase = 0.0
        prev_t = time.time()
        while not self._tls.stop.is_set() and self._is_current():
            now = time.time()
            speed = self.scene_speeds.get('fireworks', 1)
            spread_s = self.tap.beat_seconds * self.SPEED_EXPLODE[speed]
            phase_prev = phase
            phase = (phase + (now - prev_t) / spread_s) % 1.0
            prev_t = now
            wrapped = phase < phase_prev   # a new blast ignites at center → re-commit from center out
            if wrapped:
                self._fw_blast_color = _next_blast_color()
                for ri in (0, 1):
                    for ci in range(len(stale[ri])):
                        if stale[ri][ci]:                  # straggler (exact-edge cell) — paint it now
                            committed[ri][ci] = self._fw_blast_color
                        stale[ri][ci] = True               # new blast: re-commit everyone center→out

            sweep = SWEEP_FIXED + self.drift_amount * SWEEP_DRIFT

            for ri, (row, row_phase) in enumerate(((front, phase), (back, (phase - BACK_DELAY) % 1.0))):
                if not row:
                    continue
                # Slot-space center: midpoint of every real rendered x-position in this row (bulbs
                # AND strip segments alike), matching the space `d` below is measured in — a strip's
                # segments don't sit at one representative x (grid-extension marches outward from the
                # mapped cell; per-segment placement scatters them anywhere), so averaging just the
                # device anchors put the blast origin wherever the strip happened to be mapped instead
                # of the row's true visual center.
                row_xs = [self._cell_slot(s)[0] for s in row]
                center_x = (min(row_xs) + max(row_xs)) / 2.0
                max_d = max(abs(x - center_x) for x in row_xs) or 1.0
                for ci, idx in enumerate(row):
                    if _dev_of(idx) in disabled:
                        continue
                    if (idx < len(self._slots) and self._slots[idx][1] != 0
                            and _dev_of(idx) in self._comet_strip_indices):
                        continue   # real strip segment — driven as its own comet (_fireworks_strips)
                    d = abs(self._cell_slot(idx)[0] - center_x) / max_d
                    arrival = d * ARRIVAL_SPAN   # phase at which the shockwave reaches this cell
                    # Commit live_color the moment the shockwave reaches this cell (center→out), so a
                    # color change / drift blooms out of the middle rather than the row flipping at once.
                    if stale[ri][ci] and row_phase >= arrival:
                        committed[ri][ci] = self._fw_blast_color
                        stale[ri][ci] = False
                    cc = committed[ri][ci]
                    if cc is None:
                        # Shockwave hasn't reached it yet → hold the color it already had (build-up).
                        pc = prev[_dev_of(idx)] if _dev_of(idx) < len(prev) else (0, 0, 0)
                        self._set_slot(idx, *pc, on=any(pc))
                        continue
                    base_h, s0, _ = colorsys.rgb_to_hsv(cc[0] / 255, cc[1] / 255, cc[2] / 255)
                    # Each cell PEAKS at full the instant the shockwave reaches it (_fall(0)=1.0), then
                    # decays — the center over a long linger (sustained core), the edges fast (a quick
                    # flash). Before the wave arrives it sits at the ember floor. No previous-blast tail,
                    # so the rim stays dark until the wave gets there → the explosion reads middle-out.
                    linger = LINGER_EDGE + (LINGER_CENTER - LINGER_EDGE) * (1.0 - d) ** 2
                    inten = _fall(row_phase - arrival, linger)
                    cap = 1.0 - (1.0 - EDGE_MAX) * d        # peak tapers center→edge (1.0 … EDGE_MAX)
                    inten = EXPLODE_FLOOR + (cap - EXPLODE_FLOOR) * inten   # floor 30% … cap, never fully dark
                    h = (base_h + sweep * d) % 1.0
                    rr, gg, bb = colorsys.hsv_to_rgb(h, s0, inten)
                    self._set_slot(idx, int(rr * 255), int(gg * 255), int(bb * 255))
            self._fireworks_strips(phase, wrapped)
            self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider); driver has its own hardcoded rate cap

    # Strip comets during Fireworks — an EXTENSION of the bulb shockwave, not an independent pool.
    # Each blast launches ONE comet from the strip's first segment, flying toward the last —
    # phase-locked to the bulbs' ignition. Every comet's head is the scene's live_color with the tail
    # hue sliding off it (span scales with drift), identical for all comets so overlaps never
    # colour-flicker. No flash on the segments: the moving comet is the ONLY light. It flies off
    # the end and the strip goes dark until the next blast — the sparse gaps the prototype locked in.
    # Comet travel speed is now DERIVED per-spawn from the strip length and the actual blast
    # interval (see the spawn site in _fireworks_strips) rather than a fixed random range — this
    # is what guarantees a real dark gap between comets instead of the next one launching before
    # the previous one has crossed the strip.
    # cells of gamma-decaying tail behind each head, by speed tier — longer at Slow (helps fill the
    # frame between the less-frequent blasts) and shorter at Ultra (keeps fast cadence crisp
    # instead of smearing into a blur). Ultra is exactly 1/4 of Slow (user request 2026-08-26: "4x
    # more of them" at Ultra than Slow).
    STRIP_COMET_TAIL_LEN = [12, 9, 6, 3]
    # Fireworks-comet-local entry fade — NOT the generic strip entry-fade window (that one is
    # STRIP_ENTRY_FADE_S at :4941; this used to shadow that exact class attribute name, silently
    # cutting the real generic window from 2.0s to 0.8s everywhere, which was the root cause of
    # Mirror's 3-phase entry glitch — see :4941's comment. Renamed 2026-08-26, value unchanged.
    FIREWORKS_STRIP_ENTRY_FADE_S = 0.8   # strip's prior colors fade to dark over this long at scene entry

    def _fireworks_strips(self, phase, wrapped):
        """Drive each mapped strip as a shockwave-triggered comet cascade (see class comment above).
        `phase` is the blast cycle position [0,1) from the bulb loop and `wrapped` is True on the frame
        a new blast ignites. Each strip launches one first-to-last comet per blast; the spawn flag
        clears on `wrapped` so the strip fires again on the next blast. Renders through
        _set_slot so brightness (_bri_apply), highlight and the UI mirror still apply. State lives in
        self._fw_comets (dev -> pool), reset fresh each scene entry by _fireworks_loop."""
        if not self.real:
            return
        strips = {}   # dev -> [(slot_idx, seg), …]
        for si, (dev, seg) in enumerate(self._slots):
            if seg == 0 or dev not in self._comet_strip_indices:
                continue   # per-segment devices are driven by the bulb loop above, not this comet
            ip = self.light_map[dev] if dev < len(self.light_map) else None
            if ip is None:
                continue
            strips.setdefault(dev, []).append((si, seg))
        if not strips:
            return
        speed_idx = self.scene_speeds.get('fireworks', 1)
        tail_len = self.STRIP_COMET_TAIL_LEN[speed_idx]
        spread_s = max(0.05, self.tap.beat_seconds * self.SPEED_EXPLODE[speed_idx])
        t = time.monotonic()
        # ONE unified head colour for every comet this frame — the value-maxed blast color (same
        # per-blast hue wobble as the bulb shockwave, see _fireworks_loop), so the burst reads as a
        # single colour event and overlaps never colour-flicker.
        hr, hg, hb = getattr(self, '_fw_blast_color', self.live_color)
        m = max(hr, hg, hb) or 1
        cr0, cg0, cb0 = hr * 255.0 / m, hg * 255.0 / m, hb * 255.0 / m
        # Hue gradient across each comet's BODY: the head is always the stage primary and the hue
        # slides off it along the tail — the tail tip reaches half the wheel at FULL drift (e.g.
        # purple head, blue-then-toward-green tail), 0 at drift 0. The gradient is identical for
        # every comet, so overlaps still can't color-flicker; precompute one color per tail cell.
        h0, s0, _ = colorsys.rgb_to_hsv(cr0 / 255.0, cg0 / 255.0, cb0 / 255.0)
        span = self.drift_amount / 2.0
        if span > 0.0:
            k_rgb = []
            for k in range(tail_len + 1):
                hh = (h0 - span * k / tail_len) % 1.0   # -hue: purple → blue
                rv, gv, bv = colorsys.hsv_to_rgb(hh, s0, 1.0)
                k_rgb.append((rv * 255.0, gv * 255.0, bv * 255.0))
        else:
            k_rgb = [(cr0, cg0, cb0)] * (tail_len + 1)
        pools = self._fw_comets

        for dev, cells in strips.items():
            ip = self.light_map[dev]
            n = self._strip_n.get(ip, len(cells)) or 1
            pool = pools.setdefault(dev, {"list": [], "last_t": t, "spawned": False})
            dt = max(0.0, min(0.25, t - pool["last_t"]))
            pool["last_t"] = t
            if wrapped:
                pool["spawned"] = False   # new blast — the strip may launch a fresh comet pair

            # Spawn: ONE comet per blast — it launches from the FIRST segment at ignition and flies
            # toward the last. The travelling comet is the ONLY light; spawning a comet from every
            # segment (the old behaviour) lit the whole strip at once instead of a moving streak.
            if not pool["spawned"]:
                pool["spawned"] = True
                # Speed is derived from the strip length and the ACTUAL blast interval (not a
                # fixed random range) so the comet always fully clears the strip well before the
                # next blast launches — guarantees a real dark gap between comets. A fixed random
                # speed could still be mid-strip when the next one fired on a long strip or a fast
                # cadence, which read as "no space between comets" even once launches were on-beat
                # (user request 2026-08-26). cross_frac keeps some of the old speed variety while
                # guaranteeing the crossing uses well under the full interval.
                cross_frac = random.uniform(0.45, 0.65)
                # Slowed to 50-75% of that "just clears in time" speed (user request 2026-08-26,
                # follow-up: still too much full-darkness time) — the comet now takes noticeably
                # longer to cross, so more of the strip is lit at any moment, while the cross_frac
                # margin above still keeps it clear of the next blast.
                speed = max(1.0, n / max(0.05, spread_s * cross_frac)) * random.uniform(0.5, 0.75)
                pool["list"].append({
                    "pos": 0.0, "dir": 1,
                    "speed": speed,
                })

            pad = tail_len + 1
            alive = []
            for c in pool["list"]:
                c["pos"] += c["dir"] * c["speed"] * dt
                if -pad <= c["pos"] <= (n - 1) + pad:
                    alive.append(c)
            pool["list"] = alive

            # Author 0..1 per segment: a smooth gamma tail falling to 0 behind each head, max-blended
            # (not additive) so overlaps stay unified — the winning comet's color rides along with
            # its value. Bright cells map into [5% floor, max] via _bri_apply; a segment with no
            # comet is a TRUE gap (on=False → black).
            seg_val = [0.0] * n
            seg_rgb = [(cr0, cg0, cb0)] * n
            for c in pool["list"]:
                for k in range(tail_len + 1):
                    p = c["pos"] - c["dir"] * k
                    factor = (1.0 - k / tail_len) ** 1.6   # smooth gamma falloff to 0
                    p0 = math.floor(p)
                    frac = p - p0
                    for s, w in ((int(p0), 1.0 - frac), (int(p0) + 1, frac)):
                        if 0 <= s < n:
                            val = factor * w
                            if val > seg_val[s]:
                                seg_val[s] = val
                                seg_rgb[s] = k_rgb[k]

            entry = self._fw_entry
            entry_e = min(1.0, (t - entry['t0']) / self.FIREWORKS_STRIP_ENTRY_FADE_S) if entry else 1.0
            # `cells` is in SPATIAL order (it was built by walking self._slots, and _build_slots
            # appends a strip's slots nearest-the-mapped-cell first). seg_val/seg_rgb are authored
            # in that same spatial space by the comet above — c["pos"] 0 is "the near end of the
            # strip on stage", not "physical segment 1". So index them by position k, NOT by
            # seg - 1. Indexing by seg - 1 is what made Flip ⇄ do nothing on Fireworks even after
            # the slot-ordering fix (2026-09-07): it threw the slot order away and re-derived the
            # comet's landing point from the physical segment number, so the streak always ran
            # along the wire 1→N no matter which way the operator had flipped the strip.
            for k, (si, seg) in enumerate(cells):
                v = seg_val[k] if k < n else 0.0
                if v <= 0.001:
                    if entry_e < 1.0:
                        pr, pg, pb = entry['prev'].get(si, (0, 0, 0))
                        f = 1.0 - (entry_e * entry_e * (3 - 2 * entry_e))
                        self._set_slot(si, int(pr * f), int(pg * f), int(pb * f))
                    else:
                        self._set_slot(si, 0, 0, 0, on=False)   # true gap → black
                else:
                    cr, cg, cb = seg_rgb[k]
                    self._set_slot(si, int(cr * v), int(cg * v), int(cb * v))

    def _sparkle_loop(self, r, g, b):
        """Ground-up rewrite (2026-09, user request: the old scanning-band + comet-line design
        read as "too sparse," and asked for "randomly (evenly randomly to not forget some) light
        up segments... always about 1/4 or more lit"). Every live slot twinkles independently: on
        its own random-length on/off cycle, drawing its NEXT on-slot from a shuffle-bag (build a
        shuffled order, consume front-to-back, reshuffle only once the whole bag is exhausted) —
        the same evenly-random-with-no-repeats pattern Disco/Heartbeat already use (see
        _disco_loop/_heartbeat_loop) — so every segment gets a turn before any repeat, instead of
        favoring/forgetting some the way a fixed scan order could.

        BULBS and STRIPS run as two entirely separate pools (own shuffle-bag, own lit-count
        target, own timers) — same split Chase uses (see _chase_loop's tracks/strip_blobs
        separation) — so neither ever waits its turn behind the other. A combined single pool
        (the first version of this rewrite) visibly favored whichever group had more slots — a
        strip with dozens of segments dominates the shared bag, so a handful of bulbs went long
        stretches with nothing to do, reading as bulbs "pausing" (user report 2026-09).

        A dark slot is repainted every frame as true black with on=False (never just left stale)
        so it flows through _bri_apply's DARK_BREATHE_SCENES substitution like every other scene's
        dark cells — see DARK_BREATHE_FLOOR for why that also makes it flash with Beat Light."""
        live = self._live_slot_list()
        if not live:
            return
        if self._slots:
            bulb_slots = [s for s in live if self._slots[s][0] not in self._strip_indices]
            strip_slots = [s for s in live if self._slots[s][0] in self._strip_indices]
        else:
            bulb_slots, strip_slots = live, []

        # Per-twinkle hue jitter. Two changes on 2026-09-07 ("Sparkle needs more instantaneous
        # color variance, it seems to have none"):
        #   1. Range widened 0.02-0.06 -> 0.03-0.14. The old ceiling was ±0.06 hue (~±21°), which
        #      on a saturated color is barely a tint.
        #   2. More importantly, the offset is now RE-ROLLED every time a slot lights up, instead
        #      of being drawn once per slot for the whole life of the scene. That fixed-per-slot
        #      version (copied from Chase, where cells are a continuous travelling surface and a
        #      stable tint is the point) is why this read as having NO variance despite the knob:
        #      each fixture always came back at the exact same tint, so the stage looked like a
        #      set of statically-tinted lamps blinking rather than a field of differently-colored
        #      sparks. Re-rolling on each light-up is what makes the variance read as
        #      "instantaneous" — the thing actually asked for.
        # MAX end raised again the same day on request: 0.14 -> 0.3, i.e. ±108° at the top of the
        # Color Drift slider, so max drift scatters genuinely different colors rather than tints
        # of one. (Tried 0.42 first — a full 3x — and settled here.) Only the MAX moves; the BASE
        # is what you get at drift 0, and that stays subtle.
        SPARKLE_HUE_VARIANCE_BASE, SPARKLE_HUE_VARIANCE_MAX = 0.03, 0.30
        slot_hue_unit = {s: random.uniform(-1.0, 1.0) for s in live}
        # Aim a bit above the requested "~1/4 or more" so ordinary random variance rarely dips
        # below 25%.
        TARGET_LIT_FRAC = 0.30

        def make_pool(slots):
            """One independent twinkle pool: its own shuffle-bag, own lit set, own per-slot
            off-timers. See the docstring above for why bulbs and strips each get their own."""
            if not slots:
                return None
            pool = {"slots": slots, "target": max(1, round(len(slots) * TARGET_LIT_FRAC)),
                    "order": list(slots), "pos": 0, "lit": set(), "off_at": {}}
            random.shuffle(pool["order"])
            return pool

        def draw_slot(pool):
            if pool["pos"] >= len(pool["order"]):
                random.shuffle(pool["order"])
                pool["pos"] = 0
            s = pool["order"][pool["pos"]]
            pool["pos"] += 1
            return s

        def seed_pool(pool, now0):
            # Start roughly at target, staggered, so the pool doesn't visibly "ramp up" from
            # empty over the first several seconds.
            tries = 0
            while len(pool["lit"]) < pool["target"] and tries < len(pool["order"]):
                s = draw_slot(pool)
                tries += 1
                pool["lit"].add(s)
                slot_hue_unit[s] = random.uniform(-1.0, 1.0)   # fresh tint per light-up
                pool["off_at"][s] = now0 + random.uniform(0.0, 1.0)

        def step_pool(pool, on_span, tm):
            off_at = pool["off_at"]
            lit = pool["lit"]
            for s in [s for s, t in off_at.items() if t <= tm]:
                lit.discard(s)
                del off_at[s]
            # Backfill toward the target from this pool's OWN shuffle-bag. Pulling a fresh slot
            # (not necessarily the one that just went dark) is what keeps this evenly random
            # rather than a fixed per-slot duty cycle.
            tries = 0
            while len(lit) < pool["target"] and tries < len(pool["order"]):
                s = draw_slot(pool)
                tries += 1
                if s in lit:
                    continue
                lit.add(s)
                slot_hue_unit[s] = random.uniform(-1.0, 1.0)   # fresh tint per light-up
                off_at[s] = tm + random.uniform(0.7, 1.3) * on_span

        pools = [p for p in (make_pool(bulb_slots), make_pool(strip_slots)) if p]
        now0 = time.monotonic()
        for pool in pools:
            seed_pool(pool, now0)

        while not self._tls.stop.is_set() and self._is_current():
            hue_variance = SPARKLE_HUE_VARIANCE_BASE + self.drift_amount * (SPARKLE_HUE_VARIANCE_MAX - SPARKLE_HUE_VARIANCE_BASE)
            r, g, b = self._live_color_eased()
            m = max(r, g, b) or 1
            hs = 255.0 / m
            hi = (max(1, int(r * hs)), max(1, int(g * hs)), max(1, int(b * hs)))   # value-maxed, full bright

            speed = self.scene_speeds.get('sparkle', 1)
            beat_s = max(0.05, self.tap.beat_seconds)
            on_span = beat_s * self.SPARKLE_ON_BEATS[speed]
            tm = time.monotonic()

            for pool in pools:
                step_pool(pool, on_span, tm)
                for s in pool["slots"]:
                    if s in pool["lit"]:
                        col = self._hue_shift_rgb(*hi, slot_hue_unit.get(s, 0.0) * hue_variance)
                        self._set_slot(s, *col)
                    else:
                        self._set_slot(s, 0, 0, 0, on=False)

            self._tls.stop.wait(self._frame_wait_dt())

    @staticmethod
    def _flash_decay(elapsed, decay_s):
        """Eased 1.0→0.0 falloff, `elapsed` seconds into a decay_s-long flash release
        (smoothstep, so it eases out rather than falling linearly). Shared by Subdivide and
        Heartbeat, each of which owns its own small dict of active flashes as plain data —
        there's no global blend to fight with Beat Light, unlike _fire_pulse_flash."""
        if decay_s <= 0:
            return 0.0
        e = min(1.0, max(0.0, elapsed / decay_s))
        f = 1.0 - e
        return f * f * (3 - 2 * f)

    @staticmethod
    def _hue_shift_rgb(r, g, b, ofs):
        """Rotate an RGB triple's hue by a small `ofs` — shared tiny per-slot color-variance
        helper for Chase and Sparkle, the two scenes whose whole shape used to be one exact
        color throughout. A no-op on black/fully-desaturated input, where hue is meaningless.
        Also a no-op below a tiny |ofs| threshold (a hue nudge under ~0.36 degrees is invisible)
        — this is called per lit segment per frame in Sparkle's hot path, and `ofs` there is
        almost never exactly 0.0 (it's a sum of continuous random offsets), so the old
        exact-zero check rarely skipped the colorsys round-trip in practice."""
        if abs(ofs) < 0.001 or (r <= 0 and g <= 0 and b <= 0):
            return r, g, b
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if s <= 0.0:
            return r, g, b
        h = (h + ofs) % 1.0
        rr, gg, bb = colorsys.hsv_to_rgb(h, s, v)
        return int(rr * 255), int(gg * 255), int(bb * 255)

    def _aurora_loop(self, r, g, b):
        """Each live slot lives its own color life on its own dwell/glide schedule (its
        'sticking around' time — 2-4.5s at Medium, 4x faster than the old version), plus a
        small continuous brightness wobble so it never looks static even mid-dwell. Unlike
        the old fully-independent-noise
        version, a slot's resting hue isn't picked at random — it's sampled from a single
        smooth hue field that varies with each slot's x-position on stage (a slow-moving low-
        frequency wave, shared by every slot), so neighboring slots always land close to each
        other while the whole stage's hue range still spreads as far as Color Drift allows —
        unlike Mirror's shared traveling ring, there's no beat/ripple shape here, just a slow
        ambient field."""
        live = self._live_slot_list()
        if not live:
            return
        AURORA_HUE_SPAN = 0.36     # ceiling on how far a resting hue can wander from live_color's hue
                                    # — 2x'd from 0.18: at max Color Drift this used to top out at
                                    # roughly a third of Mirror/Subdivide's spread (~0.45-0.5), so
                                    # Aurora's variance visibly flattened out well before max drift
                                    # actually looked "maxed" the way it does on those two scenes
        AURORA_VAL_SPAN = 0.12
        GLIDE_S = (0.75, 1.5)      # time spent easing between two resting hues (4x the old pace)
        DWELL_S = (2.0, 4.5)       # time held at a resting hue before picking the next (4x the old pace)
        FIELD_CYCLES = 1.5         # how many hue-field wave cycles span the stage's x-extent
        FIELD_RATE = 0.03          # field phase advance per second at Medium speed (scales with time_k)
        FIELD_JITTER = 0.15        # per-slot jitter as a fraction of the field's current span — keeps
                                    # neighbors close without making every slot perfectly identical

        xs = [self._cell_slot(slot)[0] for slot in live]
        x_min, x_max = min(xs), max(xs)
        x_span = max(1e-6, x_max - x_min)
        x_norm = {slot: (self._cell_slot(slot)[0] - x_min) / x_span for slot in live}

        def field_span():
            return 0.02 + self.drift_amount * (AURORA_HUE_SPAN - 0.02)

        def pick_ofs(slot, t, time_k):
            span = field_span()
            field = math.sin(2 * math.pi * (x_norm[slot] * FIELD_CYCLES + t * FIELD_RATE * time_k))
            jitter = random.uniform(-FIELD_JITTER, FIELD_JITTER)
            return (field * 0.5 + jitter) * span

        now0 = time.time()
        state = {}
        for slot in live:
            ofs = pick_ofs(slot, now0, 1.0)
            state[slot] = {"from": ofs, "to": ofs, "glide_start": now0, "glide_dur": 1.0,
                            "next_pick_at": now0 + random.uniform(*DWELL_S),
                            "val_phase": random.uniform(0, 2 * math.pi),
                            "val_rate": random.uniform(0.12, 0.22)}

        # Entry: same fade Rainbow uses — every slot eases from its own PRIOR real color to its
        # live per-slot target over ~2 beats, all together, instead of relying on the generic
        # strip entry ease (which starts from a shared flat color and only reads as "resolving
        # into variety" once mostly converged — too subtle for Aurora's comparatively narrow hue
        # spread). Blending from the ACTUAL prior color per device (not black) means the target's
        # per-slot variance is visible in proportion from frame one, same reasoning as Rainbow.
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]
        fade_dur = 0.0 if self._instant else max(1.0, 2.0 * self.tap.beat_seconds)
        t0 = time.monotonic()

        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('aurora', 1)
            time_k = self.SPEED_AURORA[1] / max(1.0, self.SPEED_AURORA[speed])
            now = time.time()
            rv, gv, bv = self.live_color
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            e = 1.0 if fade_dur <= 0 else min(1.0, (time.monotonic() - t0) / fade_dur)
            e = e * e * (3 - 2 * e)   # smoothstep ease for the entry fade
            for slot in live:
                st = state[slot]
                if now >= st["next_pick_at"]:
                    st["from"] = st["to"]   # prior glide has always finished by next_pick_at
                    st["to"] = pick_ofs(slot, now, time_k)
                    st["glide_start"] = now
                    st["glide_dur"] = random.uniform(*GLIDE_S) / time_k
                    st["next_pick_at"] = now + st["glide_dur"] + random.uniform(*DWELL_S) / time_k
                gl_e = min(1.0, (now - st["glide_start"]) / st["glide_dur"])
                gl_e = gl_e * gl_e * (3 - 2 * gl_e)
                hue_ofs = st["from"] + (st["to"] - st["from"]) * gl_e
                hh = (h + hue_ofs) % 1.0
                wobble = math.sin(now * st["val_rate"] * time_k * 2 * math.pi + st["val_phase"])
                vv = max(0.05, min(1.0, v * (1.0 - AURORA_VAL_SPAN * 0.5 + AURORA_VAL_SPAN * 0.5 * wobble)))
                rr, gg, bb = colorsys.hsv_to_rgb(hh, s, vv)
                tr, tg, tb = int(rr * 255), int(gg * 255), int(bb * 255)
                if e >= 1.0:
                    self._set_slot(slot, tr, tg, tb)
                else:
                    dev = self._slots[slot][0] if slot < len(self._slots) else slot
                    pr, pg, pb = prev[dev] if dev < len(prev) else (0, 0, 0)
                    self._set_slot(slot, int(pr + (tr - pr) * e),
                                   int(pg + (tg - pg) * e), int(pb + (tb - pb) * e))
            self._tls.stop.wait(self._frame_wait_dt())

    def _mirror_loop(self, r, g, b):
        """Rings of brightness/color travel outward from each row's center toward its edges —
        a ripple, not a fixed shape — with each row (1-4, i.e. depth) offset to its own phase
        so the different rows visibly stagger instead of moving in lockstep. Always
        left/right-symmetric at every instant since a slot's value is a pure function of its
        distance from ITS row's center (_row_edge_weight), never of left/right position
        itself — distinct from Aurora, whose whole point is independent per-slot noise with
        no shared shape at all. Travel speed now scales with the live tap tempo (2026-08) —
        continuous phase, not beat-index-quantized, since the ripple is inherently a smooth
        traveling wave rather than a series of discrete steps."""
        rows = self._rows_slots()
        live = set(self._live_slot_list())
        n_rows = max(1, len(rows))
        row_cells = []   # (row_phase, [(slot, dist_from_center 0..1), ...])
        for ri, row in enumerate(rows):
            n = len(row)
            cells = [(row[si], self._row_edge_weight(si, n)) for si in range(n) if row[si] in live]
            if cells:
                row_cells.append((ri / n_rows, cells))
        if not row_cells:
            return
        RING_VAL_SPAN  = 0.35    # +/- value swing — rings read as brightness pulses more than hue
        RING_SPAN_D    = 1.4     # how many rings fit across [0,1] distance at once (visual density)
        ANCHOR_HUE_RATE = 0.045  # hue units the BASE color rotates per full ripple cycle — successive
                                  # ripples carry a visibly different color, a full wheel every ~22 cycles
        # Segment-aware entry fade for strip segments, same fix Sparkle/Fireworks already applied
        # for themselves (2026-08-26): Mirror keeps strip segments in the combined reveal-gate
        # cascade (gate_strips=True — the ripple genuinely needs to visibly "arrive" at each
        # segment together with the bulbs), but painting every slot every frame straight into
        # _set_slot relied entirely on the GENERIC strip entry-fade window
        # (_strip_entry_until/STRIP_ENTRY_FADE_S), whose fixed duration can be shorter than this
        # scene's own reveal-gate cascade on a strip-heavy rig/slow tempo — once the generic
        # window closed, a still-not-yet-revealed segment would SNAP straight to live the instant
        # its own reveal time passed, instead of easing (the reported "second faster rollout").
        # Blending here, keyed to each segment's OWN gate_reveal time, removes that mismatch
        # regardless of rig size or tempo.
        strip_prev = {s: self._strip_raw_buf.get(s, (0, 0, 0, False))[:3]
                      for dev in self._strip_indices for s in self._dev_slot_list(dev)}
        ENTRY_FADE_S = max(1.0, 2.0 * self.tap.beat_seconds)
        t_entry0 = time.monotonic()
        entry_gate = self._entry_gate
        gate_reveal = entry_gate["reveal"] if entry_gate else None

        def entry_e_for(slot):
            if self._instant:
                return 1.0
            seg_t0 = gate_reveal.get(slot, t_entry0) if gate_reveal is not None else t_entry0
            return min(1.0, (time.monotonic() - seg_t0) / ENTRY_FADE_S)

        phase = 0.0
        prev_t = time.time()
        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('mirror', 1)
            cycle_s = self.tap.beat_seconds * self.SPEED_MIRROR[speed]
            now = time.time()
            dt = now - prev_t
            prev_t = now
            # Accumulate phase (not a raw elapsed/cycle_s ratio) so tempo changes mid-ripple don't
            # cause a phase jump — same continuous-phase idiom Fireworks/Ocean use. cos() below is
            # periodic in t with period 1, so wrapping to [0,1) is safe.
            phase = (phase + dt / cycle_s) % 1.0
            t = phase
            rv, gv, bv = self._live_color_eased()
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            h_anchor = (h + t * ANCHOR_HUE_RATE) % 1.0
            # Ring tint spread scales with Color Drift: near-invisible at drift 0 (whole stage
            # reads as one color), up to a full 0.5 (exact complementary hue) at drift 1.0.
            ring_hue_span = 0.02 + self.drift_amount * 0.48
            for row_phase, cells in row_cells:
                for slot, d in cells:
                    ring = 0.5 + 0.5 * math.cos(2 * math.pi * (t - d * RING_SPAN_D - row_phase))
                    hh = (h_anchor + ring_hue_span * (ring - 0.5)) % 1.0
                    vv = max(0.05, min(1.0, v * (1.0 - RING_VAL_SPAN * 0.5 + RING_VAL_SPAN * ring)))
                    rr, gg, bb = colorsys.hsv_to_rgb(hh, s, vv)
                    R, G, B = int(rr * 255), int(gg * 255), int(bb * 255)
                    prev = strip_prev.get(slot)
                    if prev is not None:
                        e = entry_e_for(slot)
                        if e < 1.0:
                            pr, pg, pb = prev
                            R = int(pr + (R - pr) * e)
                            G = int(pg + (G - pg) * e)
                            B = int(pb + (B - pb) * e)
                    self._set_slot(slot, R, G, B)
            self._tls.stop.wait(self._frame_wait_dt())

    def _subdivide_loop(self, r, g, b):
        """A combo of the old per-row beat-subdivision idea with `shift`'s diagonal sliding
        stripe (the engine-only scene with no button — see coordinated-scenes-rework): the
        whole grid rides `shift`'s proven diagonal bright/dim band, but instead of a strict
        1:1 checker alternation the diagonal is partitioned into runs of 1-4 cells, sizes mixed
        together all over rather than a single fixed run length, so the bands come out uneven —
        some read several cells wider than others — rather than a mechanically even stripe. Each
        run boundary also gets a small spatial blend toward the neighboring run's color, so the
        edge between a bright and dim run softens instead of stepping hard. Instead of snapping
        between phases each beat (harsh, like Checkers), every cell CROSSFADES continuously from
        its current phase to its next one across the full beat-step interval — so the "sliding"
        band reads as a smooth wave, not a flicker. Speed controls how fast
        that crossfade runs, since the crossfade's own duration IS the beat-step interval
        (same SPEED_SUBDIVIDE/_speed_tier scaling as before). Depth (front/back) position
        modulates the band's BRIGHTNESS and, rarely, its color: center rows' dim phase stays
        fairly bright (the steady baseline), the two outermost rows' dim phase goes much
        darker, and their bright phase occasionally (paced by Speed) pops to a sharply
        different accent hue instead of the base color."""
        live = set(self._live_slot_list())
        rows = self._rows_slots()
        n_rows = len(rows)
        C = max((len(row) for row in rows), default=0)
        if not rows or C == 0:
            return
        row_weight = {ri: self._row_depth_weight(ri, n_rows) for ri in range(n_rows)}

        CENTER_DIM_FRAC, EDGE_DIM_FRAC = 0.55, 0.12    # dim-phase brightness by depth weight
        EDGE_HUE_OFS_MAX = 0.45                        # outside rows' occasional accent hue
        EDGE_EVERY_NTH = {0: 6, 1: 4, 2: 3, 3: 2}       # outside accent cadence (steps), by speed
        DIM_HUE_OFS_MAX = 0.5                          # dim phase's own slow drift ceiling — halfway
                                                         # around the wheel (opposite hue) at max drift
        DIM_HUE_RATE = 0.15                             # rad/s of the dim phase's drift oscillation

        # Diagonal-index group pattern: instead of a fixed mod-3 (2-bright/1-dim) tile, the
        # diagonal is partitioned into runs of random length drawn from {1,2,3,4} cells,
        # alternating bright/dim, all sizes mixed together across the tile at once. Built once
        # per scene entry (not per frame) so the pattern itself holds still while the beat-step
        # cadence slides it along the diagonal, same as the old mod-3 version did.
        # 2026-08-27: widened again (user request, "make subdivides sizes 3-10 instead") — was
        # (2, 3, 4, 5, 6, 7) over a 32-cell pattern, itself widened from the original (1, 2, 3, 4)
        # over 24. Pattern length scaled up to keep a similar run count at the new, larger average.
        SUBDIVIDE_GROUP_SIZES = (3, 4, 5, 6, 7, 8, 9, 10)
        SUBDIVIDE_PATTERN_LEN = 48
        SUBDIVIDE_EDGE_W = 1   # cells each side of a run boundary that blend toward the neighbor
        bright_arr = []
        bright = True
        while len(bright_arr) < SUBDIVIDE_PATTERN_LEN:
            size = min(random.choice(SUBDIVIDE_GROUP_SIZES), SUBDIVIDE_PATTERN_LEN - len(bright_arr))
            bright_arr.extend([bright] * size)
            bright = not bright
        L = len(bright_arr)
        dist_to_edge = [L] * L
        edge_neighbor = list(bright_arr)
        for i in range(L):
            for d in range(1, L // 2 + 1):
                right = bright_arr[(i + d) % L]
                left = bright_arr[(i - d) % L]
                if right != bright_arr[i]:
                    dist_to_edge[i], edge_neighbor[i] = d, right
                    break
                if left != bright_arr[i]:
                    dist_to_edge[i], edge_neighbor[i] = d, left
                    break

        def smoothstep(x):
            return x * x * (3 - 2 * x)

        # Segment-aware entry fade for strip segments — same fix as Mirror above (gate_strips=True
        # keeps Subdivide's strip segments in the combined reveal cascade, but the generic strip
        # entry-fade window's fixed duration can be shorter than the actual cascade on a
        # strip-heavy rig, producing the same "second faster rollout" snap Mirror had).
        strip_prev = {sl: self._strip_raw_buf.get(sl, (0, 0, 0, False))[:3]
                      for dev in self._strip_indices for sl in self._dev_slot_list(dev)}
        ENTRY_FADE_S = max(1.0, 2.0 * self.tap.beat_seconds)
        t_entry0 = time.monotonic()
        entry_gate = self._entry_gate
        gate_reveal = entry_gate["reveal"] if entry_gate else None

        def entry_e_for(sl):
            if self._instant:
                return 1.0
            seg_t0 = gate_reveal.get(sl, t_entry0) if gate_reveal is not None else t_entry0
            return min(1.0, (time.monotonic() - seg_t0) / ENTRY_FADE_S)

        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('subdivide', 1)
            beat_mult = self.SPEED_SUBDIVIDE[speed]
            edge_every_nth = EDGE_EVERY_NTH.get(speed, 3)
            beat_s = max(0.05, self.tap.beat_seconds)
            period = max(0.03, beat_s * beat_mult / self._speed_tier(C))

            rv, gv, bv = self._live_color_eased()
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            edge_hue_ofs = 0.05 + self.drift_amount * (EDGE_HUE_OFS_MAX - 0.05)
            # The dim phase drifts its own hue slowly back and forth, scaled by Color Drift —
            # 0 at drift 0 (dim segments stay in the base hue), up to a full 0.5 swing (the
            # exact opposite hue) at drift 1.0.
            dim_hue_ofs = (self.drift_amount * DIM_HUE_OFS_MAX
                           * (0.5 + 0.5 * math.sin(time.time() * DIM_HUE_RATE)))

            step_i = self._beat_index(period)
            mix = smoothstep(self._beat_frac(period))

            def cell_rgb(bright, w, si):
                if bright:
                    accent = w > 0.5 and si % edge_every_nth == 0
                    hh = (h + edge_hue_ofs) % 1.0 if accent else h % 1.0
                    vv = v
                else:
                    dim_frac = CENTER_DIM_FRAC + (EDGE_DIM_FRAC - CENTER_DIM_FRAC) * w
                    hh = (h + dim_hue_ofs) % 1.0
                    # The dim phase used to divide by brightness alone, at a fixed level regardless
                    # of Color Drift. Now brightness division rides Drift too, same as the hue
                    # division above: at Drift=1 this is unchanged (dim_frac as tuned); at Drift=0
                    # the dim runs fade all the way to black (no color divide AND no brightness
                    # divide left = no divide at all); at Drift=0.5 they're half as dim as the
                    # Drift=1 case. User request: "if color drift is at min... dim the subdivided
                    # ones all the way off briefly... halfway, 50% off instead of all the way off."
                    vv = v * dim_frac * self.drift_amount
                return colorsys.hsv_to_rgb(hh, s, vv)

            def group_blend(d, w, si):
                idx = d % L
                col = cell_rgb(bright_arr[idx], w, si)
                dist = dist_to_edge[idx]
                if dist <= SUBDIVIDE_EDGE_W:
                    nb_col = cell_rgb(edge_neighbor[idx], w, si)
                    edge = 1.0 - (dist / (SUBDIVIDE_EDGE_W + 1))
                    col = (col[0] + (nb_col[0] - col[0]) * edge,
                           col[1] + (nb_col[1] - col[1]) * edge,
                           col[2] + (nb_col[2] - col[2]) * edge)
                return col

            for ci in range(C):
                for ri, row in enumerate(rows):
                    if ci >= len(row):
                        continue
                    slot = row[ci]
                    if slot not in live:
                        continue
                    w = row_weight[ri]
                    # Mixed 1-4 cell runs along the diagonal (see the pattern built above), each
                    # with a soft spatial fade at its boundary toward the neighboring run's color.
                    d_now = ci + ri + step_i
                    r0, g0, b0 = group_blend(d_now, w, step_i)
                    r1, g1, b1 = group_blend(d_now + 1, w, step_i + 1)
                    rr = r0 + (r1 - r0) * mix
                    gg = g0 + (g1 - g0) * mix
                    bb = b0 + (b1 - b0) * mix
                    R, G, B = int(rr * 255), int(gg * 255), int(bb * 255)
                    prev = strip_prev.get(slot)
                    if prev is not None:
                        e = entry_e_for(slot)
                        if e < 1.0:
                            pr, pg, pb = prev
                            R = int(pr + (R - pr) * e)
                            G = int(pg + (G - pg) * e)
                            B = int(pb + (B - pb) * e)
                    self._set_slot(slot, R, G, B)

            self._tls.stop.wait(self._frame_wait_dt())

    def _heartbeat_loop(self, r, g, b):
        """Each beat-tick, ~1/4 of all LIGHT UNITS flash together — a unit is one whole bulb OR
        one whole strip (every one of its live segments), weighted equally regardless of segment
        count, so a pick is always "this whole light" or "this whole strip," never a partial
        strip. Units are drawn from a shuffled bag (no repeats until every unit has flashed once,
        then reshuffled) and scattered anywhere on the line — no contiguous-cluster/travel shape
        (2026-08-26 user request: replaced the old traveling contiguous-cluster design). Flash is
        in the exact complementary hue of the resting floor color, so it always reads as "the
        opposite of what's currently showing," not a randomly rolled accent. The fade back to
        floor scales with the flash cadence (HEARTBEAT_DECAY_FRACTION of the interval between
        flashes), so it never overlaps the next flash regardless of Speed. Everything not
        currently flashing sits at a floor color that itself breathes — a single shared slow
        brightness oscillation, not a static wash — so the resting stage still reads as alive.
        Uses the same per-slot decaying-flash bookkeeping as Subdivide (_flash_decay)."""
        if not self._slots:
            units = [[s] for s in range(self._n())]
        else:
            dev_slots = {}
            for slot, (dev, seg) in enumerate(self._slots):
                ip = self.light_map[dev] if dev < len(self.light_map) else None
                if ip is None:
                    continue
                if seg > 0 and (seg - 1) in self._seg_disabled.get(ip, ()):
                    continue
                dev_slots.setdefault(dev, []).append(slot)
            units = list(dev_slots.values())
        if not units:
            return
        live = [s for u in units for s in u]

        CLUSTER_FRAC = 0.25   # ~1/4 of all light-units flash together each beat
        # ...which means a full sweep of every unit is ALWAYS exactly 4 ticks, whatever the rig
        # size — so deal the units into 4 stages per sweep instead of rounding a per-tick count.
        # Rounding was the bug (2026-09-07 report, "1/4 selected means sometimes two are
        # selected to light"): round(5 * 0.25) is 1 on every tick, so a 5-light rig flashed one
        # unit four times and then a lone fifth on a stubby remainder tick — visibly lopsided,
        # and never the 1.25 average the fraction asks for. Dealing gives 5 -> [2,1,1,1] and
        # 13 -> [4,3,3,3], shuffled so the fuller stage lands in a different place each sweep.
        HEARTBEAT_STAGES = 4

        def stage_sizes(n):
            base, rem = divmod(n, HEARTBEAT_STAGES)
            sizes = [s for s in ([base + 1] * rem + [base] * (HEARTBEAT_STAGES - rem)) if s > 0]
            random.shuffle(sizes)
            return sizes or [n]   # n == 0 can't happen (units is non-empty), but never return []
        FLOOR_FRAC_MIN, FLOOR_FRAC_MAX = 0.15, 0.35
        FLOOR_BREATHE_S = 4.0       # shared floor brightness cycle, independent of beat/speed
        HEARTBEAT_DECAY_FRACTION = 0.92   # of the flash interval — same margin as medium Beat Light pulse
        HEARTBEAT_STRIDE_BEATS = [4.0, 2.0, 1.0, 0.5]   # Slow/Med/Fast/Ultra: beats per flash
        active = {}   # slot -> fire_time
        cur_bi = -1
        cur_cluster = []
        order = list(range(len(units)))
        random.shuffle(order)
        pos = 0
        sizes = stage_sizes(len(units))
        stage = 0
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('heartbeat', 1)
            beat_s = max(0.05, self.tap.beat_seconds)
            stride_s = beat_s * HEARTBEAT_STRIDE_BEATS[speed]
            decay_s = max(0.05, stride_s * HEARTBEAT_DECAY_FRACTION)
            bi = self._beat_index(stride_s)
            now = time.monotonic()
            if bi != cur_bi:
                cur_bi = bi
                # Never split a tick's draw across a reshuffle boundary — that used to risk
                # picking the same unit twice within one pass (the last unit of the old order
                # landing early in a freshly reshuffled one). Reshuffling happens strictly BETWEEN
                # ticks now, so a full pass through `order` really does hit every unit exactly
                # once before any repeat (user request 2026-08-26: "goes through all possible
                # lights before restarting"), even if that means the very last tick of a pass
                # lights fewer than k units.
                if pos >= len(order):
                    random.shuffle(order)
                    pos = 0
                    sizes = stage_sizes(len(units))   # re-deal the 4 stages for the new sweep
                    stage = 0
                take = min(sizes[stage] if stage < len(sizes) else 1, len(order) - pos)
                stage += 1
                picked = []
                for _ in range(take):
                    picked.extend(units[order[pos]])
                    pos += 1
                cur_cluster = picked
                for slot in cur_cluster:
                    active[slot] = now

            rv, gv, bv = self._live_color_eased()
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            breathe = 0.5 + 0.5 * math.sin(2 * math.pi * (now - t0) / FLOOR_BREATHE_S)
            floor_frac = FLOOR_FRAC_MIN + (FLOOR_FRAC_MAX - FLOOR_FRAC_MIN) * breathe
            floor_col = colorsys.hsv_to_rgb(h, s, v * floor_frac)
            floor_col = (floor_col[0] * 255, floor_col[1] * 255, floor_col[2] * 255)
            accent_col = colorsys.hsv_to_rgb((h + 0.5) % 1.0, s, v)
            accent_col = (accent_col[0] * 255, accent_col[1] * 255, accent_col[2] * 255)

            cluster_set = set(cur_cluster)
            for slot in live:
                if slot in cluster_set:
                    f = self._flash_decay(now - active.get(slot, now), decay_s)
                    col = (floor_col[0] + (accent_col[0] - floor_col[0]) * f,
                           floor_col[1] + (accent_col[1] - floor_col[1]) * f,
                           floor_col[2] + (accent_col[2] - floor_col[2]) * f)
                    self._set_slot(slot, int(col[0]), int(col[1]), int(col[2]))
                else:
                    self._set_slot(slot, int(floor_col[0]), int(floor_col[1]), int(floor_col[2]))
            self._tls.stop.wait(self._frame_wait_dt())

    def _shift_loop(self, r, g, b):
        front = self._front()
        back  = self._back()
        r, g, b = self.staged_color
        step = 0

        if self._multi_row():
            # Diagonal stripes across the whole grid: a cell is bright when (col + row + step) is
            # even, so the bright/dim bands run diagonally and slide one column per beat.
            rows = self._rows()
            C = self._cols()
            col_step_beats, col_k = self._cascade_plan(C, self._rollout_step_beats())
            col_step_t = max(0.03, col_step_beats * self.tap.beat_seconds)

            def paint(stp, cascade=False, dim_color=None):
                rr, gg, bb = (self.staged_color if cascade else self.live_color)
                # A mid-scene color change holds the OLD color on the dim ("secondary") band for
                # this one step while the bright ("primary") band already shows the new color —
                # so the new color visibly takes over a full band before it rolls to the other,
                # instead of both bands snapping together. See _color_dirty handling below.
                ddr, ddg, ddb = dim_color if dim_color is not None else (rr, gg, bb)
                dr, dg, db = max(1, int(ddr * 0.30)), max(1, int(ddg * 0.30)), max(1, int(ddb * 0.30))
                for ci in range(C):
                    for ri, row in enumerate(rows):
                        if ci < len(row):
                            bright = (ci + ri + stp) % 2 == 0
                            self._set_light(row[ci], rr if bright else dr, gg if bright else dg, bb if bright else db)
                    # Reveal col_k columns per beat-step so a wide grid doesn't crawl on entry.
                    if cascade and (ci % col_k == col_k - 1 or ci == C - 1):
                        if self._tls.stop.is_set():
                            return False
                        self._entry_wait(col_step_t)
                return True

            if not paint(0, cascade=True):
                return
            while not self._tls.stop.is_set() and self._is_current():
                speed = self.scene_speeds.get('shift', 1)
                step += 1
                dim_color = None
                if self._color_dirty:
                    dim_color = self._prev_staged or self.live_color
                    self._color_dirty = False
                paint(step, dim_color=dim_color)
                # Size-aware: stripes slide faster as the grid grows (power-of-2 tier), floored so a
                # huge grid never outruns the send cap. ≤15 columns → unchanged.
                self._next_beat_wait(max(0.03,
                    self.tap.beat_seconds * self.SPEED_BEATS[speed] / self._speed_tier(C)))
            return

        if back:
            # Vertical column stripes across the stage.
            # Use max so asymmetric rows (9 lights: 5 front, 4 back) are all covered.
            n_cols = max(len(front), len(back))
            dr, dg, db = max(1, int(r * 0.30)), max(1, int(g * 0.30)), max(1, int(b * 0.30))
            # Cascade entry: set columns at step=0 state, col_k columns per beat-step at scale.
            col_step_beats, col_k = self._cascade_plan(n_cols, self._rollout_step_beats())
            col_step_t = max(0.03, col_step_beats * self.tap.beat_seconds)
            for s in range(0, n_cols, col_k):
                if self._tls.stop.is_set():
                    return
                for ci in range(s, min(s + col_k, n_cols)):
                    bright = ci % 2 == 0
                    if ci < len(front):
                        self._set_light(front[ci], r if bright else dr, g if bright else dg, b if bright else db)
                    if ci < len(back):
                        self._set_light(back[ci],  r if bright else dr, g if bright else dg, b if bright else db)
                self._entry_wait(col_step_t)
            while not self._tls.stop.is_set() and self._is_current():
                r, g, b = self.live_color
                # Hold the OLD color on the dim band for one step after a mid-scene color change —
                # see the matching comment in the multi-row paint() above.
                if self._color_dirty:
                    dr0, dg0, db0 = self._prev_staged or self.live_color
                    self._color_dirty = False
                else:
                    dr0, dg0, db0 = r, g, b
                dr, dg, db = max(1, int(dr0 * 0.30)), max(1, int(dg0 * 0.30)), max(1, int(db0 * 0.30))
                speed = self.scene_speeds.get('shift', 1)
                step += 1
                # (ci + step) % 2 always gives clean alternation regardless of column count
                for ci in range(n_cols):
                    bright = (ci + step) % 2 == 0
                    if ci < len(front):
                        self._set_light(front[ci], r if bright else dr, g if bright else dg, b if bright else db)
                    if ci < len(back):
                        self._set_light(back[ci],  r if bright else dr, g if bright else dg, b if bright else db)
                self._next_beat_wait(max(0.03,
                    self.tap.beat_seconds * self.SPEED_BEATS[speed] / self._speed_tier(n_cols)))
        else:
            # Single row: same modular approach
            n = self._n()
            dr, dg, db = max(1, int(r * 0.30)), max(1, int(g * 0.30)), max(1, int(b * 0.30))
            col_step_beats, col_k = self._cascade_plan(n, self._rollout_step_beats())
            col_step_t = max(0.03, col_step_beats * self.tap.beat_seconds)
            for s in range(0, n, col_k):
                if self._tls.stop.is_set():
                    return
                for i in range(s, min(s + col_k, n)):
                    bright = i % 2 == 0
                    self._set_light(i, r if bright else dr, g if bright else dg, b if bright else db)
                self._entry_wait(col_step_t)
            while not self._tls.stop.is_set() and self._is_current():
                r, g, b = self.live_color
                # Hold the OLD color on the dim band for one step after a mid-scene color change —
                # see the matching comment in the multi-row paint() above.
                if self._color_dirty:
                    dr0, dg0, db0 = self._prev_staged or self.live_color
                    self._color_dirty = False
                else:
                    dr0, dg0, db0 = r, g, b
                dr, dg, db = max(1, int(dr0 * 0.30)), max(1, int(dg0 * 0.30)), max(1, int(db0 * 0.30))
                speed = self.scene_speeds.get('shift', 1)
                step += 1
                for i in range(n):
                    bright = (i + step) % 2 == 0
                    self._set_light(i, r if bright else dr, g if bright else dg, b if bright else db)
                self._next_beat_wait(max(0.03,
                    self.tap.beat_seconds * self.SPEED_BEATS[speed] / self._speed_tier(n)))

    @staticmethod
    def _hue_gap(hue, avoid):
        """Smallest circular distance from `hue` to any hue in `avoid` (1.0 if none)."""
        if not avoid:
            return 1.0
        return min(min(abs(hue - a), 1.0 - abs(hue - a)) for a in avoid)

    def _disco_hue(self, base_h, variation, avoid, spread=False):
        """One disco hue drawn from base_h ± variation — the SAME drift-limited palette for bulbs and
        strips, so turning drift down narrows both. `avoid` is hues to stay away from: a slot's own
        previous hue, plus (for strip segments) its neighbours' current hues. Bulbs (spread=False) take
        the first candidate ≥1/4 of the wheel (~90°) from `avoid`, else the farthest tried. Strip
        segments (spread=True) always take the candidate FARTHEST from `avoid`, so adjacent segments
        don't cluster and a dense strip reads as varied as scattered bulbs — WITHOUT widening its
        palette past what drift allows."""
        best, best_gap = base_h, -1.0
        for _ in range(24):
            hue = (base_h + random.uniform(-variation, variation)) % 1.0
            gap = self._hue_gap(hue, avoid)
            if not spread and gap > 0.25:
                return hue
            if gap > best_gap:
                best, best_gap = hue, gap
        return best

    def _disco_loop(self, r, g, b):
        n = self._n_slots()
        light_hues = [None] * n
        # Strip segments draw from the same drift palette as bulbs but are pushed apart from their
        # neighbours (see _disco_hue), so a 15-segment strip looks as random as the scattered bulbs
        # instead of a clustered gradient — while still only using the colours drift allows.
        strip_slots = set()
        strip_neighbors = {}
        for dev in self._comet_strip_indices:
            segs = self._dev_slot_list(dev)
            for k, s in enumerate(segs):
                strip_slots.add(s)
                nb = []
                if k > 0:
                    nb.append(segs[k - 1])
                if k < len(segs) - 1:
                    nb.append(segs[k + 1])
                strip_neighbors[s] = nb

        def _hue_for(slot, base):
            if slot in strip_slots:
                avoid = [light_hues[slot]] + [light_hues[nb] for nb in strip_neighbors[slot]]
                return self._disco_hue(base, variation, [a for a in avoid if a is not None], spread=True)
            prev = light_hues[slot]
            return self._disco_hue(base, variation, [prev] if prev is not None else [])

        # Update order: a shuffled permutation of the LIVE slots only (mapped device, drivable
        # segment — see _live_slot_list) so slots change in a quasi-random order, NOT a 1→N sweep.
        # Empty cells / excluded segments used to be in this order too, so a beat-tick landing on
        # one recolored nothing visible — a randomly skipped beat ("sometimes 1, sometimes none").
        # Reshuffled each time every live slot has been hit once.
        order = self._live_slot_list() or list(range(n))
        random.shuffle(order)
        n_live = len(order)
        h0, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        variation = 0.1 + self.drift_amount * 0.4
        now = time.time()
        slot_t0 = [now] * n          # when each slot last got a new hue (sawtooth reset point)

        # Entry: NO separate blocking cascade phase — slots are revealed by the exact same shuffled
        # per-tick recolor that drives ongoing motion below (light_hues starts all-None, dark, and
        # fills in at the steady-state pace). That's what makes this a genuinely SLOW, graceful
        # rollout instead of a fast batch-reveal, and there's no seam/flash where a faster cascade
        # hands off to a differently-paced main loop (the old two-phase design's "10 bulbs then all
        # at once a beat later" bug — the hand-off reset every slot's fade-envelope clock to the
        # same instant, flashing the whole stage to full brightness together). Hold/preview
        # (_instant) still snaps the whole stage on at once, no rollout.
        pos = 0
        if self._instant:
            for i in order:
                light_hues[i] = _hue_for(i, h0)
                slot_t0[i] = now
            pos = n_live

        # Density: change several slots per beat-quantized tick on a big stage — sized on the
        # LIVE slot count, so empty cells don't inflate how many changes a tick claims to make.
        per_tick = self._density(n_live)
        # Beat-grid tick (same primitive Checkers/Tapchase use via _beat_index) instead of a
        # wall-clock "next_change" deadline: the deadline scheme drifted whenever a tick's own
        # work (per_tick network dispatches below) ate into its own interval, so the NEXT check
        # could land past two or more deadlines at once — collapsing multiple beat-ticks into a
        # single per_tick recolor, then catching up with a burst of back-to-back ticks right
        # after. That read as "sometimes 1, sometimes 3" bulbs changing instead of a steady one-
        # per-beat-subdivision pace. _beat_index is anchored to the shared phase_origin, so it
        # can only ever be a beat-tick behind, not several — and it lines up with the actual tap
        # tempo instead of this loop's own possibly-late wall-clock reads.
        last_tick = -1
        # The initial fill-in (every slot's first hue, pos 0..n_live-1) always runs at 2x ultra
        # (SPEED_DISCO[3] * 2) regardless of disco's own speed slider — the "roll out fast"
        # entry, matching the pace _rollout_step_beats() now also uses for this scene's generic
        # reveal gate — then the very first reshuffle/wrap (the whole stage has now been hit
        # once) hands off to the actual selected speed for ongoing motion.
        filling = not self._instant and pos < n_live
        while not self._tls.stop.is_set() and self._is_current():
            r, g, b = self.live_color
            h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
            changes_per_beat = self.SPEED_DISCO[3] * 2 if filling else self.SPEED_DISCO[self.scene_speeds.get('disco', 1)]
            interval = self.tap.beat_seconds / changes_per_beat
            variation = 0.1 + self.drift_amount * 0.4
            now = time.time()
            tick = self._beat_index(interval)
            if tick != last_tick:        # scatter the next batch of new hues on the beat-tick
                last_tick = tick
                # If this is the OUTGOING generation of a live crossfade rollout, some of `order`
                # has been claimed by the incoming scene (see _set_slot) — those _set_slot calls
                # are silent no-ops now, so counting them against per_tick would quietly starve
                # disco's own pace as more of the stage gets claimed (it would look like disco
                # was slowing down as the new scene rolled in, when really it was just wasting
                # more and more of its per-tick budget on slots it no longer owns). Skip claimed
                # slots without spending the budget on them instead.
                outgoing = (self._tls.gen == self._outgoing_gen
                            and time.monotonic() < self._outgoing_deadline)
                changed = 0
                scanned = 0
                while changed < per_tick and scanned < n_live:
                    if pos >= n_live:        # whole stage hit once → reshuffle and start over
                        random.shuffle(order)
                        pos = 0
                        filling = False
                    target = order[pos]
                    pos += 1
                    scanned += 1
                    if outgoing and target in self._reveal_claimed:
                        continue
                    light_hues[target] = _hue_for(target, h)
                    slot_t0[target] = now
                    changed += 1
            # Each slot decays from its last recolor toward the floor over the time it takes the
            # shuffle to come back around to it (~n/per_tick ticks) — "fade until replaced". 2x'd
            # so a slot lingers well past its next scheduled recolor instead of hitting true black
            # right before the shuffle reaches it again.
            tau = 2.0 * max(interval, (n_live / max(1, per_tick)) * interval)
            for slot in range(n):
                hue = light_hues[slot]
                if hue is None:
                    continue
                dr, dg, db = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
                cr, cg, cb = int(dr * 255), int(dg * 255), int(db * 255)
                self._set_slot_env(slot, cr, cg, cb, self._saw_frac(slot_t0[slot], tau, now))
            self._tls.stop.wait(self._frame_wait_dt())

    def _strobe_loop(self):
        # Phase-locked to the shared beat grid via _beat_index (same idiom Checkers/Disco use)
        # instead of a free-running self-timed toggle, so flashes land exactly on-beat and stay
        # in sync with other on-beat scenes/taps instead of drifting from whenever this scene
        # happened to start.
        last_tick = None
        # Which parity of the half-period grid is the LIT half. Anchored on the first tick this
        # loop sees so strobe always opens on a full-length flash — root cause of the 2026-09-07
        # report "it takes almost 0.5-1s for the strobing to actually start, and the speed feels
        # off until it settles". The parity used to be hardcoded to `tick % 2 == 0`, i.e. tied to
        # the beat grid's own origin, so entering strobe on an odd tick meant the scene's very
        # first act was to black the whole stage out and hold it there for a full half-period
        # before the first flash — 0.5s at the default speed, a full 1.0s at Slow. Landing
        # mid-tick made that opening dark stretch a random partial length too, which is the
        # "speed varies then settles" part. Anchoring the parity instead costs at most a half-beat
        # of phase offset against the other on-beat scenes, which is invisible on a scene that is
        # itself a symmetric on/off square wave, and buys an instant response on press.
        lit_parity = None
        # Color Drift on Strobe: each flash steps the hue on from the last, so at full drift the
        # stage walks the whole wheel in STROBE_HUE_CYCLE_S. The global drift thread already wanders
        # live_color, but at DRIFT_HUE_PER_SEC * max DRIFT_SPEED_MULT = 0.04 hue/s that is a full
        # wheel every 25s — which on a scene made of instantaneous flashes reads as "the knob does
        # nothing" (2026-09-07 user report). This rides ON TOP of live_color, so the chosen swatch
        # is still where the walk starts and the ordinary drift still moves the base underneath.
        # At drift 0 it contributes exactly nothing and Strobe is bit-for-bit what it was.
        STROBE_HUE_CYCLE_S = 4.0
        hue_t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            r, g, b = self.live_color
            speed = self.scene_speeds.get('strobe', 1)
            half = max(0.03, self.tap.beat_seconds * self.SPEED_STROBE[speed] / 2)
            tick = self._beat_index(half)
            if lit_parity is None:
                lit_parity = tick % 2
            if tick != last_tick:
                last_tick = tick
                if tick % 2 == lit_parity:
                    d = self.drift_amount
                    if d > 0:
                        # Sampled once per flash and held for it, rather than re-pushed every
                        # frame: a flash is a single instantaneous look, and _set_all_reliable is
                        # a FORCED double send to the whole fleet — running it per frame would be
                        # ~40 full-stage bursts a second. So the wheel is walked in flash-sized
                        # steps, which is what the eye reads on a strobe anyway.
                        h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
                        h = (h + (time.monotonic() - hue_t0) * d / STROBE_HUE_CYCLE_S) % 1.0
                        fr, fg, fb = colorsys.hsv_to_rgb(h, s, v)
                        r, g, b = int(fr * 255), int(fg * 255), int(fb * 255)
                    self._set_all_reliable(r, g, b)
                else:
                    self._set_all_reliable(0, 0, 0, on=False)
            self._tls.stop.wait(self._frame_wait_dt())

    # ── Calibration Mapping ───────────────────────────────────────────────────

    def start_mapping(self):
        if self._mapping_active or self._mapping_scanning:
            return  # already in progress — ignore double-tap
        # Re-read sku_per_segment/sku_segments fresh off disk before this session's
        # discovery/grid-sizing uses them — cancel_mapping/rescan_mapping/_finish_mapping/
        # simulate_mapping all already do this, but start_mapping (the "hold Map" long-press) never
        # did, so a SKU already configured per-segment from an earlier session could still size the
        # very first grid of a fresh mapping pass as whole-device if _per_segment_skus happened to
        # be stale in memory (e.g. right after a server restart's initial resolve, or any other path
        # that touched it without a subsequent reload).
        self._resolve_seg_counts()
        self._mapping_old_map = list(self.light_map)
        self._mapping_error = None
        self._mapping_scanning = True
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_touched_lights = False
        # Reset immediately so stale values from last session don't show during scan
        self._mapping_ips = []
        self._mapping_current = 0
        self._mapping_assignments = []
        self._mapping_assigned_positions = set()
        self._mapping_dirs = {}
        self._mapping_segs = {}
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current_seg = 1
        self._mapping_found_count = 0
        self._mapping_lan_off_entries = []
        print("[Map] Starting calibration — scanning...")

        def _do_start():
            self._mapping_found_count = 0
            _ensure_bridge_prefixes_detected()
            def _on_found(count):
                self._mapping_found_count = count
            discovered = discover_govee(timeout=3.0,
                                        hint_ips=[ip for ip in self.light_map if ip is not None],
                                        on_found=_on_found)
            self._mapping_scanning = False
            self._mapping_lan_off_entries = govee_lan_off(discovered)
            if not discovered:
                print("[Map] No lights found for calibration.")
                self._mapping_error = "no_lights"
                return
            self._mapping_error = None
            self._mapping_ips = discovered
            self._mapping_current = 0
            self._mapping_assignments = []
            self._mapping_assigned_positions = set()
            # _mapping_active stays False until /mapping/grid is called
            print(f"[Map] Found {len(discovered)} light(s) — waiting for grid config")

        threading.Thread(target=_do_start, daemon=True).start()

    def _stop_mapping_loop(self):
        self._mapping_stop.set()
        if self._mapping_thread and self._mapping_thread.is_alive():
            self._mapping_thread.join(timeout=2)
        self._mapping_stop.clear()
        self._mapping_thread = None
        with self._strip_lock:
            self._strip_mapping_suppress.clear()

    def _light_mapping_bulb(self, disc_idx):
        """Continuous loop: active light = bright white, all others = near-black. If the active
        device is a strip/multi-zone device (segment count > 1), it instead shows a slow
        TRAVELING LIGHT — a bright dot running segment 1 → N in the current direction — so the
        operator can see which physical end is segment 1 (flip to match) and how far it extends
        (bump the segment count until the dot reaches the real end)."""
        self._stop_mapping_loop()
        ips = list(self._mapping_ips)
        if disc_idx >= len(ips):
            return

        # Resolve this device's segment count + direction for the chase from the live per-bulb
        # override stores (set by flip/segments before they restart the chase) — NOT re-read from
        # disk, which would race the async settings write and re-clobber a just-made flip. First
        # visit seeds the count from the SKU and the direction to the +1 default.
        sku = _last_scan_devices.get(ips[disc_idx], "")
        self._mapping_seg = self._mapping_segs.get(disc_idx, device_segments(sku))
        self._mapping_dir = self._mapping_dirs.get(disc_idx, 1)
        is_strip = self._mapping_seg > 1
        # Per-segment ("Strip" unchecked): place each segment individually. Instead of a chase, light
        # ONLY the segment currently being placed (self._mapping_current_seg) so the operator can see
        # which physical segment/bulb to map to a cell. Still razer-driven, so is_strip stays True.
        per_seg = is_strip and sku in self._per_segment_skus

        n = len(ips)
        self.virtual.resize(n)
        for i in range(n):
            if i == disc_idx:
                self.virtual.set_light(i, 200, 200, 200)
            else:
                self.virtual.set_light(i, 0, 0, 0, on=False)

        DIM = json.dumps({"msg": {"cmd": "colorwc", "data": {
            "color": {"r": 1, "g": 1, "b": 1}, "colorTemInKelvin": 0,
        }}}).encode()
        BRIGHT = json.dumps({"msg": {"cmd": "colorwc", "data": {
            "color": {"r": 200, "g": 200, "b": 200}, "colorTemInKelvin": 0,
        }}}).encode()
        active_ip = ips[disc_idx]

        # Every OTHER device is about to be hammered with raw colorwc (DIM/BRIGHT) below. Two
        # things must be true for that to be safe on a strip:
        #  1. It must not still be armed in razer streaming mode from the last scene — colorwc
        #     while razer is active is undefined (see StripDriver docstring) — observed to silently
        #     knock the physical strip out of streaming while the server's _razer_t bookkeeping
        #     still believes it's armed, so the flush loop keeps sending razer frames the hardware
        #     now ignores (dark strip during mapping AND after, until a manual restart).
        #  2. Its _strip_buf entry must be gone too — set_scene("off") (called right before this
        #     loop starts, see /mapping/grid) writes a near-black buffer for EVERY strip, not just
        #     the active one, and the flush loop keeps re-streaming that buffer as a razer frame
        #     every KEEPALIVE_S forever (nothing else ever clears it) — fighting this loop's raw
        #     colorwc DIM sends to the same ip the whole time this identify session runs, not just
        #     once. Previously only active_ip got popped/suppressed, leaving every OTHER strip in
        #     this exact fight — confirmed live via tcpdump (near-black razer frames landing on a
        #     strip that was never even the active device yet, dark instead of dim).
        # Both done once here (not per-tick) so this identify loop can't re-trigger the razer_exit
        # blink repeatedly; _strip_mapping_suppress is cleared wholesale by _stop_mapping_loop, so
        # marking every strip now is safe for the rest of this mapping session.
        with self._strip_lock:
            for i, ip in enumerate(ips):
                if device_segments(_last_scan_devices.get(ip, "")) <= 1:
                    continue
                self._strip_buf.pop(ip, None)
                self._strip_mapping_suppress.add(ip)
                if i != disc_idx and ip in self.strips._razer_t:
                    self.strips.razer_exit(ip)

        TRAIL_S = 0.45   # hold each segment fully ON this long after the head passes (time-based, so
                         # the comet stays bright at any chase speed — physical LEDs need ~0.5s to ramp)

        def _loop():
            pos = 0
            last_hit = []   # per-segment monotonic time the head last lit it (None = never)
            while not self._mapping_stop.is_set():
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    for i, ip in enumerate(ips):
                        # The strip drives itself below (chase); every OTHER device stays dim.
                        if i == disc_idx and is_strip:
                            continue
                        _sendto_safe(s, BRIGHT if i == disc_idx else DIM, ip, GoveeDriver.PORT, "mapping")
                finally:
                    s.close()
                if per_seg:
                    # Static: only the segment being placed glows; the rest sit at the (2,2,2) floor.
                    seg = max(1, self._mapping_seg)
                    k = min(max(1, self._mapping_current_seg), seg) - 1
                    cols = [(2, 2, 2)] * seg
                    cols[k] = (255, 255, 255)
                    self.strips.frame(active_ip, cols, force=True)
                elif is_strip:
                    seg = max(1, self._mapping_seg)
                    if len(last_hit) != seg:
                        last_hit = [None] * seg
                    # The dot runs along the physical segments; flip (_mapping_dir<0) reverses the
                    # travel so the operator can match it to how the strip is physically laid out.
                    # This does NOT move the on-screen arrow (that's positional — see _strip_arrow).
                    order = list(range(seg)) if self._mapping_dir > 0 else list(range(seg - 1, -1, -1))
                    now = time.monotonic()
                    last_hit[order[pos % seg]] = now
                    # A segment is full-bright (255) while inside its trail window, else the (2,2,2)
                    # floor — so at speed the head + a couple of trailing segs glow, a clean comet.
                    cols = [((255, 255, 255) if (t is not None and now - t < TRAIL_S) else (2, 2, 2))
                            for t in last_hit]
                    self.strips.frame(active_ip, cols, force=True)
                    pos += 1
                self._mapping_stop.wait(0.167 if is_strip else 0.6)

        self._mapping_thread = threading.Thread(target=_loop, daemon=True)
        self._mapping_thread.start()

    def assign_mapping_position(self, stage_idx):
        if not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        if stage_idx in self._mapping_assigned_positions:
            return
        disc_idx = self._mapping_current
        sku = _last_scan_devices.get(self._mapping_ips[disc_idx], "")
        per_seg = self._mapping_seg > 1 and sku in self._per_segment_skus
        if per_seg:
            # Placing one segment of a per-segment device. Record the cell, mark it occupied, and
            # stay on this device until all N segments are placed/skipped. Entries are appended in
            # physical-segment order, one per segment; a skipped segment (dont_use_current_segment)
            # appends None instead of a stage_idx at the same position — see _finish_per_seg_device.
            cells = self._mapping_seg_cells.setdefault(disc_idx, [])
            cells.append(stage_idx)
            self._mapping_assigned_positions.add(stage_idx)
            if len(cells) < self._mapping_seg:
                self._mapping_current_seg = len(cells) + 1
                self._light_mapping_bulb(disc_idx)   # light the next segment, same device
                return
            self._finish_per_seg_device(disc_idx)
            return
        else:
            self._mapping_assignments.append((disc_idx, stage_idx))
            self._mapping_assigned_positions.add(stage_idx)
            self._mapping_dirs[disc_idx] = self._mapping_dir   # remember this strip's chase direction
            self._mapping_current += 1
        if self._mapping_current >= len(self._mapping_ips):
            self._finish_mapping()
        else:
            self._light_mapping_bulb(self._mapping_current)

    def _apply_sku_whitelist_to_mapping(self):
        """SKU whitelist changed (Devices panel) while a mapping session already scanned.
        Exclude now-forbidden devices the same way "don't use this light" does
        (_mapping_excluded_disc) instead of leaving them assignable until the next full rescan
        — that's what let a disabled device keep showing up mid-session until the owner cancelled
        and re-held Map. Already-assigned devices are left alone."""
        if not self._mapping_ips:
            return
        whitelist = load_settings().get('sku_whitelist', [])
        if not whitelist:
            return
        assigned_disc = {d for d, _ in self._mapping_assignments}
        newly_excluded = False
        for i, ip in enumerate(self._mapping_ips):
            if i in assigned_disc or i in self._mapping_excluded_disc:
                continue
            if _last_scan_devices.get(ip, "") not in whitelist:
                self._mapping_excluded_disc.add(i)
                newly_excluded = True
        # If the device currently being chased just got excluded, skip past it — no depopulate
        # tap needed, it was never tied to a claimed position yet.
        if (newly_excluded and self._mapping_active and not self._mapping_awaiting_depopulate
                and self._mapping_current < len(self._mapping_ips)
                and self._mapping_current in self._mapping_excluded_disc):
            self._stop_mapping_loop()
            self._mapping_current += 1
            if self._mapping_current >= len(self._mapping_ips):
                self._finish_mapping()
            else:
                self._light_mapping_bulb(self._mapping_current)

    def _apply_per_segment_toggle_to_mapping(self):
        """The Devices panel's per-SKU "Strip" toggle (sku_per_segment) changed — that panel is
        reachable via a button in the mapping overlay's own footer specifically so it can be
        adjusted mid-session. is_strip/per_seg/segment-count are all resolved LIVE from
        _per_segment_skus/device_segments on every _light_mapping_bulb call — nothing about them
        is cached — so the only things that can be stale after a toggle are: (1) the CURRENTLY
        blinking device's chase, which computed its per_seg-ness when it started and won't notice
        a toggle until restarted, and (2) an ALREADY-CONFIRMED grid, sized before the toggle, that
        may not have enough free cells left for a device that just became per-segment (one cell
        per segment) — without this, a strip discovered and mapped for the very first time (Strip
        checked by default, needing just 1 cell) stayed stuck showing only 1 tappable position for
        the rest of that session even after switching it to per-segment mid-flow, requiring a
        cancel + full remap to actually get 15 individual circles."""
        if not self._mapping_ips or not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        if self._mapping_current >= len(self._mapping_ips):
            return
        disc_idx = self._mapping_current
        sku = _last_scan_devices.get(self._mapping_ips[disc_idx], "")
        if not sku:
            return
        seg = self._mapping_segs.get(disc_idx, device_segments(sku))
        per_seg = seg > 1 and sku in self._per_segment_skus
        needed = (seg if per_seg else 1) - len(self._mapping_seg_cells.get(disc_idx, []))
        if needed > 0 and self._mapping_grid_size > 0:
            free = sum(1 for i in range(self._mapping_grid_size)
                       if i not in self._mapping_assigned_positions
                       and i not in self._mapping_disabled_positions)
            if free < needed:
                self._mapping_grid_size += (needed - free)
        self._light_mapping_bulb(disc_idx)

    def _finish_per_seg_device(self, disc_idx):
        """All N physical segments of a per-segment device have each been either placed (a tap) or
        excluded (a None placeholder — the operator picked a real grid cell to hold that segment's
        hole via the depopulate flow, same as dont_use_current_light does for a whole device;
        see depopulate_position). Backfill the None entries with a neighboring placed cell so the
        per-segment color array stays well-formed for the hardware protocol (an excluded segment
        doesn't light up, so what color it's sent is unseen) — the actual grid hole those segments
        left behind already lives in _mapping_disabled_positions from the depopulate tap, this is
        purely about keeping the color-array length correct. Then hand off to the same "device
        complete" path assign_mapping_position used before this was split out."""
        entries = self._mapping_seg_cells.get(disc_idx, [])
        if all(c is None for c in entries):
            # Every segment on this device was individually excluded (each already got its own
            # grid hole via its own depopulate tap) — the device itself never claims a "home" cell,
            # so mark it excluded from the leftover-fill pass in _finish_mapping instead of trying
            # to place it.
            self._mapping_seg_cells.pop(disc_idx, None)
            self._mapping_excluded_disc.add(disc_idx)
        else:
            last = next(c for c in entries if c is not None)
            final = []
            for c in entries:
                if c is not None:
                    last = c
                final.append(last)
            self._mapping_seg_cells[disc_idx] = final
            self._mapping_assignments.append((disc_idx, final[0]))
            self._mapping_dirs[disc_idx] = self._mapping_dir
        self._mapping_current_seg = 1
        self._mapping_current += 1
        if self._mapping_current >= len(self._mapping_ips):
            self._finish_mapping()
        else:
            self._light_mapping_bulb(self._mapping_current)

    def dont_use_current_light(self):
        """"Don't use this light" (3rd retry-popup option). Mid-strip on a per-segment device this
        excludes just the CURRENT segment (see dont_use_current_segment) — otherwise (whole
        device, or a device with only 1 segment) the device being placed is excluded from the map
        entirely — never re-offered, never auto-filled into a leftover slot (see _finish_mapping).
        Either way, grid sizing already reserved a cell for this light/segment (_mapping_cells_needed),
        so we need the operator to say which cell should be the resulting hole — stop the chase and
        wait for a /mapping/depopulate tap instead of immediately advancing."""
        if not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        disc_idx = self._mapping_current
        sku = _last_scan_devices.get(self._mapping_ips[disc_idx], "")
        per_seg = self._mapping_seg > 1 and sku in self._per_segment_skus
        if per_seg:
            self.dont_use_current_segment()
            return
        self._stop_mapping_loop()
        # Defensive: if this device had already had some segments individually placed (real taps)
        # before landing here as a whole-device exclude — e.g. per_seg above evaluates differently
        # than it did on an earlier segment of the SAME device, such as a mid-strip segment-count
        # change — those cells must not stay stranded in
        # _mapping_assigned_positions forever (permanently "used" on the grid for a device that no
        # longer occupies any cell), which would silently eat extra grid slots beyond the one cell
        # the operator explicitly picks as the resulting hole.
        prev_cells = self._mapping_seg_cells.pop(self._mapping_current, None)
        if prev_cells:
            self._mapping_assigned_positions.difference_update(
                c for c in prev_cells if c is not None)
        prev_holes = self._mapping_seg_holes.pop(self._mapping_current, None)
        if prev_holes:
            self._mapping_disabled_positions.difference_update(prev_holes)
        self._mapping_seg_excluded_idx.pop(self._mapping_current, None)
        self._mapping_seg_depopulate = False
        self._mapping_excluded_disc.add(self._mapping_current)
        self._mapping_awaiting_depopulate = True

    def dont_use_current_segment(self):
        """Exclude just the segment currently blinking on a per-segment device (not the whole
        strip). Like dont_use_current_light, the grid reserved one cell per segment
        (_mapping_cells_needed), so the operator still needs to say which cell becomes THIS
        segment's hole — stop the chase and wait for a /mapping/depopulate tap.
        _mapping_seg_depopulate tells depopulate_position() to append the None placeholder and
        stay on this device/advance the segment, instead of treating it as a whole-device
        exclude."""
        if not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        self._stop_mapping_loop()
        self._mapping_seg_depopulate = True
        self._mapping_awaiting_depopulate = True

    def depopulate_position(self, stage_idx):
        """Completes dont_use_current_light() / dont_use_current_segment(): the tapped cell
        becomes the hole left by the excluded device/segment, reusing the exact same
        _mapping_disabled_positions set grid-config uses for pre-declared empty slots — so
        _finish_mapping needs no special-casing for this path. For a segment exclude
        (_mapping_seg_depopulate), stay on the same device and record the None placeholder in
        _mapping_seg_cells (mirrors a normal segment tap) instead of advancing to the next
        device."""
        if not self._mapping_active or not self._mapping_awaiting_depopulate:
            return
        if stage_idx in self._mapping_assigned_positions:
            return
        self._mapping_disabled_positions.add(stage_idx)
        self._mapping_awaiting_depopulate = False
        if self._mapping_seg_depopulate:
            self._mapping_seg_depopulate = False
            disc_idx = self._mapping_current
            cells = self._mapping_seg_cells.setdefault(disc_idx, [])
            cells.append(None)
            # Remember which real stage cell this segment's hole is, in the SAME order as the
            # None entries in `cells`, so undo (mid-strip or of a completed device) can find and
            # release the exact position instead of leaving it disabled forever.
            self._mapping_seg_holes.setdefault(disc_idx, []).append(stage_idx)
            # Remember the 0-based PHYSICAL segment index too (matches the eventual _seg_placements
            # ordering) so _finish_mapping can carry it into self._seg_disabled — the backfilled
            # cell this segment gets below is only there to keep the color array the right length,
            # it must never actually be driven live.
            self._mapping_seg_excluded_idx.setdefault(disc_idx, set()).add(len(cells) - 1)
            if len(cells) < self._mapping_seg:
                self._mapping_current_seg = len(cells) + 1
                self._light_mapping_bulb(disc_idx)
                return
            self._finish_per_seg_device(disc_idx)
            return
        self._mapping_current += 1
        if self._mapping_current >= len(self._mapping_ips):
            self._finish_mapping()
        else:
            self._light_mapping_bulb(self._mapping_current)

    def retry_mapping_bulb(self):
        if not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        self._light_mapping_bulb(self._mapping_current)

    def flip_mapping_strip(self):
        """Toggle which physical end is segment 1 (the traveling-light origin) WITHOUT moving the
        positional arrow, and restart the chase so the operator can match it to the real strip.
        Records the flip in the per-bulb store FIRST so the chase restart reads it back (not the old
        default) — otherwise the flip is immediately clobbered."""
        if not self._mapping_active:
            return
        new_dir = -self._mapping_dir
        self._mapping_dirs[self._mapping_current] = new_dir
        # Logged because the 2026-09-07 "Flip does nothing" report came with a settings.json whose
        # strip_dir was +1 for every strip, which could mean either "the operator didn't flip" or
        # "the flip isn't being recorded" — and there was no way to tell the two apart after the
        # fact. Pairs with the [Map] line _finish_mapping prints for the committed result.
        print(f"[Map] Flip: device {self._mapping_current} dir {self._mapping_dir} -> {new_dir}")
        self._light_mapping_bulb(self._mapping_current)

    def _mapping_current_sku(self):
        """SKU of the device currently being placed (empty when not mapping / out of range)."""
        if not self._mapping_active or self._mapping_current >= len(self._mapping_ips):
            return ""
        return _last_scan_devices.get(self._mapping_ips[self._mapping_current], "")

    def _mapping_excluded_ips(self):
        """IPs of devices marked "don't use this light" this session (_mapping_excluded_disc
        holds discovery indices) — used to keep every scan-derived count/warning (found_count,
        cells_needed, lan_off) in sync with what the operator actually decided to use."""
        return {self._mapping_ips[i] for i in self._mapping_excluded_disc
                if i < len(self._mapping_ips)}

    def _mapping_cells_needed(self):
        """Grid CELLS the discovered devices actually need — a per-segment strip ("Strip"
        unchecked) occupies one cell per segment, everything else one. The grid panel must size
        and auto-disable from this, not the device count, or the segments have nowhere to land
        (any segment on a disabled cell makes _finish_mapping drop the whole placement).
        Excludes "don't use this light" devices — they'll never occupy a cell."""
        total = 0
        for i, ip in enumerate(self._mapping_ips):
            if i in self._mapping_excluded_disc:
                continue
            sku = _last_scan_devices.get(ip, "")
            seg = self._mapping_segs.get(i, device_segments(sku))
            total += seg if (seg > 1 and sku in self._per_segment_skus) else 1
        return total

    def set_mapping_segments(self, delta=None, value=None):
        """Adjust the in-progress strip's segment count live (the operator bumps it until the
        traveling dot reaches the strip's real end). Records it in the per-bulb store so the chase
        restart reflects it immediately (no disk race), AND persists it for this SKU so every device
        of that type is recognized from now on. Clamped to [1, 56]; 1 = a plain flood."""
        if not self._mapping_active or self._mapping_current >= len(self._mapping_ips):
            return
        if value is not None:
            seg = int(value)
        else:
            seg = self._mapping_seg + int(delta or 0)
        seg = max(SEG_MIN, min(SEG_MAX, seg))
        self._mapping_segs[self._mapping_current] = seg
        sku = _last_scan_devices.get(self._mapping_ips[self._mapping_current], "")
        if sku:
            merged = dict(load_settings().get("sku_segments", {}))
            merged[sku] = seg
            save_settings_keys(sku_segments=merged)
        self._light_mapping_bulb(self._mapping_current)

    def undo_mapping(self):
        if not self._mapping_active:
            return
        if self._mapping_awaiting_depopulate:
            # "Don't use this light" was tapped (whole-device or a single segment) and never
            # resolved with a depopulate tap — undo the pending exclusion itself and re-light the
            # same device/segment, instead of leaving the flag stuck (which would silently route
            # every future stage tap to depopulate instead of assign) or falling through to pop an
            # unrelated earlier device.
            self._mapping_awaiting_depopulate = False
            if self._mapping_seg_depopulate:
                self._mapping_seg_depopulate = False
            else:
                self._mapping_excluded_disc.discard(self._mapping_current)
            self._light_mapping_bulb(self._mapping_current)
            return
        # Mid-way through a per-segment device: undo just the last segment decision (a placed cell
        # or a dont_use_current_segment None placeholder — both live in the same ordered list), stay
        # on this device.
        partial = self._mapping_seg_cells.get(self._mapping_current)
        if partial:
            last = partial.pop()
            if last is not None:
                self._mapping_assigned_positions.discard(last)
            else:
                holes = self._mapping_seg_holes.get(self._mapping_current)
                if holes:
                    self._mapping_disabled_positions.discard(holes.pop())
                    if not holes:
                        self._mapping_seg_holes.pop(self._mapping_current, None)
                excl = self._mapping_seg_excluded_idx.get(self._mapping_current)
                if excl:
                    excl.discard(len(partial))
                    if not excl:
                        self._mapping_seg_excluded_idx.pop(self._mapping_current, None)
            if not partial:
                self._mapping_seg_cells.pop(self._mapping_current, None)
            self._mapping_current_seg = len(partial) + 1
            self._light_mapping_bulb(self._mapping_current)
            return
        if not self._mapping_assignments:
            # No assignments left — go back to grid config instead of full cancel
            # Keep _mapping_grid_size and _mapping_disabled_positions so UI restores them
            self._stop_mapping_loop()
            self._mapping_active = False
            self._mapping_grid_configured = False
            self._mapping_current = 0
            self._mapping_assigned_positions = set()
            # Restore real driver; keep _mapping_ips/_mapping_found_count for inGridConfig
            self.light_map = list(self._mapping_old_map)
            if self.light_map:
                self.real = GoveeDriver(self.light_map)
                self.virtual.resize(len(self.light_map))
            self._resolve_seg_counts()
            self.set_scene("off", reason="map-undo")
            return
        disc_idx, stage_idx = self._mapping_assignments.pop()
        # If the undone device was placed per-segment, clear ALL its segment cells and re-place it
        # from segment 1 (undo of a completed per-segment device = redo the whole device).
        prev_cells = self._mapping_seg_cells.pop(disc_idx, None)
        if prev_cells:
            self._mapping_assigned_positions.difference_update(prev_cells)
        else:
            self._mapping_assigned_positions.discard(stage_idx)
        prev_holes = self._mapping_seg_holes.pop(disc_idx, None)
        if prev_holes:
            self._mapping_disabled_positions.difference_update(prev_holes)
        self._mapping_seg_excluded_idx.pop(disc_idx, None)
        self._mapping_current = disc_idx
        self._mapping_current_seg = 1
        self._light_mapping_bulb(disc_idx)

    def cancel_mapping(self):
        """Cancel out of the mapping overlay. If nothing ever actually left the pre-mapping state
        (see _mapping_touched_lights — scanning, grid-config, Rows/Devices toggles never drive the
        real lights, only a confirmed grid or Simulate do), there's nothing to restore: skip the
        light_map/real rebuild AND the forced set_scene("off") entirely, so a Rows-only or
        Devices-only visit to the mapping menu never disturbs the running show, even on Cancel."""
        touched = self._mapping_touched_lights
        self._stop_mapping_loop()
        self._mapping_active = False
        self._mapping_scanning = False
        self._mapping_error = None
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_found_count = 0
        self._mapping_ips = []
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current_seg = 1
        self._mapping_touched_lights = False
        if not touched:
            return
        self.light_map = list(self._mapping_old_map)
        if self.light_map:
            self.real = GoveeDriver(self.light_map)
            self.virtual.resize(len(self.light_map))
        self._resolve_seg_counts()
        self.requires_remap = False
        self._simulated = False
        self.set_scene("off", reason="map-reset")

    def rescan_mapping(self):
        """Re-run light discovery while staying in mapping mode."""
        if self._mapping_scanning:
            return
        self._stop_mapping_loop()
        self._mapping_scanning = True
        self._mapping_active = False
        self._mapping_error = None
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_ips = []
        self._mapping_current = 0
        self._mapping_assignments = []
        self._mapping_assigned_positions = set()
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current_seg = 1
        self._mapping_found_count = 0
        self._mapping_lan_off_entries = []

        def _do_rescan():
            _ensure_bridge_prefixes_detected()
            def _on_found(count):
                self._mapping_found_count = count
            discovered = discover_govee(timeout=3.0,
                                        hint_ips=[ip for ip in self._mapping_old_map if ip is not None],
                                        on_found=_on_found)
            self._mapping_scanning = False
            self._mapping_lan_off_entries = govee_lan_off(discovered)
            if not discovered:
                self._mapping_error = "no_lights"
                return
            self._mapping_ips = discovered
            self._mapping_current = 0
            self._mapping_assignments = []
            self._mapping_assigned_positions = set()
            # _mapping_active stays False until /mapping/grid is called
            print(f"[Map] Rescan found {len(discovered)} light(s) — waiting for grid config")

        threading.Thread(target=_do_rescan, daemon=True).start()

    def _stall_check(self):
        """Auto-recover a frozen rig: if a running (non-off) scene has sent no frame
        to the bulbs for STALL_S, its loop is dead or wedged — the bulbs sit on an old
        color while the UI keeps animating client-side. Respawn the current scene so
        the operator never has to manually re-command it. Cooldown prevents thrash."""
        # 'off' is static by design — it paints once and runs no frame
        # loop, so a growing frame-age is expected, not a stall. Skip them.
        if (self.current == 'off' or self._simulated or self._mapping_active
                or not self.light_map or not self.real):
            return
        age = time.monotonic() - self._last_frame_t
        if age < self.STALL_S:
            return
        now = time.monotonic()
        if now - self._last_stall_mono < 10:
            return
        self._last_stall_mono = now
        self._stall_count += 1
        self._last_stall = time.strftime("%Y-%m-%d %H:%M:%S")
        _crash_log(f"SCENE-STALL scene={self.current} no frame for {age:.1f}s — auto-restarting")
        _tm_event("STALL", f"{self.current}: no frame for {age:.1f}s — auto-restarted", sev=3, gap=0)
        threading.Thread(target=lambda: self.set_scene(self.current, reason="stall-restart"), daemon=True).start()

    def start_health_monitor(self):
        """Background loop that keeps offline_indices and lan_off fresh during normal
        use. Idempotent — safe to call from startup AND after every calibration (so
        the offline X / LAN-Control-off notice keeps updating, not just at boot).
        Uses a light targeted unicast probe of mapped IPs only (minimal RF traffic)."""
        if self._health_started:
            return
        self._health_started = True

        def _monitor():
            while True:
                time.sleep(30)
                # _sim_devices: probing 10.99.0.x would just mark every simulated light offline.
                if (not self.light_map or self._simulated or self._mapping_active
                        or self._sim_devices):
                    continue
                mapped = [ip for ip in self.light_map if ip is not None]
                found_set = set(discover_govee(timeout=2.0, hint_ips=mapped, broadcast=False))

                # Auto-reconnect: if any device didn't respond, check whether it moved to
                # a new DHCP IP (common for bridged 192.168.68.x devices). We match by the
                # stable Govee hardware device ID captured at mapping time.
                missing_ips = {ip for ip in mapped if ip not in found_set}
                if missing_ips:
                    dev_id_map = load_settings().get('device_id_map', {})
                    missing_with_id = [i for i, ip in enumerate(self.light_map)
                                       if ip in missing_ips and dev_id_map.get(str(i))]
                    if missing_with_id:
                        fresh = set(discover_govee(timeout=3.0, broadcast=True))
                        mapped_set = set(mapped)
                        for pos in missing_with_id:
                            old_ip = self.light_map[pos]
                            expected_id = dev_id_map[str(pos)]
                            for new_ip in fresh - mapped_set:
                                if _last_scan_ids.get(new_ip) == expected_id:
                                    self.light_map[pos] = new_ip
                                    if self.real and pos < len(self.real._ips):
                                        with self.real._lock:
                                            for d in (self.real._last, self.real._last_t):
                                                if old_ip in d:
                                                    d[new_ip] = d.pop(old_ip)
                                        self.real._ips[pos] = new_ip
                                    with self._strip_lock:
                                        if old_ip in self._strip_buf:
                                            self._strip_buf[new_ip] = self._strip_buf.pop(old_ip)
                                        if old_ip in self._strip_n:
                                            self._strip_n[new_ip] = self._strip_n.pop(old_ip)
                                    found_set.add(new_ip)
                                    mapped_set.add(new_ip)
                                    missing_ips.discard(old_ip)
                                    save_settings(list(self.light_map))
                                    print(f"[Reconnect] L{pos} {old_ip} → {new_ip} (auto)")
                                    _diag_record("RECONNECT", f"L{pos} {old_ip}→{new_ip} id={expected_id}")
                                    break

                ip2mac = _ip_to_mac()          # leases + ARP — covers bulbs holding no lease
                assoc = read_wifi_signal()     # MACs currently ASSOCIATED to the AP (truth)

                # Hysteresis: a mapped bulb must miss TWO consecutive probe cycles
                # (~60s) before we alarm — a single dropped UDP packet no longer trips
                # the warning. A successful probe clears it immediately.
                confirmed = set()
                for i, ip in enumerate(self.light_map):
                    if ip is None:
                        continue
                    if ip in found_set:
                        self._miss_counts[ip] = 0
                    else:
                        self._miss_counts[ip] = self._miss_counts.get(ip, 0) + 1
                    if self._miss_counts[ip] >= 2:
                        confirmed.add(i)

                # Split confirmed faults by LIVE AP ASSOCIATION (authoritative), not the
                # DHCP lease file — some bulbs hold an IP with no current lease, so a
                # lease check under-reports Wi-Fi membership. Still associated → on Wi-Fi
                # but not answering LAN (LAN Control off / firmware wedge); not associated
                # → genuinely left Wi-Fi.
                lan_off, dropped = [], []
                for i in sorted(confirmed):
                    ip = self.light_map[i]
                    entry = {"ip": ip, "mac": ip2mac.get(ip), "index": i}
                    (lan_off if ip2mac.get(ip) in assoc else dropped).append(entry)

                if confirmed != self.offline_indices:
                    for i in confirmed - self.offline_indices:
                        ip = self.light_map[i]
                        mac = ip2mac.get(ip)
                        # Still associated at drop time ⇒ the link was up but the bulb
                        # stopped answering us (firmware/LAN wedge — points at something
                        # WE sent). Gone from the AP ⇒ it left Wi-Fi (RF/deauth).
                        cause = ("ASSOCIATED (link up, stopped answering — flood/firmware?)"
                                 if mac in assoc else
                                 "GONE-FROM-AP (left Wi-Fi — RF/deauth?)")
                        _diag_record("DROP",
                            f"L{i} {ip} mac={mac} snr={assoc.get(mac, '?')} "
                            f"— {cause} | {_diag_bulb_trend(ip)}")
                        for ln in _ap_log_for_mac(mac):
                            _diag_record("APLOG", f"L{i} {ln}")
                        print(f"[Health] Light {i} ({ip}) went offline.")
                    recovered = self.offline_indices - confirmed
                    for i in recovered:
                        ip = self.light_map[i]
                        _diag_record("RECOVER",
                            f"L{i} {ip} back online | {_diag_bulb_trend(ip)}")
                        print(f"[Health] Light {i} ({ip}) back online.")
                    if recovered:
                        # A device that missed the initial connect scan (e.g. a strip slower
                        # to rejoin Wi-Fi than the bulbs after a reboot) got resolved with no
                        # known SKU at that point, so _resolve_seg_counts() defaulted it to a
                        # 1-segment flood (unrecognized-SKU fallback) — now that it's answered and
                        # _last_scan_devices has its real SKU, recompute so it picks up its
                        # true segment count without needing a manual Map.
                        self._resolve_seg_counts()
                    self.offline_indices = confirmed
                self.lan_off = lan_off
                self.dropped = dropped

        threading.Thread(target=_monitor, daemon=True).start()

        def _signal_monitor():
            # Samples the AP station table every SIGNAL_SAMPLE_S and keeps a
            # heavily-smoothed SNR per MAC (EMA) so a single noisy reading doesn't
            # swing the displayed level. iwinfo reads the existing association
            # list — no extra 2.4 GHz traffic.
            while True:
                time.sleep(self.SIGNAL_SAMPLE_S)
                self._stall_check()       # catch a dead/wedged scene loop and auto-restart
                self._highlight_check()   # release a stranded hold (dropped release POST)
                self._cached_proc_count = _stage_lighting_process_count()   # see __init__
                self._cached_ip_to_mac = _ip_to_mac()   # see __init__ and signal_levels()
                if self._simulated:
                    continue
                raw = read_wifi_signal()
                if not raw:
                    continue
                # Only track our bulbs' MACs — read_wifi_signal() returns EVERY station on
                # the AP (guest phones included), so keying the EMA on all of them would grow
                # unboundedly over a weeks-long uptime. Cap it to the mapped bulbs.
                ip2mac = self._cached_ip_to_mac
                bulb_macs = {ip2mac.get(ip) for ip in self.light_map if ip is not None}
                bulb_macs.discard(None)
                a = self.SIGNAL_EMA_ALPHA
                for mac, snr in raw.items():
                    if mac not in bulb_macs:
                        continue
                    prev = self.signal_ema.get(mac)
                    self.signal_ema[mac] = snr if prev is None else a * snr + (1 - a) * prev
                # Drop EMA entries for MACs that are no longer mapped bulbs (post-remap).
                for mac in list(self.signal_ema):
                    if mac not in bulb_macs:
                        del self.signal_ema[mac]

        threading.Thread(target=_signal_monitor, daemon=True).start()

        def _diag_sampler():
            """Every DIAG_SAMPLE_S, snapshot each mapped bulb: the packet rate WE sent
            it, its SNR (reads the AP table — no extra RF), whether it holds a Wi-Fi
            lease, and whether it's answering LAN. One SAMPLE line per cycle ties our
            TX behaviour to the bulb's link health for post-mortem correlation."""
            prev_tx, prev_t = {}, time.monotonic()
            while True:
                time.sleep(DIAG_SAMPLE_S)
                try:
                    if self._simulated or not self.light_map:
                        continue
                    now = time.monotonic()
                    elapsed = max(0.001, now - prev_t)
                    prev_t = now
                    lease_ips = {ip for _, ip in _dhcp_leases()}
                    ip_to_mac = _ip_to_mac()
                    with _DIAG_LOCK:
                        tx_snapshot = dict(_TX_PKTS)
                    bulbs, parts = {}, []
                    for i, ip in enumerate(self.light_map):
                        if ip is None:
                            continue
                        mac = ip_to_mac.get(ip)
                        tot = tx_snapshot.get(ip, 0)
                        pps = round((tot - prev_tx.get(ip, tot)) / elapsed, 1)
                        prev_tx[ip] = tot
                        # Smoothed SNR from the engine's EMA (matches /state, no extra RF).
                        ema = self.signal_ema.get(mac) if mac else None
                        snr = int(round(ema)) if ema is not None else None
                        online = i not in self.offline_indices
                        lease = ip in lease_ips  # holds a current DHCP lease (else ARP-only)
                        bulbs[ip] = {"i": i, "mac": mac, "pps": pps, "snr": snr,
                                     "online": online, "lease": lease}
                        # snr present ⇒ associated to the AP; lease shows DHCP state;
                        # lan shows whether it's answering our commands.
                        parts.append(
                            f"L{i}({ip}) tx={pps:.1f}/s snr={snr if snr is not None else '?'} "
                            f"lease={'Y' if lease else 'N'} lan={'Y' if online else 'N'}")
                    line = (f"SAMPLE scene={self.current} "
                            f"bps={self.tap.beat_seconds:.2f} | " + " | ".join(parts))
                    with _DIAG_LOCK:
                        _DIAG_RING.append({"ts": time.time(), "kind": "SAMPLE",
                                           "text": line,
                                           "data": {"scene": self.current, "bulbs": bulbs}})
                    _diag_write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + line)
                except Exception as e:
                    _crash_log(f"diag sampler error (continuing): {e!r}")

        threading.Thread(target=_diag_sampler, daemon=True).start()

    def signal_levels(self):
        """Per stage-position smoothed signal level for the UI. Returns a list
        parallel to light_map: None where unmapped or no reading yet,
        {"snr": None, "status": "lost"} where the bulb is offline (so we report
        the loss instead of a stale last-known level), else
        {"snr": dB margin, "status": good|fair|weak}."""
        offline = self.offline_indices
        # Resolve IP→MAC via leases AND ARP: a bulb associated to the AP with a healthy
        # signal but holding no current DHCP lease must still show its level (was a
        # blind spot — lease-only keying hid half the rig from the signal display).
        # Cached (refreshed every SIGNAL_SAMPLE_S by _signal_monitor) rather than read fresh here
        # — this used to call _ip_to_mac() (DHCP leases + /proc/net/arp file reads) on every
        # /state rebuild, measured 18-50ms per call, see [[chronic-cpu-load-strip-flush-beat-pulse]].
        ip_to_mac = self._cached_ip_to_mac if self.signal_ema else {}
        out = []
        for idx, ip in enumerate(self.light_map):
            if ip is None:
                out.append(None)
                continue
            if idx in offline:
                # Completely lost — don't keep showing the last good reading.
                out.append({"snr": None, "status": "lost"})
                continue
            ema = self.signal_ema.get(ip_to_mac.get(ip))
            if ema is None:
                out.append(None)
                continue
            snr = int(round(ema))
            status = ("weak" if snr < self.SIGNAL_WEAK_DB
                      else "fair" if snr < self.SIGNAL_FAIR_DB else "good")
            out.append({"snr": snr, "status": status})
        return out

    def _finish_mapping(self):
        grid_size = self._mapping_grid_size if self._mapping_grid_size > 0 else len(self._mapping_ips)
        disabled = self._mapping_disabled_positions
        new_map = [None] * grid_size
        for disc_idx, stage_idx in self._mapping_assignments:
            if 0 <= stage_idx < grid_size and stage_idx not in disabled:
                new_map[stage_idx] = self._mapping_ips[disc_idx]
        # Per-segment devices: ip -> [cell per segment]. Segment 1's cell holds the IP in new_map
        # (via _mapping_assignments above); segments 2..N occupy extra cells that must be RESERVED so
        # the skipped-light fill below can't drop another device onto them.
        seg_placements = {}
        seg_disabled = {}
        reserved = set()
        for disc_idx, cells in self._mapping_seg_cells.items():
            if len(cells) != self._mapping_segs.get(
                    disc_idx, device_segments(_last_scan_devices.get(self._mapping_ips[disc_idx], ""))):
                continue   # incomplete placement — skip (device falls back to grid extension)
            ip = self._mapping_ips[disc_idx]
            valid = [c for c in cells if 0 <= c < grid_size and c not in disabled]
            if len(valid) != len(cells):
                continue
            seg_placements[ip] = valid
            reserved.update(valid)
            # Segments individually excluded ("don't use this light") got backfilled above with a
            # neighboring cell purely to keep this array the right length — that cell alias is NOT
            # a real placement, so remember which indices those are (see self._seg_disabled) or the
            # real, working LED at that physical segment would light up live despite the map
            # showing nothing there.
            excl = self._mapping_seg_excluded_idx.get(disc_idx)
            if excl:
                seg_disabled[ip] = sorted(excl)
        # Fill unassigned (skipped) lights into non-disabled empty slots (never a reserved seg cell).
        # Excluded devices ("don't use this light") are dropped here too — they must NOT resurface
        # as a leftover fill, or depopulating one slot would just silently relocate the device to
        # another, defeating the whole point.
        assigned_disc = {d for d, _ in self._mapping_assignments}
        unassigned = [e for i, e in enumerate(self._mapping_ips)
                     if i not in assigned_disc and i not in self._mapping_excluded_disc]
        j = 0
        for i in range(grid_size):
            if new_map[i] is None and i not in disabled and i not in reserved and j < len(unassigned):
                new_map[i] = unassigned[j]; j += 1
        # new_map has None for disabled/empty positions, IPs for active ones

        self._stop_mapping_loop()
        self.light_map = new_map
        self.real = GoveeDriver(new_map)
        self.virtual.resize(grid_size)
        self.offline_indices = set()
        self.requires_remap = False
        self._mapping_active = False
        self._mapping_grid_configured = False
        self._mapping_found_count = 0
        self._mapping_ips = []
        self._mapping_excluded_disc = set()
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current_seg = 1
        self._simulated = False
        # Resolve which mapped indices are strips (segment count > 1) and carry each strip's
        # chosen traveling-light direction onto its final stage index, then persist both so a
        # phone joining mid-show — and the next restart — sees the same spatial layout.
        # seg_placements is written async (durability), so also apply it in-memory + rebuild the
        # slot table now, or the first frames would race the disk write and fall back to extension.
        self._resolve_seg_counts()
        self._seg_placements = {ip: list(c) for ip, c in seg_placements.items()}
        self._seg_disabled = {ip: set(k) for ip, k in seg_disabled.items()}
        # _strip_dir MUST be committed BEFORE _build_slots(), not after. Root cause of the
        # 2026-09-07 report "Flip ⇄ while mapping a strip doesn't actually reverse the segment
        # order": the flip is only ever consumed by _strip_coords(), which _build_slots() calls to
        # lay out each strip's segments. This block used to run AFTER the _build_slots() below (and
        # after the one _resolve_seg_counts() does internally), so BOTH rebuilds read the PREVIOUS
        # session's _strip_dir off disk — the flip the operator had just chosen and watched the
        # chase confirm landed in memory and in settings.json, but never reached the live slot
        # table. It only took effect on the next server restart, which is exactly why it read as
        # "the button does nothing." _strip_indices is populated by _resolve_seg_counts() above, so
        # this is safe to compute here.
        strip_dir = {}
        for disc_idx, stage_idx in self._mapping_assignments:
            if stage_idx in self._strip_indices:
                strip_dir[stage_idx] = self._mapping_dirs.get(disc_idx, 1)
        self._strip_dir = dict(strip_dir)
        self._build_slots()
        # Save stable device IDs so the health monitor can auto-reconnect a device
        # that came back on a new DHCP IP (common for bridged 192.168.68.x devices).
        device_id_map = {str(i): _last_scan_ids[ip]
                         for i, ip in enumerate(new_map)
                         if ip and _last_scan_ids.get(ip)}
        save_settings(new_map)
        save_settings_keys(strip_dir={str(k): v for k, v in self._strip_dir.items()},
                           device_id_map=device_id_map,
                           seg_placements=seg_placements,
                           seg_disabled=seg_disabled)
        print(f"[Map] Mapping complete: {new_map}  strips={sorted(self._strip_indices)}"
              f"  strip_dir={self._strip_dir}  mapping_dirs={self._mapping_dirs}")
        self.start_health_monitor()  # keep offline/LAN-off state fresh post-calibration

        # Go straight to Pulse on a fresh map (no disco intro), starting on red.
        self._update_staged_color(255, 0, 0)
        self.set_scene("pulse", reason="map-done")

    def sim_devices(self, spec, wire="loopback"):
        """Build a rig out of simulated devices: real drivers, real packets, no hardware.

        `spec` is like "4x15,1x1" — four 15-segment strips and one bulb. Session-only; nothing
        is written to settings.json.

        Two things make this different from simulate_mapping() above, and both are the whole
        point:

        1. It does NOT set self.real = None. simulate_mapping does, and the ~40 `if self.real:`
           guards then skip the entire driver — packet building, rate caps, locking, sockets —
           which makes it useless for stress testing. Here `real` is a genuine GoveeDriver and
           `strips` is the genuine StripDriver, so the 40Hz flush loop, the strip watchdog, the
           stall check, the roll pump and every scene all run for real. Only the final sendto
           is diverted (see _sendto_safe).
        2. It can actually make STRIPS. simulate_mapping can't: strip-vs-bulb is decided by
           _resolve_seg_counts looking the IP up in _last_scan_devices and calling
           device_segments(sku), and "0.0.0.0" isn't in that dict, so device_segments("")
           returns 1 and every simulated device is a flood. Rather than teach the classifier a
           new special case, seed it with real SKUs it already knows — H618F really is the
           15-segment strip on this rig, H14A1 really is a bulb — and let the existing code do
           the right thing with no new branches.

        Addresses come from 10.99.0.x: RFC1918, off the router's own subnet, so a stray packet
        can never reach somebody's real bulb."""
        global _SIM_WIRE, _SIM_IPS
        groups = []
        for part in str(spec).split(","):
            part = part.strip()
            if not part:
                continue
            count, _, seg = part.partition("x")
            groups.append((int(count), int(seg or 1)))
        if not groups:
            raise ValueError("empty sim spec")

        new_map, sim_ips = [], set()
        for count, seg in groups:
            for _ in range(count):
                ip = "10.99.0.%d" % (len(new_map) + 1)
                # H618F = 15 segments, H14A1 = 1, both already in SKU_SEGMENTS. Anything else
                # gets a synthetic SKU registered in the learned-segments cache instead.
                if seg == 15:
                    sku = "H618F"
                elif seg == 1:
                    sku = "H14A1"
                else:
                    sku = "SIM%d" % seg
                    SKU_SEGMENTS[sku] = seg
                _last_scan_devices[ip] = sku
                _last_scan_ids[ip] = "sim-%s" % ip
                new_map.append(ip)
                sim_ips.add(ip)

        _SIM_IPS = sim_ips
        _SIM_WIRE = wire if wire in ("loopback", "drop") else "loopback"
        self.light_map = new_map
        self.real = GoveeDriver(new_map)
        self.virtual.resize(len(new_map))
        self._resolve_seg_counts()
        self.offline_indices = set()
        self.requires_remap = False
        self._sim_devices = True
        n_strip = sum(c for c, s in groups if s > 1)
        n_seg = sum(c * s for c, s in groups if s > 1)
        print("[Sim] %d device(s): %d strip(s) / %d segments, %d bulb(s), wire=%s"
              % (len(new_map), n_strip, n_seg,
                 sum(c for c, s in groups if s == 1), _SIM_WIRE))
        _tm_event("SIM", "simulating %d devices (%d strip segments), wire=%s"
                  % (len(new_map), n_seg, _SIM_WIRE), sev=1, gap=0)
        self.set_scene("disco", reason="sim-start")
        return {"devices": len(new_map), "strips": n_strip, "segments": n_seg,
                "wire": _SIM_WIRE}

    def sim_off(self):
        """Drop the simulated rig. Does not attempt to re-adopt real lights — the startup
        retry loop does that on its own once _sim_devices is clear."""
        global _SIM_WIRE, _SIM_IPS
        _SIM_WIRE, _SIM_IPS = None, set()
        self._sim_devices = False
        self.light_map = []
        self.real = None
        self._resolve_seg_counts()
        _tm_event("SIM", "simulation off", sev=1, gap=0)
        return {"devices": 0}

    def simulate_mapping(self, grid_size, disabled_positions):
        """Set up a virtual stage grid with no real lights — session only, not saved."""
        self._stop_mapping_loop()
        self._mapping_scanning = False
        self._mapping_active = False
        self._mapping_error = None
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_found_count = 0
        self._mapping_ips = []

        disabled = set(disabled_positions)
        new_map = ["0.0.0.0"] * grid_size
        for i in disabled:
            if 0 <= i < grid_size:
                new_map[i] = None

        self.light_map = new_map
        self.real = None  # no UDP sends — _set_light skips real driver when None
        self.virtual.resize(grid_size)
        self._resolve_seg_counts()
        self.offline_indices = set()
        self.requires_remap = False
        self._simulated = True
        self._mapping_touched_lights = True   # left the pre-mapping map — cancel must restore it
        print(f"[Simulate] Virtual grid: {grid_size} positions, {len(disabled)} disabled")

        # Go straight to Pulse on a fresh map (no disco intro), starting on red.
        self._update_staged_color(255, 0, 0)
        self.set_scene("pulse", reason="map-done")


# ── HTTP Server ───────────────────────────────────────────────────────────────

STATE_CACHE_S = 0.1    # cap /state's recomputation rate to ~10Hz. The iPad polls at ~30Hz
                       # (_pollIntervalMs in ui/index.html), and the UI is a reference display
                       # allowed to lag — the real lights are not. This protects the audio
                       # capture thread's CPU/GIL budget from a handler that rebuilds a full
                       # per-light state dict (several O(lights) passes) on every request.
                       # Was 0.25 (4Hz): raised 2026-08-29 once a rebuild's own cost came down to
                       # ~30-80ms (from ~1.5-1.9s) after fixing the KEEPALIVE_S/audio-poll/proc-
                       # scan/signal_levels costs earlier this session — see
                       # [[chronic-cpu-load-strip-flush-beat-pulse]]. HIL-verify under real audio
                       # before trusting this value; a rebuild that's slow again (e.g. a future
                       # per-request I/O regression) will cost proportionally more at 10Hz than
                       # it did at 4Hz, so re-measure if cpu_load1 ever climbs unexpectedly.

METRICS_CACHE_S = 1.0        # delta responses — matches the sampler's own cadence
METRICS_FULL_CACHE_S = 5.0   # the one expensive response: a decimated full-history dump
DIAG_CACHE_S = 0.5     # /diag has no built-in caller-side throttling (unlike the iPad's /state
                       # polling) — it's a manual debugging endpoint, so nothing stopped a repeat-
                       # curl polling loop from re-serializing the WHOLE ring (up to 900 entries,
                       # ~75 minutes) on every single call. Live-measured 2026-08-25: polling /diag
                       # every 0.3-0.5s drove audio_skew from ~1s to 99s in about two minutes, then
                       # it recovered on its own once the polling stopped — this endpoint was
                       # capable of manufacturing the exact symptom it's meant to help diagnose.
DIAG_DEFAULT_ENTRIES = 200  # default cap on entries serialized per call, same reasoning as the
                       # cache above — most debugging only needs recent history; pass ?n=<count>
                       # for more (still bounded by the ring's own 900-entry maxlen).

def make_handler(engine: SceneEngine, virtual: VirtualDriver, tap: TapTempo):
    ui_file = Path(__file__).parent / "ui" / "index.html"
    _state_cache = {"t": 0.0, "body": None}
    _diag_cache = {"t": 0.0, "body": None}
    # Two tiers, and both matter. The delta tier matches the sampler's own 1Hz cadence, so a
    # client polling faster than that literally cannot obtain new data — it just re-serves
    # bytes. The full-history tier is slower still, because that response is the only
    # expensive one. Between them, no client (including a `while true; do curl; done`) can
    # make /metrics cost what /diag was once measured costing: polling it every 0.3-0.5s drove
    # audio_skew from ~1s to 99s in two minutes.
    _metrics_cache = {"t": 0.0, "body": None}
    _metrics_full_cache = {"t": 0.0, "body": None}

    class Handler(BaseHTTPRequestHandler):
        # Bound every blocking socket op (header readline + body rfile.read). Originally written
        # for a single-threaded server, where a /deploy POST cut off mid-upload (Mac walks off the
        # wifi/bridge while the body streams) left rfile.read() blocking forever on a
        # Content-Length that never arrives — the process stayed alive and LISTENing but never
        # accepted ANOTHER connection (every other client, iPad polling included, frozen out too),
        # and procd wouldn't restart it since it hadn't crashed (see the party_machine skill's
        # "Interrupted Deploy → Server Hang" section — this was that bug's root cause). The server
        # is threaded now (see ThreadingHTTPServerImpl below), so a hung request only ties up its
        # own thread's connection, not every client — but the timeout stays as defense-in-depth
        # against a request that's merely slow, not fully dead, and it bounds how long a stuck
        # thread lingers either way. 30s is far more than any legit request needs (a ~170KB deploy
        # over wifi is well under 1s); on timeout the read raises socket.timeout, the handler
        # unwinds, and the connection closes.
        timeout = 30

        def handle_one_request(self):
            # A timed-out / dropped connection raises socket.timeout (or a reset)
            # out of the base reader. Swallow it quietly so it doesn't spew a
            # traceback per drop; just mark the connection done and move on.
            try:
                super().handle_one_request()
            except socket.timeout:
                self.close_connection = True

        def do_GET(self):
            _PACE["http_reqs"] += 1   # counted, not recorded — /state alone is ~30Hz
            if self.path == "/":
                self._file(ui_file, "text/html")
            elif self.path == "/devices":
                self._json({ip: {"sku": sku} for ip, sku in _last_scan_devices.items()})
            elif self.path == "/settings":
                s = load_settings()
                self._json({"sku_whitelist": s.get("sku_whitelist", []),
                            "sku_names": s.get("sku_names", {}),
                            "bridge_prefixes": s.get("bridge_prefixes", []),
                            # Plug-and-play segment discovery: the learned per-SKU counts (so the
                            # Devices menu can show + edit them). The Govee API key is baked in.
                            "sku_segments": s.get("sku_segments", {}),
                            "seed_segments": SKU_SEGMENTS,
                            # SKUs placed per-segment ("Strip" checkbox unchecked): each segment is
                            # an individually mapped circle instead of one grid-extension square.
                            "sku_per_segment": s.get("sku_per_segment", []),
                            # Physical rows (front/back/audience, per _rows()) flagged to stop
                            # receiving runtime updates — frozen at their last color, not remapped.
                            "disabled_rows": sorted(engine._disabled_rows),
                            "row_count": len(engine._rows())})
            elif self.path == "/discover":
                # Diagnostic ONLY: report what's on the LAN. Never rebuilds the
                # live driver and never pushes a color — doing so used to flash
                # every responder bright white and could grab non-mapped/house
                # bulbs. Calibration (start/rescan_mapping) is the only path that
                # is allowed to change engine.real.
                ips = discover_govee(timeout=3.0)
                if ips:
                    print(f"Discovered Govee bulbs: {ips}")
                self._json({"discovered": ips, "connected": bool(ips),
                            "lan_off": govee_lan_off(ips)})
            elif self.path.startswith("/diag"):
                # Leaks ARP/lease tables and the full forensic log — never called by the iPad
                # UI (dev/debug tool only), so gating it can't brick a live show.
                if not _check_deploy_auth(self):
                    self.send_response(401); self.end_headers(); return
                if "net=1" in self.path:
                    # Router ground truth: who's really on the AP (leases/ARP/assoclist).
                    self._json(_net_snapshot())
                elif "file=1" in self.path:
                    # Raw durable log — pull the whole forensic file over HTTP (no SSH).
                    try:
                        txt = DIAG_LOG.read_text(errors="replace")[-400000:]
                    except OSError:
                        txt = "(no diagnostics log yet)\n"
                    body = txt.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", len(body))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    _now_d = time.monotonic()
                    if (_diag_cache["body"] is not None
                            and _now_d - _diag_cache["t"] < DIAG_CACHE_S):
                        self._json_bytes(_diag_cache["body"])
                        return
                    n_match = re.search(r"[?&]n=(\d+)", self.path)
                    n = min(int(n_match.group(1)), len(_DIAG_RING)) if n_match else DIAG_DEFAULT_ENTRIES
                    now = time.time()
                    with _DIAG_LOCK:
                        ring_slice = list(_DIAG_RING)[-n:]
                        entries = [{"ago": round(now - e["ts"], 1), "kind": e["kind"],
                                    "text": e["text"]} for e in reversed(ring_slice)]
                    events = [e for e in entries
                              if e["kind"] in ("DROP", "RECOVER", "APLOG",
                                               "AUDIO-LOCK", "AUDIO-DROP", "AUDIO-ERR",
                                               "AUDIO-WARMUP")]
                    body = json.dumps({"now": now, "sample_s": DIAG_SAMPLE_S,
                                "light_map": engine.light_map,
                                "events": events, "entries": entries}).encode()
                    _diag_cache["t"] = _now_d
                    _diag_cache["body"] = body
                    self._json_bytes(body)
            elif self.path.startswith("/metrics"):
                # Read-only session telemetry for the UI's Health panel. UNAUTHENTICATED, and
                # deliberately so: the UI carries no token (that's why it never calls /diag),
                # and every NUMBER here is already published by unauthenticated /state — load,
                # memory, audio backlog/shed/skew, stalls, last_exit. Event text is scene and
                # route names, not network topology. /diag stays gated because it sits beside
                # /deploy and can dump the raw log and ARP/lease tables; this can't do either.
                _qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    _since = int(_qs.get("since", ["0"])[0])
                except ValueError:
                    _since = 0
                _events_only = _qs.get("events", ["0"])[0] == "1"
                _full = (_since <= 0) and not _events_only
                _cache = _metrics_full_cache if _full else _metrics_cache
                _ttl = METRICS_FULL_CACHE_S if _full else METRICS_CACHE_S
                _now_m = time.monotonic()
                if _cache["body"] is not None and _now_m - _cache["t"] < _ttl:
                    self._json_bytes(_cache["body"])
                    return
                try:
                    body = json.dumps(_metrics_payload(_since, _events_only)).encode()
                except Exception as e:
                    body = json.dumps({"error": repr(e)}).encode()
                _cache["t"] = _now_m
                _cache["body"] = body
                self._json_bytes(body)
            elif self.path == "/state":
                _now_c = time.monotonic()
                if (_state_cache["body"] is not None
                        and _now_c - _state_cache["t"] < STATE_CACHE_S):
                    self._json_bytes(_state_cache["body"])
                    return
                # Rebuild cost, measured only on a genuine cache MISS — inside the early
                # return above it would record 0 and tell us nothing.
                _t_build = time.monotonic()
                sc = engine.staged_color
                _seg_cells = engine._segment_occupied_cells()
                _seg_lights = engine._segment_lights_state()
                _state_body = json.dumps({
                    "scene": engine.current,
                    # Monotonic, incremented once per real scene switch (see _start()) —
                    # synchronously true the instant a switch becomes real, well before the new
                    # scene's render thread paints anything. Lets the client tell "this poll is
                    # for a switch I already know about or a newer one" from "this poll started
                    # before my last tap and is stale" WITHOUT guessing at a wall-clock window
                    # (see the /scene handler's own comment for the bug this replaced).
                    "scene_gen": engine._gen,
                    "bpm": round(tap.bpm, 1),
                    "tempo_source": engine.tempo_source,
                    "audio_lock": engine.audio_tempo.locked,
                    "audio_confidence": round(engine.audio_tempo.confidence, 3),
                    "audio_no_signal": engine.audio_tempo.no_signal,
                    "audio_audible": engine.audio_tempo.audible,
                    # Seconds since the gate last saw anything — the number Auto Dim thresholds
                    # (AUDIO_DIM_QUIET_S/_SOUND_S). Published so a dim that fires too eagerly or
                    # too late can be diagnosed from rig_watch rather than by guessing which of
                    # the three silence clocks was responsible.
                    "audio_silent_for": round(engine.audio_tempo.silent_for, 2),
                    "audio_level": round(engine.audio_tempo.level, 4),
                    # Raw peak / current effective silence gate, same int16-peak units as
                    # AUDIO_SOUND_FLOOR — lets the level/gate debug readout show real numbers
                    # instead of the normalized 0-1 audio_level above.
                    "audio_level_raw": round(getattr(engine.audio_tempo, "level_raw", 0.0)),
                    "audio_gate": round(getattr(engine.audio_tempo, "gate", AUDIO_SOUND_FLOOR)),
                    # Per-channel raw peaks (same units) for the kick/snare level meter — lets the
                    # operator see at a glance whether either dongle is getting input at all.
                    "audio_kick_level_raw": round(getattr(engine.audio_tempo, "kick_level_raw", 0.0)),
                    "audio_snare_level_raw": round(getattr(engine.audio_tempo, "snare_level_raw", 0.0)),
                    "audio_kick_env": round(getattr(engine.audio_tempo, "kick_env", 0.0)),
                    "audio_snare_onset_env": round(getattr(engine.audio_tempo, "snare_onset_env", 0.0)),
                    # True while a manual Pulse/Off pick is still holding off Auto Dim's own
                    # undim (see AUTO_MANUAL_PARK_HOLD_S / request_scene's _manual_park_at stamp).
                    "auto_dim_manual_hold": (time.time() - engine._manual_park_at) < AUTO_MANUAL_PARK_HOLD_S,
                    "audio_skew": round(getattr(engine.audio_tempo, "clock_skew", 0.0), 3),
                    "audio_skew_lo": round(getattr(engine.audio_tempo, "clock_skew_lo", 0.0), 3),
                    "audio_backlog_s": round(getattr(engine.audio_tempo, "backlog_s", 0.0), 3),
                    "audio_shed_s": round(getattr(engine.audio_tempo, "shed_s", 0.0), 2),
                    # Warm-up episode tracking (see _capture_loop) — was reconstructed by
                    # hand from external polling scripts all night on 2026-08-24; now permanent.
                    "audio_warmup_active": bool(getattr(engine.audio_tempo, "warmup_active", False)),
                    "audio_last_warmup_s": round(getattr(engine.audio_tempo, "last_warmup_s", 0.0), 1),
                    "audio_shed_rate_sps": round(getattr(engine.audio_tempo, "shed_rate_sps", 0.0), 3),
                    "audio_warmup_flaps": getattr(engine.audio_tempo, "warmup_flaps", 0),
                    "audio_capture_busy_pct": round(getattr(engine.audio_tempo, "_capture_busy_s", 0.0), 0),
                    "audio_snare_merge_calls": getattr(engine.audio_tempo, "_snare_merge_calls", 0),
                    "audio_snare_merge_hits": getattr(engine.audio_tempo, "_snare_merge_hits", 0),
                    # 1-minute load average (POSIX, ~4 real cores on the router — see
                    # router-is-4-core-multiprocessing-plan) for the CPU diagnostic gauge.
                    "cpu_load1": round(os.getloadavg()[0], 2),
                    # OOM-pressure and process-count visibility over HTTP — see _mem_available_kb/
                    # _stage_lighting_process_count. Added specifically because SSH stops answering
                    # under exactly the load conditions these are meant to diagnose.
                    "mem_available_kb": _mem_available_kb(),
                    "stage_lighting_process_count": engine._cached_proc_count,
                    "pulse_off_ms": round(getattr(engine, "_pulse_fire_off", 0.0) * 1000, 1),
                    "pulse_enabled": engine.pulse_enabled,
                    "pulse_style": engine.pulse_style,
                    "pulse_rate": engine.pulse_rate,
                    "favorite_scenes": sorted(engine.favorite_scenes),
                    # On but NOT flashing is a real, common state (no lock, nothing audible,
                    # confidence under AUDIO_CONF_FLASH_MIN, Auto Dim parked, scene is off/strobe)
                    # and it used to be indistinguishable in the UI from on-and-flashing. The
                    # counter ticks once per actual flash, so the toggle can blink in step with the
                    # lamps instead of with a guess at the grid.
                    "pulse_firing": engine._pulse_firing,
                    "pulse_fire_seq": engine._pulse_fire_seq,
                    "silence_fallback_enabled": engine.silence_fallback_enabled,
                    "silence_active": engine._pulse_fallback_active,
                    "snare_period": engine.audio_tempo.snare_period,
                    "snare_contrast": round(engine.audio_tempo.snare_contrast, 2),
                    # The slot is the half of the answer the period cannot give: "every 2 beats" is
                    # only right if it is also the RIGHT 2. Published so the rig harness can score
                    # which beat the pattern claims, and the anchor so a flash time can be checked
                    # against it without guessing at the grid.
                    "snare_slot": engine.audio_tempo.snare_slot,
                    "snare_anchor_t": engine.audio_tempo.snare_anchor_t,
                    "lights": engine.virtual.state(),
                    "staged_color": {"r": sc[0], "g": sc[1], "b": sc[2]},
                    "speeds": engine.scene_speeds,
                    "scene_drifts": engine.scene_drifts,
                    "bri_min_strip": engine.bri_min_strip_target,
                    "bri_max_strip": engine.bri_max_strip_target,
                    "bri_min_bulb": engine.bri_min_bulb_target,
                    "bri_max_bulb": engine.bri_max_bulb_target,
                    "row_layout": engine.row_layout,
                    "row_variant": engine.row_variant,
                    "grid_cols": engine.grid_cols,
                    "target_fps": round(engine.target_fps, 1),
                    "beat_latency": engine.beat_latency,
                    "beat_sync": engine.beat_sync,
                    "auto": engine.auto_on,
                    **engine._auto_state_readout(),
                    "drift": engine.drift_amount,
                    "phase_origin": engine.phase_origin,
                    "live_color": {"r": engine.live_color[0], "g": engine.live_color[1], "b": engine.live_color[2]},
                    "bulb_count": len(engine.real.bulb_ips) if engine.real else 0,
                    "offline": list(engine.offline_indices),
                    "lan_off": engine.lan_off,
                    "dropped": engine.dropped,
                    "signal": engine.signal_levels(),
                    "last_exit": _LAST_EXIT,
                    "last_frame_age": round(time.monotonic() - engine._last_frame_t, 1),
                    "stalls": engine._stall_count,
                    "last_stall": engine._last_stall,
                    # Cells occupied by a per-segment device's segments 2..N read as None in
                    # light_map (device space holds the device once, at segment 1) — but they're not
                    # empty: they're circles. Exclude them so the UI doesn't offer them as free.
                    "empty_positions": [i for i, ip in enumerate(engine.light_map)
                                        if ip is None and i not in _seg_cells],
                    # Real, mapped positions whose row (Rows panel) or device type (Devices
                    # panel) is toggled off — visually distinct from empty_positions:
                    # something IS there, it's just paused.
                    "disabled_row_positions": sorted(engine._disabled_row_indices
                                                      | engine._disabled_sku_indices),
                    # Mapped strips: each one's direction + segment count, so the UI draws a
                    # square + direction arrow for it (the user-facing grid never renumbers/grows).
                    # per_segment strips are drawn as N individual circles instead (see segment_lights).
                    "strips": {str(i): {"segments": engine._seg_counts.get(i, 1),
                                        "direction": engine._strip_arrow(i)[1],
                                        "vertical": engine._strip_arrow(i)[0] == 'v',
                                        "per_segment": engine.light_map[i] in engine._seg_placements
                                            and _last_scan_devices.get(engine.light_map[i], "")
                                                in engine._per_segment_skus}
                               for i in engine._strip_indices},
                    # Per-segment device circles: cell -> its segment's live color (see above).
                    "segment_lights": _seg_lights,
                    # Grid-extension ("Strip" checked) devices: dev_idx -> every segment's live
                    # color, so the UI can paint the single square as a blur of N sub-squares.
                    "strip_colors": engine._strip_square_colors(),
                    "mapping": {
                        "active": engine._mapping_active,
                        "scanning": engine._mapping_scanning,
                        # "Don't use this light" devices are dropped from every scan-derived
                        # count below — the operator already decided not to use them, so they
                        # shouldn't count as "missing" or need explaining (see
                        # _mapping_excluded_disc / dont_use_current_light).
                        "found_count": engine._mapping_found_count - len(engine._mapping_excluded_disc),
                        # Cells the found devices need (per-segment strips count each segment).
                        # The grid panel's minimum/default/auto-disable math runs on THIS.
                        "cells_needed": engine._mapping_cells_needed(),
                        "lan_off": len([e for e in engine._mapping_lan_off_entries
                                        if e["ip"] not in engine._mapping_excluded_ips()]),
                        "error": engine._mapping_error,
                        "current": engine._mapping_current,
                        "total": len(engine._mapping_ips),
                        "assigned_positions": list(engine._mapping_assigned_positions),
                        "requires_remap": engine.requires_remap,
                        "grid_configured": engine._mapping_grid_configured,
                        "grid_size": engine._mapping_grid_size,
                        "disabled_positions": list(engine._mapping_disabled_positions),
                        # "Don't use this light" was tapped for the current device — the assign
                        # grid should ask "which position should stay empty?" instead of assigning.
                        "awaiting_depopulate": engine._mapping_awaiting_depopulate,
                        "simulated": engine._simulated,
                        # The bulb currently being placed: is it a strip, and its live direction +
                        # segment count — so the mapping overlay shows Flip ⇄ and segment +/-.
                        "is_strip": engine._mapping_active and engine._mapping_seg > 1,
                        "direction": engine._mapping_dir,
                        "segments": engine._mapping_seg,
                        "sku": engine._mapping_current_sku(),
                        # Per-segment ("Strip" unchecked) placement: the operator maps each segment
                        # individually. The overlay shows "Segment k of N" instead of Flip/segment
                        # controls (which only apply to grid-extension strips).
                        "per_segment": engine._mapping_active and engine._mapping_seg > 1
                                       and engine._mapping_current_sku() in engine._per_segment_skus,
                        "seg_index": engine._mapping_current_seg,
                    },
                }).encode()
                _state_cache["t"] = _now_c
                _state_cache["body"] = _state_body
                _PACE["state_build_ms"] = max(_PACE["state_build_ms"],
                                              (time.monotonic() - _t_build) * 1000.0)
                self._json_bytes(_state_body)
            else:
                self.send_response(404); self.end_headers()

        def do_POST(self):
            """Thin wrapper: time every user action and put it on the session timeline.

            One choke point rather than ~30 call sites, so it cannot drift out of sync as
            routes get added — and the concept already lived here alone (_USER_ACTIONS below).
            The `handled_ms` this yields for free is the number that says whether a lag is in
            the request or somewhere downstream of it.

            GETs are deliberately not recorded: /state alone is 30Hz and would bury everything."""
            _PACE["http_reqs"] += 1
            self._tm_payload = None
            _t0 = time.monotonic()
            try:
                return self._do_POST_inner()
            finally:
                try:
                    _route = self.path.split("?")[0]
                    if _route not in _TM_QUIET_ROUTES:
                        _ms = (time.monotonic() - _t0) * 1000.0
                        _extra = (" " + self._tm_payload) if self._tm_payload else ""
                        _tm_event("ACT", "%s%s [%s] %.0fms"
                                  % (_route, _extra, engine.current, _ms),
                                  sev=0, gap=0)
                except Exception:
                    pass

        def _do_POST_inner(self):
            # Any genuine user action resets the auto-cycler's idle countdown, so
            # auto won't change scene/color a moment after the user just did. (Auto
            # toggling, mapping, deploy and read-only paths are intentionally excluded.)
            _USER_ACTIONS = ("/scene/", "/tap", "/color", "/speed", "/tempo_source", "/pulse",
                             "/pulse_style", "/silence_fallback", "/favorites",
                             "/drift", "/brightness", "/highlight", "/settings", "/tapchase/")
            if any(self.path == p or self.path.startswith(p) for p in _USER_ACTIONS):
                engine.note_user_activity()
            if self.path.startswith("/scene/"):
                rest = self.path[len("/scene/"):]
                name, _, query = rest.partition("?")
                instant = "instant=1" in query   # hold/preview → snap, no roll-out, no beat-sync wait
                # Optional ?r=&g=&b=: stage this color as part of the SAME request that switches
                # the scene, instead of the client firing /color and /scene back to back. Added
                # 2026-09-07 for the hold-to-preview release path (hold Strobe, let go, land back
                # on the previous scene with the previous color), which is the one place that
                # always changes both at once. Two separate POSTs raced: nothing orders them, and
                # if /color landed AFTER /scene it set _color_dirty on the scene that had just
                # started — whose maintenance loop then washed the whole zone flat to the staged
                # color ("it comes back to a FULLY SOLID color everywhere"). If it landed after in
                # the other direction the scene simply opened on the held color instead of the
                # restored one. Doing it here is atomic under the engine's own _scene_lock —
                # _set_scene_locked clears _color_dirty itself, so there is no wash left pending —
                # and it saves a full network round-trip off the release, which is the rest of
                # what read as "the old scene doesn't come back smoothly".
                qs = urllib.parse.parse_qs(query)
                try:
                    cr, cg, cb = (int(qs[k][0]) for k in ("r", "g", "b"))
                except (KeyError, ValueError, IndexError):
                    pass
                else:
                    if all(0 <= v <= 255 for v in (cr, cg, cb)):
                        engine._update_staged_color(cr, cg, cb)
                # Answer honestly instead of accepting it and doing nothing. The engine refuses an
                # unknown name too (see _set_scene_locked), but a 200 for a scene that will never
                # appear is how a stale client stays broken quietly.
                if name not in SceneEngine.SCENE_NAMES:
                    self.send_response(400); self.end_headers(); return
                # 2026-08-28: back to a direct, synchronous request_scene() call — the
                # request_scene_async/_switch_worker indirection this used to go through existed
                # ONLY to keep a switch's cost (~0.3-0.5s: thread joins, entry setup, first sends)
                # from blocking the single-threaded HTTP server's one shared handler. The server is
                # threaded now (see ThreadingHTTPServerImpl), so blocking THIS request's own thread
                # no longer holds up any other client — the original justification is gone. What
                # the indirection left behind instead was a NEW race, exposed once two /scene POSTs
                # could genuinely run concurrently: request_scene_async wrote into one shared
                # latest-wins slot (self._switch_req) with no lock ordering against the HTTP layer,
                # so two overlapping presses could have the OLDER one clobber the slot after the
                # newer one, and the async worker would silently apply the wrong scene while both
                # requests' HTTP responses had already told their own clients they'd won — this
                # read to the user as "the tap undoes itself" days after the original single-
                # threaded-server version of that same symptom (see the now-stale comment below's
                # history) had supposedly been fixed. Calling request_scene() directly serializes
                # concurrent presses through the engine's own self._scene_lock instead of an
                # unguarded dict write, so whichever one actually finishes last is what wins —
                # never a silently dropped request.
                engine.request_scene(name, instant=instant,
                                      reason="preview" if instant else "user")
                self._json({
                    # Always the requested name, never engine.current: still true under beat_sync
                    # (request_scene defers to pending_scene + a Timer there, so engine.current
                    # isn't updated yet when this response is built), and harmless in the common
                    # non-beat_sync path above since request_scene already applied `name`
                    # synchronously by the time we get here — echoing it is simply correct either
                    # way, not a stale guess. Echoing engine.current here instead used to be wrong
                    # back when scene switches ran fully async off this response (see the removed
                    # request_scene_async) — that made setScene()'s own applyState() call "undo"
                    # the optimistic button press a moment before the next poll "redid" it.
                    "scene": name,
                    # NOT "lights" — root-caused 2026-08-28 as the actual cause of the "stage mock
                    # flashes back to the old scene" bug. request_scene() above returns as soon as
                    # the new scene's render thread is STARTED (_start(), stage_lighting.py ~10315),
                    # not once it's painted a frame — that thread is fire-and-forget. So
                    # engine.virtual.state() read here is still whatever the OUTGOING scene last
                    # painted. For a single isolated tap that's invisible (the stage mock was
                    # already showing that). After a rapid multi-tap (B, C, D within half a
                    # second), by the time this response for the winning tap comes back, that
                    # snapshot is genuinely stale (the very first scene, pre-tap) — and this
                    # response used to force it onto the stage mock directly via applyState(),
                    # with no staleness guard at all, reading as "it flashed back to the old
                    # scene" until the next poll() cycle quietly corrected it. There is no way to
                    # sample a correct "lights" value here — poll() is the only path that can ever
                    # be right (it runs continuously against a render loop that paints every
                    # ~25ms), so it's the only path that gets to touch lights at all now.
                    "scene_gen": engine._gen,
                    "bpm": round(tap.bpm, 1),
                    "drift": engine.drift_amount,
                })
            elif self.path == "/tap":
                old_beat_s = tap.beat_seconds
                tap.tap()
                # The auto-scene state machine's Tap Tempo Override fires once the operator
                # actually STOPS tapping, not on their first, roughest guess — see
                # note_tap_tempo_tap / note_tap_tempo_start.
                engine.note_tap_tempo_tap()
                # tap_bpm, not the value tap() returns: while Auto Tap is driving, .bpm IS the
                # audio override, so acting on it would hand the detector back its own estimate
                # and the tap would do nothing at all.
                tapped = tap.tap_bpm
                if tapped is not None:
                    # Hand the tap to the audio PLL as an authoritative setpoint — a tap is the
                    # operator overruling the kick detector, including deliberately halving or
                    # doubling the tempo (see _BeatPLL.seed_from_tap).
                    engine.audio_tempo.hint_from_tap(tapped, time.time())
                    if engine.tempo_source == "audio":
                        # The external override is what the rig actually reads, so the tap has to
                        # set it too or nothing changes until the PLL's next confirmed kick.
                        tap.set_external_bpm(round(tapped, 1))
                bpm = round(tap.bpm, 1)
                # Re-anchor the phase continuously onto the new tempo (see
                # _rephase_on_tempo_change) instead of snapping to a fixed reference —
                # keeps a running scene's swap cadence from freezing/resetting mid-tap.
                engine._rephase_on_tempo_change(old_beat_s, tap.beat_seconds)
                self._json({"bpm": bpm})
            elif self.path == "/tempo_source":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                mode = body.get("mode")
                if mode not in ("manual", "audio"):
                    self.send_response(400); self.end_headers(); return
                if mode != engine.tempo_source:
                    # The detector itself keeps listening either way (started once at boot) —
                    # this only switches whether it DRIVES the tempo, so flipping Auto Tap on
                    # adopts a lock it may have been holding for the whole song.
                    engine.tempo_source = mode
                    if mode == "audio":
                        engine.audio_tempo.adopt_now()
                    else:
                        tap.clear_external_bpm()
                    save_settings_keys(tempo_source=mode)
                self._json({"tempo_source": engine.tempo_source,
                            "audio_lock": engine.audio_tempo.locked})
            elif self.path == "/pulse":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                on = bool(body.get("on"))
                if on != engine.pulse_enabled:
                    if on:
                        engine.start_pulse()
                    else:
                        engine.stop_pulse()
                    save_settings_keys(pulse_enabled=on)
                self._json({"pulse_enabled": engine.pulse_enabled})
            elif self.path == "/pulse_style":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                style = body.get("style")
                if style not in ("soft", "medium", "hard", "reverse"):
                    self.send_response(400); self.end_headers(); return
                if style != engine.pulse_style:
                    engine.pulse_style = style
                    save_settings_keys(pulse_style=style)
                self._json({"pulse_style": engine.pulse_style})
            elif self.path == "/pulse_rate":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                rate = body.get("rate")
                if rate not in (0.5, 1, 2, 4):
                    self.send_response(400); self.end_headers(); return
                if rate != engine.pulse_rate:
                    engine.pulse_rate = rate
                    save_settings_keys(pulse_rate=rate)
                self._json({"pulse_rate": engine.pulse_rate})
            elif self.path == "/favorites":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                scene = body.get("scene")
                favorite = bool(body.get("favorite"))
                if scene not in SceneEngine.AUTO_SCENES:
                    self.send_response(400); self.end_headers(); return
                ok, err = engine.set_favorite(scene, favorite)
                self._json({"ok": ok, "error": err,
                            "favorite_scenes": sorted(engine.favorite_scenes)})
            elif self.path == "/silence_fallback":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                on = bool(body.get("on"))
                if on != engine.silence_fallback_enabled:
                    engine.silence_fallback_enabled = on
                    save_settings_keys(silence_fallback_enabled=on)
                    if on:
                        # Explicitly turning Auto Dim ON is exactly as strong an override as
                        # picking Pulse/Off itself — it must not sit blocked behind a manual-
                        # pick grace window left over from whatever scene the operator was
                        # just on (see request_scene's broadened _manual_park_at stamping).
                        # Not scoped to current in (pulse, off): on ANY other scene, if the
                        # room is already quiet, this clears the only remaining obstruction so
                        # _beat_pulse_loop's ordinary quiet_since/AUDIO_DIM_ENTER_S entry check
                        # can fire on its very next pass instead of waiting out a stale hold.
                        engine._manual_park_at = 0.0
                self._json({"silence_fallback_enabled": engine.silence_fallback_enabled})
            elif self.path == "/color":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine._update_staged_color(body["r"], body["g"], body["b"])
                engine._apply_drift_to_scene(from_color_change=True)
                # The wrapper can't read the body itself (this handler already consumed it),
                # so hand the summary back to it. Three such handoffs beats 30 call sites.
                self._tm_payload = "rgb(%s,%s,%s)" % (body["r"], body["g"], body["b"])
                sc = engine.staged_color
                self._json({"staged_color": {"r": sc[0], "g": sc[1], "b": sc[2]}})
            elif self.path == "/speed":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine.scene_speeds[body["scene"]] = int(body["speed"])
                save_presets(engine.scene_speeds, engine.scene_drifts)
                self._json({"speeds": engine.scene_speeds})
            elif self.path == "/settings":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                if "beat_sync" in body:
                    engine.beat_sync = bool(body["beat_sync"])
                if any(k in body for k in ("sku_segments", "sku_per_segment")):
                    # Plug-and-play segment discovery: manual per-SKU count override (the offline
                    # path — read the count off the Govee app, type it once, learned for that SKU).
                    # The Govee Developer API key for zero-touch cloud auto-discovery is baked in.
                    # sku_per_segment is the per-SKU "Strip" toggle (unchecked = per-segment circles).
                    def _merge_skus(data):
                        if "sku_per_segment" in body and isinstance(body["sku_per_segment"], list):
                            # SKUs mapped per-segment (Strip unchecked). Deduped, non-empty.
                            data["sku_per_segment"] = sorted({
                                str(s) for s in body["sku_per_segment"] if str(s).strip()})
                        if "sku_segments" in body and isinstance(body["sku_segments"], dict):
                            seg = dict(data.get("sku_segments", {}))
                            for k, v in body["sku_segments"].items():
                                try:
                                    seg[str(k)] = max(SEG_MIN, min(SEG_MAX, int(v)))
                                except (TypeError, ValueError):
                                    pass
                            data["sku_segments"] = seg
                    mutate_settings(_merge_skus)
                    # Re-resolve so a changed count takes effect on the live rig immediately.
                    engine._resolve_seg_counts()
                    if "sku_per_segment" in body:
                        # Live-refresh an in-progress mapping session (Devices is reachable from
                        # the mapping overlay's own footer button, precisely so a strip's "Strip"
                        # box can be unchecked mid-session instead of needing a cancel+remap — see
                        # _apply_per_segment_toggle_to_mapping).
                        engine._apply_per_segment_toggle_to_mapping()
                if any(k in body for k in
                       ("sku_whitelist", "sku_names", "bridge_prefixes")):
                    def _merge_devices(data):
                        if "sku_whitelist" in body:
                            data['sku_whitelist'] = body['sku_whitelist']
                        if "sku_names" in body and isinstance(body['sku_names'], dict):
                            # Keep only non-empty trimmed names so cleared fields fall
                            # back to the built-in defaults rather than persisting "".
                            names = {str(k): str(v).strip()
                                     for k, v in body['sku_names'].items() if str(v).strip()}
                            data['sku_names'] = names
                        if "bridge_prefixes" in body and isinstance(body['bridge_prefixes'], list):
                            # Extra subnet prefixes reachable across a bridge. Normalize each to a
                            # trailing-dot prefix ("192.168.68" → "192.168.68.") so startswith() is
                            # an exact-octet match and can't leak (e.g. .68 matching .680/.6).
                            prefixes = []
                            for p in body['bridge_prefixes']:
                                p = str(p).strip()
                                if p and not p.endswith('.'):
                                    p += '.'
                                if p:
                                    prefixes.append(p)
                            data['bridge_prefixes'] = prefixes
                    mutate_settings(_merge_devices)
                    if "sku_whitelist" in body:
                        # Live-freeze already-mapped devices of a now-excluded SKU (see
                        # _resolve_disabled_skus), and drop any not-yet-assigned matching device
                        # from an in-progress mapping session instead of leaving it stale until
                        # the next full rescan (see _apply_sku_whitelist_to_mapping).
                        engine._resolve_disabled_skus()
                        engine._apply_sku_whitelist_to_mapping()
                if "disabled_rows" in body and isinstance(body["disabled_rows"], list):
                    # Live-apply, like sku_per_segment — sticks even if the mapping overlay is
                    # later cancelled, because it's a runtime freeze, not a remap.
                    def _merge_rows(data):
                        rows = []
                        for r in body["disabled_rows"]:
                            try:
                                rows.append(int(r))
                            except (TypeError, ValueError):
                                pass
                        data["disabled_rows"] = sorted(set(rows))
                    mutate_settings(_merge_rows)
                    engine._resolve_disabled_rows()
                self._json({"beat_sync": engine.beat_sync})
            elif self.path == "/drift":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                amount = float(body["amount"])
                engine.scene_drifts[engine.current] = amount
                engine.set_drift(amount)
                save_presets(engine.scene_speeds, engine.scene_drifts)
                self._json({"drift": engine.drift_amount})
            elif self.path == "/brightness":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                # Accept 0..1 floats or 0..100 ints; set_brightness clamps + enforces the gap.
                # kind picks which slider this call is for — split strip/bulb 2026-09 (was one
                # shared window); defaults to strip for any older client that omits it.
                bmin = float(body["min"]); bmax = float(body["max"])
                kind = "bulb" if body.get("kind") == "bulb" else "strip"
                if bmin > 1.0 or bmax > 1.0:
                    bmin /= 100.0; bmax /= 100.0
                engine.set_brightness(bmin, bmax, kind)
                save_brightness(engine.bri_min_strip_target, engine.bri_max_strip_target,
                                 engine.bri_min_bulb_target, engine.bri_max_bulb_target)
                self._json({"bri_min_strip": engine.bri_min_strip_target,
                            "bri_max_strip": engine.bri_max_strip_target,
                            "bri_min_bulb": engine.bri_min_bulb_target,
                            "bri_max_bulb": engine.bri_max_bulb_target})
            elif self.path == "/rows":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                layout, variant, cols = apply_layout_from_body(engine, body, grid_size=engine._n())
                self._json({"row_layout": layout, "row_variant": variant, "grid_cols": cols})
            elif self.path == "/fps":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                fps = engine.set_speed_controls(target_fps=body.get("target_fps"))
                save_settings_keys(target_fps=fps)
                self._json({"target_fps": round(fps, 1)})
            elif self.path == "/auto":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                on = bool(body.get("on", False))
                engine.set_auto(on)
                save_settings_keys(auto_on=on)
                self._json({"auto": engine.auto_on})
            elif self.path == "/highlight":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                engine.set_highlight(body.get("indices", []))
                self._json({"highlight": sorted(engine._highlight)})
            elif self.path == "/sim":
                # Auth-gated, unlike the rest of the control surface. This route can replace
                # the light map, so an unauthenticated version could silently seize the rig
                # mid-set — that would be a bug, not a feature. The gate is what lets the HIL
                # harness add load on top of a real map without that risk.
                if not _check_deploy_auth(self):
                    self.send_response(401); self.end_headers(); return
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                try:
                    if body.get("off"):
                        self._json(engine.sim_off())
                    else:
                        self._json(engine.sim_devices(body.get("spec", "4x15,1x1"),
                                                      body.get("wire", "loopback")))
                except (ValueError, TypeError) as e:
                    self._json({"error": str(e)})
            elif self.path == "/tapchase/start":
                engine.tapchase_start()
                self._json({"tapchase": True})
            elif self.path == "/tapchase/stop":
                engine.tapchase_stop()
                self._json({"tapchase": False})
            elif self.path == "/mapping/start":
                engine.start_mapping()
                self._json({"mapping": "starting"})
            elif self.path == "/mapping/assign":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine.assign_mapping_position(int(body["index"]))
                self._json({"ok": True})
            elif self.path == "/mapping/retry":
                engine.retry_mapping_bulb()
                self._json({"ok": True})
            elif self.path == "/mapping/dont_use":
                engine.dont_use_current_light()
                self._json({"ok": True})
            elif self.path == "/mapping/depopulate":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine.depopulate_position(int(body["index"]))
                self._json({"ok": True})
            elif self.path == "/mapping/flip":
                engine.flip_mapping_strip()
                self._json({"ok": True, "direction": engine._mapping_dir})
            elif self.path == "/mapping/segments":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                engine.set_mapping_segments(delta=body.get("delta"), value=body.get("value"))
                self._json({"ok": True, "segments": engine._mapping_seg})
            elif self.path == "/mapping/undo":
                engine.undo_mapping()
                self._json({"ok": True})
            elif self.path == "/mapping/cancel":
                engine.cancel_mapping()
                self._json({"ok": True})
            elif self.path == "/mapping/rescan":
                engine.rescan_mapping()
                self._json({"ok": True})
            elif self.path == "/mapping/grid":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine._mapping_grid_size = int(body.get('grid_size',
                                                         engine._mapping_cells_needed()
                                                         or engine._mapping_found_count))
                engine._mapping_disabled_positions = set(body.get('disabled_positions', []))
                # Persist the row layout chosen during calibration so devices that join mid-show
                # (and the server's /state) match the calibrated config — fixes a phone joining after
                # an iPad calibration showing 1×8 instead of the calibrated 2×4 (or a 4-row grid).
                if 'layout' in body:
                    apply_layout_from_body(engine, body, grid_size=engine._mapping_grid_size)
                engine._mapping_grid_configured = True
                engine._mapping_active = True
                engine._mapping_touched_lights = True   # the identify chase is about to start for real
                def _start_assign():
                    engine.set_scene("off", reason="map-identify")
                    time.sleep(0.1)
                    engine._light_mapping_bulb(0)
                threading.Thread(target=_start_assign, daemon=True).start()
                self._json({"ok": True})
            elif self.path == "/mapping/simulate":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                grid_size = max(1, min(100, int(body.get('grid_size', 8))))
                disabled = body.get('disabled_positions', [])
                if 'layout' in body:
                    apply_layout_from_body(engine, body, grid_size=grid_size)
                engine.simulate_mapping(grid_size, disabled)
                self._json({"ok": True})
            elif self.path.startswith("/deploy"):
                # Unauthenticated code push = root RCE for anyone who can reach this port
                # (which, per the wan-zone firewall config, is anyone on whatever network
                # this router is bridged into, not just travel router guests) — gated below.
                # Never called by the iPad UI, so gating it can't brick a live show.
                if not _check_deploy_auth(self):
                    self.send_response(401); self.end_headers(); return
                fname = ''
                if '?f=' in self.path:
                    fname = self.path.split('?f=', 1)[1].split('&')[0]
                ALLOWED = {'stage_lighting.py', 'ui/index.html'}
                if fname not in ALLOWED:
                    self.send_response(400); self.end_headers(); return
                content_length = int(self.headers.get('Content-Length', 0))
                if content_length > 2_000_000:
                    self.send_response(413); self.end_headers(); return
                body = self.rfile.read(content_length)
                dest = Path(__file__).parent / fname
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(body)
                self._json({'ok': True, 'file': fname, 'bytes': len(body)})
                if fname == 'stage_lighting.py':
                    def _restart():
                        time.sleep(1.5)
                        # The audio capture subsystem runs in its OWN OS process (see
                        # AudioTempoDetector/router-is-4-core-multiprocessing-plan in memory) —
                        # os.execv only replaces THIS process's image, so without this the child
                        # is silently orphaned still holding /dev/dsp open (OSS capture devices
                        # are exclusive-open) and the freshly execv'd process would never be able
                        # to capture again.
                        engine.audio_tempo.terminate_child()
                        try:
                            os.execv(sys.executable, [sys.executable] + sys.argv)
                        except OSError as e:
                            # execv failed — never leave this half-updated process alive
                            # (its scene threads would keep driving the bulbs). Exit hard so
                            # procd respawns one clean instance.
                            _crash_log(f"EXIT execv restart failed: {e}")
                            os._exit(1)
                    threading.Thread(target=_restart, daemon=True).start()
            else:
                self.send_response(404); self.end_headers()

        def _json(self, data):
            self._json_bytes(json.dumps(data).encode())

        def _json_bytes(self, body):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", len(body))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path, mime):
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", len(body))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass  # silence request logs

    return Handler


class ThreadingHTTPServerImpl(socketserver.ThreadingMixIn, HTTPServer):
    """Plain HTTPServer serialized every request through one socket accept loop — a slow or stuck
    client (mid-/deploy upload, a big /diag?file=1 read) blocked every OTHER client, iPad polling
    included, for the same reason a dropped connection could wedge the whole process (see
    Handler.timeout's comment / the party_machine skill's "Interrupted Deploy → Server Hang").
    ThreadingMixIn spawns one thread per connection instead, so a slow request only holds up
    itself. Not the stdlib http.server.ThreadingHTTPServer (Python 3.7+; this router runs 3.6.5,
    confirmed via `python3 --version` over SSH) — same effect, built from the ThreadingMixIn that's
    been in socketserver since Python 2. daemon_threads=True so a still-hung request thread can't
    block process exit/restart the way the old single accept-thread hang used to.

    Engine state accessed from request handlers already assumes concurrent access from the scene
    threads, strip flush/watchdog loops, and the audio process reader — that's the majority of what
    a request touches, and none of it is new. The one place genuinely new concurrency shows up is
    two HTTP requests now able to race EACH OTHER (previously serialized by the single-threaded
    server); settings.json writes are the one shared-file resource that mattered, and every write
    path already goes through _settings_write_lock (save_settings/save_presets/save_brightness/
    save_settings_keys/mutate_settings) for exactly this kind of race, predating this change."""
    daemon_threads = True


def _kill_port(port):
    """Kill any process already listening on `port`. Uses netstat (busybox-compatible)."""
    try:
        out = subprocess.check_output(
            ["netstat", "-tlnp"],
            universal_newlines=True,
            stderr=subprocess.DEVNULL,
        )
        for line in out.splitlines():
            if f":{port} " not in line and f":{port}\t" not in line:
                continue
            parts = line.split()
            if not parts:
                continue
            pid_field = parts[-1]
            if '/' not in pid_field:
                continue
            pid = int(pid_field.split('/')[0])
            if pid == os.getpid():
                continue
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.5)
            # SIGKILL fallback: a stale instance that ignores SIGTERM would otherwise
            # keep its scene threads blasting UDP at the bulbs alongside us.
            try:
                os.kill(pid, 0)          # still alive?
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    except (subprocess.CalledProcessError, FileNotFoundError, ValueError, OSError):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bulbs", default="",
                    help="Comma-separated real bulb IPs (omit for auto-discovery)")
    ap.add_argument("--lights", type=int, default=8,
                    help="Number of virtual lights (default: 8)")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--discover", action="store_true",
                    help="Scan for Govee bulbs, print their IPs, and exit")
    # A startup flag rather than an env var: this server reads no environment today and that
    # is worth keeping. It also means sim can't be switched on by accident mid-party.
    ap.add_argument("--sim", default="",
                    help="Simulate devices instead of real ones, e.g. '4x15,1x1' = four "
                         "15-segment strips + one bulb. Real drivers and real packets; only "
                         "the final send is diverted. Works with no hardware at all.")
    ap.add_argument("--sim-wire", default="loopback", choices=("loopback", "drop"),
                    help="loopback (default): really sendto() a discard port, so the syscall "
                         "cost stays in the measurement. drop: skip the syscall entirely.")
    args = ap.parse_args()

    if args.discover:
        print("Scanning for Govee bulbs (3s)...")
        ips = discover_govee(timeout=3.0)
        if ips:
            print(f"Found {len(ips)} bulb(s):")
            for ip in ips:
                print(f"  {ip}")
        else:
            print("No Govee bulbs found.")
        return

    # Self-supervision: record this start, surface any prior OOM, capture future
    # crashes, and make procd respawn us forever. All router-guarded. Wrapped so a
    # diagnostic can NEVER prevent the lighting server from coming up.
    try:
        _install_crash_hooks()
        record_startup()
        _ensure_supervision()
        # First entry on the session timeline, carrying why the LAST session ended — so an
        # OOM or a crash-restart is the first thing visible in the panel rather than something
        # you have to go read crash.log over SSH to discover.
        _le = _LAST_EXIT or {}
        _tm_event("BOOT",
                  "started (prior exit: %s%s, restarts %s)"
                  % (_le.get("reason") or "none recorded",
                     ", OOM" if _le.get("oom") else "",
                     _le.get("restarts", "?")),
                  sev=(3 if _le.get("oom") else 1), gap=0)
    except Exception as _e:
        print(f"[selfheal] non-fatal init error, continuing: {_e}")

    virtual = VirtualDriver(n=args.lights)
    tap = TapTempo()

    if args.bulbs:
        ips = [ip.strip() for ip in args.bulbs.split(",") if ip.strip()]
        real = GoveeDriver(ips)
        # Never blast white on connect — the scene loop ("off" at startup) paints
        # the bulbs the correct color within ~1s via KEEPALIVE re-sends.
        mode = f"sim + {args.bulbs}"
    else:
        real = None
        mode = "sim only"

    engine = SceneEngine(virtual, real, tap)
    _engine_ref[0] = engine
    # Session telemetry starts here, unconditionally — NOT from start_health_monitor(), which
    # is skipped entirely in sim/mapping states. A performance record that stops existing in
    # exactly the configurations you'd want to stress-test is worse than none.
    _metrics_init()
    threading.Thread(target=_metrics_sampler, args=(engine,), daemon=True).start()
    try:
        _pruned = prune_dead_settings()
        if _pruned:
            print(f"[settings] Pruned dead key(s): {', '.join(_pruned)}")
    except OSError as e:
        print(f"[settings] Prune failed (harmless, keys are ignored anyway): {e}")
    settings = load_settings()
    saved_map = settings.get("light_map", [])

    # Restore tuned per-scene presets so the mixer starts where you left it.
    try:
        # Back-compat: the scene formerly called "alternate" is now "checkers" — remap any
        # persisted per-scene speed/drift so a router settings.json written before the rename
        # still applies its tuned values to the renamed scene.
        # Scene ids that have been renamed. Persisted per-scene speed/drift is keyed by id, so
        # without this a rename silently resets the operator's saved settings for that scene to
        # the defaults — the change looks cosmetic and quietly loses tuning.
        _SCENE_RENAMES = {"alternate": "checkers",     # pre-4-way-style
                          "mid": "centerfront",        # id now matches the "Center Front" button
                          "everywhere": "everywhereallatonce",
                          "white": "all",              # the "All" button; `all` is now the only id
                          "blackout": "off"}           # alias removed

        def _mig_scene(k):
            return _SCENE_RENAMES.get(k, k)
        engine.scene_speeds.update(
            {_mig_scene(k): int(v) for k, v in settings.get("scene_speeds", {}).items()})
        engine.scene_drifts.update(
            {_mig_scene(k): float(v) for k, v in settings.get("scene_drifts", {}).items()})
        if "row_layout" in settings:
            rl = int(settings.get("row_layout", 2))
            engine.row_layout = rl if rl in (1, 2, 3, 4) else 2
        if "row_variant" in settings:
            engine.row_variant = 'background' if str(settings.get("row_variant")) == 'background' else 'audience'
        if "grid_cols" in settings:
            engine.grid_cols = max(0, int(settings.get("grid_cols", 0)))
        # Restore each strip's persisted traveling-light direction (keyed by stage index).
        if isinstance(settings.get("strip_dir"), dict):
            engine._strip_dir = {int(k): (1 if int(v) >= 0 else -1)
                                 for k, v in settings["strip_dir"].items()}
        engine.set_speed_controls(target_fps=settings.get("target_fps", engine.target_fps))
        if "beat_latency_s" in settings:
            engine.beat_latency = max(0.0, min(0.5, float(settings.get("beat_latency_s", 0.10))))
        # Split strip/bulb brightness (2026-09, was one shared bri_min/bri_max pair). Prefer the
        # new per-type keys; an old settings.json with only the legacy shared pair seeds BOTH new
        # pairs from it (same values it already had) so nobody's brightness silently resets on the
        # first boot after this change.
        legacy_min = settings.get("bri_min")
        legacy_max = settings.get("bri_max")

        def _load_bri_pair(min_key, max_key):
            bmin = float(settings.get(min_key, legacy_min if legacy_min is not None else 0.0))
            bmax = float(settings.get(max_key, legacy_max if legacy_max is not None else 1.0))
            bmin = max(0.0, min(1.0, bmin))
            bmax = max(0.0, min(1.0, bmax))
            if bmax - bmin < 0.20:        # repair an impossible saved window
                bmax = min(1.0, bmin + 0.20)
            return bmin, bmax

        if any(k in settings for k in ("bri_min", "bri_max", "bri_min_strip", "bri_max_strip",
                                        "bri_min_bulb", "bri_max_bulb")):
            bmin_s, bmax_s = _load_bri_pair("bri_min_strip", "bri_max_strip")
            bmin_b, bmax_b = _load_bri_pair("bri_min_bulb", "bri_max_bulb")
            engine.bri_min_strip = engine.bri_min_strip_target = bmin_s
            engine.bri_max_strip = engine.bri_max_strip_target = bmax_s
            engine.bri_min_bulb = engine.bri_min_bulb_target = bmin_b
            engine.bri_max_bulb = engine.bri_max_bulb_target = bmax_b
        if engine.scene_speeds or engine.scene_drifts:
            print(f"[settings] Restored presets: "
                  f"{len(engine.scene_speeds)} speed(s), "
                  f"{len(engine.scene_drifts)} drift(s), "
                  f"brightness strip {int(engine.bri_min_strip*100)}-{int(engine.bri_max_strip*100)}% "
                  f"bulb {int(engine.bri_min_bulb*100)}-{int(engine.bri_max_bulb*100)}%")
    except (TypeError, ValueError) as e:
        print(f"[settings] Ignoring malformed presets: {e}")

    # The listener runs from boot regardless of mode, so Auto Tap is already locked to whatever
    # is playing by the time anyone flips it on (only the OUTPUT is gated on tempo_source — see
    # AudioTempoDetector). It polls for its USB dongle in the background, so this is safe even if
    # the dongle isn't plugged in yet. The mode itself is persisted (never the BPM, which always
    # relocks live) so the rig comes back up the way it was left.
    engine.audio_tempo.start()
    if str(settings.get("tempo_source", "manual")) == "audio":
        engine.tempo_source = "audio"
        print("[audio-tempo] Restoring audio tempo mode (waiting for USB audio device)")

    if bool(settings.get("pulse_enabled", False)):
        engine.start_pulse()
        print("[pulse] Restoring Beat Light mode")

    engine.silence_fallback_enabled = bool(settings.get("silence_fallback_enabled", False))
    _pulse_style = settings.get("pulse_style")
    if _pulse_style not in ("soft", "medium", "hard", "reverse"):
        # Migrate the old soft/hard-only bool (pre-4-way-style settings.json).
        _pulse_style = "hard" if settings.get("pulse_hard_enabled") else "medium"
    engine.pulse_style = _pulse_style
    _pulse_rate = settings.get("pulse_rate")
    if _pulse_rate not in (0.5, 1, 2, 4):
        _pulse_rate = 1
    engine.pulse_rate = _pulse_rate

    if bool(settings.get("auto_on", False)):
        engine.set_auto(True)
        print("[auto] Restoring Auto Scene")

    if args.sim:
        # Before the discovery/adopt machinery below, so it never races the sim map.
        try:
            engine.sim_devices(args.sim, args.sim_wire)
        except (ValueError, TypeError) as e:
            print(f"[Sim] bad --sim spec {args.sim!r}: {e}")
    elif not args.bulbs:
        def _attempt_connect():
            """Scan the LAN and, if any bulbs answer, build the real driver from the
            saved map (or adopt the discovered set) and start the health monitor.
            Returns True once connected. Safe to call repeatedly — this is both the
            boot path and the background self-heal retry.

            Never during Simulate mode: the operator explicitly asked for a virtual stage
            with no real lights (simulate_mapping sets engine.real = None), and without this
            guard the background retry below would rediscover real bulbs on the LAN, overwrite
            the simulated light_map, mark real bulbs offline (the unwanted "X"s), and resize
            the virtual grid down to however many real bulbs are mapped — exactly the reported
            "30+ lights collapse to 4" bug."""
            # _sim_devices for the same reason: a simulated rig's 10.99.0.x devices will never
            # answer a scan, so rediscovery would overwrite the sim map mid-run. One of exactly
            # three places where "fake devices, real drivers" has to suppress something —
            # the other two are the health monitor and the strip watchdog, both of which do
            # live discovery against IPs that cannot reply. Everything else stays live.
            if engine._simulated or engine._sim_devices:
                return False
            discovered = discover_govee(timeout=3.0)
            if not discovered:
                return False
            mapped_ips = [ip for ip in saved_map if ip is not None]
            # A lone bulb isn't a stage. Stay on the virtual 2×4 default until at least 2 real
            # lights are involved, so a single discoverable bulb can't collapse the whole stage
            # down to one dot. (Adopts normally — incl. remap/offline handling — once 2+ exist.)
            if max(len(mapped_ips), len(discovered)) < 2:
                return False
            if saved_map and len(discovered) > len(mapped_ips):
                engine.requires_remap = True
                engine.light_map = list(saved_map)
                engine.real = GoveeDriver(saved_map)
                engine.virtual.resize(len(saved_map))
                engine._resolve_seg_counts()
                print(f"[Govee] {len(discovered)} lights found but map has {len(mapped_ips)} — remap required.")
                engine.start_health_monitor()
                return True
            if saved_map:
                engine.light_map = list(saved_map)
                found_set = set(discovered)
                engine.offline_indices = {i for i, ip in enumerate(saved_map) if ip is not None and ip not in found_set}
            else:
                engine.light_map = list(discovered)
            engine.real = GoveeDriver(engine.light_map)
            engine.virtual.resize(len(engine.light_map))
            engine._resolve_seg_counts()
            print(f"[Govee] Connected — {len(engine.light_map)} position(s) mapped.")
            engine.start_health_monitor()
            return True

        def _startup_sequence():
            print("\n[Govee] Scanning for bulbs on LAN (3s)...")
            if _attempt_connect():
                # Boot straight into Disco and stay there (also overrides the Govee firmware
                # power-on BRIGHT WHITE default on the newly-connected real bulbs).
                #
                # reason="user" (not "boot") and the manual-park stamp below: without these,
                # this first-ever scene was IMMUNE to Auto Dim — a totally silent room right
                # after boot would arm (indicator green) but never actually pull the stage to
                # Pulse, because nothing had ever bought this pick the same 10s manual-park
                # grace window a real button press gets, so nothing was scheduled to expire and
                # trigger the deterministic manual_held_prev edge in _beat_pulse_loop. Explicit
                # user request 2026-08-24: boot's Disco should behave exactly like a manual
                # Disco press — arm immediately, then the ordinary 10s window plays out and
                # (if still quiet) pulls the stage into Pulse with the indicator going green,
                # same as pressing Disco by hand would.
                # Stamped BEFORE the switch, not after: _beat_pulse_loop runs on its own thread
                # from boot and could otherwise observe current=="disco" for a moment with the
                # park guard not yet in place (quiet_since may already be seconds old by the time
                # this runs), entering Pulse immediately instead of after the intended 10s window
                # — live-caught 2026-08-24, the very race this fix exists to close.
                engine._manual_park_at = time.time()
                engine.set_scene("disco", reason="user")
                return

            # No bulbs at boot. Do NOT give up to a permanent sim mode — after a
            # power-cycle/outage the bulbs are often still re-associating (Govee's
            # BLE→Wi-Fi handshake is slow), so the one-shot boot scan used to leave the
            # rig dark until someone manually restarted. Show the saved map in sim and
            # keep retrying; reconnect automatically the moment bulbs reappear.
            if len([ip for ip in saved_map if ip is not None]) >= 2:
                engine.light_map = list(saved_map)
                engine.virtual.resize(len(saved_map))
                print("[Govee] No bulbs found — sim mode with saved map; will keep retrying.")
            else:
                # No real rig (or just a stale single bulb) — keep the 2×4 sim default.
                engine.virtual.resize(args.lights)
                print(f"[Govee] No bulbs found — sim mode ({args.lights}-light default); will keep retrying.")

            def _retry_connect():
                while engine.real is None:
                    time.sleep(30)
                    if engine._mapping_active or engine._simulated or engine.real is not None:
                        continue   # calibration/Simulate owns the driver; or we connected meanwhile
                    try:
                        if _attempt_connect():
                            print("[Govee] Bulbs reappeared — reconnected automatically.")
                            # Push a frame to the now-real bulbs so they don't sit at the
                            # Govee firmware power-on BRIGHT WHITE. Resume the operator's
                            # scene, or fall back to Disco if still idle.
                            engine.set_scene(engine.current if engine.current and engine.current != "off" else "disco",
                                             reason="discovery-resume")
                            return
                    except Exception as e:
                        _crash_log(f"discovery retry error (continuing): {e!r}")
            threading.Thread(target=_retry_connect, daemon=True).start()

        threading.Thread(target=_startup_sequence, daemon=True).start()

    _kill_port(args.port)

    try:
        _s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        _s.connect(("8.8.8.8", 80))
        lan_ip = _s.getsockname()[0]
        _s.close()
    except OSError:
        lan_ip = "127.0.0.1"
    hostname = socket.gethostname()
    lan_url  = f"http://{lan_ip}:{args.port}"
    mdns_url = f"http://{hostname}.local:{args.port}"
    print(f"\nStage Lighting  [{mode}]")
    print(f"  LAN:   {lan_url}")
    print(f"  mDNS:  {mdns_url}  ← use this on iPad\n")
    if webbrowser:
        threading.Timer(0.5, lambda: webbrowser.open(lan_url)).start()

    # Sub-default GIL switch interval: with several compute threads (scene loop, strip
    # flush, HTTP) a woken sleeper measurably waited 100-500ms for the GIL (seen as both
    # audio-clock skew spikes and retired scene threads outliving their 0.5s join). 2ms
    # costs a little raw throughput but bounds those wakeups ~2.5x tighter.
    sys.setswitchinterval(0.002)
    handler = make_handler(engine, virtual, tap)
    for _attempt in range(10):
        try:
            server = ThreadingHTTPServerImpl(("", args.port), handler)
            break
        except OSError:
            if _attempt == 9:
                raise
            time.sleep(0.5)
    server.serve_forever()


if __name__ == "__main__":
    main()
