#include "autodim.h"

namespace scenes {

bool AutoDim::update(uint32_t now_ms, bool enabled, uint8_t threshold, uint16_t delay_s) {
  if (!enabled || !haveLevel(now_ms)) { dimmed_ = false; quiet_ = false; loud_ = false; woke_ = false; return false; }
  if (lvl_ >= threshold) {                                   // sound
    quiet_ = false;
    if (dimmed_) {                                           // wake only after sound has held WAKE_HOLD_MS
      if (!loud_) { loud_ = true; loud_since_ = now_ms; }
      if ((uint32_t)(now_ms - loud_since_) >= WAKE_HOLD_MS) { dimmed_ = false; loud_ = false; woke_ = true; woke_at_ = now_ms; }
    }
    return dimmed_;
  }
  loud_ = false;                                             // quiet again: a short blip does not wake
  if (dimmed_) return true;
  if (woke_ && (uint32_t)(now_ms - woke_at_) < REENTER_COOLDOWN_MS) { quiet_ = false; return false; }
  if (!quiet_) { quiet_ = true; quiet_since_ = now_ms; }
  if ((uint32_t)(now_ms - quiet_since_) >= (uint32_t)delay_s * 1000u) dimmed_ = true;
  return dimmed_;
}

bool ParkWake::update(uint32_t now, bool on, bool parked, bool have, bool loud, uint16_t delay_s) {
  if (on && !was_on_ && !first_) { held_ = false; wait_quiet_ = parked; }
  was_on_ = on; first_ = false;
  if (held_ && (uint32_t)(now - held_at_) >= PICK_HOLD_MS) held_ = false;
  if (have && loud) { quiet_ = false; if (!loud_) { loud_ = true; loud_at_ = now; } }
  else if (have) { loud_ = false; if (!quiet_) { quiet_ = true; quiet_at_ = now; } }
  if (quiet_ && (uint32_t)(now - quiet_at_) >= (uint32_t)delay_s * 1000u) wait_quiet_ = false;
  armed_ = on && parked && !held_ && !wait_quiet_ && have;
  return armed_ && loud_ && (uint32_t)(now - loud_at_) >= AutoDim::WAKE_HOLD_MS;
}

}  // namespace scenes
