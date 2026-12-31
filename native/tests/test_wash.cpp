// Checks All, Everywhere and ColorEase against wash_vectors.txt (transcribed from Stage Lighting by gen_wash_vectors.py).
#include "scenes.h"
#include <stdio.h>
#include <stdlib.h>
#include <string>
#include <sstream>
#include <fstream>
using namespace scenes;
int main(int argc, char **argv) {
  std::ifstream in(argc > 1 ? argv[1] : "wash_vectors.txt");
  if (!in) { fprintf(stderr, "cannot open vectors\n"); return 2; }
  std::string line; int cases = 0, bad = 0; long frames = 0, mism = 0;
  int tol = getenv("SCENE_TOL") ? atoi(getenv("SCENE_TOL")) : 0;
  while (std::getline(in, line)) {
    if (line.empty() || line[0] == '#') continue;
    std::istringstream hs(line); std::string kw; hs >> kw;
    if (kw == "all") {
      int r, g, b, held, er, eg, eb; hs >> r >> g >> b >> held >> er >> eg >> eb;
      Rgb o = all_color(r, g, b, held != 0); cases++;
      if (abs(o.r - er) > tol || abs(o.g - eg) > tol || abs(o.b - eb) > tol) { mism++; bad++; fprintf(stderr, "all %d %d %d held %d: C++ %d %d %d, Python %d %d %d\n", r, g, b, held, o.r, o.g, o.b, er, eg, eb); }
    } else if (kw == "everywhere" || kw == "ease") {
      std::string name; int a, b2 = 0, n = 0, nf; double c;
      if (kw == "everywhere") { hs >> name >> n >> b2 >> c >> nf; } else { hs >> name >> a >> c >> nf; }
      cases++; int case_bad = 0;
      EverywhereState es; ColorEase ce;
      for (int f = 0; f < nf; f++) {
        std::getline(in, line); std::istringstream ls(line);
        double dt; int lr, lg, lb; std::string bar; ls >> dt >> lr >> lg >> lb >> bar;
        frames++;
        if (kw == "everywhere") {
          Rgb out[MAX_LIGHTS]; Stage sg; sg.build(n, 1); everywhere_step(es, dt, c, b2, lr, lg, lb, sg, out);
          for (int i = 0; i < n; i++) { int e[3]; ls >> e[0] >> e[1] >> e[2]; int got[3] = {out[i].r, out[i].g, out[i].b};
            for (int k = 0; k < 3; k++) if (abs(got[k] - e[k]) > tol) { mism++; if (case_bad++ < 3) fprintf(stderr, "  %s frame %d light %d ch %d: C++ %d, Python %d\n", name.c_str(), f, i, k, got[k], e[k]); } }
        } else {
          Rgb o = ce.step(dt, Rgb{(uint8_t)lr, (uint8_t)lg, (uint8_t)lb}, c); int e[3]; ls >> e[0] >> e[1] >> e[2]; int got[3] = {o.r, o.g, o.b};
          for (int k = 0; k < 3; k++) if (abs(got[k] - e[k]) > tol) { mism++; if (case_bad++ < 3) fprintf(stderr, "  %s frame %d ch %d: C++ %d, Python %d\n", name.c_str(), f, k, got[k], e[k]); }
        }
      }
      if (case_bad) { bad++; printf("%-34s FAIL\n", name.c_str()); }
    } else { fprintf(stderr, "bad line: %s\n", line.c_str()); return 2; }
  }
  // plain rules
  int rules = 0, rbad = 0;
  auto CHECK = [&](bool ok, const char *m) { rules++; if (!ok) { rbad++; fprintf(stderr, "FAIL: %s\n", m); } };
  CHECK(color_fade_seconds(1) == 2.0 && color_fade_seconds(7) == 2.0, "Dim and Heartbeat ease colour over 2 s");
  CHECK(color_fade_seconds(2) == 0.35 && color_fade_seconds(11) == 0.35, "other scenes ease over 0.35 s");
  CHECK(fade_seconds(9, 0.5) == 0.0 && fade_seconds(10, 0.5) == 0.0 && fade_seconds(11, 0.5) == 0.0, "Strobe, All and Everywhere are instant cuts");
  { ColorEase ce; ce.step(0, Rgb{255, 0, 0}, 0.35); Rgb o = ce.step(0.0, Rgb{0, 0, 255}, 0.35); CHECK(o.r == 255 && o.b == 0, "a new colour starts from the old one"); }
  { ColorEase ce; ce.step(0, Rgb{255, 0, 0}, 2.0); ce.step(0, Rgb{0, 0, 255}, 2.0); ce.snap(Rgb{0, 255, 0}); Rgb o = ce.step(0.1, Rgb{0, 255, 0}, 2.0); CHECK(o.g == 255 && o.r == 0, "snap lands at once"); }
  printf("%d cases, %ld frames, %ld values off, %d rule checks, %d failed\n", cases, frames, mism, rules, bad + rbad);
  return (bad || rbad || mism) ? 1 : 0;
}
