// Onboard scenes for the DMX plug: Dim, Ocean and the rest, ported from Stage Lighting.
// Pure C++ (no Arduino calls) so it builds on the Mac and on the ESP32.
// Python source of truth: stage_lighting/parts/17_engine_brightness_crossfade.py (_pulse_loop)
// and parts/12_ocean_and_segments.py + 16_engine_set_scene.py (_ocean_thread).
// Scope of this port: single lights and strips, 1 to 4 rows, steady state (no entry fade,
// no colour-change wash). Colour is passed in already eased.
#pragma once
#include <stdint.h>

namespace scenes {

#ifndef PLUG_MAX_LIGHTS
#define PLUG_MAX_LIGHTS 512
#endif
constexpr int MAX_LIGHTS = PLUG_MAX_LIGHTS;      // places: every light on the map, empty squares included, and every piece of a strip
constexpr int STAGE_CELLS = 48;                 // squares on the map

// ---- Numbers ----
// `real` is what every light's own sums use. On the plug (or with -DPLUG_SINGLE) that is float: its chip does float in hardware and double in software,
// about 12 times slower. Everything else (the Mac tests, Stage Lighting) uses double, so it can match Python to the last bit.
// Clocks and phases that keep adding up stay `double` everywhere: a float clock loses a scene's place in the music within the hour.
// A frame works out its phase in double, wraps it (turns()), and only then hands it to the lights as `real`.
#if defined(ESP_PLATFORM) && !defined(PLUG_DOUBLE) && !defined(PLUG_SINGLE)
#define PLUG_SINGLE                    // -DPLUG_DOUBLE: only to time the difference (env bench_double)
#endif
#ifdef PLUG_SINGLE
typedef float real;
#else
typedef double real;
#endif
constexpr real operator""_r(long double v) { return (real)v; }
constexpr real operator""_r(unsigned long long v) { return (real)v; }

struct Rgb { uint8_t r, g, b; };

// ---- The stage: where every place on the map is ----
// Same rules as Stage Lighting's map (_cell, _rows, _hold_units, _row_bands, _left/_right/_front/_back/_center): 1 row = a line,
// 2 rows = the first half is the back row, 3 or 4 rows = a grid. Rows are named as in its default "audience" layout:
// 3 = stage back, stage front, audience; 4 = background, stage back, stage front, audience. Empty places are not live.
// Build it once when the map changes; the scenes only read it. Scenes called without a stage get one full row.
// A strip is ONE light on the map, but every piece of it is a place of its own here (_build_slots): it lies flat along its row, one step a
// piece, left to right, and pushes its neighbours outward from the middle of the stage (_row_x_layout). So `n` counts places, `cells` lights.
struct Stage {
  int n = 0, cells = 0, rows = 1, cols = 1, nlive = 0, nstrips = 0;
  bool multi = false, two = false;       // a 3-4 row grid; a back/front pair
  // per place
  int16_t x[MAX_LIGHTS]; int8_t y[MAX_LIGHTS];
  uint8_t cell[MAX_LIGHTS];              // the light it belongs to
  bool live[MAX_LIGHTS];
  int16_t live_ix[MAX_LIGHTS];           // the live places, in map order
  real u[MAX_LIGHTS];                    // along its strip: 0 at the end facing the middle of the stage, 1 at the outer end. 0 for a single light
  real ux[MAX_LIGHTS];                   // 0..1 left to right over the live columns: a whole strip has its light's own
  int8_t band[MAX_LIGHTS];               // which row, counting only rows that have a light
  int8_t core[MAX_LIGHTS];               // Core: 0 = the middle, 1.. = how far outside it
  int  nbands = 1, front_band = 0;
  // per light on the map
  int16_t first[STAGE_CELLS]; uint8_t count[STAGE_CELLS];      // its places
  int8_t cx[STAGE_CELLS], cy[STAGE_CELLS]; bool on[STAGE_CELLS], right[STAGE_CELLS], air[STAGE_CELLS], flip[STAGE_CELLS];   // column, row, is there a light, does it run to the right, is it on Wi-Fi, is it plugged in at its outer end
  int  nunits = 0; uint8_t unit[STAGE_CELLS];                  // the lights left to right, back to front in a column (_hold_units)
  // pieces: how many places each light has (nullptr = 1 each). air: which lights are on Wi-Fi: Jellyfish and Ripple run the other way on those.
  void build(int n_cells, int n_rows, const bool *is_live = nullptr, const uint8_t *pieces = nullptr, const bool *on_air = nullptr, const bool *flipped = nullptr);
  int  front_row() const { return rows == 4 ? 2 : 1; }   // of a grid
  void cell_span(int row, int &a, int &b) const;         // lights [a, b) of a row
  void row_span(int row, int &a, int &b) const;          // places [a, b) of a row
  bool strip(int c) const { return count[c] > 1; }
  int  pieces(int i) const { return count[cell[i]]; }
  int  seg(int i) const { return i - first[cell[i]]; }   // left to right, from 0
  bool runs_right(int c) const { return right[c] != flip[c]; }                              // from its plug (_strip_run_dir)
  int  wire(int c, int k) const { return first[c] + (runs_right(c) ? k : count[c] - 1 - k); }   // the place of piece k, counted from the plug
  // Effects are tuned on a strip of 42 pieces; one with fewer, bigger pieces gets narrower ones (_slot_scale)
  double scale(int i) const { const int k = count[cell[i]]; return k > 1 ? k / 42.0 : 1.0; }
  enum Zone { LEFT, RIGHT, FRONT, BACK, CENTER };
  bool has_back() const { return multi || two; }
  void zone(Zone z, bool *in) const;     // live LIGHTS in the zone, with Stage Lighting's fallbacks
};

// ---- Dim (Stage Lighting scene id "dim", was "pulse") ----
// One constant dark level with a boost for red and deep blue. It no longer breathes, so the state is empty and
// dt, beat_s and speed are ignored (kept so callers did not change). All lights get the same colour.
struct DimState {};
Rgb dim_step(DimState &st, double dt, double beat_s, int speed, int r, int g, int b);

// ---- Ocean ----
struct OceanState {
  double wave_t = 0.0, hue_t = 0.0, dark_t = 0.0;
  real   v_ema[MAX_LIGHTS];
  bool   v_init[MAX_LIGHTS];
  OceanState() { for (int i = 0; i < MAX_LIGHTS; i++) { v_ema[i] = 0; v_init[i] = false; } }
};
// One frame for every place on the stage.
// speed 0..3, drift 0..1, beat_s = tap beat seconds. Writes n colours to out.
void ocean_step(OceanState &st, double dt, double beat_s, int speed, double drift,
                int r, int g, int b, const Stage &sg, Rgb *out);

// ---- Checkers (steady state: alternating lights swap every beat; no entry sweep, no colour wash) ----
// Source: 17_engine_brightness_crossfade.py _checkers_loop (1-2 row branch), _faded_complement, 14_engine_strips_field.py
// _saw_frac and _set_slot_env. Even lights hold the colour while odd lights show the faded complement, flashing to 70%
// on each swap and decaying to the 5% floor over the beat; then they trade. Colour is re-read every 2nd beat (so drift lands then).
struct CheckersState { double t = 0.0; long phase = 0; bool init = false; int r = 0, g = 0, b = 0; };
void checkers_step(CheckersState &st, double dt, double beat_s, int speed, int r, int g, int b, const Stage &sg, Rgb *out);

// ---- Disco (steady state, single row of bulbs) ----
// Source: 19_engine_core_siren.py _disco_loop / _disco_hue / _hue_gap, 21_scene_engine.py SPEED_DISCO and
// DISCO_FILL_CHANGES_PER_BEAT, 13_engine_glide_intro.py _density. On each beat-tick (interval = beat / changes-per-beat) a
// shuffled queue gives `per_tick` lights a new random hue near the base colour (spread set by the drift knob, at least
// 90 degrees from that light's last hue); every light then fades from its last change toward the 5% floor.
// The random numbers come from this file's own generator (so tests can replay the exact same stream), not Python's.
struct DiscoState {
  double t = 0.0;
  long last_tick = -1;
  bool filling = true;
  int pos = 0;
  int16_t order[MAX_LIGHTS], loose[MAX_LIGHTS];      // order: a place, or -1 - g for block g of every strip at once
  int n_order = 0, n_loose = 0, n_groups = 0, n_heads = 0;
  real hue[MAX_LIGHTS];
  bool has[MAX_LIGHTS];
  double t0[MAX_LIGHTS];
  bool init = false;
  uint32_t rng = 0x9E3779B9u;
};
void disco_step(DiscoState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out);

// ---- Strobe (what the page's hold-to-strobe button does) ----
// Source: 19_engine_core_siren.py _strobe_loop, SPEED_STROBE. All lights flash the colour on the lit half-period and go black on
// the other; half-period = beat * [2,1,.5,.25][speed] / 2 (never under 30 ms). At drift > 0 each flash steps the hue on
// (a full wheel every 4 s at drift 100%). Starts on a lit half.
struct StrobeState { double t = 0.0; long last_tick = -1; int lit_parity = -1; Rgb cur{0, 0, 0}; };
Rgb strobe_step(StrobeState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b);


// ---- Layers, Core, Heartbeat, Split (single row of bulbs, steady state, no entry reveal / strips / sparkles) ----
// (One row: see each scene. More rows: Layers alternates by row, Core keeps the stage rows as the core, Heartbeat pairs inside each row,
// Split snakes through the rows.)
// Sources: 18_engine_hb_pulse.py _layers_loop, _heartbeat_loop; 19_engine_core_siren.py _core_loop, _hold_hue;
// 17_engine_brightness_crossfade.py _split_loop, _split_corner_track, _hb_envelope. One row means every light is on the front
// row (Layers has one band; Core's middle half of the row is the core).
struct LayersState { double t = 0.0, wave_ph = 0.0; };
void layers_step(LayersState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out);
struct CoreState { double t = 0.0; };
void core_step(CoreState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out);
// Heartbeat: a third of the mirror PAIRS flash on each tick in the complement, then melt back to a breathing floor.
struct HeartbeatState {
  bool init = false; double t = 0.0; long cur_bi = -1; uint32_t rng = 0x68E31DA4u;      // everything is per light: a strip beats as one
  struct Deck { int n_pairs = 0, pos = 0, stage = 0, sizes[3] = {0, 0, 0}; int8_t pa[STAGE_CELLS], pb[STAGE_CELLS], order[STAGE_CELLS]; bool prev[STAGE_CELLS]; } deck[2];      // single lights, strips
  bool in_cluster[STAGE_CELLS], has_hsv[STAGE_CELLS];
  real hue_unit[STAGE_CELLS], uh[STAGE_CELLS], us[STAGE_CELLS], uv[STAGE_CELLS]; double fire_t[STAGE_CELLS];
};
void heartbeat_step(HeartbeatState &st, double dt, double beat_s, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out);
// Split: the colour wipes along the row and back; behind it sits the faded complement, which brightens for 4 beats after the wipe leaves.
// `beat_tap` is the tempo's beat length (the step length is derived from it).
struct SplitState {
  bool init = false; int16_t track[MAX_LIGHTS]; double w_total = 0; double t = 0.0, pos_f = 0.0, prev_cyc = 0.0; uint32_t rng = 0xC2B2AE35u; int rv = 0, gv = 0, bv = 0;
  Rgb prim[MAX_LIGHTS], bulb_sec[MAX_LIGHTS], sec_base[MAX_LIGHTS]; double since[MAX_LIGHTS];
  bool has_prim[MAX_LIGHTS], was_sec[MAX_LIGHTS], has_since[MAX_LIGHTS];
  // sparkles on strips: the opposite colour on the pale side (1), white on the coloured side (2)
  int16_t bag[2][MAX_LIGHTS]; int bag_pos[2] = {1 << 20, 1 << 20}; uint8_t spark[MAX_LIGHTS]; double spark_on[MAX_LIGHTS], spark_off[MAX_LIGHTS]; real spark_hue[MAX_LIGHTS];
};
void split_step(SplitState &st, double dt, double beat_tap, int speed, double drift, int r, int g, int b, const Stage &sg, Rgb *out);

// ---- Output shaping shared by every scene ----
// Stage Lighting's DMX driver sends every colour channel through gamma 2.2 (04_dmx_driver.py: "gamma": 2.2,
// _gamma_lut = round(255 * (v/255) ** gamma)). The plug does the same, so a scene looks the same on both.
uint8_t gamma22(uint8_t v);

// Global colour drift, same walk as Stage Lighting's _drift_loop (21_scene_engine.py): every 0.25 s the hue offset
// moves by DRIFT_HUE_PER_SEC(0.01) * [1,2,3,4][speed] * 0.25 * random(0.8..1.2), capped at half the range, and
// reverses at +-amount. amount 0..1 only sets how FAR it wanders. Speed is the same 0..3 setting as the scenes.
// Plug choice (not in Stage Lighting): at amount 0 the offset eases back to 0 (about 3 s) with no thread.
struct DriftState {
  double offset = 0.0, dir = 1.0, acc = 0.0;
  uint32_t rng = 0x2545F491u;
  bool started = false;
};
double drift_step(DriftState &st, double dt, int speed, double amount);   // returns the hue offset (-1..1)
// Rotate a colour's hue by `offset` (keeps saturation and value, like Stage Lighting's hue_add). White/grey stay put.
Rgb hue_shift(int r, int g, int b, double offset, bool force = false);   // force: always go through HSV (Strobe does)

// ---- Scene fade: Stage Lighting's _crossfade_in ----
// When the scene on stage changes (a button, Auto Scene, Auto Dim parking or waking), the old look is frozen and
// blended into the new scene's live frame through HSV (shortest way round the hue wheel) with a smoothstep ease.
// Into Dim: a flat 2 s (PULSE_ENTRY_FADE_S). Anything else: 2 beats, at least 0.2 s. Off and Strobe are instant cuts.
double fade_seconds(int scene, double beat_s);   // 0 = an instant cut (Strobe, All, Everywhere)
struct SceneFade {
  Rgb last[MAX_LIGHTS];   // what was shown last tick (after any fade)
  Rgb from[MAX_LIGHTS];   // the frozen look the fade starts from
  double t = 0.0, dur = 0.0;
  bool active = false;
  SceneFade() { reset(); }
  void reset();                          // dark stage: the next scene fades in from black, nothing running
  void begin(double dur_s);              // start a fade from whatever was last shown
  void cut(const Rgb *shown, int n);     // hard cut (Strobe): remember `shown`, drop any running fade
  void apply(double dt, Rgb *out, int n);  // blend `out` (the new scene's frame) in place, remember the result
};

// ---- Color ease: Stage Lighting's _live_color_eased ----
// A colour change melts from what was showing to the new colour (smoothstep, straight RGB, rounded down):
// 2 s in Dim and Heartbeat (FADE_COLOR_SCENES / COLOR_FADE_S), 0.35 s everywhere else (COLOR_REAPPLY_FADE_S).
double color_fade_seconds(int scene);
struct ColorEase {
  Rgb shown{0, 0, 0}, from{0, 0, 0}, target{0, 0, 0};
  double t = 0.0;
  bool init = false;
  Rgb step(double dt, Rgb want, double fade_s);   // the eased colour for this frame
  void snap(Rgb want) { shown = from = target = want; t = 0.0; init = true; }   // a new scene covers the change: no ease
};

// ---- All: every light the live colour. Holding All goes to full brightness (_all_rgb) ----
Rgb all_color(int r, int g, int b, bool held);

// ---- Everywhere (everywhereallatonce): one zone flashes on per switch, the rest sit at a dim floor ----
// One row: zones left, right, front (all), center, cycling L R F C R L F C. With a back row: L R F B C R L B F C. Each switch the new zone snaps to a
// full-brightness highlight and eases to the colour it locked at that moment over 0.1 s; the old zone dims to 4% of the colour it held.
int everywhere_zone(const struct EverywhereState &st, const Stage &sg);   // the zone lit now, a Stage::Zone
struct EverywhereState {
  double t = 0.0, switch_t = 0.0;
  long last_tick = 0;
  int seq = 0;
  bool init = false;
  int held[3] = {0, 0, 0}, flash[3] = {0, 0, 0};
  Rgb cell[STAGE_CELLS];
  bool lit[STAGE_CELLS];
};
void everywhere_step(EverywhereState &st, double dt, double beat_s, int speed, int r, int g, int b, const Stage &sg, Rgb *out);

}  // namespace scenes
