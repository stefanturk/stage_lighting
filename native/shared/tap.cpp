#include "tap.h"
#include <math.h>

namespace scenes {

static const double RESET_AFTER = 4.0, OUTLIER_FRACTION = 0.22, OUTLIER_AGREE = 0.07, OUTLIER_DISTINCT = 0.08, BPM_MIN = 50, BPM_MAX = 220, DEFAULT_BPM = 100;
static double round1(double v) { return nearbyint(v * 10) / 10; }

bool TapTempo::fit(double* a, double* b) const {
  if (n_ < 2) return false;
  double mk = 0, mt = 0, den = 0, num = 0;
  const double t0 = t_[0];                                   // relative times keep the sums small
  for (int i = 0; i < n_; i++) { mk += k_[i]; mt += t_[i] - t0; }
  mk /= n_; mt /= n_;
  for (int i = 0; i < n_; i++) { den += (k_[i] - mk) * (k_[i] - mk); num += (k_[i] - mk) * (t_[i] - t0 - mt); }
  if (den <= 0 || num <= 0) return false;
  *b = num / den; *a = t0 + mt - *b * mk;
  return true;
}

// Do these off-grid taps agree with each other on one new, plausible tempo that differs from the current one?
bool TapTempo::tempo_change(const double* t, int n, double period) {
  if (n < OUTLIER_RUN) return false;
  double lo = 1e9, hi = -1e9;
  for (int i = 1; i < n; i++) { double d = t[i] - t[i - 1]; if (d < lo) lo = d; if (d > hi) hi = d; }
  double mean = (t[n - 1] - t[0]) / (n - 1);
  if (mean <= 0 || 60 / mean < BPM_MIN || 60 / mean > BPM_MAX || (hi - lo) / mean > OUTLIER_AGREE) return false;
  return fabs(mean - period) / period > OUTLIER_DISTINCT;
}

void TapTempo::rebuild(const double* t, int n) {
  for (int i = 0; i < n; i++) { k_[i] = i; t_[i] = t[i]; }
  n_ = n; no_ = 0; rejects_ = 0;
}

double TapTempo::window_bpm() const {
  double a, b;
  if (n_ < MIN_TAPS || !fit(&a, &b)) return 0;
  double v = 60 / b;
  return v >= BPM_MIN && v <= BPM_MAX ? v : 0;
}
double TapTempo::bpm() const { double w = window_bpm(); return w > 0 ? w : committed_ > 0 ? committed_ : DEFAULT_BPM; }
double TapTempo::beat_at() const { double a = 0, b = 0; return fit(&a, &b) ? a + b * k_[n_ - 1] : n_ ? t_[n_ - 1] : 0; }

double TapTempo::tap(double now) {
  int step = 1;
  double a, b;
  if ((no_ && now - out_[no_ - 1] > RESET_AFTER) || (n_ && !no_ && now - t_[n_ - 1] > RESET_AFTER)) clear();
  else if (n_ >= GATE_MIN_TAPS && fit(&a, &b)) {
    double cand[OUTLIER_RUN]; int nc = 0;                    // the last held-back taps plus this one
    for (int i = no_ > OUTLIER_RUN - 1 ? no_ - (OUTLIER_RUN - 1) : 0; i < no_; i++) cand[nc++] = out_[i];
    cand[nc++] = now;
    if (tempo_change(cand, nc, b)) { rebuild(cand, nc); return round1(bpm()); }
    double gap = now - t_[n_ - 1];
    step = (int)nearbyint(gap / b); if (step < 1) step = 1;
    if (fabs(gap - step * b) > OUTLIER_FRACTION * b) {       // a slip, or the start of a new tempo: hold it back until the next ones agree
      out_[no_++] = now;
      if (no_ > OUTLIER_RUN) { for (int i = 1; i < no_; i++) out_[i - 1] = out_[i]; no_--; }
      if (++rejects_ >= STALL_REJECTS && no_ >= 2) { double o[OUTLIER_RUN]; int m = no_; for (int i = 0; i < m; i++) o[i] = out_[i]; rebuild(o, m); }
      return round1(bpm());
    }
    no_ = 0; rejects_ = 0;
  }
  k_[n_] = n_ ? k_[n_ - 1] + step : 0; t_[n_] = now; n_++;
  if (n_ > MAX_TAPS) { for (int i = 1; i < n_; i++) { k_[i - 1] = k_[i]; t_[i - 1] = t_[i]; } n_--; }
  double w = window_bpm(); if (w > 0) committed_ = w;
  return round1(bpm());
}

double TapInput::tap(double stamp, double now) {
  bool st = stamp >= 0;
  double off = st ? now - stamp : 0;
  if (!have_ || st != stamped_ || (st && fabs(off - off_) > 2)) { t_.clear(); off_ = off; }   // first tap, or another phone's clock
  else if (off < off_) off_ = off;                                                          // a quicker delivery: closer to the truth
  have_ = true; stamped_ = st;
  return t_.tap(st ? stamp : now);
}

}  // namespace scenes
