#include "rig.h"
#include <string.h>

namespace scenes {

// Addresses are Stage Lighting's layout 4 (pars 10.., hexes 200..), so a light never needs re-dialing between the two.
static const Profile PROFILES[LT_COUNT] = {
  {"par7",   "Par, 7 channels",            7, {2, 3, 4}, 0, 4, {{1, 255}, {5, 0}, {6, 0}, {7, 0}},          10, 10, 19, {}},
  {"hex8",   "Hex par, 8 channels",        8, {1, 2, 3}, 0, 5, {{4, 0}, {5, 0}, {6, 0}, {7, 255}, {8, 48}}, 200, 10, 6, {}},
  {"rgb3",   "Par, 3 channels (RGB)",      3, {1, 2, 3}, 0, 0, {},                                          10, 10, 32, {}},
  {"drgb4",  "Par, 4 channels (master+RGB)", 4, {2, 3, 4}, 0, 1, {{1, 255}},                                10, 10, 32, {}},
  {"rgbw4",  "Par, 4 channels (RGBW)",     4, {1, 2, 3}, 4, 0, {},                                          10, 10, 32, {}},
  {"drgbw5", "Par, 5 channels (master+RGBW)", 5, {2, 3, 4}, 5, 1, {{1, 255}},                               10, 10, 32, {}},
  {"custom", "My own layout",              7, {2, 3, 4}, 0, 0, {},                                          10, 10, 32, {}},
  {"swivel", "Swivel with laser, 13 channels", 13, {6, 7, 8}, 9, 0, {},                                     260, 20, 4, {}},
  {"wheel",  "Swivel with color wheel, 9 channels", 9, {3, 4, 6}, 0, 0, {},                                 340, 10, 4, {}},
  {"wheel11", "Swivel with color wheel, 11 channels", 11, {3, 4, 6}, 0, 0, {},                              340, 11, 3, {}},      // Stage Lighting puts a fourth at 460; groups here are evenly spaced
  {"fog",    "Fog machine, 13 channels",  13, {2, 3, 4}, 0, 7, {{1, 0}, {5, 0}, {6, 0}, {10, 0}, {11, 0}, {12, 0}, {13, 0}}, 440, 13, 1, {7, 8, 9}},
  {"amki",   "Laser background, 11 channels", 11, {8, 9, 10}, 0, 2, {{1, 0}, {11, 2}},                    420, 11, 1, {}},      // several set to the same address play as one
  {"scorp",  "Scorpion laser, 10 channels", 10, {0, 0, 0}, 0, 0, {},                                       380, 10, 4, {}},
  {"govee",  "Govee light, Wi-Fi",           0, {0, 0, 0}, 0, 0, {},                                       1, 1, 32, {}},
};
const Profile &profile_of(uint8_t type) { return PROFILES[type < LT_COUNT ? type : 0]; }

Rig::Rig() {
  groups[0].type = LT_PAR7; groups[0].count = 16; groups[0].first = 10; groups[0].spacing = 10;
  line_up();
}
int Rig::lights() const { int n = 0; for (int g = 0; g < ngroups; g++) n += groups[g].count; return n; }
Profile Rig::profile(uint8_t type) const {
  Profile p = profile_of(type);
  if (type == LT_CUSTOM) {
    p.footprint = custom_fp; memcpy(p.rgb, custom_rgb, 3); p.white = custom_white; p.nfixed = custom_nfixed;
    memcpy(p.fixed, custom_fixed, sizeof p.fixed);
  }
  return p;
}
bool Rig::light(int i, uint8_t &type, uint16_t &addr) const {
  if (i < 0) return false;
  for (int g = 0; g < ngroups; g++) {
    if (i < groups[g].count) { type = groups[g].type; addr = groups[g].first + i * groups[g].spacing; return true; }
    i -= groups[g].count;
  }
  return false;
}
int Rig::cols() const {
  if (rows <= 1 || ncells < rows) return ncells ? ncells : 1;
  return (ncells + rows - 1) / rows;
}
void Rig::cell_pos(int cell, int &x, int &y) const {
  x = cell; y = 0;
  if (rows >= 3 && ncells >= 3) { int c = cols(); x = cell % c; y = cell / c; }
  else if (rows == 2 && ncells >= 2) { int half = ncells / 2; if (cell >= half) { x = cell - half; y = 1; } }
}
void Rig::line_up() {
  int n = lights(); if (n > MAX_CELLS) n = MAX_CELLS;
  memset(map, NO_LIGHT, sizeof map);
  for (int i = 0; i < n; i++) map[i] = i;
  ncells = n;
  if (rows > 1 && n > 0) while (ncells % rows && ncells < MAX_CELLS) ncells++;
}
void Rig::set_rows(uint8_t r) {
  if (r < 1) r = 1;
  if (r > 4) r = 4;
  uint8_t keep[MAX_CELLS]; int k = 0;
  for (int i = 0; i < ncells; i++) if (map[i] != NO_LIGHT) keep[k++] = map[i];   // same order, holes closed up
  memset(map, NO_LIGHT, sizeof map);
  for (int i = 0; i < k; i++) map[i] = keep[i];
  rows = r; ncells = k;
  while (ncells % rows && ncells < MAX_CELLS) ncells++;
}
bool Rig::set_cols(int c) {
  if (c < 1 || c * rows > MAX_CELLS) return false;
  const int old = (ncells + rows - 1) / rows;
  uint8_t m[MAX_CELLS]; memset(m, NO_LIGHT, sizeof m);
  for (int i = 0; i < ncells; i++) {
    if (map[i] == NO_LIGHT) continue;
    if (i % old >= c) return false;
    m[i / old * c + i % old] = map[i];
  }
  memcpy(map, m, sizeof map); ncells = c * rows;
  return true;
}
bool Rig::swap(int a, int b) {
  if (a < 0 || b < 0 || a >= ncells || b >= ncells) return false;
  uint8_t t = map[a]; map[a] = map[b]; map[b] = t;
  return true;
}
int Rig::cell_of(int l) const { for (int i = 0; i < ncells; i++) if (map[i] == l) return i; return -1; }

static const char *profile_check(const Profile &p, uint8_t type) {
  if (type == LT_GOVEE) return nullptr;
  if (p.footprint < 1 || p.footprint > 32) return "a light has 1 to 32 channels";
  uint32_t used = 0;
  auto take = [&](int ch) { if (ch < 1 || ch > p.footprint || (used >> (ch - 1) & 1u)) return false; used |= 1u << (ch - 1); return true; };
  if (type != LT_SCORP) for (int i = 0; i < 3; i++) if (!take(p.rgb[i])) return "red, green and blue need their own channel inside the light";
  if (p.white && !take(p.white)) return "white needs its own channel inside the light";
  for (int i = 0; i < 3; i++) if (p.rgb2[i] && !take(p.rgb2[i])) return "red, green and blue need their own channel inside the light";
  if (p.nfixed > MAX_FIXED) return "too many fixed channels";
  for (int i = 0; i < p.nfixed; i++) if (!take(p.fixed[i].ch)) return "a fixed channel is outside the light or already used";
  return nullptr;
}
const char *rig_check(const Rig &r) {
  if (r.ngroups < 1 || r.ngroups > MAX_GROUPS) return "too many kinds of light";
  if (r.rows < 1 || r.rows > 4) return "1 to 4 rows";
  int n = r.lights();
  if (n < 1) return "at least one light";
  if (n > MAX_RIG_LIGHTS) return "too many lights for this plug (32)";
  int moving = 0; for (int g = 0; g < r.ngroups; g++) if (is_swivel(r.groups[g].type)) moving += r.groups[g].count;
  if (moving > MAX_SWIVELS) return "8 swivels at most";
  uint8_t used[64]; memset(used, 0, sizeof used);
  for (int g = 0; g < r.ngroups; g++) {
    const Group &q = r.groups[g];
    if (q.type >= LT_COUNT) return "unknown kind of light";
    Profile p = r.profile(q.type);
    if (const char *e = profile_check(p, q.type)) return e;
    for (int i = 0; i < q.count; i++) {
      int a = q.first + i * q.spacing;
      if (a < 1 || a + p.footprint - 1 > 512) return "the lights run past DMX channel 512";
      for (int c = a - 1; c < a - 1 + p.footprint; c++) {
        if (used[c >> 3] >> (c & 7) & 1) return "two lights share a DMX channel";
        used[c >> 3] |= 1 << (c & 7);
      }
    }
  }
  if (r.ncells < 1 || r.ncells > MAX_CELLS) return "the map has 1 to 48 places";
  uint32_t seen = 0;
  for (int i = 0; i < r.ncells; i++) {
    uint8_t l = r.map[i];
    if (l == NO_LIGHT) continue;
    if (l >= n) return "the map names a light that is not there";
    if (seen >> l & 1u) return "a light is on the map twice";
    seen |= 1u << l;
  }
  return nullptr;
}

const char *rig_set_counts(Rig &r, const uint8_t counts[LT_COUNT]) {
  Rig q = r; q.ngroups = 0;
  bool used[513]; memset(used, 0, sizeof used);
  int total = 0;
  for (int t = 0; t < LT_COUNT; t++) total += counts[t];
  if (total < 1) return "at least one light";
  if (total > MAX_RIG_LIGHTS) return "too many lights for this plug (32)";
  for (int t = 0; t < LT_COUNT; t++) {
    if (!counts[t]) continue;
    Profile p = r.profile(t);
    if (counts[t] > p.max) return "too many of one kind of light";
    if (q.ngroups >= MAX_GROUPS) return "too many kinds of light";
    // Keep where this type already starts; else its own start; else the next free tens place.
    int want = p.first, sp = p.spacing;
    for (int g = 0; g < r.ngroups; g++) if (r.groups[g].type == t && r.groups[g].count) { want = r.groups[g].first; sp = r.groups[g].spacing; break; }
    auto fits = [&](int first) {
      if (first < 1 || first + (counts[t] - 1) * sp + p.footprint - 1 > 512) return false;
      for (int i = 0; i < counts[t]; i++) for (int c = 0; c < p.footprint; c++) if (used[first + i * sp + c]) return false;
      return true;
    };
    int first = want;
    if (!fits(first)) { for (first = 10; first <= 512 && !fits(first); first += 10) {} if (first > 512) return "the lights do not fit in 512 DMX channels"; }
    for (int i = 0; i < counts[t]; i++) for (int c = 0; c < p.footprint; c++) used[first + i * sp + c] = true;
    Group &g = q.groups[q.ngroups++];
    g.type = t; g.count = counts[t]; g.first = first; g.spacing = sp;
  }
  // Carry the map over: the k-th light of a type stays the k-th light of that type.
  int nn = q.lights(), old_to_new[MAX_RIG_LIGHTS], o = 0;
  for (int i = 0; i < MAX_RIG_LIGHTS; i++) old_to_new[i] = -1;
  for (int g = 0; g < r.ngroups; g++) {
    int base = 0, room = 0;
    for (int h = 0, at = 0; h < q.ngroups; at += q.groups[h].count, h++) if (q.groups[h].type == r.groups[g].type) { base = at; room = q.groups[h].count; }
    for (int k = 0; k < r.groups[g].count && o < MAX_RIG_LIGHTS; k++, o++) if (k < room) old_to_new[o] = base + k;
  }
  uint8_t keep[MAX_CELLS]; int k = 0; bool placed[MAX_RIG_LIGHTS]; memset(placed, 0, sizeof placed);
  for (int i = 0; i < r.ncells; i++) {
    int l = r.map[i] == NO_LIGHT || r.map[i] >= MAX_RIG_LIGHTS ? -1 : old_to_new[r.map[i]];
    if (l >= 0 && !placed[l]) { keep[k++] = l; placed[l] = true; }
  }
  for (int l = 0; l < nn; l++) if (!placed[l] && k < MAX_CELLS) keep[k++] = l;
  bool same = nn == r.lights() && k == nn;
  for (int l = 0; same && l < nn; l++) if (old_to_new[l] < 0) same = false;
  if (!same) {                                 // the number of lights changed: close the holes and lay the rows out again
    memset(q.map, NO_LIGHT, sizeof q.map);
    for (int i = 0; i < k; i++) q.map[i] = keep[i];
    q.ncells = k;
    while (q.ncells % q.rows && q.ncells < MAX_CELLS) q.ncells++;
  }
  if (const char *e = rig_check(q)) return e;
  r = q;
  return nullptr;
}

const char *rig_bulbs(Rig &r, int n, int drop, int insert) {
  Rig q = r; uint8_t c[LT_COUNT] = {0}; int at = 0, base = -1, had = 0;
  for (int g = 0; g < r.ngroups; g++) { c[r.groups[g].type] += r.groups[g].count; if (r.groups[g].type == LT_GOVEE) { base = at; had = r.groups[g].count; } at += r.groups[g].count; }
  if (drop >= 0 && drop < had) for (int i = 0; i < q.ncells; i++) { const int l = q.map[i]; if (l == NO_LIGHT || l < base + drop || l >= base + had) continue; q.map[i] = l == base + drop ? base + had - 1 : l - 1; }      // the one that leaves becomes the last one
  c[LT_GOVEE] = n; if (const char *e = rig_set_counts(q, c)) return e;
  if (insert >= 0 && insert < n - 1) {                // the new one came in last: give it its number
    base = 0; for (int g = 0; g < q.ngroups && q.groups[g].type != LT_GOVEE; g++) base += q.groups[g].count;
    for (int i = 0; i < q.ncells; i++) { const int l = q.map[i]; if (l == NO_LIGHT || l < base + insert || l >= base + n) continue; q.map[i] = l == base + n - 1 ? base + insert : l + 1; }
  }
  r = q; return nullptr;
}
void rig_from_config(Rig &r, const Config &c) {
  r = Rig();
  Group &g = r.groups[0];
  g.count = c.n > MAX_RIG_LIGHTS ? MAX_RIG_LIGHTS : c.n; g.first = c.first; g.spacing = c.spacing;
  const Profile &p = PROFILES[LT_PAR7];
  bool par7 = c.footprint == p.footprint && !memcmp(c.rgb, p.rgb, 3) && c.nfixed == p.nfixed;
  for (int i = 0; par7 && i < p.nfixed; i++) par7 = c.fixed[i].ch == p.fixed[i].ch && c.fixed[i].val == p.fixed[i].val;
  g.type = par7 ? LT_PAR7 : LT_CUSTOM;
  if (!par7) {
    r.custom_fp = c.footprint; memcpy(r.custom_rgb, c.rgb, 3); r.custom_white = 0; r.custom_nfixed = c.nfixed;
    memcpy(r.custom_fixed, c.fixed, sizeof r.custom_fixed);
  }
  r.line_up();
}

static uint32_t crc32(const uint8_t *p, size_t n) {
  uint32_t c = 0xFFFFFFFFu;
  for (size_t i = 0; i < n; i++) { c ^= p[i]; for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1))); }
  return ~c;
}
size_t rig_encode(const Rig &r, uint8_t *out, size_t cap) {
  if (cap < RIG_BLOB_SIZE || rig_check(r)) return 0;
  size_t i = 0;
  out[i++] = 'D'; out[i++] = 'R'; out[i++] = 1; out[i++] = 0;
  out[i++] = r.ngroups;
  for (int g = 0; g < MAX_GROUPS; g++) {
    Group q = g < r.ngroups ? r.groups[g] : Group();
    out[i++] = q.type; out[i++] = q.count; out[i++] = q.first & 255; out[i++] = q.first >> 8; out[i++] = q.spacing;
  }
  out[i++] = r.custom_fp; for (int k = 0; k < 3; k++) out[i++] = r.custom_rgb[k];
  out[i++] = r.custom_white; out[i++] = r.custom_nfixed;
  for (int k = 0; k < MAX_FIXED; k++) { out[i++] = r.custom_fixed[k].ch; out[i++] = r.custom_fixed[k].val; }
  out[i++] = r.rows; out[i++] = r.ncells;
  for (int k = 0; k < MAX_CELLS; k++) out[i++] = k < r.ncells ? r.map[k] : NO_LIGHT;
  uint32_t crc = crc32(out, i);
  for (int k = 0; k < 4; k++) out[i++] = crc >> (8 * k) & 255;
  return i;
}
bool rig_decode(const uint8_t *in, size_t len, Rig &out) {
  out = Rig();
  if (!in || len != RIG_BLOB_SIZE || in[0] != 'D' || in[1] != 'R' || in[2] != 1) return false;
  uint32_t want = 0;
  for (int k = 0; k < 4; k++) want |= (uint32_t)in[len - 4 + k] << (8 * k);
  if (crc32(in, len - 4) != want) return false;
  Rig r; size_t i = 4;
  r.ngroups = in[i++];
  if (r.ngroups < 1 || r.ngroups > MAX_GROUPS) return false;
  for (int g = 0; g < MAX_GROUPS; g++) {
    Group &q = r.groups[g];
    q.type = in[i++]; q.count = in[i++]; q.first = in[i] | in[i + 1] << 8; i += 2; q.spacing = in[i++];
  }
  r.custom_fp = in[i++]; for (int k = 0; k < 3; k++) r.custom_rgb[k] = in[i++];
  r.custom_white = in[i++]; r.custom_nfixed = in[i++];
  for (int k = 0; k < MAX_FIXED; k++) { r.custom_fixed[k].ch = in[i++]; r.custom_fixed[k].val = in[i++]; }
  r.rows = in[i++]; r.ncells = in[i++];
  for (int k = 0; k < MAX_CELLS; k++) r.map[k] = in[i++];
  if (rig_check(r)) return false;
  out = r;
  return true;
}

void rig_write(const Profile &p, uint16_t a, uint8_t r, uint8_t g, uint8_t b, uint8_t *dmx) {
  for (int k = 0; k < p.nfixed; k++) dmx[a + p.fixed[k].ch - 1] = p.fixed[k].val;
  uint8_t w = 0;
  if (p.white) { w = r < g ? r : g; if (b < w) w = b; dmx[a + p.white - 1] = w; }   // the shared part goes to the white LED, as Stage Lighting does on its swivels
  dmx[a + p.rgb[0] - 1] = r - w; dmx[a + p.rgb[1] - 1] = g - w; dmx[a + p.rgb[2] - 1] = b - w;
  rig_write2(p, a, r, g, b, dmx);
}
void rig_write2(const Profile &p, uint16_t a, uint8_t r, uint8_t g, uint8_t b, uint8_t *dmx) {
  if (p.rgb2[0]) { dmx[a + p.rgb2[0] - 1] = r; dmx[a + p.rgb2[1] - 1] = g; dmx[a + p.rgb2[2] - 1] = b; }
}

}  // namespace scenes
