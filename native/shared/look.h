// What happens to a scene's colours after the scene: the min/max brightness window, white warmth and Front White. Pure C++, tested without lights
// (test_look.cpp against Stage Lighting's own _bri_apply and _warm_white, parts/16 and 17).
#pragma once
#include "scenes.h"

namespace scenes {

// Squeeze a light's brightness into the window (lo and hi 0..1). 0..1 is "leave it alone". Black stays black. The floor is never under 5 %.
// Stage Lighting lifts anything under 5 % straight to the floor; here that last bit slides up from black, so a fade from dark has no step.
Rgb bri_window(Rgb c, double lo, double hi);
Rgb bri_window_quick(Rgb c, float lo, float hi);         // for the many pieces of a strip: at most one step off

Rgb warm_white_full(double warmth);                // the same white with its strongest colour at 255 (_full_warm_white)
Rgb warm_white(double warmth);                     // 0 = warm like a bulb, 1 = pure white

// Lights that Front White holds: the row the map calls "front" (a single row is called that too, so then it is every light). Returns how many.
// The owner's choice, 2026-12-30. Stage Lighting only does this with 3 or 4 rows.
int front_white_cells(const Stage &sg, bool *in);      // per light on the map. Single lights only, so never a strip
bool front_white_scene(int scene);                 // every scene but Off, Dim, All and Hollywood

// The sliders glide to a new setting in 3 s, in a straight line (BRI_EASE_S).
class LookEase {
 public:
  static const int N = 13;                          // lowest and highest for pars, hexes, laser swivels, wheel swivels, bulbs, strips, then warmth (0..1)
  const double *step(double dt, const double *want);
 private:
  bool init_ = false;
  double v_[N], from_[N], to_[N], t_ = 0;
};

}  // namespace scenes
