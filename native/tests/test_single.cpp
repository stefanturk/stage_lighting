// The plug's quick numbers (float) next to the exact ones (double), same scene, same random picks: every scene, at the start and after a whole night.
// Allowed: 1 of 255. Rarely (under 1 frame in 500): 2 of 255, where a colour is rounded three times (Sparkle and Chase while they fade in), and a flash
// that lands one frame early or late, never two frames in a row, so the two can never drift apart.
#include <stdio.h>
#include <stdlib.h>
void start_dbl(int, int, int, const bool *, const unsigned char *, const bool *, unsigned); int step_dbl(double, double, int, double, int, int, int, unsigned char *);
void start_single(int, int, int, const bool *, const unsigned char *, const bool *, unsigned); int step_single(double, double, int, double, int, int, int, unsigned char *);
int main(int argc, char **argv) {
  const int part = argc > 2 ? atoi(argv[1]) : 0, parts = argc > 2 ? atoi(argv[2]) : 1;      // "2 6" = the third of six shares, to run them at the same time
  static const int SIZES[4][2] = {{16, 1}, {24, 2}, {48, 4}, {33, 3}}; static const int COL[4][3] = {{200, 40, 90}, {0, 90, 255}, {255, 160, 10}, {30, 255, 80}};
  int failed = 0; long all = 0, one = 0, over = 0, frames = 0;
  for (int id = 1; id <= 29; id++) {
    if (id == 10 || id % parts != part) continue;                                          // All: nothing to work out
    int worst = 0, run = 0, longest = 0; long bad = 0, seen = 0; char where[80] = "";
    for (int c = 0; c < 22; c++) {                                                          // from 16 on: rigs with LED strips, the last two after four hours
      static const int RIGS[6][3] = {{6, 1, 42}, {8, 2, 15}, {12, 3, 60}, {24, 4, 12}, {5, 1, 42}, {8, 4, 15}};      // lights, rows, pieces of every third one
      const bool strips = c >= 16; const int n = strips ? RIGS[c - 16][0] : SIZES[c % 4][0], rows = strips ? RIGS[c - 16][1] : SIZES[c % 4][1], sp = (c + c / 4) % 4, *q = COL[(c / 2) % 4]; const double drift = (c % 3) / 2.0, beat = 0.31 + 0.043 * c; const bool night = strips ? c >= 20 : c >= 8;
      bool live[64]; for (int i = 0; i < n; i++) live[i] = (i * 7 + c) % 11 != 0;
      unsigned char pc[64]; bool air[64]; for (int i = 0; i < n; i++) { pc[i] = strips && i % 3 == 1 ? RIGS[c - 16][2] : 1; air[i] = strips && i % 3; }
      static unsigned char a[1536], b[1536]; start_dbl(id, n, rows, live, pc, air, 77u + c); start_single(id, n, rows, live, pc, air, 77u + c);
      if (night) for (int f = 0; f < 72000; f++) { step_dbl(0.2, beat, sp, drift, q[0], q[1], q[2], a); step_single(0.2, beat, sp, drift, q[0], q[1], q[2], b); }     // four hours
      run = 0; int np = n;
      for (int f = 0; f < 1500; f++) {
        const double dt = 0.025 + (f % 5) * 0.0004; np = step_dbl(dt, beat, sp, drift, q[0], q[1], q[2], a); step_single(dt, beat, sp, drift, q[0], q[1], q[2], b);
        int w = 0; for (int i = 0; i < 3 * np; i++) { int d = abs(a[i] - b[i]); all++; one += d == 1; over += d > 1; if (d > w) w = d; }
        if (w > worst) { worst = w; snprintf(where, sizeof where, "case %d%s, frame %d", c, night ? " after 4 hours" : "", f); }
        seen++; frames++; bad += w > 1; if (w > 2) { if (++run > longest) longest = run; } else run = 0;
      }
    }
    const bool ok = longest <= 1 && bad * 500 <= seen;                // a single frame at a time, and under 1 in 500
    if (bad || !ok) printf("  scene %2d: %s, worst %d (%s), over 1 in %ld of %ld frames, over 2 at most %d in a row\n", id, ok ? "ok" : "FAIL", worst, where, bad, seen, longest);
    failed += !ok;
  }
  printf("quick numbers: %ld frames, %ld colours compared with the exact ones, %ld one step apart, %ld more than that, %d scenes failed\n", frames, all, one, over, failed);
  return failed ? 1 : 0;
}
