// Checks for the gamma curve and the global colour drift. Build + run through ./run_tests.sh
#include "scenes.h"
#include <stdio.h>
#include <math.h>
#include <fstream>
using namespace scenes;
static int bad = 0, total = 0;
#define CHECK(c, msg) do { total++; if (!(c)) { bad++; printf("FAIL: %s\n", msg); } } while (0)

int main(int argc, char **argv) {
  // gamma: all 256 values equal Python's round(255*(v/255)**2.2) (the formula Stage Lighting's driver uses)
  std::ifstream in(argc > 1 ? argv[1] : "gamma_vectors.txt");
  int wrong = 0, got = 0, e;
  for (int v = 0; v < 256 && (in >> e); v++) { got++; if (gamma22((uint8_t)v) != e) wrong++; }
  CHECK(got == 256, "gamma file has 256 values");
  CHECK(wrong == 0, "gamma matches Python for all 256 values");
  CHECK(gamma22(0) == 0 && gamma22(255) == 255, "gamma keeps black and full");
  CHECK(gamma22(102) >= 33 && gamma22(102) <= 35, "40% becomes about 13% (Dim's old brightness peak)");

  // drift stays inside +-amount, any speed
  for (int sp = 0; sp < 4; sp++) {
    DriftState st; double mx = 0, mn = 0;
    for (int i = 0; i < 40 * 600; i++) { double o = drift_step(st, 0.025, sp, 0.2); if (o > mx) mx = o; if (o < mn) mn = o; }
    CHECK(mx <= 0.2 + 1e-9 && mn >= -0.2 - 1e-9, "drift stays within +-amount");
    CHECK(mx > 0.15 || mn < -0.15, "drift actually reaches near the edge in 10 min");
  }
  // speed: ultra walks about 4x as far as slow in the same time (amount high enough not to reverse)
  { DriftState a, b; double oa = 0, ob = 0;
    for (int i = 0; i < 400; i++) { oa = drift_step(a, 0.025, 0, 1.0); ob = drift_step(b, 0.025, 3, 1.0); }   // 10 s
    double r = fabs(ob) / fabs(oa); CHECK(r > 3.0 && r < 5.0, "ultra drifts about 4x as fast as slow"); }
  // same start, same walk (reproducible for tests)
  { DriftState a, b; bool same = true; for (int i = 0; i < 2000; i++) if (drift_step(a, 0.025, 1, 0.5) != drift_step(b, 0.025, 1, 0.5)) same = false; CHECK(same, "drift is repeatable"); }
  // amount 0 eases back to exactly 0
  { DriftState st; for (int i = 0; i < 2000; i++) drift_step(st, 0.025, 3, 0.5);
    CHECK(st.offset != 0.0, "drift moved");
    double o = 1; for (int i = 0; i < 400; i++) o = drift_step(st, 0.025, 3, 0.0);
    CHECK(o == 0.0, "drift returns to the chosen colour at amount 0"); }
  // a lower amount pulls an already-wandered offset back inside
  { DriftState st; for (int i = 0; i < 4000; i++) drift_step(st, 0.025, 3, 1.0);
    double o = 0; for (int i = 0; i < 40; i++) o = drift_step(st, 0.025, 3, 0.05);
    CHECK(fabs(o) <= 0.05 + 1e-9, "lowering the knob pulls the offset back in"); }
  // hue shift
  { Rgb c = hue_shift(255, 0, 0, 1.0 / 3.0); CHECK(c.r <= 1 && c.g >= 254 && c.b <= 1, "red + 1/3 turn is green"); }
  { Rgb c = hue_shift(200, 200, 200, 0.4); CHECK(c.r == 200 && c.g == 200 && c.b == 200, "grey/white does not drift"); }
  { Rgb c = hue_shift(255, 140, 40, 0.0); CHECK(c.r == 255 && c.g == 140 && c.b == 40, "offset 0 leaves the colour alone"); }
  { Rgb a = hue_shift(255, 140, 40, 0.25), b = hue_shift(255, 140, 40, -0.25);
    int ma = a.r > a.g ? (a.r > a.b ? a.r : a.b) : (a.g > a.b ? a.g : a.b), mb = b.r > b.g ? (b.r > b.b ? b.r : b.b) : (b.g > b.b ? b.g : b.b);
    CHECK(ma >= 254 && mb >= 254, "hue shift keeps brightness"); }
  printf("%d checks, %d failed\n", total, bad);
  return bad ? 1 : 0;
}
