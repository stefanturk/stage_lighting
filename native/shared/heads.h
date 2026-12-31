// Swivels (moving heads): where they point and what they show, scene by scene. A port of Stage Lighting's HeadMotion and of the swivel part
// of its DmxOutput, checked byte for byte against the real ones (gen_head_vectors.py runs them on a fake clock, test_heads.cpp compares).
// Two kinds, with Stage Lighting's channel tables:
//   LASER  RGB+Laser swivel, 13 channels: pan, tilt, motor speed, dimmer, strobe, R, G, B, W, laser, ring, ring speed, own show
//   WHEEL  Color-Wheel swivel, 9 channels: pan, tilt, colour, pattern, strobe, dimmer, motor speed, own show, RESET (always 0)
// Not here (yet): mics, follow spot, the 11-channel mode.
// The lasers are OFF unless the caller says otherwise: they can hurt eyes.
#pragma once
#include <stdint.h>
#include "scenes.h"

namespace scenes {

constexpr int MAX_HEADS = 8, HOLLYWOOD = 30, DISCO_BALL = 31, HEAD_SCENES = 32;
enum HeadKind : uint8_t { HEAD_LASER = 0, HEAD_WHEEL = 1, HEAD_WHEEL11 = 2 };      // WHEEL11: the same light in its 11-channel mode, with fine pan and tilt. Inside it is a HEAD_WHEEL with `fine`
inline int head_channels(uint8_t kind) { return kind == HEAD_LASER ? 13 : kind == HEAD_WHEEL ? 9 : 11; }

struct HeadIn {
  double now, dt;                      // seconds; now never jumps back
  double beat_s, grid_t;               // the beat, and seconds since a beat (steps land on whole beats of it)
  int scene, speed;                    // scene number (scenes.h, more.h, HOLLYWOOD), 0..3
  Rgb live, staged;                    // the scene colour now (drifting), and the one that was picked
  bool lasers = false;                 // the green lasers may play
  bool chase = false;                  // the playing scene is held: same move, faster
  double max_level = 1.0, max_wheel = 1.0;   // the brightness sliders' tops: laser swivels, color wheel ones
  bool siren_known = false; double siren_h = 0, siren_s = 1;   // the hue the Siren scene is on
  int zone = 2;                        // Everywhere: the zone lit now, a Stage::Zone
  int point = -1, edit = -1;           // Pointing is open: every swivel shows this Spot in white; `edit` = the one being aimed, the others dim
  bool ball = false;                   // the Disco Ball switch: every swivel onto the ball, over most scenes
  bool drifting = true, white = false; // the ball's colour walks round (Drift above 0), or stays white (the picked colour is white)
};
struct RippleAt { double prog = 0; int way = 0; bool lit = false; };

// Set by hand for one swivel (Pointing): places it is aimed at, and how far its scenes may go. Degrees: pan is the turn, tilt the lean from straight up.
enum Spot : uint8_t { SP_AUDIENCE, SP_STAGE, SP_LIMIT_L, SP_LIMIT_R, SP_LIMIT_F, SP_LIMIT_B, SP_BALL, SPOTS };
struct HeadAim {
  uint8_t has = 0, hung = 0, no_ball = 0;   // has: one bit a Spot that is set. hung: upside down from the truss. no_ball: takes no part in the Disco Ball
  double pan[SPOTS] = {0}, tilt[SPOTS] = {0};
  bool is(int s) const { return has >> s & 1; }
};
double head_aim(const HeadAim &a);                                          // the pan that faces the audience
void head_spot(const HeadAim &a, int spot, int side, double &pan, double &tilt);   // what is set, else where it points without
bool head_limits(const HeadAim &a, double &lo, double &hi);                 // the turn scenes may use; false = no limit
// The lean kept off people's eyes for a beam at (pan, tilt): the Front limit facing the audience, the Back limit facing the band, a blend between.
double head_guard(const HeadAim &a, double pan, double tilt, const double *span = nullptr);

struct HeadMove;                       // one row of the move table (heads.cpp)

// The colour on the disco ball, for swivels and ticked lights alike: once round the wheel in 48, 24, 12 or 6 seconds. false = plain white.
struct BallColour {
  bool has_t = false; double t = 0, ph = 0;
  void reset() { has_t = false; t = ph = 0; }
  bool step(double now, int scene, bool white, int speed, bool drifting, Rgb &c);
};

class Heads {
 public:
  bool ball_called() const { return ball_on_; }          // the ball is called (as of the last tick)
  Heads() { clear(); }
  void clear();
  // Tell it the swivels: kind, DMX address, whether each is on the map and where (column, row). One that was
  // there before (same address) glides on from where it points.
  void setup(int n, const uint8_t *kind, const uint16_t *addr, const bool *placed, const int *col, const int *row);
  int count() const { return n_; }
  void hold(int scene, double now);    // a scene button went down: lit at full while held, opening with the crossed beams
  void release() { held_ = -1; }
  void woke(double now) { dim_prev_ = dim_exit_; dim_exit_ = now; }   // Auto Dim let go
  void aim(int i, const HeadAim &a);   // its saved spots and limits
  int side(int i) const { return h_[i].side; }
  // A limited swivel first measures how far a scene's move goes, to fit it inside. All at once by default; a small chip does a few poses a tick
  // (and every stride-th only), and clamps until it knows.
  void measure(int poses_a_tick, int stride) { budget_ = poses_a_tick; stride_ = stride; }
  void touch(int i, bool on) { h_[i].hand = on; }                     // a finger on swivel i's dot: a spotlight mid-stage
  void ripple(int i, const RippleAt &r) { h_[i].rip = r; }
  void paint(int i, Rgb c);            // what the scene (after the brightness slider) gives swivel i, before every tick
  void tick(const HeadIn &in);         // 25 to 40 times a second
  void write(double now, uint8_t *dmx);   // the channels into a 513-byte DMX buffer (1-based)
  void park(uint8_t *dmx) const;       // dark, and staying where it points (all zeros would swing it to the end of its travel)
  double pan(int i) const { return h_[i].pan; }
  double tilt(int i) const { return h_[i].tilt; }
  bool opening(double now) const { return scene_ == 25 && now - glide_t0_ < 1.8 + cycle_s_; }      // Lightsabers opens with one big swing together
  bool lasering() const { for (int i = 0; i < n_; i++) if (h_[i].kind == HEAD_LASER && h_[i].laser_lv > 0.3) return true; return false; }      // a swivel's laser plays now (or would, with lasers on)
  bool on_ball() const { return ball_show_; }      // every swivel is there and lit

 private:
  struct Head {
    uint8_t kind; uint16_t addr; bool placed, hand, has_pos, has_from, has_last, has_hue, cut, blank, laser_run, has_tint, has_lit_from, has_rip;
    int col, row, k, side, d; long lit_from;
    double pan, tilt, from_pan, from_tilt, ro_pan, ro_tilt, beam, laser_lv, laser_t, hand_w, dim, lvl, rip_pan, rip_tilt, mid_pan, mid_tilt, wheel_dark;
    Rgb paint, last, hue, tint; RippleAt rip;
    int slot;                                     // wheel: the slot the scene holds it on, 0 = follow the colour
    int wheel_at; bool has_wheel_dark;
    HeadAim aim; bool measured, fold, ov, ov_on, ov_tinted, has_ov_pos, has_dist, has_arr; Rgb ov_col; double fit, lo, hi, span[2], ov_w, ov_lvl, ov_tp, ov_tt, ov_p, ov_t, ov_dist, arr, show_p, show_t;
    uint8_t rgbw[4], dimmer, colour, laser, ring, ring_speed, pan_v, tilt_v, pan_f, tilt_f; bool fine;
  } h_[MAX_HEADS];
  int n_, order_[MAX_HEADS];
  int scene_, held_, x_want_, ro_scene_; double held_t_, x_want_t_, ro_t_, dim_exit_, dim_prev_, glide_t0_;
  const HeadMove *m_;
  double phase_, beats_, cycle_s_, station0_, aim_most_, hold_w_, low_[2], sweep_t_, sweep_cyc_, ring_spd_, ring_t_;
  bool entry_, has_low_, has_sweep_t_, has_ring_spd_, has_looks_; int ring_;
  struct { long i; double pan, tilt; bool on; } stroke_[8];
  bool has_colour_, has_staged_, has_cyc_; Rgb colour_, staged_; double colour_beat_, colour_open_; long colour_cyc_;
  bool white_only_, hold_dark_; int full_; double wheel_floor_, rgb_floor_; Rgb fallback_;
  int pattern_, pattern_at_; double pattern_dark_; bool whip_, whipping_; double whip_t0_;
  const HeadIn *in_;
  int budget_ = 1 << 20, stride_ = 1, left_ = 0;
  bool ball_show_, ball_on_ = false; BallColour ball_c_; bool ball_wanted() const; bool ball_rgb(Rgb &c);
  void unmeasure(); bool measure_one(int i, const double *lim); double squeeze(const Head &h, const double *lim, double pan) const; double fold_tilt(double tilt) const;
  int speed() const;
  double pace(int scene) const;
  double beat_frac(double s) const; long beat_index(double s) const;
  void changed(int scene, double now);
  double dark_s(int block) const, lit_share(int block) const, spin_r() const, min_cycle() const;
  void sign_lag(const Head &h, double &sign, double &lag, char *key) const;
  void waypoint(const char *key, long i, double &p, double &t) const;
  double lean_step(double base, long i) const, lean_drift(double base, double cyc) const, spin_lean(const char *key, long lap) const;
  void pose(Head &h, double &pan, double &tilt, double &beam);
  void sweep(int k, double &pan, double &beam);
  void spin(int k, double sign, const char *key, double lag, double &pan, double &tilt, double &beam, long &lap, double &u) const;
  void station(double sign, int d, double &pan, double &tilt, double &beam) const;
  void stroke(int k, int side, double &pan, double &tilt, double &beam);
  bool sits_out_x(const Head &h) const;
  bool rollout(const Head &h, double &pan, double &tilt, double &w, bool &lit);
  void colour_tick(const bool *wheel_lit, int nwheels, Rgb &out);
  void match_tints(Rgb col, int first_wheel, bool *has, Rgb *tint) const;
  Rgb checker_tint(int k, Rgb c) const;
  int ring_pattern(const Head &lead, int speed); int ring_breathe(int lo, int hi) const;
  void set_rgb(Head &h, Rgb c); void set_wheel(Head &h, Rgb c); void write_dimmer(Head &h);
};

int wheel_colour(Rgb c, int now);                 // the Color-Wheel slot (its channel value) nearest a colour; `now` = the one it is on
int wheel_split(Rgb c, const uint8_t order[6]);   // the half-and-half slot for a stage colour, first favourite that suits it
const uint8_t *split_order(int scene);           // a scene's favourites, for wheel_split
double swivel_aim();                              // degrees between a swivel's own front and the audience

}  // namespace scenes
