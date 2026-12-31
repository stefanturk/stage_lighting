// Checks SceneFade and fade_seconds against fade_vectors.txt (made from Stage Lighting's _hsv_lerp_rgb) and the plain rules.
#include "scenes.h"
#include <stdio.h>
#include <stdlib.h>
#include <string>
#include <sstream>
#include <fstream>
using namespace scenes;
static int bad = 0, checks = 0;
#define CHECK(c, msg) do { checks++; if (!(c)) { bad++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)
int main(int argc, char **argv) {
  std::ifstream in(argc > 1 ? argv[1] : "fade_vectors.txt");
  if (!in) { fprintf(stderr, "cannot open vectors\n"); return 2; }
  std::string line; int cases = 0; long frames = 0, mism = 0;
  int tol = getenv("SCENE_TOL") ? atoi(getenv("SCENE_TOL")) : 0;
  while (std::getline(in, line)) {
    if (line.empty() || line[0] == '#') continue;
    std::istringstream hs(line); std::string kw, name; int scene, n, nf; double beat;
    hs >> kw >> name >> scene >> beat >> n >> nf;
    if (kw != "case") { fprintf(stderr, "bad line: %s\n", line.c_str()); return 2; }
    cases++;
    std::getline(in, line); std::istringstream fs(line); std::string w; fs >> w;
    SceneFade fd; Rgb prev[MAX_LIGHTS];
    for (int i = 0; i < n; i++) { int r, g, b; fs >> r >> g >> b; prev[i] = Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b}; }
    fd.apply(0, prev, n);                       // the old look is on stage
    fd.begin(fade_seconds(scene, beat));
    int case_bad = 0;
    for (int f = 0; f < nf; f++) {
      std::getline(in, line); std::istringstream ls(line);
      double dt; ls >> dt; Rgb out[MAX_LIGHTS]; int v;
      for (int i = 0; i < n; i++) { int r, g, b; ls >> r >> g >> b; out[i] = Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b}; }
      ls >> w;   // '|'
      fd.apply(dt, out, n); frames++;
      for (int i = 0; i < n; i++) {
        int got[3] = {out[i].r, out[i].g, out[i].b};
        for (int c = 0; c < 3; c++) { ls >> v; if (abs(got[c] - v) > tol) { mism++; if (case_bad++ < 3) fprintf(stderr, "  %s frame %d light %d ch %d: C++ %d, Python %d\n", name.c_str(), f, i, c, got[c], v); } }
      }
    }
    printf("%-36s %s\n", name.c_str(), case_bad ? "FAIL" : "ok");
    if (case_bad) bad++;
  }
  // the plain rules
  CHECK(fade_seconds(1, 0.5) == 2.0 && fade_seconds(1, 1.5) == 2.0, "into Dim is a flat 2 s");
  CHECK(fade_seconds(2, 0.5) == 1.0 && fade_seconds(4, 0.25) == 0.5, "other scenes: 2 beats");
  CHECK(fade_seconds(2, 0.05) == 0.2, "never shorter than 0.2 s");
  { SceneFade fd; Rgb o[2] = {{200, 100, 50}, {0, 255, 0}}; fd.apply(0.02, o, 2);                    // nothing running: untouched
    CHECK(o[0].r == 200 && o[1].g == 255, "no fade running leaves the frame alone"); }
  { SceneFade fd; Rgb a[1] = {{255, 0, 0}}; fd.apply(0, a, 1); fd.begin(1.0);                         // cut cancels
    Rgb s[1] = {{0, 0, 255}}; fd.cut(s, 1); Rgb o[1] = {{0, 0, 255}}; fd.apply(0.1, o, 1);
    CHECK(o[0].b == 255 && o[0].r == 0 && !fd.active, "a hard cut drops the fade and remembers the strobe look"); }
  { SceneFade fd; Rgb a[1] = {{255, 0, 0}}; fd.apply(0, a, 1); fd.reset(); fd.begin(1.0);              // reset = from black
    Rgb o[1] = {{255, 0, 0}}; fd.apply(0.0, o, 1); CHECK(o[0].r == 0 && o[0].g == 0 && o[0].b == 0, "after reset the fade starts from black"); }
  { SceneFade fd; fd.begin(2.0); Rgb o[1] = {{255, 70, 0}}; int prevv = -1; bool mono = true;   // black -> orange never overshoots and rises
    for (int i = 0; i < 90; i++) { Rgb f1[1] = {o[0]}; fd.apply(0.025, f1, 1); int vv = f1[0].r; if (vv < prevv) mono = false; prevv = vv; }
    CHECK(mono && prevv == 255, "black to orange rises steadily and lands exactly"); }
  printf("%d cases, %ld frames, %ld values off, %d rule checks, %d failed\n", cases, frames, mism, checks, bad);
  return (bad || mism) ? 1 : 0;
}
