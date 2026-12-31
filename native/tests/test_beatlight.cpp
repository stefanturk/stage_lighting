// Beat Light: the flash and its four shapes against Stage Lighting's own output (beat_vectors.txt), then the timing on a running beat clock.
#include "beatlight.h"
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <fstream>
#include <sstream>
#include <string>
using namespace scenes;
static int fails = 0, checks = 0;
#define CHECK(c) do { checks++; if (!(c)) { if (fails++ < 20) printf("FAIL line %d: %s\n", __LINE__, #c); } } while (0)

struct Run { int peaks = 0; double worstPeak = 0, biggestStep = 0, low = 1, end = 1; uint32_t fires = 0; };
// 40 frames a second with uneven ticks. onFor: Beat Light is switched off after this many beats.
static Run run(int style, int rate, double beat_s, double beats, double onFor = 1e9, bool allowed = true, double d = 1) {
  BeatLight b; Run r; double pos = 0.3, prev = 1, prev2 = 1, prevPos = pos; int k = 0; int stride = BeatLight::stride_of(rate);
  while (pos < beats) {
    double dt = 0.020 + 0.005 * (k++ % 3); pos += dt / beat_s;
    b.step(dt, pos, beat_s, pos < onFor, allowed, style, rate, d);
    double v = b.blend();
    CHECK(v >= -1e-9 && v <= 1 + 1e-9);
    if (prev < 0.35 && prev <= prev2 && v > prev + 1e-9) {        // the brightest moment just passed
      double off = fabs(prevPos / stride - floor(prevPos / stride + 0.5)) * stride * beat_s;
      if (off < 0.36) { r.peaks++; if (off > r.worstPeak) r.worstPeak = off; }
    }
    if (fabs(v - prev) > r.biggestStep) r.biggestStep = fabs(v - prev);
    if (v < r.low) r.low = v;
    prev2 = prev; prev = v; prevPos = pos;
  }
  r.end = prev; r.fires = b.fires(); return r;
}

int main(int argc, char **argv) {
  std::ifstream f(argc > 1 ? argv[1] : "beat_vectors.txt"); std::string line; Rgb white{0, 0, 0}; int nf = 0, np = 0;
  CHECK(f.good());
  while (std::getline(f, line)) {
    if (line.empty() || line[0] == '#') continue;
    std::istringstream s(line); char k; s >> k;
    if (k == 'W') { int r, g, b; s >> r >> g >> b; white = Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b}; Rgb w = BEAT_WHITE; CHECK(w.r == r && w.g == g && w.b == b); }
    else if (k == 'T') { int sc; double w; s >> sc >> w; CHECK(fabs(beat_tint(sc, white).w - w) < 1e-9); }
    else if (k == 'F') {
      int c[3], cap, o[3]; double bl; BeatTint t; s >> c[0] >> c[1] >> c[2] >> cap >> bl >> t.w >> t.r >> t.g >> t.b >> o[0] >> o[1] >> o[2];
      Rgb q = beat_flash(Rgb{(uint8_t)c[0], (uint8_t)c[1], (uint8_t)c[2]}, cap != 0, bl, t); nf++;
      CHECK(q.r == o[0] && q.g == o[1] && q.b == o[2]);
      q = beat_flash_quick(Rgb{(uint8_t)c[0], (uint8_t)c[1], (uint8_t)c[2]}, cap != 0, (float)bl, t); CHECK(abs(q.r - o[0]) <= 1 && abs(q.g - o[1]) <= 1 && abs(q.b - o[2]) <= 1);
    } else {
      int st, n; double beat, span, to, d; s >> st >> beat >> span >> to >> d >> n;
      for (int i = 0; i < n; i++) {
        double t, v, m = 1; s >> t >> v; np++;
        if (k == 'R') m = beat_rise(st, t, to, d);
        if (k == 'D') m = beat_fall(st, t, beat, span, d);
        if (k == 'B') m = beat_build(t, to, d);
        if (k == 'L') m = t >= beat_release_hold(beat) - 1e-9 ? 1 : 0;       // held, then straight back
        if (!(fabs(m - v) < 1e-6)) printf("  %c style %d beat %g span %g d %g t %g: plug %g, Stage Lighting %g\n", k, st, beat, span, d, t, m, v);
        CHECK(fabs(m - v) < 1e-6);
      }
    }
  }
  CHECK(nf == 400 && np > 1000);

  for (int style = 0; style < 4; style++) for (int rate = 0; rate < 4; rate++) for (double beat : {0.35, 0.5, 0.8}) {
    double beats = 64.9; int want = 64 / BeatLight::stride_of(rate);
    Run r = run(style, rate, beat, beats);
    // Every beat it should: one flash each. Reverse has no build for the very first one, that one is a hard flash.
    if (!((int)r.fires >= want - 1 && (int)r.fires <= want + 1)) printf("  style %d rate %d beat %g: %u flashes, want %d\n", style, rate, beat, r.fires, want);
    CHECK((int)r.fires >= want - 1 && (int)r.fires <= want + 1);
    CHECK(r.low < 0.12);
    if (style == BEAT_SOFT) { CHECK(r.worstPeak < 0.045); CHECK(r.peaks >= want - 1); }        // brightest within two frames of the beat
    if (style == BEAT_SOFT && rate <= 1) CHECK(r.biggestStep < 0.12);                          // and no jump anywhere
    CHECK(run(style, rate, beat, 40.9, 1e9, false).fires == 0);                                // not allowed: never a flash
    Run off = run(style, rate, beat, 40.9, 17.5);                                              // switched off: ends on the scene's own colour
    CHECK(off.end == 1);
    CHECK(run(style, rate, beat, 40.9, 1e9, true, 0.6).low > 0.39);                            // unsure of the beat: a shallower flash
  }
  // The beat is lost, or the style changes, in the middle of a soft rise: it still comes down smoothly.
  for (int what = 0; what < 2; what++) for (double at = 3.2; at < 5.2; at += 0.05) {
    BeatLight b; double prev = 1, big = 0, pos = 0.1;
    while (pos < 6.5) { pos += 0.025 / 0.5; bool after = pos > at; b.step(0.025, pos, 0.5, true, !(after && what == 0), after && what == 1 ? BEAT_MED : BEAT_SOFT, 1, 1); if (fabs(b.blend() - prev) > big) big = fabs(b.blend() - prev); prev = b.blend(); }
    CHECK(big < 0.12 && prev == 1);
  }
  printf("beat light: %d checks, %d failed\n", checks, fails);
  return fails ? 1 : 0;
}
