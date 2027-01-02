// Auto Scene for the plug: every 16 bars x length, move to a new scene and a new colour, like Stage Lighting's _auto_loop.
// Source: 16_engine_set_scene.py _auto_loop, _auto_pick_scene, _auto_pick_color, set_auto; 21_scene_engine.py AUTO_COLORS,
// AUTO_WINDOW_BEATS (64), AUTO_LENGTHS. Pure C++, no Arduino calls, so it is tested on the Mac.
//
// Differences from Stage Lighting, all because the plug has no beat tracker yet:
//  * Stage Lighting's tempo-confidence tiers (DARK / STANDARD / CRAZY) need an audio tempo lock. Without one it picks at random
//    from every favourited scene ("hand-tapped tempo" branch, 2026-09-13), which is exactly what this does.
//  * Time is kept in seconds at the fixed beat length (64 beats x length), not on a beat index.
//  * "Favourites" is a bit mask (bit scene-1). Dim is never auto-picked, as in Stage Lighting.
// Stands down ("rolls the window forward") while held: Dim / Off picked by hand, Hold-to-strobe, or Auto Dim has the room parked.
#pragma once
#include <stdint.h>

namespace scenes {

struct AutoScene {
  bool was_on = false;
  double next_t = 0.0;
  int last_mult = 0;
  uint8_t sh[3] = {0, 0, 0}; int nsh = 0;     // last three scene picks
  uint8_t ch[3] = {0, 0, 0}; int nch = 0;     // last three colour picks
  uint32_t rng = 0x1234ABCDu;
  bool restart = false;
  void touch() { restart = true; }   // the user did something: start a fresh window (history kept)

  enum { NCOLORS = 11 };
  static const uint8_t *color(int i) {
    static const uint8_t COLORS[NCOLORS][3] = {
      {255, 0, 0}, {255, 70, 0}, {255, 139, 0}, {255, 209, 0}, {0, 255, 40}, {0, 234, 255},
      {0, 58, 255}, {71, 0, 255}, {181, 0, 255}, {255, 0, 220}, {255, 0, 110}};
    return COLORS[i];
  }

  enum { SONG = 3, MOOD = 4 };                // Config::auto_len from here on has no timer. Whole song: the next scene comes when Auto Dim lets go. Mood: see mood.h
  static int mult_of(int len) { return len == 1 ? 2 : (len == 2 ? 4 : len >= SONG ? 0 : 1); }

  uint32_t rnd() { rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5; return rng; }
  double rnd01() { return (rnd() >> 8) / 16777216.0; }

  void pick_color(uint8_t *rgb) {
    int ci = 0;
    for (int tries = 1; ; tries++) {
      ci = (int)(rnd01() * NCOLORS) % NCOLORS;
      bool seen = false; for (int i = 0; i < nch; i++) if (ch[i] == ci) seen = true;
      if (!seen || tries >= 20) break;
    }
    if (nch == 3) { ch[0] = ch[1]; ch[1] = ch[2]; nch = 2; }
    ch[nch++] = (uint8_t)ci;
    for (int k = 0; k < 3; k++) rgb[k] = color(ci)[k];
  }
  // Music woke the room out of Off, Dim or Hollywood: any favourite of the Standard row (Layers, Split, Rainbow, Normie, Mirror, Subdivide,
  // Fireworks), as Stage Lighting does (_exit_pulse_fallback). `mask` = the favourites. `not_this` = the scene before the quiet: a different one, if there is one.
  static const uint32_t STANDARD = 1u << 4 | 1u << 5 | 15u << 11 | 1u << 25;
  static const uint32_t DARK = 1u << 1 | 1u << 16 | 1u << 17 | 1u << 19 | 1u << 20 | 1u << 22 | 1u << 26;      // Ocean, Aurora, Sparkle, Jellyfish, Ghosts, Stars, Chase
  static const uint32_t CRAZY = 1u << 2 | 1u << 3 | 1u << 6 | 1u << 7 | 1u << 15 | 1u << 18 | 1u << 21;      // Checkers, Disco, Heartbeat, Core, Shift, Radar, Ripple
  uint8_t wake(uint32_t mask, int not_this = 0) {
    uint32_t m = mask & STANDARD; if (!m) m = STANDARD;
    if (not_this > 0 && (m & ~(1u << (not_this - 1)))) m &= ~(1u << (not_this - 1));
    int n = 0; for (int s = 1; s <= 32; s++) n += m >> (s - 1) & 1;
    int k = (int)(rnd01() * n) % n;
    for (int s = 1; s <= 32; s++) if ((m >> (s - 1) & 1) && k-- == 0) { touch(); return (uint8_t)s; }
    return 5;
  }

  // Call every tick. t = seconds on any steady clock. Returns true when it picked a new scene: *scene is one of the mask's, rgb the new colour.
  bool update(double t, bool on, bool held, double beat_s, int mult, uint32_t mask, uint8_t *scene, uint8_t *rgb) {
    double window = mult ? 64.0 * mult * beat_s : 1e18;
    if (!on) { was_on = false; return false; }
    if (restart) { restart = false; next_t = t + window; }
    if (!was_on) { was_on = true; next_t = t + window; last_mult = mult; nsh = nch = 0; return false; }   // set_auto(): a full window from now, history cleared
    if (mult != last_mult) { last_mult = mult; next_t = t + window; }                                    // set_auto_length(): restart the window
    if (held) { next_t = t + window; return false; }                                                       // stand down; resume with a full interval
    if (t < next_t) return false;
    *scene = pick(mask);
    pick_color(rgb);
    next_t = t + window;
    return true;
  }
  // A scene from the mask, not one of the last three. Mood asks with one row's favourites (the whole row when none is one).
  static uint32_t row(int band, uint32_t mask) { const uint32_t r = band == 0 ? DARK : band == 2 ? CRAZY : STANDARD; return mask & r ? mask & r : r; }
  uint8_t pick(uint32_t mask) {
    int pool[32], np = 0;
    for (int s = 2; s <= 32; s++) if (mask & (1u << (s - 1))) pool[np++] = s;
    if (np == 0) for (int s = 2; s <= 8; s++) pool[np++] = s;
    int pick = pool[0];
    for (int tries = 1; ; tries++) {
      pick = pool[(int)(rnd01() * np) % np];
      bool seen = false; for (int i = 0; i < nsh; i++) if (sh[i] == pick) seen = true;
      if (!seen || tries >= 20) break;
    }
    if (nsh == 3) { sh[0] = sh[1]; sh[1] = sh[2]; nsh = 2; }
    sh[nsh++] = (uint8_t)pick;
    return (uint8_t)pick;
  }
};

}  // namespace scenes
