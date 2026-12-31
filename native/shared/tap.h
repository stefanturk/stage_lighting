// Tap tempo: a port of Stage Lighting's TapTempo (parts/01_tap_tempo.py). Pure C++, no Arduino, checked against the real Python (test_tap.cpp).
// Three taps make a tempo, every further tap sharpens it (a line fitted through up to 32 taps), 4 s without a tap starts over.
#pragma once
#include <stdint.h>

namespace scenes {

class TapTempo {
 public:
  double tap(double now);                 // seconds on any steady clock; returns bpm() rounded to 0.1, like Stage Lighting
  double window_bpm() const;              // what these taps say, 0 = not enough of them yet
  double bpm() const;                     // the above, else the last tempo tapped, else 100
  double beat_at() const;                 // the time of a beat near the last tap, from the fitted line (only when window_bpm() > 0)
  int count() const { return n_; }
  void clear() { n_ = no_ = rejects_ = 0; }
 private:
  static const int MAX_TAPS = 32, MIN_TAPS = 3, GATE_MIN_TAPS = 6, OUTLIER_RUN = 3, STALL_REJECTS = 5;
  bool fit(double* a, double* b) const;
  static bool tempo_change(const double* t, int n, double period);
  void rebuild(const double* t, int n);
  int k_[MAX_TAPS + 1] = {0}; double t_[MAX_TAPS + 1] = {0}; int n_ = 0;
  double out_[OUTLIER_RUN + 1] = {0}; int no_ = 0, rejects_ = 0;
  double committed_ = 0;
};

// Taps from a phone. The phone stamps each tap with its own clock, so Wi-Fi delay does not smear the tempo: the quickest delivery seen so far
// tells how the two clocks line up. A tap with no stamp, or from another phone, still works.
class TapInput {
 public:
  double tap(double stamp_s, double now_s);   // stamp_s < 0 = none. Returns the tempo to show.
  bool ready() const { return t_.window_bpm() > 0; }
  double beat_s() const { return 60.0 / t_.window_bpm(); }
  double beat_at() const { return t_.beat_at() + off_; }          // on the plug's clock
 private:
  TapTempo t_; double off_ = 0; bool have_ = false, stamped_ = false;
};

}  // namespace scenes
