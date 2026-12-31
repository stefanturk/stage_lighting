// Checks scenes.cpp against vectors.txt (made from the Python). Build + run: ./run_tests.sh
#include "scenes.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <string>
#include <vector>
#include <sstream>
#include <fstream>
using namespace scenes;

int main(int argc, char **argv) {
  const char *path = argc > 1 ? argv[1] : "vectors.txt";
  std::ifstream in(path);
  if (!in) { fprintf(stderr, "cannot open %s\n", path); return 2; }
  std::string line;
  int cases = 0, failed_cases = 0; long checked = 0, mism = 0;
  int tol = getenv("SCENE_TOL") ? atoi(getenv("SCENE_TOL")) : 0;   // strict on the Mac: every value matched exactly; set SCENE_TOL=1 on other libm builds
  while (std::getline(in, line)) {
    if (line.empty() || line[0] == '#') continue;
    std::istringstream hs(line);
    std::string kw, scene, name; int speed, r, g, b, n, frames; double drift, beat_s;
    hs >> kw >> scene >> name >> speed >> drift >> r >> g >> b >> beat_s >> n >> frames;
    if (kw != "case") { fprintf(stderr, "bad line: %s\n", line.c_str()); return 2; }
    cases++;
    OceanState os; DimState ds; CheckersState cs; DiscoState dc; StrobeState sb; LayersState ly; CoreState co; HeartbeatState hb; SplitState sp;
    EverywhereState ew;
    Stage sg; bool live[MAX_LIGHTS]; for (int i = 0; i < n; i++) live[i] = true;
    int rows = 1, hole; hs >> rows; while (hs >> hole) live[hole] = false;   // map cases end with <rows> <empty places...>
    sg.build(n, rows, live);
    int case_bad = 0, worst = 0;
    for (int f = 0; f < frames; f++) {
      std::getline(in, line);
      std::istringstream ls(line);
      double dt; ls >> dt;
      Rgb out[MAX_LIGHTS];
      if (scene == "ocean") ocean_step(os, dt, beat_s, speed, drift, r, g, b, sg, out);
      else if (scene == "disco") disco_step(dc, dt, beat_s, speed, drift, r, g, b, sg, out);
      else if (scene == "strobe") out[0] = strobe_step(sb, dt, beat_s, speed, drift, r, g, b);
      else if (scene == "layers") layers_step(ly, dt, beat_s, speed, drift, r, g, b, sg, out);
      else if (scene == "core") core_step(co, dt, beat_s, speed, drift, r, g, b, sg, out);
      else if (scene == "heartbeat") heartbeat_step(hb, dt, beat_s, speed, drift, r, g, b, sg, out);
      else if (scene == "split") split_step(sp, dt, beat_s, speed, drift, r, g, b, sg, out);
      else if (scene == "checkers") checkers_step(cs, dt, beat_s, speed, r, g, b, sg, out);
      else if (scene == "everywhere") everywhere_step(ew, dt, beat_s, speed, r, g, b, sg, out);
      else { out[0] = dim_step(ds, dt, beat_s, speed, r, g, b); }
      int e[3 * MAX_LIGHTS], ne = 0, v;
      while (ls >> v) e[ne++] = v;
      if (ne == 0) continue;
      int m = (scene == "ocean" || scene == "checkers" || scene == "disco" || scene == "layers" || scene == "core" || scene == "heartbeat" || scene == "split" || scene == "everywhere") ? n : 1;
      if (ne != 3 * m) { fprintf(stderr, "%s frame %d: expected %d numbers, got %d\n", name.c_str(), f, 3 * m, ne); return 2; }
      checked++;
      for (int i = 0; i < m; i++) {
        if (m == n && !live[i]) continue;         // nothing is sent to an empty place
        int got[3] = {out[i].r, out[i].g, out[i].b};
        for (int c = 0; c < 3; c++) {
          int d = abs(got[c] - e[3 * i + c]);
          if (d > worst) worst = d;
          if (d > tol) { mism++; if (case_bad++ < 3) fprintf(stderr, "  %s frame %d light %d ch %d: C++ %d, Python %d\n", name.c_str(), f, i, c, got[c], e[3 * i + c]); }
        }
      }
    }
    printf("%-34s %s (worst diff %d)\n", name.c_str(), case_bad ? "FAIL" : "ok", worst);
    if (case_bad) failed_cases++;
  }
  printf("\n%d cases, %ld checked frames, %ld values off by more than %d, %d cases failed\n", cases, checked, mism, tol, failed_cases);
  return failed_cases ? 1 : 0;
}
