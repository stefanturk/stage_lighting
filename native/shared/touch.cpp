#include "touch.h"
#include <math.h>

namespace scenes {

static const float FADE_S = 0.4f, TAP_FADE_S = 0.5f, ROLL_STEP_S = 0.06f, TAP_HOLD_S = 0.4f;      // HIGHLIGHT_FADE_S, TAP_FADE_S, HL_ROLL_STEP_S, TAP_STRIP_HOLD_S
static uint8_t mix(uint8_t a, uint8_t b, float e) { return (uint8_t)(a + (b - a) * e); }

void TouchLights::roll(int c, bool hand, Rgb col) {
  Roll *r = nullptr; for (Roll &q : roll_) if (q.cell < 0) r = &q;
  if (!r) { r = &roll_[0]; for (Roll &q : roll_) if (!q.hand && q.t > r->t) r = &q; }      // full: the oldest one goes
  r->cell = (int8_t)c; r->hand = hand; r->col = col; r->t = 0; r->rel = hand ? -1e9f : -TAP_HOLD_S;
}

void TouchLights::flash(int c, Rgb from, const Stage &sg) {
  if (c < 0 || c >= sg.cells || mode_[c] == 1) return;   // a finger outranks a comet
  if (sg.strip(c)) { for (const Roll &r : roll_) if (r.cell == c) return; roll(c, false, from); return; }      // the last one runs to the end first
  mode_[c] = 2; t_[c] = 0; dur_[c] = TAP_FADE_S; from_[c] = from;
}

void TouchLights::apply(double dt, uint64_t held, Rgb white, Rgb *lights, const Stage &sg) {
  for (int i = 0; i < sg.cells; i++) {
    const bool h = (held >> i) & 1;
    if (sg.strip(i)) {
      if (h && mode_[i] != 1) { mode_[i] = 1; roll(i, true, white); }
      else if (!h && mode_[i]) { mode_[i] = 0; for (Roll &r : roll_) if (r.cell == i && r.hand) { r.hand = false; r.rel = 0; } }
      continue;
    }
    Rgb *const io = lights + sg.first[i] - i;                // so io[i] is this light
    if (h && mode_[i] != 1) { from_[i] = mode_[i] ? shown_[i] : io[i]; mode_[i] = 1; t_[i] = 0; dur_[i] = FADE_S; }
    else if (!h && mode_[i] == 1) { from_[i] = shown_[i]; mode_[i] = 2; t_[i] = 0; dur_[i] = FADE_S; }
    else if (mode_[i]) t_[i] += (float)dt;
    if (!mode_[i]) continue;
    float e = t_[i] / dur_[i]; if (e > 1) e = 1;
    if (mode_[i] == 2 && e >= 1) { mode_[i] = 0; continue; }
    e = e * e * (3 - 2 * e);
    const Rgb to = mode_[i] == 1 ? white : io[i];
    io[i] = shown_[i] = Rgb{mix(from_[i].r, to.r, e), mix(from_[i].g, to.g, e), mix(from_[i].b, to.b, e)};
  }
  for (Roll &r : roll_) if (r.cell >= 0) {
    if (r.cell >= sg.cells || !sg.strip(r.cell)) { r.cell = -1; continue; }      // the map changed
    const int n = sg.count[r.cell]; r.t += (float)dt; if (!r.hand) r.rel += (float)dt;
    const float front = r.t / ROLL_STEP_S, back = r.rel / ROLL_STEP_S;
    if (!r.hand && back >= n - 1) { r.cell = -1; continue; }
    for (int k = 0; k < n && k <= front; k++) if (r.hand || r.rel < 0 || k > back) lights[sg.wire(r.cell, k)] = r.col;
  }
}

void HoldChase::step(double beats, const Stage &sg, Rgb live, TouchLights &t) {
  if (!on_) return;
  if (strobes_) {                                          // Strobe's Fast rate: lit for a quarter beat, dark for a quarter beat, lit first
    int odd = (int)((long)floor(beats * 4) & 1);
    if (open_ < 0) open_ = odd;
    dark_ = odd != open_;
  }
  long half = (long)floor(beats * 2);
  if (half == half_ || !comets_) return;
  half_ = half;
  int order[STAGE_CELLS], n = 0;
  for (int i = 0; i < sg.cells; i++) if (sg.on[i]) order[n++] = i;
  if (!n) return;
  int k = pos_++ % n, m = live.r > live.g ? live.r : live.g; if (live.b > m) m = live.b;
  Rgb full = m ? Rgb{(uint8_t)(live.r * 255 / m), (uint8_t)(live.g * 255 / m), (uint8_t)(live.b * 255 / m)} : Rgb{255, 255, 255};
  t.flash(order[back_ ? n - 1 - k : k], full, sg);
}

}  // namespace scenes
