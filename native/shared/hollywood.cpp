#include "hollywood.h"
#include <math.h>

namespace scenes {
static const double STEP_S[4] = {1.5, 1.0, 0.75, 0.5}, IN_S = 0.12, OUT_S = 0.3;
static double ease(double u) { u = u < 0 ? 0 : u > 1 ? 1 : u; return u * u * (3 - 2 * u); }

int hollywood_tour(const Stage &sg, const bool *skip, uint8_t *order) {
  int n = 0; bool one = true; double at[STAGE_CELLS], far[STAGE_CELLS];
  const int nr = sg.multi ? sg.rows : sg.two ? 2 : 1;
  for (int c = 0; c < sg.cells; c++) {
    if (!sg.on[c] || (skip && skip[c])) continue;
    int a, b; sg.cell_span(sg.cy[c], a, b); const int nc = sg.multi ? sg.cols : b - a;
    const double x = nc > 1 ? 2.0 * sg.cx[c] / (nc - 1) - 1 : 0, y = nr > 1 ? 2.0 * sg.cy[c] / (nr - 1) - 1 : 0;
    double g = fmod(atan2(y, x) - atan2(-1.0, -1.0) + 4 * M_PI, 2 * M_PI); if (g > 2 * M_PI - 1e-6) g = 0;
    at[c] = g; far[c] = hypot(x, y); if (n && sg.cy[c] != sg.cy[order[0]]) one = false;
    order[n++] = c;
  }
  auto before = [&](int p, int q) {
    if (one) return sg.cx[p] < sg.cx[q];
    if (fabs(at[p] - at[q]) > 1e-6) return at[p] < at[q];
    if (fabs(far[p] - far[q]) > 1e-9) return far[p] > far[q];
    return p < q;
  };
  for (int i = 1; i < n; i++) { const uint8_t v = order[i]; int j = i; for (; j > 0 && before(v, order[j - 1]); j--) order[j] = order[j - 1]; order[j] = v; }
  if (one) for (int i = n - 2; i > 0; i--) order[2 * n - 2 - i] = order[i];
  return one && n > 2 ? 2 * n - 2 : n;
}
void Hollywood::step(double dt, int speed, const Stage &sg, const bool *skip, double *white) {
  for (int c = 0; c < sg.cells; c++) white[c] = 0;
  uint8_t order[2 * STAGE_CELLS]; const int n = hollywood_tour(sg, skip, order); if (!n) return;
  const double step = STEP_S[speed < 0 ? 0 : speed > 3 ? 3 : speed];
  for (into_ += dt; into_ >= step; into_ -= step) turn_++;
  white[order[turn_ % n]] = ease(into_ / IN_S);
  if (turn_) { double &w = white[order[(turn_ - 1) % n]]; w = fmax(w, 1 - ease(into_ / OUT_S)); }
}
Rgb toward_white(Rgb c, double w) {
  auto f = [w](int v) { return (uint8_t)nearbyint(v + (255 - v) * w); };
  return Rgb{f(c.r), f(c.g), f(c.b)};
}
}  // namespace scenes
