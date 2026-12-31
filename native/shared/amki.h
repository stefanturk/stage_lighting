// The AMKI "15 Eyes" laser background: four lasers that breathe in turn, UV LEDs, a laser motor, and RGB LEDs painted like a par.
// A port of Stage Lighting's HeadMotion._tick_amki, checked against it by test_heads.cpp.
// Its lasers play with the swivels' lasers and in every scene that has the big standalone lasers on. With "lasers" off in the settings they are always 0.
#pragma once
#include <stdint.h>
#include "scenes.h"

namespace scenes {

struct AmkiIn {
  double now, dt; int scene, speed;
  double beat_s, grid_t;               // as in HeadIn
  bool lasers = false;                 // the lasers switch
  bool swivel_lasers = false;          // a swivel's laser is on right now (Heads::lasering)
  bool big_lasers = false;             // big_laser_scene(scene), also with no big laser connected; false while lights are being found
};
class Amki {
 public:
  void tick(const AmkiIn &in);
  void write(uint8_t *at) const;       // `at` = its first channel in the DMX buffer: mode, lasers, motor, UV; the LEDs are the caller's, dark unless led()
  bool led() const { return led_; }    // the LEDs follow the scene now (dark scenes: lasers and UV only)
 private:
  double gate_ = 0, ph_ = 0, t0_ = 0; int scene_ = -1; bool led_ = true;
  uint8_t laser_[4] = {0, 0, 0, 0}, motor_ = 0;      // red left, green, red right, blue
};

}  // namespace scenes
