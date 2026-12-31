#include "beatlight.h"
#include <math.h>

namespace scenes {

// parts/14_engine_strips_field.py, same names without PULSE_
static const double DECAY_MIN_S = 0.05, HARD_HOLD_S = 0.08, HARD_FADE_FRACTION = 0.25, HARD_HOLD_BULB_S = 0.20, HARD_HOLD_BULB_MAX_FRAC = 0.4;
static const double MED_DECAY_FRACTION = 0.995, MED_DECAY_EXPONENT = 0.55, MED_RISE_S = 0.10, MED_RISE_DEPTH = 0.25;
static const double SOFT_RISE_FRAC = 0.225, SOFT_DECAY_FRACTION = 0.25;
static const double REVERSE_RISE_FRACTION = 0.97, REVERSE_RISE_EXPONENT = 1.4, REVERSE_LEAD_S = 0.1, REVERSE_RELEASE_HOLD_S = 0.04;
static const double CAP = 5.0;

static double mx(double a, double b) { return a > b ? a : b; }
static double mn(double a, double b) { return a < b ? a : b; }
static float mx(float a, float b) { return a > b ? a : b; }
static float mn(float a, float b) { return a < b ? a : b; }

BeatTint beat_tint(int scene, Rgb w) {
  BeatTint t;
  t.w = scene == 10 ? 0.25 : (scene == 2 || scene == 5) ? 0.15 : 0.0;
  t.r = w.r; t.g = w.g; t.b = w.b;
  return t;
}

Rgb beat_flash(Rgb c, bool capped, double blend, const BeatTint &tint) { return beat_flash_cap(c, capped ? CAP : -1, blend, tint); }
template <class T> static inline Rgb flash_cap(Rgb c, T cap, T blend, const BeatTint &tint) {
  const T TW = (T)tint.w, TR = (T)tint.r;
  T o[3] = {(T)c.r, (T)c.g, (T)c.b}, p[3] = {o[0], o[1], o[2]};
  T top = mx(o[0], mx(o[1], o[2]));
  if (top > 2) {
    T k = (T)255 / top; if (cap >= 0) k = mn(k, cap);
    for (int i = 0; i < 3; i++) p[i] = o[i] * k;
  }
  T pm = mx(p[0], mx(p[1], p[2]));
  if (TW > 0 && pm > 2) {
    T t[3] = {TR, (T)tint.g, (T)tint.b}, k = pm / mx(mx(t[0], t[1]), mx(t[2], 1)); const T sum = pm + mn(p[0], mn(p[1], p[2]));
    for (int i = 0; i < 3; i++) p[i] += ((TR < 0 ? sum - p[i] : t[i] * k) - p[i]) * TW;
  }
  uint8_t q[3];
  for (int i = 0; i < 3; i++) { T v = p[i] * (1 - blend) + o[i] * blend; q[i] = v <= 0 ? 0 : v >= 255 ? 255 : (uint8_t)v; }
  return Rgb{q[0], q[1], q[2]};
}
Rgb beat_flash_cap(Rgb c, double cap, double blend, const BeatTint &tint) { return flash_cap(c, cap, blend, tint); }
Rgb beat_flash_quick(Rgb c, bool capped, float blend, const BeatTint &tint) { return flash_cap(c, capped ? (float)CAP : -1.0f, blend, tint); }

double beat_rise_len(int style, double span_s) { return style == BEAT_SOFT ? span_s * SOFT_RISE_FRAC : style == BEAT_MED ? MED_RISE_S : 0; }
double beat_rise(int style, double t, double to_beat, double d) {
  double x = to_beat > 0 ? mn(1, t / to_beat) : 1;
  return 1 - d * (style == BEAT_SOFT ? 1.0 : MED_RISE_DEPTH) * x;
}

static double hard_hold(double beat_s) { return mx(HARD_HOLD_S, mn(HARD_HOLD_BULB_S, HARD_HOLD_BULB_MAX_FRAC * beat_s)); }
double beat_fall_len(int style, double beat_s, double span_s) {
  if (style == BEAT_SOFT) return mx(DECAY_MIN_S, span_s * SOFT_DECAY_FRACTION);
  if (style == BEAT_MED)  return mx(DECAY_MIN_S, beat_s * MED_DECAY_FRACTION);
  return hard_hold(beat_s) + mx(DECAY_MIN_S, beat_s * HARD_FADE_FRACTION);
}
double beat_fall(int style, double t, double beat_s, double span_s, double d) {
  double len = beat_fall_len(style, beat_s, span_s);
  if (t >= len) return 1;
  if (style == BEAT_SOFT) return 1 - d * (1 - t / len);
  if (style == BEAT_MED)  return 1 - d * pow(1 - t / len, MED_DECAY_EXPONENT);
  double hold = hard_hold(beat_s);
  return t <= hold ? 1 - d : 1 - d * (1 - (t - hold) / (len - hold));
}
double beat_build(double t, double to_beat, double d) {
  double len = mx(DECAY_MIN_S, mx(DECAY_MIN_S, to_beat * REVERSE_RISE_FRACTION) - REVERSE_LEAD_S);
  return 1 - d * pow(mn(1, t / len), REVERSE_RISE_EXPONENT);
}
double beat_release_hold(double beat_s) { return mx(REVERSE_RELEASE_HOLD_S, mn(HARD_HOLD_BULB_S, HARD_HOLD_BULB_MAX_FRAC * beat_s)); }

void BeatLight::reset() { uint32_t f = fires_; *this = BeatLight(); fires_ = f; }

void BeatLight::fall(int style, double beat_s, double d) {
  part_ = FALL; fallStyle_ = style; t_ = 0; beat_ = beat_s; d_ = d; capped_ = style != BEAT_HARD; fires_++;
}

void BeatLight::step(double dt, double beats, double beat_s, bool on, bool allowed, int style, int rate, double depth) {
  if (beat_s < 0.05) beat_s = 0.05;
  depth = mn(1, mx(0, depth));
  const long bi = (long)floor(beats);
  if (!started_) { started_ = true; last_ = bi; style_ = style; rate_ = rate; }
  t_ += dt;
  if (letGo_) letGoT_ += dt;
  if (part_ == IDLE) { style_ = style; rate_ = rate; }
  const int stride = stride_of(rate_);
  const bool go = firing_ = on && allowed;
  const long next = (bi / stride + 1) * stride;                    // the next beat that flashes
  const double span = stride * beat_s;

  if ((style_ == BEAT_SOFT || style_ == BEAT_MED) && go && next != armed_) {
    double left = (next - beats) * beat_s, rise = beat_rise_len(style_, span);
    // Only from the start of the rise, never halfway into it. (0.05 s and not Stage Lighting's 0.03: the plug draws every 25 ms, not 20.)
    if (left <= rise && rise - left <= mx(0.05, 0.25 * rise)) { part_ = RISE; armed_ = next; t_ = 0; len_ = left; span_ = span; d_ = depth; capped_ = true; }
  }
  if (style_ == BEAT_REVERSE && part_ == BUILD && !letGo_ && (armed_ - beats) * beat_s <= REVERSE_LEAD_S) { letGo_ = true; letGoT_ = 0; beat_ = beat_s; fires_++; }

  if (bi != last_) {
    last_ = bi;
    if (style_ == BEAT_SOFT || style_ == BEAT_MED) {
      if (part_ == RISE && bi >= armed_) fall(style_, beat_s, depth);   // a rise is a promise: it comes down even if the beat was lost meanwhile
    } else if (style_ == BEAT_HARD) {
      if (go && bi % stride == 0) fall(BEAT_HARD, beat_s, depth);
    } else {
      if (go && bi % stride == 0 && part_ != BUILD) fall(BEAT_HARD, beat_s, depth);   // nothing was built for this beat: a plain hard flash
      else if (part_ == BUILD && bi >= armed_) { part_ = IDLE; letGo_ = false; }
      if (go && part_ == IDLE && style == BEAT_REVERSE && rate == rate_) { part_ = BUILD; letGo_ = false; armed_ = next; t_ = 0; len_ = (next - beats) * beat_s; d_ = depth; capped_ = false; }
    }
  }

  switch (part_) {
    case RISE:  blend_ = beat_rise(style_, t_, len_, d_); break;
    case FALL:  blend_ = beat_fall(fallStyle_, t_, beat_, span_, d_); if (t_ >= beat_fall_len(fallStyle_, beat_, span_)) part_ = IDLE; break;
    case BUILD: blend_ = beat_build(t_, len_, d_); if (letGo_ && letGoT_ >= beat_release_hold(beat_)) { part_ = IDLE; letGo_ = false; } break;
    case IDLE:  break;
  }
  if (part_ == IDLE) { blend_ = 1; capped_ = true; }
}

}  // namespace scenes
