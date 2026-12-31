#include "autodim.h"
#include <stdio.h>
using scenes::AutoDim;
static int fails = 0, checks = 0;
#define CHECK(c) do { checks++; if (!(c)) { fails++; printf("FAIL line %d: %s\n", __LINE__, #c); } } while (0)

// feed a constant level every 25 ms from t0 to t1; returns the time the plug first showed Dim (0 if never)
static uint32_t run(AutoDim &a, uint32_t t0, uint32_t t1, uint8_t lvl, bool en, uint8_t thr, uint16_t delay) {
  uint32_t first = 0;
  for (uint32_t t = t0; t < t1; t += 25) { a.level(t, lvl); if (a.update(t, en, thr, delay) && !first) first = t; }
  return first;
}
int main() {
  { AutoDim a; uint32_t f = run(a, 0, 60000, 5, true, 30, 10);        // quiet: dims after the delay, not before
    CHECK(f >= 10000 && f < 10100); }
  { AutoDim a; uint32_t f = run(a, 0, 20000, 5, true, 30, 2);         // default 2 s delay
    CHECK(f >= 2000 && f < 2100); }
  { AutoDim a; CHECK(run(a, 0, 600000, 60, true, 30, 10) == 0); }     // loud: never dims
  { AutoDim a; CHECK(run(a, 0, 600000, 5, false, 30, 10) == 0); }     // switch off: never dims
  { AutoDim a; run(a, 0, 20000, 5, true, 30, 10); CHECK(a.dimmed());  // sound wakes after holding 0.1 s, not before
    a.level(20000, 80); CHECK(a.update(20000, true, 30, 10));         // first loud reading: still dimmed (debounce)
    a.level(20050, 80); CHECK(a.update(20050, true, 30, 10));
    a.level(20100, 80); CHECK(!a.update(20100, true, 30, 10)); CHECK(!a.dimmed()); }
  { AutoDim a; run(a, 0, 20000, 5, true, 30, 10);                     // a 50 ms blip does not wake it
    a.level(20000, 80); a.update(20000, true, 30, 10); a.level(20025, 80); a.update(20025, true, 30, 10);
    a.level(20050, 5); CHECK(a.update(20050, true, 30, 10)); }
  { AutoDim a; run(a, 0, 20000, 5, true, 30, 2); run(a, 20000, 20200, 80, true, 30, 2);   // after waking: 4 s cooldown, then the delay
    CHECK(!a.dimmed());
    uint32_t f = run(a, 20200, 60000, 5, true, 30, 2); CHECK(f >= 26100 && f < 26200); }   // woke at 20100, cooldown to 24100, then the 2 s delay
  { AutoDim a; run(a, 0, 20000, 5, true, 30, 10); CHECK(a.dimmed());  // level source disappears: never stay dimmed on a guess
    CHECK(!a.update(25000, true, 30, 10)); }
  { AutoDim a; CHECK(!a.update(50000, true, 30, 10)); }              // never had a level: not dimmed
  { AutoDim a; uint32_t f = run(a, 0, 3000, 5, true, 30, 0); CHECK(f == 0 || f <= 25); }   // delay 0: dims right away
  { AutoDim a; int flips = 0; bool prev = false;                      // level hovering around the threshold must not flicker the delay timer
    for (uint32_t t = 0; t < 120000; t += 25) { a.level(t, (t / 25) % 2 ? 29 : 31); bool d = a.update(t, true, 30, 10); if (d != prev) { flips++; prev = d; } }
    CHECK(flips == 0); }
  // Woken by music out of Off, Dim or Hollywood. go() = the time it woke, 0 = never.
  { using scenes::ParkWake; auto go = [](ParkWake &w, uint32_t t0, uint32_t t1, bool on, bool have, bool loud) { for (uint32_t t = t0; t < t1; t += 25) if (w.update(t, on, true, have, loud, 2)) return t; return (uint32_t)0; };
    { ParkWake w; w.picked(0); const uint32_t t = go(w, 0, 60000, true, true, true); CHECK(t >= 10000 && t < 10100); }      // picked while the band plays: 10 s of peace
    { ParkWake w; w.picked(0); CHECK(go(w, 0, 20000, true, true, false) == 0); CHECK(w.armed()); const uint32_t t = go(w, 20000, 30000, true, true, true); CHECK(t >= 20100 && t < 20200); }
    { ParkWake w; w.picked(0); CHECK(go(w, 0, 600000, false, true, true) == 0); CHECK(!w.armed()); }                          // Auto Dim off: never
    { ParkWake w; w.picked(0); CHECK(go(w, 0, 600000, true, false, true) == 0); }                                             // no ears: never
    { ParkWake w; CHECK(go(w, 0, 20000, false, true, true) == 0); CHECK(go(w, 20000, 60000, true, true, true) == 0);           // switched on in loud music: waits for a quiet spell
      CHECK(go(w, 60000, 61500, true, true, false) == 0); CHECK(go(w, 61500, 62000, true, true, true) == 0);                   // too short
      CHECK(go(w, 62000, 64500, true, true, false) == 0); const uint32_t t = go(w, 64500, 66000, true, true, true); CHECK(t >= 64600 && t < 64700); }
    { ParkWake w; w.picked(0); go(w, 0, 20000, true, true, false); CHECK(go(w, 20000, 20075, true, true, true) == 0); CHECK(go(w, 20075, 30000, true, true, false) == 0); }      // a short knock
    { ParkWake w; bool any = false; for (uint32_t t = 0; t < 60000; t += 25) any |= w.update(t, true, false, true, true, 2); CHECK(!any); }      // another scene plays: nothing to wake
  }
  printf("%d checks, %d failed\n", checks, fails);
  return fails ? 1 : 0;
}
