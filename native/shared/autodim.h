// Auto Dim for the plug, the plain version: quiet below the threshold for `delay` seconds -> dim; sound at or above it -> wake.
// Pure C++, tested on the Mac with a fake clock. The level comes from the mic later (and from a Mac test script now).
//   - No level reading for LEVEL_STALE_MS (mic or test sender gone) = we do not know, so we never dim and we wake.
//   - Timing follows Stage Lighting (parts/01_tap_tempo.py): quiet 0.55 s + 1.15 s = ~1.7 s to dim (default delay 2 s),
//     sound must hold 0.1 s to wake, and after a wake it cannot dim again for 4 s (AUDIO_DIM_REENTER_COOLDOWN_S).
#pragma once
#include <stdint.h>

namespace scenes {

class AutoDim {
 public:
  static const uint32_t LEVEL_STALE_MS = 2000;
  static const uint32_t WAKE_HOLD_MS = 100;       // sound must hold this long before it wakes the lights
  static const uint32_t REENTER_COOLDOWN_MS = 4000;  // after waking, no dimming again for this long

  void level(uint32_t now_ms, uint8_t lvl) { lvl_ = lvl; last_ms_ = now_ms; have_ = true; }
  // enabled = the Auto Dim switch; threshold 0..100 (sensitivity); delay_s 0..600. Returns true while the plug should show Dim.
  bool update(uint32_t now_ms, bool enabled, uint8_t threshold, uint16_t delay_s);
  bool dimmed() const { return dimmed_; }
  bool haveLevel(uint32_t now_ms) const { return have_ && (uint32_t)(now_ms - last_ms_) <= LEVEL_STALE_MS; }
  uint8_t lastLevel() const { return lvl_; }

 private:
  uint8_t lvl_ = 0;
  uint32_t last_ms_ = 0;
  bool have_ = false;
  bool dimmed_ = false;
  bool quiet_ = false;
  uint32_t quiet_since_ = 0;
  bool loud_ = false;
  uint32_t loud_since_ = 0;
  bool woke_ = false;
  uint32_t woke_at_ = 0;
};

// Music wakes the room out of Off, Dim or Hollywood picked by hand (Stage Lighting's WAKE_SCENES, _beat_pulse_loop), with Auto Dim on only.
//   - A pick by hand holds for 10 s, whatever is playing (AUTO_MANUAL_PARK_HOLD_S).
//   - Auto Dim switched on while the room sits there: it first waits to hear a quiet spell, so the tap itself does not start the show.
//   - No level reading is no news: nothing is counted, nothing wakes.
class ParkWake {
 public:
  static const uint32_t PICK_HOLD_MS = 10000;
  void picked(uint32_t now_ms) { held_ = true; held_at_ = now_ms; wait_quiet_ = false; }
  // True once, when it is time to leave the parked scene.
  bool update(uint32_t now_ms, bool enabled, bool parked, bool have_level, bool loud, uint16_t delay_s);
  bool armed() const { return armed_; }
 private:
  bool held_ = false, wait_quiet_ = false, was_on_ = false, first_ = true, quiet_ = false, loud_ = false, armed_ = false;
  uint32_t held_at_ = 0, quiet_at_ = 0, loud_at_ = 0;
};

}  // namespace scenes
