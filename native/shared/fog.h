// The fog machine: Stage Lighting's rules (parts/21g_fog.py and DmxOutput.fog), kept whole because fog must always end by itself.
// Two layers. FogOut: fog is a level with a deadline, and the task that sends DMX asks it on every frame, so nothing can leave it running.
// FogMachine only decides WHEN to ask: the hold button, and auto fog. Pure C++, checked against the real class (gen_fog_vectors.py).
// `now` is seconds since power-up. Not thread safe: the caller locks.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include "scenes.h"

namespace scenes {

class FogOut {
 public:
  static constexpr int LOWEST = 48;                       // the weakest level that makes fog (32 makes none)
  static constexpr double ASK_MAX_S = 10, RUN_MAX_S = 31; // the longest one ask, and the longest unbroken run however often it is renewed
  void fog(int level, double secs, double now);
  void stop(double now);
  uint8_t level(double now) const { return now < until_ ? level_ : 0; }     // what belongs on the wire
  // After fog the machine's own lights are thrown to full in the scene's colour for a minute, then ease back over two. Not in Off or Dim.
  double kick(double now, int scene) const;
  Rgb kicked(Rgb c, Rgb live, double now, int scene) const;
 private:
  uint8_t level_ = 0; double until_ = 0, from_ = 0, kick_from_ = -1e9;
};

struct FogConfig {
  double wait_min = 10, puff_s = 0.5; int puff_level = FogOut::LOWEST;      // auto fog: at most once every this long, how long, how strong
  bool auto_on = false, on_wake = true, on_scene = true;                    // off until somebody turns it on
  bool leds = true;                                                         // its own lights (Devices' LEDs box); the fog itself does not care
};
constexpr int FOG_STEPS = 4;
extern const int FOG_LEVELS[FOG_STEPS]; extern const char *const FOG_LEVEL_NAMES[FOG_STEPS];
int fog_step(double level);                               // the strength step nearest to it
FogConfig fog_clean(FogConfig c);                         // every number inside its range
bool fog_beam_scene(int scene);                           // scenes whose beams show in smoke
constexpr size_t FOG_BLOB_SIZE = 12;
void fog_encode(const FogConfig &c, uint8_t *out);
bool fog_decode(const uint8_t *in, size_t len, FogConfig &c);

struct FogIn { double now; int scene; double dim_exit; bool music, blocked; };   // dim_exit: when Auto Dim last let go. blocked: a light is being pointed out

class FogMachine {
 public:
  enum Why { FOG_OK, FOG_OVER, FOG_BUSY, FOG_MAX };       // the answer to one "still holding"
  enum Puff { NO_PUFF, WAKE, SCENE, BUTTON };
  static constexpr double HOLD_BEAT_S = 0.5, HOLD_MAX_S = 30, WAKE_GRACE_S = 3;
  FogConfig cfg; FogOut out;
  void start(double now, int scene, double dim_exit) { started_ = now; seen_scene_ = scene; seen_exit_ = dim_exit; }
  void set(const FogConfig &c, double now);
  Why hold(uint32_t press, int level, double now, double *left = nullptr);
  void release(uint32_t press, double now);
  Puff tick(const FogIn &in);
  void skip_wait() { skipped_ = true; }
  void restart_wait(double now) { skipped_ = false; started_ = now; }
  double ready_in(double now) const;
  double puff_len() const;
  bool has_last() const { return has_last_; }
  double last() const { return last_; }
  Puff last_why() const { return last_why_; }
  void quit(double now);                                  // the machine left the list, or another program has the lights: off, now
 private:
  double started_ = 0, last_ = 0, auto_until_ = 0, seen_exit_ = -1e9, h_start_ = 0, h_alive_ = 0; int seen_scene_ = -1;
  bool has_last_ = false, skipped_ = false, holding_ = false; Puff last_why_ = NO_PUFF; uint32_t h_id_ = 0;
  uint32_t ended_[64] = {0}; int nended_ = 0;             // presses that are over: a late beat cannot restart one
  bool over(uint32_t p) const { for (int i = 0; i < 64 && i < nended_; i++) if (ended_[i] == p) return true; return false; }
  void end(uint32_t p) { ended_[nended_ % 64] = p; nended_++; if (nended_ >= 128) nended_ -= 64; }
  void end_hold(double now);
};
uint32_t fog_press(const char *id);                       // the page's press name as a number, never 0

}  // namespace scenes
