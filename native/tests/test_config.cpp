// Test for the stored settings: round trip, and every kind of bad blob falls back to the default grid.
#include "config.h"
#include <stdio.h>
#include <string.h>
using namespace scenes;

static int fails = 0, checks = 0;
#define CHECK(c) do { checks++; if (!(c)) { fails++; printf("FAIL line %d: %s\n", __LINE__, #c); } } while (0)

static const uint32_t HOLD4 = Config::FAVORITES & Config::HOLD_ROW;
static bool is_default(const Config &c) { Config d; return memcmp(&c, &d, sizeof c) == 0 || (
  c.n == d.n && c.first == d.first && c.spacing == d.spacing && c.footprint == d.footprint && c.scene == d.scene &&
  c.rgb[0] == 2 && c.rgb[1] == 3 && c.rgb[2] == 4 && c.nfixed == 4 && c.beat_ms == 500); }

int main() {
  uint8_t blob[CONFIG_BLOB_SIZE];
  Config d; config_default(d);
  // out of the box, with no phone at all: scenes that change by themselves, dim in a quiet room, soft flash on the beat, nothing dangerous
  CHECK(d.auto_scene == 1 && d.auto_dim == 1 && d.beat_light == 1 && d.beat_style == 0 && d.lasers == 0);
  CHECK(Config::ROTATION & Config::mask_of(d.scene));     // it starts in a scene that Auto Scene may leave (it would sit in Dim for ever)
  CHECK(config_valid(d));
  CHECK(d.n == 16 && d.first == 10 && d.spacing == 10 && d.footprint == 7);

  // round trip of a changed config
  Config c = d; c.n = 8; c.first = 20; c.scene = 2; c.speeds[1] = 3; c.drifts[1] = 80; c.speeds[3] = 0; c.drifts[3] = 7; c.beat_ms = 400; c.sensitivity = 70; c.dim_delay_s = 120; c.speeds[7] = 2; c.drifts[6] = 33; c.speeds[8] = 3; c.drifts[9] = 77; c.speeds[10] = 0; c.drifts[10] = 5; c.auto_len = 2; c.auto_mask = 0xA6; c.speeds[28] = 3; c.drifts[11] = 99; c.auto_mask |= Config::mask_of(27) | Config::mask_of(25);
  c.color[0] = 10; c.color[1] = 20; c.color[2] = 30; c.nfixed = 2; c.fixed[1] = {5, 9};
  CHECK(config_encode(c, blob, sizeof blob) == CONFIG_BLOB_SIZE);
  Config r;
  CHECK(config_decode(blob, sizeof blob, r));
  CHECK(r.n == 8 && r.first == 20 && r.scene == 2 && r.speeds[1] == 3 && r.drifts[1] == 80 && r.speeds[0] == 1 && r.speeds[3] == 0 && r.drifts[3] == 7 && r.beat_ms == 400);
  CHECK(r.speeds[8] == 3 && r.drifts[9] == 77 && r.speeds[10] == 0 && r.drifts[10] == 5 && r.speeds[7] == 2 && r.drifts[6] == 33 && r.speeds[5] == 1 && r.auto_len == 2 && r.auto_mask == (0xA6 | 1u << 26 | 1u << 24) && r.speeds[28] == 3 && r.drifts[11] == 99 && r.speeds[27] == 1);
  CHECK(r.sensitivity == 70 && r.dim_delay_s == 120 && r.color[2] == 30 && r.nfixed == 2 && r.fixed[1].ch == 5 && r.fixed[1].val == 9);

  // empty / missing / short / long
  CHECK(!config_decode(nullptr, 0, r) && is_default(r));
  CHECK(!config_decode(blob, 0, r) && is_default(r));
  CHECK(!config_decode(blob, CONFIG_BLOB_SIZE - 1, r) && is_default(r));
  uint8_t big[CONFIG_BLOB_SIZE + 1]; memcpy(big, blob, sizeof blob); big[CONFIG_BLOB_SIZE] = 0;
  CHECK(!config_decode(big, sizeof big, r) && is_default(r));
  // erased flash (all 0xFF) and all zeros
  uint8_t ff[CONFIG_BLOB_SIZE]; memset(ff, 0xFF, sizeof ff);
  CHECK(!config_decode(ff, sizeof ff, r) && is_default(r));
  uint8_t zz[CONFIG_BLOB_SIZE]; memset(zz, 0, sizeof zz);
  CHECK(!config_decode(zz, sizeof zz, r) && is_default(r));
  // every single-bit flip anywhere in the blob is caught
  int caught = 0, total = 0;
  for (size_t i = 0; i < CONFIG_BLOB_SIZE; i++) for (int b = 0; b < 8; b++) {
    uint8_t t[CONFIG_BLOB_SIZE]; memcpy(t, blob, sizeof t); t[i] ^= (1 << b);
    total++; if (!config_decode(t, sizeof t, r) && is_default(r)) caught++;
  }
  CHECK(caught == total);
  // wrong version
  { uint8_t t[CONFIG_BLOB_SIZE]; memcpy(t, blob, sizeof t); t[2] = 8; CHECK(!config_decode(t, sizeof t, r)); }
  // version 5: Beat Light round trip, and a version 4 blob (72 bytes) from before it keeps everything and gets soft Beat Light, on
  { Config b = c; b.beat_light = 0; b.beat_style = 3; b.beat_rate = 2; uint8_t t[CONFIG_BLOB_SIZE]; CHECK(config_encode(b, t, sizeof t) == CONFIG_BLOB_SIZE); CHECK(config_decode(t, sizeof t, r) && r.beat_light == 0 && r.beat_style == 3 && r.beat_rate == 2 && r.auto_mask == c.auto_mask); }
  { uint8_t t[CONFIG_BLOB_SIZE_V4]; memcpy(t, blob, sizeof t); t[2] = 4; t[3] = CONFIG_BLOB_SIZE_V4 - 8; t[67] = 0;
    uint32_t k = 0xFFFFFFFFu; for (size_t i = 0; i < CONFIG_BLOB_SIZE_V4 - 4; i++) { k ^= t[i]; for (int j = 0; j < 8; j++) k = (k >> 1) ^ (0xEDB88320u & (0u - (k & 1))); } k = ~k;
    for (int i = 0; i < 4; i++) t[CONFIG_BLOB_SIZE_V4 - 4 + i] = (k >> (8 * i)) & 255;
    CHECK(config_decode(t, sizeof t, r) && r.scene == 2 && r.speeds[8] == 3 && r.drifts[9] == 77 && r.auto_len == 2 && r.auto_mask == (0xA6 | HOLD4) && r.color[2] == 30 && r.beat_light == 1 && r.beat_style == 0 && r.beat_rate == 1); }
  // version 6: brightness, warmth, Front White; a version 5 blob keeps its Beat Light and gets the defaults for these
  { Config b = c; b.bri[0][0] = 10; b.bri[0][1] = 60; b.bri[1][1] = 45; b.warmth = 30; b.front_white = 1; b.beat_style = 2; uint8_t t[CONFIG_BLOB_SIZE]; config_encode(b, t, sizeof t);
    CHECK(config_decode(t, sizeof t, r) && r.bri[0][0] == 10 && r.bri[0][1] == 60 && r.bri[1][0] == 0 && r.bri[1][1] == 45 && r.warmth == 30 && r.front_white == 1);
    t[2] = 5; t[3] = CONFIG_BLOB_SIZE_V6 - 8; memset(t + 70, 0, CONFIG_BLOB_SIZE_V6 - 4 - 70); uint32_t k = 0xFFFFFFFFu; for (size_t i = 0; i < CONFIG_BLOB_SIZE_V6 - 4; i++) { k ^= t[i]; for (int j = 0; j < 8; j++) k = (k >> 1) ^ (0xEDB88320u & (0u - (k & 1))); } k = ~k;
    for (int i = 0; i < 4; i++) t[CONFIG_BLOB_SIZE_V6 - 4 + i] = (k >> (8 * i)) & 255;
    CHECK(config_decode(t, CONFIG_BLOB_SIZE_V6, r) && r.beat_style == 2 && r.bri[0][0] == 0 && r.bri[0][1] == 100 && r.bri[1][1] == 100 && r.warmth == 100 && r.front_white == 0); }
  { Config b = c; uint8_t t[CONFIG_BLOB_SIZE]; CHECK(c.lasers == 0); b.lasers = 1; config_encode(b, t, sizeof t); CHECK(config_decode(t, sizeof t, r) && r.lasers == 1);   // the swivels' lasers: off unless somebody chose on
    b.lasers = 2; CHECK(!config_valid(b)); }
  { Config b = c; uint8_t t[CONFIG_BLOB_SIZE]; b.speeds[29] = 0; b.drifts[29] = 0; b.speeds[30] = 3; b.drifts[30] = 100; b.scene = 31; config_encode(b, t, sizeof t);      // Hollywood and Disco Ball
    CHECK(config_decode(t, sizeof t, r) && r.scene == 31 && r.speeds[29] == 0 && r.drifts[29] == 0 && r.speeds[30] == 3 && r.drifts[30] == 100 && r.speeds[28] == b.speeds[28]);
    const size_t at = CONFIG_BLOB_SIZE_V6 - 4 + 2 * (Config::OLD_V7 - 11) + 4; t[4 + 5 + 3 + 1 + 16] = 2; memset(t + at, 0, 4);      // as firmware 0.15 stored it: padding there
    uint32_t k = 0xFFFFFFFFu; for (size_t i = 0; i < CONFIG_BLOB_SIZE - 4; i++) { k ^= t[i]; for (int j = 0; j < 8; j++) k = (k >> 1) ^ (0xEDB88320u & (0u - (k & 1))); } k = ~k;
    for (int i = 0; i < 4; i++) t[CONFIG_BLOB_SIZE - 4 + i] = (k >> (8 * i)) & 255;
    CHECK(config_decode(t, sizeof t, r) && r.scene == 2 && r.speeds[29] == 1 && r.drifts[29] == 50 && r.speeds[30] == 1 && r.drifts[30] == 50 && r.lasers == b.lasers && r.auto_mask == b.auto_mask); }
  { Config b = c; b.bri[0][0] = 5; b.bri[0][1] = 70; b.bri[2][0] = 12; b.bri[2][1] = 34; b.bri[3][0] = 40; b.bri[3][1] = 90; uint8_t t[CONFIG_BLOB_SIZE]; config_encode(b, t, sizeof t);      // the swivels' own brightness
    CHECK(config_decode(t, sizeof t, r) && r.bri[2][0] == 12 && r.bri[2][1] == 34 && r.bri[3][0] == 40 && r.bri[3][1] == 90);
    memset(t + CONFIG_BLOB_SIZE_V6 - 4 + 2 * (Config::OLD_V7 - 11) + 4 + 4, 0, 4); uint32_t k = 0xFFFFFFFFu; for (size_t i = 0; i < CONFIG_BLOB_SIZE - 4; i++) { k ^= t[i]; for (int j = 0; j < 8; j++) k = (k >> 1) ^ (0xEDB88320u & (0u - (k & 1))); } k = ~k;
    for (int i = 0; i < 4; i++) t[CONFIG_BLOB_SIZE - 4 + i] = (k >> (8 * i)) & 255;
    CHECK(config_decode(t, sizeof t, r) && r.bri[2][0] == 5 && r.bri[2][1] == 70 && r.bri[3][1] == 70); b.bri[3][1] = 50; CHECK(!config_valid(b)); }      // stored before 0.18: as the pars, like they were
  { Config b = c; b.bri[0][1] = 101; CHECK(!config_valid(b)); b = c; b.bri[1][0] = 81; CHECK(!config_valid(b)); b = c; b.warmth = 101; CHECK(!config_valid(b)); }
  { Config b = c; b.beat_style = 4; CHECK(!config_valid(b)); b = c; b.beat_rate = 4; CHECK(!config_valid(b)); b = c; b.beat_light = 2; CHECK(!config_valid(b)); }

  // nonsense values are refused at encode time, so they can never be stored
  struct { const char *name; Config c; } bad[24]; int nb = 0;
  auto add = [&](const char *nm, Config x) { bad[nb].name = nm; bad[nb].c = x; nb++; };
  { Config x = d; x.n = 0; add("n=0", x); }
  { Config x = d; x.n = 33; add("n=33", x); }
  { Config x = d; x.first = 0; add("first=0", x); }
  { Config x = d; x.first = 400; add("runs past 512", x); }
  { Config x = d; x.rgb[0] = 3; add("rgb duplicate", x); }
  { Config x = d; x.rgb[2] = 9; add("rgb beyond footprint", x); }
  { Config x = d; x.fixed[0].ch = 2; add("fixed on rgb channel", x); }
  { Config x = d; x.scene = Config::NSCENES + 1; add("scene 12", x); }
  { Config x = d; x.speeds[2] = 4; add("speed 4", x); }
  { Config x = d; x.speeds[7] = 4; add("speed 4 on the 8th scene", x); }
  { Config x = d; x.drifts[6] = 101; add("drift 101 on the 7th scene", x); }
  { Config x = d; x.auto_len = 3; add("auto length 3", x); }
  { Config x = d; x.auto_mask = 0x01; add("auto mask with only Dim", x); }
  { Config x = d; x.auto_mask = 0x00; add("auto mask empty", x); }
  { Config x = d; x.beat_ms = 100; add("beat 100", x); }
  { Config x = d; x.sensitivity = 101; add("sens 101", x); }
  { Config x = d; x.dim_delay_s = 601; add("delay 601", x); }
  for (int i = 0; i < nb; i++) { CHECK(!config_valid(bad[i].c)); CHECK(config_encode(bad[i].c, blob, sizeof blob) == 0); }
  // a blob with a GOOD CRC but nonsense values (made by hand) still falls back
  { config_encode(d, blob, sizeof blob); uint8_t t[CONFIG_BLOB_SIZE]; memcpy(t, blob, sizeof t);
    t[4] = 99;   // n = 99, then fix up the CRC
    uint32_t c = 0xFFFFFFFFu; for (size_t i = 0; i < CONFIG_BLOB_SIZE - 4; i++) { c ^= t[i]; for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1))); } c = ~c;
    for (int i = 0; i < 4; i++) t[CONFIG_BLOB_SIZE - 4 + i] = (c >> (8 * i)) & 255;
    CHECK(!config_decode(t, sizeof t, r) && is_default(r)); }
  // an OLD (version 1) blob, one speed and drift for every scene, loads and fills all eight scenes with them
  const size_t OLD = CONFIG_BLOB_SIZE_OLD;
  auto crc_fix = [&](uint8_t *o, size_t len) {
    uint32_t c = 0xFFFFFFFFu; for (size_t k = 0; k < len - 4; k++) { c ^= o[k]; for (int b = 0; b < 8; b++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1))); } c = ~c;
    for (int k = 0; k < 4; k++) o[len - 4 + k] = (c >> (8 * k)) & 255;
  };
  { uint8_t o[CONFIG_BLOB_SIZE_OLD]; memset(o, 0, sizeof o);
    int i = 0; o[i++] = 'D'; o[i++] = 'C'; o[i++] = 1; o[i++] = OLD - 8;
    o[i++] = 16; o[i++] = 10; o[i++] = 0; o[i++] = 10; o[i++] = 7; o[i++] = 2; o[i++] = 3; o[i++] = 4; o[i++] = 4;      // n, first(u16), spacing, footprint, rgb, nfixed
    const uint8_t fx[8][2] = {{1, 255}, {5, 0}, {6, 0}, {7, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}};
    for (int k = 0; k < 8; k++) { o[i++] = fx[k][0]; o[i++] = fx[k][1]; }
    o[i++] = 2; o[i++] = 3; o[i++] = 80;                                    // scene Ocean, speed 3, drift 80
    o[i++] = 255; o[i++] = 140; o[i++] = 40; o[i++] = 0; o[i++] = 90; o[i++] = 255;
    o[i++] = 0xF4; o[i++] = 0x01; o[i++] = 50; o[i++] = 2; o[i++] = 0; o[i++] = 1; o[i++] = 0;   // beat 500 ms, sens 50, delay 2 s, auto dim on, auto scene off
    crc_fix(o, OLD);
    Config u;
    CHECK(config_decode(o, sizeof o, u));
    bool all = true; for (int k = 0; k < Config::NSCENES; k++) if (u.speeds[k] != 3 || u.drifts[k] != 80) all = false;
    CHECK(all && u.scene == 2 && u.n == 16 && u.first == 10 && u.beat_ms == 500 && u.auto_dim == 1 && u.auto_len == 0 && u.auto_mask == Config::FAVORITES); }
  // a version 2 blob (four scenes, what is on the eval board today): its four speeds and drifts carry over; the new four get the defaults
  { uint8_t o[CONFIG_BLOB_SIZE_OLD]; memset(o, 0, sizeof o);
    int i = 0; o[i++] = 'D'; o[i++] = 'C'; o[i++] = 2; o[i++] = OLD - 8;
    o[i++] = 16; o[i++] = 10; o[i++] = 0; o[i++] = 10; o[i++] = 7; o[i++] = 2; o[i++] = 3; o[i++] = 4; o[i++] = 4;
    const uint8_t fx[8][2] = {{1, 255}, {5, 0}, {6, 0}, {7, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}};
    for (int k = 0; k < 8; k++) { o[i++] = fx[k][0]; o[i++] = fx[k][1]; }
    o[i++] = 4;                                                             // scene Disco
    o[i++] = 0; o[i++] = 1; o[i++] = 2; o[i++] = 3;                         // speeds Dim..Disco
    o[i++] = 10; o[i++] = 20; o[i++] = 30; o[i++] = 83;                     // drifts
    o[i++] = 255; o[i++] = 140; o[i++] = 40; o[i++] = 0; o[i++] = 90; o[i++] = 255;
    o[i++] = 0xF4; o[i++] = 0x01; o[i++] = 50; o[i++] = 2; o[i++] = 0; o[i++] = 1; o[i++] = 0;
    crc_fix(o, OLD);
    Config u;
    CHECK(config_decode(o, sizeof o, u));
    CHECK(u.scene == 4 && u.speeds[0] == 0 && u.speeds[3] == 3 && u.drifts[3] == 83 && u.drifts[1] == 20);
    CHECK(u.speeds[4] == 1 && u.drifts[4] == 50 && u.speeds[7] == 1 && u.drifts[7] == 50 && u.auto_len == 0 && u.auto_mask == Config::FAVORITES && u.color[0] == 255); }
  // a version 3 blob (eight scenes, what the eval board holds today): the eight carry over; Strobe, All and Everywhere get the defaults
  { uint8_t o[CONFIG_BLOB_SIZE_V4]; memset(o, 0, sizeof o);
    int i = 0; o[i++] = 'D'; o[i++] = 'C'; o[i++] = 3; o[i++] = CONFIG_BLOB_SIZE_V4 - 8;
    o[i++] = 16; o[i++] = 10; o[i++] = 0; o[i++] = 10; o[i++] = 7; o[i++] = 2; o[i++] = 3; o[i++] = 4; o[i++] = 4;
    const uint8_t fx[8][2] = {{1, 255}, {5, 0}, {6, 0}, {7, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}};
    for (int k = 0; k < 8; k++) { o[i++] = fx[k][0]; o[i++] = fx[k][1]; }
    o[i++] = 5;                                                             // scene Layers
    for (int k = 0; k < 8; k++) o[i++] = k % 4;                             // speeds
    for (int k = 0; k < 8; k++) o[i++] = 10 + k;                            // drifts
    o[i++] = 255; o[i++] = 140; o[i++] = 40; o[i++] = 0; o[i++] = 90; o[i++] = 255;
    o[i++] = 0xF4; o[i++] = 0x01; o[i++] = 50; o[i++] = 2; o[i++] = 0; o[i++] = 1; o[i++] = 0; o[i++] = 1; o[i++] = 0xA6;   // + auto_scene 0, auto_len 1, auto_mask
    crc_fix(o, CONFIG_BLOB_SIZE_V4);
    Config u;
    CHECK(config_decode(o, sizeof o, u));
    CHECK(u.scene == 5 && u.speeds[3] == 3 && u.drifts[7] == 17 && u.auto_len == 1 && u.auto_mask == (0xA6 | HOLD4) && u.color[0] == 255 && u.ocean_color[2] == 255);
    CHECK(u.speeds[8] == 2 && u.drifts[8] == 50 && u.speeds[9] == 1 && u.drifts[9] == 50 && u.speeds[10] == 2 && u.drifts[10] == 50); }
  { Config x = d; x.scene = 11; CHECK(config_valid(x)); x.scene = 9; CHECK(config_valid(x)); uint8_t b[CONFIG_BLOB_SIZE]; Config y; CHECK(config_encode(x, b, sizeof b) == CONFIG_BLOB_SIZE && config_decode(b, sizeof b, y) && y.scene == 9); }   // Strobe, All and Everywhere are real scenes now
  printf("%d checks, %d failed\n", checks, fails);
  return fails ? 1 : 0;
}
