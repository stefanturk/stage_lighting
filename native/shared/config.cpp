#include "config.h"
#include <string.h>

namespace scenes {

static const uint8_t MAGIC0 = 'D', MAGIC1 = 'C', VERSION = 7, VERSION_V6 = 6, VERSION_V5 = 5, VERSION_V4 = 4, VERSION_V3 = 3, VERSION_V2 = 2, VERSION_V1 = 1;   // 1: ONE speed and drift for all scenes; 2: four scenes; 3: eight scenes + Auto Scene length and mask; 4: eleven scenes; 5: Beat Light; 6: brightness, warmth, Front White; 7: 29 scenes
static const int OLD_SCENES = 11;                      // how many scenes versions 4 to 6 knew; version 7 keeps those where they were and adds the rest at the end

void config_default(Config &c) { c = Config(); }

bool config_valid(const Config &c) {
  if (c.n < 1 || c.n > MAX_CFG_LIGHTS) return false;
  if (c.footprint < 1 || c.footprint > 32) return false;
  if (c.spacing < 1) return false;
  if (c.first < 1) return false;
  if ((int)c.first + (int)(c.n - 1) * c.spacing + c.footprint - 1 > 512) return false;
  for (int i = 0; i < 3; i++) {
    if (c.rgb[i] < 1 || c.rgb[i] > c.footprint) return false;
    for (int j = i + 1; j < 3; j++) if (c.rgb[i] == c.rgb[j]) return false;
  }
  if (c.nfixed > MAX_FIXED) return false;
  for (int i = 0; i < c.nfixed; i++) {
    if (c.fixed[i].ch < 1 || c.fixed[i].ch > c.footprint) return false;
    for (int k = 0; k < 3; k++) if (c.fixed[i].ch == c.rgb[k]) return false;
    for (int j = i + 1; j < c.nfixed; j++) if (c.fixed[i].ch == c.fixed[j].ch) return false;
  }
  if (c.scene > Config::NSCENES) return false;
  for (int i = 0; i < Config::NSCENES; i++) if (c.speeds[i] > 3 || c.drifts[i] > 100) return false;
  if (c.beat_ms < 250 || c.beat_ms > 2000) return false;
  if (c.sensitivity > 100 || c.dim_delay_s > 600) return false;
  if (c.auto_dim > 1 || c.auto_scene > 1) return false;
  for (int i = 0; i < Config::NBRI; i++) if (c.bri[i][1] > 100 || c.bri[i][0] + 20 > c.bri[i][1]) return false;
  if (c.warmth > 100 || c.front_white > 1 || c.lasers > 1) return false;
  if (c.beat_light > 1 || c.beat_style > 3 || c.beat_rate > 3) return false;
  if (c.auto_len > 2 || (c.auto_mask & Config::ROTATION) == 0 || (c.auto_mask & ~(Config::ROTATION | Config::HOLD_ROW)) > 1) return false;
  return true;
}

static uint32_t crc32(const uint8_t *p, size_t n) {
  uint32_t c = 0xFFFFFFFFu;
  for (size_t i = 0; i < n; i++) {
    c ^= p[i];
    for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1)));
  }
  return ~c;
}

namespace {
struct W { uint8_t *p; size_t i; W(uint8_t *q) : p(q), i(0) {} void u8(uint8_t v) { p[i++] = v; } void u16(uint16_t v) { u8(v & 255); u8(v >> 8); } };
struct R { const uint8_t *p; size_t i; R(const uint8_t *q, size_t at) : p(q), i(at) {} uint8_t u8() { return p[i++]; } uint16_t u16() { uint16_t a = u8(); return a | (uint16_t)(u8() << 8); } };
}

size_t config_encode(const Config &c, uint8_t *out, size_t cap) {
  if (cap < CONFIG_BLOB_SIZE || !config_valid(c)) return 0;
  W w(out);
  w.u8(MAGIC0); w.u8(MAGIC1); w.u8(VERSION); w.u8(CONFIG_BLOB_SIZE - 4 - 4);   // header, then payload length
  w.u8(c.n); w.u16(c.first); w.u8(c.spacing); w.u8(c.footprint);
  for (int i = 0; i < 3; i++) w.u8(c.rgb[i]);
  w.u8(c.nfixed);
  for (int i = 0; i < MAX_FIXED; i++) { w.u8(i < c.nfixed ? c.fixed[i].ch : 0); w.u8(i < c.nfixed ? c.fixed[i].val : 0); }
  w.u8(c.scene);
  for (int i = 0; i < OLD_SCENES; i++) w.u8(c.speeds[i]);
  for (int i = 0; i < OLD_SCENES; i++) w.u8(c.drifts[i]);
  for (int i = 0; i < 3; i++) w.u8(c.color[i]);
  for (int i = 0; i < 3; i++) w.u8(c.ocean_color[i]);
  w.u16(c.beat_ms); w.u8(c.sensitivity); w.u16(c.dim_delay_s); w.u8(c.auto_dim); w.u8(c.auto_scene); w.u8(c.auto_len); w.u8(c.auto_mask & 255);
  w.u8(c.beat_light); w.u8(c.beat_style); w.u8(c.beat_rate);
  for (int i = 0; i < 2; i++) { w.u8(c.bri[i][0]); w.u8(c.bri[i][1]); }
  w.u8(c.warmth); w.u8(c.front_white);
  while (w.i < CONFIG_BLOB_SIZE_V6 - 4) w.u8(0);
  for (int i = OLD_SCENES; i < Config::OLD_V7; i++) w.u8(c.speeds[i]);
  for (int i = OLD_SCENES; i < Config::OLD_V7; i++) w.u8(c.drifts[i]);
  w.u8(c.auto_mask >> 8 & 255); w.u16(c.auto_mask >> 16); w.u8(c.lasers);          // lasers: was padding (0 = off) before firmware 0.14
  for (int i = Config::OLD_V7; i < Config::NSCENES; i++) { w.u8(c.speeds[i] + 1); w.u8(c.drifts[i] + 1); }      // one more than the value: these bytes were padding before 0.16, and 0 = never stored
  for (int i = 2; i < Config::NBRI; i++) { w.u8(c.bri[i][0]); w.u8(c.bri[i][1]); }      // the swivels' brightness, since 0.18. The top is never 0, so 0 = never stored
  while (w.i < CONFIG_BLOB_SIZE - 4) w.u8(0);          // padding, keeps the size fixed
  uint32_t crc = crc32(out, CONFIG_BLOB_SIZE - 4);
  for (int i = 0; i < 4; i++) out[CONFIG_BLOB_SIZE - 4 + i] = (crc >> (8 * i)) & 255;
  return CONFIG_BLOB_SIZE;
}

bool config_decode(const uint8_t *in, size_t len, Config &out) {
  config_default(out);
  if (!in || len < 8) return false;
  if (in[0] != MAGIC0 || in[1] != MAGIC1) return false;
  const uint8_t ver = in[2];
  const size_t want_len = ver == VERSION ? CONFIG_BLOB_SIZE : ver == VERSION_V6 || ver == VERSION_V5 ? CONFIG_BLOB_SIZE_V6 : (ver == VERSION_V4 || ver == VERSION_V3) ? CONFIG_BLOB_SIZE_V4 : ((ver == VERSION_V2 || ver == VERSION_V1) ? CONFIG_BLOB_SIZE_OLD : 0);
  if (want_len == 0 || len != want_len || in[3] != want_len - 8) return false;
  uint32_t want = 0;
  for (int i = 0; i < 4; i++) want |= (uint32_t)in[want_len - 4 + i] << (8 * i);
  if (crc32(in, want_len - 4) != want) return false;
  Config c;
  R r(in, 4);
  c.n = r.u8(); c.first = r.u16(); c.spacing = r.u8(); c.footprint = r.u8();
  for (int i = 0; i < 3; i++) c.rgb[i] = r.u8();
  c.nfixed = r.u8();
  for (int i = 0; i < MAX_FIXED; i++) { c.fixed[i].ch = r.u8(); c.fixed[i].val = r.u8(); }
  c.scene = r.u8();
  if (ver == VERSION_V1) { uint8_t sp = r.u8(), dr = r.u8(); for (int i = 0; i < Config::NSCENES; i++) { c.speeds[i] = sp; c.drifts[i] = dr; } }   // v1: the same for every scene
  else if (ver == VERSION_V2) { for (int i = 0; i < 4; i++) c.speeds[i] = r.u8(); for (int i = 0; i < 4; i++) c.drifts[i] = r.u8(); }   // v2: four scenes; the new four keep the defaults
  else if (ver == VERSION_V3) { for (int i = 0; i < 8; i++) c.speeds[i] = r.u8(); for (int i = 0; i < 8; i++) c.drifts[i] = r.u8(); }   // v3: eight scenes; Strobe, All and Everywhere keep the defaults
  else { for (int i = 0; i < OLD_SCENES; i++) c.speeds[i] = r.u8(); for (int i = 0; i < OLD_SCENES; i++) c.drifts[i] = r.u8(); }
  for (int i = 0; i < 3; i++) c.color[i] = r.u8();
  for (int i = 0; i < 3; i++) c.ocean_color[i] = r.u8();
  c.beat_ms = r.u16(); c.sensitivity = r.u8(); c.dim_delay_s = r.u16(); c.auto_dim = r.u8(); c.auto_scene = r.u8();
  if (ver >= VERSION_V3) { c.auto_len = r.u8(); uint8_t m = r.u8(); if (m != 0xFE || ver == VERSION) c.auto_mask = m | (Config::FAVORITES & Config::HOLD_ROW); }   // a choice you made is kept; never chosen = today's board
  if (ver >= VERSION_V5) { c.beat_light = r.u8(); c.beat_style = r.u8(); c.beat_rate = r.u8(); }
  if (ver >= VERSION_V6) { for (int i = 0; i < 2; i++) { c.bri[i][0] = r.u8(); c.bri[i][1] = r.u8(); } c.warmth = r.u8(); c.front_white = r.u8(); }
  if (ver >= VERSION) {
    r.i = CONFIG_BLOB_SIZE_V6 - 4;
    for (int i = OLD_SCENES; i < Config::OLD_V7; i++) c.speeds[i] = r.u8();
    for (int i = OLD_SCENES; i < Config::OLD_V7; i++) c.drifts[i] = r.u8();
    uint32_t m = c.auto_mask & 255; m |= (uint32_t)r.u8() << 8; m |= (uint32_t)r.u16() << 16; c.auto_mask = m;
    c.lasers = r.u8();
    for (int i = Config::OLD_V7; i < Config::NSCENES; i++) { const uint8_t s = r.u8(), d = r.u8(); if (s) c.speeds[i] = s - 1; if (d) c.drifts[i] = d - 1; }
    for (int i = 2; i < Config::NBRI; i++) { const uint8_t lo = r.u8(), hi = r.u8(); if (hi) { c.bri[i][0] = lo; c.bri[i][1] = hi; } else { c.bri[i][0] = c.bri[0][0]; c.bri[i][1] = c.bri[0][1]; } }      // before 0.18 they followed the pars
  }
  if (!config_valid(c)) return false;                  // a good CRC with nonsense values still falls back
  out = c;
  return true;
}

}  // namespace scenes
