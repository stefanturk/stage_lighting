#include "mood.h"
#include <math.h>
#include <string.h>
#include <algorithm>

namespace scenes {

constexpr double Vibe::STEP_S, Vibe::WARMUP_S;
static const double W_LOUD = 0.6, DARK_IN = 0.33, DARK_OUT = 0.42, CRAZY_IN = 0.68, CRAZY_OUT = 0.58, LOW_Q = 0.10, HIGH_Q = 0.90, MIN_SPAN_DB = 10.0, LOUD_TAU_S = 2.0, BASS_TAU_S = 1.5;

void Vibe::Range::feed(double db, double dt) {
  acc += dt; if (acc < STEP_S) return;
  acc -= STEP_S; buf[head] = (float)db; head = (head + 1) % N; if (n < N) n++;
  float s[N]; memcpy(s, buf, n * sizeof s[0]); std::sort(s, s + n);       // four times a second, 160 numbers at most
  auto at = [&](double q) { const int i = (int)nearbyint(q * (n - 1)); return (double)s[i < 0 ? 0 : i >= n ? n - 1 : i]; };
  lo = at(LOW_Q); hi = at(HIGH_Q);
}
double Vibe::Range::pos(double db) const {                                 // a flat song sits in the middle, not at 0 or 1
  const double l = n ? lo : -90.0, h = n ? hi : -90.0, span = fmax(h - l, MIN_SPAN_DB), mid = (h + l) / 2;
  return fmin(1.0, fmax(0.0, (db - (mid - span / 2)) / span));
}
MoodBand Vibe::want(double s) const {
  if (band_ == MOOD_DARK) return s > DARK_OUT ? (s >= CRAZY_IN ? MOOD_CRAZY : MOOD_STANDARD) : MOOD_DARK;
  if (band_ == MOOD_CRAZY) return s < CRAZY_OUT ? (s <= DARK_IN ? MOOD_DARK : MOOD_STANDARD) : MOOD_CRAZY;
  return s <= DARK_IN ? MOOD_DARK : s >= CRAZY_IN ? MOOD_CRAZY : MOOD_STANDARD;
}
MoodBand Vibe::feed(double loud, double bass, double dt) {
  silent_ = loud <= floor_db;
  if (silent_) { cand_ = band_; cand_t_ = 0; return band_; }                // Auto Dim's business: a quiet gap must not half-commit a band
  l_ = have_ ? l_ + (1 - exp(-dt / LOUD_TAU_S)) * (loud - l_) : loud;
  b_ = have_ ? b_ + (1 - exp(-dt / BASS_TAU_S)) * (bass - b_) : bass; have_ = true;
  loud_.feed(l_, dt); bass_.feed(b_, dt);
  score_ = W_LOUD * loud_.pos(l_) + (1 - W_LOUD) * bass_.pos(b_);
  if (!warm()) { band_ = cand_ = MOOD_STANDARD; cand_t_ = 0; return band_; }
  const MoodBand w = want(score_);
  if (w == cand_) cand_t_ += dt; else { cand_ = w; cand_t_ = dt; }
  if (w != band_ && cand_t_ >= hold_s) band_ = w;
  return band_;
}

int MoodScene::tick(double dt, bool parked, long beat, double beat_s, double loud, double bass, double floor_db) {
  if (parked) { resync_ = true; return -1; }
  v_.floor_db = floor_db; v_.hold_s = 1.5 * fmax(0.05, beat_s);
  if (!(dt > 0 && dt < 0.5)) return -1;                                     // the first tick, or a long stall
  const int b = v_.feed(loud, bass, dt);
  if (!v_.warm() || v_.silent()) return -1;
  if (resync_) { applied_ = b; resync_ = false; return -1; }
  if (b != seen_) { seen_ = b; since_ = beat; }
  if (b == applied_ || beat % 4 || beat / 4 == last_bar_ || beat - since_ < MIN_AGE_BEATS) return -1;
  last_bar_ = beat / 4; applied_ = b;
  return b;
}

}  // namespace scenes
