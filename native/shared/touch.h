// Fingers on the lights. Pure C++, tested without lights (test_touch.cpp). Two things, both from Stage Lighting (parts/16 _highlight_blend, _tapchase_*):
//  * a light held on the page's stage goes to full white (0.4 s in, 0.4 s back), over any scene and in Off;
//    On a strip the white runs out from its plug, and runs off the end when let go (_strip_roll);
//  * holding the scene that already plays runs a comet along the lights, one light per half beat. Strobe and Everywhere strobe instead
//    (Strobe gets both).
#pragma once
#include "scenes.h"

namespace scenes {

class TouchLights {
 public:
  void reset() { for (int i = 0; i < STAGE_CELLS; i++) mode_[i] = 0; for (Roll &r : roll_) r.cell = -1; }
  TouchLights() { reset(); }
  void flash(int cell, Rgb from, const Stage &sg);                          // a comet's hit: straight to `from`, then 0.5 s back to the scene
  // held: bit per light on the map. io: every place as the scene has it, changed in place.
  void apply(double dt, uint64_t held, Rgb white, Rgb *io, const Stage &sg);
  bool busy() const { for (int i = 0; i < STAGE_CELLS; i++) if (mode_[i]) return true; for (const Roll &r : roll_) if (r.cell >= 0) return true; return false; }
 private:
  uint8_t mode_[STAGE_CELLS];                         // 0 nothing, 1 held, 2 going back
  float t_[STAGE_CELLS], dur_[STAGE_CELLS];
  Rgb from_[STAGE_CELLS], shown_[STAGE_CELLS];
  struct Roll { int8_t cell; bool hand; Rgb col; float t, rel; };      // a lit stretch on a strip: its front left the plug t seconds ago, its tail rel seconds ago (under 0: not yet)
  Roll roll_[12];
  void roll(int cell, bool hand, Rgb col);
};

class HoldChase {
 public:
  void start(int scene, bool leftward) { on_ = true; pos_ = 0; half_ = -1; strobes_ = scene == 9 || scene == 11; comets_ = scene != 11; back_ = leftward; open_ = -1; dark_ = false; }
  void stop() { on_ = dark_ = false; }
  bool on() const { return on_; }
  bool dark() const { return on_ && dark_; }               // the black half of the strobe
  void step(double beats, const Stage &sg, Rgb live, TouchLights &t);
 private:
  bool on_ = false, strobes_ = false, comets_ = true, back_ = false, dark_ = false;
  int pos_ = 0; long half_ = -1; int open_ = -1;
};

}  // namespace scenes
