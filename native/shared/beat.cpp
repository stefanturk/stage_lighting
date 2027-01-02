#include "beat.h"
#include <math.h>
#include <string.h>

namespace scenes {

// From Stage Lighting parts/01_tap_tempo.py (AUDIO_* of the same name)
static const double BPM_MIN = 50, BPM_MAX = 220, PRIOR_BPM = 155, PRIOR_SIGMA = 0.65, MIN_PEAK = 1.6, MID_RATIO = 0.45;
static const int OCTAVE_WALK = 2;
// The plug's own
static const double SPLIT_HZ = 150;
static const double TOL = 0.04;          // two tempo readings this close are the same tempo
static const int LOCK_VOTES = 3;         // readings in a row (1 a second) that must agree to lock
static const int CHANGE_VOTES = 4;       // ... to move a locked clock to a different tempo
static const int MAX_MISSES = 8;         // seconds with nothing that backs up the current tempo before the lock is dropped
static const double PULSE_LOCK = 0.16;   // how alike the sound is one beat later (0..1). Measured: plain noise 0.08 typical, music 0.17-0.7
static const double PULSE_KEEP = 0.10;   // a locked clock may lean on weaker evidence, so a breakdown does not drop it
static const int OCTAVE_VOTES = 10;      // half, double or 3:2 of the current tempo is usually the same song misread, so be stubborn
static const double QUIET_DB = 45;       // ESTIMATE: below this the room counts as silent
static const int QUIET_BINS = 300;       // 3 s of silence drops the lock and the history
static const double SPL_AT_FS = 120;     // ICS-43434 datasheet: 94 dB SPL reads -26 dBFS (0 dBFS = a full-scale sine)

uint8_t BeatTracker::level() const {     // 40 dB -> 0, 100 dB -> 100 (ESTIMATE, set for real with the mic in the shell)
  double v = (db_ - 40.0) / 60.0 * 100.0;
  return v <= 0 ? 0 : v >= 100 ? 100 : (uint8_t)(v + 0.5);
}

// Stage Lighting flashes at 60 % on a shaky lock and 100 % on a sure one. The plug has no such number, so it goes by how alike the sound is
// one beat later: just enough to lock = 60 %, 0.45 and up = 100 %. ESTIMATE, to be tuned by eye.
double BeatTracker::sure() const {
  double v = 0.6 + 0.4 * (pulse_ - PULSE_LOCK) / (0.45 - PULSE_LOCK);
  return !locked_ ? 0 : v < 0.6 ? 0.6 : v > 1 ? 1 : v;
}

void BeatTracker::feed(const float* s, int n) {
  static const float a = (float)(1.0 / (1.0 + (RATE / (double)DECIM) / (2 * M_PI * SPLIT_HZ)));
  for (int i = 0; i < n; i++) {
    float v = s[i];
    sumSq_ += (double)v * v; sumN_++;
    acc_ += v;
    if (++accN_ < DECIM) continue;
    float x = acc_ / DECIM; acc_ = 0; accN_ = 0;
    lp1_ += a * (x - lp1_); lp2_ += a * (lp1_ - lp2_);
    float lo = fabsf(lp2_), hi = fabsf(x - lp2_);
    if (lo > pkLo_) pkLo_ = lo;
    if (hi > pkHi_) pkHi_ = hi;
    if (++binN_ >= BIN_LEN) { bin(pkLo_, pkHi_); pkLo_ = pkHi_ = 0; binN_ = 0; }
  }
}

void BeatTracker::bin(float lo, float hi) {
  double ms = sumN_ ? sumSq_ / sumN_ : 0; sumSq_ = 0; sumN_ = 0;
  double now = SPL_AT_FS + 10 * log10(ms * 2 + 1e-12);           // *2: a full-scale sine is 0 dBFS
  db_ += (now > db_ ? 0.3 : 0.05) * (now - db_);                 // quick up, slower down, like a meter
  const double low = SPL_AT_FS + 20 * log10(lo + 1e-6); bass_ += (low > bass_ ? 0.3 : 0.05) * (low - bass_);
  quiet_ = db_ < QUIET_DB ? quiet_ + 1 : 0;
  if (quiet_ >= QUIET_BINS) { quiet_ = QUIET_BINS; locked_ = tapped_ = false; period_ = 0; fill_ = 0; votes_ = 0; want_ = 0; misses_ = 0; warm_ = 0; return; }

  // Each half is measured against its own recent average, so bass and treble count equally and room volume does not matter.
  if (warm_ < 200) warm_++;                                      // the first 2 s: a plain average, so the start is not one giant hit
  float g = 1.0f / warm_;
  avgLo_ += g * (lo - avgLo_); avgHi_ += g * (hi - avgHi_);
  float dLo = (lo - prevLo_) / (avgLo_ + 1e-7f), dHi = (hi - prevHi_) / (avgHi_ + 1e-7f);
  prevLo_ = lo; prevHi_ = hi;
  float d = (dLo > 0 ? dLo : 0) + (dHi > 0 ? dHi : 0);
  if (warm_ < 30) return;                                        // 0.3 s for the filters to settle
  if (d > 8) d = 8;                                              // one bang must not own the whole window
  ring_[head_] = d; head_ = (head_ + 1) % WIN; if (fill_ < WIN) fill_++;

  if (period_ > 0) {
    since_ += 1;
    if (since_ >= period_) { since_ -= period_; if (locked_) beat_ = true; }
  }
  sinceEst_++;
  if (sinceEst_ >= ODF_HZ && fill_ >= MIN_FILL) {
    sinceEst_ = 0;
    yn_ = fill_;
    double mean = 0;
    for (int i = 0; i < yn_; i++) { y_[i] = ring_[(head_ - yn_ + i + 2 * WIN) % WIN]; mean += y_[i]; }
    mean /= yn_;
    float a = y_[0];                                             // blur by one bin: hits between two bins must not look half-missing
    for (int i = 0; i < yn_; i++) { float b = y_[i], c = i + 1 < yn_ ? y_[i + 1] : b; y_[i] = 0.25f * a + 0.5f * b + 0.25f * c - (float)mean; a = b; }
    adopt(estimate());
  }
}

double BeatTracker::gridEnergy(double lag, double phase, int from) const {
  double s = 0; int c = 0;
  for (double p = from + phase; p < yn_; p += lag) { int i = (int)(p + 0.5); if (i >= 0 && i < yn_) { s += y_[i]; c++; } }
  return c ? s / c : 0;
}

double BeatTracker::bestPhase(double lag, int from, double* energy) const {
  double bp = 0, be = -1e18;
  int steps = (int)(lag + 0.5);
  for (int i = 0; i < steps; i++) {
    double ph = i * lag / steps;
    double e = gridEnergy(lag, ph, from) + 0.5 * (gridEnergy(lag, ph + 1, from) + gridEnergy(lag, ph - 1, from));   // a hit can straddle bins
    if (e > be) { be = e; bp = ph; }
  }
  if (energy) *energy = be;
  return bp;
}

double BeatTracker::estimate() {
  static float ac[WIN / 2 + 1], sc[WIN / 2 + 1];
  int lo = (int)(60.0 / BPM_MAX * ODF_HZ), hi = (int)(60.0 / BPM_MIN * ODF_HZ);
  if (hi > yn_ / 2) hi = yn_ / 2;
  for (int lag = lo; lag <= hi; lag++) {
    float s = 0;
    for (int i = 0; i + lag < yn_; i++) s += y_[i] * y_[i + lag];
    ac[lag] = s / (yn_ - lag);
  }
  int best = lo; double avg = 0;
  for (int lag = lo; lag <= hi; lag++) {
    double s = ac[lag], w = 1;
    for (int m = 2; m <= 4; m++) if (lag * m <= hi) { s += ac[lag * m] / m; w += 1.0 / m; }
    double o = log2(60.0 * ODF_HZ / lag / PRIOR_BPM) / PRIOR_SIGMA;
    sc[lag] = (float)(s / w * exp(-0.5 * o * o));
    avg += fabs(sc[lag]);
    if (sc[lag] > sc[best]) best = lag;
  }
  avg /= hi - lo + 1;
  strength_ = avg > 0 ? sc[best] / avg : 0;
  if (strength_ < MIN_PEAK) return 0;
  double f = best;
  if (best > lo && best < hi) {
    double a = sc[best - 1], b = sc[best], c = sc[best + 1], den = a - 2 * b + c;
    if (den != 0) { double adj = 0.5 * (c - a) / den; if (adj > -1 && adj < 1) f = best - adj; }
  }
  for (int k = 0; k < OCTAVE_WALK; k++) {          // the finer grid is the real one if its extra lines carry hits too
    double e, ph = bestPhase(f, 0, &e), base = gridEnergy(f, ph, 0);
    if (base <= 0) break;
    double bar = MID_RATIO * base;
    if (f / 2 >= lo && gridEnergy(f, ph + f / 2, 0) >= bar) { f /= 2; continue; }
    if (f * 2 / 3 >= lo && 0.5 * (gridEnergy(f, ph + f / 3, 0) + gridEnergy(f, ph + 2 * f / 3, 0)) >= bar) { f = f * 2 / 3; continue; }
    break;
  }
  double e0 = 0; for (int i = 0; i < yn_; i++) e0 += y_[i] * y_[i];
  pulse_ = 0;
  for (int lag = (int)f; lag <= (int)f + 1 && lag <= hi; lag++) if (lag >= lo && e0 > 0) pulse_ = fmax(pulse_, ac[lag] * yn_ / e0);
  return pulse_ >= (locked_ ? PULSE_KEEP : PULSE_LOCK * sqrt((double)WIN / yn_)) ? f : 0;   // short history = luckier noise, so ask for more
}

void BeatTracker::seed(double beat_s, double ago) {
  period_ = beat_s * ODF_HZ; since_ = fmod(ago * ODF_HZ, period_); if (since_ < 0) since_ += period_;
  locked_ = tapped_ = true; votes_ = misses_ = 0; want_ = 0;
}

void BeatTracker::adopt(double p) {
  if (tapped_ && p > 0) for (double m = 0.25; m <= 4; m *= 2) if (fabs(p * m / period_ - 1) < TOL) { p *= m; break; }   // heard in another octave: the tapped one stands
  bool same = p > 0 && period_ > 0 && fabs(p / period_ - 1) < TOL;
  if (same) {                                                    // fine-tune it and keep the clock running
    misses_ = 0; want_ = 0;
    period_ += 0.2 * (p - period_);
    if (!locked_ && ++votes_ >= LOCK_VOTES) { locked_ = true; }
    if (locked_) votes_ = 0;
    syncPhase(false);
    return;
  }
  if (++misses_ >= MAX_MISSES) { locked_ = tapped_ = false; period_ = 0; want_ = 0; votes_ = 0; misses_ = 0; }
  if (p <= 0) { if (!locked_) votes_ = 0; if (period_ > 0) syncPhase(false); return; }
  if (!locked_) { period_ = p; votes_ = 1; misses_ = 0; syncPhase(true); return; }
  double q = p / period_; bool related = false;
  static const double REL[4] = {0.5, 2.0, 2.0 / 3, 1.5};
  for (int i = 0; i < 4; i++) if (fabs(q / REL[i] - 1) < TOL) related = true;
  if (related) misses_ = 0;                                      // it still hears this song
  votes_ = want_ > 0 && fabs(p / want_ - 1) < TOL ? votes_ + 1 : 1;
  want_ = p;
  if (votes_ >= (related ? OCTAVE_VOTES : CHANGE_VOTES)) { period_ = p; votes_ = 0; want_ = 0; misses_ = 0; tapped_ = false; syncPhase(true); }
  else syncPhase(false);
}

// Pull the clock toward the hits of the last ~4 s. hard = a new tempo, so jump straight there.
void BeatTracker::syncPhase(bool hard) {
  int from = yn_ > 400 ? yn_ - 400 : 0;
  double ph = bestPhase(period_, from, 0);
  double s = fmod((yn_ - 1) - (from + ph), period_);            // bins since the last line of the best grid
  double err = s - since_;
  if (err > period_ / 2) err -= period_;
  if (err < -period_ / 2) err += period_;
  if (tapped_) { double h = period_ / 2; if (err > h / 2) err -= h; if (err < -h / 2) err += h; }   // fine pulls only: never hop to the kick in between
  since_ += hard ? err : 0.35 * err;
  if (since_ < 0) since_ += period_;
  if (since_ >= period_) since_ -= period_;
}

bool PacketEar::packet(const uint8_t* d, int len) {
  if (len != BYTES || memcmp(d, "PCM1", 4) != 0) return false;
  uint16_t seq = d[4] | d[5] << 8, lead = d[6] | d[7] << 8;
  if (have_) {
    uint16_t gap = seq - seq_ - 1;
    if (gap >= 0x8000) { if (gap > 0xFFF0) return true; gap = 0; }   // late or repeated: drop it. Far behind: the sender restarted.
    if (gap > 0 && gap <= 25) { lost_ += gap; for (int k = 0; k < gap; k++) tracker.feed(buf_, SAMPLES); }   // up to 0.5 s: repeat the last sound
  }
  have_ = true; seq_ = seq; lead_ = lead > 500 ? 500 : lead;
  for (int i = 0; i < SAMPLES; i++) buf_[i] = (int16_t)(d[8 + 2 * i] | d[9 + 2 * i] << 8) / 32768.0f;
  tracker.feed(buf_, SAMPLES);
  return true;
}

double BeatClock::advance(double dt, bool heard, double beat_s, double phase) {
  double step = dt / beat_s;
  err_ = 0;
  if (heard) {
    double e = phase - (beats_ + step); e -= floor(e + 0.5);
    err_ = e;
    double fix = e * (1 - exp(-dt / 0.4)), most = 0.3 * step;    // closes in with a 0.4 s time constant, at most 30% fast or slow
    step += fix > most ? most : fix < -most ? -most : fix;
  }
  beats_ += step;
  return step;
}

}  // namespace scenes
