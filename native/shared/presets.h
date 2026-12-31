// Favorite presets: which scenes to show on the board for which lights. The same five as Stage Lighting's FAVORITE_PRESETS
// (parts/16_engine_set_scene.py); hil/test_favorite_presets.py compares them, test_presets.cpp checks the rest.
#pragma once
#include <stdint.h>
#include "config.h"

namespace scenes {
struct Rig;
constexpr int PRESETS = 5;
struct Preset { const char *id, *name, *scenes; };
extern const Preset PRESET[PRESETS];
// Its scenes as a Config::auto_mask. `number` turns a scene name into its number (< 2 = unknown, left out). Disco Ball only with a ball; Strobe takes its place.
uint32_t preset_mask(int preset, bool ball, int (*number)(const char *));
// The preset for the lights on the map: bulbs plus one other kind = that kind, two or more = Mixed rig. strips: any light on the map with pieces.
int fitting_preset(const Rig &r, bool strips);
}  // namespace scenes
