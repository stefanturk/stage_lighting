// mood.cpp against the real Python (mood_vectors.txt), then when the scene may change.
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "mood.h"
using namespace scenes;
static int checks = 0, fails = 0;
static void check(bool ok, const char *what) { checks++; if (!ok && fails++ < 10) printf("FAIL %s\n", what); }
static double db(double x) { return x > 1e-4 ? 20 * log10(x) : -90; }
int main(int, char **argv) {
  FILE *f = fopen(argv[1], "r"); if (!f) { printf("no %s\n", argv[1]); return 2; }
  char line[300]; Vibe v; int n = 0, bands[3] = {0, 0, 0}; double worst = 0;
  while (fgets(line, sizeof line, f)) {
    double a, b, dt, sc; int band, si, wa;
    if (sscanf(line, "new %lf %lf", &a, &b) == 2) { v = Vibe(); v.floor_db = db(a); v.hold_s = b; }
    else if (sscanf(line, "f %lf %lf %lf %d %lf %d %d", &a, &b, &dt, &band, &sc, &si, &wa) == 7) {
      const int got = v.feed(db(a), db(b), dt); n++; bands[band]++; worst = fmax(worst, fabs(v.score() - sc));
      check(got == band && v.silent() == (si != 0) && v.warm() == (wa != 0) && fabs(v.score() - sc) < 1e-4, line);
    }
  }
  fclose(f); check(n > 20000 && bands[0] > 1000 && bands[1] > 1000 && bands[2] > 1000, "the songs reach all three bands");
  printf("mood: %d readings, worst score difference %.1e\n", n, worst);

  // A quiet verse, then loud, at 120 BPM: one change to CRAZY, on a bar line, and none while it stays loud.
  MoodScene m; double t = 0; int picks = 0, last = -1; bool bar = true;
  auto play = [&](double secs, double loud, double bass, bool parked) { for (double e = t + secs; t < e; t += 0.025) { const long beat = (long)(t / 0.5); const int g = m.tick(0.025, parked, beat, 0.5, loud, bass, 45); if (g >= 0) { picks++; last = g; bar &= beat % 4 == 0; } } };
  play(20, 60, 50, false); check(picks == 0, "a flat song: no change");
  play(20, 85, 80, false); check(picks >= 1 && last == MOOD_CRAZY && bar, "louder: a crazy scene, on a bar line");
  picks = 0; play(6, 60, 50, true); check(picks == 0, "parked: nothing");
  play(3, 60, 50, false); const int after = picks; check(after <= 1, "back from parked: takes up the band without a burst");
  picks = 0; play(30, 20, 10, false); check(picks == 0, "a silent room is Auto Dim's business");
  printf("%d checks, %d failed\n", checks, fails); return fails ? 1 : 0;
}
