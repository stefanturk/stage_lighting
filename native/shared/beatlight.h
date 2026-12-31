// Beat Light: a flash on the beat on top of whatever scene is playing. Pure C++, tested by test_beatlight.cpp.
// Ported from Stage Lighting: the flash of one light = strip_worker.py _pulse_peak/_pulse_flash/_pulse_blend, the shapes =
// parts/15_engine_color_pulse.py _fire_pulse_* with the PULSE_* numbers in parts/14_engine_strips_field.py (its "bulb" timing; no strips here).
// blend 1 = the scene's own colour, 0 = the full flash. Stage Lighting walks each shape in 55 ms steps (its bulbs need that); here it is smooth.
// Not ported: choosing WHICH beat of the four carries the snare (the plug's ears have no snare channel), so it is every 4th beat of the clock.
#pragma once
#include <stdint.h>
#include "scenes.h"

namespace scenes {

enum BeatStyle { BEAT_SOFT = 0, BEAT_MED = 1, BEAT_HARD = 2, BEAT_REVERSE = 3 };

constexpr Rgb BEAT_WHITE{255, 255, 255};   // Stage Lighting's white with its warmth knob at the default (COOL_WHITE_RGB)
struct BeatTint { double w = 0; double r = 0, g = 0, b = 0; };              // the flash leans w of the way to this colour
BeatTint beat_tint(int scene, Rgb white);                                   // All 25 %, Layers and Ocean 15 % toward white (BEAT_TINT)
// The same with any cap (below 0 = none). A tint with r < 0 leans toward the light's own opposite colour.
Rgb beat_flash_quick(Rgb c, bool capped, float blend, const BeatTint &tint);      // for the many pieces of a strip: at most one step off
Rgb beat_flash_cap(Rgb c, double cap, double blend, const BeatTint &tint);
Rgb beat_flash(Rgb c, bool capped, double blend, const BeatTint &tint);     // capped: at most 5x brighter than the scene has it

// The shapes. t = seconds since the part started, d = depth 0..1 (how sure we are of the beat).
double beat_rise_len(int style, double span_s);                             // soft and med start this long before the beat
double beat_rise(int style, double t, double to_beat, double d);
double beat_fall_len(int style, double beat_s, double span_s);
double beat_fall(int style, double t, double beat_s, double span_s, double d);
double beat_build(double t, double to_beat, double d);                      // reverse climbs to the beat, then lets go
double beat_release_hold(double beat_s);

class BeatLight {
 public:
  // beats: the beat clock (BeatClock::beats()); allowed: may flash now (a trusted beat, room not dimmed, not Off, Dim or Strobe).
  // A flash that has started always finishes, and a new style or rate waits for the end of it, so nothing ever jumps.
  void step(double dt, double beats, double beat_s, bool on, bool allowed, int style, int rate, double depth);
  void reset();
  static int stride_of(int rate) { return 8 >> (rate < 0 ? 0 : rate > 3 ? 3 : rate); }   // rate 0..3 = every 8, 4, 2, 1 beats
  double blend() const { return blend_; }
  bool capped() const { return capped_; }
  bool firing() const { return firing_; }        // would flash on its next beat
  uint32_t fires() const { return fires_; }      // counts flashes, for the page's blinking knob
 private:
  enum Part { IDLE, RISE, FALL, BUILD };
  void fall(int style, double beat_s, double d);
  Part part_ = IDLE;
  int style_ = BEAT_SOFT, rate_ = 1, fallStyle_ = BEAT_SOFT;
  bool started_ = false, capped_ = true, firing_ = false, letGo_ = false;
  long last_ = 0, armed_ = -1;
  double t_ = 0, len_ = 0, beat_ = 0.5, span_ = 2, d_ = 1, letGoT_ = 0, blend_ = 1;
  uint32_t fires_ = 0;
};

}  // namespace scenes
