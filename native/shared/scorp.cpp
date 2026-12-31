#include "scorp.h"
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "scene_math.h"

namespace scenes {
enum Move : uint8_t { GLIDE, BREATHE, BOTH, PULSE_SHRINK, PULSE_GROW, THIN, FLAT };
enum Colour : uint8_t { MATCH, MULTI };
enum Sym : uint8_t { TOGETHER, MIRROR, RIPPLE, RIPPLE_SOFT, RIPPLE_FB, ALTERNATE, SIDES, RANDOM };
static const struct Look { uint8_t on, line, shape; Move move; Colour colour; Sym sym; } LOOKS[32] = {      // on normally, pattern, pattern with "flat lines" off
  {0, 22, 18, FLAT,        MATCH, TOGETHER},      // 0 off
  {0, 22, 10, FLAT,        MATCH, TOGETHER},      // 1 dim
  {1, 16, 11, GLIDE,       MATCH, MIRROR},      // 2 ocean
  {0, 15,  6, GLIDE,       MATCH, ALTERNATE},      // 3 checkers
  {1, 30, 18, BREATHE,     MULTI, MIRROR},      // 4 disco
  {1, 22,  9, GLIDE,       MATCH, RIPPLE_FB},      // 5 layers
  {0, 22, 17, GLIDE,       MATCH, SIDES},      // 6 split
  {1, 16, 26, PULSE_GROW,  MATCH, TOGETHER},      // 7 heartbeat
  {0, 15,  4, BREATHE,     MATCH, TOGETHER},      // 8 core
  {1, 22,  8, BREATHE,     MULTI, TOGETHER},      // 9 strobe
  {0, 22,  8, FLAT,        MATCH, TOGETHER},      // 10 all
  {1, 16,  3, BOTH,        MATCH, SIDES},      // 11 everywhereallatonce
  {1, 31, 14, BOTH,        MULTI, RIPPLE},      // 12 rainbow
  {0, 22, 29, GLIDE,       MATCH, TOGETHER},      // 13 normie
  {1, 22,  7, GLIDE,       MATCH, MIRROR},      // 14 mirror
  {1, 15, 17, BREATHE,     MATCH, RIPPLE},      // 15 subdivide
  {1, 16, 17, GLIDE,       MATCH, RIPPLE},      // 16 shift
  {1, 31,  6, GLIDE,       MULTI, MIRROR},      // 17 aurora
  {1, 30, 12, BREATHE,     MATCH, RANDOM},      // 18 sparkle
  {1, 22,  7, THIN,        MATCH, MIRROR},      // 19 radar
  {1, 16, 29, GLIDE,       MATCH, RIPPLE_SOFT},      // 20 jellyfish
  {1, 22, 11, BOTH,        MATCH, MIRROR},      // 21 ghosts
  {1, 22,  3, GLIDE,       MATCH, MIRROR},      // 22 ripple
  {1, 30,  8, GLIDE,       MATCH, RANDOM},      // 23 stars
  {1, 15, 25, BOTH,        MULTI, MIRROR},      // 24 siren
  {1, 31, 13, BREATHE,     MULTI, RIPPLE},      // 25 lightsabers
  {1, 22, 29, PULSE_SHRINK, MULTI, TOGETHER},      // 26 fireworks
  {0, 22, 13, BREATHE,     MATCH, RIPPLE_SOFT},      // 27 chase
  {0, 22,  7, GLIDE,       MATCH, TOGETHER},      // 28 stage
  {0, 22, 14, GLIDE,       MATCH, TOGETHER},      // 29 audience
  {0, 22, 10, FLAT,        MATCH, TOGETHER},      // 30 hollywood
  {0, 22, 10, GLIDE,       MATCH, TOGETHER},      // 31 discoball
};
bool big_laser_scene(int s) { return s >= 0 && s < 32 && LOOKS[s].on; }
static const double GLIDE_S = 13.0, BREATHE_S = 6.0, SHAPES_BREATHE_S = 10.0, SPEED[4] = {1.0, 1.0, 1.5, 2.0}, BOOST = 2.0, PULSE_LIT = 0.75, SIDE_X = 0.15, VOTE_WIN = 0.45, HOLD_S = 0.6, EVERY_S = 0.2, NEAR = 0.6;
static const double HUE[6] = {0.0, 1 / 6.0, 1 / 3.0, 0.5, 2 / 3.0, 5 / 6.0};
static const uint8_t COL[7] = {22, 38, 86, 54, 118, 70, 102};      // multi, red, yellow, green, cyan, blue, magenta
static const uint8_t PROGRAM = 80, LONG_LINE = 22;
static uint8_t pat(int n) { return (n - 1) * 8 + 4; }
static uint8_t aim_dmx(double v) { v = fmax(-100.0, fmin(100.0, v)); const int t = (int)nearbyint(64 - 32 * v / 100.0); return t < 32 ? 32 : t > 96 ? 96 : t; }
static int size_raw(double pct) { return (int)nearbyint(fmax(0.0, fmin(127.0, (100.0 - pct) / 95.0 * 127.0))); }
static double tri(double f) { return fabs(1.0 - 2.0 * pymod(f, 1.0)); }

double scorp_straight(const ScorpAim &a) { return fmax(a.lo, fmin(a.hi, a.straight)); }
void scorp_set_limit(ScorpAim &a, int which, double v) {
  v = fmax(-100.0, fmin(100.0, v));
  if (which == SL_HI) a.hi = fmax(v, a.lo); else if (which == SL_LO) a.lo = fmin(v, a.hi); else a.straight = fmax(a.lo, fmin(a.hi, v));
}
void Scorps::setup(int n, const uint16_t *addr, const double *x, const double *y) {
  One old[MAX_SCORPS]; const int on = n_; for (int i = 0; i < on; i++) old[i] = s_[i];
  n_ = n < MAX_SCORPS ? n : MAX_SCORPS;
  for (int i = 0; i < n_; i++) {
    One &s = s_[i]; s = One(); for (int j = 0; j < on; j++) if (old[j].addr == addr[i]) s = old[j];
    s.addr = addr[i]; s.x = x[i]; s.y = y[i]; s.side = x[i] < -SIDE_X ? -1 : x[i] > SIDE_X ? 1 : 0;
    for (int k = 0; k < 2; k++) {      // fixed by the address, so two lasers never line up
      char key[32]; snprintf(key, sizeof key, "scorp-random|%s%d", k ? "-" : "", addr[i]);
      uint32_t r = 2166136261u; for (const char *c = key; *c; c++) { r ^= (uint8_t)*c; r *= 16777619u; } if (!r) r = 1;
      auto rnd = [&]() { r ^= r << 13; r ^= r >> 17; r ^= r << 5; return (r >> 8) / 16777216.0; };
      s.w[k][0] = 41.0 * (0.8 + (1.25 - 0.8) * rnd()); s.w[k][1] = 67.0 * (0.8 + (1.25 - 0.8) * rnd()); s.w[k][2] = 2 * M_PI * rnd(); s.w[k][3] = 2 * M_PI * rnd(); s.w[k][4] = rnd();
    }
  }
  for (int i = 0; i < n_; i++) {
    One &s = s_[i]; s.k = s.kfb = 0;
    for (int j = 0; j < n_; j++) {
      const One &o = s_[j];
      if (o.x < s.x || (o.x == s.x && (o.y > s.y || (o.y == s.y && o.addr < s.addr)))) s.k++;
      if (o.y > s.y || (o.y == s.y && (o.x < s.x || (o.x == s.x && o.addr < s.addr)))) s.kfb++;
    }
  }
}
// Every lit light votes for the nearest of six colours, by how bright and full it is and how near. No clear winner = the laser's own multi-colour.
void Scorps::vote(One &s, const ScorpIn &in, bool part) {
  double votes[6] = {0}, total = 0; int first[6], nf = 0, lit = 0, seen = 0;
  for (int i = 0; i < in.n; i++) {
    const double x = in.x[i], y = in.y[i];
    if (part && ((s.side < 0 && x >= 0.0) || (s.side > 0 && x <= 0.0) || (s.side == 0 && fabs(x) > 1.0 / 3.0))) continue;
    seen++; const Rgb c = in.look[i]; if (!(c.r | c.g | c.b)) continue;
    double h, sat, v; rgb_to_hsv(c.r / 255.0, c.g / 255.0, c.b / 255.0, h, sat, v); if (v > 0.1) lit++;
    const double w = sat * v * pow(0.5, hypot(x - s.x, y - s.y) / NEAR); if (w <= 0.01) continue;
    int best = 0; double bd = 9; for (int k = 0; k < 6; k++) { const double d = fmin(fabs(h - HUE[k]), 1.0 - fabs(h - HUE[k])); if (d < bd) { bd = d; best = k; } }
    if (votes[best] == 0) first[nf++] = best;
    votes[best] += w; total += w;
  }
  s.share = seen ? (double)lit / seen : 0.0; s.pick = -1; if (total <= 0.0) return;
  int b = first[0]; for (int k = 1; k < nf; k++) if (votes[first[k]] > votes[b]) b = first[k];
  s.pick = votes[b] >= VOTE_WIN * total ? b + 1 : 0;
}
int Scorps::colour(One &s, double now) {      // a new pick must last a moment before the laser changes
  if (s.pick < 0) return s.col;
  if (s.want != s.pick) { s.want = s.pick; s.want_t = now; }
  if (s.pick != s.col && now - s.want_t >= HOLD_S) s.col = s.pick;
  return s.col;
}
void Scorps::tick(const ScorpIn &in) {
  if (!n_) return;
  const Look &lk = LOOKS[in.scene >= 0 && in.scene < 32 ? in.scene : 0]; const bool boost = in.opening && lk.on; const int sp = in.speed < 0 ? 0 : in.speed > 3 ? 3 : in.speed;
  Move move = lk.move; bool multi = lk.colour == MULTI; if (boost) { if (move == GLIDE || move == BREATHE) move = BOTH; multi = true; }
  if (!in.linear && (move == GLIDE || move == FLAT || move == BREATHE)) move = BOTH;
  const double mul = SPEED[sp] * (boost ? BOOST : 1.0), beat_s = fmax(0.25, fmin(2.0, in.beat_s)), t = in.now;
  const bool due = t - vote_t_ >= EVERY_S; if (due) vote_t_ = t;
  const double glide_s = GLIDE_S / mul, breathe_s = (!in.linear && move == BOTH ? SHAPES_BREATHE_S : BREATHE_S) / mul; const int to = size_raw(40);
  for (int i = 0; i < n_; i++) {
    One &s = s_[i]; const double hi = s.aim.hi, lo = s.aim.lo, mid = scorp_straight(s.aim); uint8_t *c = s.ch; memset(c, 0, sizeof s.ch); c[5] = c[6] = 64;
    if (in.point == i) {               // held at the limit being set, a still line; the scene goes on around it
      if (due) vote(s, in, false);
      const uint8_t col = s.pick < 0 ? 255 : COL[colour(s, t)];
      c[1] = pat(LONG_LINE); c[2] = in.lasers ? col : 0; c[3] = col == 255 ? PROGRAM : 0; c[6] = aim_dmx(in.limit == SL_HI ? hi : in.limit == SL_LO ? lo : mid); continue;
    }
    double off = 0;
    switch (lk.sym) {
      case MIRROR: off = n_ > 1 ? (s.side < 0 ? 0.0 : s.side ? 0.5 : 0.25) : 0.0; break;
      case RIPPLE: off = s.k / (double)n_; break;
      case RIPPLE_SOFT: off = s.k / (2.0 * n_); break;
      case RIPPLE_FB: off = s.kfb / (double)n_; break;
      default: break;
    }
    const bool hand = in.touched >> i & 1; bool on = lk.on || hand;
    if (lk.sym == ALTERNATE && n_ > 1 && !hand) on = on && (pyfloordiv(in.grid_t, beat_s * 4.0) + s.k) % 2 == 0;
    if (due) vote(s, in, lk.sym == SIDES);
    if (lk.sym == SIDES && !hand && s.share <= 0.0) on = false;      // its part of the stage is dark
    double f[2];
    for (int k = 0; k < 2; k++) {
      const double base = k ? breathe_s : glide_s;
      if (lk.sym == RANDOM) {
        const double *w = s.w[k], r0 = 1.0 / (0.5 * (10.0 + 18.0) / GLIDE_S * base), r1 = 0.5 * (1.0 / (10.0 / GLIDE_S * base) - 1.0 / (18.0 / GLIDE_S * base));
        f[k] = pymod(w[4] + r0 * t - 0.5 * r1 * w[0] / (2 * M_PI) * cos(2 * M_PI * t / w[0] + w[2]) - 0.5 * r1 * w[1] / (2 * M_PI) * cos(2 * M_PI * t / w[1] + w[3]), 1.0);
      } else f[k] = t / base + off;
    }
    double up = mid; int zoom = 0;
    if (move == GLIDE || move == BOTH || move == THIN) up = lo + (hi - lo) * tri(f[0]);
    if (move == BREATHE || move == BOTH) zoom = (int)nearbyint(to * (1.0 - tri(f[1])));
    else if (move == THIN) zoom = (int)nearbyint(127 - (127 - size_raw(20)) * tri(f[1]));
    else if (move == PULSE_SHRINK) { const double ph = in.blast >= 0 ? in.blast : pymod(t / breathe_s, 1.0); zoom = (int)nearbyint(to * fmin(1.0, ph / PULSE_LIT)); on = on && ph < PULSE_LIT; }
    else if (move == PULSE_GROW) {     // Heartbeat: on the same turn as every other laser
      static const double STRIDE[4] = {8, 4, 2, 1}; const double ph = (pymod(in.grid_t / (STRIDE[sp] * beat_s), 1.0) - 0.55) / (0.95 - 0.55);
      zoom = (int)nearbyint(to * (1.0 - fmin(1.0, fmax(0.0, ph)))); on = on && 0.0 <= ph && ph < 1.0;
    }
    if (!in.glide) up = mid;
    const int col = multi ? 255 : COL[colour(s, t)];
    c[1] = pat(in.linear ? lk.line : lk.shape); c[2] = on && in.lasers ? col : 0; c[3] = multi ? PROGRAM : 0; c[4] = zoom; c[6] = aim_dmx(up);
    if (!in.linear) c[5] = aim_dmx(60.0 * (2.0 * tri(t / 17.0 + off) - 1.0));      // a shape turns slowly on the spot
  }
}
void Scorps::write(uint8_t *dmx) const { for (int i = 0; i < n_; i++) memcpy(dmx + s_[i].addr, s_[i].ch, SCORP_CHANNELS); }
}  // namespace scenes
