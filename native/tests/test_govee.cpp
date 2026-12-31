// govee.cpp against Stage Lighting's real Govee sender (govee_vectors.txt), and the plug's own "is it there?" rules.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "govee.h"
using namespace scenes;
static uint32_t crc(const char *p, int n) { uint32_t c = ~0u; for (int i = 0; i < n; i++) { c ^= (uint8_t)p[i]; for (int k = 0; k < 8; k++) c = c >> 1 ^ (0xEDB88320u & (0u - (c & 1))); } return ~c; }
int main() {
  GoveeStrip s; int np = 0, sn = 0, sp = 0, sw = 0; static char big[700]; static Rgb col[MAX_PIECES];
  FILE *f = fopen("govee_vectors.txt", "r"); if (!f) return 2; char line[300], p[200]; GoveeBulb b; int n = 0, wrong = 0, pk = 0, texts = 0;
  while (fgets(line, sizeof line, f)) {
    int h, q, ms, r, g, bl, c[3]; line[strcspn(line, "\n")] = 0;
    if (!strncmp(line, "text ", 5)) { govee_packet(p, sizeof p, texts++ ? Rgb{255, 7, 90} : Rgb{0, 0, 0}); if (strcmp(p, line + 5)) { wrong++; printf("  %s\n  %s\n", p, line + 5); } continue; }
    if (sscanf(line, "run %d %d", &h, &q) == 2) { b = GoveeBulb(); if (h) b.answered(100); b.set_quiet(q); continue; }
    if (sscanf(line, "strip %d", &h) == 1) { np = h; s = GoveeStrip(); continue; }
    if (!strcmp(line, "rearm")) { s.rearm(); continue; }
    if (sscanf(line, "s %d %d", &ms, &q) == 2) {
      for (int i = 0; i < np; i++) { const uint32_t v = (uint32_t)q * 2654435761u + (uint32_t)i * 40503u; col[i] = Rgb{(uint8_t)(v >> 24), (uint8_t)(v >> 16), (uint8_t)(v >> 8)}; }
      const char *w = strchr(line + 2, ' '); w = strchr(w + 1, ' ') + 1; char got[60] = "-"; int o = 0; double now = ms / 1000.0;
      for (GoveeStrip::Send k; (k = s.due(col, np, now)) != GoveeStrip::NONE; ) {
        const char *x = k == GoveeStrip::BRIGHT ? GOVEE_BRIGHT : k == GoveeStrip::ON ? GOVEE_STREAM_ON : big; const int len = k == GoveeStrip::FRAME ? govee_frame(big, sizeof big, col, np) : (int)strlen(x);
        o += snprintf(got + o, sizeof got - o, o ? " %08x" : "%08x", crc(x, len)); s.sent(k, col, np, now); sp++; if (k != GoveeStrip::FRAME) now += .1;      // Stage Lighting waits inside the call
      }
      sn++; if (strcmp(got, w) && sw++ < 5) printf("  strip of %d: %s, plug %s\n", np, line, got);
      continue;
    }
    if (sscanf(line, "t %d %d %d %d", &ms, &r, &g, &bl) != 4) continue;
    const bool want = sscanf(line, "t %*d %*d %*d %*d %d %d %d", c, c + 1, c + 2) == 3; Rgb w; const bool got = b.due(Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)bl}, ms / 1000.0, w); if (got) b.sent(w, ms / 1000.0);
    n++; pk += got; if (got != want || (got && (w.r != c[0] || w.g != c[1] || w.b != c[2]))) { if (wrong++ < 5) printf("  %s: %d %d %d %d\n", line, got, w.r, w.g, w.b); }
  }
  int fails = 0; auto check = [&](bool ok, const char *what) { if (!ok) { fails++; printf("FAIL %s\n", what); } };
  { GoveeBulb x; Rgb w; int asked = 0; for (double t = 0; t < 20; t += .01) { asked += x.probe(t); check(!x.due(Rgb{9, 9, 9}, t, w), "no colour before it answered"); } check(asked == 10, "asked every 2 s");
    x.answered(20); asked = 0; for (double t = 20.01; t < 80; t += .01) asked += x.probe(t); check(asked >= 3 && asked <= 4 && x.ok(), "then every 20 s"); for (double t = 80; t < 90; t += .01) x.probe(t); check(x.quiet(), "quiet after 65 s of silence");
    x.answered(90); check(x.ok() && x.due(Rgb{9, 9, 9}, 90, w), "back at once when it answers"); }
  { GoveeBulb x; x.answered(0); int asked = 0; for (double t = .01; t < 20; t += .01) if (x.probe(t, true)) { asked++; check(!x.answered(t + .005), "a strip that answers is left alone"); } check(asked >= 9 && asked <= 10, "a strip is asked every 2 s");
    for (double t = 20; t < 27; t += .01) x.probe(t, true); check(x.answered(27), "back after missing questions: wake it again"); check(!x.answered(28), "only once"); }
  { Rgb p[3] = {{0, 0, 0}, {100, 0, 0}, {100, 200, 0}}, o[30]; govee_blend(p, 3, o, 30); check(o[0].r == 0 && o[29].g == 200 && o[14].r >= 94 && o[15].r == 100, "parts blend over the pieces"); int up = 1; for (int i = 1; i < 30; i++) up &= o[i].r >= o[i - 1].r && o[i].g >= o[i - 1].g; check(up, "smoothly");
    govee_blend(p, 3, o, 2); govee_blend(p, 1, o, 5); check(o[4].r == 0, "one part = one color"); check(govee_pieces("H61D3") == 42 && govee_pieces("H14A1") == 1 && govee_pieces("H9999") == 0, "models"); }
  printf("govee strips: %d moments, %d packets, %d wrong\n", sn, sp, sw); wrong += sw; if (!sp) fails++;
  printf("govee: %d moments compared with the real sender, %d packets, %d wrong; own rules %d failed\n", n, pk, wrong, fails); return wrong || fails || !pk || texts != 2;
}
