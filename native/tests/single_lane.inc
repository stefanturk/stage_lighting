// One "lane" of test_single.cpp: every scene behind two plain functions. Compiled twice, once per kind of number, so the two can run side by side.
// (-DPLUG_SINGLE -Dscenes=scenes_single -DLANE=single for the plug's kind, -DLANE=dbl for the Mac's.)
#include "play.h"
#include "look.h"
using namespace scenes;
#define CAT2(a, b) a##b
#define CAT(a, b) CAT2(a, b)
static ScenePlay play; static Stage sg; static SceneFade fd;
void CAT(start_, LANE)(int scene, int n, int rows, const bool *live, const unsigned char *pieces, const bool *air, unsigned seed) {
  sg = Stage(); sg.build(n, rows, live, pieces, air); fd.reset(); fd.begin(2.0); play.start(scene, seed);
}
int CAT(step_, LANE)(double dt, double beat, int speed, double drift, int r, int g, int b, unsigned char *o) {
  static Rgb out[MAX_LIGHTS];
  play.step(SceneIn{dt, beat, speed, drift, r, g, b, warm_white(1.0)}, false, sg, out); fd.apply(dt, out, sg.n);
  for (int i = 0; i < sg.n; i++) { o[3 * i] = sg.live[i] ? out[i].r : 0; o[3 * i + 1] = sg.live[i] ? out[i].g : 0; o[3 * i + 2] = sg.live[i] ? out[i].b : 0; }
  return sg.n;
}
