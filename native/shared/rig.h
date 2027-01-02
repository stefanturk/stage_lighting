// The lights on the plug: what kinds, which DMX addresses, and where each one sits on the map.
// Pure C++, tested on the Mac. Stored as its own blob ("rig"), next to the settings blob ("cfg").
// The map works like Stage Lighting's light_map: a list of cells, back row first, left to right, each holding a light or nothing.
// Rows follow its rules too: 1 row = one line; 2 rows = the first half is the back; 3 or 4 rows = a grid of `cols` columns.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include "config.h"

namespace scenes {

enum LightType : uint8_t {
  LT_PAR7 = 0,     // Stage Lighting's "Fixed" par: master, R, G, B, strobe, mode, speed (checked on real lights)
  LT_HEX8,         // ADJ Mega Hex Par, 8 channels (from Stage Lighting, which has it from the manual)
  LT_RGB3,         // R, G, B                      (the next four are common layouts, not checked on a real light)
  LT_DRGB4,        // master, R, G, B
  LT_RGBW4,        // R, G, B, white
  LT_DRGBW5,       // master, R, G, B, white
  LT_CUSTOM,       // the channel layout in Rig::custom
  LT_SWIVEL,       // RGB+Laser swivel, 13 channels    (these three move: heads.h drives them, rig_write leaves them alone)
  LT_WHEEL,        // Color-Wheel swivel, 9 channels
  LT_WHEEL11,      // the same light set to its 11-channel mode: 256 times finer steps
  LT_FOG,          // fog machine, 13 channels, two halves of RGB LEDs. Its fog channel (1) is not written here: see FogOut
  LT_AMKI,         // AMKI laser background, 11 channels: LEDs like a par, its lasers, UV and motor are amki.h's
  LT_SCORP,        // Chauvet Scorpion aerial laser, 10 channels, no LEDs: scorp.h drives it
  LT_GOVEE,        // Govee bulb over Wi-Fi: no DMX channels. Its "address" is its number in the plug's own list of bulbs
  LT_COUNT
};
struct Profile {
  const char *id, *name;
  uint8_t footprint, rgb[3], white;            // 1-based channels, white 0 = none
  uint8_t nfixed; Fixed fixed[MAX_FIXED];
  uint16_t first; uint8_t spacing, max;        // where this type starts when the plug picks the address
  uint8_t rgb2[3];                             // a second set of the same colour, 0 = none
};
inline bool is_swivel(uint8_t type) { return type == LT_SWIVEL || type == LT_WHEEL || type == LT_WHEEL11; }
inline bool drives_itself(uint8_t type) { return is_swivel(type) || type == LT_SCORP || type == LT_GOVEE; }      // rig_write is not for these
const Profile &profile_of(uint8_t type);       // built-in types; LT_CUSTOM returns its placeholder (use Rig::profile)

constexpr int MAX_GROUPS = 6, MAX_RIG_LIGHTS = 32, MAX_CELLS = 48, MAX_SWIVELS = 8;
constexpr uint8_t NO_LIGHT = 255;

struct Group { uint8_t type = LT_PAR7, count = 0; uint16_t first = 0; uint8_t spacing = 0; };

struct Rig {
  uint8_t ngroups = 1;
  Group groups[MAX_GROUPS];
  uint8_t custom_fp = 7, custom_rgb[3] = {2, 3, 4}, custom_white = 0, custom_nfixed = 0;
  Fixed custom_fixed[MAX_FIXED] = {};
  uint8_t rows = 1;                            // 1..4
  uint8_t ncells = 16;                         // cells in the map, holes included
  uint8_t map[MAX_CELLS];                      // cell -> light number, or NO_LIGHT
  Rig();

  int lights() const;                          // how many lights in all groups
  Profile profile(uint8_t type) const;
  bool light(int i, uint8_t &type, uint16_t &addr) const;   // light i counts through the groups in order
  int cols() const;                            // columns of the widest row
  void cell_pos(int cell, int &x, int &y) const;            // Stage Lighting's _cell
  void line_up();                              // forget the map: every light in order, no holes
  void set_rows(uint8_t r);                    // same lights, new number of rows (pads the last row with holes so they divide evenly)
  bool set_cols(int c);                        // squares per row; every light keeps its row and column. false = no room, or a light is in the way
  bool swap(int a, int b);                     // drag one cell onto another
  int cell_of(int light) const;                // -1 = not on the map
};

// nullptr = fine, else what is wrong in plain words: overlaps, past 512, a light on the map twice ...
const char *rig_check(const Rig &r);
// Set how many of each built-in type there are; the plug picks the addresses (the type's own start, or the next free place
// if that is taken). Lights that stay keep their place on the map. Returns nullptr or what is wrong; `r` is unchanged on error.
const char *rig_set_counts(Rig &r, const uint8_t counts[LT_COUNT]);
const char *rig_bulbs(Rig &r, int n, int drop = -1, int insert = -1);     // n Govee bulbs from now on. `drop` = the one that leaves: the others keep their places on the map. `insert` = the number a new one gets (else the last)
void rig_from_config(Rig &r, const Config &c); // carries the old single-group layout over

constexpr size_t RIG_BLOB_SIZE = 4 + 1 + MAX_GROUPS * 5 + 6 + MAX_FIXED * 2 + 2 + MAX_CELLS + 4;
size_t rig_encode(const Rig &r, uint8_t *out, size_t cap);
bool rig_decode(const uint8_t *in, size_t len, Rig &out);   // false = bad, `out` is the default rig

// Write one light's colour (already gamma-corrected) into a 513-byte DMX buffer.
void rig_write(const Profile &p, uint16_t addr, uint8_t r, uint8_t g, uint8_t b, uint8_t *dmx);
void rig_write2(const Profile &p, uint16_t addr, uint8_t r, uint8_t g, uint8_t b, uint8_t *dmx);      // only its second set (the fog machine's right half)

}  // namespace scenes
