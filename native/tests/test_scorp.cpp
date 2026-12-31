// scorp.cpp against Stage Lighting's real Scorpion code (scorp_vectors.txt, made by gen_scorp_vectors.py): every channel of every laser.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "scorp.h"
#include "rig.h"
using namespace scenes;
static Rgb look(int i, double t, Rgb c, int j) {
  int r = c.r, g = c.g, b = c.b; if (j % 4 == 1 && !(i % 2)) { r = c.b; g = c.r; b = c.g; }
  static const uint8_t P[6][3] = {{255, 0, 0}, {255, 220, 0}, {0, 255, 0}, {0, 230, 255}, {0, 0, 255}, {255, 0, 200}};
  if (j % 4 == 2) { const uint8_t *p = P[(i + (int)(t / 3)) % 6]; r = p[0]; g = p[1]; b = p[2]; }
  const double lv = j % 5 == 3 && (int)(t / 2 + i / 3.0) % 2 ? 0.0 : 0.5 + 0.5 * sin(t * .8 + i);
  return Rgb{(uint8_t)(int)(r * lv), (uint8_t)(int)(g * lv), (uint8_t)(int)(b * lv)};
}
int main() {
  FILE *f = fopen("scorp_vectors.txt", "r"); if (!f) return 2; static char line[1024]; static uint8_t dmx[600];
  Scorps s; ScorpAim aim[MAX_SCORPS]; uint16_t addr[MAX_SCORPS]; double x[MAX_CELLS], y[MAX_CELLS], sx[MAX_SCORPS], sy[MAX_SCORPS]; Rgb lk[MAX_CELLS]; ScorpIn in;
  int n = 0, rows, places = 0, j = -1, secs, sc, sp, r, g, b, las, gl, lin, op, touch, point, limit, done = 0, left = 0, runs = 0; double beat, t = 0; long chans = 0, wrong = 0, lit = 0, low = 0, dark = 0; bool bad = false;
  auto tick = [&]() {
    for (int i = 0; i < places; i++) lk[i] = look(i, t, Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b}, j);
    in.now = in.grid_t = t; in.blast = sc == 26 ? fmod(t * .37, 1.0) : -1; s.tick(in); s.write(dmx); t += 0.05; done++; left--;
    for (int i = 0; i < n; i++) { const uint8_t *c = dmx + addr[i]; lit += c[2] > 0; if (c[2] && !las) dark++; if (c[6] > 64 - 32 * aim[i].lo / 100.0 + 0.51 || c[6] < 32 || c[6] > 96) low++; }
  };
  while (fgets(line, sizeof line, f)) {
    if (line[0] == '#') continue;
    if (!strncmp(line, "case", 4)) {
      while (left > 0) tick();
      char *p = line + 4; n = strtol(p, &p, 10); rows = strtol(p, &p, 10); places = strtol(p, &p, 10); Rig m; m.rows = rows; m.ncells = places; int x0 = 99, x1 = -99, y0 = 99, y1 = -99, cx, cy;
      for (int i = 0; i < places; i++) { m.cell_pos(i, cx, cy); x0 = cx < x0 ? cx : x0; x1 = cx > x1 ? cx : x1; y0 = cy < y0 ? cy : y0; y1 = cy > y1 ? cy : y1; }
      for (int i = 0; i < places; i++) { m.cell_pos(i, cx, cy); x[i] = x1 > x0 ? 2.0 * (cx - x0) / (x1 - x0) - 1.0 : 0; y[i] = y1 > y0 ? 2.0 * (cy - y0) / (y1 - y0) - 1.0 : 0; }
      for (int i = 0; i < n; i++) { addr[i] = strtol(p, &p, 10); const int w = strtol(p, &p, 10); sx[i] = w < 0 ? 0 : x[w]; sy[i] = w < 0 ? 0 : y[w]; aim[i].hi = strtod(p, &p); aim[i].lo = strtod(p, &p); aim[i].straight = strtod(p, &p); }
      s = Scorps(); s.setup(n, addr, sx, sy); for (int i = 0; i < n; i++) s.aim(i, aim[i]); t = 0; j = -1; continue;
    }
    if (!strncmp(line, "run", 3)) {
      while (left > 0) tick();
      if (sscanf(line, "run %d %d %d %lf %d %d %d %d %d %d %d %d %d %d", &secs, &sc, &sp, &beat, &r, &g, &b, &las, &gl, &lin, &op, &touch, &point, &limit) != 14) return 2;
      j++; runs++; bad = false; done = 0; left = (int)(secs / 0.05); in = ScorpIn(); in.beat_s = beat; in.scene = sc; in.speed = sp; in.lasers = las; in.glide = gl; in.linear = lin; in.opening = op;
      in.n = places; in.look = lk; in.x = x; in.y = y; in.touched = touch >= 0 ? 1u << touch : 0; in.point = point; in.limit = limit; continue;
    }
    char *p = line + 3; const int k = strtol(p, &p, 10); while (*p == ' ') p++;
    while (done <= k) tick();
    for (int i = 0; i < n; i++) for (int c = 0; c < 10; c++, p += 2) { char h[3] = {p[0], p[1], 0}; const int want = strtol(h, 0, 16); chans++; if (want != dmx[addr[i] + c]) { wrong++; if (!bad) printf("  scene %d run %d tick %d laser %d channel %d: %d, should be %d\n", sc, j, k, i, c + 1, dmx[addr[i] + c], want); bad = true; } }
  }
  while (left > 0) tick();
  ScorpAim a; int fails = 0; scorp_set_limit(a, SL_LO, 150); fails += a.lo != 100; scorp_set_limit(a, SL_LO, 20); fails += scorp_straight(a) != 20; scorp_set_limit(a, SL_HI, 5); fails += a.hi != 20; scorp_set_limit(a, SL_STRAIGHT, -50); fails += a.straight != 20;
  printf("scorpions: %d runs, %ld channels compared with the real code, %ld wrong; laser on in %ld, on with lasers switched off %ld, aimed below the lowest %ld, limits %d failed\n", runs, chans, wrong, lit, dark, low, fails);
  return wrong || low || dark || fails || !lit ? 1 : 0;
}
