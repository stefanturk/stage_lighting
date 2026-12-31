// The scene that plays now. Only one ever does, so all of them share one block of memory, as big as the biggest: with 512 places (strips) a block each
// would not fit the plug. Starting a scene clears the block and builds that scene in it.
#pragma once
#include "more.h"

namespace scenes {

class ScenePlay {
 public:
  ScenePlay() { start(0, 1); }
  void start(int scene, uint32_t seed);
  int scene() const { return id_; }
  // One frame. in.r/g/b: the colour, already drifted unless own_drift(scene). bright: All at full (it is being held). False = not a scene of ours.
  bool step(const SceneIn &in, bool bright, const Stage &sg, Rgb *out);
  static bool own_drift(int scene) { return scene == 5 || scene == 8 || (More::has(scene) && More::own_drift(scene)); }      // these walk the colour themselves (_hold_hue)
  const More *more() const { return More::has(id_) ? &u_.more : nullptr; }                       // for the swivels and lasers that follow a scene
  const EverywhereState *everywhere() const { return id_ == 11 ? &u_.everywhere : nullptr; }
 private:
  int id_ = 0;
  union U {
    U() {}
    DimState dim; OceanState ocean; CheckersState checkers; DiscoState disco; LayersState layers; SplitState split; HeartbeatState heartbeat;
    CoreState core; StrobeState strobe; EverywhereState everywhere; More more;
  } u_;
  ScenePlay(const ScenePlay &); void operator=(const ScenePlay &);
};

}  // namespace scenes
