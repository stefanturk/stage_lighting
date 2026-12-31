// Scores the beat brain on real tracks. usage: test_beat file.raw(16 kHz mono int16) true_bpm clean|room   -> one result line
//        test_beat self  -> made-up signals with exact answers; exit 1 on a failure
#include "beat.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>
using scenes::BeatTracker;
typedef std::vector<float> Sig;
static unsigned rs = 1;
static float rnd() { rs ^= rs << 13; rs ^= rs >> 17; rs ^= rs << 5; return (int)rs / 2147483648.0f; }

// A bad room: the mic's 60 Hz low cut, everything much quieter, echoes, crowd-like hiss.
static void room(Sig& s, float gain, float noise) {
  float a = 1 / (1 + 2 * M_PI * 60 / 16000), y = 0, px = 0, nl = 0;
  static const int D[4] = {731, 1187, 2003, 3109}; static const float G[4] = {.5f, .4f, .35f, .3f};
  Sig o(s.size());
  for (size_t i = 0; i < s.size(); i++) {
    float x = s[i];
    for (int k = 0; k < 4; k++) if (i >= (size_t)D[k]) x += G[k] * o[i - D[k]] * 0.5f;
    o[i] = x;
  }
  for (size_t i = 0; i < s.size(); i++) { y = a * (y + o[i] - px); px = o[i]; nl += 0.2f * (rnd() - nl); s[i] = gain * y + noise * nl; }
}
struct Res { double lockedPct, okPct, octPct, firstLock, jitterMs; int beats; std::vector<double> t; };
static Res run(const Sig& s, double bpm) {
  static BeatTracker b; b = BeatTracker();
  Res r = Res(); r.firstLock = -1; int n = 0, lk = 0, ok = 0, oct = 0;
  for (size_t i = 0; i + 160 <= s.size(); i += 160) {
    b.feed(&s[i], 160); n++;
    double t = (i + 160) / 16000.0;
    if (b.takeBeat()) r.t.push_back(t);
    if (!b.locked()) continue;
    if (r.firstLock < 0) r.firstLock = t;
    lk++;
    double q = b.bpm() / bpm;
    if (fabs(q - 1) < .03) ok++;
    if (fabs(q - 1) < .03 || fabs(q - 2) < .06 || fabs(q - .5) < .015) oct++;
  }
  r.lockedPct = 100.0 * lk / n; r.okPct = lk ? 100.0 * ok / lk : 0; r.octPct = lk ? 100.0 * oct / lk : 0; r.beats = r.t.size();
  // Steadiness: spread of the beats against the true grid, in 10 s pieces (a piece forgives a slow drift in the file's own tempo)
  double T = 60 / bpm * (r.okPct < 50 && r.octPct > 50 ? 0.5 : 1), tot = 0; int c = 0;   // counted at double time: score it on that grid
  for (size_t i = 0; i < r.t.size();) {
    double t0 = r.t[i], cs = 0, sn = 0; size_t j = i;
    for (; j < r.t.size() && r.t[j] < t0 + 10; j++) { double a = 2 * M_PI * r.t[j] / T; cs += cos(a); sn += sin(a); }
    double m = atan2(sn, cs);
    for (size_t k = i; k < j; k++) { double d = remainder(2 * M_PI * r.t[k] / T - m, 2 * M_PI) / (2 * M_PI) * T; tot += fabs(d); c++; }
    i = j;
  }
  r.jitterMs = c ? 1000 * tot / c : 0;
  return r;
}
static int fails = 0;
static void chk(bool ok, const char* what) { printf("  %s %s\n", ok ? "ok  " : "FAIL", what); if (!ok) fails++; }
static Sig kicks(double bpm, double secs, double from = 0) {
  Sig s((size_t)(secs * 16000));
  for (size_t i = 0; i < s.size(); i++) { double t = i / 16000.0 - from; if (t < 0) continue; double u = fmod(t, 60 / bpm); s[i] = (float)(0.3 * sin(2 * M_PI * 70 * u) * exp(-u * 18)); }
  return s;
}
int main(int argc, char** argv) {
  if (argc >= 4) {
    FILE* f = fopen(argv[1], "rb"); if (!f) return 2;
    Sig s; short b[4096]; size_t n; while ((n = fread(b, 2, 4096, f)) > 0) for (size_t i = 0; i < n; i++) s.push_back(b[i] / 32768.0f);
    fclose(f);
    if (!strcmp(argv[3], "room")) room(s, 0.03f, 0.003f);
    Res r = run(s, atof(argv[2]));
    printf("%8s %-5s locked %5.1f%%  right tempo %5.1f%%  right or half/double %5.1f%%  first lock %5.1fs  beat wobble %5.1f ms\n", argv[2], argv[3], r.lockedPct, r.okPct, r.octPct, r.firstLock, r.jitterMs);
    return 0;
  }
  double bp[4] = {90, 120, 128, 174};
  for (int i = 0; i < 4; i++) {
    Res r = run(kicks(bp[i], 40), bp[i]); char m[120];
    double off = 0; int c = 0; double T = 60 / bp[i];
    for (size_t k = 0; k < r.t.size(); k++) if (r.t[k] > 15) { off += remainder(r.t[k], T); c++; }
    off = c ? 1000 * off / c : 999;
    snprintf(m, sizeof m, "kick at %g BPM: tempo right %.0f%%, beats land %+.0f ms from the hit, first lock %.1f s", bp[i], r.okPct, off, r.firstLock);
    chk(r.okPct > 98 && fabs(off) < 40 && r.firstLock > 0 && r.firstLock < 9, m);
  }
  { Sig s(16000 * 60, 0.0f); Res r = run(s, 120); chk(r.beats == 0 && r.lockedPct == 0, "silence: never locks"); }
  { int bad = 0; double worst = 0;
    for (int k = 0; k < 10; k++) { rs = 77 + k * 1001; Sig s(16000 * 60); for (size_t i = 0; i < s.size(); i++) s[i] = 0.05f * rnd(); Res r = run(s, 120); if (r.lockedPct > 5) bad++; if (r.lockedPct > worst) worst = r.lockedPct; }
    char m[100]; snprintf(m, sizeof m, "steady noise, 10 runs: %d falsely locked over 5%% of the time (worst %.0f%%)", bad, worst); chk(bad == 0, m); }
  { Sig s = kicks(120, 20); Sig q(16000 * 10, 0.0f); s.insert(s.end(), q.begin(), q.end()); Res r = run(s, 120);
    double last = r.t.empty() ? 99 : r.t.back(); char m[90]; snprintf(m, sizeof m, "music stops at 20 s: last beat at %.1f s", last); chk(last < 25, m); }
  { Sig s = kicks(120, 30), z = kicks(140, 30); s.insert(s.end(), z.begin(), z.end()); static BeatTracker b; b = BeatTracker(); double when = -1;
    for (size_t i = 0; i + 160 <= s.size(); i += 160) { b.feed(&s[i], 160); double t = i / 16000.0; if (t > 30 && when < 0 && fabs(b.bpm() - 140) < 3) when = t - 30; }
    char m[90]; snprintf(m, sizeof m, "song change 120 -> 140 BPM followed in %.1f s", when); chk(when > 0 && when < 14, m); }
  { scenes::BeatClock c; double t = 0, worst = 0, back = 0;       // stored tempo 120, then the ears lock at 128, 0.4 beat away
    for (int i = 0; i < 2000; i++) { double dt = 0.028; t += dt; bool h = t > 5; double b = h ? 60.0 / 128 : 0.5, ph = fmod(t / (60.0 / 128) + 0.4, 1);
      double st = c.advance(dt, h, b, ph); if (st < 0) back++; if (t > 9 && fabs(c.error()) > worst) worst = fabs(c.error()); }
    char m[100]; snprintf(m, sizeof m, "scene clock slides onto the beat within 4 s (worst after that %.3f beat), never runs backwards", worst); chk(worst < 0.03 && back == 0, m); }
  { static scenes::PacketEar e; Sig s = kicks(120, 30); uint8_t p[scenes::PacketEar::BYTES]; int k = 0, bad = 0; double last = -1;
    for (size_t i = 0; i + 320 <= s.size(); i += 320, k++) {
      memcpy(p, "PCM1", 4); p[4] = k; p[5] = k >> 8; p[6] = 40; p[7] = 0;
      for (int j = 0; j < 320; j++) { int16_t v = (int16_t)(s[i + j] * 32767); p[8 + 2 * j] = v; p[9 + 2 * j] = v >> 8; }
      if (k % 20 == 7) continue;                                  // 5% of the packets never arrive
      e.packet(p, sizeof p); if (k % 9 == 0) e.packet(p, sizeof p);   // some arrive twice
      double t = (i + 320) / 16000.0;
      if (e.tracker.takeBeat() && t > 12) { if (fabs(remainder(t, 0.5)) > 0.05) bad++; last = t; }
    }
    chk(!e.packet((const uint8_t*)"hello", 5) && e.leadMs() == 40, "sound packets: junk is ignored, lead is read");
    char m[100]; snprintf(m, sizeof m, "sound packets with 5%% lost and some doubled: %d beats off by over 50 ms, %u filled in", bad, (unsigned)e.lost()); chk(bad == 0 && last > 29, m); }
  printf("%s\n", fails ? "BEAT TESTS FAILED" : "beat tests passed"); return fails != 0;
}
