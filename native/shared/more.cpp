#include "more.h"
#include "scene_math.h"
#include <string.h>

namespace scenes {

static const double BEATS[4] = {16.0, 8.0, 4.0, 2.0};              // SPEED_BEATS
static const double TAU = 2 * M_PI;

double More::rnd() { return rnd01(rng_); }
void More::shuffle(int16_t *a, int n) { for (int i = n - 1; i > 0; i--) { int j = (int)(rnd() * (i + 1)); if (j > i) j = i; int16_t q = a[i]; a[i] = a[j]; a[j] = q; } }
bool More::own_drift(int s) { return s == RAINBOW || s == NORMIE || s == SHIFT || s == RADAR || (s >= JELLYFISH && s <= LIGHTSABERS); }
void More::start(int scene, uint32_t seed) { id_ = scene; init_ = false; rng_ = seed ? seed : 1; t_ = 0; }

template <class T> static Rgb to_rgb(T h, As<T> s, As<T> v) {            // int(c * 255) of hsv_to_rgb
  T a, b, c; hsv_to_rgb(h, s, v, a, b, c); return Rgb{(uint8_t)(int)(a * 255), (uint8_t)(int)(b * 255), (uint8_t)(int)(c * 255)};
}
static Rgb nudge(Rgb c, real ofs) {                                // _hue_shift_rgb
  if (fabs(ofs) < 0.001_r || (!c.r && !c.g && !c.b)) return c;
  real h, s, v; rgb_to_hsv(c.r / 255.0_r, c.g / 255.0_r, c.b / 255.0_r, h, s, v);
  return s <= 0 ? c : to_rgb(hue_add(h, ofs), s, v);
}
static real clamp01(real x) { return x < 0 ? 0 : (x > 1 ? 1 : x); }
static double beat_frac(double t, double b) { return pymod(t / b, 1.0); }
struct Box { int x0, y0, x1, y1, lo, hi; };                         // lo, hi: the smallest and largest x + y
static Box box(const Stage &sg) {                                  // _field_extents: every place, empty ones too. Strips push their neighbours left of 0.
  Box b = {1 << 20, 0, -(1 << 20), 0, 1 << 20, -(1 << 20)};
  for (int i = 0; i < sg.n; i++) {
    const int x = sg.x[i], y = sg.y[i];
    if (x < b.x0) b.x0 = x; if (x > b.x1) b.x1 = x; if (y > b.y1) b.y1 = y; if (x + y < b.lo) b.lo = x + y; if (x + y > b.hi) b.hi = x + y;
  }
  return b;
}
static void whole(const Stage &sg, int c, Rgb v, Rgb *out) { for (int i = sg.first[c]; i < sg.first[c] + sg.count[c]; i++) out[i] = v; }

void More::step(const SceneIn &in0, const Stage &sg, Rgb *out) {
  SceneIn in = in0; if (in.speed < 0) in.speed = 0; if (in.speed > 3) in.speed = 3;
  if (in.beat_s < 0.1) in.beat_s = 0.1;
  for (int i = 0; i < sg.n; i++) out[i] = Rgb{0, 0, 0};
  if (sg.nlive == 0) return;
  { double was = t_; t_ += in.dt; in.dt = t_ - was; }               // the same rounding as Python's now - last
  switch (id_) {
    case RAINBOW: rainbow(in, sg, out); break;
    case NORMIE: normie(in, sg, out); break;
    case MIRROR: mirror(in, sg, out); break;
    case SUBDIVIDE: subdivide(in, sg, out); break;
    case SHIFT: shift(in, sg, out); break;
    case AURORA: aurora(in, sg, out); break;
    case SPARKLE: sparkle(in, sg, out); break;
    case RADAR: radar(in, sg, out); break;
    case JELLYFISH: jellyfish(in, sg, out); break;
    case GHOSTS: ghosts(in, sg, out); break;
    case RIPPLE: ripple(in, sg, out); break;
    case STARS: stars(in, sg, out); break;
    case SIREN: siren(in, sg, out); break;
    case LIGHTSABERS: lightsabers(in, sg, out); break;
    case FIREWORKS: fireworks(in, sg, out); break;
    case CHASE: chase(in, sg, out); break;
    case STAGE: case AUDIENCE: place(in, sg, out); break;
  }
  init_ = true;
}

// ---- Rainbow (_rainbow_loop): one rainbow over the whole stage, with a bright wave roaming across ----
void More::rainbow(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double CYCLE[4] = {120, 80, 40, 20}, ROAM[4] = {48, 28, 16, 8}, SPREAD = 1.15;
  auto &q = u_.rainbow; if (!init_) q = {0, 0, 1};
  real h, s, v; rgb_to_hsv(in.r / 255.0_r, in.g / 255.0_r, in.b / 255.0_r, h, s, v);
  q.phase = pymod(q.phase + in.dt / (in.beat_s * CYCLE[in.speed]), 1.0);
  q.pos += q.dir * in.dt / (in.beat_s * ROAM[in.speed]);
  if (q.pos >= 1) { q.pos = 1; q.dir = -1; } else if (q.pos <= 0) { q.pos = 0; q.dir = 1; }
  Box b = box(sg); const real range = b.hi > b.lo ? (real)(b.hi - b.lo) : 1e-6_r, phase = (real)q.phase, pos = (real)q.pos, spread = (real)SPREAD;
  for (int i = 0; i < sg.n; i++) {
    real at = sg.multi ? (sg.x[i] + sg.y[i] - b.lo) / range : i / (real)sg.n;
    real x = sg.multi ? sg.x[i] / (real)(sg.cols > 1 ? sg.cols - 1 : 1) : i / (real)(sg.n > 1 ? sg.n - 1 : 1);
    real wb = fmax(0.0_r, cos(PI_R * fmin(fabs(x - pos), 0.5_r) * 2)), val = 0.30_r + 0.70_r * wb, a, g, c;
    hsv_to_rgb(hue_add(h, pymod(phase + at * spread, 1)), 1, 1, a, g, c);
    out[i] = Rgb{(uint8_t)(int)(a * 255 * val), (uint8_t)(int)(g * 255 * val), (uint8_t)(int)(c * 255 * val)};
  }
}

// ---- Normie (_normie_loop): every row the colour, each a little further round the wheel, half way to white ----
void More::normie(const SceneIn &in, const Stage &sg, Rgb *out) {
  if (!init_) u_.walk.ph = 0;
  u_.walk.ph += in.dt / (in.beat_s * BEATS[in.speed] * 4.0);
  real h, s; hold_hue(in.r, in.g, in.b, t_, in.drift, 128.0, h, s);
  const double step = 1.0 / 18.0 * (1.0 + in.drift); Rgb row[4]; bool done[4] = {false, false, false, false}; const int w[3] = {in.white.r, in.white.g, in.white.b};
  int wm = w[0]; if (w[1] > wm) wm = w[1]; if (w[2] > wm) wm = w[2]; if (wm < 1) wm = 1;
  real rh[4], rp[4]; for (int b = 0; b < 4; b++) { rh[b] = (real)pymod((double)h + (u_.walk.ph - b) * step, 1.0); rp[b] = turns(u_.walk.ph - b); }
  for (int k = 0; k < sg.nlive; k++) {
    int i = sg.live_ix[k], bd = sg.band[i]; const bool rope = sg.pieces(i) > 1;
    if (rope) {
      const real back = sg.u[i] * 0.5_r, swell = 0.5_r - 0.5_r * cos(TAU_R * (rp[bd] - back)); const Rgb c = hue_rgb(hue_add(rh[bd], -back * (real)step), s, 0.75_r + 0.25_r * swell);
      const real kk = (c.r > c.g ? (c.r > c.b ? c.r : c.b) : (c.g > c.b ? c.g : c.b)) / (real)wm; auto mix = [&](int a, int ww) { return (uint8_t)(int)nearbyint(a + (ww * kk - a) * 0.5_r); };
      out[i] = Rgb{mix(c.r, w[0]), mix(c.g, w[1]), mix(c.b, w[2])}; continue;
    }
    if (done[bd]) { out[i] = row[bd]; continue; }     // a whole row is one colour, but it runs outward along a strip
    double local = u_.walk.ph - bd, swell = 0.5 - 0.5 * cos(TAU * local);
    Rgb c = hue_rgb(hue_add((double)h, local * step), (double)s, 0.75 + 0.25 * swell);
    int m = c.r > c.g ? c.r : c.g; if (c.b > m) m = c.b; double kk = m / (double)wm;
    auto mix = [&](int a, int ww) { return (uint8_t)(int)nearbyint(a + (ww * kk - a) * 0.5); };
    out[i] = Rgb{mix(c.r, w[0]), mix(c.g, w[1]), mix(c.b, w[2])}; row[bd] = out[i]; done[bd] = true;
  }
}

// ---- Mirror (_mirror_loop): rings travel out from the middle of the stage ----
void More::mirror(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double CYCLE[4] = {25, 16, 10, 6}, VAL = 0.35;
  if (!init_) u_.walk.ph = 0;
  const real t = (real)(u_.walk.ph = pymod(u_.walk.ph + in.dt / (in.beat_s * CYCLE[in.speed]), 1.0)), dim = (real)VAL;
  Box b = box(sg); real cx = (b.x0 + b.x1) / 2.0_r, cy = b.y1 / 2.0_r, far = 0;
  for (int i = 0; i < sg.n; i++) far = fmax(far, hypot(sg.y[i] - cy, sg.x[i] - cx));
  real h, s, v; rgb_to_hsv(in.r / 255.0_r, in.g / 255.0_r, in.b / 255.0_r, h, s, v);
  const real span = (real)(0.02 + in.drift * 0.48), ha = hue_add(h, t * 0.045_r);
  for (int k = 0; k < sg.nlive; k++) {
    int i = sg.live_ix[k]; real d = far > 0 ? hypot(sg.y[i] - cy, sg.x[i] - cx) / far : 0;
    real ring = 0.5_r + 0.5_r * cos(TAU_R * (t - d * 1.4_r));
    out[i] = to_rgb(hue_add(ha, span * (ring - 0.5_r)), s, fmax(0.05_r, fmin(1.0_r, v * (1.0_r - dim * 0.5_r + dim * ring))));
  }
}

// ---- Subdivide (_subdivide_loop, SubdivideRuns): uneven bright and dim runs slide along the diagonal ----
void More::sub_add() {
  static const int8_t SIZES[15] = {3, 3, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 6, 7, 8};
  auto &q = u_.sub; const int cap = (int)sizeof q.len;
  if (q.n == cap) sub_drop(1);                                     // more than a full stage of the shortest strips needs: the oldest goes
  int j = (int)(rnd() * 15); if (j > 14) j = 14;
  q.len[q.n++] = (uint8_t)SIZES[j]; q.end += SIZES[j];
}
void More::sub_drop(int k) {
  auto &q = u_.sub; if (k <= 0) return;
  for (int i = 0; i < k; i++) q.start += q.len[i];
  memmove(q.len, q.len + k, (size_t)(q.n - k)); q.n -= k; if (k % 2) q.bright = !q.bright;
  q.at -= k; if (q.at < 0) { q.at = 0; q.at_start = q.start; }
}
bool More::sub_run(long d, int &dist) {
  auto &q = u_.sub;
  while (d >= q.end) sub_add();
  while (q.at > 0 && q.at_start > d) q.at_start -= q.len[--q.at];
  while (q.at_start + q.len[q.at] <= d) q.at_start += q.len[q.at++];
  long a = d - q.at_start + 1, b = q.at_start + q.len[q.at] - d; if (b < a) a = b;
  dist = a < 1 ? 1 : (int)a; return q.bright == (q.at % 2 == 0);
}
void More::subdivide(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double STEP[4] = {8, 6.4, 4.8, 3.2}; static const int NTH[4] = {12, 8, 6, 4};
  auto &q = u_.sub; const Box bx = box(sg); const int zero = bx.x0;  // the diagonal counts from the leftmost place
  if (!init_) {
    double lo = 1 << 20; for (int k = 0; k < sg.nlive; k++) { int i = sg.live_ix[k]; lo = fmin(lo, (sg.x[i] - zero + sg.y[i]) / sg.scale(i)); }
    q.n = q.at = 0; q.pos = 0; q.start = q.end = q.at_start = (long)floor(lo) - 1; q.bright = true; sub_add();
  }
  int longest = 0; for (int w = 0; w < sg.rows; w++) { int a, b; sg.row_span(w, a, b); if (b - a > longest) longest = b - a; }
  int tier = 1; for (int c = longest; c >= 16; c /= 2) tier *= 2;   // _speed_tier: 1 below 16 places, 2 from 16, 4 from 32
  q.pos += fmin(0.25, in.dt) / fmax(0.03, in.beat_s * STEP[in.speed] / tier);
  real h, s, v; rgb_to_hsv(in.r / 255.0_r, in.g / 255.0_r, in.b / 255.0_r, h, s, v);
  const double hd = fmin(1.0, 2.0 * in.drift);
  const real edge_ofs = (real)(0.05 + hd * 0.40), dim_ofs = (real)(hd * 0.5 * (0.75 + 0.25 * sin(t_ * 0.15))), drift = (real)in.drift, part = (real)(q.pos - floor(q.pos));
  const long step = (long)q.pos; long low = 1L << 30;
  struct V3 { real c[3]; } pal[4][2][2];                            // by row, by this step or the next, dim or bright: all the colours a frame needs
  for (int w = 0; w < sg.rows; w++) {
    const real mid = (sg.rows - 1) / 2.0_r, wt = sg.rows > 1 ? fmin(1.0_r, fabs(w - mid) / mid) : 0;
    for (int z = 0; z < 2; z++) for (int br = 0; br < 2; br++) {
      real hh, vv;
      if (br) { hh = wt > 0.5_r && (step + z) % NTH[in.speed] == 0 ? hue_add(h, edge_ofs) : h; vv = v; }
      else { hh = hue_add(h, dim_ofs); vv = v * fmax((0.55_r + (0.12_r - 0.55_r) * wt) * drift, 0.12_r); }
      V3 &o = pal[w][z][br]; hsv_to_rgb(hh, s, vv, o.c[0], o.c[1], o.c[2]);
    }
  }
  auto blend = [&](long d, int w, int z) {
    int dist; if (d < low) low = d;
    const bool br = sub_run(d, dist); V3 a = pal[w][z][br];
    if (dist <= 2) { const V3 &b = pal[w][z][!br]; real e = 0.5_r * (1.0_r - (dist - 1) / 2.0_r); for (int j = 0; j < 3; j++) a.c[j] += (b.c[j] - a.c[j]) * e; }
    return a;
  };
  for (int k = 0; k < sg.nlive; k++) {
    int i = sg.live_ix[k]; const int w = sg.y[i], at = sg.x[i] - zero + w;
    long d = at + step; real mix = part;                            // pos grows all night: whole steps stay whole numbers
    if (sg.pieces(i) > 1) { const real p = at / (real)sg.scale(i) + part, fl = floor(p); d = step + (long)fl; mix = p - fl; }      // runs keep their size in metres on a strip with few pieces
    V3 a = blend(d, w, 0), b = blend(d + 1, w, 1);
    auto ch = [&](int j) { return (uint8_t)(int)((a.c[j] + (b.c[j] - a.c[j]) * mix) * 255); };
    out[i] = Rgb{ch(0), ch(1), ch(2)};
  }
  int drop = 0; long at = q.start; while (drop + 1 < q.n && at + q.len[drop] <= low - 1) at += q.len[drop++];      // runs every light has passed
  sub_drop(drop);
}

// ---- Shift (_shift_loop): rows (or lights, with one row) take turns: colour, opposite, nearly dark ----
void More::shift(const SceneIn &in, const Stage &sg, Rgb *out) {
  double step = fmax(0.1, in.beat_s * BEATS[in.speed] / 2.0), ph = pyfloordiv(t_, step) + beat_frac(t_, step); double h, s;
  hold_hue(in.r, in.g, in.b, t_, in.drift, 32.0, h, s);
  const Rgb full[2] = {hue_rgb(h, s, 1), hue_rgb(hue_add(h, 0.5), s, 1)}; long turn = 0;
  const long k0 = (long)floor(ph); const real part = (real)(ph - k0), e0 = smooth01((part - 0.4_r) / 0.6_r);
  for (int k = 0; k < sg.nlive; k++) {
    int i = sg.live_ix[k]; long kk = k0; real e = e0;
    if (sg.pieces(i) > 1) { const real q = part - sg.u[i] * 1.4_r, fl = floor(q); kk = k0 + (long)fl; e = smooth01((q - fl - 0.4_r) / 0.6_r); }      // the change runs outward along a strip
    if (sg.nbands < 2 && k && sg.cell[i] != sg.cell[sg.live_ix[k - 1]]) turn++;
    long pl = sg.nbands > 1 ? sg.nbands - 1 - sg.band[i] : turn;
    int a = (int)(((pl - kk) % 3 + 3) % 3), b = (int)(((pl - kk - 1) % 3 + 3) % 3);   // 2 = dark
    real la = a == 2 ? 0.06_r : 1.0_r, lb = b == 2 ? 0.06_r : 1.0_r;
    out[i] = crossfade_rgb(full[a == 1], full[b == 1], e, la + (lb - la) * e);
  }
}

// ---- Aurora (_aurora_loop): each light glides between hues of one slow field, with dark patches at low drift ----
void More::aurora(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double SP[4] = {50, 32, 20, 12}, VAL = 0.12;
  auto &q = u_.aurora;
  int lo = 1 << 20, hi = -(1 << 20); for (int k = 0; k < sg.nlive; k++) { int x = sg.x[sg.live_ix[k]]; if (x < lo) lo = x; if (x > hi) hi = x; }
  const real xspan = hi > lo ? (real)(hi - lo) : 1e-6_r;
  auto xn = [&](int i) { return (sg.x[i] - lo) / xspan; };
  auto pick = [&](int i, double k) {
    double span = 0.02 + in.drift * 0.70, f = sin(TAU * ((double)xn(i) * 0.75 + t_ * 0.03 * k)), j = fmin(0.03, 0.15 * span);     // now and then only
    return (real)(f * 0.5 * span + uni(-j, j));
  };
  if (!init_) {
    for (int k = 0; k < sg.nlive; k++) {
      int i = sg.live_ix[k]; q.from[i] = q.to[i] = pick(i, 1.0); q.g0[i] = t_; q.gd[i] = 1; q.next[i] = t_ + uni(2.0, 4.5);
      q.vp[i] = (real)uni(0, TAU); q.vr[i] = (real)uni(0.12, 0.22);
    }
    q.dark = rnd();
  }
  const double tk = SP[1] / SP[in.speed]; q.dark = pymod(q.dark + fmin(0.25, in.dt) * 0.02 * tk, 1.0);
  real h, s, v; rgb_to_hsv(in.r / 255.0_r, in.g / 255.0_r, in.b / 255.0_r, h, s, v);
  const real dk = (real)fmax(0.0, 1.0 - in.drift / 0.5), dark = (real)q.dark, dim = (real)VAL; const double tw = t_ * tk;
  for (int k = 0; k < sg.nlive; k++) {
    int i = sg.live_ix[k];
    if (t_ >= q.next[i]) { q.from[i] = q.to[i]; q.to[i] = pick(i, tk); q.g0[i] = t_; const double gd = uni(0.75, 1.5) / tk; q.gd[i] = (real)gd; q.next[i] = t_ + gd + uni(2.0, 4.5) / tk; }
    real e = fmin(1.0_r, (real)(t_ - q.g0[i]) / q.gd[i]); e = e * e * (3 - 2 * e);
    real hh = hue_add(h, q.from[i] + (q.to[i] - q.from[i]) * e), wob = sin(turns(tw * (double)q.vr[i]) * TAU_R + q.vp[i]);
    real vv = fmax(0.05_r, fmin(1.0_r, v * (1.0_r - dim * 0.5_r + dim * 0.5_r * wob)));
    if (dk > 0) { real f = sin(TAU_R * (xn(i) * 2.3_r + dark)), d = clamp01((-0.3_r - f) / 0.5_r); vv *= 1.0_r - dk * 0.88_r * (d * d * (3 - 2 * d)); }
    out[i] = to_rgb(hh, s, vv);
  }
}

// ---- Sparkle (_sparkle_loop): about a third of the lights twinkle, each in its own shade, over a dim floor. A strip twinkles by itself, over true dark ----
int More::sparkle_draw(int p) { auto &q = u_.sparkle; auto &P = q.pool[p]; if (P.pos >= P.n) { shuffle(q.order + P.a, P.n); P.pos = 0; } return q.order[P.a + P.pos++]; }
void More::sparkle(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double ON[4] = {6, 4, 2.4, 1.2}, FLOOR[4] = {0.30, 0.20, 0.10, 0.05};
  auto &q = u_.sparkle;
  if (!init_) {
    for (int k = 0; k < sg.nlive; k++) { int i = sg.live_ix[k]; q.hue[i] = (real)uni(-1, 1); q.lit[i] = false; }
    q.npools = 0; int at = 0;
    auto add = [&](int cell, double part) {                        // cell -1: every single light
      auto &P = q.pool[q.npools]; P.a = (int16_t)at; P.n = P.pos = P.nlit = 0; P.cell = cell;
      for (int k = 0; k < sg.nlive; k++) { int i = sg.live_ix[k]; if (cell < 0 ? sg.pieces(i) == 1 : sg.cell[i] == cell) { q.order[at++] = (int16_t)i; P.n++; } }
      if (!P.n) return;
      const int want = (int)nearbyint(P.n * part); P.target = (int16_t)(want < 1 ? 1 : want); shuffle(q.order + P.a, P.n); q.npools++;
    };
    add(-1, 0.30);
    for (int c = 0; c < sg.cells; c++) if (sg.on[c] && sg.strip(c)) {
      const int K = sg.count[c], mid = K / 2, reach = (int)(K / 42.0 + 1e-9); double glow = 1;      // a long strip's sparkles spread onto their neighbours, so it gets fewer
      for (int d = 1; d <= reach; d++) glow += ((mid - d >= 0) + (mid + d < K)) * pow(0.35, d / (K / 42.0));
      add(c, 0.15 * (1.0 + 2.0 * 0.35) / glow);
    }
    for (int p = 0; p < q.npools; p++) {
      auto &P = q.pool[p];
      for (int tries = 0; P.nlit < P.target && tries < P.n; tries++) {
        int i = sparkle_draw(p); if (!q.lit[i]) P.nlit++;
        q.lit[i] = true; q.hue[i] = (real)uni(-1, 1); q.off[i] = t_ + uni(0, 1); q.on[i] = t_ - 1.0;   // already lit: it only fades out
      }
    }
  }
  const real var = (real)(0.03 + in.drift * 0.27); const double span = in.beat_s * ON[in.speed], bg = FLOOR[in.speed];
  int m = in.r > in.g ? in.r : in.g; if (in.b > m) m = in.b; if (m < 1) m = 1;
  auto top = [&](int c) { int x = (int)(c * (255.0 / m)); return (uint8_t)(x < 1 ? 1 : x); };
  const Rgb hi = {top(in.r), top(in.g), top(in.b)}, fl = {(uint8_t)(int)(in.r * bg), (uint8_t)(int)(in.g * bg), (uint8_t)(int)(in.b * bg)};
  auto env = [&](int i) {
    real sp = (real)(q.off[i] - q.on[i]), x = sp > 0 ? (real)(t_ - q.on[i]) / sp : 0.5_r, e = 1;
    if (x < 0.3_r) e = fmax(0.0_r, x / 0.3_r); else if (x > 0.6_r) e = fmax(0.0_r, (1.0_r - x) / 0.4_r);
    return e < 1 ? e * e * (3 - 2 * e) : 1.0_r;
  };
  auto part = [](Rgb c, real e) { return Rgb{(uint8_t)(int)(c.r * e), (uint8_t)(int)(c.g * e), (uint8_t)(int)(c.b * e)}; };
  for (int p = 0; p < q.npools; p++) {
    auto &P = q.pool[p]; const int16_t *who = q.order + P.a;
    for (int k = 0; k < P.n; k++) { int i = who[k]; if (q.lit[i] && q.off[i] <= t_) { q.lit[i] = false; P.nlit--; } }
    for (int tries = 0; P.nlit < P.target && tries < P.n; tries++) {
      int i = sparkle_draw(p); if (q.lit[i]) continue;
      q.lit[i] = true; P.nlit++; q.hue[i] = (real)uni(-1, 1); q.off[i] = t_ + uni(0.7, 1.3) * span; q.on[i] = t_;
    }
    if (P.cell < 0) {
      for (int k = 0; k < P.n; k++) {
        int i = who[k]; if (!q.lit[i]) { out[i] = fl; continue; }
        Rgb c = nudge(hi, q.hue[i] * var); const real e = env(i);
        if (e < 1) { auto mix = [&](int a, int b) { return (uint8_t)(int)(a + (b - a) * e); }; c = Rgb{mix(fl.r, c.r), mix(fl.g, c.g), mix(fl.b, c.b)}; }
        out[i] = c;
      }
      continue;
    }
    const int a = sg.first[P.cell], K = P.n, reach = (int)(K / 42.0 + 1e-9); real fall[4] = {1, 0, 0, 0};
    for (int d = 1; d <= reach && d < 4; d++) fall[d] = pow(0.35_r, d / (K / 42.0_r));
    for (int i = a; i < a + K; i++) {
      if (q.lit[i]) {
        Rgb c = nudge(hi, q.hue[i] * var); const real e = env(i); int mx = c.r > c.g ? c.r : c.g; if (c.b > mx) mx = c.b;
        out[i] = e < 1 ? part(c, e) : (mx < 255 ? Rgb{(uint8_t)(int)(c.r * (255.0 / mx)), (uint8_t)(int)(c.g * (255.0 / mx)), (uint8_t)(int)(c.b * (255.0 / mx))} : c);
        continue;
      }
      real w = 0; int from = -1;
      for (int j = i - reach; j <= i + reach; j++) if (j >= a && j < a + K && q.lit[j]) { const real e = env(j) * fall[j < i ? i - j : j - i]; if (from < 0 || e > w) { w = e; from = j; } }
      if (from >= 0) out[i] = part(nudge(hi, q.hue[from] * var), w);
    }
  }
}

// ---- Radar (_radar_loop): a bright wedge sweeps round (one row: across), each pass leaves the next hue behind ----
void More::radar(const SceneIn &in, const Stage &sg, Rgb *out) {
  if (!init_) u_.walk.ph = 0;
  const double rv = u_.walk.ph += in.dt / (in.beat_s * BEATS[in.speed] * 2.0), laps = floor(rv); real h, s;
  hold_hue(in.r, in.g, in.b, t_, in.drift, 64.0, h, s);
  const real kick = (real)(0.4 * exp(-3.0 * beat_frac(t_, in.beat_s))), lap = (real)(rv - laps), h0 = (real)pymod((double)h + laps * 0.22, 1.0);   // whole laps go into the hue here
  for (int k = 0; k < sg.nlive; k++) {
    int i = sg.live_ix[k];
    real ang = sg.nbands > 1 ? pymod(atan2(sg.band[i] / (real)(sg.nbands - 1) - 0.5_r, sg.ux[i] - 0.5_r) / TAU_R, 1) : sg.ux[i] * 0.9_r;
    real since = lap - ang - (sg.pieces(i) > 1 ? sg.u[i] * 0.08_r : 0.0_r), turn = floor(since), fr = since - turn;
    real w = fr < 0.025_r ? smooth01(fr / 0.025_r) : (fr < 0.525_r ? 0.5_r + 0.5_r * cos(PI_R * (fr - 0.025_r) / 0.5_r) : 0.0_r);
    out[i] = hue_rgb(hue_add(h0, turn * 0.22_r), s * (1.0_r - 0.4_r * w), fmax(0.3_r + kick * exp(-fr / 0.3_r), w));
  }
}

// ---- Jellyfish (_jellyfish_loop): slow comets with a tail that pales and dies, true dark in between ----
void More::jellyfish(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double PASS[4] = {48, 24, 12, 6};
  if (!init_) u_.walk.ph = 0;
  const double ph = u_.walk.ph += in.dt / (in.beat_s * PASS[in.speed]); const real rv = turns(ph), pale = turns(ph * 0.12), sway = turns(ph * 0.5); real h, s;
  hold_hue(in.r, in.g, in.b, t_, in.drift, 96.0, h, s);
  const real fade = (real)smooth01(t_ / (8.0 * in.beat_s)); 
  for (int k = 0; k < sg.nunits; k++) {
    const int c0 = sg.unit[k], i0 = sg.first[c0]; const bool rope = sg.strip(c0); real place = pymod(k * 0.618034_r, 1), wv = fmax(0.0_r, (0.5_r + 0.5_r * sin(TAU_R * (pale + place * 3.0_r)) - 0.25_r) / 0.75_r);
    for (int i = i0; i < i0 + sg.count[c0]; i++) {
    const real rowq = sg.nbands > 1 ? sg.band[i] / (real)(sg.nbands - 1) : 0.0_r;
    // a comet runs the whole length of a strip, and the other way across lights on Wi-Fi
    const real lag = rope ? (1.0_r - sg.u[i]) * 0.8_r : (sg.air[c0] ? 0.35_r * (1.0_r - sg.ux[i]) + 0.2_r * (1.0_r - rowq) : 0.35_r * sg.ux[i] + 0.2_r * rowq), f = pymod(rv + place - lag, 1);
    if (f >= 0.8_r) continue;
    real c = f / 0.8_r, lv = smooth01(f / 0.12_r) * pow(1.0_r - c, 0.75_r) * fade; if (lv < 0.05_r) continue;
    out[i] = hue_rgb(hue_add(h, 0.04_r * sin(TAU_R * (sway - lag))), s * (1.0_r - wv * smooth01(c * 1.4_r)), lv);
    }
  }
}

static real band_pos(const Stage &sg, int i, real alone) { return sg.nbands > 1 ? sg.band[i] / (real)(sg.nbands - 1) : alone; }   // 0 = back row, 1 = front

// ---- Ghosts (_ghosts_loop): two waves cross, light gathers where their crests meet ----
void More::ghosts(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double V[4] = {0.02, 0.04, 0.08, 0.16};
  auto &q = u_.ghosts; if (!init_) q.p1 = q.p2 = 0;
  q.p1 += in.dt / in.beat_s * V[in.speed]; q.p2 += in.dt / in.beat_s * V[in.speed] * 0.8;
  const real p1 = turns(q.p1), p2 = turns(q.p2);
  real h, s; hold_hue(in.r, in.g, in.b, t_, in.drift, 64.0, h, s);
  for (int k = 0; k < sg.nlive; k++) {
    int i = sg.live_ix[k]; const bool rope = sg.pieces(i) > 1; const real p = sg.ux[i] + 0.35_r * band_pos(sg, i, 0) + (rope ? 1.2_r * sg.u[i] : 0.0_r), m = rope ? 4 : 1;      // four times as fast along a strip, and sharper
    real a = 0.5_r + 0.5_r * cos(TAU_R * (1.5_r * p - p1 * m)), c = 0.5_r + 0.5_r * cos(TAU_R * (1.8_r * p + p2 * m)), both = a * c; if (rope) both *= both;
    out[i] = hue_rgb(hue_add(h, 0.06_r * (a - c)), s, 0.15_r + 0.85_r * both);
  }
}

// ---- Ripple (_ripple_loop, as its DMX lights play it): ripples cross left-right four times, then front-back; each light finishes its own ----
static const int NO_RIPPLE = -1000000;
void More::ripple(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double CROSS[4] = {80, 40, 20, 10}, OVER[4] = {5, 2.5, 1.25, 0.75}, LAUNCH[4] = {0.55 / 12.0, 0.55 / 9.0, 0.55 / 6.0, 0.55 / 4.5};
  static const double LAMBDA = 0.6, DECAY = 0.6, ATTACK = 0.06, HOLD = 1.6, LIFE = (0.12 + 3.2 * DECAY) * 1.6, DONE = 3.5 * DECAY * HOLD, SWEEP_BEATS = 12.0;
  auto &q = u_.ripple; if (!init_) for (int i = 0; i < STAGE_CELLS; i++) { q.lock[i] = NO_RIPPLE; q.lit[i] = false; }
  const double cross = CROSS[in.speed], over = OVER[in.speed]; int live = (int)ceil(1.0 / LAUNCH[in.speed]); if (live > 16) live = 16;
  const double period = (over + LIFE * cross) * LAUNCH[in.speed], beats = pyfloordiv(t_, in.beat_s) + beat_frac(t_, in.beat_s);
  static const real LAM = (real)LAMBDA, DEC = (real)DECAY, ATT = (real)ATTACK, HLD = (real)HOLD, DONE_R = (real)DONE;
  const int now = (int)floor(beats / period); real ago[17], shade[17]; const real crossr = (real)cross, overr = (real)over;
  for (int r = now - live + 1; r <= now; r++) { ago[now - r] = (real)(beats - r * period); shade[now - r] = turns(0.381966 * r); }
  real h, s; hold_hue(in.r, in.g, in.b, t_, in.drift, 48.0, h, s);
  static const real OLD = (real)(1e-9 - DECAY * log(0.02));
  for (int c = 0; c < sg.cells; c++) {
    if (!sg.on[c]) continue;
    const int i = sg.first[c]; real x = sg.ux[i], y = band_pos(sg, i, 0), lv = 0, g = 0; int at_way = 0;
    if (sg.air[c] || sg.strip(c)) {                                // on Wi-Fi: whichever ripple is brightest here. Along a strip it runs outward.
      real arr[17];
      for (int r = now; r > now - live; r--) {
        const int odd = ((r % 2) + 2) % 2, run = (((int)floor(r / 4.0)) % 2 + 2) % 2, way = sg.nbands > 1 ? run * 2 + odd : odd;
        arr[now - r] = (ago[now - r] - (way == 0 ? x : (way == 1 ? 1.0_r - x : (way == 2 ? 1.0_r - y : y))) * overr) / crossr;
      }
      for (int j = i; j < i + sg.count[c]; j++) {
        const real off = sg.strip(c) ? 0.12_r * sg.u[j] : 0.0_r; real best = 0, old = OLD, at = 0; int win = -1;
        for (int z = 0; z < live; z++) {
          const real sh = arr[z] - off; if (sh < -ATT || sh > old) continue;
          real b;
          if (sh < 0) b = smooth01(1.0_r + sh / ATT);
          else { const real dim = 0.3_r * fmax(0.0_r, 1.0_r - sh / (2.5_r * LAM)); b = (dim + (1.0_r - dim) * (0.5_r + 0.5_r * cos(TAU_R * sh / LAM))) * exp(-sh / DEC); }
          if (b > best) { best = b; win = z; at = sh; if (best > 0.02_r) old = 1e-9_r - DEC * log(best); }
        }
        if (win >= 0 && best > 0.02_r) out[j] = hue_rgb(hue_add(h, shade[win] + 0.04_r * fmax(0.0_r, at)), s, best);
      }
      continue;
    }
    auto eval = [&](int r) {                                       // false before it arrives here
      int odd = ((r % 2) + 2) % 2, run = (((int)floor(r / 4.0)) % 2 + 2) % 2, way = sg.nbands > 1 ? run * 2 + odd : odd;
      at_way = way;
      real base = way == 0 ? x : (way == 1 ? 1.0_r - x : (way == 2 ? 1.0_r - y : y));
      g = (ago[now - r] - base * overr) / crossr;
      if (g < -ATT) return false;
      if (g < 0) { lv = smooth01(1.0_r + g / ATT); return true; }
      real sh = g / HLD, ring = 0.5_r + 0.5_r * cos(TAU_R * sh / LAM), dim = 0.3_r * fmax(0.0_r, 1.0_r - sh / (2.5_r * LAM));
      lv = (dim + (1.0_r - dim) * ring) * exp(-sh / DEC); return true;
    };
    int r = q.lock[c];
    if (!(r > now - live && r <= now && r != NO_RIPPLE && eval(r) && g <= DONE_R)) {
      r = NO_RIPPLE;
      for (int z = now - live + 1; z <= now; z++) if (eval(z) && g <= DONE_R) { r = z; break; }
    }
    q.lock[c] = r; q.lit[c] = r != NO_RIPPLE && lv > 0.02_r;
    if (r != NO_RIPPLE) { real p = (g + ATT) * crossr / (real)SWEEP_BEATS; q.prog[c] = (float)(p < 0 ? 0 : (p > 1 ? 1 : p)); q.way[c] = (int8_t)at_way; }
    if (r != NO_RIPPLE && lv > 0.02_r) out[i] = hue_rgb(hue_add(h, shade[now - r] + 0.04_r * fmax(0.0_r, g)), s, lv);
  }
}

// ---- Stars (_stars_loop): three quarters of the lights each breathe up and down at their own time ----
void More::stars(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double BEATS_[4] = {12, 8, 4, 2};
  auto &q = u_.stars; int u[STAGE_CELLS], n = 0, lit = 0;                // a strip of 4 pieces or more has its own show
  for (int k = 0; k < sg.nunits; k++) if (sg.count[sg.unit[k]] < 4) u[n++] = sg.unit[k];
  if (!init_) { q.rope = 0; for (int i = 0; i < n; i++) q.on[i] = false; }
  for (int i = 0; i < n; i++) lit += q.on[i];
  const double dur = fmax(0.4, in.beat_s * BEATS_[in.speed]); int want = (int)nearbyint(n * 0.75); if (want < 1) want = n ? 1 : 0;
  int idle[STAGE_CELLS], ni = 0; for (int i = 0; i < n; i++) if (!q.on[i]) idle[ni++] = i;
  const bool first = lit == 0;                                     // the opening sky starts mid-twinkle
  while (lit < want && ni) {
    int j = below(ni), k = idle[j]; for (int a = j; a < ni - 1; a++) idle[a] = idle[a + 1]; ni--;
    double d = dur * uni(0.7, 1.4); q.t0[k] = t_ - (first ? uni(0, d) : 0.0); q.dur[k] = (real)d; q.ofs[k] = (real)uni(-1, 1); q.on[k] = true; lit++;
  }
  real h, s; hold_hue(in.r, in.g, in.b, t_, in.drift, 30.0, h, s); const real spread = (real)(0.04 + 0.25 * in.drift);
  for (int k = 0; k < n; k++) {
    if (!q.on[k]) continue;
    real f = (real)(t_ - q.t0[k]) / q.dur[k]; if (f >= 1) { q.on[k] = false; continue; }
    whole(sg, u[k], hue_rgb(hue_add(h, q.ofs[k] * spread), s, 0.6_r * sin(PI_R * f)), out);
  }
  q.rope += in.dt / fmax(1.2, in.beat_s * BEATS_[in.speed] * 1.5);
  if (sg.nstrips) stars_ropes(sg, h, s, out);
}
// Two sparks meet and burst, all strips alike: in the middle, off it, passing through each other, or in pairs (_stars_strips)
void More::stars_ropes(const Stage &sg, real h, real s, Rgb *out) {
  static const real FLIGHT = 0.45_r, BURST = 0.45_r, TAIL = 0.12_r, SHELL = 0.06_r, TURN = 0.3_r, EPS = 1e-6_r;
  const double ph = u_.stars.rope; const long k = (long)ph; const real u = (real)(ph - k);
  uint32_t seed = (uint32_t)k * 2654435761u ^ 0x5BD1E995u; if (!seed) seed = 1;                        // the round's number picks the play
  int play = (int)(rnd01(seed) * 4); real m = 0.5_r;                                                   // middle, off, through, pairs
  if (play == 1) { const double a = 0.25 + (0.4 - 0.25) * rnd01(seed); m = (real)((rnd01(seed) < 0.5 ? -a : a) + 0.5); }
  real from[4], to[4], at[2]; int ns = 2, nb = 1;
  if (play == 3) { const real F[4] = {0, 0.5_r, 0.5_r, 1}, T[4] = {0.25_r, 0.25_r, 0.75_r, 0.75_r}; for (int j = 0; j < 4; j++) { from[j] = F[j]; to[j] = T[j]; } ns = 4; nb = 2; at[0] = 0.25_r; at[1] = 0.75_r; }
  else if (play == 2) { from[0] = to[1] = at[0] = 0; from[1] = to[0] = at[1] = 1; nb = 2; }
  else { from[0] = 0; from[1] = 1; to[0] = to[1] = at[0] = m; }
  const Rgb one = hue_rgb(h, s, 1), two = hue_rgb(hue_add(h, 0.5_r), s, 1);
  for (int c = 0; c < sg.cells; c++) {
    if (!sg.on[c] || sg.count[c] < 4) continue;
    const real lead = fmax(1.5_r / sg.count[c], 0.1_r);
    for (int i = sg.first[c]; i < sg.first[c] + sg.count[c]; i++) {
      const real x = sg.u[i]; real lv = 0, turn = 0;
      if (u < FLIGHT) {
        const real f = smooth01(u / FLIGHT), up = smooth01(u / (0.15_r * FLIGHT));
        for (int j = 0; j < ns; j++) {
          const real a = from[j], b = to[j], behind = (a + (b - a) * f - x) * (a < b ? 1 : -1);
          if (behind < -lead || behind > TAIL || x < fmin(a, b) - EPS || x > fmax(a, b) + EPS) continue;
          lv = fmax(lv, (1.0_r - fmax(0.0_r, behind) / TAIL) * smooth01(1.0_r + behind / lead) * up);
        }
      } else if (u < FLIGHT + BURST) {
        const real g = (u - FLIGHT) / BURST, r = 0.35_r * (1.0_r - (1.0_r - g) * (1.0_r - g)), fade = pow(1.0_r - g, 1.5_r);
        for (int j = 0; j < nb; j++) {
          const real off = fabs(x - at[j]), d = (off - r) / SHELL, rim = exp(-d * d), glow = off <= r ? 0.35_r * fmax(0.0_r, 1.0_r - off / fmax(r, 0.001_r)) : 0.0_r;
          lv = fmax(lv, fade * fmax(rim, glow));
        }
        turn = smooth01(g / TURN);
      }
      if (lv < 0.03_r) continue;
      lv = fmin(1.0_r, lv); out[i] = turn <= 0 ? hue_rgb(h, s, lv) : crossfade_rgb(one, two, turn, lv);
    }
  }
}

// ---- Siren (_siren_loop): each half of every row bursts outward from the middle, left in the colour, right in its opposite ----
void More::siren(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double CYCLE[4] = {8, 4, 2, 1};
  double burst = fmax(0.1, in.beat_s * CYCLE[in.speed] / 2.0), at = pyfloordiv(t_, burst) + beat_frac(t_, burst); const real u = turns(at); real h, s;
  hold_hue(in.r, in.g, in.b, t_, in.drift, 8.0, h, s);
  int count[4] = {0, 0, 0, 0}, rank[4] = {0, 0, 0, 0}; for (int c = 0; c < sg.cells; c++) if (sg.on[c]) count[sg.band[sg.first[c]]]++;
  for (int c = 0; c < sg.cells; c++) {                             // whole lights, row by row, left to right
    if (!sg.on[c]) continue;
    int b = sg.band[sg.first[c]], r = rank[b]++, n = count[b], half = n / 2; real best = 0;
    auto leg = [&](int side, int from_mid, int len) {
      real f = pymod(u - 0.5_r * side - from_mid / (real)len, 1); if (f >= 0.5_r) return;
      real g = f / 0.5_r, lv = g < 0.6_r ? 1.0_r : 1.0_r - (g - 0.6_r) / (1.0_r - 0.6_r);
      if (lv > best) { best = lv; whole(sg, c, hue_rgb(side ? hue_add(h, 0.5_r) : h, s, lv), out); }
    };
    if (n % 2) { if (r <= half) leg(0, half - r, half + 1); if (r >= half) leg(1, r - half, half + 1); }   // the middle light starts both
    else if (r < half) leg(0, half - 1 - r, half); else leg(1, r - half, half);
  }
}

// ---- Lightsabers (_lightsabers_loop): two teams, a checkerboard, trade blows in opposite colours ----
void More::lightsabers(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double SWAP[4] = {2, 1, 0.5, 0.25};
  auto &q = u_.sabers; double per = fmax(0.06, in.beat_s * SWAP[in.speed]); long tick = pyfloordiv(t_, per);
  if (!init_) { q.parity = (int)(tick % 2); q.tick = tick - 1; }
  if (tick != q.tick) {
    q.tick = tick; real h, s; hold_hue(in.r, in.g, in.b, t_, in.drift, 8.0, h, s);
    q.side = tick % 2 == q.parity ? 0 : 1; q.col = hue_rgb(q.side ? hue_add(h, 0.5_r) : h, s, 1);
  }
  int rank[4] = {0, 0, 0, 0};
  for (int c = 0; c < sg.cells; c++) if (sg.on[c] && (rank[sg.cy[c]]++ + sg.cy[c]) % 2 == q.side) whole(sg, c, q.col, out);
}

// ---- Fireworks (_fireworks_loop, the bulbs): each blast runs from the middle outward and dies away, in a slightly new hue ----
void More::fireworks(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double CYCLE[4] = {32, 16, 8, 4};
  auto &q = u_.fire;
  if (!init_) { q.phase = 0; q.col = Rgb{(uint8_t)in.r, (uint8_t)in.g, (uint8_t)in.b}; for (int i = 0; i < sg.cells; i++) { q.has[i] = false; q.stale[i] = true; }
    q.ntrains = 0; for (int c = 0; c < sg.cells && q.ntrains < MAX_LAID_STRIPS; c++) if (sg.on[c] && sg.strip(c)) { auto &T = q.train[q.ntrains++]; T.cell = c; T.n = 0; T.begun = false; } }
  const double spread = in.beat_s * CYCLE[in.speed], raw = q.phase + in.dt / spread; q.phase = pymod(raw, 1.0);
  if (raw >= 1) {
    double h, s, v; rgb_to_hsv(in.r / 255.0, in.g / 255.0, in.b / 255.0, h, s, v); q.col = to_rgb(hue_add(h, uni(-0.06, 0.06)), s, v);      // kept for the whole blast: double
    for (int i = 0; i < sg.cells; i++) { if (q.stale[i]) { q.got[i] = q.col; q.has[i] = true; } q.stale[i] = true; }
  }
  real cx = (sg.cols - 1) / 2.0_r, cy = (sg.rows - 1) / 2.0_r, far = 0;
  if (sg.multi) { for (int i = 0; i < sg.n; i++) far = fmax(far, hypot(sg.y[i] - cy, sg.x[i] - cx)); if (far == 0) far = 1; }
  real mid[4] = {0, 0, 0, 0}, half[4] = {1, 1, 1, 1};
  if (!sg.multi) for (int w = 0; w < sg.rows; w++) { int a, e; sg.row_span(w, a, e); if (e <= a) continue; mid[w] = (sg.x[a] + sg.x[e - 1]) / 2.0_r; half[w] = sg.x[e - 1] > sg.x[a] ? (sg.x[e - 1] - sg.x[a]) / 2.0_r : 1.0_r; }
  const real sweep = (real)(0.07 + in.drift * 0.18), phase = (real)q.phase, secs = (real)spread;
  for (int c = 0; c < sg.cells; c++) {
    if (!sg.on[c] || sg.strip(c)) continue;
    const int i = sg.first[c]; real d;
    if (sg.multi) d = hypot(sg.y[i] - cy, sg.x[i] - cx) / far;
    else d = fabs(sg.x[i] - mid[sg.y[i]]) / half[sg.y[i]];
    const real arrive = d * 0.30_r, since = phase - arrive;
    if (q.stale[c] && phase >= arrive) { q.got[c] = q.col; q.has[c] = true; q.stale[c] = false; }
    if (!q.has[c]) continue;                                       // the first blast has not reached it: dark
    real h, s, v, len = 0.6_r + 1.4_r * ((1.0_r - d) * (1.0_r - d)), w = since < 0 ? 0.0_r : 1.0_r - since / len;
    rgb_to_hsv(q.got[c].r / 255.0_r, q.got[c].g / 255.0_r, q.got[c].b / 255.0_r, h, s, v);
    w = w <= 0 ? 0.0_r : w * w * (3.0_r - 2.0_r * w);
    out[i] = to_rgb(hue_add(h, sweep * d), s, w * smooth01(since * secs / 0.12_r));
  }
  if (q.ntrains) fire_strips(in, sg, raw >= 1, spread, out);
}
// A strip shoots two comets a blast from the end facing the middle of the stage, a tail behind each that turns along the hue wheel with drift (_fireworks_strips)
void More::fire_strips(const SceneIn &in, const Stage &sg, bool wrapped, double spread, Rgb *out) {
  static const double TAIL[4] = {0.57, 0.43, 0.29, 0.14}; static real fall[128];
  auto &q = u_.fire; const double period = fmax(0.05, spread / 2.0);
  int m = q.col.r > q.col.g ? q.col.r : q.col.g; if (q.col.b > m) m = q.col.b; if (m < 1) m = 1;
  const real full[3] = {q.col.r * 255.0_r / m, q.col.g * 255.0_r / m, q.col.b * 255.0_r / m}, turn = (real)(in.drift / 2.0); real h0, s0, v0; int had = 0;
  rgb_to_hsv(full[0] / 255.0_r, full[1] / 255.0_r, full[2] / 255.0_r, h0, s0, v0);
  for (int z = 0; z < q.ntrains; z++) {
    auto &T = q.train[z]; const int K = sg.count[T.cell], a = sg.first[T.cell]; int tail = (int)nearbyint(K * TAIL[in.speed]); if (tail < 1) tail = 1; if (tail > 126) tail = 126;
    if (tail != had) { had = tail; for (int k = 0; k <= tail; k++) fall[k] = pow(1.0_r - k / (real)tail, 1.6_r); }
    if (wrapped || !T.begun) { T.begun = true; T.next_t = t_; }
    while (T.next_t <= t_) {
      if (T.n == 8) { for (int j = 1; j < 8; j++) T.fly[j - 1] = T.fly[j]; T.n--; }
      T.fly[T.n].t0 = T.next_t; T.fly[T.n].speed = fmax(1.0, K / fmax(0.05, spread * 0.85)); T.n++; T.next_t += period;
    }
    int keep = 0, head[8]; real part[8];
    for (int j = 0; j < T.n; j++) {
      const double pos = (t_ - T.fly[j].t0) * T.fly[j].speed; if (pos > K + tail) continue;
      head[keep] = (int)floor(pos); part[keep] = (real)(pos - floor(pos)); T.fly[keep++] = T.fly[j];
    }
    T.n = keep;
    for (int k = 0; k < K; k++) {                                   // k pieces from the inner end
      real best = 0; int back = 0;
      for (int j = 0; j < keep; j++) {
        const int b = head[j] - k;                                  // a comet between two pieces shares its light between them
        if (b >= 0 && b <= tail && fall[b] * (1.0_r - part[j]) > best) { best = fall[b] * (1.0_r - part[j]); back = b; }
        if (b >= -1 && b < tail && fall[b + 1] * part[j] > best) { best = fall[b + 1] * part[j]; back = b + 1; }
      }
      if (best <= 0.001_r) continue;
      real c[3] = {full[0], full[1], full[2]};
      if (turn > 0) { hsv_to_rgb(hue_add(h0, -turn * back / tail), s0, 1, c[0], c[1], c[2]); for (int j = 0; j < 3; j++) c[j] *= 255; }
      out[a + (sg.right[T.cell] ? k : K - 1 - k)] = Rgb{(uint8_t)(int)(c[0] * best), (uint8_t)(int)(c[1] * best), (uint8_t)(int)(c[2] * best)};
    }
  }
}

// ---- Chase (_chase_loop, the bulbs): bright dots with tails run the row, bounce off each other, over a dim floor ----
void More::chase(const SceneIn &in, const Stage &sg, Rgb *out) {
  static const double STEP[4] = {4, 3.174, 2.52, 2}, FLOOR[4] = {0.30, 0.20, 0.10, 0.05}, SHRINK = 0.55;
  static const real TAIL[5] = {1, (real)SHRINK, (real)(SHRINK * SHRINK), (real)(SHRINK * SHRINK * SHRINK), (real)(SHRINK * SHRINK * SHRINK * SHRINK)};
  auto &q = u_.chase; const double beat = in.beat_s * STEP[in.speed];
  static const double ROPE[4] = {0.3, 0.5, 0.85, 1.4};
  if (!init_) {
    q.ntracks = 0; int all = 0;                                     // the tracks are for single lights: strips run their own dots
    auto track = [&](int t, int c) { if (!(sg.on[c] && sg.strip(c))) { q.at[t][q.len[t]++] = (int16_t)c; all++; } };
    if (sg.two) for (int r = 1; r >= 0; r--) { int a, b; sg.cell_span(r, a, b); int t = q.ntracks; q.len[t] = 0; for (int i = a; i < b; i++) track(t, i); if (q.len[t]) q.ntracks++; }
    else {
      q.len[0] = 0;                                                 // a snake through the rows
      for (int r = 0; r < sg.rows; r++) { int a, b; sg.cell_span(r, a, b); for (int i = 0; i < b - a; i++) track(0, r % 2 ? b - 1 - i : a + i); }
      q.ntracks = q.len[0] > 0;
    }
    const int total = all / 8 + 1;
    for (int t = 0; t < q.ntracks; t++) {
      int L = q.len[t], D = (int)nearbyint(total * L / (double)all); if (D < 1) D = 1; if (D > L) D = L; if (D > 7) D = 7;
      int off = below(L); q.ndots[t] = (int8_t)D;
      for (int k = 0; k < D; k++) { auto &d = q.dot[t][k]; d.pos = (L * k / D + off) % L; d.dir = below(2) ? -1 : 1; d.go = uni(1.0, 1.4); }
    }
    for (int i = 0; i < sg.n; i++) q.hue[i] = (real)uni(-1, 1);
    for (int c = 0; c < sg.cells; c++) q.fac[c] = 0;
    q.nropes = 0;
    for (int c = 0; c < sg.cells && q.nropes < MAX_LAID_STRIPS; c++) if (sg.on[c] && sg.strip(c)) {
      auto &R = q.rope[q.nropes++]; R.cell = c; const double v = ROPE[in.speed] * (sg.count[c] / 42.0);
      for (auto &b : R.blob) { b.pos = uni(0, sg.count[c]); b.dir = below(2) ? -1 : 1; b.speed = uni(2.5 * v, 5.0 * v); b.turn = t_ + uni(0.4, 1.6); }
    }
    q.beat = pyfloordiv(t_, beat);
  }
  const double bg = FLOOR[in.speed], frac = beat_frac(t_, beat); const real var = (real)(0.01 + in.drift * 0.08), keep = (real)exp(-in.dt / 0.15);
  int m = in.r > in.g ? in.r : in.g; if (in.b > m) m = in.b;
  const int c[3] = {in.r, in.g, in.b}; int hi[3], lo[3]; for (int j = 0; j < 3; j++) { hi[j] = m > 0 ? (int)(c[j] * (255.0 / m)) : c[j]; lo[j] = (int)(c[j] * bg); }
  for (int t = 0; t < q.ntracks; t++) {
    const int L = q.len[t], tail = L - 1 < 5 ? (L > 1 ? L - 1 : 1) : 5; real head[7];
    for (int k = 0; k < q.ndots[t]; k++) { auto &d = q.dot[t][k]; head[k] = (real)pymod(d.pos + d.dir * fmin(1.0, frac * d.go), L); }
    for (int a = 0; a < L; a++) {
      const int c = q.at[t][a], i = sg.first[c]; real f = 0;
      for (int k = 0; k < q.ndots[t]; k++) {
        real back = pymod(q.dot[t][k].dir * (head[k] - a), (real)L);
        if (back < tail) f = fmax(f, back == floor(back) && back < 5 ? TAIL[(int)back] : pow(0.55_r, back));
        else if (L > 1 && back > L - 1) f = fmax(f, smooth01(back - (L - 1)));
      }
      f = fmax(f, q.fac[c] * keep); q.fac[c] = f;
      auto mix = [&](int j) { return (uint8_t)(int)(lo[j] + (hi[j] - lo[j]) * f); };
      if (sg.live[i]) out[i] = nudge(Rgb{mix(0), mix(1), mix(2)}, q.hue[i] * var);
    }
  }
  for (int z = 0; z < q.nropes; z++) {                              // seven soft dots wander along each strip, over true dark
    auto &R = q.rope[z]; const int K = sg.count[R.cell], a = sg.first[R.cell]; const double sc = K / 42.0, v = ROPE[in.speed] * sc; const real core = (real)sc, edge = (real)(2.0 * sc); real pos[7];
    for (int j = 0; j < 7; j++) {
      auto &b = R.blob[j];
      if (t_ >= b.turn) { b.dir = below(2) ? -1 : 1; b.speed = uni(2.5 * v, 5.0 * v); b.turn = t_ + uni(0.8, 3.2) * in.beat_s; }
      b.pos = pymod(b.pos + b.dir * b.speed * in.dt, K); pos[j] = (real)b.pos;
    }
    for (int k = 0; k < K; k++) {
      real best = 0;
      for (int j = 0; j < 7; j++) {
        real d = fabs(k - pos[j]); d = fmin(d, K - d);
        if (d <= core) { best = 1; break; }
        if (d <= core + edge) best = fmax(best, smooth01(1.0_r - (d - core) / edge));
      }
      best *= best; if (best <= 0.001_r) continue;
      out[a + k] = nudge(Rgb{(uint8_t)(int)(hi[0] * best), (uint8_t)(int)(hi[1] * best), (uint8_t)(int)(hi[2] * best)}, q.hue[a + k] * var);
    }
  }
  const long now = pyfloordiv(t_, beat); long steps = now - q.beat; if (steps > 4) steps = 4;
  for (long z = 0; z < steps; z++)
    for (int t = 0; t < q.ntracks; t++) {
      const int L = q.len[t], D = q.ndots[t];
      for (int k = 0; k < D; k++) { auto &d = q.dot[t][k]; d.pos = ((d.pos + d.dir) % L + L) % L; if (rnd() < 0.08) d.dir = -d.dir; d.go = uni(1.0, 1.4); }
      if (D < 2) continue;                                         // _disperse: neighbours that close in turn round
      int o[7]; for (int k = 0; k < D; k++) { int j = k; while (j > 0 && q.dot[t][o[j - 1]].pos > q.dot[t][k].pos) { o[j] = o[j - 1]; j--; } o[j] = k; }
      const int gap = L / (2 * D) > 1 ? L / (2 * D) : 1;
      for (int k = 0; k < D; k++) { auto &a = q.dot[t][o[k]], &b = q.dot[t][o[(k + 1) % D]]; if (((b.pos - a.pos) % L + L) % L < gap) { if (a.dir > 0) a.dir = -1; if (b.dir < 0) b.dir = 1; } }
    }
  q.beat = now;
}

// ---- Stage and Audience (_set_indices): those rows in the colour, everything else off ----
void More::place(const SceneIn &in, const Stage &sg, Rgb *out) {
  const Rgb on = {(uint8_t)in.r, (uint8_t)in.g, (uint8_t)in.b};
  for (int k = 0; k < sg.nlive; k++) {
    int i = sg.live_ix[k], f = sg.front_row();
    bool lit = id_ == STAGE ? !sg.multi || sg.y[i] == f || sg.y[i] == f - 1 : sg.multi && sg.y[i] > f;
    if (lit) out[i] = on;
  }
}

}  // namespace scenes
