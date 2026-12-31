#include "look.h"
#include <math.h>

namespace scenes {

static const double REF_MIN = 0.05, EASE_S = 3.0;

template <class T> static inline Rgb window(Rgb c, T lo, T hi) {
  const T REF = (T)REF_MIN, ONE = 1;
  if (lo <= 0 && hi >= 1) return c;
  int m = c.r > c.g ? c.r : c.g; if (c.b > m) m = c.b;
  if (m == 0) return c;
  const T ceiling = REF + (ONE - REF) * hi, floor_ = REF + (ONE - REF) * lo, v = m / (T)255;
  T norm = (v - REF) / (ONE - REF); if (norm > 1) norm = 1;
  const T nv = norm < 0 ? floor_ * v / REF : floor_ + (ceiling - floor_) * norm, k = nv * (T)255 / m;
  return Rgb{(uint8_t)(c.r * k), (uint8_t)(c.g * k), (uint8_t)(c.b * k)};
}
Rgb bri_window(Rgb c, double lo, double hi) { return window(c, lo, hi); }
Rgb bri_window_quick(Rgb c, float lo, float hi) { return window(c, lo, hi); }

Rgb warm_white(double t) {
  static const double W[3] = {255, 196, 137};      // HIGHLIGHT_BULB_WARM_WHITE; the cool end is 255, 255, 255
  uint8_t o[3]; for (int i = 0; i < 3; i++) o[i] = (uint8_t)lrint(W[i] + (255 - W[i]) * t);
  return Rgb{o[0], o[1], o[2]};
}

Rgb warm_white_full(double t) {
  const Rgb w = warm_white(t); const int m = w.r > w.g ? (w.r > w.b ? w.r : w.b) : (w.g > w.b ? w.g : w.b); const double k = 255.0 / (m ? m : 255);
  return Rgb{(uint8_t)lrint(w.r * k), (uint8_t)lrint(w.g * k), (uint8_t)lrint(w.b * k)};
}

int front_white_cells(const Stage &sg, bool *in) {
  int n = 0, a = 0, b = 0;
  for (int i = 0; i < sg.cells; i++) in[i] = false;
  sg.cell_span(sg.multi ? sg.front_row() : sg.two ? 1 : 0, a, b);
  for (int i = a; i < b && i < sg.cells; i++) if (sg.on[i] && !sg.strip(i)) { in[i] = true; n++; }
  return n;
}
bool front_white_scene(int scene) { return scene >= 2 && scene != 10 && scene != 30; }

const double *LookEase::step(double dt, const double *want) {
  bool moved = false;
  for (int i = 0; i < N; i++) if (!init_ || want[i] != to_[i]) moved = true;
  if (moved) { for (int i = 0; i < N; i++) { if (!init_) v_[i] = want[i]; from_[i] = v_[i]; to_[i] = want[i]; } t_ = init_ ? 0 : EASE_S; init_ = true; }
  t_ += dt;
  double x = t_ >= EASE_S ? 1 : t_ / EASE_S;
  for (int i = 0; i < N; i++) v_[i] = x >= 1 ? to_[i] : from_[i] + (to_[i] - from_[i]) * x;
  return v_;
}

}  // namespace scenes
