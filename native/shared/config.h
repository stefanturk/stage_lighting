// The plug's stored settings (layout, scene, scene settings, Auto Dim numbers), as plain data.
// Pure C++ so loading, saving and the "bad config falls back to the default grid" rule are tested on the Mac.
// Stored as one blob: magic, version, length, fields, CRC32. Anything wrong with it -> the default 16-par grid.
#pragma once
#include <stdint.h>
#include <stddef.h>

namespace scenes {

constexpr int MAX_FIXED = 8, MAX_CFG_LIGHTS = 32;

struct Fixed { uint8_t ch; uint8_t val; };       // channel within the fixture (1-based) held at a fixed value

struct Config {
  // Layout: the same record Stage Lighting keeps in settings["dmx"].
  uint8_t  n = 16;                // number of lights (1..32)
  uint16_t first = 10;            // DMX address of the first light
  uint8_t  spacing = 10;          // addresses between lights
  uint8_t  footprint = 7;         // channels per light
  uint8_t  rgb[3] = {2, 3, 4};    // fixture channels (1-based) that carry R, G, B
  uint8_t  nfixed = 4;
  Fixed    fixed[MAX_FIXED] = {{1, 255}, {5, 0}, {6, 0}, {7, 0}};
  // Scene
  uint8_t  scene = 2;             // out of the box Ocean, not Dim: Auto Scene never leaves Dim by itself. 0 off, 1 Dim, 2 Ocean, 3 Checkers, 4 Disco, 5 Layers, 6 Split, 7 Heartbeat, 8 Core, 9 Strobe, 10 All, 11 Everywhere, 12.. = more.h (More::Id), 30 Hollywood, 31 Disco Ball (both are the swivels' show)
  static constexpr int NSCENES = 31, OLD_V7 = 29;      // OLD_V7: how many scenes the first version-7 settings knew
  static constexpr uint32_t mask_of(int scene) { return 1u << (scene - 1); }
  // What Auto Scene may ever pick: 2..8 and 12..23 and 26, 27. Off, Dim, All and the Hold row (Strobe, Everywhere, Siren, Lightsabers, Stage, Audience, Disco Ball) and Hollywood never.
  static constexpr uint32_t ROTATION = 0xFEu | (0xFFFu << 11) | (3u << 25), HOLD_ROW = (1u << 8) | (1u << 10) | (3u << 23) | (3u << 27) | (1u << 30);
  // On the board at first, four a row: Ocean Chase Ghosts Aurora / Layers Split Mirror Rainbow / Core Checkers Disco Heartbeat / Strobe Everywhere Siren Lightsabers
  static constexpr uint32_t FAVORITES = 0xFEu | (1u << 26) | (1u << 20) | (1u << 16) | (1u << 13) | (1u << 11) | (1u << 8) | (1u << 10) | (3u << 23);
  uint8_t  speeds[NSCENES] = {1, 1, 1, 1, 1, 1, 1, 1, 2, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1};      // 0..3 per scene, like Stage Lighting's scene_speeds (Strobe and Everywhere default to Fast)
  uint8_t  drifts[NSCENES] = {50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50, 50};    // 0..100 percent per scene, like scene_drifts
  static int sidx(int scene) { return scene < 1 ? 0 : (scene > NSCENES ? NSCENES - 1 : scene - 1); }   // "off" borrows Dim's slot
  uint8_t speed_of(int scene) const { return speeds[sidx(scene)]; }
  uint8_t drift_of(int scene) const { return drifts[sidx(scene)]; }
  uint8_t  color[3] = {255, 140, 40};   // Dim colour; Ocean uses ocean_color
  uint8_t  ocean_color[3] = {0, 90, 255};
  uint16_t beat_ms = 500;         // tempo until a beat detector exists: 250..2000 ms per beat
  // Auto Dim (stored now; used once the mic exists)
  uint8_t  sensitivity = 50;      // 0..100
  uint16_t dim_delay_s = 2;       // 0..600; ~Stage Lighting's 1.7 s door to door
  uint8_t  auto_dim = 1;          // 0/1
  uint8_t  auto_scene = 1;        // 0/1: rotate through the scenes on a timer (see autoscene.h)
  uint8_t  auto_len = 0;          // 0,1,2 = a new scene every 1x, 2x, 4x of 16 bars (like Stage Lighting's Scene length), 3 = whole song, 4 = mood
  // Beat Light (beatlight.h): a flash on the beat over any scene but Off, Dim and Strobe
  uint8_t  beat_light = 1;        // 0/1
  uint8_t  beat_style = 0;        // 0 soft, 1 med, 2 hard, 3 reverse
  uint8_t  beat_rate = 1;         // 0..3 = a flash every 8, 4, 2, 1 beats
  // Brightness window per kind of light, in percent (look.h): [0] = pars and everything else, [1] = hex pars; {lowest, highest}, at least 20 apart
  // [2] = laser swivels, [3] = color wheel swivels, [4] = Govee bulbs, [5] = Govee strips
  static constexpr int NBRI = 6;
  uint8_t  bri[NBRI][2] = {{0, 100}, {0, 100}, {0, 100}, {0, 100}, {0, 100}, {0, 100}};
  uint8_t  warmth = 100;          // white: 0 warm like a bulb .. 100 pure white
  uint8_t  front_white = 0;       // 0/1: the stage front row stays white
  uint8_t  lasers = 0;            // 0/1: the swivels' green lasers may play. Off until somebody turns them on: they can hurt eyes
  uint32_t auto_mask = FAVORITES; // bit (scene-1) set = the scene is on the board, and if it is in ROTATION, Auto Scene may pick it
};

void config_default(Config &c);
// True if every field is in range and the layout fits inside 512 channels without overlapping its own RGB/fixed channels.
bool config_valid(const Config &c);

// Blob size is fixed. encode returns bytes written (0 if cap too small or the config is invalid).
constexpr size_t CONFIG_BLOB_SIZE = 160;      // version 7: version 6's bytes, then the scenes from 12 on, and room for more
constexpr size_t CONFIG_BLOB_SIZE_V6 = 96;    // version 6 (brightness, warmth, Front White). Version 5 (Beat Light) has the same size. Versions 3 and 4 (72 bytes) and 1 and 2 (56 bytes) are still read.
constexpr size_t CONFIG_BLOB_SIZE_V4 = 72;
constexpr size_t CONFIG_BLOB_SIZE_OLD = 56;
size_t config_encode(const Config &c, uint8_t *out, size_t cap);
// Any problem (empty, short, wrong magic/version, bad CRC, out-of-range field): out = default, returns false.
bool config_decode(const uint8_t *in, size_t len, Config &out);

}  // namespace scenes
