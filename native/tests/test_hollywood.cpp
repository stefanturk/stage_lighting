// Hollywood without swivels and the favorite presets, against Stage Lighting's own order and lists (gen_hollywood_vectors.py).
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <string>
#include "hollywood.h"
#include "presets.h"
#include "rig.h"
using namespace scenes;
static int bad = 0;
static void check(const char *what, bool ok) { printf("  %s %s\n", ok ? "ok  " : "FAIL", what); if (!ok) bad++; }
static const char *NAMES[32] = {"off", "dim", "ocean", "checkers", "disco", "layers", "split", "heartbeat", "core", "strobe", "all", "everywhereallatonce", "rainbow", "normie", "mirror", "subdivide", "shift", "aurora",
  "sparkle", "radar", "jellyfish", "ghosts", "ripple", "stars", "siren", "lightsabers", "fireworks", "chase", "stage", "audience", "hollywood", "discoball"};
static int number(const char *s) { for (int i = 0; i < 32; i++) if (!strcmp(s, NAMES[i])) return i; return -1; }
static int bits(uint32_t m) { int n = 0; for (; m; m &= m - 1) n++; return n; }
int main(int argc, char **argv) {
  FILE *f = fopen(argc > 1 ? argv[1] : "hollywood_vectors.txt", "r"); if (!f) { printf("no vectors\n"); return 2; }
  static char line[4096]; static Stage sg; int tours = 0, wrong = 0, sets = 0, badsets = 0;
  while (fgets(line, sizeof line, f)) {
    line[strcspn(line, "\n")] = 0; char *c = strstr(line, " : "); if (line[0] == '#' || !c) continue;
    *c = 0; std::string want = c + 3;
    if (!strncmp(line, "tour", 4)) {
      int n, rows; char on[64]; if (sscanf(line, "tour %d %d %63s", &n, &rows, on) != 3) return 2;
      bool live[STAGE_CELLS]; for (int i = 0; i < n; i++) live[i] = on[i] == '1';
      sg.build(n, rows, live); uint8_t o[2 * STAGE_CELLS]; const int k = hollywood_tour(sg, nullptr, o);
      std::string got; for (int i = 0; i < k; i++) got += (i ? " " : "") + std::to_string(o[i]);
      tours++; if (got != want) { if (!wrong++) printf("  %s\n   want %s\n   got  %s\n", line, want.c_str(), got.c_str()); }
    } else { sets++; bool ok = false; for (int i = 0; i < PRESETS; i++) if (!strcmp(PRESET[i].id, line + 7) && want == PRESET[i].scenes) ok = true; if (!ok) badsets++; }
  }
  printf("  %d maps, %d in another order\n", tours, wrong); check("the order is Stage Lighting's on every map", tours > 100 && !wrong);
  check("the presets are Stage Lighting's", sets == PRESETS && !badsets);
  bool four = true; for (int i = 0; i < PRESETS; i++) if (bits(preset_mask(i, true, number)) != 16 || bits(preset_mask(i, false, number)) != 16) four = false;
  check("16 scenes each, with a disco ball and without", four);
  check("no ball: Strobe instead", (preset_mask(2, false, number) & Config::mask_of(9)) && !(preset_mask(2, false, number) & Config::mask_of(31)) && (preset_mask(2, true, number) & Config::mask_of(31)));
  // time: one light at a time, a second each on Medium, everything else back at 0
  sg.build(4, 1); Hollywood h; h.start(); double w[STAGE_CELLS]; int seen[8], n = 0; bool two = false;
  for (int i = 0; i < 700; i++) { h.step(0.01, 1, sg, nullptr, w); int full = 0; for (int c = 0; c < 4; c++) if (w[c] > .98) { full++; if (!n || seen[n - 1] != c) if (n < 8) seen[n++] = c; } if (full > 1) two = true; }
  const int want[7] = {0, 1, 2, 3, 2, 1, 0}; check("7 seconds: 1 2 3 4 3 2 1, never two at once", n >= 7 && !memcmp(seen, want, sizeof want) && !two);
  bool skip[STAGE_CELLS] = {false, true, true, true}; h.start(); bool only = true; for (int i = 0; i < 300; i++) { h.step(0.01, 3, sg, skip, w); if (w[1] + w[2] + w[3] > 0) only = false; }
  check("lights without a turn stay at Dim", only && w[0] == 1);
  const Rgb a = toward_white(Rgb{71, 1, 1}, 0), b = toward_white(Rgb{71, 1, 1}, 1); check("from the colour to white", a.r == 71 && a.g == 1 && b.r == 255 && b.g == 255 && b.b == 255);
  uint8_t cn[LT_COUNT] = {0}; Rig r; cn[LT_PAR7] = 4; auto fit = [&](bool s) { const char *e = rig_set_counts(r, cn); return e ? -1 : fitting_preset(r, s); };
  bool ok = fit(false) == 0 && fit(true) == 1; cn[LT_WHEEL] = 1; ok = ok && fit(false) == 2 && fit(true) == 4; cn[LT_WHEEL] = 0; cn[LT_AMKI] = 1; ok = ok && fit(false) == 3; cn[LT_SWIVEL] = 1; ok = ok && fit(false) == 4;
  check("which preset fits which lights", ok);
  printf("%s\n", bad ? "FAILED" : "ALL OK"); return bad ? 1 : 0;
}
