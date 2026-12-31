// Hollywood on a rig with no swivels: every light holds Dim's colour while one at a time turns bright white, going round the map like the searchlights.
// A port of Stage Lighting's _hollywood_loop and _hollywood_tour (parts/19), checked against them by test_hollywood.cpp.
#pragma once
#include "scenes.h"

namespace scenes {

// Whose turn follows whose: round the middle of the map, clockwise from the top left; on a single row left to right and back. `skip`: lights that get no turn
// (nullptr = none); empty squares never do. `order` holds 2 * STAGE_CELLS. Returns how many turns there are before it repeats.
int hollywood_tour(const Stage &sg, const bool *skip, uint8_t *order);

class Hollywood {
 public:
  void start() { turn_ = 0; into_ = 0; }
  void step(double dt, int speed, const Stage &sg, const bool *skip, double *white);      // white[light]: 0 = Dim's colour .. 1 = full white
 private:
  uint32_t turn_ = 0; double into_ = 0;
};
Rgb toward_white(Rgb c, double w);

}  // namespace scenes
