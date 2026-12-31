#include "presets.h"
#include <string.h>
#include "rig.h"

namespace scenes {
const Preset PRESET[PRESETS] = {
  {"bulbs", "Bulbs", "ocean aurora ghosts sparkle rainbow fireworks mirror subdivide disco checkers heartbeat core strobe everywhereallatonce siren lightsabers"},
  {"strips", "Strips", "ocean jellyfish chase sparkle rainbow fireworks layers subdivide ripple shift disco heartbeat strobe everywhereallatonce siren lightsabers"},
  {"swivels", "Swivels", "ocean sparkle chase ghosts mirror rainbow subdivide fireworks radar shift disco checkers siren lightsabers everywhereallatonce discoball"},
  {"lasers", "Big lasers", "ocean aurora ghosts sparkle fireworks rainbow mirror subdivide heartbeat radar disco shift siren lightsabers strobe everywhereallatonce"},
  {"mixed", "Mixed rig", "ocean aurora chase sparkle rainbow mirror fireworks subdivide disco shift radar heartbeat strobe everywhereallatonce siren lightsabers"},
};
uint32_t preset_mask(int preset, bool ball, int (*number)(const char *)) {
  uint32_t m = 0; char w[24];
  for (const char *p = PRESET[preset].scenes; *p;) {
    size_t n = strcspn(p, " "); if (n >= sizeof w) return m;
    memcpy(w, p, n); w[n] = 0; p += n; while (*p == ' ') p++;
    const int s = number(!ball && !strcmp(w, "discoball") ? "strobe" : w); if (s >= 2) m |= Config::mask_of(s);
  }
  return m;
}
int fitting_preset(const Rig &r, bool strips) {
  bool swivels = false, lasers = false;
  for (int c = 0; c < r.ncells; c++) {
    uint8_t t; uint16_t a; if (r.map[c] == NO_LIGHT || !r.light(r.map[c], t, a)) continue;
    if (is_swivel(t)) swivels = true; else if (t == LT_SCORP || t == LT_AMKI) lasers = true;
  }
  const int kinds = strips + swivels + lasers;
  return kinds == 0 ? 0 : kinds > 1 ? 4 : strips ? 1 : swivels ? 2 : 3;
}
}  // namespace scenes
