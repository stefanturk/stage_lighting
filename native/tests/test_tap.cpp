// Tap tempo against Stage Lighting's own answers (tap_vectors.txt), then the phone-clock part and the ears taking a tap.
#include "tap.h"
#include "beat.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <vector>
static int fails = 0, checks = 0;
static void chk(bool ok, const char* what) { checks++; if (!ok) { fails++; if (fails < 20) printf("  FAIL %s\n", what); } }
static double rnd() { return rand() / (double)RAND_MAX; }
static std::vector<float> kicks(double bpm, double secs) {
  std::vector<float> s((size_t)(secs * 16000));
  for (size_t i = 0; i < s.size(); i++) { double u = fmod(i / 16000.0, 60 / bpm); s[i] = (float)(0.3 * sin(2 * M_PI * 70 * u) * exp(-u * 18)); }
  return s;
}
int main(int argc, char** argv) {
  FILE* f = fopen(argc > 1 ? argv[1] : "tap_vectors.txt", "r"); if (!f) return 2;
  char l[200]; scenes::TapTempo t; int n = 0;
  while (fgets(l, sizeof l, f)) {
    double at, shown, own;
    if (l[0] == 'N') t = scenes::TapTempo();
    else if (sscanf(l, "T %lf %lf %lf", &at, &shown, &own) == 3) {
      double got = t.tap(at); n++; char m[160];
      snprintf(m, sizeof m, "tap %d at %.4f: %.1f / %.4f, Stage Lighting %.1f / %.4f", n, at, got, t.window_bpm(), shown, own);
      chk(fabs(got - shown) < 0.051 && fabs(t.window_bpm() - own) < 1e-3, m);
    }
  }
  fclose(f); chk(n > 5000, "enough taps in the file");
  // A phone on a slow network: 10..150 ms late, its clock far from the plug's. The tempo and the beat must still be right.
  srand(4); scenes::TapInput in; double T = 60.0 / 123, worst = 0;
  for (int i = 0; i < 16; i++) { double real = 500 + i * T; in.tap(real - 321, real + 0.010 + 0.14 * rnd()); if (i > 8) worst = fmax(worst, fabs(remainder(in.beat_at() - 500, T))); }
  chk(in.ready() && fabs(60 / in.beat_s() - 123) < 0.1, "stamped taps: tempo right however late they arrive");
  chk(worst < 0.06, "stamped taps: beat within 60 ms");
  for (int i = 0; i < 4; i++) in.tap(9000 + i * 0.6, 520 + i * 0.6);
  chk(fabs(60 / in.beat_s() - 100) < 0.1, "a second phone starts its own count");
  for (int i = 0; i < 4; i++) in.tap(-1, 530 + i * 0.5);
  chk(fabs(60 / in.beat_s() - 120) < 0.1, "taps with no stamp work");
  // The ears: tapping half time on a 140 BPM song must hold at 70 on the tapped beats, and let go when the song changes or stops.
  { static scenes::BeatTracker b; b = scenes::BeatTracker(); std::vector<float> s = kicks(140, 90), z = kicks(118, 40); s.insert(s.end(), z.begin(), z.end());
    double tapAt = 20 * (60.0 / 140) * 2 + 60.0 / 140, H = 120.0 / 140; int off = 0, beats = 0; bool seeded = false; double after = 0;   // the tapped beat is the OTHER kick of each pair
    for (size_t i = 0; i + 160 <= s.size(); i += 160) {
      double now = (i + 160) / 16000.0; b.feed(&s[i], 160);
      if (!seeded && now >= tapAt) { seeded = true; b.seed(H, now - tapAt); }
      if (b.takeBeat() && seeded && now > tapAt + 1 && now < 88) { beats++; if (fabs(remainder(now - tapAt, H)) > 0.05) off++; }
      after = b.bpm();
    }
    char m[120]; snprintf(m, sizeof m, "half-time tap held: %d beats, %d off", beats, off); chk(beats > 60 && off == 0, m);
    snprintf(m, sizeof m, "next song at 118 is followed: %.1f", after); chk(fabs(after - 118) < 2 || fabs(after - 59) < 1, m); }
  { static scenes::BeatTracker b; b = scenes::BeatTracker(); std::vector<float> s = kicks(100, 30), q(16000 * 6, 0.0f); s.insert(s.end(), q.begin(), q.end());
    for (size_t i = 0; i + 160 <= s.size(); i += 160) { b.feed(&s[i], 160); if (i == 160 * 100) b.seed(0.6, 0); if (i == 160 * 101) chk(b.locked(), "a tap locks at once"); }
    chk(!b.locked() && !b.tapped(), "silence ends a tapped beat"); }
  printf("tap: %d checks, %d failed\n", checks, fails); return fails != 0;
}
