// Colour and timing arithmetic every scene shares, step for step what Python (colorsys, int(), %) does.
#pragma once
#include <math.h>
#include <cmath>
#include <stdint.h>
#include "scenes.h"

namespace scenes {

using std::fmod; using std::fmax; using std::fmin; using std::fabs; using std::floor; using std::ceil; using std::sqrt; using std::sin; using std::cos;
using std::exp; using std::pow; using std::hypot; using std::log; using std::atan2; using std::nearbyint;      // the float versions, when given floats
static const real PI_R = (real)M_PI, TAU_R = (real)(2 * M_PI);
template <class T> struct num_as { typedef T type; };       // the first argument alone says which precision a helper works in
template <class T> using As = typename num_as<T>::type;

template <class T> static inline T pymod(T a, As<T> m) { T r = fmod(a, m); if (r < 0) r += m; return r; }
static inline double pymod(int a, double m) { return pymod((double)a, m); }
// A phase about to go into something that repeats every `n` turns, small enough for a float to hold it well. In double nothing is lost, so nothing is done.
static inline real turns(double phase, double n = 1.0) {
#ifdef PLUG_SINGLE
  return (real)pymod(phase, n);
#else
  (void)n; return phase;
#endif
}
// Python's a // b for floats (exact: built from fmod, not from a rounded a/b), as the engine's _beat_index uses.
static inline long pyfloordiv(double a, double b) {
  double mod = fmod(a, b), div = (a - mod) / b;
  if (mod != 0.0 && ((b < 0) != (mod < 0))) { mod += b; div -= 1.0; }
  double fl = floor(div);
  if (div - fl > 0.5) fl += 1.0;
  return (long)fl;
}

// ---- colorsys, same arithmetic as Python's ----
template <class T> static inline void rgb_to_hsv(T r, As<T> g, As<T> b, T &h, T &s, T &v) {
  T maxc = fmax(r, fmax(g, b)), minc = fmin(r, fmin(g, b));
  v = maxc;
  if (minc == maxc) { h = 0; s = 0; return; }
  T span = maxc - minc;
  s = span / maxc;
  T rc = (maxc - r) / span, gc = (maxc - g) / span, bc = (maxc - b) / span;
  if (r == maxc) h = bc - gc;
  else if (g == maxc) h = T(2) + rc - bc;
  else h = T(4) + gc - rc;
  h = pymod(h / T(6), T(1));
}
template <class T> static inline void hsv_to_rgb(T h, As<T> s, As<T> v, T &r, T &g, T &b) {
  if (s == 0) { r = g = b = v; return; }
  int i = (int)(h * T(6));
  T f = h * T(6) - i;
  T p = v * (T(1) - s), q = v * (T(1) - s * f), t = v * (T(1) - s * (T(1) - f));
  i %= 6;
  switch (i) {
    case 0: r = v; g = t; b = p; break;
    case 1: r = q; g = v; b = p; break;
    case 2: r = p; g = v; b = t; break;
    case 3: r = p; g = q; b = v; break;
    case 4: r = t; g = p; b = v; break;
    default: r = v; g = p; b = q; break;
  }
}

static inline double rnd01(uint32_t &s) { s ^= s << 13; s ^= s >> 17; s ^= s << 5; return (s >> 8) / 16777216.0; }
// Shared helpers. hold_hue is _hold_hue: the colour's hue walked round the wheel by drift (a full wheel per cycle_s at drift 1).
template <class T> static inline void hold_hue(int r, int g, int b, double t, double drift, double cycle_s, T &h, T &s) {
  double hh, ss, v;                                  // once a frame, and t runs all night: double
  rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0, hh, ss, v);
  h = (T)pymod(hh + t * drift / cycle_s, 1.0);
  s = (T)ss;
  if (!(r || g || b)) s = 1;
}
template <class T> static inline Rgb hue_rgb(T h, As<T> s, As<T> v) {   // _hue_rgb
  T fr, fg, fb; hsv_to_rgb(pymod(h, T(1)), s, v, fr, fg, fb);
  return Rgb{(uint8_t)(int)(fr * 255), (uint8_t)(int)(fg * 255), (uint8_t)(int)(fb * 255)};
}
template <class T> static inline T smooth01(T x) { x = x < 0 ? T(0) : (x > 1 ? T(1) : x); return x * x * (T(3) - T(2) * x); }
static inline Rgb crossfade_rgb(Rgb a, Rgb b, real e, real lv) {   // _crossfade_rgb, LAYERS_MID_LV 0.8
  real c[3] = {a.r + (b.r - a.r) * e, a.g + (b.g - a.g) * e, a.b + (b.b - a.b) * e};
  real m = fmax(c[0], fmax(c[1], c[2])); if (m == 0) m = 1;
  real want = 255.0_r * lv * (1.0_r - (real)(1.0 - 0.8) * sin(PI_R * e));
  auto ch = [&](real x) { real v = x * want / m; return (uint8_t)(int)(v > 255.0_r ? 255.0_r : v); };
  return Rgb{ch(c[0]), ch(c[1]), ch(c[2])};
}
// hue_add: Stage Lighting's hue wheel is a plain one (WARM_WHEEL is the identity).
template <class T> static inline T hue_add(T h, As<T> d) { return pymod(h + d, T(1)); }

}  // namespace scenes
