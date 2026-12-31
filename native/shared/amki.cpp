#include "amki.h"
#include <math.h>
#include "scene_math.h"

namespace scenes {
static const double FADE = 2.0, OFF = 1.5, ON = 2.75, GATE_S = 0.3, BREATHE_S = 16.0, SLOW[4] = {3.0, 2.0, 1.5, 1.0}, HB_STRIDE[4] = {8, 4, 2, 1};
static double breath(double u) {
  const double t = u * (2.0 * FADE + OFF + ON);
  if (t < FADE) return 1.0 - smooth01(t / FADE);
  if (t < FADE + OFF) return 0.0;
  if (t < 2.0 * FADE + OFF) return smooth01((t - FADE - OFF) / FADE);
  return 1.0;
}
static uint8_t laser_dmx(double v) { if (v < 0.02) return 0; v = fmin(1.0, v); return (uint8_t)nearbyint(40 + (255 - 40) * (1.0 - (1.0 - v) * (1.0 - v))); }
void Amki::tick(const AmkiIn &in) {
  const int sp = in.speed < 0 ? 0 : in.speed > 3 ? 3 : in.speed, sc = in.scene;
  gate_ += (((in.swivel_lasers || in.big_lasers) && in.lasers ? 1.0 : 0.0) - gate_) * fmin(1.0, in.dt / GATE_S);
  ph_ = pymod(ph_ + in.dt / ((2.0 * FADE + OFF + ON) * SLOW[sp]), 1.0);
  double lv[4]; for (int k = 0; k < 4; k++) lv[k] = breath(pymod(ph_ + k / 4.0, 1.0)) * gate_;
  if (sc != scene_) { scene_ = sc; t0_ = in.now; }
  motor_ = (uint8_t)nearbyint(26 + (50 - 26) * (0.5 + 0.5 * cos(2.0 * M_PI * (in.now - t0_) / BREATHE_S)));
  led_ = !(sc == 2 || sc == 27 || sc == 21 || sc == 17 || sc == 18 || sc == 23 || sc == 20);      // Stage Lighting's DARK row
  if (sc == 7) {                                                 // Heartbeat: lasers and LEDs take turns
    const double beat = fmax(0.25, fmin(2.0, in.beat_s)), f = pymod(in.grid_t / (beat * HB_STRIDE[sp]), 1.0);
    for (double &v : lv) v = in.lasers && 0.55 <= f && f < 0.95 ? 1.0 : 0.0;
    led_ = f < 0.45;
  }
  for (int k = 0; k < 4; k++) laser_[k] = in.lasers ? laser_dmx(lv[k]) : 0;
}
void Amki::write(uint8_t *at) const {
  at[0] = 0; at[1] = laser_[0]; at[2] = laser_[2]; at[3] = laser_[1]; at[4] = laser_[3]; at[5] = motor_; at[6] = 255;
  if (!led_) at[7] = at[8] = at[9] = 0;
}
}  // namespace scenes
