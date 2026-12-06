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
AUDIO_SOUND_FLOOR = 5000       # raw |sample| above this = "something is playing" (of 32767).
                               # The whole level gate, as of 2026-09-22 -- there used to be a
                               # second, relative half; see the note where AUDIO_SILENCE_REL was.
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
                               # As of 2026-09-22 this is only the DEFAULT. The number actually
                               # in force is settings `sound_floor`, carried live in
                               # _AudioShared.sound_floor and set from the slider on the BPM
                               # Detect page, so it can be tuned against the meter in the room
                               # rather than edited here and deployed. This constant is what a
                               # rig with no setting yet starts at. Note "unlocked" still reads
                               # purple, not red, for anything above the gate the PLL can't find
                               # a beat in.
# AUDIO_SILENCE_REL (0.06) lived here: a second, RELATIVE half of the gate, so a chunk also had
# to clear 6% of the recent music level. Removed 2026-09-22 on the owner's "get rid of that noise
# percentage", together with the loud_ema envelope that fed it.
#
# It was there because a fixed floor cannot be right at every volume, and nobody could reach the
# floor to change it. That is no longer true: the floor is now a slider on the BPM Detect page
# (settings `sound_floor`, live through _AudioShared.sound_floor), so the person standing in the
# room sets it against the meter they are looking at. Two thresholds where one is adjustable is
# the worse arrangement -- the relative half silently out-voted the slider at gig volume, which
# would have presented as a slider that does nothing, on some nights only.
#
# If silence detection ever feels wrong again, the answer is now the slider, not a constant here.
# AUDIO_LOUD_DECAY_S (6.0) lived here -- the time constant of the "recent music level" envelope
# that AUDIO_SILENCE_REL measured against. It has no other reader, so it went with it.
AUDIO_SIGNAL_RECHECK_S = 30.0  # once no_signal has held this long, re-apply the mixer gain (and at
                               # 2x this, reopen the device) once each, in case the dongle's gain
                               # collapsed or the capture went deaf. See _capture_loop's self-heal.
AUDIO_HEAL_MAX_INTERVAL_S = 600.0  # ceiling on the self-heal's escalating retry gap. A quiet room
                               # and a dead dongle are indistinguishable from inside the process, so
                               # the heal must never stop entirely — but it must not run at its
                               # opening cadence all night either: measured 66 AUDIO-HEAL records in
                               # 56 minutes in an empty room. See _SilenceHeal.
AUDIO_UI24_RETRY_S = 5.0       # cooldown between attempts to open the Ui24 mixer feed. Matches
                               # _find_device's own 5s /dev/dsp poll, so a mixer that comes up late
                               # is picked up on the same cadence a dongle is.
AUDIO_SOURCE_RECHECK_S = 15.0  # while a /dev/dsp dongle (the aux input) is happily capturing, how
                               # often to ask whether the Ui24 mixer has been plugged in since. The
                               # source used to be chosen ONCE per capture-loop entry, and a loop
                               # that is hearing audio never ends -- so a mixer plugged in mid-set
                               # was invisible until the process restarted (reported 2026-09-19:
                               # "it needs a restart for USB to work"). This is the whole reason
                               # that restart is no longer needed. 15s rather than the 5s
                               # _find_device polls at, because this runs INSIDE the realtime
                               # capture loop: the mixer waits a few extra seconds, and a rig that
                               # is running fine pays a /proc read three times a minute. See
                               # _AudioCaptureWorker._better_source_available.
AUDIO_FEED_STALL_S = 3.0       # a capture device that delivers NO bytes at all for this long is
                               # dead, and the loop reading it gives up so the source can be
                               # rebuilt. Silence is not absence: every source here streams
                               # continuously and sends zeros when the room is quiet, so "nothing
                               # arrived" can only mean the device went away.
                               #
                               # Without this, unplugging the mixer froze the whole rig.
                               # Ui24Source._run() catches the read error, sets .error and sleeps
                               # forever against a handle bound to a device index that no longer
                               # exists; its _Consumer pipes stay OPEN, so the capture loops never
                               # see EOF, never break, and sit in `if not ready: continue` for
                               # ever. Nothing then calls _ui24_source() -- _better_source_available
                               # returns False immediately when the mixer is already the device --
                               # so the rebuild-on-.error path it documents could never actually
                               # run, and the fallback to the aux dongle never happened. Worse,
                               # every published number (level, silent_for, mic_env, channel_levels)
                               # kept whatever value it held at the instant of the unplug, so Auto
                               # Dim read a permanently loud room and un-parked the stage.
                               # Reported and reproduced 2026-09-21 ("frozen, they update one more
                               # time after unplug and then stay... it appears to unsilence the rig
                               # because levels are pinned high").
                               #
                               # 3.0s, against a 0.5s select timeout: long enough that no scheduling
                               # hiccup on a loaded Pi can trip it (the mixer delivers a block every
                               # 8ms), short enough that a yanked cable costs a few seconds rather
                               # than the rest of the show.

AUDIO_UI24_DEAD_S = 3.0        # how long Ui24Source.error may stay set before _ui24_source() tears
                               # the source down and reopens it. Long enough to ride out a hiccup,
                               # short enough that a replugged cable comes back while you are still
                               # holding it. See _ui24_source.
AUDIO_UI24_STALL_S = 3.0       # no block from the mixer for this long = the reads are stuck (a dead card never raises): rebuild the source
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
UNDIM_BEAT_HOLD_S = 8.0        # Auto Tap: no Beat Light for this long after Auto Dim wakes on music.
                               # The dim means something changed -- the song may have ended and the
                               # next one started -- so even a confident lock may be the OLD song's
                               # tempo ("After coming back from auto dim ... dont let the beat light
                               # flash, because we cant trust the BPM confidence", 2026-10-17).
                               # 8 s is a GUESS (about 4 bars at 120); tune by eye.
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
# The OSS sample format we ask for, as a plain number. ossaudiodev is Linux-only, so reaching
# through the module for its constant crashes anywhere it is absent — which is every machine
# driving the rig off-router. The value is part of the OSS ABI and does not vary.
AFMT_S16_LE = ossaudiodev.AFMT_S16_LE if ossaudiodev is not None else 0x00000010

AUDIO_DSP_DEVICE = "/dev/dsp"  # OSS-compat node created by kmod-usb-audio + snd_pcm_oss
AUDIO_DSP_DEVICE_KICK = AUDIO_DSP_DEVICE  # kick capture keeps the historical single-dongle
                               # default — unchanged when only one dongle is plugged in
AUDIO_DSP_DEVICE_SNARE = "/dev/dsp1"  # optional second dongle, dedicated snare feed. When
                               # absent, snare falls back to being derived from the kick
                               # dongle's own buffer exactly as it always has (see
                               # _AudioCaptureWorker._snare_capture_loop).


def _asound_cards_text():
    """The ALSA card list, or None where there is no /proc to read (i.e. not Linux).

    One reader for the two callers that need it -- _detect_usb_dongle_dsp_paths, which maps the
    aux dongles to /dev/dspN, and _AudioCaptureWorker._usb_desk_present, which asks whether the
    Ui24 has been plugged in. Also the seam the hil tests substitute a fake card list at.
    """
    try:
        with open("/proc/asound/cards") as f:
            return f.read()
    except Exception:
        return None


def _device_name(device):
    """What to call a capture device in a log line: a /dev/dsp path, or the mixer feed's name.

    A _Consumer has no path -- printing its repr would put an object address in the log, which
    tells the next reader nothing about which input just died."""
    if isinstance(device, str):
        return device
    return "ui24:%s" % getattr(device, "name", "?")


_DESK_CARD = [""]   # the sound card the mixer input opens (ui24 "device"; "" = the Ui24): never taken for an aux dongle

# The two mono aux dongles are ONE input, "USB Aux" (2026-12-02, the owner): the first is the left side and the kick, the
# second the right side and the snare (the map's roles say which, so "Swap left/right" is just swapped roles).
AUX_CARD = "USB Aux"


def is_aux_card(name):
    """True for the USB Aux input. Not by the dongles' own name: a real 2-channel interface may call itself
    "USB Audio Device" too, and must stay a card of its own."""
    return " ".join(str(name or "").split()).lower() == AUX_CARD.lower()


def set_desk_card(name):
    """The capture child's mixer card changed (set_card, or its settings at start). USB Aux IS the dongles: no card to skip."""
    n = (name or "").strip()
    _DESK_CARD[0] = "" if n.lower() in ("", "ui24") or is_aux_card(n) else n


def _read_stream0(idx):
    try:
        with open("/proc/asound/card%d/stream0" % idx) as f:
            return f.read()
    except Exception:
        return None


def capture_channels_of(stream_text):
    """How many channels a card records, from its /proc/asound/cardN/stream0 text; 0 when it cannot record."""
    text = stream_text or ""
    if "Capture:" not in text:
        return 0
    chans = 0
    for ln in text.split("Capture:", 1)[1].splitlines():
        ln = ln.strip()
        if ln.startswith("Channels:"):
            try:
                chans = max(chans, int(ln.split(":", 1)[1]))
            except ValueError:
                pass
    return chans


def _detect_usb_dongle_dsp_paths():
    """Map the two mono-to-USB dongles to their OSS-compat /dev/dsp<N> nodes, in ascending ALSA
    card-index order -- L/kick first, R/snare second, matching how they're wired.

    /dev/dsp<N> corresponds 1:1 with ALSA card index N (confirmed on the Pi: /proc/asound/cards
    and /proc/asound/oss/devices agree that each card gets exactly one dsp minor, assigned in
    card order). AUDIO_DSP_DEVICE_KICK/SNARE assume the dongles ARE cards 0/1 -- true on the old
    OpenWrt router, which has no onboard sound, but false on the Pi: bcm2835 Headphones and two
    HDMI outputs claim cards 0-2 before any USB device enumerates, so the dongles land on
    /dev/dsp3+ and the hardcoded paths silently open the Pi's own (captureless) audio outputs
    instead -- no error, just permanently-zero levels. Skips the Ui24 itself (it never goes
    through this path -- see _ui24_source) and anything that isn't a USB-Audio card."""
    text = _asound_cards_text()
    if text is None:
        return []
    paths = []
    for line in text.splitlines():
        line = line.strip()
        if not line or not line[0].isdigit():
            continue
        try:
            idx = int(line.split(None, 1)[0])
        except ValueError:
            continue
        if "USB-Audio" not in line or "Ui24" in line:
            continue
        if _DESK_CARD[0] and _DESK_CARD[0].lower() in line.lower() and capture_channels_of(_read_stream0(idx)) != 1:
            continue        # the picked sound card (step 4) is the mixer input, not a dongle (a mono card is always a dongle)
        paths.append("/dev/dsp%d" % idx)
    return paths


def _dongle_dsp_path(i, fallback):
    """The i'th aux dongle's /dev/dsp node, or None when it is not plugged in.

    The hardcoded fallback (/dev/dsp, /dev/dsp1) is only for a box whose card list cannot be
    read at all. Where it CAN be read, a missing dongle is missing: on the Pi /dev/dsp is the
    headphone jack and /dev/dsp1 an HDMI output, and both always exist -- so falling back to them
    made the rig announce "listening to Aux (2 inputs)" 35s after the mixer dropped, when no aux
    was plugged in at all. That hid the loss from Health and spun both capture loops on
    OSError 22/12 from outputs that cannot record (seen live 2026-09-25)."""
    if _asound_cards_text() is None:
        return fallback
    dongles = _detect_usb_dongle_dsp_paths()
    return dongles[i] if len(dongles) > i else None
AUDIO_MIC_GAIN = 0             # OSS mixer gain (0-100) for the dongle's mic-in. Empirically tuned
                                # against a line-level aux source on the Sabrent adapter: the
                                # OSS default (0, i.e. muted) hears nothing, and typical "loud mic"
                                # gains like 90 clip a line-level signal solid at full-scale. 8
                                # gave a clean ~3.5k-14.5k peak swing (of 32767) with zero clipping.
                                # 8 -> 23 on 2026-09-21. The C-Media dongle's ALSA 'Mic' capture
                                # control runs 0-35 in 1dB steps from -12dB, so this is the only
                                # knob with real resolution: 8% lands on step 3 = -9.00dB, 23% on
                                # step 8 = -4.00dB. +5dB, against the owner's "aux is okay but could
                                # also be hotter, but not by quite as much" as the desk's 10dB.
                                # Measured before the change: peak 20131 of 32767 (-4.2dBFS) with
                                # clip=0, so the aux send at the mixer wants ~5dB taken back OUT or
                                # the loudest passages will start clipping. See _alsa_mic_gain --
                                # on the Pi this goes through amixer, not /dev/mixer.
                                # 23 -> 0 on 2026-10-31 (step 8 -> 0, -4.00dB -> -12.00dB, the
                                # floor of the control): measured same song across a live aux ->
                                # Ui24 switchover, /state audio_level_raw median 2734 on the aux vs
                                # 355 on the mixer (post its +15dB), 17.7dB apart. 8dB of that here,
                                # the rest in software -- see AUX_INPUT_GAIN_DB.
AUX_INPUT_GAIN_DB = 18.0       # -10 -> +5 (2026-11-02) -> +18 (2026-11-03). Re-matched with the
                                # dongles' AGC OFF (see _alsa_mic_gain), same song, mixer at 30:
                                # mixer mean ~1150 / rms ~1250, aux mean ~880 / rms ~900, so aux
                                # +3dB to match, then both +10 (user's call). Headroom now depends
                                # on the aux send: at +6 a hot send peaked 25547 of 32767.
                                # The 2026-10-31 notes below were measured WITH AGC on.
                                # Software trim on BOTH aux dongles (kick + snare), applied to the
                                # raw samples before anything reads them, like ui24's input_gain_db,
                                # so meter, gate and onsets move together and no threshold changes.
                                # The ALSA control bottoms out at -12dB (AUDIO_MIC_GAIN 0), 8dB
                                # short of the measured 17.7dB, so the remaining ~10dB lives here.
                                # Overridable without a deploy: settings.json aux.input_gain_db.
# Snare dongle reads consistently hotter than kick for comparable hits (user report 2026-08-29:
# "snare generally looks hotter than kick"). AUDIO_MIC_GAIN above is shared hardware mixer gain,
# identical for both dongles — this is a snare-only SOFTWARE trim instead, applied to the raw
# sample buffer in _snare_capture_loop before anything (level meter, silence gate, onset
# detection) derives from it, so the whole snare signal chain sees a uniformly quieter input, the
# same as an actual gain reduction would. Starting guess, tune by ear/eye — negative = quieter.
AUDIO_SNARE_GAIN_TRIM_DB = 0.0
AUDIO_SNARE_GAIN_TRIM = 10 ** (AUDIO_SNARE_GAIN_TRIM_DB / 20.0)


