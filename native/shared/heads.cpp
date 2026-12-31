#include "heads.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "scene_math.h"

namespace scenes {

static const double MAX_PAN = 220.0, MAX_LEAN = 90.0, MAX_TILT = 85.0, AIM_DEG = -45.0;
static const double GLIDE_S = 2.5, SPOT_GLIDE_S = 0.7, HOLD_GLIDE_S = 0.8, ENTRY_GLIDE_S = 1.0, ENTRY_S = 1.8;
static const double DARK_FADE_S = 0.25, DARK_WAIT_S = 1.2, STATION_IN_S = 3.0;
static const double RO[4] = {0.8, 0.6, 2.0, 1.5};                 // the crossed beams: into it, hold, turn to the audience, into the scene
static const double PACE[3][4] = {{0.5, 0.8, 1.2, 2.4}, {0.6, 1.0, 1.5, 2.2}, {0.6, 1.0, 2.0, 4.0}};
static const double LIT_MULT[4] = {1.0, 1.0, 1.3, 1.8}, SWING_S[4] = {4.0, 3.3, 2.7, 2.2}, SPEED_BEATS_[4] = {16, 8, 4, 2};
static const double TAU = 2.0 * M_PI;

enum Block : uint8_t { POSE, ORBIT, DRIFT, SPIN, SWING, LISS, SWAY, SWEEP, STATION, STROKE, HOP, RIPPLE_MOVE };
enum Team : uint8_t { TOGETHER, MIRROR_T, ALTERNATE, RANDOM_T };
enum Pace : uint8_t { CALM, CRAZY, HOLD };
enum Role : uint8_t { LIGHT, LASER, LASER_ONLY, LASER_RING, RING, RING_ONLY, DARK };
enum Full : uint8_t { NONE, FULL, COLOUR };
enum Intro : uint8_t { I_SWEEP, I_FAN, I_SETTLE, I_SPIRAL };
enum Pat : uint8_t { PLAIN = 4, CIRCLE = 12, SPIDERWEB = 20, TRIFECTA = 28, MAZE = 36, DOTS = 44, SWIRL = 52, TIGER = 60, KEEP = 0 };
enum Flag : uint16_t { STEADY = 1, NO_STEPS = 2, RESET_SPIN = 4, SYNC = 8, VARY = 16, GATHER = 32, AGAIN = 64, STAY = 128, LOWS = 256,
                       WHEEL_OFF = 512, WHEEL_BLINK = 1024, RGB_FLOOR = 2048, MIXED = 4096, SPOT = 8192, NO_X = 16384, WHITE_LED = 32768 };
struct HeadMove {
  const char *name; Block block; Team team; Pace pace; Role role; Full full; Pat pattern; uint16_t flags;
  double beats, az, pan, pan2, lean, lean2, nod, lag, swing, lit_max;     // swing: x SWING_S seconds a cycle, 0 = by the beat
  Intro intro; double hold[4]; int nspots; double spots[4][2];
  uint8_t split[6];                                                       // half-and-half slots in order of preference, 0 = solid
};
// One row a scene, in scene number order (HEAD_MOVES, HEAD_ROLE, HEAD_FULL, PATTERNS, SPLIT_SCENES and the scene sets, folded together).
#define NOST I_SWEEP, {0, 0, 0, 0}, 0, {{0, 0}, {0, 0}, {0, 0}, {0, 0}}
#define SOLID {0, 0, 0, 0, 0, 0}
static const HeadMove MOVES[HEAD_SCENES] = {
  //name          block    team       pace   role        full    pattern   flags                                            beats az   pan  pan2 lean lean2 nod lag   swing litmax
  {"off",         POSE,    TOGETHER,  CALM,  LIGHT,      NONE,   KEEP,     WHEEL_BLINK | NO_X,                               0,  0,   0,   0,   0,   0,   0,  0,    0,   0,   NOST, SOLID},
  {"dim",         POSE,    TOGETHER,  CALM,  DARK,       NONE,   CIRCLE,   WHEEL_BLINK,                                      0,  0,   0,   0,   0,   0,   0,  0,    0,   0,   NOST, SOLID},
  {"ocean",       ORBIT,   MIRROR_T,  CALM,  LASER_ONLY, NONE,   SWIRL,    WHEEL_OFF,                                        24, 0,   45,  0,   35,  0,   10, 0.12, 0,   0,   NOST, SOLID},
  {"checkers",    HOP,     MIRROR_T,  CRAZY, LIGHT,      COLOUR, MAZE,     0,                                                4,  0,   0,   110, 70,  18,  0,  0,    0,   0,   NOST, SOLID},
  {"disco",       SPIN,    MIRROR_T,  CRAZY, RING,       NONE,   DOTS,     STEADY | NO_STEPS | MIXED,                        12, 0,   220, 0,   85,  85,  0,  0,    0,   260, NOST, SOLID},
  {"layers",      STATION, MIRROR_T,  CALM,  LIGHT,      NONE,   TIGER,    AGAIN,                                            0,  0,   0,   0,   0,   0,   0,  0,    0,   0,   I_FAN, {96, 64, 48, 32}, 4, {{35, 82}, {-40, 82}, {0, 78}, {75, 72}}, {125, 115, 95, 135, 85, 105}},
  {"split",       SPIN,    MIRROR_T,  CRAZY, LIGHT,      COLOUR, TIGER,    STEADY,                                           16, 0,   45,  0,   82,  82,  0,  0,    0,   0,   NOST, {125, 135, 85, 95, 115, 105}},
  {"heartbeat",   ORBIT,   MIRROR_T,  CRAZY, LIGHT,      NONE,   CIRCLE,   WHEEL_BLINK,                                      16, 0,   10,  0,   65,  0,   5,  0,    0,   0,   NOST, {115, 95, 85, 105, 135, 125}},
  {"core",        STATION, MIRROR_T,  CRAZY, LIGHT,      NONE,   CIRCLE,   0,                                                0,  0,   0,   0,   0,   0,   0,  0,    0,   0,   I_SPIRAL, {48, 32, 24, 16}, 4, {{0, 60}, {45, 66}, {-40, 60}, {75, 50}}, {85, 135, 95, 105, 125, 115}},
  {"strobe",      DRIFT,   MIRROR_T,  HOLD,  RING,       NONE,   KEEP,     WHEEL_BLINK | MIXED | NO_X,                       2,  0,   0,   150, 68,  20,  0,  0,    0.5, 0,   NOST, SOLID},
  {"all",         POSE,    TOGETHER,  CALM,  LIGHT,      NONE,   PLAIN,    0,                                                0,  0,   0,   0,   45,  0,   0,  0,    0,   0,   NOST, SOLID},
  {"everywhereallatonce", STROKE, MIRROR_T, HOLD, LIGHT, COLOUR, SPIDERWEB, MIXED,                                           4,  0,   60,  0,   0,   0,   0,  0,    1,   0,   NOST, SOLID},
  {"rainbow",     SWING,   MIRROR_T,  CALM,  RING,       NONE,   SWIRL,    MIXED,                                            8,  90,  90,  0,   0,   0,   0,  0,    0,   0,   NOST, SOLID},
  {"normie",      STATION, MIRROR_T,  CALM,  LIGHT,      NONE,   CIRCLE,   STAY | MIXED,                                     0,  0,   0,   0,   0,   0,   0,  0,    0,   0,   I_SETTLE, {64, 64, 64, 64}, 1, {{40, 50}, {0, 0}, {0, 0}, {0, 0}}, SOLID},
  {"mirror",      SPIN,    MIRROR_T,  CALM,  LIGHT,      NONE,   TRIFECTA, STEADY,                                           16, 0,   220, 0,   80,  80,  0,  0,    0,   0,   NOST, {105, 125, 85, 115, 135, 95}},
  {"subdivide",   DRIFT,   MIRROR_T,  CALM,  LIGHT,      COLOUR, MAZE,     GATHER,                                           6,  0,   0,   120, 72,  15,  0,  0,    0,   0,   NOST, {105, 95, 85, 115, 135, 125}},
  {"shift",       SWING,   MIRROR_T,  CRAZY, LIGHT,      NONE,   TRIFECTA, 0,                                                18, 0,   88,  20,  0,   0,   0,  0,    0,   320, NOST, {115, 85, 95, 135, 125, 105}},
  {"aurora",      POSE,    TOGETHER,  CALM,  RING_ONLY,  NONE,   SWIRL,    0,                                                0,  0,   0,   0,   60,  0,   0,  0,    0,   0,   NOST, SOLID},
  {"sparkle",     DRIFT,   MIRROR_T,  CALM,  LASER_RING, NONE,   DOTS,     WHEEL_OFF,                                        8,  0,   100, 40,  20,  8,   0,  0,    0,   0,   NOST, SOLID},
  {"radar",       SWEEP,   TOGETHER,  CRAZY, LIGHT,      COLOUR, CIRCLE,   0,                                                8,  0,   220, 0,   78,  0,   0,  0,    0,   0,   NOST, SOLID},
  {"jellyfish",   SPIN,    MIRROR_T,  CALM,  LIGHT,      NONE,   SPIDERWEB, RESET_SPIN | SYNC | VARY | RGB_FLOOR,            40, 0,   220, 0,   60,  88,  0,  0,    0,   0,   NOST, SOLID},
  {"ghosts",      LISS,    MIRROR_T,  CALM,  LIGHT,      COLOUR, SPIDERWEB, 0,                                               32, 0,   40,  0,   76,  0,   12, 0,    0,   0,   NOST, {135, 115, 125, 95, 85, 105}},
  {"ripple",      RIPPLE_MOVE, TOGETHER, CRAZY, LIGHT,   NONE,   CIRCLE,   RGB_FLOOR,                                        0,  0,   110, 25,  65,  0,   0,  0,    0,   0,   NOST, SOLID},
  {"stars",       SWAY,    RANDOM_T,  CALM,  LASER,      NONE,   DOTS,     WHEEL_OFF | WHITE_LED,                            32, 0,   200, 0,   0,   0,   0,  0,    0,   0,   NOST, SOLID},
  {"siren",       SPIN,    MIRROR_T,  HOLD,  RING,       COLOUR, CIRCLE,   STEADY,                                           12, 0,   220, 0,   85,  85,  0,  0,    2,   0,   NOST, {135, 95, 115, 85, 125, 105}},
  {"lightsabers", SPIN,    MIRROR_T,  HOLD,  LIGHT,      COLOUR, CIRCLE,   STEADY,                                           6,  0,   220, 0,   78,  78,  0,  0,    2,   0,   NOST, SOLID},
  {"fireworks",   DRIFT,   MIRROR_T,  CALM,  LIGHT,      COLOUR, SPIDERWEB, 0,                                               12, 0,   0,   20,  18,  8,   0,  0,    0,   0,   NOST, {85, 125, 105, 95, 115, 135}},
  {"chase",       STATION, MIRROR_T,  CALM,  LIGHT,      NONE,   CIRCLE,   AGAIN,                                            0,  0,   0,   0,   0,   0,   0,  0,    0,   0,   I_SWEEP, {32, 24, 16, 8}, 4, {{60, 72}, {-60, 72}, {0, 50}, {85, 80}}, SOLID},
  {"stage",       ORBIT,   MIRROR_T,  HOLD,  RING,       FULL,   PLAIN,    SPOT,                                             16, 115, 6,   0,   55,  0,   4,  0,    0,   0,   NOST, SOLID},
  {"audience",    ORBIT,   MIRROR_T,  HOLD,  RING,       FULL,   DOTS,     SPOT,                                             16, 0,   60,  0,   65,  0,   6,  0,    0,   0,   NOST, SOLID},
  {"hollywood",   DRIFT,   ALTERNATE, CALM,  LIGHT,      NONE,   SWIRL,    LOWS | NO_X | WHITE_LED,                          8,  0,   0,   150, 16,  9,   0,  0,    0,   0,   NOST, SOLID},
  {"discoball",   POSE,    TOGETHER,  HOLD,  LIGHT,      NONE,   PLAIN,    0,                                                0,  0,   0,   0,   0,   0,   0,  0,    0,   0,   NOST, SOLID},
};
static const double LOW_ROWS[4][2] = {{16, 9}, {18.5, 11.5}, {20.5, 13.5}, {23, 16}};   // Hollywood: Speed sets how low they dip
enum { S_OFF = 0, S_DIM = 1, S_CHECKERS = 3, S_DISCO = 4, S_HEARTBEAT = 7, S_STROBE = 9, S_EVERYWHERE = 11, S_RAINBOW = 12, S_AURORA = 17, S_SPARKLE = 18,
       S_SIREN = 24, S_OCEAN = 2, S_STARS = 23, S_STAGE = 28, S_AUDIENCE = 29 };

struct WheelSlot { uint8_t v, rgb[3]; };
static const WheelSlot SLOTS[8] = {{5, {255, 255, 255}}, {15, {255, 0, 0}}, {25, {255, 220, 0}}, {35, {0, 0, 255}}, {45, {0, 255, 0}}, {55, {255, 110, 0}}, {65, {160, 0, 255}}, {75, {0, 210, 255}}};
struct WheelSplit { uint8_t v, a[3], b[3]; };
static const WheelSplit SPLITS[6] = {{85, {160, 0, 255}, {0, 210, 255}}, {95, {160, 0, 255}, {255, 110, 0}}, {105, {255, 110, 0}, {0, 255, 0}},
                                     {115, {0, 255, 0}, {0, 210, 255}}, {125, {0, 210, 255}, {255, 220, 0}}, {135, {255, 220, 0}, {255, 0, 0}}};
static const double WHITE_SAT = 0.35, STICK_DEG = 6.0, TURN_A = 0.20, TURN_PER = 0.10, WHEEL_HOLD_S = 0.4, WHIP_S = 0.7;

double swivel_aim() { return AIM_DEG; }
const uint8_t *split_order(int scene) { return MOVES[scene].split; }
static inline double clampd(double v, double lo, double hi) { return v < lo ? lo : (v > hi ? hi : v); }
static inline double ease(double u) { return smooth01(u); }
static inline double approach(double w, bool on, double dt, double in_s, double out_s) { return on ? fmin(1.0, w + dt / in_s) : fmax(0.0, w - dt / out_s); }
static inline int maxc(Rgb c) { int m = c.r > c.g ? c.r : c.g; return m > c.b ? m : c.b; }
static inline int minc(Rgb c) { int m = c.r < c.g ? c.r : c.g; return m < c.b ? m : c.b; }
static inline bool same(Rgb a, Rgb b) { return a.r == b.r && a.g == b.g && a.b == b.b; }
static inline uint8_t byte_of(double v) { v = nearbyint(v); return v < 0 ? 0 : (v > 255 ? 255 : (uint8_t)v); }
// A position for a light with a fine channel: whole steps, and the rest in 256ths.
static inline void split_of(double v, uint8_t &whole, uint8_t &rest) { v = v < 0.0 ? 0.0 : (v > 255.0 ? 255.0 : v); whole = (uint8_t)(int)v; rest = (uint8_t)(int)((v - whole) * 256.0); }
static inline Rgb scaled(Rgb c, double k) { return Rgb{byte_of(c.r * k), byte_of(c.g * k), byte_of(c.b * k)}; }
static inline Rgb of(const uint8_t *c) { return Rgb{c[0], c[1], c[2]}; }
static void hue_sat(Rgb c, double &h, double &s) { double v; rgb_to_hsv(c.r / 255.0, c.g / 255.0, c.b / 255.0, h, s, v); }
// Random numbers fixed by a key, so a move needs no memory of what it drew.
static uint32_t key_seed(const char *s) { uint32_t h = 2166136261u; while (*s) { h ^= (uint8_t)*s++; h *= 16777619u; } return h ? h : 1; }

// ---- spots and limits set by hand ----
static double clamp_(double v, double lo, double hi) { return v < lo ? lo : (v > hi ? hi : v); }
bool head_limits(const HeadAim &a, double &lo, double &hi) {
  if (!a.is(SP_LIMIT_L) && !a.is(SP_LIMIT_R)) return false;
  hi = a.is(SP_LIMIT_L) ? a.pan[SP_LIMIT_L] : MAX_PAN; lo = a.is(SP_LIMIT_R) ? a.pan[SP_LIMIT_R] : -MAX_PAN;
  if (lo > hi) { double t = lo; lo = hi; hi = t; }                // set the wrong way round
  return true;
}
double head_aim(const HeadAim &a) {
  if (a.is(SP_AUDIENCE)) { double p = a.pan[SP_AUDIENCE]; if (a.tilt[SP_AUDIENCE] < 0.0) p += p <= 0.0 ? 180.0 : -180.0; return p; }   // leaning past upright faces the other way
  double lo, hi; if (a.is(SP_LIMIT_L) && a.is(SP_LIMIT_R) && head_limits(a, lo, hi)) return (lo + hi) / 2.0;
  return AIM_DEG;
}
static void spot_default(const HeadAim &a, int spot, int side, double &pan, double &tilt) {
  const double aim = head_aim(a); pan = aim; tilt = MAX_LEAN;
  switch (spot) {
    case SP_LIMIT_F: return;
    case SP_BALL: tilt = 0.0; return;
    case SP_LIMIT_B: tilt = -MAX_LEAN; return;
    case SP_LIMIT_L: pan = MAX_PAN; return;
    case SP_LIMIT_R: pan = -MAX_PAN; return;
    default: pan = (spot == SP_STAGE ? 115.0 : 0.0) * side + aim; pan += pan > 180.0 ? -360.0 : (pan < -180.0 ? 360.0 : 0.0); tilt = spot == SP_STAGE ? 55.0 : 65.0;
  }
}
void head_spot(const HeadAim &a, int spot, int side, double &pan, double &tilt) {
  if (a.is(spot)) { pan = a.pan[spot]; tilt = a.tilt[spot]; } else spot_default(a, spot, side, pan, tilt);
}
double head_guard(const HeadAim &a, double pan, double tilt, const double *span) {
  if (!a.is(SP_LIMIT_F) && !a.is(SP_LIMIT_B)) return tilt;
  const double front = a.is(SP_LIMIT_F) ? fmax(0.0, a.tilt[SP_LIMIT_F]) : MAX_LEAN, back = a.is(SP_LIMIT_B) ? -fmin(0.0, a.tilt[SP_LIMIT_B]) : MAX_LEAN;
  double face = cos((pan - head_aim(a)) * (M_PI / 180.0)); if (tilt < 0.0) face = -face;
  const double low = back + (front - back) * (1.0 + face) / 2.0; double v = fabs(tilt);
  if (span && span[1] > low) {                                     // too low a move is fitted under the limit, with some of its nod
    const double lo = span[0], hi = span[1], to = fmin(lo, low - fmin(hi - lo, 0.25 * low));
    v = hi - lo > 1e-6 ? to + (v - lo) * (low - to) / fmax(1e-6, hi - lo) : low;
  }
  return copysign(fmax(0.0, fmin(v, low)), tilt);
}
// The wheel's own hues, worked out once.
struct Hues {
  double slot[8], slot_s[8], split[6][2];
  Hues() { double x; for (int i = 0; i < 8; i++) { hue_sat(of(SLOTS[i].rgb), slot[i], slot_s[i]); slot[i] *= 360.0; } for (int i = 0; i < 6; i++) { hue_sat(of(SPLITS[i].a), split[i][0], x); hue_sat(of(SPLITS[i].b), split[i][1], x); } }
};
static const Hues &hues() { static const Hues h; return h; }
int wheel_colour(Rgb c, int now) {
  double h, s; hue_sat(c, h, s); h *= 360.0;
  const bool pale = s < WHITE_SAT; int best = 0; double bd = 1e18;
  for (int i = 0; i < 8; i++) {
    const double sh = hues().slot[i], ss = hues().slot_s[i]; double d;
    if ((ss < WHITE_SAT) != pale) d = 1000.0;
    else d = pale ? 0.0 : fabs(pymod(sh - h + 180.0, 360.0) - 180.0) - (SLOTS[i].v == now ? STICK_DEG : 0.0);
    if (d < bd) { bd = d; best = SLOTS[i].v; }
  }
  return best;
}
int wheel_split(Rgb c, const uint8_t order[6]) {
  double h, s; hue_sat(c, h, s); double d[6], least = 1e9;
  for (int i = 0; i < 6; i++) {
    const double a = hues().split[i][0], b = hues().split[i][1];
    d[i] = s < WHITE_SAT ? 0.0 : fmin(fabs(pymod(a - h + 0.5, 1.0) - 0.5), fabs(pymod(b - h + 0.5, 1.0) - 0.5));
    least = fmin(least, d[i]);
  }
  for (int k = 0; k < 6; k++) for (int i = 0; i < 6; i++) if (SPLITS[i].v == order[k] && d[i] <= least + 30 / 360.0) return order[k];
  return order[0];
}

void Heads::clear() {
  memset(h_, 0, sizeof h_); n_ = 0;
  scene_ = -1; held_ = x_want_ = ro_scene_ = -1; held_t_ = x_want_t_ = ro_t_ = 0; dim_exit_ = dim_prev_ = -1e9; glide_t0_ = 0; m_ = &MOVES[0];
  phase_ = beats_ = station0_ = aim_most_ = hold_w_ = sweep_t_ = sweep_cyc_ = ring_spd_ = ring_t_ = 0; cycle_s_ = 8.0;
  entry_ = has_low_ = has_sweep_t_ = has_ring_spd_ = has_looks_ = false; ring_ = 0; memset(stroke_, 0, sizeof stroke_);
  has_colour_ = has_staged_ = has_cyc_ = false; colour_beat_ = 0; colour_open_ = -1e9; colour_cyc_ = 0;
  white_only_ = hold_dark_ = false; full_ = NONE; wheel_floor_ = rgb_floor_ = 0; fallback_ = Rgb{255, 255, 255};
  left_ = 0; ball_show_ = ball_on_ = false; ball_c_.reset();
  pattern_ = pattern_at_ = PLAIN; pattern_dark_ = 0; whip_ = whipping_ = false; whip_t0_ = 0; in_ = nullptr;
}
void Heads::setup(int n, const uint8_t *kind, const uint16_t *addr, const bool *placed, const int *col, const int *row) {
  Head was[MAX_HEADS]; const int nwas = n_; memcpy(was, h_, sizeof was);
  clear(); n_ = n > MAX_HEADS ? MAX_HEADS : n;
  for (int i = 0; i < n_; i++) {
    Head &h = h_[i]; h.kind = kind[i] == HEAD_LASER ? HEAD_LASER : HEAD_WHEEL; h.fine = kind[i] == HEAD_WHEEL11; h.addr = addr[i]; h.placed = placed[i]; h.col = placed[i] ? col[i] : 0; h.row = placed[i] ? row[i] : 0;
    h.beam = 1.0; h.dim = h.lvl = 1.0; h.wheel_at = -1; order_[i] = i;
    // parked: straight up, square to the audience, dark
    h.dimmer = h.kind == HEAD_WHEEL ? 0 : 255; h.colour = 5;
    h.pan_v = byte_of(h.kind == HEAD_WHEEL ? 106.75 + AIM_DEG / 540.0 * 255 : 128 + AIM_DEG / 450.0 * 255); h.tilt_v = 128;
    if (h.fine) split_of(106.75 + AIM_DEG / 540.0 * 255, h.pan_v, h.pan_f);
    for (int j = 0; j < nwas; j++) if (was[j].addr == h.addr && was[j].kind == h.kind && was[j].fine == h.fine && was[j].has_pos) { h.has_pos = true; h.pan = was[j].pan; h.tilt = was[j].tilt; h.pan_v = was[j].pan_v; h.tilt_v = was[j].tilt_v; h.pan_f = was[j].pan_f; h.tilt_f = was[j].tilt_f; h.colour = was[j].colour; h.beam = 0.0; }
  }
  auto before = [&](int a, int b) {
    const Head &x = h_[a], &y = h_[b];
    if (x.placed != y.placed) return x.placed;
    if (x.col != y.col) return x.col < y.col;
    if (x.row != y.row) return x.row < y.row;
    return x.addr < y.addr;
  };
  for (int i = 1; i < n_; i++) for (int j = i; j > 0 && before(order_[j], order_[j - 1]); j--) { int t = order_[j]; order_[j] = order_[j - 1]; order_[j - 1] = t; }
  const int half = (n_ + 1) / 2;
  for (int k = 0; k < n_; k++) { Head &h = h_[order_[k]]; h.k = k; h.side = k < half ? 1 : -1; h.d = k < half ? half - 1 - k : k - half; }
}

int Heads::speed() const { return in_->speed < 0 ? 0 : (in_->speed > 3 ? 3 : in_->speed); }
double Heads::pace(int) const { return PACE[m_->pace][m_->flags & LOWS ? 0 : speed()]; }
double Heads::beat_frac(double s) const { return pymod(in_->grid_t / s, 1.0); }
long Heads::beat_index(double s) const { return pyfloordiv(in_->grid_t, s); }
static double dark_move(int block) { return block == STROKE ? 0.7 : (block == HOP ? 0.6 : 1.0); }
double Heads::dark_s(int b) const { return DARK_FADE_S + dark_move(b) + DARK_WAIT_S; }
double Heads::lit_share(int b) const { return fmax(0.3, 1.0 - (dark_move(b) + DARK_WAIT_S) / cycle_s_); }
double Heads::spin_r() const { return fmin(m_->pan, MAX_PAN - aim_most_); }

void Heads::hold(int scene, double now) {
  held_ = scene; held_t_ = now;
  if (scene < 0 || scene >= HEAD_SCENES) return;
  if (MOVES[scene].pace != HOLD && !(MOVES[scene].flags & NO_X)) { x_want_ = scene; x_want_t_ = now; }
}
// Skips the crossed beams on the way into this scene, because its beam stays dark in it: Dim, the lasers' scenes, Aurora's rings.
bool Heads::sits_out_x(const Head &h) const {
  const bool wheel = h.kind == HEAD_WHEEL, owns = (m_->flags & WHEEL_OFF) && in_->lasers;
  if (m_->role == DARK) return true;
  if (!wheel) return m_->role == RING_ONLY || owns;
  if (owns) for (int i = 0; i < n_; i++) if (h_[i].kind == HEAD_LASER && h_[i].placed) return true;
  return false;
}
void Heads::changed(int scene, double now) {
  bool x = (scene_ == S_OFF || scene_ == S_DIM || scene_ == HOLLYWOOD) && now - dim_exit_ < 3.0 && dim_exit_ - dim_prev_ >= 30.0;
  if (x_want_ == scene && now - x_want_t_ < 3.0) x = true;
  x_want_ = -1; scene_ = scene; m_ = &MOVES[scene >= 0 && scene < HEAD_SCENES ? scene : 0];
  for (int i = 0; i < n_; i++) { Head &h = h_[i]; h.has_from = h.has_pos; h.from_pan = h.pan; h.from_tilt = h.tilt; h.has_lit_from = false; }
  glide_t0_ = now; memset(stroke_, 0, sizeof stroke_);
  if (held_ >= 0 && held_ != scene) held_ = -1;
  entry_ = m_->flags & RESET_SPIN;
  if (m_->swing > 0 && m_->block == SPIN) phase_ = floor(phase_) + 0.25;      // mid-swing, facing the audience, at full speed
  if (m_->block == STATION) phase_ = station0_ = floor(phase_) + 1;
  unmeasure(); ro_scene_ = -1;
  bool any = false; for (int i = 0; i < n_; i++) if (!sits_out_x(h_[i])) any = true;
  if (x && any && !(m_->flags & NO_X)) { ro_scene_ = scene; ro_t_ = now; for (int i = 0; i < n_; i++) { h_[i].ro_pan = h_[i].has_pos ? h_[i].pan : 0; h_[i].ro_tilt = h_[i].has_pos ? h_[i].tilt : 0; } }
}

void Heads::sign_lag(const Head &h, double &sign, double &lag, char *key) const {
  sign = 1; lag = 0;
  switch (m_->team) {
    case MIRROR_T: sign = h.side; lag = m_->lag * h.d; snprintf(key, 20, "('m', %d)", h.d); break;
    case ALTERNATE: sign = h.k % 2 == 0 ? 1 : -1; strcpy(key, "('a',)"); break;
    case RANDOM_T: lag = pymod(h.k * 0.618, 1.0); snprintf(key, 20, "('x', %d)", h.k); break;
    default: strcpy(key, "('t',)");
  }
}
void Heads::waypoint(const char *key, long i, double &p, double &t) const {
  double lc = m_->lean, ls = m_->lean2;
  if ((m_->flags & LOWS) && has_low_) { lc = low_[0]; ls = low_[1]; }
  if ((m_->flags & GATHER) && ((i % 2) + 2) % 2 == 1) { p = 90.0; t = lc; return; }
  char s[64]; snprintf(s, sizeof s, "%s|%s|%ld", m_->name, key, i); uint32_t r = key_seed(s);
  p = m_->pan + (-m_->pan2 + (m_->pan2 + m_->pan2) * rnd01(r)); t = lc + (-ls + (ls + ls) * rnd01(r));
}
double Heads::lean_step(double base, long i) const {
  static const double STEPS[8] = {0, 10, 20, 10, 0, -10, -20, -10};
  if (m_->flags & SPOT) return 0.0;
  double o = STEPS[((i % 8) + 8) % 8];
  if (base + 20.0 > MAX_TILT) return -fabs(o);
  if (base - 20.0 < 0.0) return fabs(o);
  return o;
}
double Heads::lean_drift(double base, double cyc) const {
  long j = (long)floor(cyc); double a = lean_step(base, j), b = lean_step(base, j + 1);
  return a + (b - a) * ease(cyc - j);
}
double Heads::spin_lean(const char *key, long lap) const {
  if (m_->flags & VARY) { char s[64]; snprintf(s, sizeof s, "%s|%s|%ld", m_->name, key, lap); uint32_t r = key_seed(s); return m_->lean + (m_->lean2 - m_->lean) * rnd01(r); }
  return m_->lean2 + lean_step(m_->lean2, lap);
}
double Heads::min_cycle() const {
  const double v = (m_->lit_max > 0 ? m_->lit_max : 180.0) * LIT_MULT[speed()];
  switch (m_->block) {
    case ORBIT: return TAU * hypot(m_->pan, m_->nod) / v;
    case DRIFT: return (3.0 * hypot(m_->pan2, m_->lean2) + TAU * hypot(12.0, 6.0)) / v;
    case SWING: return TAU * m_->pan / v;
    case LISS: return TAU * hypot(3.0 * m_->pan, 2.0 * m_->nod) / v;
    case SWAY: return TAU * m_->pan * 1.25 / v;
    case SPIN: if (!(m_->flags & RESET_SPIN)) return 6.0 * spin_r() / v;
      return fmax(4.0 * spin_r() / v + dark_s(SPIN), dark_s(SPIN) / (1.0 - 0.75));
    case STROKE: return fmax(1.2 + dark_s(STROKE), dark_s(STROKE) / (1.0 - 0.75));
    case HOP: return fmax(1.2 + dark_s(HOP), dark_s(HOP) / (1.0 - 0.6));
    default: return 0.0;
  }
}

void Heads::sweep(int k, double &pan, double &beam) {
  const double R = spin_r(), v = 180.0 * LIT_MULT[speed()], turn_s = in_->beat_s * SPEED_BEATS_[speed()] * 2.0;
  const double w = fmin(360.0 / fmax(0.1, turn_s), v), dark = 0.6 + 0.4, lit = 2.0 * R / w, cyc = lit + dark, now = in_->now;
  if (!has_sweep_t_ || sweep_t_ != now) {
    if (has_sweep_t_ && now - sweep_t_ > 0.0 && now - sweep_t_ < 1.0) sweep_cyc_ += (now - sweep_t_) / cyc;
    sweep_t_ = now; has_sweep_t_ = true;
  }
  const double c = pymod(sweep_cyc_ + k / (double)n_, 1.0) * cyc;
  if (c < lit) { pan = -R + w * c; beam = c > lit - 0.15 ? 0.0 : 1.0; return; }
  pan = R - 2.0 * R * ease(fmin(1.0, (c - lit) / 0.6)); beam = 0.0;
}
void Heads::spin(int k, double sign, const char *key, double lag, double &pan, double &tilt, double &beam, long &lap, double &u) const {
  const double R = spin_r();
  if (!(m_->flags & RESET_SPIN)) {                                 // a pendulum, always lit
    u = pymod(phase_ - lag, 1.0); lap = 0;
    double f = ease(1.0 - fabs(2.0 * u - 1.0));
    pan = sign * (-R + 2.0 * R * f);
    tilt = m_->lean + (m_->flags & NO_STEPS ? 0.0 : lean_drift(m_->lean, phase_ - lag)) + m_->nod * sin(4.0 * M_PI * u);
    beam = 1.0; return;
  }
  const double cyc = phase_ - (m_->flags & SYNC ? lag : k / (double)n_);
  lap = (long)floor(cyc); u = cyc - lap;
  const double S = lit_share(SPIN), lean = spin_lean(key, lap);
  if (u < S) {
    double f = u / S; f -= 0.5 * sin(2.0 * M_PI * f) / (2.0 * M_PI);
    pan = sign * (-R + 2.0 * R * f); tilt = lean; beam = u < S - DARK_FADE_S / cycle_s_ ? 1.0 : 0.0; return;
  }
  const double f = ease((u - S) * cycle_s_ / dark_move(SPIN));
  pan = sign * (R - 2.0 * R * f); tilt = lean + (spin_lean(key, lap + 1) - lean) * f; beam = 0.0;
}
void Heads::station(double sign, int d, double &pan, double &tilt, double &beam) const {
  const double w = d ? 1.0 : 0.65, cyc = phase_ - station0_; const bool stay = m_->flags & STAY, again = m_->flags & AGAIN;
  long i = stay ? 0 : (long)floor(cyc); if (i < 0) i = 0;
  const double t = fmax(0.0, cyc - i) * cycle_s_;
  auto spot = [&](long j, double &p, double &l) { const double *s = m_->spots[j % m_->nspots]; p = s[0] * w; l = s[1]; };
  auto enter = [&](long j, double f, double &p, double &l) {
    double sp, sl; spot(j, sp, sl); const double e = ease(f), left = 1.0 - ease(f);
    if (m_->intro == I_SWEEP) { double far = sp >= 0.0 ? -85.0 : 85.0; p = far + (sp - far) * e; l = sl - 35.0 * sin(M_PI * e); return; }
    if (m_->intro == I_FAN) { p = sp + (sp <= 0.0 ? 90.0 : -90.0) * left; l = sl - (sl - 8.0) * left; return; }
    if (m_->intro == I_SPIRAL) { double r = 45.0 * left, a = 4.0 * M_PI * f; p = sp + r * sin(a); l = sl + r * (cos(a) - 1.0) / 2.0; return; }
    double r = 28.0 * left; p = sp - 2.2 * r * sin(3.0 * M_PI * f); l = sl - r;
  };
  beam = 1.0;
  if (t < STATION_IN_S && (i == 0 || again)) { enter(i, t / STATION_IN_S, pan, tilt); pan *= sign; return; }
  const double dark = t - (cycle_s_ - dark_s(SPIN));
  if (dark < 0.0 || stay) { spot(i, pan, tilt); pan *= sign; return; }
  double ap, al, bp, bl; spot(i, ap, al); if (again) enter(i + 1, 0.0, bp, bl); else spot(i + 1, bp, bl);
  const double f = ease((dark - DARK_FADE_S) / dark_move(SPIN));
  pan = (ap + (bp - ap) * f) * sign; tilt = al + (bl - al) * f; beam = 0.0;
}
void Heads::stroke(int k, int side, double &pan, double &tilt, double &beam) {
  static const double AIM[4][2] = {{-90, 84}, {90, 84}, {0, 84}, {180, 80}};    // by Stage::Zone
  const double cyc = phase_ - k / (double)n_; const long m = (long)floor(cyc); const double u = cyc - m;
  auto arc = [&](long i, double f, double &p, double &t) {
    int at = -1, spare = 0;
    for (int j = 0; j < 8; j++) { if (stroke_[j].on && stroke_[j].i == i) at = j; if (!stroke_[j].on) spare = j; }
    if (at < 0) {
      const double *a = AIM[in_->zone >= 0 && in_->zone < 4 ? in_->zone : 2];
      stroke_[at = spare].i = i; stroke_[at].pan = a[0]; stroke_[at].tilt = a[1]; stroke_[at].on = true;
      for (int j = 0; j < 8; j++) if (stroke_[j].on && stroke_[j].i < i - 2) stroke_[j].on = false;
    }
    p = stroke_[at].pan + side * m_->pan * (2.0 * f - 1.0); t = stroke_[at].tilt - 15.0 * sin(M_PI * f);
  };
  beam = 1.0;
  if (u < 0.5) { arc(m, 2.0 * u, pan, tilt); return; }
  const double f = ease(2.0 * u - 1.0); double p0, t0, p1, t1; arc(m, 1.0, p0, t0); arc(m + 1, 0.0, p1, t1);
  pan = p0 + (p1 - p0) * f; tilt = t0 + (t1 - t0) * f;
}

static double catmull(double b0, double b, double c, double d, double u) {
  const double u2 = u * u, u3 = u * u * u;
  return 0.5 * (2 * b + (c - b0) * u + (2 * b0 - 5 * b + 4 * c - d) * u2 + (3 * b - b0 - 3 * c + d) * u3);
}
void Heads::pose(Head &h, double &pan, double &tilt, double &beam) {
  double sign, lag; char key[20]; sign_lag(h, sign, lag, key); beam = 1.0; const double w = TAU * (phase_ - lag);
  switch (m_->block) {
    case ORBIT: pan = (m_->az + m_->pan * sin(w)) * sign; tilt = m_->lean + m_->nod * cos(w); tilt += lean_drift(m_->lean, phase_ - lag); break;
    case LISS: pan = (m_->az + m_->pan * sin(3.0 * w)) * sign; tilt = m_->lean + m_->nod * sin(2.0 * w + M_PI / 4.0); break;
    case SWAY: { char s[40]; snprintf(s, sizeof s, "sway|%s", key); uint32_t r = key_seed(s); double mult = 0.75 + (1.25 - 0.75) * rnd01(r);
      pan = m_->pan * sin(TAU * (phase_ * mult - lag)); tilt = m_->lean; break; }
    case SWING: pan = m_->az; if (m_->pan2 > 0) pan += m_->pan2 * sin(w / 4.0); pan *= sign; tilt = m_->pan * sin(w); break;
    case DRIFT: { const double cyc = phase_ - lag; const long j = (long)floor(cyc); double p[4], t[4];
      for (int i = 0; i < 4; i++) waypoint(key, j - 1 + i, p[i], t[i]);
      pan = catmull(p[0], p[1], p[2], p[3], cyc - j); tilt = catmull(t[0], t[1], t[2], t[3], cyc - j);
      const double c = TAU * cyc; pan += 12.0 * sin(c); tilt += 6.0 * cos(c); pan *= sign; tilt = fmax(5.0, tilt); break; }
    case SWEEP: sweep(h.k, pan, beam); pan *= sign; tilt = m_->lean; break;
    case SPIN: { long lap; double u; spin(h.k, sign, key, lag, pan, tilt, beam, lap, u);
      if (m_->flags & RESET_SPIN) {                                // entering: wait dark at the start of the first lap it may light
        long nxt; bool open = h.has_lit_from;
        if (!open) { nxt = lap + (u > 0.02 ? 1 : 0); if (in_->now - glide_t0_ >= ENTRY_GLIDE_S) { h.lit_from = nxt; h.has_lit_from = open = true; } }
        else nxt = h.lit_from;
        if (lap < nxt || !open) { pan = -spin_r() * sign; tilt = spin_lean(key, nxt); beam = 0.0; }
      }
      break; }
    case STATION: station(sign, h.d, pan, tilt, beam); break;
    case STROKE: stroke(h.k, h.side, pan, tilt, beam); break;
    case HOP: { const long m = (long)floor(phase_); const double u = phase_ - m; double p0, t0, p1, t1; waypoint(key, m, p0, t0); waypoint(key, m + 1, p1, t1);
      const double L = lit_share(HOP) - DARK_FADE_S / cycle_s_, f = ease((u - L - DARK_FADE_S / cycle_s_) * cycle_s_ / dark_move(HOP));
      pan = (p0 + (p1 - p0) * f) * sign; tilt = t0 + (t1 - t0) * f; beam = u < L ? 1.0 : 0.0; break; }
    case RIPPLE_MOVE: {                                            // follows the wave that lights it, through two slow filters
      if (!h.has_rip) { h.rip_pan = h.mid_pan = m_->az; h.rip_tilt = h.mid_tilt = m_->lean; h.has_rip = true; }
      double wp = h.rip_pan, wt = h.rip_tilt;
      if (h.rip.lit) {
        double u = 2.0 * ease(h.rip.prog) - 1.0;
        if (h.rip.way < 2) { wp = m_->az + m_->pan * (h.rip.way == 0 ? u : -u); wt = m_->lean; } else { wp = m_->az; wt = m_->lean + m_->pan2 * (h.rip.way == 2 ? u : -u); }
      }
      const double a = in_->dt / 1.4;
      h.mid_pan += (wp - h.mid_pan) * a; h.mid_tilt += (wt - h.mid_tilt) * a;
      h.rip_pan += (h.mid_pan - h.rip_pan) * a; h.rip_tilt += (h.mid_tilt - h.rip_tilt) * a;
      pan = h.rip_pan; tilt = h.rip_tilt; break; }
    default: pan = m_->pan * sign; tilt = m_->lean;
  }
  const double aim = head_aim(h.aim); pan += aim;
  if (m_->block == ORBIT || m_->block == SWING || m_->block == LISS) { double c = m_->az * sign + aim; pan += c > 180.0 ? -360.0 : (c < -180.0 ? 360.0 : 0.0); }
}

bool Heads::rollout(const Head &h, double &pan, double &tilt, double &w, bool &lit) {
  if (ro_scene_ < 0 || ro_scene_ != scene_) return false;
  if (sits_out_x(h)) return false;
  const double u = in_->now - ro_t_, a = RO[0], hd = RO[1], b = RO[2], e = RO[3];
  if (u >= a + hd + b + e) { ro_scene_ = -1; return false; }
  const double aim = head_aim(h.aim), xp = 125.0 * h.side + aim, xt = 50.0, fp = 30.0 * h.side + aim, ft = 70.0; w = 1.0; lit = true;
  if (u < a) { double f = ease(u / a); pan = h.ro_pan + (xp - h.ro_pan) * f; tilt = h.ro_tilt + (xt - h.ro_tilt) * f; }
  else if (u < a + hd) { pan = xp; tilt = xt; }
  else if (u < a + hd + b) { double f = ease((u - a - hd) / b); pan = xp + (fp - xp) * f; tilt = xt + (ft - xt) * f; }
  else { pan = fp; tilt = ft; w = 1.0 - ease((u - a - hd - b) / e); lit = !(m_->flags & RESET_SPIN); }
  return true;
}

// ---- fitting a scene's move inside the limits ----
static bool full_turn(int s) { return s == S_SIREN || s == 25 || s == 19 || s == 20 || s == S_DISCO; }     // whole turns by design (lightsabers, radar, jellyfish)
static bool faces_inside(double p, double lo, double hi) { for (int m = -720; m <= 720; m += 360) if (lo <= p + m && p + m <= hi) return true; return false; }
static double squeeze_(double a, double b, double lo, double hi, double p) {
  if (a >= lo && b <= hi) return clamp_(p, lo, hi);                // fits, but it may still wander past what was measured
  double t0 = fmax(a, lo), t1 = fmin(b, hi); if (t1 - t0 < 10.0) { t0 = lo; t1 = hi; }
  return b - a < 1e-6 ? clamp_(p, lo, hi) : clamp_(t0 + (p - a) * ((t1 - t0) / (b - a)), lo, hi);
}
static struct Probe { Heads run; HeadIn in; int head = -1, j = 0; double phase = 0, now = 0, cyc = 0, pose[401][2]; } probe;    // the move, played ahead on a copy
void Heads::unmeasure() { for (int i = 0; i < n_; i++) { h_[i].measured = false; h_[i].fit = 1.0; } if (probe.head >= 0) probe.head = -1; }
void Heads::aim(int i, const HeadAim &a) {
  const HeadAim &o = h_[i].aim; bool same_ = o.has == a.has && o.hung == a.hung && o.no_ball == a.no_ball;
  for (int s = 0; s < SPOTS && same_; s++) if (a.is(s) && (a.pan[s] != o.pan[s] || a.tilt[s] != o.tilt[s])) same_ = false;
  if (!same_) { h_[i].aim = a; unmeasure(); }
}
// Four cycles of the move for swivel i. True once its reach is known.
bool Heads::measure_one(int i, const double *lim) {
  Head &h = h_[i]; if (h.measured) return true;
  if (probe.head >= 0 && probe.head != i) return false;            // another one is being measured
  if (probe.head < 0) {
    probe.head = i; probe.j = 0; probe.run = *this; probe.in = *in_; probe.run.in_ = &probe.in; probe.phase = phase_; probe.now = in_->now; probe.cyc = cycle_s_ > 0 ? cycle_s_ : 4.0;
  }
  const int total = 400 / stride_ + 1;
  for (; probe.j < total && left_ > 0; probe.j++, left_--) {
    const double f = probe.j * stride_ / 100.0; double w;
    probe.run.phase_ = probe.phase + f; probe.in.now = probe.now + f * probe.cyc;
    probe.run.pose(probe.run.h_[i], probe.pose[probe.j][0], probe.pose[probe.j][1], w);
  }
  if (probe.j < total) return false;
  h.lo = h.hi = probe.pose[0][0]; h.span[0] = h.span[1] = fabs(probe.pose[0][1]); h.fold = false;
  for (int j = 1; j < total; j++) { const double p = probe.pose[j][0], t = fabs(probe.pose[j][1]); h.lo = fmin(h.lo, p); h.hi = fmax(h.hi, p); h.span[0] = fmin(h.span[0], t); h.span[1] = fmax(h.span[1], t); }
  if (lim) for (int j = 0; j < total && !h.fold; j++) h.fold = probe.pose[j][1] < -5.0 && !faces_inside(squeeze_(h.lo, h.hi, lim[0], lim[1], probe.pose[j][0]) + 180.0, lim[0], lim[1]);
  probe.head = -1; return h.measured = true;
}
double Heads::squeeze(const Head &h, const double *lim, double p) const {
  const double plain = clamp_(p, lim[0], lim[1]); if (!h.measured) return plain;
  const double fit = squeeze_(h.lo, h.hi, lim[0], lim[1], p); return h.fit >= 1.0 ? fit : plain + (fit - plain) * ease(h.fit);
}
double Heads::fold_tilt(double t) const { return m_->block == SWING ? (clamp_(t, -m_->pan, m_->pan) + m_->pan) / 2.0 : fabs(t); }

// ---- colour ----
void Heads::write_dimmer(Head &h) {
  const double lvl = h.dim * h.lvl;
  if (lvl < 0.15) h.cut = true; else if (lvl > 0.20) h.cut = false;     // a faint beam looks worse than none
  const double out = h.cut ? 0.0 : (h.kind == HEAD_WHEEL ? lvl : h.dim);
  h.dimmer = byte_of(out * 255); if (h.kind == HEAD_WHEEL) h.dimmer = gamma22(h.dimmer);
}
void Heads::set_wheel(Head &h, Rgb c) {
  if (maxc(c) > 0) { h.last = c; h.has_last = true; } else if (hold_dark_) c = h.has_last ? h.last : Rgb{0, 0, 0};
  if (h.has_tint) c = scaled(h.tint, maxc(c) / 255.0);
  double lvl;
  if (h.ov_on) { lvl = (int)nearbyint(255 * h.ov_lvl) / 255.0; c = h.ov_tinted ? h.ov_col : Rgb{255, 255, 255}; }
  else if (h.blank) lvl = 0.0;
  else if (full_ == FULL) { lvl = 1.0; c = Rgb{255, 255, 255}; }
  else if (full_ == COLOUR) { if (maxc(c) == 0) c = h.has_tint ? h.tint : (h.has_last ? h.last : fallback_); lvl = 1.0; }
  else {
    lvl = maxc(c) / 255.0;
    if (white_only_ && lvl > 0) c = Rgb{255, 255, 255};
    else if (maxc(c) >= 24) { h.hue = c; h.has_hue = true; }
    else if (wheel_floor_ > 0) c = h.has_hue ? h.hue : fallback_;
    lvl = fmax(lvl, wheel_floor_);
  }
  if (h.slot && !h.ov_on && !white_only_ && full_ != FULL) h.colour = h.slot;
  else if (maxc(c)) h.colour = wheel_colour(c, h.colour);
  h.lvl = lvl; write_dimmer(h);
}
void Heads::set_rgb(Head &h, Rgb c) {
  if (h.kind == HEAD_WHEEL) { set_wheel(h, c); return; }
  if (maxc(c) > 0) { h.last = c; h.has_last = true; } else if (hold_dark_) c = h.has_last ? h.last : Rgb{0, 0, 0};
  if (h.has_tint) c = scaled(h.tint, maxc(c) / 255.0);
  int w;
  auto split = [&]() { w = minc(c); c.r -= w; c.g -= w; c.b -= w; };    // the white LED takes the part all three share
  if (h.ov_on) { w = (int)nearbyint(255 * h.ov_lvl); c = h.ov_tinted ? scaled(h.ov_col, w / 255.0) : Rgb{(uint8_t)w, (uint8_t)w, (uint8_t)w}; }
  else if (h.blank) { c = Rgb{0, 0, 0}; w = 0; }
  else if (full_ == FULL) { c = Rgb{255, 255, 255}; w = 255; }
  else if (full_ == COLOUR) {
    if (maxc(c) == 0) c = h.has_tint ? h.tint : (h.has_last ? h.last : fallback_);
    int m = maxc(c); c = scaled(c, 255.0 / (m < 1 ? 1 : m)); split();
  } else if (white_only_) { w = maxc(c); c = Rgb{0, 0, 0}; }
  else {
    if (rgb_floor_ > 0) {
      const double lvl = fmax(maxc(c) / 255.0, rgb_floor_);
      if (maxc(c) >= 24) { h.hue = c; h.has_hue = true; } else c = h.has_tint ? h.tint : (h.has_hue ? h.hue : fallback_);
      int m = maxc(c); c = scaled(c, 255.0 * lvl / (m < 1 ? 1 : m));
    }
    split();
  }
  h.rgbw[0] = gamma22(c.r); h.rgbw[1] = gamma22(c.g); h.rgbw[2] = gamma22(c.b); h.rgbw[3] = gamma22(w);
  int m = maxc(c); if (w > m) m = w;
  h.lvl = h.blank && !h.ov_on ? 1.0 : m / 255.0; write_dimmer(h);
}
void Heads::paint(int i, Rgb c) { h_[i].paint = h_[i].placed ? c : Rgb{0, 0, 0}; set_rgb(h_[i], h_[i].paint); }

// The colour the swivels are on. A wheel can't glide between colours, so a drifting stage colour is taken up only now and then, when a
// move ends its cycle or a beam is dark anyway. A new scene, or a colour somebody picks, is taken at once.
void Heads::colour_tick(const bool *lit, int nwheels, Rgb &out) {
  const double now = in_->now; const Rgb lc = in_->live;
  if (!has_staged_ || !same(in_->staged, staged_)) { if (has_staged_) colour_open_ = now + 0.5; staged_ = in_->staged; has_staged_ = true; }
  const bool picked = now < colour_open_; const Block b = m_->block; long cyc;
  if (m_->beats > 0 || (b == STATION && !(m_->flags & STAY))) cyc = (long)floor(phase_ + (b == ORBIT || b == SWING || b == SWAY ? 0.25 : 0.0));
  else cyc = (long)floor(beats_ / 4.0);
  const bool edge = !has_cyc_ || cyc != colour_cyc_; colour_cyc_ = cyc; has_cyc_ = true;
  if (!nwheels) { for (int i = 0; i < n_; i++) h_[i].slot = 0; has_colour_ = false; out = lc; return; }
  const bool mixed = m_->flags & MIXED, due = beats_ - colour_beat_ >= (mixed ? 8.0 : 32.0); bool dark = false;
  for (int i = 0; i < n_; i++) if (lit[i] && (h_[i].beam <= 0.0 || h_[i].cut)) dark = true;
  if (has_colour_ && !picked && now - glide_t0_ >= 0.5 && !(due && (edge || dark))) { out = colour_; return; }
  colour_beat_ = beats_; colour_ = picked ? in_->staged : lc; has_colour_ = true;
  const int split = m_->split[0] ? wheel_split(colour_, m_->split) : 0;
  for (int i = 0; i < n_; i++) {
    Head &h = h_[i];
    if (!lit[i] || scene_ == S_CHECKERS) h.slot = 0;
    else h.slot = split ? split : wheel_colour(mixed && h.has_last ? h.last : colour_, h.slot);
  }
  out = colour_;
}
// The RGB swivels show what the Color-Wheel ones can: the same whole colour, or one half each of a half-and-half beam.
void Heads::match_tints(Rgb col, int first, bool *has, Rgb *tint) const {
  if (first < 0 || (m_->flags & MIXED) || scene_ == S_CHECKERS || scene_ == S_SIREN) return;
  Rgb cols[2]; int n = 0; const int v = h_[first].slot;
  for (int i = 0; i < 6; i++) if (SPLITS[i].v == v) { cols[0] = of(SPLITS[i].a); cols[1] = of(SPLITS[i].b); n = 2; }
  if (n) { double hh, s; hue_sat(col, hh, s); if (s < WHITE_SAT) return; }     // a white stage: they can be white, which no split has
  else for (int i = 0; i < 8; i++) if (SLOTS[i].v == v) { cols[0] = of(SLOTS[i].rgb); n = 1; }
  if (!n) return;
  for (int k = 0, i = 0; k < n_; k++) if (h_[order_[k]].kind == HEAD_LASER) { has[order_[k]] = true; tint[order_[k]] = cols[i++ % n]; }
}
Rgb Heads::checker_tint(int k, Rgb c) const {
  const long hop = (long)floor(phase_ + 1.0 - lit_share(HOP)), odd = (((k + hop) % 2) + 2) % 2;
  return odd || maxc(c) <= 0 ? Rgb{255, 255, 255} : c;
}

// ---- the ring ----
enum Hue { H_NONE = -1, H_RED, H_YELLOW, H_GREEN, H_CYAN, H_BLUE, H_MAGENTA, H_WHITE };
static int hue_name(Rgb c) {
  if (maxc(c) < 8) return H_NONE;
  if (minc(c) / (double)maxc(c) > 0.55) return H_WHITE;
  double h, s; hue_sat(c, h, s); h *= 360.0;
  return h < 20 || h >= 330 ? H_RED : h < 70 ? H_YELLOW : h < 160 ? H_GREEN : h < 200 ? H_CYAN : h < 260 ? H_BLUE : H_MAGENTA;
}
int Heads::ring_breathe(int lo, int hi) const { return (int)nearbyint(lo + (hi - lo) * (0.5 + 0.5 * cos(TAU * (in_->now - glide_t0_) / 16.0))); }
int Heads::ring_pattern(const Head &lead, int spd) {
  //                               red yellow green cyan blue magenta white
  static const uint8_t PAIR[7]   = {80, 60, 70, 70, 80, 80, 10}, SINGLE[7] = {130, 150, 120, 0, 140, 0, 10}, AURORA[7] = {80, 60, 60, 70, 70, 80, 10};
  int want;
  if (scene_ == S_DISCO || scene_ == S_RAINBOW) want = 40;
  else if (scene_ == S_STROBE || scene_ == S_AUDIENCE || scene_ == S_STAGE) want = 10;
  else {
    const uint8_t *fam = AURORA; int hue; double h, s;
    if (scene_ == S_SIREN) {
      if (in_->siren_known) { h = in_->siren_h; s = in_->siren_s; } else hue_sat(in_->live, h, s);
      hue = hue_name(hue_rgb(h, s, 1.0)); fam = PAIR;
    } else {
      const Rgb c = maxc(lead.paint) >= 8 ? lead.paint : (lead.has_last ? lead.last : lead.paint); hue = hue_name(c);
      if (scene_ == S_SPARKLE) { fam = SINGLE; hue_sat(c, h, s); h *= 360.0; if (hue == H_CYAN) hue = h < 180 ? H_GREEN : H_BLUE; else if (hue == H_MAGENTA) hue = h < 295 ? H_BLUE : H_RED; }
    }
    want = hue == H_NONE ? (ring_ ? ring_ : fam[H_GREEN]) : fam[hue];
    const double slow = 1.0 / 3.55, turn = 1.155 / (slow + fmax(0.0, spd - 70) * (1.0 / 1.15 - slow) / (200 - 70));
    if (!ring_ || (ring_ != want && in_->now - ring_t_ >= fmax(turn, 8.0))) { ring_ = want; ring_t_ = in_->now; }
    want = ring_;
  }
  if (scene_ != S_RAINBOW && (pyfloordiv((double)beat_index(clampd(in_->beat_s, 0.25, 2.0)), 16.0) & 1))
    want = want == 60 ? 170 : want == 80 ? 180 : want == 70 ? 70 : want == 40 ? 200 : want;       // its twin that spins the other way
  return want;
}

// ---- the Disco Ball ----
// The switch holds the swivels on the ball except in the big moments: a Hold scene, Hollywood, the crossed beams, a held button.
bool Heads::ball_wanted() const {
  if (scene_ == DISCO_BALL) return true;
  if (!in_->ball || scene_ == S_OFF || scene_ == S_DIM || scene_ == HOLLYWOOD || scene_ == S_STROBE || scene_ == S_EVERYWHERE || scene_ == S_SIREN || scene_ == 25 || scene_ == S_STAGE || scene_ == S_AUDIENCE) return false;
  return !(ro_scene_ >= 0 && ro_scene_ == scene_) && held_ != scene_;
}
bool Heads::ball_rgb(Rgb &c) { return ball_c_.step(in_->now, scene_, in_->white, speed(), in_->drifting, c); }
bool BallColour::step(double now, int scene, bool white, int speed, bool drifting, Rgb &c) {
  static const double CYCLE_S[4] = {48, 24, 12, 6};
  if (scene != DISCO_BALL || white) { has_t = false; return false; }
  if (has_t && drifting) ph = pymod(ph + fmin(1.0, now - t) / CYCLE_S[speed], 1.0);
  t = now; has_t = true; c = hue_rgb((int)(ph * 96) % 96 / 96.0, 1.0, 1.0); return true;
}

// ---- one tick (HeadMotion._tick) ----
void Heads::tick(const HeadIn &given) {
  HeadIn in = given; in.beat_s = clampd(in.beat_s, 0.25, 2.0); in_ = &in;
  const double now = in.now, dt = in.dt, beat_s = in.beat_s;
  if (in.scene != scene_) changed(in.scene, now);
  const int sp = speed(); const uint16_t fl = m_->flags; const Block block = m_->block;
  beats_ += dt / beat_s;
  ball_on_ = ball_wanted();
  const bool chase = in.chase && !(fl & NO_X);
  whip_ = chase && scene_ == S_RAINBOW;
  if (m_->pattern != KEEP) pattern_ = m_->pattern;
  hold_w_ = approach(hold_w_, chase, dt, 0.4, 1.5);
  const double hold_mult = 1.0 + (1.75 - 1.0) * ease(hold_w_);
  if (fl & LOWS) {
    const double *want = LOW_ROWS[sp];
    if (!has_low_ || now == glide_t0_) { low_[0] = want[0]; low_[1] = want[1]; has_low_ = true; }
    else { const double k = fmin(1.0, dt / 0.6); for (int i = 0; i < 2; i++) low_[i] = fabs(want[i] - low_[i]) < 0.05 ? want[i] : low_[i] + (want[i] - low_[i]) * k; if (k < 1.0 && (low_[0] != want[0] || low_[1] != want[1])) unmeasure(); }
  }
  if (m_->beats > 0) {
    const double surge = 1.0 + (block == ORBIT || block == DRIFT ? 0.3 : 0.0) * sin(TAU * beats_ / 32.0);
    double rate = pace(scene_) * surge * hold_mult / (m_->beats * beat_s);
    rate = fmin(rate, hold_mult / fmax(0.1, min_cycle()));
    if (m_->swing > 0) rate = surge * hold_mult / (m_->swing * SWING_S[sp]);
    cycle_s_ = 1.0 / rate; phase_ += dt * rate;
    if (entry_) {                                                  // the first lap begins ENTRY_S from now (after the X, if there is one)
      entry_ = false; double s = ENTRY_S; if (ro_scene_ >= 0) s += RO[0] + RO[1] + RO[2] + RO[3];
      phase_ = floor(phase_) + 1.0 - fmin(1.0, s * rate);
    }
  }
  if (block == STATION) {
    cycle_s_ = STATION_IN_S + m_->hold[sp] * beat_s / hold_mult + dark_s(SPIN);
    if (ro_scene_ < 0 || now - ro_t_ >= RO[0] + RO[1] + RO[2]) phase_ += dt / cycle_s_;
  }
  double g;
  if ((fl & SPOT) && ro_scene_ < 0) { double x = clampd((now - glide_t0_) / SPOT_GLIDE_S, 0.0, 1.0); g = 1.0 - (1.0 - x) * (1.0 - x) * (1.0 - x); }
  else g = ease((now - glide_t0_) / (fl & RESET_SPIN ? ENTRY_GLIDE_S : (m_->swing > 0 ? HOLD_GLIDE_S : GLIDE_S)));
  // Ocean, Sparkle and Stars belong to the lasers: the Color-Wheel swivels sit them out if a laser swivel is there to carry them.
  bool laser_head = false; for (int i = 0; i < n_; i++) if (h_[i].kind == HEAD_LASER && h_[i].placed) laser_head = true;
  bool out_of_it[MAX_HEADS]; for (int i = 0; i < n_; i++) out_of_it[i] = (fl & WHEEL_OFF) && in.lasers && laser_head && h_[i].kind == HEAD_WHEEL;
  if (scene_ == DISCO_BALL) for (int i = 0; i < n_; i++) out_of_it[i] = h_[i].aim.no_ball;
  const bool ring = m_->role == RING || m_->role == RING_ONLY || m_->role == LASER_RING;
  bool lasers[MAX_HEADS];
  for (int i = 0; i < n_; i++) {
    Head &h = h_[i]; bool on = false;
    if (scene_ == S_OCEAN) { on = (beat_index(beat_s * SPEED_BEATS_[sp] / 2.0) % 2 == 0) == (h.side > 0);       // side to side
      if (on && !h.laser_run) { h.laser_run = true; h.laser_t = now; } else if (!on && h.laser_run) { if (now - h.laser_t < 0.5) on = true; else h.laser_run = false; } }
    else if (scene_ == S_STARS || scene_ == S_SPARKLE) { on = true; if (!h.laser_run) { h.laser_run = true; h.laser_t = now; } }
    lasers[i] = on && in.lasers;
    h.hand_w = approach(h.hand_w, h.hand && h.placed, dt, 0.6, 1.5);
  }
  Role role = m_->role;
  if (!in.lasers && (role == LASER_RING || role == LASER_ONLY)) role = role == LASER_RING ? RING : LIGHT;        // no lasers: their scenes get light instead
  if (held_ >= 0 && (held_ != scene_ || now - held_t_ > 60.0)) held_ = -1;
  const bool held = held_ >= 0 && scene_ != S_STROBE && scene_ != S_OFF, waking = ro_scene_ >= 0 && ro_scene_ == scene_;
  // The swivels travel to the ball and their white comes on all at once, when the last one has arrived and sat still a moment.
  bool ball_on = false, ball_lit_now = false, any_ball = false;
  for (int i = 0; i < n_; i++) if (!h_[i].aim.no_ball) any_ball = true;
  if (!any_ball || in.point >= 0 || !ball_wanted()) { for (int i = 0; i < n_; i++) h_[i].has_arr = false; ball_show_ = false; }
  else {
    ball_on = true; bool there = true; double last = -1e18;
    for (int i = 0; i < n_; i++) if (!h_[i].aim.no_ball) there = there && h_[i].has_arr;
    for (int i = 0; i < n_; i++) if (h_[i].has_arr) last = fmax(last, h_[i].arr);
    if (!ball_show_ && there && now - last >= 0.1) ball_show_ = ball_lit_now = true;
  }
  const bool wo = fl & WHITE_LED, hd = block == SPIN || block == STATION;
  fallback_ = maxc(in.live) > 0 ? in.live : Rgb{255, 255, 255};
  const int full = (held || waking) && m_->full != FULL ? COLOUR : m_->full;
  bool lit[MAX_HEADS]; int nw = 0, first = -1;
  for (int i = 0; i < n_; i++) { lit[i] = h_[i].kind == HEAD_WHEEL && h_[i].placed && !out_of_it[i]; if (lit[i]) { nw++; if (first < 0 || h_[i].addr < h_[first].addr) first = i; } }
  int slots[MAX_HEADS]; for (int i = 0; i < n_; i++) slots[i] = h_[i].slot;
  Rgb colour; colour_tick(lit, nw, colour);
  const double wf = fl & WHEEL_BLINK ? 0.0 : 0.5 * in.max_wheel, rf = fl & RGB_FLOOR ? 0.5 * in.max_level : 0.0;
  bool repaint = !has_looks_ || wo != white_only_ || hd != hold_dark_ || full != full_ || wf != wheel_floor_ || rf != rgb_floor_;
  for (int i = 0; i < n_; i++) if (slots[i] != h_[i].slot) repaint = true;
  has_looks_ = true; white_only_ = wo; hold_dark_ = hd; full_ = full; wheel_floor_ = wf; rgb_floor_ = rf;
  const bool dark_moves = (block == SPIN && (fl & RESET_SPIN)) || block == HOP || block == SWEEP || block == STATION;
  aim_most_ = 0; for (int i = 0; i < n_; i++) aim_most_ = fmax(aim_most_, fabs(head_aim(h_[i].aim)));
  left_ = budget_;
  bool has_t[MAX_HEADS] = {false}; Rgb tint[MAX_HEADS] = {};
  match_tints(colour, first, has_t, tint);
  for (int i = 0; i < n_; i++) if (h_[i].hand && h_[i].placed) has_t[i] = false;
  Rgb siren[2] = {}; long flip = 0;
  if (scene_ == S_SIREN) {
    static const double FLIPS[4] = {0.5, 1, 2, 4}; double h, s;
    if (in.siren_known) { h = in.siren_h; s = in.siren_s; } else hue_sat(in.live, h, s);
    siren[0] = hue_rgb(h, s, 1.0); siren[1] = hue_rgb(hue_add(h, 0.5), s, 1.0);
    if (first >= 0) for (int i = 0; i < 6; i++) if (SPLITS[i].v == h_[first].slot) { siren[0] = of(SPLITS[i].a); siren[1] = of(SPLITS[i].b); }
    flip = beat_index(beat_s / FLIPS[sp]) & 1;
  }
  bool all_dark = n_ > 0; double lits = 0;
  for (int k = 0; k < n_; k++) {
    const int i = order_[k]; Head &h = h_[i]; double pan, tilt, want;
    pose(h, pan, tilt, want);
    double lim[2]; const int own = scene_ == S_STAGE ? SP_STAGE : SP_AUDIENCE;
    const bool turns = !full_turn(scene_) && head_limits(h.aim, lim[0], lim[1]), leans = h.aim.is(SP_LIMIT_F) || h.aim.is(SP_LIMIT_B); bool aimed = false, fits = false, fold = false;
    if (out_of_it[i] && (fl & WHEEL_OFF)) { pan = 0; tilt = 0; }                       // dark for the whole scene: straight up and still
    else if ((fl & SPOT) && h.aim.is(own)) {                       // aimed by hand: the scene's own sway round that place, and no limits
      double cp, ct; spot_default(h.aim, own, h.side, cp, ct); pan = h.aim.pan[own] + pan - cp; tilt = h.aim.tilt[own] + tilt - ct; aimed = true;
    } else if (turns || leans) {
      if (h.measured) h.fit = fmin(1.0, h.fit + dt / 0.8); else if (!measure_one(i, turns ? lim : nullptr)) h.fit = 0.0;
      if (turns) { pan = squeeze(h, lim, pan); fold = h.measured ? h.fold : tilt < 0.0 && !faces_inside(pan + 180.0, lim[0], lim[1]); if (fold) tilt = fold_tilt(tilt); fits = true; }
      if (leans) { const double plain = head_guard(h.aim, pan, tilt); tilt = h.measured ? plain + (head_guard(h.aim, pan, tilt, h.span) - plain) * (h.fit >= 1.0 ? 1.0 : ease(h.fit)) : plain; }
    }
    if (scene_ == S_SIREN) { has_t[i] = true; tint[i] = siren[(k + flip) % 2]; }
    else if (scene_ == S_CHECKERS) { has_t[i] = true; tint[i] = checker_tint(k, colour); }
    if (scene_ == S_HEARTBEAT) { static const double STRIDE[4] = {8, 4, 2, 1}; if (!(beat_frac(beat_s * STRIDE[sp]) < 0.45)) want = 0.0; }
    if (g < 1.0 && h.has_from) { pan = h.from_pan + (pan - h.from_pan) * g; tilt = h.from_tilt + (tilt - h.from_tilt) * g; }
    if (role == DARK || ((role == RING_ONLY || role == LASER_RING || role == LASER_ONLY) && h.kind != HEAD_WHEEL)) want = 0.0;
    if (full_ != NONE || repaint) set_rgb(h, h.paint);
    double rp, rt, w; bool ro_lit;
    if (rollout(h, rp, rt, w, ro_lit)) { if (fits) { rp = squeeze(h, lim, rp); if (fold) rt = fold_tilt(rt); } pan += (rp - pan) * w; tilt += (rt - tilt) * w; if (ro_lit) want = 1.0; }
    const double hw = ease(h.hand_w); const bool hand = h.hand && h.placed;
    if (hw > 0.0) {                                                // a finger on its dot: the spot mid-stage
      double c, l; head_spot(h.aim, SP_STAGE, h.side, c, l);
      pan += (c - pan) * hw; tilt += (l - tilt) * hw;
    }
    const bool pt = in.point >= 0 && in.point < SPOTS, ball = !pt && !h.aim.no_ball && ball_wanted(), ov = pt || ball;      // Pointing is open: this spot, in white. Else the ball
    h.ov = ov;
    h.ov_w = approach(h.ov_w, ov, dt, 0.6, 1.5);
    const bool shown = pt || (ball && ball_show_); Rgb bc = Rgb{0, 0, 0}; const bool tinted = ball && ball_show_ && ball_rgb(bc);      // on its way: no takeover yet, the scene's own light stays on
    const double lvl = !pt || in.edit < 0 || in.edit == i ? 1.0 : 0.3;
    if (shown != h.ov_on || (shown && (lvl != h.ov_lvl || tinted != h.ov_tinted || (tinted && !same(bc, h.ov_col))))) { h.ov_on = shown; h.ov_lvl = lvl; h.ov_tinted = tinted; h.ov_col = bc; set_rgb(h, h.paint); }
    if (ball) head_spot(h.aim, SP_BALL, h.side, h.ov_tp, h.ov_tt);
    if (pt) { head_spot(h.aim, in.point, h.side, h.ov_tp, h.ov_tt); if (in.point == SP_LIMIT_L || in.point == SP_LIMIT_R) h.ov_tt = MAX_LEAN; }   // a turn limit: level, so the wall end is easy to see
    if (h.ov_w <= 0.0) h.has_ov_pos = h.has_dist = false;
    else {
      if (!h.has_ov_pos) { h.ov_p = pan; h.ov_t = tilt; h.has_ov_pos = true; }
      if (pt && in.edit == i) { h.ov_p = h.ov_tp; h.ov_t = h.ov_tt; }        // being aimed: follow the finger
      else {
        double s = 180.0 * dt; h.show_p = h.show_t = 0.0;
        if (ball) {                                                // all land on the ball at the same instant: the nearer ones go slower, with a little sweep that dies away
          h.ov_dist = fmax(fabs(h.ov_p - h.ov_tp), fabs(h.ov_t - h.ov_tt)); h.has_dist = true; double far = 0;
          for (int j = 0; j < n_; j++) if (h_[j].has_dist) far = fmax(far, h_[j].ov_dist);
          if (far > 1.0) { s = s * h.ov_dist / far; const double amp = 25.0 * (1.0 - h.ov_dist / far) * fmin(1.0, far / 180.0), ph = TAU * 1.2 * now + h.addr; h.show_p = amp * sin(ph); h.show_t = amp * cos(ph); }
        } else h.has_dist = false;
        h.ov_p += clampd(h.ov_tp - h.ov_p, -s, s); h.ov_t += clampd(h.ov_tt - h.ov_t, -s, s);
      }
      if (ball) { if (h.ov_w >= 1.0 && fmax(fabs(h.ov_p - h.ov_tp), fabs(h.ov_t - h.ov_tt)) < 1.0) { if (!h.has_arr) { h.has_arr = true; h.arr = now; } } else h.has_arr = false; }
      const double e = ease(h.ov_w), sp_ = ov ? h.show_p : 0.0, st_ = ov ? h.show_t : 0.0; pan += (h.ov_p + sp_ - pan) * e; tilt += (h.ov_t + st_ - tilt) * e;
    }
    if (held || ov) want = 1.0;
    tilt = clampd(tilt, -MAX_LEAN, MAX_LEAN); pan = clampd(pan, -MAX_PAN, MAX_PAN);
    // The eye guard has the last word on every scene, whatever blended in above. Only a beam on its way to, on or back from a place aimed by hand passes.
    if (!(aimed || hw > 0.0 || h.ov_w > 0.0)) tilt = head_guard(h.aim, pan, tilt);
    h.pan = pan; h.tilt = tilt; h.has_pos = true;
    if (hand) want = 1.0; else if (out_of_it[i] && !ov) want = 0.0;
    double b = h.beam; const double step = dt / (scene_ == S_DISCO ? 0.04 : (scene_ == S_HEARTBEAT ? 0.08 : 0.3));
    b = ov && ball_on && ball_lit_now ? want : (want > b ? fmin(want, b + step) : fmax(want, b - step)); h.beam = b;
    const bool dark = dark_moves && b < 0.5 && !hand && !ov && !held;     // dark and travelling: ring and laser off too
    double lv = h.laser_lv, target = lasers[i] && !dark ? 1.0 : 0.0, fade = dark ? 0.1 : 1.0;
    if (scene_ == S_SPARKLE) { const double ph = TAU * 0.37 * h.d, x = h.side * (0.6 * sin(TAU * beats_ / 12.0 + ph) + 0.4 * sin(TAU * beats_ / 19.4 + 1.7 * ph)); target *= 0.0 + (1.0 - 0.0) * (0.5 + 0.5 * x); }
    if (h.hand_w > 0.0 || h.ov_w > 0.0) { target = 0.0; fade = 0.0; }
    lv = fade <= 0.0 ? target : (target > lv ? fmin(target, lv + dt / fade) : fmax(target, lv - dt / fade)); h.laser_lv = lv;
    const bool blank = (((role == RING_ONLY || role == LASER_RING || role == LASER_ONLY) && !held && !hand) || lv >= 0.02) && !ov && h.kind != HEAD_WHEEL;
    if (blank != h.blank) {
      if (!blank) { h.dim = h.beam; write_dimmer(h); }
      h.blank = blank; set_rgb(h, h.paint);
    }
    all_dark = all_dark && dark; lits += full_ != NONE ? 1.0 : maxc(h.paint) / 255.0;
    if (h.aim.hung) {                                              // hung from the truss: the same beam, turned over. It cannot aim above level
      if (tilt < 0.0) { pan += 180.0; tilt = -tilt; }
      pan = 2.0 * AIM_DEG - pan; if (fabs(pan) > 225.0) pan = pymod(pan + 180.0, 360.0) - 180.0;
      const double half = h.kind == HEAD_WHEEL ? 135.0 : 90.0; pan = clampd(pan, -225.0, 225.0); tilt = clampd(180.0 - tilt, -half, half);
    }
    if (h.kind == HEAD_WHEEL) { h.pan_v = byte_of(106.75 + pan / 540.0 * 255.0); h.tilt_v = byte_of(128 + tilt / 270.0 * 255.0); if (h.fine) { split_of(106.75 + pan / 540.0 * 255.0, h.pan_v, h.pan_f); split_of(128 + tilt / 270.0 * 255.0, h.tilt_v, h.tilt_f); } }
    else {
      h.pan_v = byte_of(128 + pan / 450.0 * 255.0); h.tilt_v = byte_of(128 + tilt / 180.0 * 255.0);
      h.laser = !in.lasers || lv < 0.02 ? 0 : byte_of(40 + (255 - 40) * (1.0 - (1.0 - fmin(1.0, lv)) * (1.0 - fmin(1.0, lv))));
    }
    h.dim = blank ? 1.0 : b; write_dimmer(h);
  }
  if (n_) {                                                        // one ring pattern and speed on every swivel
    const double want = clampd(30.0 * pace(scene_) * (60.0 / beat_s / 120.0) * (0.5 + 0.8 * (lits / n_)), 10, 150);
    if (!has_ring_spd_) { ring_spd_ = want; has_ring_spd_ = true; }
    ring_spd_ += (want - ring_spd_) * fmin(1.0, dt / 1.0);
    int spd = (int)nearbyint(ring_spd_);
    if (scene_ == S_AURORA) spd = ring_breathe(70, 170); else if (ring) spd = ring_breathe(30, 255);
    const int val = ring && !all_dark ? ring_pattern(h_[order_[0]], spd) : 0;
    for (int i = 0; i < n_; i++) { h_[i].ring = out_of_it[i] || h_[i].ov ? 0 : val; h_[i].ring_speed = spd < 0 ? 0 : (spd > 255 ? 255 : spd); }
  }
  bool was[MAX_HEADS]; Rgb old[MAX_HEADS];
  for (int i = 0; i < n_; i++) { was[i] = h_[i].has_tint; old[i] = h_[i].tint; h_[i].has_tint = has_t[i]; h_[i].tint = tint[i]; }
  for (int i = 0; i < n_; i++) if (was[i] != has_t[i] || (has_t[i] && !same(old[i], tint[i]))) set_rgb(h_[i], h_[i].paint);
  in_ = nullptr;
}

void Heads::park(uint8_t *dmx) const {
  for (int i = 0; i < n_; i++) {
    const Head &h = h_[i]; uint8_t *c = dmx + h.addr; memset(c, 0, h.fine ? 11 : h.kind == HEAD_WHEEL ? 9 : 13);
    if (h.fine) { c[0] = h.pan_v; c[1] = h.pan_f; c[2] = h.tilt_v; c[3] = h.tilt_f; c[4] = h.colour; c[5] = pattern_at_; continue; }
    c[0] = h.pan_v; c[1] = h.tilt_v; if (h.kind == HEAD_WHEEL) { c[2] = h.colour; c[3] = pattern_at_; }
  }
}
// The wheels turn past every colour on the way, so the beam is dark while they do.
void Heads::write(double now, uint8_t *dmx) {
  if (pattern_ != pattern_at_) { pattern_dark_ = fmax(pattern_dark_, now + TURN_A + TURN_PER * abs(pattern_ - pattern_at_) / 8.0); pattern_at_ = pattern_; }
  int whip = 0;
  if (!whip_) whipping_ = false;
  else { if (!whipping_) { whipping_ = true; whip_t0_ = now; } whip = (int)((now - whip_t0_) / WHIP_S) % 2 == 0 ? 75 : 5; }
  for (int i = 0; i < n_; i++) {
    Head &h = h_[i]; uint8_t *c = dmx + h.addr;                    // c[0] = the light's channel 1
    if (h.kind == HEAD_LASER) {
      c[0] = h.pan_v; c[1] = h.tilt_v; c[2] = 0; c[3] = h.dimmer; c[4] = 0; memcpy(c + 5, h.rgbw, 4); c[9] = h.laser; c[10] = h.ring; c[11] = h.ring_speed; c[12] = 0;
      continue;
    }
    uint8_t slot = h.colour, dim = h.dimmer;
    if (whip) { slot = whip; h.wheel_at = slot; h.has_wheel_dark = false; }
    else {
      const int was = h.wheel_at < 0 ? slot : h.wheel_at;
      if (slot != was && h.has_wheel_dark && now < h.wheel_dark + WHEEL_HOLD_S && dim) slot = was;      // still turning, or only just lit: finish this one first
      h.wheel_at = slot;
      if (slot != was) { h.wheel_dark = fmax(h.has_wheel_dark ? h.wheel_dark : 0.0, now + TURN_A + TURN_PER * abs(slot - was) / 10.0); h.has_wheel_dark = true; }
      const double until = h.has_wheel_dark ? h.wheel_dark : 0.0;
      if (now < fmax(until, pattern_dark_)) dim = 0; else if (now >= until + WHEEL_HOLD_S) h.has_wheel_dark = false;
    }
    if (h.fine) { c[0] = h.pan_v; c[1] = h.pan_f; c[2] = h.tilt_v; c[3] = h.tilt_f; c += 2; }      // the rest comes in the same order, two channels later
    else { c[0] = h.pan_v; c[1] = h.tilt_v; }
    c[2] = slot; c[3] = pattern_at_; c[4] = 0; c[5] = dim; c[6] = 0; c[7] = 0; c[8] = 0;       // the last one (9, or 11) is RESET: always 0
  }
}

}  // namespace scenes
