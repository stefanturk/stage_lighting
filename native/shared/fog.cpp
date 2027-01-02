#include "fog.h"
#include <math.h>
#include <string.h>
#include "scene_math.h"

namespace scenes {

const int FOG_LEVELS[FOG_STEPS] = {48, 64, 144, 255};
const char *const FOG_LEVEL_NAMES[FOG_STEPS] = {"Weakest", "Soft", "Strong", "Max"};
constexpr double FogOut::ASK_MAX_S, FogOut::RUN_MAX_S, FogMachine::HOLD_BEAT_S, FogMachine::HOLD_MAX_S, FogMachine::WAKE_GRACE_S; constexpr int FogOut::LOWEST;

void FogOut::fog(int level, double secs, double now) {
  if (now >= until_) from_ = now;
  level_ = level < LOWEST ? LOWEST : (level > 255 ? 255 : level);
  until_ = fmin(now + fmax(0.0, fmin(ASK_MAX_S, secs)), from_ + RUN_MAX_S);
  kick_from_ = until_;
}
void FogOut::stop(double now) { until_ = 0; kick_from_ = fmin(kick_from_, now); }
double FogOut::kick(double now, int scene) const {
  const double t = now - kick_from_ - 60.0;
  if (t >= 120.0 || scene <= 1) return 0.0;
  return t <= 0 ? 1.0 : 0.5 + 0.5 * cos(M_PI * t / 120.0);
}
Rgb FogOut::kicked(Rgb c, Rgb live, double now, int scene) const {
  const double k = kick(now, scene);
  auto mx = [](const double *v) { return fmax(v[0], fmax(v[1], v[2])); };
  auto full = [&](const double *v, double *o) { const double m = mx(v); for (int i = 0; i < 3; i++) o[i] = m > 0 ? v[i] * 255.0 / m : 255.0; };
  const double in[3] = {(double)c.r, (double)c.g, (double)c.b}, lv[3] = {(double)live.r, (double)live.g, (double)live.b};
  if (k <= 0.0 || (scene == 9 && mx(in) == 0)) return c;            // Strobe's dark beat stays dark
  double stage[3], own[3], mix[3], tgt[3]; full(lv, stage); full(in, own);
  const double w = fmin(1.0, mx(in) / 40.0);
  for (int i = 0; i < 3; i++) mix[i] = stage[i] + (own[i] - stage[i]) * w;
  full(mix, tgt);
  return Rgb{(uint8_t)(int)(in[0] + (tgt[0] - in[0]) * k), (uint8_t)(int)(in[1] + (tgt[1] - in[1]) * k), (uint8_t)(int)(in[2] + (tgt[2] - in[2]) * k)};
}

int fog_step(double v) { int b = 0; for (int i = 1; i < FOG_STEPS; i++) if (fabs(FOG_LEVELS[i] - v) < fabs(FOG_LEVELS[b] - v)) b = i; return FOG_LEVELS[b]; }
FogConfig fog_clean(FogConfig c) {
  auto in = [](double v, double d, double lo, double hi) { return isfinite(v) ? fmax(lo, fmin(hi, v)) : d; };
  c.wait_min = nearbyint(in(c.wait_min, 10, 1, 60) * 100) / 100; c.puff_s = nearbyint(in(c.puff_s, 0.5, 0.1, 10) * 100) / 100; c.puff_level = fog_step(in(c.puff_level, 48, 48, 255));
  return c;
}
bool fog_beam_scene(int s) { return s == 2 || s == 12 || s == 16 || s == 18 || s == 19 || s == 23 || s == 24 || s == 25 || s == 27; }      // Ocean, Rainbow, Shift, Sparkle, Radar, Stars, Siren, Lightsabers, Chase
uint32_t fog_press(const char *id) { uint32_t h = 2166136261u; for (; *id; id++) h = (h ^ (uint8_t)*id) * 16777619u; return h ? h : 1; }

static uint8_t sum_of(const uint8_t *p) { uint8_t s = 0x5A; for (size_t i = 0; i < FOG_BLOB_SIZE - 1; i++) s = (uint8_t)((s << 1 | s >> 7) ^ p[i]); return s; }
void fog_encode(const FogConfig &c, uint8_t *o) {
  const int w = (int)nearbyint(c.wait_min * 100), p = (int)nearbyint(c.puff_s * 100);
  memset(o, 0, FOG_BLOB_SIZE); o[0] = 'F'; o[1] = 1; o[2] = w & 255; o[3] = w >> 8; o[4] = p & 255; o[5] = p >> 8; o[6] = c.puff_level; o[7] = c.auto_on | c.on_wake << 1 | c.on_scene << 2 | !c.leds << 3; o[FOG_BLOB_SIZE - 1] = sum_of(o);
}
bool fog_decode(const uint8_t *in, size_t len, FogConfig &c) {
  c = FogConfig(); if (len != FOG_BLOB_SIZE || in[0] != 'F' || in[1] != 1 || in[FOG_BLOB_SIZE - 1] != sum_of(in)) return false;
  c.wait_min = (in[2] | in[3] << 8) / 100.0; c.puff_s = (in[4] | in[5] << 8) / 100.0; c.puff_level = in[6]; c.auto_on = in[7] & 1; c.on_wake = in[7] >> 1 & 1; c.on_scene = in[7] >> 2 & 1; c.leds = !(in[7] >> 3 & 1);
  c = fog_clean(c); return true;
}

void FogMachine::set(const FogConfig &c, double now) {
  cfg = fog_clean(c);
  if (!cfg.auto_on && now < auto_until_) { auto_until_ = 0; out.stop(now); }        // off means off, mid-puff too
}
FogMachine::Why FogMachine::hold(uint32_t p, int level, double now, double *left) {
  if (left) *left = 0;
  if (over(p)) return FOG_OVER;
  if (holding_ && h_id_ != p) {
    if (now < h_alive_) return FOG_BUSY;                  // another screen is holding it
    end(h_id_); holding_ = false;
  }
  if (!holding_) { holding_ = true; h_id_ = p; h_start_ = h_alive_ = now; }
  const double l = h_start_ + HOLD_MAX_S - now;
  if (l <= 0) { end_hold(now); return FOG_MAX; }
  const double secs = fmin(HOLD_BEAT_S, l);
  h_alive_ = now + secs; auto_until_ = 0; out.fog(fog_step(level), secs, now);
  last_ = h_alive_; has_last_ = true; last_why_ = BUTTON; skipped_ = false;
  if (left) *left = l;
  return FOG_OK;
}
void FogMachine::release(uint32_t p, double now) { if (holding_ && h_id_ == p) end_hold(now); else if (!over(p)) end(p); }
void FogMachine::end_hold(double now) { end(h_id_); holding_ = false; last_ = now; has_last_ = true; out.stop(now); }
void FogMachine::quit(double now) { if (holding_) end_hold(now); auto_until_ = 0; if (out.level(now)) out.stop(now); }
double FogMachine::puff_len() const { return cfg.puff_level >= 64 ? cfg.puff_s : fmax(cfg.puff_s, 0.5); }
double FogMachine::ready_in(double now) const {
  if (skipped_) return 0.0;
  return fmax(0.0, (has_last_ ? fmax(last_, started_) : started_) + cfg.wait_min * 60.0 - now);
}
FogMachine::Puff FogMachine::tick(const FogIn &in) {
  const bool woke = in.dim_exit != seen_exit_, changed = in.scene != seen_scene_; seen_exit_ = in.dim_exit; seen_scene_ = in.scene;
  if (!cfg.auto_on || (holding_ && in.now < h_alive_) || in.scene == 0 || ready_in(in.now) > 0 || in.blocked) return NO_PUFF;      // too early or blocked: skipped, never saved for later
  Puff why = NO_PUFF;
  if (woke && cfg.on_wake) why = WAKE;
  else if (changed && cfg.on_scene && fog_beam_scene(in.scene) && (in.music || in.now - in.dim_exit < WAKE_GRACE_S)) why = SCENE;
  if (why == NO_PUFF) return why;
  const double secs = puff_len();
  out.fog(cfg.puff_level, secs, in.now); auto_until_ = last_ = in.now + secs; has_last_ = true; last_why_ = why; skipped_ = false;
  return why;
}

}  // namespace scenes
