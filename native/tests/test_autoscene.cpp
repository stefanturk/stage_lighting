// Tests for Auto Scene: timing, standing down, no quick repeats, mask, length changes. Build + run: ./run_tests.sh
#include "autoscene.h"
#include "config.h"
#include <stdio.h>
#include <string.h>
using namespace scenes;
static int fails = 0, checks = 0;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; printf("FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

int main() {
  const double beat = 0.5, win = 64 * beat;   // 32 s per window at 1x
  uint8_t sc = 0, rgb[3];
  { // off -> never picks; turning on starts a full window from now
    AutoScene a; bool any = false;
    for (double t = 0; t < 200; t += 0.05) any |= a.update(t, false, false, beat, 1, 0xFE, &sc, rgb);
    CHECK(!any, "off never picks");
    CHECK(!a.update(300.0, true, false, beat, 1, 0xFE, &sc, rgb), "enabling does not pick at once");
    CHECK(!a.update(300.0 + win - 0.1, true, false, beat, 1, 0xFE, &sc, rgb), "no pick before a full window");
    CHECK(a.update(300.0 + win + 0.01, true, false, beat, 1, 0xFE, &sc, rgb), "picks after a full window");
    CHECK(sc >= 2 && sc <= 8, "picked scene is 2..8 (never Dim)");
  }
  { // one pick per window, windows 32 s apart, 20 minutes: ~37 picks; never the same scene within 3 picks
    AutoScene a; a.update(0, true, false, beat, 1, 0xFE, &sc, rgb);
    int picks = 0; uint8_t last[40]; int bad_repeat = 0, bad_color = 0; int lastc[40];
    for (double t = 0; t < 1200; t += 0.05) if (a.update(t, true, false, beat, 1, 0xFE, &sc, rgb)) {
      last[picks] = sc;
      int ci = 0; for (; ci < AutoScene::NCOLORS; ci++) if (!memcmp(rgb, AutoScene::color(ci), 3)) break;
      lastc[picks] = ci; if (ci == AutoScene::NCOLORS) bad_color++;
      for (int k = 1; k <= 3; k++) if (picks - k >= 0) { if (last[picks - k] == sc) bad_repeat++; if (lastc[picks - k] == ci) bad_color++; }
      picks++;
    }
    CHECK(picks >= 36 && picks <= 38, "about one pick per 32 s over 20 minutes");
    CHECK(bad_repeat == 0, "no scene repeats within the last 3 picks");
    CHECK(bad_color == 0, "colours come from the list and do not repeat within 3 picks");
  }
  { // length 2x / 4x
    AutoScene a; a.update(0, true, false, beat, 2, 0xFE, &sc, rgb);
    CHECK(!a.update(win * 2 - 0.2, true, false, beat, 2, 0xFE, &sc, rgb), "2x: nothing at 1x");
    CHECK(a.update(win * 2 + 0.2, true, false, beat, 2, 0xFE, &sc, rgb), "2x: pick at 2 windows");
    AutoScene b; b.update(0, true, false, beat, 4, 0xFE, &sc, rgb);
    CHECK(!b.update(win * 4 - 0.2, true, false, beat, 4, 0xFE, &sc, rgb) && b.update(win * 4 + 0.2, true, false, beat, 4, 0xFE, &sc, rgb), "4x: pick at 4 windows");
    AutoScene c; c.update(0, true, false, beat, 1, 0xFE, &sc, rgb); c.update(10, true, false, beat, 2, 0xFE, &sc, rgb);
    CHECK(!c.update(10 + win + 1, true, false, beat, 2, 0xFE, &sc, rgb), "changing length restarts the window");
  }
  { // held (Dim by hand, strobe, Auto Dim parked): never picks, and resumes with a FULL window after (no burst)
    AutoScene a; a.update(0, true, false, beat, 1, 0xFE, &sc, rgb);
    bool any = false;
    for (double t = 0; t < 500; t += 0.05) any |= a.update(t, true, true, beat, 1, 0xFE, &sc, rgb);
    CHECK(!any, "held: no picks, however long");
    CHECK(!a.update(500.0 + win - 0.2, true, false, beat, 1, 0xFE, &sc, rgb), "after a hold ends: a full window again");
    CHECK(a.update(500.0 + win + 0.2, true, false, beat, 1, 0xFE, &sc, rgb), "after a hold ends: picks one window later");
    int n = 0; for (double t = 500.0 + win + 0.3; t < 500.0 + win + 5; t += 0.05) n += a.update(t, true, false, beat, 1, 0xFE, &sc, rgb);
    CHECK(n == 0, "no burst of catch-up picks");
  }
  { // mask: only the scenes ticked; a single ticked scene is the only pick; an empty mask falls back to all
    AutoScene a; a.update(0, true, false, beat, 1, 0x80, &sc, rgb);   // only Core (8)
    int n = 0, wrong = 0; for (double t = 0; t < 400; t += 0.05) if (a.update(t, true, false, beat, 1, 0x80, &sc, rgb)) { n++; if (sc != 8) wrong++; }
    CHECK(n > 5 && wrong == 0, "mask with one scene only picks it");
    AutoScene b; b.update(0, true, false, beat, 1, 0x00, &sc, rgb);
    bool ok = true; for (double t = 0; t < 400; t += 0.05) if (b.update(t, true, false, beat, 1, 0x00, &sc, rgb)) ok &= (sc >= 2 && sc <= 8);
    CHECK(ok, "empty mask falls back to every scene");
    AutoScene c; c.update(0, true, false, beat, 1, 0x01, &sc, rgb);   // only Dim ticked: Dim is never auto-picked
    bool dimmed = false; for (double t = 0; t < 400; t += 0.05) if (c.update(t, true, false, beat, 1, 0x01, &sc, rgb)) dimmed |= (sc == 1);
    CHECK(!dimmed, "Dim is never auto-picked");
  }
  { // coverage: with all scenes ticked, all seven get picked over a long run
    AutoScene a; a.update(0, true, false, beat, 1, 0xFE, &sc, rgb);
    bool seen[9] = {false}; for (double t = 0; t < 6000; t += 0.05) if (a.update(t, true, false, beat, 1, 0xFE, &sc, rgb)) seen[sc] = true;
    bool all = true; for (int s = 2; s <= 8; s++) all &= seen[s];
    CHECK(all, "every scene gets picked eventually");
  }
  { // two power-ups with different dice play different shows
    uint8_t show[2][12]; for (int k = 0; k < 2; k++) { AutoScene a; a.rng = k ? 0x9E3779B9u : 0x51ED270Bu; int n = 0; a.update(0, true, false, beat, 1, 0xFE, &sc, rgb);
      for (double t = 0; n < 12; t += 0.05) if (a.update(t, true, false, beat, 1, 0xFE, &sc, rgb)) show[k][n++] = sc; }
    CHECK(memcmp(show[0], show[1], 12) != 0, "another seed, another order");
  }
  { // woken by music: a favourite of the Standard row only, the whole row when none is a favourite
    AutoScene a; uint32_t got = 0, all = 0; for (int i = 0; i < 3000; i++) { got |= 1u << (a.wake(1u << 4 | 1u << 25 | 1u << 1) - 1); all |= 1u << (a.wake(1u << 1) - 1); }
    CHECK(got == (1u << 4 | 1u << 25), "favourites of the row"); CHECK(all == AutoScene::STANDARD, "no favourite there: all seven");
    got = 0; for (int i = 0; i < 1000; i++) got |= 1u << (a.wake(1u << 4 | 1u << 25, 5) - 1); CHECK(got == 1u << 25, "not the scene from before the quiet"); CHECK(a.wake(1u << 4, 5) == 5, "the only favourite there is: that one again");
  }
  { // whole song and Mood: no timer at all; back to 16 bars: a full window from then
    AutoScene a; int n = 0; a.update(0, true, false, beat, AutoScene::mult_of(AutoScene::SONG), 0xFE, &sc, rgb); for (double t = 0; t < 40000; t += 1) n += a.update(t, true, false, beat, AutoScene::mult_of(AutoScene::MOOD), 0xFE, &sc, rgb);
    CHECK(n == 0, "no timer"); CHECK(!a.update(40001, true, false, beat, 1, 0xFE, &sc, rgb) && !a.update(40001 + 63 * beat, true, false, beat, 1, 0xFE, &sc, rgb) && a.update(40001 + 64.1 * beat, true, false, beat, 1, 0xFE, &sc, rgb), "a full window after that");
  }
  { // the three rows: seven scenes each, none in two, and together everything that may come up by itself
    auto bits = [](uint32_t m) { int n = 0; for (; m; m >>= 1) n += m & 1; return n; }; const uint32_t d = AutoScene::DARK, s = AutoScene::STANDARD, c = AutoScene::CRAZY;
    CHECK(bits(d) == 7 && bits(s) == 7 && bits(c) == 7 && !(d & s) && !(d & c) && !(s & c), "rows"); CHECK((d | s | c) == scenes::Config::ROTATION, "all of the rotation");
    CHECK(AutoScene::row(0, 0xFE) == (1u << 1) && AutoScene::row(0, 1u << 2) == d, "one row's favourites, or the whole row");
  }
  printf("%d checks, %d failed\n", checks, fails);
  return fails ? 1 : 0;
}
