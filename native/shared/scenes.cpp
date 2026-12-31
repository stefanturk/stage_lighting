#include "scenes.h"
#include "scene_math.h"

namespace scenes {

// ---- Dim ----
// Dim holds ONE steady dark level (17_engine_brightness_crossfade.py _dim_loop, _dim_gain, _dim_rgb; Stage Lighting 10f6432).
// Red and deep blue look darker than green at the same drive, so they are lifted (never lowered, capped at 2.5x).
static const double DIM_V = 0.15, DIM_LUM_REF = 0.60, DIM_GAIN_EXP = 0.60, DIM_GAIN_MAX = 2.5;
static double dim_gain(int r, int g, int b) {
  int m = r > g ? r : g; if (b > m) m = b;
  if (m <= 0) return 1.0;
  double lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / m;   // Rec.709 relative luminance of the hue, 0..1
  if (lum <= 0) return DIM_GAIN_MAX;
  double k = pow(DIM_LUM_REF / lum, DIM_GAIN_EXP);
  if (k > DIM_GAIN_MAX) k = DIM_GAIN_MAX;
  return k < 1.0 ? 1.0 : k;
}
// dt, beat_s and speed are unused: Dim no longer breathes, so the colour never changes with time or the Speed knob.
Rgb dim_step(DimState &, double, double, int, int r, int g, int b) {
  double k = DIM_V * dim_gain(r, g, b);
  auto ch = [&](int c) { int x = (int)(c * k); return (uint8_t)(x < 1 ? 1 : (x > 255 ? 255 : x)); };
  return Rgb{ch(r), ch(g), ch(b)};
}

// ---- Stage ----
void Stage::cell_span(int row, int &a, int &b) const {
  if (multi) { a = row * cols; b = a + cols; if (a > cells) a = cells; if (b > cells) b = cells; }
  else if (two) { a = row ? cells / 2 : 0; b = row ? cells : cells / 2; }
  else { a = 0; b = cells; }
}
void Stage::row_span(int row, int &a, int &b) const {
  cell_span(row, a, b);
  a = a < cells ? first[a] : n; b = b < cells ? first[b] : n;
}
void Stage::build(int n_cells, int n_rows, const bool *is_live, const uint8_t *pieces_of, const bool *on_air, const bool *flipped) {
  cells = n_cells < 0 ? 0 : (n_cells > STAGE_CELLS ? STAGE_CELLS : n_cells);
  rows = n_rows < 1 ? 1 : (n_rows > 4 ? 4 : n_rows);
  multi = rows >= 3 && cells >= 3; two = rows == 2 && cells >= 2;
  if (!multi && !two) rows = 1;
  cols = multi ? (cells + rows - 1) / rows : (two ? cells - cells / 2 : cells);
  n = nlive = nstrips = 0;
  for (int c = 0, left = MAX_LIGHTS - cells; c < cells; c++) {
    cx[c] = (int8_t)(multi ? c % cols : (two && c >= cells / 2 ? c - cells / 2 : c));
    cy[c] = (int8_t)(multi ? c / cols : (two && c >= cells / 2 ? 1 : 0));
    on[c] = is_live ? is_live[c] : true; air[c] = on_air && on_air[c]; flip[c] = flipped && flipped[c]; right[c] = true;
    int k = pieces_of && on[c] && pieces_of[c] > 1 ? pieces_of[c] : 1;
    if (k - 1 > left) k = 1;                                         // no room (the budget on the page keeps this from happening): one place
    left -= k - 1; count[c] = (uint8_t)k; first[c] = (int16_t)n; n += k; nstrips += k > 1;
  }
  // Every row is laid out from the middle outward: one step for a light, one a piece for a strip (_row_x_layout, _strip_arrow). In half steps.
  int left2[STAGE_CELLS];
  for (int r = 0; r < rows; r++) {
    int a, b; cell_span(r, a, b); const int C = multi ? cols : b - a;
    if (b <= a) continue;
    for (int c = a; c < b; c++) { const int d = 2 * (c - a) - (C - 1); right[c] = d > 0 || (d == 0 && !(c + 1 < b && strip(c + 1))); }
    int l = C / 2 - 1, q = C / 2, pl = C - 1, pr = C - 1;            // the first light left and right of the middle, and where they start
    if (C % 2) {
      const int m = a + C / 2; pl = 2 * (C / 2) - 1; pr = pl + 2;
      if (m < b && strip(m)) { if (right[m]) pr = pl; else { l = C / 2; q = l + 1; pl = pr; } }
      else { if (m < b) left2[m] = pl; q = C / 2 + 1; }
    }
    for (int k = l, at = pl; k >= 0; k--) { at -= 2 * (a + k < b ? count[a + k] : 1); if (a + k < b) left2[a + k] = at; }
    for (int k = q, at = pr; a + k < b; k++) { left2[a + k] = at; at += 2 * count[a + k]; }
  }
  for (int c = 0; c < cells; c++) for (int k = 0; k < count[c]; k++) {
    const int i = first[c] + k, K = count[c];
    x[i] = (int16_t)((left2[c] + 1) / 2 + k); if (left2[c] < -1) x[i] = (int16_t)(-((-left2[c] - 1) / 2) + k);
    y[i] = cy[c]; cell[i] = (uint8_t)c; live[i] = on[c]; if (live[i]) live_ix[nlive++] = (int16_t)i;
    u[i] = K > 1 ? (right[c] ? k : K - 1 - k) / (real)(K - 1) : 0.0_r;
  }
  int lo = 1 << 20, hi = -1; bool used[4] = {false, false, false, false};
  for (int c = 0; c < cells; c++) if (on[c]) { if (cx[c] < lo) lo = cx[c]; if (cx[c] > hi) hi = cx[c]; used[cy[c]] = true; }
  int bix[4] = {0, 0, 0, 0}; nbands = 0;
  for (int r = 0; r < 4; r++) if (used[r]) bix[r] = nbands++;
  front_band = nbands > 0 ? nbands - 1 : 0;                         // no named rows: the front-most row stands in
  if (multi && used[front_row()]) front_band = bix[front_row()];
  int nux = 0; nunits = 0;
  for (int q = 0; q < cols; q++) { bool any = false; for (int c = 0; c < cells; c++) if (on[c] && cx[c] == q) { unit[nunits++] = (uint8_t)c; any = true; } nux += any; }
  // Core: the stage rows are the middle, if there are any rows outside them; else the middle half left to right
  int sb = front_row() - 1, sf = front_row(), nmid = 0;
  if (multi) for (int r = sb; r <= sf; r++) if (used[r]) nmid++;
  bool by_row = nmid > 0 && nmid < nbands;
  for (int i = 0; i < n; i++) {
    const int c = cell[i];
    ux[i] = hi > lo ? (cx[c] - lo) / (real)(hi - lo) : 0.5_r;
    band[i] = (int8_t)bix[cy[c]];
    if (by_row) {
      int d = 99;
      for (int r = sb; r <= sf; r++) if (used[r]) { int q = band[i] - bix[r]; if (q < 0) q = -q; if (q < d) d = q; }
      if (d == 0 && nux >= 3 && (cx[c] == lo || cx[c] == hi)) d = 1;  // the side-most lights are outside too
      core[i] = (int8_t)d;
    } else { real e = fabs(ux[i] - 0.5_r); core[i] = e < 0.25_r ? 0 : (e < 0.375_r ? 1 : 2); }
  }
}
void Stage::zone(Zone z, bool *in) const {
  auto raw = [&](Zone q, bool *o) {
    bool any = false;
    for (int i = 0; i < cells; i++) o[i] = false;
    int cw = cols - 2 * (cols / 3); if (cw < 1) cw = 1;             // _center_width
    for (int r = 0; r < rows; r++) {
      int a, b; cell_span(r, a, b);
      int len = b - a, third = len / 3;
      bool is_front = !has_back() || (multi ? r >= front_row() : r == 1);
      for (int i = a; i < b; i++) {
        int c = i - a;
        if (q == FRONT) o[i] = is_front;
        else if (q == BACK) o[i] = !is_front;
        else if (q == LEFT) o[i] = multi ? c < cols / 3 + 1 : c <= third;
        else if (q == RIGHT) o[i] = multi ? c >= len - (cols / 3 + 1) : c >= len - 1 - third;
        else if (multi) { int s0 = (len - cw) / 2; o[i] = (r == front_row() || r == front_row() - 1) && c >= s0 && c < s0 + cw; }
        else o[i] = c >= third && c < len - third;
        any = any || o[i];
      }
    }
    if (!any && q == CENTER && cells > 0) { int a, b; cell_span(multi ? front_row() : (two ? 1 : 0), a, b); if (a < cells) o[a] = true; }   // front[:1]
  };
  auto keep_live = [&](bool *o) { bool any = false; for (int i = 0; i < cells; i++) { o[i] = o[i] && on[i]; any = any || o[i]; } return any; };
  raw(z, in);
  if (keep_live(in)) return;
  Zone other = z == LEFT ? RIGHT : (z == RIGHT ? LEFT : (z == FRONT ? BACK : FRONT));
  if (z != CENTER) { raw(other, in); keep_live(in); }               // an empty zone lends its opposite
}

// ---- Ocean ----
static const double SPEED_BEATS[4] = {16.0, 8.0, 4.0, 2.0};      // 21_scene_engine.py:137
static const double WAVE_CHOP[4]   = {1.0, 1.0, 0.55, 0.30};     // _ocean_thread
static const double HUE_RIPPLE_BASE = 0.07, HUE_RIPPLE_DRIFT = 0.10, HUE_SPREAD = 0.125;
static const double HUE_TIME_SCALE = 2.6, DARK_TIME_SCALE = 1.7;
static const double DARK_RADIUS = 15.0, DARK_TRAVEL = 0.15;
static const int    DARK_SLOTS_PER_PATCH = 40;
static const double DARK_FY[6] = {0.15, 0.10, 0.20, 0.05, 0.05, 0.15};
static const double DARK_PY[6] = {1.3, 0.4, 2.7, 5.2, 0.8, 3.9};
static const real DIM_BASE = 0.45_r, X_FRONT = 0.85_r, X_BACK = 0.15_r;
static const double BULB_TAU = 0.09, STRIP_TAU = 0.18;

static real hue_ripple(real x, real t) {
  real h = 0.62_r * sin(TAU_R * (0.75_r * x - 0.25_r * t) + 0.9_r);
  h += 0.38_r * sin(TAU_R * (1.45_r * x + 0.15_r * t) + 3.3_r);
  return h;
}
static real wave(real x, real t, real chop) {
  real h = 0.55_r * sin(TAU_R * (1.0_r * x - 0.60_r * t));
  h += 0.30_r * chop * sin(TAU_R * (1.8_r * x - 1.05_r * t) + 1.7_r);
  h += 0.15_r * chop * sin(TAU_R * (3.1_r * x - 0.35_r * t) + 4.1_r);
  return h;
}

void ocean_step(OceanState &st, double dt, double beat_s, int speed, double drift,
                int r, int g, int b, const Stage &sg, Rgb *out) {
  int n = sg.n; const int16_t *xs = sg.x; const int8_t *ys = sg.y;
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  if (n <= 0) return;
  double bs = beat_s * SPEED_BEATS[speed];
  st.wave_t = pymod(st.wave_t + dt / bs, 20.0);
  st.hue_t  = pymod(st.hue_t  + dt / (bs * HUE_TIME_SCALE), 20.0);
  st.dark_t = pymod(st.dark_t + dt / (bs * DARK_TIME_SCALE), 20.0);
  const real chop = (real)WAVE_CHOP[speed], wave_t = (real)st.wave_t, hue_t = (real)st.hue_t;   // wrapped at 20 above, so a float holds them well
  double dd = drift < 0 ? 0 : (drift > 1 ? 1 : drift);
  const real ripple = (real)(HUE_RIPPLE_BASE + HUE_RIPPLE_DRIFT * dd), spread = (real)HUE_SPREAD;
  const real alpha1 = dt > 0 ? (real)fmin(1.0, (dt / BULB_TAU) * 3.0) : 1.0_r, alphaS = dt > 0 ? (real)fmin(1.0, (dt / STRIP_TAU) * 3.0) : 1.0_r;

  // field extents and u map (the stage diagonal, 0..1)
  double min_x = xs[0], max_x = xs[0], min_y = ys[0], max_y = ys[0];
  for (int i = 1; i < n; i++) {
    min_x = fmin(min_x, xs[i]); max_x = fmax(max_x, xs[i]);
    min_y = fmin(min_y, ys[i]); max_y = fmax(max_y, ys[i]);
  }
  double max_d = fmax((max_x - min_x) + (max_y - min_y), 1.0);

  // dark patches
  int dark_n = (int)nearbyint(n / (double)DARK_SLOTS_PER_PATCH);  // Python round(): halves go to even
  if (dark_n < 2) dark_n = 2;
  if (dark_n > 6) dark_n = 6;
  double margin = 0; for (int i = 0; i < n; i += sg.pieces(i)) margin = fmax(margin, DARK_RADIUS * sg.scale(i));      // a strip sees a patch as big as its pieces are few
  double run = (max_x - min_x) + 2.0 * margin;
  real cx[6], cy[6];
  for (int k = 0; k < dark_n; k++) {
    int odd = k % 2;
    int group = (dark_n + 1 - odd) / 2;
    double u = pymod(DARK_TRAVEL * st.dark_t + ((k / 2) + 0.5 * odd) / group, 1.0);
    if (odd) u = 1.0 - u;
    cx[k] = (real)(min_x - margin + run * u);
    cy[k] = (real)(min_y + (max_y - min_y) * (0.5 + 0.5 * sin(2 * M_PI * DARK_FY[k] * st.dark_t + DARK_PY[k])));
  }

  real h, s, v;
  rgb_to_hsv(r / 255.0_r, g / 255.0_r, b / 255.0_r, h, s, v);
  const real x0 = (real)min_x, y0 = (real)min_y, md = (real)max_d;
  int a = 0, e = n; if (sg.two) sg.row_span(1, a, e);               // the row a light is dithered in (2 rows: the front; see below)
  real row_h[4] = {0, 0, 0, 0};
  if (sg.multi) for (int q = 0; q < sg.rows; q++) row_h[q] = wave(q / (real)(sg.rows - 1), wave_t, chop);   // the swell rolls back to front
  for (int i = 0; i < n; i++) {
    real hh;
    if (sg.multi) hh = row_h[sg.y[i]];
    else {
      if (sg.two) sg.row_span(sg.y[i], a, e);
      int nr = e - a > 1 ? e - a - 1 : 1;
      real stagger = ((real)(i - a) / nr - 0.5_r) * 0.08_r;
      hh = wave((sg.two && sg.y[i] == 0 ? X_BACK : X_FRONT) + stagger, wave_t, chop);
    }
    real u = ((xs[i] - x0) + (ys[i] - y0)) / md;
    real hue = pymod(h + (u - 0.5_r) * spread + ripple * hue_ripple(u, hue_t), 1);
    // brightness with the bulb EMA
    real w = 0.5_r + 0.5_r * hh;
    real target = DIM_BASE + (1.0_r - DIM_BASE) * w;
    real prev = st.v_init[i] ? st.v_ema[i] : target;
    real vs = prev + (target - prev) * (sg.pieces(i) > 1 ? alphaS : alpha1);
    st.v_ema[i] = vs; st.v_init[i] = true;
    // dark mask
    real m = 1; const real radius = (real)(DARK_RADIUS * sg.scale(i)), r2 = radius * radius;
    for (int k = 0; k < dark_n; k++) {
      real d2 = (xs[i] - cx[k]) * (xs[i] - cx[k]) + (ys[i] - cy[k]) * (ys[i] - cy[k]);
      if (d2 < r2) m *= sqrt(d2) / radius;
    }
    real vv = v * vs * m;
    real fr, fg, fb;
    hsv_to_rgb(hue, s, vv, fr, fg, fb);
    out[i] = Rgb{(uint8_t)(int)(fr * 255), (uint8_t)(int)(fg * 255), (uint8_t)(int)(fb * 255)};
  }
}



// How many pieces go in one block when a strip is cut into about `want` equal blocks (_block_size)
static int block_size(int n, int want) {
  int best = 1;
  for (int d = 1; d <= n; d++) if (n % d == 0 && abs(d - want) <= abs(best - want)) best = d;      // a tie goes to more blocks
  return n / best;
}

// ---- Checkers ----
// A colour that is rounded, kept and then worked on again is made in double: a step lost there would grow in the next sum. T is double for those.
static const double CHECKERS_PEAK = 0.70, BRI_REF_MIN = 0.05;
template <class T> static Rgb faded_complement(int r, int g, int b, T value) {      // _faded_complement, FADE 0.50, DIM_WHITE 175
  T h, s, v;
  rgb_to_hsv(r / T(255), g / T(255), b / T(255), h, s, v);
  T cr, cg, cb;
  hsv_to_rgb(pymod(h + T(0.5), T(1)), s, 1, cr, cg, cb);   // hue_add(h, 0.5) on the identity warm wheel
  T mixed[3] = {cr * 255 * T(0.5) + 175 * T(0.5), cg * 255 * T(0.5) + 175 * T(0.5), cb * 255 * T(0.5) + 175 * T(0.5)};
  T m = fmax(mixed[0], fmax(mixed[1], mixed[2]));
  if (m == 0) m = 1;
  T scale = (value * T(255)) / m;
  return Rgb{(uint8_t)(int)(mixed[0] * scale), (uint8_t)(int)(mixed[1] * scale), (uint8_t)(int)(mixed[2] * scale)};
}
static Rgb faded_complement(int r, int g, int b) { return faded_complement(r, g, b, 0.40); }
template <class T> static Rgb slot_env(int r, int g, int b, T frac, As<T> peak) {   // _set_slot_env at the default brightness window
  int m = r > g ? (r > b ? r : b) : (g > b ? g : b);
  if (m > 0) {
    const T lowest = (T)BRI_REF_MIN; T f = frac < 0 ? T(0) : (frac > 1 ? T(1) : frac);
    T scale = ((lowest + (peak - lowest) * f) * T(255)) / m;
    r = (int)(r * scale); g = (int)(g * scale); b = (int)(b * scale);
  }
  return Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b};
}
void checkers_step(CheckersState &st, double dt, double beat_s, int speed, int r, int g, int b, const Stage &sg, Rgb *out) {
  int n = sg.n;
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  if (!st.init) { st.init = true; st.r = r; st.g = g; st.b = b; }
  double bs = beat_s * SPEED_BEATS[speed];
  st.t += dt;
  long bi = pyfloordiv(st.t, bs);
  if (bi != st.phase) {
    st.phase = bi;
    if (st.phase % 2 == 0) { st.r = r; st.g = g; st.b = b; }   // colour refreshed every 2nd beat
  }
  double x = (st.t - bi * bs) / bs;                            // _saw_frac: 1 at the swap, 0 one beat later
  double frac = x <= 0.0 ? 1.0 : (x >= 1.0 ? 0.0 : 1.0 - x);
  Rgb sec = faded_complement(st.r, st.g, st.b);
  Rgb flash = slot_env(sec.r, sec.g, sec.b, frac, CHECKERS_PEAK);
  Rgb prim{(uint8_t)st.r, (uint8_t)st.g, (uint8_t)st.b};
  int k = 0;                                                   // a grid is a real checkerboard; 1-2 rows alternate light by light
  for (int i = 0; i < n; i++) {
    const int c = sg.cell[i], K = sg.count[c], at = i - sg.first[c], bs = K > 1 ? block_size(K, 14) : 1;      // a strip is cut into about 14 blocks
    int side;
    if (sg.multi) side = bs > 1 ? sg.x[sg.first[c]] + sg.y[i] + at / bs : sg.x[i] + sg.y[i];
    else { if (at % bs == 0 && i && sg.live[i - 1]) k++; side = k; }
    side = ((side % 2) + 2) % 2;
    out[i] = ((side == 0) == (st.phase % 2 == 0)) ? prim : flash;
  }
}

// ---- Disco ----
static const double SPEED_DISCO[4] = {0.25, 0.5, 1.0, 2.0}, DISCO_FILL_PER_BEAT = 8.0;
static const int DENSITY_STEPS[5] = {16, 28, 44, 60, 84};
static double hue_gap(double hue, const double *avoid, int na) {
  if (na == 0) return 1.0;
  double best = 1e9;
  for (int i = 0; i < na; i++) { double d = fabs(hue - avoid[i]); double m = fmin(d, 1.0 - d); if (m < best) best = m; }
  return best;
}
static double disco_hue(uint32_t &rng, double base_h, double variation, const double *avoid, int na, bool spread) {   // _disco_hue. spread = the best of all 24, for blocks next to each other
  double best = base_h, best_gap = -1.0;
  for (int k = 0; k < 24; k++) {
    double u = -variation + (variation - (-variation)) * rnd01(rng);               // random.uniform(-variation, variation)
    double hue = u == 0 ? pymod(base_h, 1.0) : pymod(pymod(base_h, 1.0) + u, 1.0);   // hue_add on the identity warm wheel
    double gap = hue_gap(hue, avoid, na);
    if (!spread && gap > 0.25) return hue;
    if (gap > best_gap) { best = hue; best_gap = gap; }
  }
  return best;
}
// The next round (_new_order): the single lights shuffled, with the strips' blocks spread evenly between them, every strip's k-th block at once.
static void disco_order(DiscoState &st) {
  for (int i = st.n_loose - 1; i >= 1; i--) { int j = (int)(rnd01(st.rng) * (i + 1)); int16_t q = st.loose[i]; st.loose[i] = st.loose[j]; st.loose[j] = q; }
  const int total = st.n_loose + st.n_groups; st.n_order = st.n_loose;
  for (int i = 0; i < st.n_loose; i++) st.order[i] = st.loose[i];
  for (int g = 0; g < st.n_groups; g++) {
    int at = g * total / st.n_groups; if (at > st.n_order) at = st.n_order;
    for (int i = st.n_order; i > at; i--) st.order[i] = st.order[i - 1];
    st.order[at] = (int16_t)(-1 - g); st.n_order++;
  }
}
static int blocks_of(const Stage &sg, int c) { return sg.count[c] / block_size(sg.count[c], 7); }      // a strip is cut into about 7 blocks
void disco_step(DiscoState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out) {
  const int cells = sg.n;
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  if (sg.nlive <= 0) return;
  if (!st.init) {
    st.init = true; st.n_loose = st.n_groups = st.n_heads = 0;
    for (int i = 0; i < cells; i++) { st.has[i] = false; st.hue[i] = 0; st.t0[i] = 0; }
    for (int c = 0; c < sg.cells; c++) if (sg.on[c]) {           // only places with a light take a turn
      if (!sg.strip(c)) { st.loose[st.n_loose++] = sg.first[c]; st.n_heads++; continue; }
      const int k = blocks_of(sg, c); st.n_heads += k; if (k > st.n_groups) st.n_groups = k;
    }
    disco_order(st);
  }
  const int n = st.n_heads;
  st.t += dt;
  double dd = drift < 0 ? 0 : (drift > 1 ? 1 : drift);
  double variation = 0.1 + dd * 0.4;
  double h, s, v;
  rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0, h, s, v);
  double cpb = st.filling ? DISCO_FILL_PER_BEAT : SPEED_DISCO[speed];
  double interval = beat_s / cpb;
  long tick = pyfloordiv(st.t, interval);
  int per_tick = 1; for (int k = 0; k < 5; k++) if (n > DENSITY_STEPS[k]) per_tick++;
  if (tick != st.last_tick) {
    st.last_tick = tick;
    int changed = 0, scanned = 0;
    while (changed < per_tick && scanned < st.n_order) {
      if (st.pos >= st.n_order) { disco_order(st); st.pos = 0; st.filling = false; }
      int slot = st.order[st.pos++]; scanned++;
      if (slot >= 0) {
        double prev = (double)st.hue[slot];
        st.hue[slot] = (real)disco_hue(st.rng, h, variation, &prev, st.has[slot] ? 1 : 0, false);
        st.has[slot] = true; st.t0[slot] = st.t; changed++; continue;
      }
      int rank = 2 * (-1 - slot); if (rank >= st.n_groups) rank = 2 * (-1 - slot - (st.n_groups + 1) / 2) + 1;      // blocks 0, 2, 4 .. then 1, 3, 5 .., counted from the middle of the stage
      for (int c = 0; c < sg.cells; c++) {
        if (!sg.on[c] || !sg.strip(c)) continue;
        const int nb = blocks_of(sg, c), bs = sg.count[c] / nb; if (rank >= nb) continue;
        const int k = sg.right[c] ? rank : nb - 1 - rank, at = sg.first[c] + k * bs;
        double avoid[3]; int na = 0;
        if (st.has[at]) avoid[na++] = (double)st.hue[at];
        if (k > 0 && st.has[at - bs]) avoid[na++] = (double)st.hue[at - bs];
        if (k < nb - 1 && st.has[at + bs]) avoid[na++] = (double)st.hue[at + bs];
        const real hue = (real)disco_hue(st.rng, h, variation, avoid, na, true);
        for (int i = at; i < at + bs; i++) { st.hue[i] = hue; st.has[i] = true; st.t0[i] = st.t; }
        changed++;
      }
    }
  }
  double tau = 2.0 * fmax(interval, ((double)n / (per_tick > 1 ? per_tick : 1)) * interval);
  for (int i = 0; i < cells; i++) {
    if (!st.has[i]) { out[i] = Rgb{0, 0, 0}; continue; }
    real fr, fg, fb;
    hsv_to_rgb(st.hue[i], 1, 1, fr, fg, fb);
    real x = tau > 0 ? (real)(st.t - st.t0[i]) / (real)tau : 0.0_r;
    real frac = tau <= 0 ? 1.0_r : (x <= 0 ? 1.0_r : (x >= 1 ? 0.0_r : 1.0_r - x));
    out[i] = slot_env((int)(fr * 255), (int)(fg * 255), (int)(fb * 255), frac, 1);
  }
}

// ---- Strobe ----
static const double SPEED_STROBE[4] = {2.0, 1.0, 0.5, 0.25}, STROBE_HUE_CYCLE_S = 4.0;
Rgb strobe_step(StrobeState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b) {
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  st.t += dt;
  double half = fmax(0.03, beat_s * SPEED_STROBE[speed] / 2.0);
  long tick = pyfloordiv(st.t, half);
  if (tick != st.last_tick) {
    st.last_tick = tick;
    if (st.lit_parity < 0) st.lit_parity = (int)(tick % 2);   // opens on a lit half (parity anchored on the first tick seen)
    if (tick % 2 == st.lit_parity) {
      double d = drift < 0 ? 0 : (drift > 1 ? 1 : drift);
      st.cur = d > 0 ? hue_shift(r, g, b, st.t * d / STROBE_HUE_CYCLE_S, true) : Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b};
    } else st.cur = Rgb{0, 0, 0};
  }
  return st.cur;
}

// ---- Output shaping ----
uint8_t gamma22(uint8_t v) {                 // worked out once, then looked up: it is asked for every channel of every light
  struct Table { uint8_t at[256]; Table() { for (int i = 0; i < 256; i++) { int x = (int)floor(255.0 * pow(i / 255.0, 2.2) + 0.5); at[i] = (uint8_t)(x < 0 ? 0 : (x > 255 ? 255 : x)); } } };
  static const Table t;
  return t.at[v];
}


static const double DRIFT_HUE_PER_SEC = 0.01, DRIFT_TICK_S = 0.25;
static const double DRIFT_SPEED_MULT[4] = {1.0, 2.0, 3.0, 4.0};

double drift_step(DriftState &st, double dt, int speed, double amount) {
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  if (amount < 0) amount = 0; if (amount > 1) amount = 1;
  if (!st.started) { st.started = true; st.dir = rnd01(st.rng) < 0.5 ? -1.0 : 1.0; }
  if (amount < 0.001) {                       // knob at zero: ease back to the chosen colour
    st.offset *= exp(-dt / 1.0);
    if (fabs(st.offset) < 0.0005) st.offset = 0.0;
    st.acc = 0.0;
    return st.offset;
  }
  st.acc += dt;
  while (st.acc >= DRIFT_TICK_S) {
    st.acc -= DRIFT_TICK_S;
    double rate = DRIFT_HUE_PER_SEC * DRIFT_SPEED_MULT[speed];
    double step = rate * DRIFT_TICK_S * (0.8 + 0.4 * rnd01(st.rng));
    if (step > amount * 0.5) step = amount * 0.5;
    st.offset += step * st.dir;
    if (fabs(st.offset) >= amount) { st.offset = st.offset > 0 ? amount : -amount; st.dir = -st.dir; }
  }
  return st.offset;
}

Rgb hue_shift(int r, int g, int b, double offset, bool force) {
  double h, s, v;
  rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0, h, s, v);
  if (s == 0.0 || (offset == 0.0 && !force)) return Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b};
  double nr, ng, nb;
  hsv_to_rgb(pymod(h + offset, 1.0), s, v, nr, ng, nb);
  return Rgb{(uint8_t)(int)(nr * 255), (uint8_t)(int)(ng * 255), (uint8_t)(int)(nb * 255)};
}

// ======================= Layers, Core, Heartbeat, Split (bulbs, steady state) =======================
static const double SPEED_WAVE[4] = {8.0, 4.0, 2.0, 1.0};

// ---- Layers (rows take turns going out from the stage front; one row is all front) ----
void layers_step(LayersState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out) {
  int n = sg.n;
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  st.t += dt;
  st.wave_ph += dt / (beat_s * SPEED_WAVE[speed] * 2.0);
  const real beats = turns(st.t / beat_s, 32.0), wave_ph = turns(st.wave_ph);   // the rows trade every 16 beats, so 32 is a full round
  double h, sat; hold_hue(r, g, b, st.t, drift, 32.0, h, sat);
  Rgb cols[2] = {hue_rgb(h, sat, 1), hue_rgb(pymod(h + 0.5, 1.0), sat, 1)};
  for (int i = 0; i < n; i++) {
    int d = sg.band[i] - sg.front_band; if (d < 0) d = -d;
    real local = beats - d;                                      // the trade rolls outward a row a beat
    real swaps = floor(local / 16.0_r);
    real into = (local - swaps * 16.0_r) / 6.0_r;
    long sw = d + (long)swaps; sw = ((sw % 2) + 2) % 2;
    Rgb nw = cols[sw], old = cols[1 - sw];
    real way = d % 2 == 0 ? 1.0_r : -1.0_r;                      // neighbouring rows wave opposite ways
    const bool rope = sg.pieces(i) > 1; const real u = sg.u[i];
    real w = 0.5_r + 0.5_r * sin(TAU_R * (sg.ux[i] * 1.2_r + (rope ? u * 0.6_r : 0.0_r) - way * wave_ph));
    real lv = 0.45_r + (1.0_r - 0.45_r) * w;
    if (!rope) { out[i] = crossfade_rgb(old, nw, smooth01(into), lv); continue; }
    if (into >= 1) { out[i] = crossfade_rgb(old, nw, 1, lv); continue; }
    const real head = 1.0_r + 0.15_r - into * (1.0_r + 2.0_r * 0.15_r), behind = u - head;      // on a strip the trade runs in from its outer end, with a glow behind it
    if (behind >= -0.15_r) lv = lv + (1.0_r - lv) * exp(-fmax(0.0_r, behind) / 0.3_r) * smooth01((behind + 0.15_r) / 0.15_r);
    out[i] = crossfade_rgb(old, nw, smooth01(behind / (2.0_r * 0.15_r) + 0.5_r), lv);
  }
}

// ---- Core (Stage::core says how far outside the middle each light is) ----
static real core_swell(real since) {
  since = pymod(since, 1);
  if (since < 0.25_r) return smooth01(since / 0.25_r);
  if (since < 0.25_r + 0.6_r) return 0.5_r + 0.5_r * cos(PI_R * (since - 0.25_r) / 0.6_r);
  return 0;
}
void core_step(CoreState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out) {
  int n = sg.n;
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  st.t += dt;
  double beats = st.t / beat_s;
  const real f = (real)pymod(beats / SPEED_BEATS[speed], 1.0);
  double hd, sd; hold_hue(r, g, b, st.t, drift, 32.0, hd, sd); const real h = (real)hd, sat = (real)sd;
  Rgb core = hue_rgb(hd, sd, 1), outer = hue_rgb(pymod(hd + 0.5, 1.0), sd, 1);
  for (int i = 0; i < n; i++) {
    int d = sg.core[i]; const real lag = sg.u[i] * 0.15_r;         // the swell runs outward along a strip
    if (d == 0) { out[i] = hue_rgb(h, sat, 0.9_r + 0.1_r * core_swell(f - lag)); continue; }
    real w = core_swell(f - 0.15_r * (d - 1) - lag);
    out[i] = crossfade_rgb(outer, core, w, 0.8_r + (1.0_r - 0.8_r) * w);
  }
}

// ---- Heartbeat ----
static const double HB_STRIDE[4] = {8.0, 4.0, 2.0, 1.0};
template <class I> static void hb_shuffle(uint32_t &rng, I *a, int n) {
  for (int i = n - 1; i >= 1; i--) { int j = (int)(rnd01(rng) * (i + 1)); I t = a[i]; a[i] = a[j]; a[j] = t; }
}
static void hb_stage_sizes(HeartbeatState &st, HeartbeatState::Deck &q) {
  int n = q.n_pairs, base = n / 3, rem = n % 3;
  for (int k = 0; k < 3; k++) q.sizes[k] = base + (k < rem ? 1 : 0);
  hb_shuffle(st.rng, q.sizes, 3);
}
static void hb_fall_env(real el, real decay_s, real &vmix, real &cmix) {
  if (decay_s <= 0) { vmix = cmix = 0; return; }
  real e = fmin(1.0_r, fmax(0.0_r, el / decay_s));
  auto fall = [&](real hold) { if (e <= hold) return 1.0_r; real f = 1.0_r - (e - hold) / (1.0_r - hold); return f * f * (3 - 2 * f); };
  vmix = fall(0.50_r); cmix = fall(0.80_r);
}
// How bright piece k of n is while a strip's pulse runs from its middle out to both ends in `travel` seconds (_hb_pulse)
static real hb_pulse(int k, int n, real el, real travel) {
  const real sigma = fmax(3.0_r, n / 5.0_r), c = (n - 1) / 2.0_r; real p = fmin(1.0_r, fmax(0.0_r, el / travel));
  p = 1.0_r - (1.0_r - p) * (1.0_r - p);
  const real reach = (c + 2.5_r * sigma) * p, d = fmin(fabs(k - (c - reach)), fabs(k - (c + reach))) / sigma;
  return exp(-d * d);
}
void heartbeat_step(HeartbeatState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out) {
  static const double TRAVEL[4] = {14.0, 7.0, 3.5, 1.75};
  const int n = sg.cells;
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  if (n <= 0) return;
  if (!st.init) {
    st.init = true;
    for (int i = 0; i < n; i++) { st.hue_unit[i] = sg.on[i] ? (real)(-1.0 + 2.0 * rnd01(st.rng)) : 0.0_r; st.has_hsv[i] = false; st.fire_t[i] = -1.0; st.in_cluster[i] = false; }
    // mirror pairs inside each row: outermost two, then the next two in; a lone middle light is a pair of its own. Single lights and strips take turns apart.
    for (int kind = 0; kind < 2; kind++) {
      auto &q = st.deck[kind]; q.n_pairs = 0;
      for (int w = 0; w < sg.rows; w++) {
        int a, e; sg.cell_span(w, a, e);
        int row[STAGE_CELLS], m = 0;
        for (int i = a; i < e; i++) if (sg.on[i] && sg.strip(i) == (kind == 1)) row[m++] = i;
        int lo = 0, hi = m - 1;
        while (lo < hi) { q.pa[q.n_pairs] = (int8_t)row[lo]; q.pb[q.n_pairs] = (int8_t)row[hi]; q.n_pairs++; lo++; hi--; }
        if (lo == hi) { q.pa[q.n_pairs] = (int8_t)row[lo]; q.pb[q.n_pairs] = -1; q.n_pairs++; }
      }
      for (int i = 0; i < q.n_pairs; i++) { q.order[i] = (int8_t)i; q.prev[i] = false; }
      q.pos = q.stage = 0;
      if (q.n_pairs) { hb_shuffle(st.rng, q.order, q.n_pairs); hb_stage_sizes(st, q); }
    }
    st.cur_bi = -1;
  }
  st.t += dt;
  double stride_s = beat_s * HB_STRIDE[speed];
  double decay_s = fmax(0.05, stride_s * 0.92);
  long bi = pyfloordiv(st.t, stride_s);
  if (bi != st.cur_bi) {
    st.cur_bi = bi;
    for (int i = 0; i < n; i++) st.in_cluster[i] = false;
    for (int kind = 0; kind < 2; kind++) {                             // deal one stage of mirror pairs
      auto &q = st.deck[kind]; if (!q.n_pairs) continue;
      if (q.stage >= 3) {
        hb_shuffle(st.rng, q.order, q.n_pairs);
        q.pos = 0; q.stage = 0;
        hb_stage_sizes(st, q);
        int head = q.sizes[0], swap_from = head;
        for (int i = 0; i < head && i < q.n_pairs; i++) {
          if (!q.prev[q.order[i]]) continue;
          while (swap_from < q.n_pairs && q.prev[q.order[swap_from]]) swap_from++;
          if (swap_from >= q.n_pairs) break;
          int8_t t = q.order[i]; q.order[i] = q.order[swap_from]; q.order[swap_from] = t;
          swap_from++;
        }
      }
      const int take = q.sizes[q.stage++], from = q.pos; q.pos += take;
      for (int i = 0; i < q.n_pairs; i++) q.prev[i] = false;
      for (int k = from; k < from + take && k < q.n_pairs; k++) {
        const int p = q.order[k]; q.prev[p] = true; st.in_cluster[q.pa[p]] = true;
        if (q.pb[p] >= 0) st.in_cluster[q.pb[p]] = true;
      }
    }
    double beat_ofs = -1.0 + 2.0 * rnd01(st.rng);
    for (int u = 0; u < n; u++) if (st.in_cluster[u]) { st.hue_unit[u] = (real)beat_ofs; st.has_hsv[u] = false; st.fire_t[u] = st.t; }
  }
  real h, s, v; rgb_to_hsv(r / 255.0_r, g / 255.0_r, b / 255.0_r, h, s, v);
  double breathe = 0.5 + 0.5 * sin(2 * M_PI * st.t / 4.0);
  const real floor_frac = (real)(0.15 + (0.35 - 0.15) * breathe);
  const real hue_variance = (real)(0.03 + fmax(0.0, fmin(1.0, drift)) * (0.30 - 0.03));
  for (int u = 0; u < n; u++) {
    if (!st.has_hsv[u]) { st.uh[u] = pymod(h + st.hue_unit[u] * hue_variance, 1); st.us[u] = s; st.uv[u] = v; st.has_hsv[u] = true; }
    real bc[3], ac[3]; Rgb *o = out + sg.first[u]; const int K = sg.count[u];
    hsv_to_rgb(st.uh[u], st.us[u], st.uv[u], bc[0], bc[1], bc[2]);
    hsv_to_rgb(pymod(st.uh[u] + 0.5_r, 1), st.us[u], st.uv[u], ac[0], ac[1], ac[2]);
    const double el = st.fire_t[u] < 0 ? 0.0 : st.t - st.fire_t[u];
    if (K > 1 && st.fire_t[u] >= 0 && el < TRAVEL[speed]) {
      for (int k = 0; k < K; k++) {
        const real p = hb_pulse(k, K, (real)el, (real)TRAVEL[speed]), x = floor_frac + (1.0_r - floor_frac) * p;
        auto ch = [&](int j) { return (uint8_t)(int)((bc[j] + (ac[j] - bc[j]) * p) * 255 * x); };
        o[k] = Rgb{ch(0), ch(1), ch(2)};
      }
      continue;
    }
    if (!st.in_cluster[u]) o[0] = Rgb{(uint8_t)(int)(bc[0] * 255 * floor_frac), (uint8_t)(int)(bc[1] * 255 * floor_frac), (uint8_t)(int)(bc[2] * 255 * floor_frac)};
    else {
      real vm, cm; hb_fall_env((real)el, (real)decay_s, vm, cm);
      real x = floor_frac + (1.0_r - floor_frac) * vm;
      real cr = (bc[0] + (ac[0] - bc[0]) * cm) * 255, cg = (bc[1] + (ac[1] - bc[1]) * cm) * 255, cb = (bc[2] + (ac[2] - bc[2]) * cm) * 255;
      o[0] = Rgb{(uint8_t)(int)(cr * x), (uint8_t)(int)(cg * x), (uint8_t)(int)(cb * x)};
    }
    for (int k = 1; k < K; k++) o[k] = o[0];
  }
}

// ---- Split (a wipe that snakes through the rows and back; a bulb costs 10 steps) ----
static const double SPEED_SPLIT[4] = {2.0, 1.0, 0.5, 0.25};
// Way k (0..3) through the stage: every place, or only the first one. Returns the first. With a strip in the rig empty squares are left out,
// without one they take their turn (_split_corner_track does the same).
static int split_track(const Stage &sg, int k, int16_t *o) {
  int at = 0, head = -1;
  for (int q = 0; q < sg.rows; q++) {
    int row = q, a, b; bool fwd = true;
    if (sg.multi) { row = k < 2 ? q : sg.rows - 1 - q; fwd = (q % 2 == 0) != (k % 2 == 1); }
    else if (sg.two) { row = (k < 2) != (q == 1) ? 1 : 0; fwd = (k % 2 == 0) != (q == 1); }
    else fwd = k == 0;
    sg.row_span(row, a, b);
    for (int i = 0; i < b - a; i++) {
      const int p = fwd ? a + i : b - 1 - i; if (sg.nstrips && !sg.live[p]) continue;
      if (head < 0) { head = p; if (!o) return head; }
      if (o) o[at++] = (int16_t)p;
    }
  }
  return head;
}
static void split_pick_track(SplitState &st, const Stage &sg, bool have_prev) {   // _split_corner_track: never starts at the same corner twice
  const int nt = sg.multi || sg.two ? 4 : 2; int cand[4], nc = 0;
  if (have_prev) for (int k = 0; k < nt; k++) if (split_track(sg, k, nullptr) != st.track[0]) cand[nc++] = k;
  if (!nc) for (int k = 0; k < nt; k++) cand[nc++] = k;
  int k = (int)(rnd01(st.rng) * nc); if (k >= nc) k = nc - 1;
  split_track(sg, cand[k], st.track);
}
static double split_cost(const Stage &sg, int i) { return sg.pieces(i) > 1 ? 1.0 : 10.0; }      // SPLIT_BULB_STEP_MULT: a single light holds the wipe ten times as long as a piece
// Sparkles on the strips: about 18 % of the pieces on each side of the wipe. side: 1 = the pale side, 2 = the coloured one, 0 = no sparkles there.
static void split_sparks(SplitState &st, const uint8_t *side, int n, double on_s) {
  int lit[2] = {0, 0}, room[2] = {0, 0};
  for (int k = 0; k < n; k++) {
    const int i = st.track[k];
    if (st.spark[i] && (st.spark_off[i] <= st.t || st.spark[i] != side[i])) st.spark[i] = 0;
    if (st.spark[i]) lit[st.spark[i] - 1]++;
    if (side[i]) room[side[i] - 1]++;
  }
  for (int p = 0; p < 2; p++) {
    const int want = (int)nearbyint(room[p] * 0.18);
    for (int tries = 0; lit[p] < want && tries < n; tries++) {
      if (st.bag_pos[p] >= n) { for (int i = 0; i < n; i++) st.bag[p][i] = st.track[i]; hb_shuffle(st.rng, st.bag[p], n); st.bag_pos[p] = 0; }
      const int i = st.bag[p][st.bag_pos[p]++];
      if (side[i] != p + 1 || st.spark[i]) continue;
      st.spark[i] = (uint8_t)(p + 1); st.spark_on[i] = st.t; st.spark_off[i] = st.t + (0.7 + (1.3 - 0.7) * rnd01(st.rng)) * on_s; st.spark_hue[i] = (real)(-1.0 + 2.0 * rnd01(st.rng)); lit[p]++;
    }
  }
}
// The sparkle that shows at piece i: its own or a neighbour's glow, whichever is brighter. -1 = none.
static int split_glow(const SplitState &st, const Stage &sg, int i, int side, real &best) {
  const int c = sg.cell[i], K = sg.count[c], reach = (int)(K / 42.0 + 1e-9); int who = -1;
  for (int j = i - reach; j <= i + reach; j++) {
    if (j < sg.first[c] || j >= sg.first[c] + K || st.spark[j] != side) continue;
    const real span = (real)(st.spark_off[j] - st.spark_on[j]), x = span > 0 ? (real)(st.t - st.spark_on[j]) / span : 0.0_r;
    real e = x <= 0 || x >= 1 ? 0.0_r : (x < 0.25_r ? x / 0.25_r : (1.0_r - x) / (1.0_r - 0.25_r));
    if (j != i) e *= pow(0.4_r, (j < i ? i - j : j - i) / (K / 42.0_r));
    if (who < 0 || e > best) { best = e; who = j; }
  }
  return who;
}
void split_step(SplitState &st, double dt, double beat_tap, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out) {
  const int n = sg.nstrips ? sg.nlive : sg.n;             // steps in the track
  static const double ON[4] = {6.0, 4.0, 2.4, 1.2};
  static uint8_t side[MAX_LIGHTS];
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  if (n <= 0) return;
  if (!st.init) { st.w_total = 0; for (int i = 0; i < sg.n; i++) if (!sg.nstrips || sg.live[i]) st.w_total += split_cost(sg, i); }
  const double w_total = st.w_total, period = 2.0 * w_total;
  if (!st.init) {
    st.init = true;
    split_pick_track(st, sg, false);
    st.rv = r; st.gv = g; st.bv = b;
    Rgb c = faded_complement(r, g, b);
    for (int i = 0; i < MAX_LIGHTS; i++) {
      st.bulb_sec[i] = c; st.sec_base[i] = Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b};
      st.has_prim[i] = false; st.was_sec[i] = false; st.has_since[i] = false; st.spark[i] = 0;
    }
    st.pos_f = w_total; st.prev_cyc = fmod(st.pos_f, period);
  }
  { const double was = st.t; st.t += dt; if (sg.nstrips) dt = st.t - was; }         // the same rounding as Python's now - last: a sparkle's draw hangs on which piece the edge is on
  double tier = n < 16 ? 1.0 : pow(2.0, floor(log2(n / 8.0)));
  double step_s = fmax(0.03, beat_tap * SPEED_SPLIT[speed] / tier);
  st.pos_f += dt / step_s;
  double cyc = pymod(st.pos_f, period);
  if (cyc < st.prev_cyc) {
    st.rv = r; st.gv = g; st.bv = b;
    for (int i = 0; i < MAX_LIGHTS; i++) st.has_prim[i] = false;
    split_pick_track(st, sg, true);
    cyc = pymod(st.pos_f, period);
  }
  st.prev_cyc = cyc;
  double boundary = cyc <= w_total ? cyc : period - cyc;
  int b_int = 0; double b_at = 0;
  for (double at = 0; b_int < n - 1; b_int++) { at += split_cost(sg, st.track[b_int]); if (at > boundary) break; b_at = at; }      // the place the edge of the wipe is on
  double b_frac = (boundary - b_at) / split_cost(sg, st.track[b_int]); if (b_frac < 0.0) b_frac = 0.0; else if (b_frac > 1.0) b_frac = 1.0;
  const double ramp_s = 4.0 * fmax(0.05, beat_tap); Rgb was{0, 0, 0}, was_c = faded_complement(0, 0, 0);      // the last complement worked out: most lights share it
  const real wt = (real)w_total, cy = (real)cyc, bf = (real)b_frac;
  real ph = 0, ps = 0, pv = 0; const real var = (real)(0.03 + drift * (0.30 - 0.03));
  if (sg.nstrips) {
    for (int j = 0; j < n; j++) side[st.track[j]] = sg.strip(sg.cell[st.track[j]]) && j != b_int ? (j > b_int ? 1 : 2) : 0;
    split_sparks(st, side, n, fmax(0.05, beat_tap) * ON[speed] * 3.0);
    rgb_to_hsv(st.rv / 255.0_r, st.gv / 255.0_r, st.bv / 255.0_r, ph, ps, pv);
  }
  auto blend = [](Rgb a, Rgb z, real e) { return Rgb{(uint8_t)(int)(a.r + (z.r - a.r) * e), (uint8_t)(int)(a.g + (z.g - a.g) * e), (uint8_t)(int)(a.b + (z.b - a.b) * e)}; };
  real cum = 0, next = 0;
  for (int j = 0; j < n; j++) {
    int idx = st.track[j]; const bool rope = sg.pieces(idx) > 1; real env = 0;
    cum = next; next += (real)split_cost(sg, idx);
    bool sec_now = j > b_int;
    if (sec_now && !st.was_sec[idx]) {
      st.has_since[idx] = true; st.since[idx] = st.t;
      st.sec_base[idx] = Rgb{(uint8_t)st.rv, (uint8_t)st.gv, (uint8_t)st.bv};
    }
    st.was_sec[idx] = sec_now;
    if (j < b_int) {
      if (!st.has_prim[idx]) { st.has_prim[idx] = true; st.prim[idx] = Rgb{(uint8_t)st.rv, (uint8_t)st.gv, (uint8_t)st.bv}; }
      Rgb pr = st.prim[idx];
      real remaining = wt - cum;
      if (remaining > 0) { out[idx] = slot_env(pr.r, pr.g, pr.b, 1.0_r - (cy - cum) / (2.0_r * remaining), 1); if (rope && split_glow(st, sg, idx, 2, env) >= 0) out[idx] = blend(out[idx], Rgb{255, 255, 255}, env); }
      else out[idx] = pr;
      if (pr.r != was.r || pr.g != was.g || pr.b != was.b) { was = pr; was_c = faded_complement(pr.r, pr.g, pr.b); }
      st.bulb_sec[idx] = was_c;
      st.sec_base[idx] = pr;
      continue;
    }
    if (j == b_int) {
      if (cyc <= w_total) { st.has_prim[idx] = true; st.prim[idx] = Rgb{(uint8_t)st.rv, (uint8_t)st.gv, (uint8_t)st.bv}; }
      Rgb e = st.has_prim[idx] ? st.prim[idx] : Rgb{(uint8_t)st.rv, (uint8_t)st.gv, (uint8_t)st.bv};
      Rgb s_ = st.bulb_sec[idx];
      out[idx] = Rgb{(uint8_t)(int)(s_.r + (e.r - s_.r) * bf), (uint8_t)(int)(s_.g + (e.g - s_.g) * bf), (uint8_t)(int)(s_.b + (e.b - s_.b) * bf)};
      continue;
    }
    if (st.has_since[idx]) {
      const double age = st.t - st.since[idx];                   // in double: the last step before the end is the one that stays
      if (age < ramp_s) { Rgb bs = st.sec_base[idx]; st.bulb_sec[idx] = faded_complement(bs.r, bs.g, bs.b, 0.15_r + (0.40_r - 0.15_r) * (real)(age / ramp_s)); }
      else st.has_since[idx] = false;
    }
    out[idx] = st.bulb_sec[idx]; int who;
    if (rope && (who = split_glow(st, sg, idx, 1, env)) >= 0) {
      real a, c, d; hsv_to_rgb(hue_add(hue_add(ph, 0.5_r), st.spark_hue[who] * var), ps, 1, a, c, d);
      out[idx] = blend(out[idx], Rgb{(uint8_t)(int)(a * 255), (uint8_t)(int)(c * 255), (uint8_t)(int)(d * 255)}, env * 0.5_r);
    }
  }
}

// ---- Scene fade ----
double fade_seconds(int scene, double beat_s) {
  if ((scene >= 9 && scene <= 11) || scene == 24 || scene == 25 || scene == 30 || scene == 31) return 0.0;   // Strobe, All, Everywhere, Siren, Lightsabers, Hollywood, Disco Ball: a hard cut
  if (scene == 18 || scene == 27) return 2.0;          // Sparkle and Chase melt in over CHASE_SPARKLE_BLEND_S
  return scene == 1 ? 2.0 : fmax(0.2, 2.0 * beat_s);   // PULSE_ENTRY_FADE_S, else _crossfade_in(beats=2.0)
}
static Rgb hsv_lerp(Rgb a, Rgb b, real f) {          // _hsv_lerp_rgb, rounded down like int() in _crossfade_in
  real h1, s1, v1, h2, s2, v2, r, g, bl;
  rgb_to_hsv(a.r / 255.0_r, a.g / 255.0_r, a.b / 255.0_r, h1, s1, v1);
  rgb_to_hsv(b.r / 255.0_r, b.g / 255.0_r, b.b / 255.0_r, h2, s2, v2);
  real dh = pymod(h2 - h1 + 0.5_r, 1) - 0.5_r;
  hsv_to_rgb(pymod(h1 + dh * f, 1), s1 + (s2 - s1) * f, v1 + (v2 - v1) * f, r, g, bl);
  return Rgb{(uint8_t)(int)(r * 255), (uint8_t)(int)(g * 255), (uint8_t)(int)(bl * 255)};
}
void SceneFade::reset() {
  for (int i = 0; i < MAX_LIGHTS; i++) last[i] = from[i] = Rgb{0, 0, 0};
  t = dur = 0.0; active = false;
}
void SceneFade::begin(double dur_s) {
  for (int i = 0; i < MAX_LIGHTS; i++) from[i] = last[i];
  t = 0.0; dur = dur_s; active = dur_s > 0.0;
}
void SceneFade::cut(const Rgb *shown, int n) {
  for (int i = 0; i < n && i < MAX_LIGHTS; i++) last[i] = shown[i];
  active = false;
}
void SceneFade::apply(double dt, Rgb *out, int n) {
  if (active) {
    t += dt;
    double frac = t / dur;
    if (frac >= 1.0) active = false;                    // settled: the new frame goes out exactly
    else {
      double e = frac * frac * (3 - 2 * frac);          // smoothstep ease in/out
      for (int i = 0; i < n && i < MAX_LIGHTS; i++) out[i] = hsv_lerp(from[i], out[i], (real)e);
    }
  }
  for (int i = 0; i < n && i < MAX_LIGHTS; i++) last[i] = out[i];
}

// ---- Color ease ----
double color_fade_seconds(int scene) { return (scene == 1 || scene == 7 || scene == 12 || scene == 17) ? 2.0 : 0.35; }
Rgb ColorEase::step(double dt, Rgb want, double fade_s) {
  if (!init) { snap(want); return shown; }
  if (want.r != target.r || want.g != target.g || want.b != target.b) { from = shown; target = want; t = 0.0; }
  else t += dt;
  double e = t / fade_s;
  if (e >= 1.0) { shown = target; return shown; }
  e = e * e * (3 - 2 * e);   // smoothstep
  shown = Rgb{(uint8_t)(int)(from.r + (target.r - from.r) * e), (uint8_t)(int)(from.g + (target.g - from.g) * e), (uint8_t)(int)(from.b + (target.b - from.b) * e)};
  return shown;
}

// ---- All ----
Rgb all_color(int r, int g, int b, bool held) {
  if (!held) return Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b};
  int top = r > g ? (r > b ? r : b) : (g > b ? g : b);
  if (top <= 0 || top >= 255) return Rgb{(uint8_t)r, (uint8_t)g, (uint8_t)b};
  double k = 255.0 / top;
  auto sc = [&](int c) { long v = (long)nearbyint(c * k); return (uint8_t)(v > 255 ? 255 : v); };   // Python round(): halves go to even
  return Rgb{sc(r), sc(g), sc(b)};
}

// ---- Everywhere ----
static const double EVERYWHERE_FLASH_S = 0.1, LOCATION_REST_MIN = 0.04;
static const double SPEED_EVERYWHERE[4] = {2, 1, 0.5, 0.25};
static Stage::Zone ew_loc(const Stage &sg, int seq) {
  static const Stage::Zone ONE[8] = {Stage::LEFT, Stage::RIGHT, Stage::FRONT, Stage::CENTER, Stage::RIGHT, Stage::LEFT, Stage::FRONT, Stage::CENTER};
  static const Stage::Zone TWO[10] = {Stage::LEFT, Stage::RIGHT, Stage::FRONT, Stage::BACK, Stage::CENTER, Stage::RIGHT, Stage::LEFT, Stage::BACK, Stage::FRONT, Stage::CENTER};
  return sg.has_back() ? TWO[seq % 10] : ONE[seq % 8];
}
int everywhere_zone(const EverywhereState &st, const Stage &sg) { return ew_loc(sg, st.seq > 0 ? st.seq - 1 : 0); }
static void ew_highlight(int r, int g, int b, int *o) {   // _highlight_color: hue kept, brightest channel to 255
  int m = r > g ? (r > b ? r : b) : (g > b ? g : b);
  if (m <= 0) { o[0] = 255; o[1] = 196; o[2] = 137; return; }   // nothing to scale: warm white (HIGHLIGHT_BULB_WARM_WHITE)
  double scale = 255.0 / m;
  o[0] = (int)(r * scale); o[1] = (int)(g * scale); o[2] = (int)(b * scale);
}
void everywhere_step(EverywhereState &st, double dt, double beat_s, int speed, int r, int g, int b, const Stage &sg, Rgb *out) {
  int n = sg.cells;                                      // a strip is one light here
  if (speed < 0) speed = 0; if (speed > 3) speed = 3;
  double interval = fmax(0.05, beat_s * SPEED_EVERYWHERE[speed]);
  if (!st.init) {
    st.init = true; st.t = 0.0; st.switch_t = 0.0; st.seq = 1;
    st.held[0] = r; st.held[1] = g; st.held[2] = b;
    ew_highlight(r, g, b, st.flash);
    sg.zone(ew_loc(sg, 0), st.lit);
    for (int i = 0; i < n; i++) {
      if (st.lit[i]) st.cell[i] = Rgb{(uint8_t)st.flash[0], (uint8_t)st.flash[1], (uint8_t)st.flash[2]};
      else st.cell[i] = Rgb{(uint8_t)(int)(r * LOCATION_REST_MIN), (uint8_t)(int)(g * LOCATION_REST_MIN), (uint8_t)(int)(b * LOCATION_REST_MIN)};
    }
    st.last_tick = 0;
  } else st.t += dt;
  long tick = (long)floor(st.t / interval);
  double since = st.t - st.switch_t;
  int p[3];
  if (since < EVERYWHERE_FLASH_S) {
    double e = since / EVERYWHERE_FLASH_S; e = e * e * (3 - 2 * e);
    for (int k = 0; k < 3; k++) p[k] = (int)(st.flash[k] + (st.held[k] - st.flash[k]) * e);
  } else for (int k = 0; k < 3; k++) p[k] = st.held[k];
  for (int i = 0; i < n; i++) if (st.lit[i]) st.cell[i] = Rgb{(uint8_t)p[0], (uint8_t)p[1], (uint8_t)p[2]};
  if (tick != st.last_tick) {          // switch to the next zone
    st.last_tick = tick;
    bool next[STAGE_CELLS];
    sg.zone(ew_loc(sg, st.seq), next);
    st.seq++;
    Rgb dim{(uint8_t)(int)(st.held[0] * LOCATION_REST_MIN), (uint8_t)(int)(st.held[1] * LOCATION_REST_MIN), (uint8_t)(int)(st.held[2] * LOCATION_REST_MIN)};   // the outgoing zone dims at the hue it just held
    st.held[0] = r; st.held[1] = g; st.held[2] = b;
    ew_highlight(r, g, b, st.flash);
    st.switch_t = st.t;
    for (int i = 0; i < n; i++) {
      if (next[i]) st.cell[i] = Rgb{(uint8_t)st.flash[0], (uint8_t)st.flash[1], (uint8_t)st.flash[2]};
      else if (st.lit[i]) st.cell[i] = dim;
    }
    for (int i = 0; i < n; i++) st.lit[i] = next[i];
  }
  for (int i = 0; i < sg.n; i++) out[i] = st.cell[sg.cell[i]];
}

}  // namespace scenes
