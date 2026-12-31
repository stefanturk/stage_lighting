// Chauvet Scorpion aerial lasers: one shape a scene, a movement, a colour voted by the lights around it, and a part played from where it stands.
// A port of Stage Lighting's HeadMotion._tick_scorp, checked against the real one (gen_scorp_vectors.py, test_scorp.cpp).
// 10 channels: mode, pattern, colour (0 = laser off), strobe, size, pan, tilt, 3 x roll. Tilt never leaves the clean 32..96 stretch.
// These are strong lasers: dark unless `lasers` is on, and nothing below `lo` is ever aimed at.
#pragma once
#include <stdint.h>
#include "scenes.h"

namespace scenes {

constexpr int MAX_SCORPS = 4, SCORP_CHANNELS = 10;
struct ScorpAim { double hi = 100, lo = 0, straight = 0; };      // -100..100, 0 = straight out. The plug starts with nothing below straight out (Stage Lighting: -100)
enum ScorpLimit : int8_t { SL_NONE = -1, SL_HI, SL_LO, SL_STRAIGHT };
void scorp_set_limit(ScorpAim &a, int which, double v);         // Stage Lighting's rules: highest never under lowest, straight kept between
double scorp_straight(const ScorpAim &a);

bool big_laser_scene(int scene);  // the big lasers are on in it by themselves
struct ScorpIn {
  double now, beat_s, grid_t;          // as in HeadIn
  int scene, speed;
  bool lasers = false, glide = true, linear = true;      // the switch; may move up and down; flat lines only (off = real shapes, for lasers aimed at the ceiling)
  bool opening = false;                // the swivels play the scene's opening
  double blast = -1;                   // Fireworks: 0..1 through the blast, -1 = not known
  int n = 0; const Rgb *look = nullptr; const double *x = nullptr, *y = nullptr;      // every place on the map: its colour, where it is (-1..1, left to right, back to front)
  uint32_t touched = 0;                // a finger on laser i
  int point = -1, limit = SL_STRAIGHT; // Pointing: laser i is held at this limit
};
class Scorps {
 public:
  void setup(int n, const uint16_t *addr, const double *x, const double *y);      // not on the map = 0, 0
  void aim(int i, const ScorpAim &a) { s_[i].aim = a; }
  void tick(const ScorpIn &in);
  void write(uint8_t *dmx) const;      // 513 bytes, 1-based
  int count() const { return n_; }
  int side(int i) const { return s_[i].side; }
  bool lit(int i) const { return s_[i].ch[2] > 0; }
 private:
  struct One {
    uint16_t addr = 0; double x = 0, y = 0; int side = 0, k = 0, kfb = 0; ScorpAim aim;
    double w[2][5];                    // Random's own wander: glide, breathe
    int col = 0, want = -1; double want_t = 0; int pick = -1; double share = 0;      // colours: 0 = multi, 1.. = the six hues, -1 = none
    uint8_t ch[SCORP_CHANNELS] = {0};
  } s_[MAX_SCORPS];
  int n_ = 0; double vote_t_ = 0;
  void vote(One &s, const ScorpIn &in, bool part);
  int colour(One &s, double now);
};

}  // namespace scenes
