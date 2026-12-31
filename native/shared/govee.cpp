#include "govee.h"
#include <stdio.h>
#include <string.h>
#include "govee_skus.h"

namespace scenes {
const char *const GOVEE_SCAN = "{\"msg\": {\"cmd\": \"scan\", \"data\": {\"account_topic\": \"reserve\"}}}";
int govee_packet(char *out, size_t cap, Rgb c) {
  return snprintf(out, cap, "{\"msg\": {\"cmd\": \"colorwc\", \"data\": {\"color\": {\"r\": %d, \"g\": %d, \"b\": %d}, \"colorTemInKelvin\": 0}}}", c.r, c.g, c.b);
}
bool GoveeBulb::due(Rgb c, double now, Rgb &wire) {
  wire = c.r | c.g | c.b ? c : Rgb{1, 1, 1};
  const double since = now - t_;
  if (!heard_ || (quiet_ && since < 5.0)) return false;
  const bool same = has_ && last_.r == wire.r && last_.g == wire.g && last_.b == wire.b;
  return same ? since >= 1.0 : since >= 0.05;        // the same colour again once a second (a lost packet heals), a new one 20 times a second at most
}
bool GoveeBulb::probe(double now, bool strip) {
  if (heard_ && now - heard_t_ > 65.0) quiet_ = true;
  if (now - probe_t_ < (ok() && !strip ? 20.0 : 2.0)) return false;
  if (heard_ && probe_t_ > heard_t_) missed_++;      // the last question got no answer
  probe_t_ = now; return true;
}
const char *const GOVEE_BRIGHT = "{\"msg\": {\"cmd\": \"brightness\", \"data\": {\"value\": 100}}}";
const char *const GOVEE_STREAM_ON = "{\"msg\": {\"cmd\": \"razer\", \"data\": {\"pt\": \"uwABsQEK\"}}}";
const char *const GOVEE_STREAM_OFF = "{\"msg\": {\"cmd\": \"razer\", \"data\": {\"pt\": \"uwABsQAL\"}}}";
int govee_pieces(const char *sku) {
  for (const auto &s : GOVEE_SKUS) if (!strcmp(s.sku, sku)) return s.n;
  return 0;
}
int govee_frame(char *out, size_t cap, const Rgb *c, int n) {
  static const char B[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  static const uint8_t HEAD[5] = {0xBB, 0x00, 0xFA, 0xB0, 0x00};
  if (n < 1 || n > MAX_PIECES || cap < (size_t)((7 + 3 * n + 2) / 3 * 4 + 60)) return 0;
  uint8_t b[7 + 3 * MAX_PIECES]; int m = 0, o = snprintf(out, cap, "{\"msg\": {\"cmd\": \"razer\", \"data\": {\"pt\": \"");
  memcpy(b, HEAD, 5); m = 5; b[m++] = n;
  for (int i = 0; i < n; i++) { b[m++] = c[i].r; b[m++] = c[i].g; b[m++] = c[i].b; }
  uint8_t x = 0; for (int i = 0; i < m; i++) x ^= b[i];
  b[m++] = x;
  for (int i = 0; i < m; i += 3) {
    const uint32_t v = b[i] << 16 | (i + 1 < m ? b[i + 1] << 8 : 0) | (i + 2 < m ? b[i + 2] : 0);
    out[o++] = B[v >> 18]; out[o++] = B[v >> 12 & 63]; out[o++] = i + 1 < m ? B[v >> 6 & 63] : '='; out[o++] = i + 2 < m ? B[v & 63] : '=';
  }
  return o + snprintf(out + o, cap - o, "\"}}}");
}
void govee_blend(const Rgb *p, int np, Rgb *out, int n) {
  for (int i = 0; i < n; i++) {
    double x = (i + .5) / n * np - .5; if (x < 0) x = 0; if (x > np - 1) x = np - 1;
    const int a = (int)x, b = a + 1 < np ? a + 1 : a; const double f = x - a;
    out[i] = Rgb{(uint8_t)(p[a].r + (p[b].r - p[a].r) * f + .5), (uint8_t)(p[a].g + (p[b].g - p[a].g) * f + .5), (uint8_t)(p[a].b + (p[b].b - p[a].b) * f + .5)};
  }
}
uint32_t GoveeStrip::mark(const Rgb *c, int n) { uint32_t h = 2166136261u; for (int i = 0; i < n; i++) { h = (h ^ c[i].r) * 16777619u; h = (h ^ c[i].g) * 16777619u; h = (h ^ c[i].b) * 16777619u; } return h; }
GoveeStrip::Send GoveeStrip::due(const Rgb *c, int n, double now) const {
  if (arm_ == 0) return BRIGHT;
  if (arm_ < 3 && now - arm_t_ < 0.0999) return NONE;
  if (arm_ == 1) return ON;
  if (arm_ == 2) return FRAME;
  const double since = now - t_;
  return since >= (n == n_ && mark(c, n) == last_ ? 1.0 : MIN_S) ? FRAME : NONE;
}
void GoveeStrip::sent(Send s, const Rgb *c, int n, double now) {
  if (s == BRIGHT) { arm_ = 1; start_ = arm_t_ = now; }
  else if (s == ON) { arm_ = 2; arm_t_ = now; }
  else if (s == FRAME) { t_ = arm_ == 2 ? start_ : now; arm_ = 3; n_ = n; last_ = mark(c, n); }      // (Stage Lighting counts the first one from the start of the wake)
}
}  // namespace scenes
