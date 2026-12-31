// heads.cpp against Stage Lighting's real swivel code (head_vectors.txt, made by gen_head_vectors.py): every channel of every swivel.
// The paint and the inputs are made the same way on both sides; see gen_head_vectors.py for what each line means.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "heads.h"
#include "amki.h"
#include "scorp.h"
#include "scenes.h"
#include "scene_math.h"
using namespace scenes;

static Rgb times(Rgb c, double lv) { return Rgb{(uint8_t)(int)(c.r * lv), (uint8_t)(int)(c.g * lv), (uint8_t)(int)(c.b * lv)}; }
static Rgb paint_of(int s, int i, double t, Rgb c) {
  double lv;
  if (s == 20 || s == 22 || s == 18 || s == 15) lv = fmax(0.0, sin(t * 1.3 + i * 1.1));
  else if (s == 9 || s == 3 || s == 7) lv = (int)(t * 2 + i) % 2 ? 1.0 : 0.0;
  else if (s == 0) lv = 0.0;
  else if (s == 1) lv = 0.12;
  else lv = 0.55 + 0.45 * sin(t * 0.7 + i);
  return times(c, lv);
}
static int play(int argc, char **argv, bool slow) {
  FILE *f = fopen(argc > 1 ? argv[1] : "head_vectors.txt", "r"); if (!f) { printf("no vectors\n"); return 2; }
  const bool all = argc > 2; static char line[4096]; static Heads hd; Amki am; uint8_t ab[11]; long amk = 0, amk_lit = 0, amk_bad = 0;
  if (slow) hd.measure(12, 4); else hd.measure(1 << 20, 1);          // slow = as on the chip: a few poses a tick
  HeadAim aims[MAX_HEADS]; long balls = 0, eyes = 0, turns = 0; bool free_[MAX_HEADS] = {false}; double jump = 0, wasp[MAX_HEADS], since = 0;
  int n = 0, runs = 0; uint8_t kind[MAX_HEADS]; uint16_t addr[MAX_HEADS]; bool on[MAX_HEADS]; int col[MAX_HEADS], row[MAX_HEADS];
  int rig = -1, secs = 0, sc = 0, sp = 0, las = 0, chase = 0, ev = 0, arg = 0, r, g, b, sr, sg, sb, done = 0, left = 0; double beat = .5, t = 0; bool failed_run = false;
  long chans = 0, off1 = 0, wrong = 0, bad_runs = 0, reset_bad = 0, picks = 0, bad_picks = 0; static uint8_t dmx[600]; Rgb rgb{0, 0, 0}, staged{0, 0, 0}; int j = -1;
  auto tick = [&]() {
    const Rgb live = j % 2 ? times(rgb, 0.75 + 0.25 * sin(t * .2)) : rgb; HeadIn in;
    in.now = in.grid_t = t; in.dt = 0.04; in.beat_s = beat; in.scene = sc; in.speed = sp; in.live = live; in.staged = staged; in.lasers = las; in.chase = chase; in.zone = (int)(t / 1.7) % 5;
    in.max_level = rig % 3 == 1 ? .4 : 1.0; in.max_wheel = rig % 3 == 2 ? .3 : 1.0;
    in.ball = ev == 5; in.white = sc == 31 && rig % 4 == 3; in.drifting = !(sc == 31 && rig % 4 == 2); if (hd.on_ball()) balls++;
    if (ev == 4) { in.point = arg % 7; in.edit = arg % 3 ? arg % n : -1; }
    for (int i = 0; i < n; i++) {
      RippleAt q; q.prog = pymod(t * .31 + i * .2, 1.0); q.way = (int)(t / 3.1) % 4; q.lit = pymod(t * .31 + i * .2, 1.6) < 1.0; hd.ripple(i, q);
      hd.paint(i, on[i] ? paint_of(sc, i, t, live) : Rgb{0, 0, 0});
    }
    hd.tick(in); hd.write(t, dmx);
    { AmkiIn a; a.now = a.grid_t = t; a.dt = .04; a.scene = sc; a.speed = sp; a.beat_s = beat; a.lasers = las; a.swivel_lasers = hd.lasering(); a.big_lasers = big_laser_scene(sc); am.tick(a); const Rgb c = paint_of(sc, 9, t, live); ab[7] = gamma22(c.r); ab[8] = gamma22(c.g); ab[9] = gamma22(c.b); ab[10] = 2; am.write(ab);
      if (!las && (ab[1] || ab[2] || ab[3] || ab[4])) amk_bad++; }
    t = t + 0.04; done++; left--;
    for (int i = 0; i < n; i++) if (kind[i] != HEAD_LASER && dmx[addr[i] + head_channels(kind[i]) - 1]) reset_bad++;
    // The rules themselves, whatever the comparison says: no scene goes below the eye limits or outside the turn limits.
    since += 0.04;
    for (int i = 0; i < n; i++) {
      if (ev >= 3 || sc == 28 || sc == 29 || sc == 31) { free_[i] = true; since = 0; } else if (since > 2.5) free_[i] = false;      // aimed by hand, or on its way back
      const double p = hd.pan(i), ti = hd.tilt(i); double lo, hi;
      if (!free_[i]) { if (fabs(head_guard(aims[i], p, ti) - ti) > 1e-9) eyes++;
        if (sc != 24 && sc != 25 && sc != 19 && sc != 20 && sc != 4 && left > 0 && done > 80 && head_limits(aims[i], lo, hi) && (p < lo - 1e-9 || p > hi + 1e-9)) turns++; }
      if (done > 1) jump = fmax(jump, fabs(p - wasp[i])); 
      wasp[i] = p;
    }
  };
  while (fgets(line, sizeof line, f)) {
    if (line[0] == '#') continue;
    if (!strncmp(line, "case", 4)) {
      while (left > 0) tick();
      char *p = line + 4; n = strtol(p, &p, 10);
      for (int i = 0; i < n; i++) { kind[i] = strtol(p, &p, 10); addr[i] = strtol(p, &p, 10); on[i] = strtol(p, &p, 10); col[i] = strtol(p, &p, 10); row[i] = strtol(p, &p, 10); }
      am = Amki(); hd.clear(); hd.setup(n, kind, addr, on, col, row); t = 0; j = -1; rig++; memset(dmx, 0, sizeof dmx); ev = 0; continue;
    }
    if (!strncmp(line, "aims", 4)) {
      char *p = line + 4;
      for (int i = 0; i < n; i++) { aims[i] = HeadAim(); for (int s = 0; s < SPOTS; s++) { if (strtol(p, &p, 10)) aims[i].has |= 1 << s; aims[i].pan[s] = strtod(p, &p); aims[i].tilt[s] = strtod(p, &p); } aims[i].hung = strtol(p, &p, 10); aims[i].no_ball = strtol(p, &p, 10); hd.aim(i, aims[i]); }
      continue;
    }
    if (!strncmp(line, "run", 3)) {
      while (left > 0) tick();
      if (ev == 1) hd.release();
      if (sscanf(line, "run %d %d %d %lf %d %d %d %d %d %d %d %d %d %d", &secs, &sc, &sp, &beat, &r, &g, &b, &sr, &sg, &sb, &las, &chase, &ev, &arg) != 14) return 2;
      rgb = Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b}; staged = Rgb{(uint8_t)sr, (uint8_t)sg, (uint8_t)sb}; j++; runs++; done = 0; left = (int)(secs / 0.04); failed_run = false;
      if (ev == 1) hd.hold(sc, t);
      if (ev == 2) hd.woke(t);
      for (int i = 0; i < n; i++) hd.touch(i, ev == 3 && i == arg && on[i]);
      continue;
    }
    if (slow && strncmp(line, "at ", 3)) continue;
    if (!strncmp(line, "pick", 4)) {
      while (left > 0) tick();
      int cr, cg, cb, now, slot, scene, split; if (sscanf(line, "pick %d %d %d %d %d %d %d", &cr, &cg, &cb, &now, &slot, &scene, &split) != 7) return 2;
      const Rgb c{(uint8_t)cr, (uint8_t)cg, (uint8_t)cb}; picks++;
      if (wheel_colour(c, now) != slot || wheel_split(c, split_order(scene)) != split) bad_picks++;
      continue;
    }
    char *p = line + 3; int k = strtol(p, &p, 10); while (*p == ' ') p++;
    while (done <= k) tick();
    if (slow) continue;
    for (int i = 0; i < n; i++) for (int c = 0; c < head_channels(kind[i]); c++, p += 2) {
      char h[3] = {p[0], p[1], 0}; int want = strtol(h, 0, 16), got = dmx[addr[i] + c], d = abs(want - got); chans++;
      const bool f = kind[i] == HEAD_WHEEL11;                      // with a fine channel: pan and tilt as one 16-bit number
      if (f && c < 4) { char q[5] = {p[c % 2 ? -2 : 0], p[c % 2 ? -1 : 1], p[c % 2 ? 0 : 2], p[c % 2 ? 1 : 3], 0}; const int at = addr[i] + (c & 2); d = abs((int)strtol(q, 0, 16) - (dmx[at] * 256 + dmx[at + 1])); }
      if (d == 1 && c < (f ? 4 : 2)) off1++;
      else if (d) { wrong++; if (!failed_run || all) { printf("  rig %d, scene %d (speed %d, event %d), tick %d, swivel %d (kind %d) channel %d: %d, should be %d\n", rig, sc, sp, ev, k, i, kind[i], c + 1, got, want); if (!failed_run) bad_runs++; failed_run = true; } }
    }
    for (int c = 0; c < 11; c++, p += 2) { char h[3] = {p[0], p[1], 0}; const int want = strtol(h, 0, 16); amk++; amk_lit += c > 0 && c < 5 && want; if (want != ab[c]) { if (amk_bad++ < 12) printf("  laser background: rig %d scene %d speed %d tick %d channel %d: %d, should be %d\n", rig, sc, sp, k, c + 1, ab[c], want); } }
  }
  while (left > 0) tick();
  if (slow) { printf("swivels, measured a little at a time: %ld beams below an eye limit, %ld outside a turn limit, fastest %.1f degrees a tick\n", eyes, turns, jump); return eyes || turns ? 1 : 0; }
  // Moving a light on the map must not swing a swivel, and "dark" leaves it pointing where it was.
  { const double p = hd.pan(0), ti = hd.tilt(0); uint8_t a[600], b[600]; memset(a, 0, sizeof a); memset(b, 7, sizeof b); hd.write(t, a); hd.setup(n, kind, addr, on, col, row); for (int i = 0; i < n; i++) hd.aim(i, aims[i]); hd.park(b);
    if (hd.pan(0) != p || hd.tilt(0) != ti || a[addr[0]] != b[addr[0]] || a[addr[0] + 1] != b[addr[0] + 1] || b[addr[0] + 3] || b[addr[0] + 9]) { printf("  a swivel moved when the map changed\n"); wrong++; } }
  printf("laser background: %ld channels compared, %ld wrong, lasers on in %ld\n", amk, amk_bad, amk_lit); wrong += amk_bad; if (!amk_lit) wrong++;
  printf("swivels on the ball, lit: %ld ticks\n", balls);
  printf("swivels: %d runs, %ld channels compared with the real code, %ld one step apart, %ld wrong (in %ld runs), RESET touched %ld times; %ld colour picks, %ld wrong\n", runs, chans, off1, wrong, bad_runs, reset_bad, picks, bad_picks); printf("  %ld beams below an eye limit, %ld outside a turn limit, fastest %.1f degrees a tick\n", eyes, turns, jump);
  return !balls || eyes || turns || wrong || bad_picks || !picks || reset_bad || !chans || off1 > chans / 2000 ? 1 : 0;
}
int main(int argc, char **argv) { const int a = play(argc, argv, false), b = play(argc, argv, true); return a ? a : b; }
