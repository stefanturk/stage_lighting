// Test for the light list and the map: addresses, rows, moving lights, storage, and carrying old settings over.
#include "rig.h"
#include <stdio.h>
#include <string.h>
using namespace scenes;
static int fails = 0, checks = 0;
#define CHECK(c) do { checks++; if (!(c)) { fails++; printf("FAIL line %d: %s\n", __LINE__, #c); } } while (0)
static int addr(const Rig &r, int i) { uint8_t t; uint16_t a; return r.light(i, t, a) ? a : -1; }
static int type(const Rig &r, int i) { uint8_t t; uint16_t a; return r.light(i, t, a) ? t : -1; }

int main() {
  Rig d;
  CHECK(!rig_check(d)); CHECK(d.lights() == 16 && addr(d, 0) == 10 && addr(d, 15) == 160 && addr(d, 16) == -1);
  { uint8_t c[LT_COUNT] = {0}; c[LT_WHEEL11] = 3; Rig r; CHECK(!rig_set_counts(r, c) && addr(r, 0) == 340 && addr(r, 1) == 351 && addr(r, 2) == 362);      // Stage Lighting's addresses
    c[LT_SWIVEL] = 4; CHECK(!rig_set_counts(r, c)); c[LT_WHEEL] = 1; CHECK(!rig_set_counts(r, c) && !rig_check(r)); c[LT_WHEEL] = 2; const char *e = rig_set_counts(r, c); CHECK(e && !strcmp(e, "8 swivels at most") && r.lights() == 8); }
  for (int t = 0; t < LT_COUNT; t++) {          // every built-in type is valid alone, at its own maximum, at its own address
    uint8_t c[LT_COUNT] = {0}; c[t] = profile_of(t).max; Rig r; const char *e = rig_set_counts(r, c);
    if (e) printf("type %d: %s\n", t, e);
    CHECK(!e && r.lights() == c[t] && addr(r, 0) == profile_of(t).first);
  }
  { // mixed: pars and hexes keep Stage Lighting's addresses, a third kind that also wants 10 is moved to a free place
    uint8_t c[LT_COUNT] = {8, 2, 4, 0, 0, 0, 0}; Rig r; CHECK(!rig_set_counts(r, c));
    CHECK(r.lights() == 14 && addr(r, 0) == 10 && type(r, 8) == LT_HEX8 && addr(r, 8) == 200 && type(r, 10) == LT_RGB3 && addr(r, 10) == 90 && addr(r, 13) == 120);
  }
  { // Govee bulbs: no DMX, and taking one away leaves the others where they stand
    Rig r; CHECK(!rig_bulbs(r, 3) && r.lights() == 19 && type(r, 16) == LT_GOVEE && addr(r, 18) == 3 && !rig_check(r)); CHECK(r.swap(0, 18) && r.cell_of(18) == 0);
    CHECK(!rig_bulbs(r, 2, 0) && r.lights() == 18 && r.cell_of(17) == 0 && r.cell_of(16) == 16 && r.cell_of(0) == 17); CHECK(rig_bulbs(r, 17) && r.lights() == 18); CHECK(!rig_bulbs(r, 0) && r.lights() == 16);
    { Rig t; CHECK(!rig_bulbs(t, 3) && !rig_bulbs(t, 4, -1, 1) && t.cell_of(16) == 16 && t.cell_of(18) == 17 && t.cell_of(19) == 18 && t.cell_of(17) == 19 && !rig_check(t)); }
    uint8_t b[RIG_BLOB_SIZE]; Rig q; CHECK(!rig_bulbs(r, 5) && rig_encode(r, b, sizeof b) == RIG_BLOB_SIZE && rig_decode(b, sizeof b, q) && q.lights() == 21); }
  { // errors leave the rig alone
    Rig r; Rig before = r; uint8_t none[LT_COUNT] = {0}, many[LT_COUNT] = {19, 6, 8, 0, 0, 0, 0}, big[LT_COUNT] = {20, 0, 0, 0, 0, 0, 0};
    CHECK(rig_set_counts(r, none)); CHECK(rig_set_counts(r, many)); CHECK(rig_set_counts(r, big)); CHECK(!memcmp(&r, &before, sizeof r));
  }
  { // rows and positions follow Stage Lighting's _cell
    Rig r; int x, y;
    r.cell_pos(15, x, y); CHECK(x == 15 && y == 0);
    r.set_rows(2); r.cell_pos(7, x, y); CHECK(x == 7 && y == 0); r.cell_pos(8, x, y); CHECK(x == 0 && y == 1); CHECK(r.cols() == 8);
    r.set_rows(3); CHECK(r.ncells == 18 && r.cols() == 6); r.cell_pos(13, x, y); CHECK(x == 1 && y == 2); CHECK(r.map[17] == NO_LIGHT && !rig_check(r));
    r.set_rows(4); CHECK(r.ncells == 16 && r.cols() == 4); r.set_rows(1); CHECK(r.ncells == 16 && r.cell_of(15) == 15);
  }
  { // dragging, then changing counts: lights keep their order on the map
    Rig r; CHECK(r.swap(0, 15) && r.cell_of(0) == 15 && !r.swap(0, 16) && !r.swap(-1, 2));
    uint8_t same[LT_COUNT] = {16, 0, 0, 0, 0, 0, 0}; CHECK(!rig_set_counts(r, same) && r.cell_of(0) == 15);
    uint8_t less[LT_COUNT] = {4, 0, 0, 0, 0, 0, 0}; CHECK(!rig_set_counts(r, less) && r.ncells == 4 && r.map[0] == 1 && r.map[3] == 0);
    uint8_t more[LT_COUNT] = {4, 2, 0, 0, 0, 0, 0}; CHECK(!rig_set_counts(r, more) && r.ncells == 6 && r.map[3] == 0 && r.map[4] == 4);
    uint8_t nohex[LT_COUNT] = {4, 0, 0, 0, 0, 0, 0}; r.swap(0, 5); CHECK(!rig_set_counts(r, nohex) && r.ncells == 4 && !rig_check(r));
  }
  { // bad rigs are named
    Rig r; r.groups[0].spacing = 6; CHECK(rig_check(r)); r = Rig(); r.groups[0].first = 400; CHECK(rig_check(r));
    r = Rig(); r.map[3] = 2; CHECK(rig_check(r)); r = Rig(); r.map[3] = 16; CHECK(rig_check(r)); r = Rig(); r.rows = 5; CHECK(rig_check(r));
    r = Rig(); r.groups[0].type = LT_CUSTOM; CHECK(!rig_check(r)); r.custom_rgb[1] = 2; CHECK(rig_check(r)); r.custom_rgb[1] = 8; CHECK(rig_check(r));
  }
  { // storage: round trip, and every single-bit flip is caught
    Rig r; uint8_t c[LT_COUNT] = {6, 2, 0, 0, 3, 0, 0}; CHECK(!rig_set_counts(r, c)); r.set_rows(3); r.swap(1, 9);
    uint8_t b[RIG_BLOB_SIZE]; CHECK(rig_encode(r, b, sizeof b) == RIG_BLOB_SIZE); CHECK(rig_encode(r, b, sizeof b - 1) == 0);
    Rig q; CHECK(rig_decode(b, sizeof b, q)); CHECK(q.lights() == 11 && q.rows == 3 && q.ncells == r.ncells && !memcmp(q.map, r.map, q.ncells) && addr(q, 8) == addr(r, 8));
    int bad = 0; for (size_t i = 0; i < sizeof b; i++) for (int k = 0; k < 8; k++) { b[i] ^= 1 << k; if (!rig_decode(b, sizeof b, q) && q.lights() == 16) bad++; b[i] ^= 1 << k; }
    CHECK(bad == (int)sizeof b * 8); CHECK(!rig_decode(nullptr, 0, q) && !rig_decode(b, 10, q));
  }
  { // the old single-group settings carry over
    Config c; Rig r; rig_from_config(r, c); CHECK(r.groups[0].type == LT_PAR7 && r.lights() == 16 && !rig_check(r));
    c.n = 6; c.first = 1; c.spacing = 4; c.footprint = 4; c.rgb[0] = 1; c.rgb[1] = 2; c.rgb[2] = 3; c.nfixed = 1; c.fixed[0].ch = 4; c.fixed[0].val = 9;
    CHECK(config_valid(c)); rig_from_config(r, c); CHECK(r.groups[0].type == LT_CUSTOM && r.lights() == 6 && addr(r, 5) == 21 && !rig_check(r));
    uint8_t dmx[513] = {0}; rig_write(r.profile(LT_CUSTOM), 21, 10, 20, 30, dmx); CHECK(dmx[21] == 10 && dmx[22] == 20 && dmx[23] == 30 && dmx[24] == 9);
  }
  { // what goes on the wire
    uint8_t dmx[513] = {0}; rig_write(profile_of(LT_PAR7), 10, 1, 2, 3, dmx); CHECK(dmx[10] == 255 && dmx[11] == 1 && dmx[12] == 2 && dmx[13] == 3 && dmx[14] == 0);
    rig_write(profile_of(LT_RGBW4), 100, 200, 120, 50, dmx); CHECK(dmx[100] == 150 && dmx[101] == 70 && dmx[102] == 0 && dmx[103] == 50 && dmx[104] == 0);
    memset(dmx, 77, sizeof dmx); rig_write(profile_of(LT_FOG), 440, 9, 8, 7, dmx); CHECK(dmx[439] == 77 && dmx[440] == 0 && dmx[441] == 9 && dmx[443] == 7 && dmx[444] == 0 && dmx[446] == 9 && dmx[448] == 7 && dmx[449] == 0 && dmx[451] == 0 && dmx[452] == 0 && dmx[453] == 77);
    rig_write(profile_of(LT_HEX8), 505, 5, 6, 7, dmx); CHECK(dmx[505] == 5 && dmx[511] == 255 && dmx[512] == 48);
  }
  printf("%d checks, %d failed\n", checks, fails);
  return fails != 0;
}
