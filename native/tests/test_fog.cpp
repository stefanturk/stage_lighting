// fog.cpp against Stage Lighting's real fog rules (fog_vectors.txt), and the rules that must hold whatever happens.
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "fog.h"
using namespace scenes;
static long n = 0, bad = 0;
static void ok(bool y, const char *line) { n++; if (!y && bad++ < 8) printf("  wrong: %s", line); }
int main(int argc, char **argv) {
  FILE *f = fopen(argc > 1 ? argv[1] : "fog_vectors.txt", "r"); if (!f) return 2;
  static FogMachine m; char l[400], id[60]; double now, ex, rdy, a[3], b[2]; int sc, mu, bl, why, lv, q[7]; long puffs = 0, holds = 0;
  while (fgets(l, sizeof l, f)) {
    if (l[0] == '#') continue;
    if (!strncmp(l, "new", 3)) { m = FogMachine(); m.start(5.0, 0, -1e9); }
    else if (l[0] == 't') { if (sscanf(l, "t %lf %d %lf %d %d %d %d %lf", &now, &sc, &ex, &mu, &bl, &why, &lv, &rdy) != 8) return 2;
      const int w = m.tick(FogIn{now, sc, ex, mu != 0, bl != 0}); puffs += why != 0; ok(w == why && m.out.level(now) == lv && fabs(m.ready_in(now) - rdy) < 1e-6, l); }
    else if (l[0] == 'h') { if (sscanf(l, "h %lf %59s %d %d %d", &now, id, &sc, &why, &lv) != 5) return 2; holds++; const int w = m.hold(fog_press(id), sc, now); ok(w == why && m.out.level(now) == lv, l); }
    else if (l[0] == 'r') { if (sscanf(l, "r %lf %59s %d", &now, id, &lv) != 3) return 2; m.release(fog_press(id), now); ok(m.out.level(now) == lv, l); }
    else if (l[0] == 'k') m.skip_wait();
    else if (l[0] == 'w') { sscanf(l, "w %lf", &now); m.restart_wait(now); }
    else if (l[0] == 's') { if (sscanf(l, "s %lf %lf %lf %d %d %d %lf %lf %lf %d %d %d %d", &a[0], &a[1], &a[2], &q[0], &q[1], &q[2], &now, &b[0], &b[1], &q[3], &q[4], &q[5], &q[6]) != 13) return 2;
      FogConfig c; c.wait_min = a[0]; c.puff_s = a[1]; c.puff_level = (int)a[2]; c.auto_on = q[0]; c.on_wake = q[1]; c.on_scene = q[2]; m.set(c, now);
      ok(fabs(m.cfg.wait_min - b[0]) < 1e-9 && fabs(m.cfg.puff_s - b[1]) < 1e-9 && m.cfg.puff_level == q[3] && m.cfg.auto_on == q[4] && m.cfg.on_wake == q[5] && m.cfg.on_scene == q[6], l);
      uint8_t o[FOG_BLOB_SIZE]; fog_encode(m.cfg, o); FogConfig d; ok(fog_decode(o, sizeof o, d) && !memcmp(&d.wait_min, &m.cfg.wait_min, sizeof(double)) && d.puff_s == m.cfg.puff_s && d.puff_level == m.cfg.puff_level && d.auto_on == m.cfg.auto_on && d.on_wake == m.cfg.on_wake && d.on_scene == m.cfg.on_scene && d.leds, "stored settings\n");
      d.leds = false; fog_encode(d, o); FogConfig e; ok(fog_decode(o, sizeof o, e) && !e.leds && e.on_scene == d.on_scene && e.auto_on == d.auto_on, "lights off is stored\n");
      o[4] ^= 1; ok(!fog_decode(o, sizeof o, d) && !d.auto_on, "a damaged one falls back to off\n"); }
    else if (l[0] == 'c') { int c[9]; if (sscanf(l, "c %lf %d %d %d %d %d %d %d %d %d %d", &now, &sc, c, c + 1, c + 2, c + 3, c + 4, c + 5, c + 6, c + 7, c + 8) != 11) return 2;
      const Rgb g = m.out.kicked(Rgb{(uint8_t)c[0], (uint8_t)c[1], (uint8_t)c[2]}, Rgb{(uint8_t)c[3], (uint8_t)c[4], (uint8_t)c[5]}, now, sc); ok(g.r == c[6] && g.g == c[7] && g.b == c[8], l); }
  }
  // Whatever the page does: a press held for ever ends after 30 s, a page that vanishes ends it in half a second, the sender alone ends it.
  { FogMachine x; x.start(0, 2, -1e9); double on = 0; for (double t = 1; t < 200; t += 0.1) { x.hold(7, 255, t); if (x.out.level(t)) on += 0.1; } ok(on > 29 && on < 30.3, "held for ever\n"); }
  { FogMachine x; x.start(0, 2, -1e9); x.hold(7, 255, 1); ok(x.out.level(1.4) == 255 && x.out.level(1.51) == 0, "the page vanished\n"); }
  { FogOut o; for (double t = 0; t < 40; t += 0.1) { o.fog(255, 99, t); ok(o.level(t + 10.01) == 0, "one ask is 10 s at most\n"); } }
  { FogMachine x; x.start(0, 2, -1e9); x.hold(7, 255, 1); x.quit(1.1); ok(x.out.level(1.1) == 0 && x.hold(7, 255, 1.2) == FogMachine::FOG_OVER, "taken off the list mid-press\n"); }
  printf("fog: %ld checks (%ld puffs, %ld button beats), %ld failed\n", n, puffs, holds, bad); return bad || !puffs || !holds ? 1 : 0;
}
