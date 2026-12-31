// Brightness window, white warmth and Front White against Stage Lighting's own output (look_vectors.txt), plus the plug's own rules.
#include "look.h"
#include <math.h>
#include <stdio.h>
#include <fstream>
#include <sstream>
#include <string>
using namespace scenes;
static int fails = 0, checks = 0;
#define CHECK(c) do { checks++; if (!(c)) { if (fails++ < 20) printf("FAIL line %d: %s\n", __LINE__, #c); } } while (0)
int main(int argc, char **argv) {
  std::ifstream f(argc > 1 ? argv[1] : "look_vectors.txt"); std::string line; int nb = 0, nw = 0;
  while (std::getline(f, line)) {
    std::istringstream s(line); char k; if (line.empty() || line[0] == '#') continue; s >> k;
    if (k == 'B') { int lo, hi, c[3], o[3]; s >> lo >> hi >> c[0] >> c[1] >> c[2] >> o[0] >> o[1] >> o[2]; nb++;
      Rgb q = bri_window(Rgb{(uint8_t)c[0], (uint8_t)c[1], (uint8_t)c[2]}, lo / 100.0, hi / 100.0);
      if (q.r != o[0] || q.g != o[1] || q.b != o[2]) printf("  %s -> %d %d %d\n", line.c_str(), q.r, q.g, q.b);
      CHECK(q.r == o[0] && q.g == o[1] && q.b == o[2]);
      q = bri_window_quick(Rgb{(uint8_t)c[0], (uint8_t)c[1], (uint8_t)c[2]}, lo / 100.0f, hi / 100.0f); CHECK(abs(q.r - o[0]) <= 1 && abs(q.g - o[1]) <= 1 && abs(q.b - o[2]) <= 1); }
    if (k == 'W') { int w, o[3]; int f[3]; s >> w >> o[0] >> o[1] >> o[2] >> f[0] >> f[1] >> f[2]; nw++; const Rgb qf = warm_white_full(w / 100.0); CHECK(qf.r == f[0] && qf.g == f[1] && qf.b == f[2]); Rgb q = warm_white(w / 100.0); CHECK(q.r == o[0] && q.g == o[1] && q.b == o[2]); }
  }
  CHECK(nb == 600 && nw == 21);
  for (int v = 0; v < 256; v++) { Rgb c{(uint8_t)v, (uint8_t)(v / 2), 0}, q = bri_window(c, 0, 1); CHECK(q.r == c.r && q.g == c.g && q.b == 0); }   // full window: untouched
  for (int lo = 0; lo <= 80; lo += 20) { int prev = 0; for (int v = 0; v < 256; v++) { int q = bri_window(Rgb{(uint8_t)v, 0, 0}, lo / 100.0, 1 - 1e-3).r; CHECK(v ? q >= prev : q == 0); CHECK(q - prev < 20); prev = q; } }   // never backwards, no step out of black
  bool in[MAX_LIGHTS]; Stage a;
  a.build(16, 1); CHECK(front_white_cells(a, in) == 16 && in[0] && in[15]);
  a.build(16, 2); CHECK(front_white_cells(a, in) == 8 && !in[7] && in[8] && in[15]);
  a.build(12, 3); CHECK(front_white_cells(a, in) == 4 && !in[3] && in[4] && in[7] && !in[8]);
  { bool live[16]; for (int i = 0; i < 16; i++) live[i] = i != 9; a.build(16, 4, live); CHECK(front_white_cells(a, in) == 3 && in[8] && !in[9] && in[11] && !in[12]); }
  CHECK(!front_white_scene(0) && !front_white_scene(1) && !front_white_scene(10) && front_white_scene(2) && front_white_scene(9) && front_white_scene(11));
  LookEase e; double w[LookEase::N] = {0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 1}; const double *v = e.step(0.025, w); CHECK(v[1] == 1);     // starts where the settings are, no glide at boot
  w[1] = 0.4; double prev = 1, big = 0; for (int i = 0; i < 60; i++) { v = e.step(0.025, w); big = fmax(big, fabs(v[1] - prev)); prev = v[1]; }
  CHECK(fabs(v[1] - 0.7) < 0.01 && big < 0.006);
  w[1] = 1; for (int i = 0; i < 121; i++) { v = e.step(0.025, w); big = fmax(big, fabs(v[1] - prev)); prev = v[1]; } CHECK(v[1] == 1 && big < 0.006 && v[0] == 0);
  printf("look: %d checks, %d failed\n", checks, fails);
  return fails ? 1 : 0;
}
