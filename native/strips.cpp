// The strip worker's maths in C++: what colour each piece shows now, how it eases there, Beat Light's flash, and the packet.
// The same arithmetic as strip_worker.py (_desc_target, _strip_worker_slew, _pulse_flash, StripDriver.frame), step for step, so the
// bytes on the wire are identical: hil/test_native_strips.py compares them. The Python stays, and runs when this is not built.
// shared/ is the DMX plug's own code (the dmx_wifi repo). Change it there, then run native/build.py --sync.
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "shared/beatlight.h"
#include "shared/govee.h"
using scenes::Rgb;

namespace {
constexpr double REF_MIN = 0.05, ENTRY_FADE_S = 2.0, DIM_EASE_S = 0.15;      // BRI_REF_MIN, STRIP_ENTRY_FADE_S, STRIP_DIM_EASE_S
enum { COLOUR, SAW, REST, COMET };
struct C3 { int r, g, b; };
struct Slot { int n = 0; double cur[scenes::MAX_PIECES * 3]; bool has_snap = false; double snap_until = 0; int snap_n = 0; double snap[scenes::MAX_PIECES * 3]; };
struct Bri { double tbl[256], live[3]; };
struct Ctx : Bri {
  int segs, nctl; const uint8_t *frame, *rest, *outg, *dmode, *dcol, *dpeak; const float *dtau; const double *dt0, *ctl;
  C3 rest_col; bool has_bri = false;
  int tail = 0; bool has_comet = false; double grad[(scenes::MAX_PIECES + 1) * 3], fall[scenes::MAX_PIECES + 1], period = 0;
  Slot *slots; int nslots;
};
double floordiv(double a, double b) {                // Python's a // b
  double mod = fmod(a, b), div = (a - mod) / b;
  if (mod != 0 && (b < 0) != (mod < 0)) div -= 1.0;
  if (div == 0) return 0;
  double f = floor(div); if (div - f > 0.5) f += 1.0;
  return f;
}
template <class T> T mx3(T a, T b, T c) { T m = a > b ? a : b; return c > m ? c : m; }
C3 window(const Bri &x, C3 c) {                      // _bri_lut_apply
  int m = mx3(c.r, c.g, c.b);
  const double v = x.tbl[m < 0 ? 0 : m > 255 ? 255 : m];
  if (v < 0) return C3{0, 0, 0};
  int lo = c.r < c.g ? c.r : c.g; if (c.b < lo) lo = c.b;
  double r = c.r, g = c.g, b = c.b, top = m;
  if (m <= 0 || m - lo <= 2) { r = x.live[0]; g = x.live[1]; b = x.live[2]; top = mx3(r, g, b); if (top <= 0) r = g = b = top = 255; }
  const double k = v * 255.0 / top;
  return C3{(int)(r * k), (int)(g * k), (int)(b * k)};
}
C3 saw(const Ctx &x, int j, double now) {
  double f = 1.0; const double tau = x.dtau[j];
  if (tau > 0) { const double a = (now - x.dt0[j]) / tau; f = a <= 0 ? 1.0 : a >= 1.0 ? 0.0 : 1.0 - a; }
  C3 c{x.dcol[j * 3], x.dcol[j * 3 + 1], x.dcol[j * 3 + 2]}; const int m = mx3(c.r, c.g, c.b);
  if (m > 0) { const double k = (REF_MIN + (x.dpeak[j] / 255.0 - REF_MIN) * f) * 255.0 / m; c = C3{(int)(c.r * k), (int)(c.g * k), (int)(c.b * k)}; }
  return window(x, c);
}
C3 comet(const Ctx &x, int i, double now) {
  if (!x.has_comet) return x.rest_col;
  const double rate = x.dtau[i]; double age = now - x.dt0[i]; bool wrapped = false;
  if (x.period > 0 && age >= 0) { age -= x.period * floordiv(age, x.period); wrapped = true; if (age > x.period - 1e-6) age = 0; }
  const double j = age * rate, k1 = floor(j), phi = j - k1, k2 = k1 + 1;
  const double a = k1 >= 0 && k1 <= x.tail ? x.fall[(int)k1] * (1.0 - phi) : 0.0, b = k2 >= 0 && k2 <= x.tail ? x.fall[(int)k2] * phi : 0.0;
  double k = a >= b ? k1 : k2, v = a >= b ? a : b;
  if (wrapped) { const double jn = j - x.period * rate; if (jn > -1.0) { const double bn = x.fall[0] * (jn + 1.0); if (bn > v) { k = 0; v = bn; } } }
  if (v <= 0.001) return x.rest_col;
  const double *g = x.grad + (int)k * 3;
  return window(x, C3{(int)(g[0] * v), (int)(g[1] * v), (int)(g[2] * v)});
}
int rnd(double v) { return (int)nearbyint(v); }      // halves to even, like Python's round()
}  // namespace

extern "C" {
int sl_native_version() { return 2; }                // strip_worker.NATIVE_VERSION: raise both when a call below changes
void *sl_strips_new(int slots, int segs, int nctl, const uint8_t *frame, const uint8_t *rest, const uint8_t *outg, const uint8_t *dmode, const uint8_t *dcol,
                    const uint8_t *dpeak, const float *dtau, const double *dt0, const double *ctl) {
  if (segs > scenes::MAX_PIECES) return nullptr;
  Ctx *x = new Ctx(); x->segs = segs; x->nctl = nctl; x->frame = frame; x->rest = rest; x->outg = outg; x->dmode = dmode; x->dcol = dcol; x->dpeak = dpeak; x->dtau = dtau; x->dt0 = dt0; x->ctl = ctl;
  x->slots = new Slot[slots]; x->nslots = slots; return x;
}
void sl_strips_free(void *p) { Ctx *x = (Ctx *)p; if (x) { delete[] x->slots; delete x; } }
void sl_strips_forget(void *p, int slot) { Ctx *x = (Ctx *)p; if (slot >= 0 && slot < x->nslots) { x->slots[slot].n = 0; x->slots[slot].has_snap = false; } }
void sl_strips_bri(void *p, const double *tbl, const double *live, const int *rest) {
  Ctx *x = (Ctx *)p; memcpy(x->tbl, tbl, sizeof x->tbl); memcpy(x->live, live, sizeof x->live); x->rest_col = C3{rest[0], rest[1], rest[2]}; x->has_bri = true;
}
void sl_strips_comet(void *p, int tail, const double *grad, const double *fall, double period) {
  Ctx *x = (Ctx *)p; memcpy(x->grad, grad, sizeof x->grad); memcpy(x->fall, fall, sizeof x->fall);
  x->tail = tail > scenes::MAX_PIECES ? scenes::MAX_PIECES : tail; x->period = period; x->has_comet = true;
}
// The colours strip `slot` shows at `now`, 3 bytes a piece.
void sl_strips_colors(void *p, int slot, int n, double now, double dt, uint8_t *out) {
  Ctx *x = (Ctx *)p; Slot &s = x->slots[slot]; const int base = slot * x->segs; C3 t[scenes::MAX_PIECES];
  if (n > x->segs) n = x->segs;
  for (int i = 0; i < n; i++) {
    const int j = base + i, mode = x->has_bri ? x->dmode[j] : COLOUR;
    t[i] = mode == SAW ? saw(*x, j, now) : mode == REST ? x->rest_col : mode == COMET ? comet(*x, j, now) : C3{x->frame[j * 3], x->frame[j * 3 + 1], x->frame[j * 3 + 2]};
  }
  const double *c = x->ctl + slot * x->nctl; const double slew = c[0], entry_until = c[1], dim_until = c[2], dim_frac = c[3];
  auto put = [&](int i, int r, int g, int b) { out[i * 3] = r; out[i * 3 + 1] = g; out[i * 3 + 2] = b; };
  auto jump = [&](int i) { s.cur[i * 3] = t[i].r; s.cur[i * 3 + 1] = t[i].g; s.cur[i * 3 + 2] = t[i].b; put(i, t[i].r, t[i].g, t[i].b); };
  auto ease = [&](int i, double r, double g, double b, double a) { double *q = s.cur + i * 3; q[0] += (r - q[0]) * a; q[1] += (g - q[1]) * a; q[2] += (b - q[2]) * a; put(i, rnd(q[0]), rnd(q[1]), rnd(q[2])); };
  if (s.n != n) { s.n = n; for (int i = 0; i < n; i++) jump(i); return; }
  if (now < dim_until) {
    if (!s.has_snap || s.snap_until != dim_until) { s.has_snap = true; s.snap_until = dim_until; s.snap_n = n; for (int i = 0; i < n * 3; i++) s.snap[i] = s.cur[i] * dim_frac; }
    double a = dt / DIM_EASE_S * 3.0; if (a > 1.0) a = 1.0;
    for (int i = 0; i < n; i++) { const bool in = i < s.snap_n; ease(i, in ? s.snap[i * 3] : 0, in ? s.snap[i * 3 + 1] : 0, in ? s.snap[i * 3 + 2] : 0, a); }
    return;
  }
  const bool entry = now < entry_until;
  for (int i = 0; i < n; i++) {
    const double sl = entry && !x->outg[base + i] && slew < ENTRY_FADE_S ? ENTRY_FADE_S : slew;
    if (sl <= 0) { jump(i); continue; }
    double a = dt / sl * 3.0; if (a > 1.0) a = 1.0;
    ease(i, t[i].r, t[i].g, t[i].b, a);
  }
}
// Beat Light's flash on every piece that is not a dark background one.
void sl_strips_flash(void *p, int slot, int n, const uint8_t *in, double blend, double cap, double w, double tr, double tg, double tb, uint8_t *out) {
  Ctx *x = (Ctx *)p; const uint8_t *rest = x->rest + slot * x->segs; scenes::BeatTint t; t.w = w; t.r = tr; t.g = tg; t.b = tb;
  for (int i = 0; i < n; i++, in += 3, out += 3) {
    const Rgb c = rest[i] ? Rgb{in[0], in[1], in[2]} : scenes::beat_flash_cap(Rgb{in[0], in[1], in[2]}, cap, blend, t);
    out[0] = c.r; out[1] = c.g; out[2] = c.b;
  }
}
// The main program's brightness window (_bri_apply, strip curve) over n colours. dark[i] = 1 where the piece goes dark; returns how many do.
int sl_window(const uint8_t *in, int n, const double *tbl, const double *live, uint8_t *out, uint8_t *dark) {
  Bri b; memcpy(b.tbl, tbl, sizeof b.tbl); memcpy(b.live, live, sizeof b.live); int k = 0;
  for (int i = 0; i < n; i++, in += 3, out += 3) {
    const C3 c = window(b, C3{in[0], in[1], in[2]}); out[0] = c.r; out[1] = c.g; out[2] = c.b;
    k += dark[i] = b.tbl[mx3(in[0], in[1], in[2])] < 0;
  }
  return k;
}
// The whole message for one strip. Returns its length, 0 when it does not fit.
int sl_strips_packet(const uint8_t *in, int n, char *out, int cap) {
  static_assert(sizeof(Rgb) == 3, "3 bytes a piece"); return scenes::govee_frame(out, cap, (const Rgb *)in, n);
}
}
