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


