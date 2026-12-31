#include "play.h"
#include "look.h"
#include <new>
#include <string.h>

namespace scenes {

// Built in place: a temporary this big would not fit the stack of the task that draws. Nothing in a scene needs taking down again.
void ScenePlay::start(int id, uint32_t seed) {
  id_ = id; memset((void *)&u_, 0, sizeof u_);
  switch (id) {
    case 1: new (&u_.dim) DimState(); break;
    case 2: new (&u_.ocean) OceanState(); break;
    case 3: new (&u_.checkers) CheckersState(); break;
    case 4: new (&u_.disco) DiscoState(); u_.disco.rng = seed | 1u; break;
    case 5: new (&u_.layers) LayersState(); break;
    case 6: new (&u_.split) SplitState(); u_.split.rng = seed | 1u; break;
    case 7: new (&u_.heartbeat) HeartbeatState(); u_.heartbeat.rng = seed | 1u; break;
    case 8: new (&u_.core) CoreState(); break;
    case 9: new (&u_.strobe) StrobeState(); break;
    case 11: new (&u_.everywhere) EverywhereState(); break;
    default: if (More::has(id)) { new (&u_.more) More(); u_.more.start(id, seed); }
  }
}

bool ScenePlay::step(const SceneIn &in, bool bright, const Stage &sg, Rgb *out) {
  const double dt = in.dt, b = in.beat_s, dr = in.drift; const int sp = in.speed; Rgb one;
  switch (id_) {
    case 1: one = dim_step(u_.dim, dt, b, sp, in.r, in.g, in.b); break;
    case 2: ocean_step(u_.ocean, dt, b, sp, dr, in.r, in.g, in.b, sg, out); return true;
    case 3: checkers_step(u_.checkers, dt, b, sp, in.r, in.g, in.b, sg, out); return true;
    case 4: disco_step(u_.disco, dt, b, sp, dr, in.r, in.g, in.b, sg, out); return true;
    case 5: layers_step(u_.layers, dt, b, sp, dr, in.r, in.g, in.b, sg, out); return true;
    case 6: split_step(u_.split, dt, b, sp, dr, in.r, in.g, in.b, sg, out); return true;
    case 7: heartbeat_step(u_.heartbeat, dt, b, sp, dr, in.r, in.g, in.b, sg, out); return true;
    case 8: core_step(u_.core, dt, b, sp, dr, in.r, in.g, in.b, sg, out); return true;
    case 9: one = strobe_step(u_.strobe, dt, b, sp, dr, in.r, in.g, in.b); break;
    case 10: one = all_color(in.r, in.g, in.b, bright); break;
    case 11: everywhere_step(u_.everywhere, dt, b, sp, in.r, in.g, in.b, sg, out); return true;
    default: if (!More::has(id_)) return false; u_.more.step(in, sg, out); return true;
  }
  for (int i = 0; i < sg.n; i++) out[i] = one;
  return true;
}

}  // namespace scenes
