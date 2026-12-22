"""Mood: the "vibe" of the music, measured against THIS song's own recent range.

Pure and stdlib-only on purpose: no audio device, no engine, no clock of its own. It is fed one
(loudness, bass) pair per frame and says which band the vibe is in (MOOD_DARK / MOOD_STANDARD / MOOD_CRAZY) and
whether a drop or a hit just happened. The live wiring (Auto Scene's "Mood" length) comes later;
until then this file is NOT in the hub's _HUB_PARTS list, and tools/tests load it by path.

What it measures (the owner's decisions, 2026-12-21): only two things.
  * loudness compared with the song's recent range (not an absolute level), and
  * bass/kick energy compared with ITS recent range.
Not busyness, not brightness.

Units: loud and bass are LINEAR amplitudes (any consistent scale: raw int16 peak/RMS, or 0..1).
Everything is turned into dB internally, so a copy of the same song at a different gain gives the
same bands (the range moves with the song). The only absolute number is `floor`, the Auto Dim
quiet threshold in the same units as `loud`: at or below it the room counts as silent, and that is
Auto Dim's job, so the band and the range are left alone.
"""
import math

MOOD_DARK, MOOD_STANDARD, MOOD_CRAZY = "DARK", "STANDARD", "CRAZY"
_DB_MIN = -90.0


def to_db(x):
    """Linear amplitude -> dB, with a floor so silence is a number, not -inf."""
    return 20.0 * math.log10(x) if x > 1e-4 else _DB_MIN


class _Range:
    """The recent range of one signal in dB: low/high percentiles over a sliding window.

    Sampled at `step_s` (not every frame) so the window is cheap and the percentiles are over
    TIME, not over however many frames the caller happens to send per second."""

    def __init__(self, window_s, step_s):
        self.n_max = max(8, int(window_s / step_s))
        self.step_s = step_s
        self.buf = []
        self._acc = 0.0

    def feed(self, db, dt):
        self._acc += dt
        if self._acc >= self.step_s:
            self._acc -= self.step_s
            self.buf.append(db)
            if len(self.buf) > self.n_max:
                del self.buf[0]

    def span_s(self):
        return len(self.buf) * self.step_s

    def percentile(self, q):
        if not self.buf:
            return _DB_MIN
        s = sorted(self.buf)
        return s[min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))]


class VibeState:
    """What feed() returns for one frame. Plain attributes; cheap to print."""
    __slots__ = ("band", "score", "loud_pos", "bass_pos", "silent", "warm", "events")

    def __init__(self, band, score, loud_pos, bass_pos, silent, warm, events):
        self.band, self.score = band, score
        self.loud_pos, self.bass_pos = loud_pos, bass_pos
        self.silent, self.warm, self.events = silent, warm, events


class Vibe:
    # Where the two signals sit inside their own range: 0 = bottom of the song's range, 1 = top.
    W_LOUD = 0.6                 # score = W_LOUD * loud_pos + (1 - W_LOUD) * bass_pos
    # Hysteresis bands on the score. A band is entered past the outer number and only left past
    # the inner one, so a score hovering on a line does not flip the lights every frame.
    DARK_IN, DARK_OUT = 0.33, 0.42
    CRAZY_IN, CRAZY_OUT = 0.68, 0.58
    RANGE_WINDOW_S = 40.0        # "this song's recent range"
    RANGE_STEP_S = 0.25
    LOW_Q, HIGH_Q = 0.10, 0.90   # ignore the odd quiet gap / single spike
    MIN_SPAN_DB = 10.0            # a flat song must not stretch a 1 dB wobble across the whole range
    LOUD_TAU_S = 2.0             # smoothing: how fast "how loud is it now" follows the music
    BASS_TAU_S = 1.5
    WARMUP_S = 8.0               # not enough of the song heard yet -> MOOD_STANDARD, no events
    HOLD_S = 1.0                 # a new band must hold this long before it is committed (the live
    #                              wiring passes ~1.5 beats' worth of seconds here)
    DROP_BASS_LEAD_DB = 3.0      # a drop needs the bass to have fallen this many dB MORE than loudness
    PEAK_DECAY_DB_S = 0.5        # the remembered recent high sags slowly, so an old high fades
    HIT_WINDOW_S = 30.0          # a hit only counts after a drop this recent

    def __init__(self, floor, hold_s=None, input_hold_s=0.0):
        self.floor = float(floor)
        self.hold_s = self.HOLD_S if hold_s is None else float(hold_s)
        # Input peak-hold. A kick/snare-only feed is silent between hits, so raw frame peaks
        # swing between loud and "nothing" many times a second. Holding the loudest recent value
        # for about a second turns that into a level the rest of the measure can use. 0 = off, for a
        # full mix (tuned that way). The silence floor is judged on the held value.
        self.input_hold_s = float(input_hold_s)
        self._recent = []        # (t, loud, bass) inside the hold window
        self.loud_rng = _Range(self.RANGE_WINDOW_S, self.RANGE_STEP_S)
        self.bass_rng = _Range(self.RANGE_WINDOW_S, self.RANGE_STEP_S)
        self.t = 0.0
        self._loud_db = None     # smoothed, dB
        self._bass_db = None
        self.band = MOOD_STANDARD     # committed band
        self._cand = MOOD_STANDARD    # band the score currently points at
        self._cand_t = 0.0       # how long it has pointed there
        self._prev_loud_pos = 0.5
        self._prev_bass_pos = 0.5
        self._peak_loud_db = _DB_MIN  # recent high (dB) before the band fell, for the drop test:
        self._peak_bass_db = _DB_MIN  # measured in dB because the 0..1 positions clamp at the bottom
        self._last_drop_t = -1e9

    def _smooth(self, old, new, dt, tau):
        if old is None:
            return new
        a = 1.0 - math.exp(-dt / tau)
        return old + a * (new - old)

    def _pos(self, rng, db):
        lo, hi = rng.percentile(self.LOW_Q), rng.percentile(self.HIGH_Q)
        span = max(hi - lo, self.MIN_SPAN_DB)
        mid = (hi + lo) / 2.0
        lo, hi = mid - span / 2.0, mid + span / 2.0     # a flat song sits mid-range, not at 0 or 1
        return min(1.0, max(0.0, (db - lo) / (hi - lo)))

    def feed(self, loud, bass, dt):
        """One frame. loud/bass linear amplitude, dt seconds since the last frame."""
        self.t += dt
        events = []
        if self.input_hold_s > 0:
            self._recent.append((self.t, loud, bass))
            cut = self.t - self.input_hold_s
            while self._recent and self._recent[0][0] < cut:
                self._recent.pop(0)
            loud = max(r[1] for r in self._recent)
            bass = max(r[2] for r in self._recent)
        silent = loud <= self.floor
        if silent:
            # Silence is Auto Dim's call. Keep the band and the range exactly as they were, and
            # restart the dwell so a quiet gap cannot half-commit a band.
            self._cand, self._cand_t = self.band, 0.0
            return VibeState(self.band, self._score_now(), self._prev_loud_pos,
                             self._prev_bass_pos, True, self._warm(), events)
        self._loud_db = self._smooth(self._loud_db, to_db(loud), dt, self.LOUD_TAU_S)
        self._bass_db = self._smooth(self._bass_db, to_db(bass), dt, self.BASS_TAU_S)
        self.loud_rng.feed(self._loud_db, dt)
        self.bass_rng.feed(self._bass_db, dt)
        lp = self._pos(self.loud_rng, self._loud_db)
        bp = self._pos(self.bass_rng, self._bass_db)
        score = self.W_LOUD * lp + (1.0 - self.W_LOUD) * bp
        warm = self._warm()
        if not warm:
            self._cand, self._cand_t = MOOD_STANDARD, 0.0
            self.band = MOOD_STANDARD
            self._prev_loud_pos, self._prev_bass_pos = lp, bp
            self._peak_loud_db, self._peak_bass_db = self._loud_db, self._bass_db
            return VibeState(self.band, score, lp, bp, False, False, events)
        want = self._want(score)
        if want == self._cand:
            self._cand_t += dt
        else:
            self._cand, self._cand_t = want, dt
        if want == self.band:
            # Steady: track the recent high, so the drop test measures the fall from it.
            self._peak_loud_db = max(self._loud_db, self._peak_loud_db - self.PEAK_DECAY_DB_S * dt)
            self._peak_bass_db = max(self._bass_db, self._peak_bass_db - self.PEAK_DECAY_DB_S * dt)
        elif self._cand_t >= self.hold_s:
            old, self.band = self.band, want
            events.extend(self._events(old, want, lp, bp))
            self._peak_loud_db, self._peak_bass_db = self._loud_db, self._bass_db
        self._prev_loud_pos, self._prev_bass_pos = lp, bp
        return VibeState(self.band, score, lp, bp, False, True, events)

    def _warm(self):
        return min(self.loud_rng.span_s(), self.bass_rng.span_s()) >= self.WARMUP_S

    def _score_now(self):
        return self.W_LOUD * self._prev_loud_pos + (1.0 - self.W_LOUD) * self._prev_bass_pos

    def _want(self, score):
        """The band the score points at, with hysteresis around the CURRENT committed band."""
        cur = self.band
        if cur == MOOD_DARK:
            if score > self.DARK_OUT:
                return MOOD_CRAZY if score >= self.CRAZY_IN else MOOD_STANDARD
            return MOOD_DARK
        if cur == MOOD_CRAZY:
            if score < self.CRAZY_OUT:
                return MOOD_DARK if score <= self.DARK_IN else MOOD_STANDARD
            return MOOD_CRAZY
        if score <= self.DARK_IN:
            return MOOD_DARK
        if score >= self.CRAZY_IN:
            return MOOD_CRAZY
        return MOOD_STANDARD

    def _events(self, old, new, lp, bp):
        out = []
        if new == MOOD_DARK and old != MOOD_DARK:
            # Drop: the vibe fell to MOOD_DARK while the room is still audibly playing (we are past the
            # silence gate), and the bass fell more than loudness did.
            fell_loud = self._peak_loud_db - self._loud_db
            fell_bass = self._peak_bass_db - self._bass_db
            if fell_bass - fell_loud >= self.DROP_BASS_LEAD_DB:
                out.append("drop")
                self._last_drop_t = self.t
        elif new == MOOD_CRAZY and old != MOOD_CRAZY:
            # Hit: back up to MOOD_CRAZY with the bass back near the top, soon after a drop.
            if bp >= 0.6 and self.t - self._last_drop_t <= self.HIT_WINDOW_S:
                out.append("hit")
        return out


class MoodInputSense:
    """Works out whether the feed is a kick/snare-only input ("drums") or a full mix ("mix").

    A drums-only feed is nearly silent between hits, so over ten seconds its low-ish frame levels
    sit far under its high ones; a full mix is dense, so they sit close together. Measured on real
    shows: the 30th percentile over the 90th is about 0.06 for kick+snare and 0.58-0.74 for full
    mixes. One ten-second window can mislead (a full mix in a breakdown dips low), so the call is
    the median of the last few windows, with a gap between the two thresholds so it does not flip.
    Until it has heard enough it says "drums", the usual setup."""
    WINDOW_S = 10.0
    KEEP = 9                     # windows the median is taken over (about 90 s)
    MIN_WINDOWS = 2
    DRUMS_BELOW, MIX_ABOVE = 0.20, 0.45

    def __init__(self, floor):
        self.floor = float(floor)
        self.kind = "drums"
        self._buf, self._t = [], 0.0
        self._ratios = []

    def feed(self, loud, dt):
        self._buf.append(loud)
        self._t += dt
        if self._t >= self.WINDOW_S:
            b = sorted(self._buf)
            self._buf, self._t = [], 0.0
            if b[-1] > self.floor:                       # a silent stretch says nothing about the feed
                p30, p90 = b[int(0.30 * (len(b) - 1))], b[int(0.90 * (len(b) - 1))]
                self._ratios.append(p30 / max(p90, 1e-9))
                del self._ratios[:-self.KEEP]
                if len(self._ratios) >= self.MIN_WINDOWS:
                    m = sorted(self._ratios)[len(self._ratios) // 2]
                    if m > self.MIX_ABOVE:
                        self.kind = "mix"
                    elif m < self.DRUMS_BELOW:
                        self.kind = "drums"
        return self.kind
