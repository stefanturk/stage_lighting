// More of Stage Lighting's scenes. Same rules as scenes.h: single lights and strips, 1 to 4 rows, steady state (the plug's own scene fade covers the
// entry), pure C++ that builds on the Mac and on the plug. Checked frame by frame against Stage Lighting's REAL loops, not against a
// copy of them (real_scene.py runs them on a fake clock, gen_real_vectors.py writes the answers).
// Only one scene plays at a time, so they all share one block of memory.
#pragma once
#include "scenes.h"

namespace scenes {

struct SceneIn { double dt, beat_s; int speed; double drift; int r, g, b; Rgb white; };   // white = the warmth slider's white

constexpr int MAX_LAID_STRIPS = 24;                  // strips with comets or blobs of their own; any more stay dark in Fireworks and Chase

class More {
 public:
  enum Id { RAINBOW = 12, NORMIE, MIRROR, SUBDIVIDE, SHIFT, AURORA, SPARKLE, RADAR, JELLYFISH,
            GHOSTS, RIPPLE, STARS, SIREN, LIGHTSABERS, FIREWORKS, CHASE, STAGE, AUDIENCE, END };
  static bool has(int scene) { return scene >= RAINBOW && scene < END; }
  static bool own_drift(int scene);                 // walks its own colour (or keeps it), so it gets the colour without the plug's drift
  void start(int scene, uint32_t seed);             // call when the scene begins; the first step sets it up from the stage
  void step(const SceneIn &in, const Stage &sg, Rgb *out);   // a changed stage needs start() again
  double time() const { return t_; }
  double blast() const { return id_ == FIREWORKS && init_ ? u_.fire.phase : -1; }      // Fireworks: 0..1 through the blast
  bool ripple_at(int light, double &prog, int &way) const { if (id_ != RIPPLE || !init_) return false; prog = u_.ripple.prog[light]; way = u_.ripple.way[light]; return u_.ripple.lit[light]; }   // for the swivels
 private:
  int id_ = 0; bool init_ = false; uint32_t rng_ = 1; double t_ = 0;
  union Block {
    struct { double phase, pos, dir; } rainbow;
    struct { double ph; } walk;                     // Normie, Mirror, Radar, Jellyfish
    struct { double pos; long start, end, at_start; bool bright; int n, at; uint8_t len[2400]; } sub;      // runs from `start` to `end`, bright and dim in turn. at = the one last looked at
    struct { real from[MAX_LIGHTS], to[MAX_LIGHTS], gd[MAX_LIGHTS], vp[MAX_LIGHTS], vr[MAX_LIGHTS]; double g0[MAX_LIGHTS], next[MAX_LIGHTS], dark; } aurora;
    struct { real hue[MAX_LIGHTS]; double on[MAX_LIGHTS], off[MAX_LIGHTS]; int16_t order[MAX_LIGHTS]; bool lit[MAX_LIGHTS]; int npools; struct Pool { int16_t a, n, target, pos, nlit; int cell; } pool[STAGE_CELLS + 1]; } sparkle;      // a pool for the single lights, one for each strip
    struct { double p1, p2; } ghosts;
    struct { int lock[STAGE_CELLS]; float prog[STAGE_CELLS]; int8_t way[STAGE_CELLS]; bool lit[STAGE_CELLS]; } ripple;        // the ripple each light is playing, NO_RIPPLE when none
    struct { double t0[STAGE_CELLS], rope; real dur[STAGE_CELLS], ofs[STAGE_CELLS]; bool on[STAGE_CELLS]; } stars;
    struct { long tick; int parity; Rgb col; int side; } sabers;
    struct { double phase; Rgb col, got[STAGE_CELLS]; bool has[STAGE_CELLS], stale[STAGE_CELLS]; int ntrains; struct Train { int cell, n; bool begun; double next_t; struct { double t0, speed; } fly[8]; } train[MAX_LAID_STRIPS]; } fire;      // a train of comets on each strip
    struct { int8_t ntracks, ndots[2]; int len[2]; int16_t at[2][STAGE_CELLS]; struct Dot { int pos, dir; double go; } dot[2][7]; real hue[MAX_LIGHTS], fac[STAGE_CELLS]; long beat;
             int nropes; struct Rope { int cell; struct { double pos, speed, turn; int dir; } blob[7]; } rope[MAX_LAID_STRIPS]; } chase;
    Block() {}
  } u_;
  double rnd();
  int below(int n) { int j = (int)(rnd() * n); return j < n ? j : n - 1; }
  double uni(double a, double b) { return a + (b - a) * rnd(); }
  void shuffle(int16_t *a, int n);
  void rainbow(const SceneIn &, const Stage &, Rgb *);
  void normie(const SceneIn &, const Stage &, Rgb *);
  void mirror(const SceneIn &, const Stage &, Rgb *);
  void subdivide(const SceneIn &, const Stage &, Rgb *);
  void shift(const SceneIn &, const Stage &, Rgb *);
  void aurora(const SceneIn &, const Stage &, Rgb *);
  void sparkle(const SceneIn &, const Stage &, Rgb *);
  void radar(const SceneIn &, const Stage &, Rgb *);
  void jellyfish(const SceneIn &, const Stage &, Rgb *);
  void ghosts(const SceneIn &, const Stage &, Rgb *);
  void ripple(const SceneIn &, const Stage &, Rgb *);
  void stars(const SceneIn &, const Stage &, Rgb *);
  void siren(const SceneIn &, const Stage &, Rgb *);
  void lightsabers(const SceneIn &, const Stage &, Rgb *);
  void fireworks(const SceneIn &, const Stage &, Rgb *);
  void chase(const SceneIn &, const Stage &, Rgb *);
  void place(const SceneIn &, const Stage &, Rgb *);
  void sub_add();
  void sub_drop(int k);
  bool sub_run(long d, int &dist);
  int sparkle_draw(int pool);
  void stars_ropes(const Stage &, real h, real s, Rgb *);
  void fire_strips(const SceneIn &, const Stage &, bool wrapped, double spread, Rgb *);
};

}  // namespace scenes
