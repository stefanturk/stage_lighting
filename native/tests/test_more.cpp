// more.cpp against the answers of Stage Lighting's real loops (real_vectors.txt). One step of rounding (1 of 255) is allowed.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "more.h"
#include "look.h"
using namespace scenes;
struct Play {                                       // any scene behind one door
  int id = 0; More more; CheckersState ch; DiscoState di; LayersState la; SplitState sp; HeartbeatState hb; CoreState co; StrobeState st; OceanState oc; EverywhereState ew;
  void start(int i, uint32_t seed) { id = i; if (More::has(i)) more.start(i, seed); ch = CheckersState(); di = DiscoState(); di.rng = seed; la = LayersState(); sp = SplitState(); sp.rng = seed; hb = HeartbeatState(); hb.rng = seed; co = CoreState(); oc = OceanState(); ew = EverywhereState(); st = StrobeState(); }
  void step(const SceneIn &q, const Stage &sg, Rgb *o) {
    switch (id) {
      case 2: ocean_step(oc, q.dt, q.beat_s, q.speed, q.drift, q.r, q.g, q.b, sg, o); break;
      case 11: everywhere_step(ew, q.dt, q.beat_s, q.speed, q.r, q.g, q.b, sg, o); break;
      case 3: checkers_step(ch, q.dt, q.beat_s, q.speed, q.r, q.g, q.b, sg, o); break;
      case 4: disco_step(di, q.dt, q.beat_s, q.speed, q.drift, q.r, q.g, q.b, sg, o); break;
      case 5: layers_step(la, q.dt, q.beat_s, q.speed, q.drift, q.r, q.g, q.b, sg, o); break;
      case 6: split_step(sp, q.dt, q.beat_s, q.speed, q.drift, q.r, q.g, q.b, sg, o); break;
      case 7: heartbeat_step(hb, q.dt, q.beat_s, q.speed, q.drift, q.r, q.g, q.b, sg, o); break;
      case 8: core_step(co, q.dt, q.beat_s, q.speed, q.drift, q.r, q.g, q.b, sg, o); break;
      case 9: { Rgb c = strobe_step(st, q.dt, q.beat_s, q.speed, q.drift, q.r, q.g, q.b); for (int i = 0; i < sg.n; i++) o[i] = c; break; }
      default: more.step(q, sg, o);
    }
  }
};
int main(int argc, char **argv) {
  FILE *f = fopen(argc > 1 ? argv[1] : "real_vectors.txt", "r"); if (!f) { puts("no vectors"); return 2; }
  static char line[4096]; static Play m; static Rgb out[MAX_LIGHTS]; Stage sg; SceneIn in; int at = -1, id = 0, cases = 0, bad = 0, badcases = 0, off1 = 0; long lights = 0; bool ok = true, live[STAGE_CELLS], air[STAGE_CELLS]; uint8_t pieces[STAGE_CELLS];
  while (fgets(line, sizeof line, f)) {
    if (line[0] == '#') continue;
    if (!strncmp(line, "case", 4)) {
      int n, rows, sp, r, g, b, fr; unsigned seed; double dr, bs; char bits[64];
      if (sscanf(line, "case %d %d %d %63s %d %lf %lf %d %d %d %u %d", &id, &n, &rows, bits, &sp, &dr, &bs, &r, &g, &b, &seed, &fr) != 12) return 2;
      const char *q = strstr(line, " p="); if (q) q += 3;
      for (int i = 0; i < n; i++) { live[i] = bits[i] != '0'; air[i] = bits[i] == 'a'; pieces[i] = 1; if (q) { char *e; pieces[i] = (uint8_t)strtol(q, &e, 10); q = e + 1; } }
      sg = Stage(); sg.build(n, rows, live, pieces, air); in = SceneIn{0, bs, sp, dr, r, g, b, warm_white(1.0)}; m.start(id, seed); at = -1; cases++; ok = true; continue;
    }
    char *p; int j = strtol(line, &p, 10);
    while (at < j) { in.dt = at < 0 ? 0 : 0.025; m.step(in, sg, out); at++; }
    p++;
    for (int i = 0; i < sg.n; i++, p += 6) {
      if (!sg.live[i]) continue;
      unsigned v; sscanf(p, "%6x", &v); int d[3] = {abs(out[i].r - (int)(v >> 16)), abs(out[i].g - (int)(v >> 8 & 255)), abs(out[i].b - (int)(v & 255))};
      int w = d[0] > d[1] ? d[0] : d[1]; if (d[2] > w) w = d[2];
      lights++; off1 += w == 1;
      if (w > 1) { bad++; if (ok) { badcases++; printf("  scene %d, case %d (%d places, %d rows), frame %d, place %d: %02x%02x%02x, should be %06x\n", id, cases, sg.n, sg.rows, j, i, out[i].r, out[i].g, out[i].b, v); } ok = false; }
    }
  }
  printf("more scenes: %d cases, %ld lights compared with the real loops, %d one step apart, %d wrong (in %d cases)\n", cases, lights, off1, bad, badcases);
  return bad ? 1 : 0;
}
