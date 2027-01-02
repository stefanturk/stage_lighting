// Auto Scene's scene length "Mood": change scene when the music's vibe changes, not on a timer. Pure C++, no Arduino.
// Vibe is a port of parts/21f_mood_vibe.py (Vibe), checked against it by test_mood.cpp. MoodScene is _mood_tick (16_engine_set_scene.py).
// It compares loudness and bass with THIS song's own last 40 s, so a quiet room and a loud one behave the same.
// Left out: the drop/hit events (nothing uses them), and telling a kick-and-snare feed from a full mix (MoodInputSense): a microphone always
// hears the full mix, and its levels are already held like a meter's.
// Known: it reacts too fast (owner, 2026-12). When Stage Lighting's numbers change, change the same ones here.
#pragma once

namespace scenes {

enum MoodBand { MOOD_DARK = 0, MOOD_STANDARD = 1, MOOD_CRAZY = 2 };

class Vibe {
 public:
  double floor_db = -90, hold_s = 1.0;                  // at or under the floor the room is silent: nothing moves
  // One reading of how loud the sound and its bass are, in dB, dt seconds after the last one. Returns the band.
  MoodBand feed(double loud_db, double bass_db, double dt);
  bool silent() const { return silent_; }
  bool warm() const { return loud_.n * STEP_S >= WARMUP_S; }      // enough of the song heard
  double score() const { return score_; }                // 0 = the bottom of the song's range, 1 = its top
  MoodBand band() const { return band_; }
 private:
  static constexpr double STEP_S = 0.25, WARMUP_S = 8.0;
  static const int N = 160;                              // 40 s of it
  struct Range { float buf[N]; int n = 0, head = 0; double acc = 0, lo = 0, hi = 0; void feed(double db, double dt); double pos(double db) const; } loud_, bass_;
  bool have_ = false, silent_ = true; double l_ = 0, b_ = 0, score_ = 0.5, cand_t_ = 0; MoodBand band_ = MOOD_STANDARD, cand_ = MOOD_STANDARD;
  MoodBand want(double score) const;
};

class MoodScene {
 public:
  static const int MIN_AGE_BEATS = 4;                    // a band must stand this long before the stage follows it
  void stop() { *this = MoodScene(); }                   // another scene length is picked
  // Every tick. parked: Auto Dim has the room, or a scene was pinned by hand: it sleeps, and takes up whatever band it finds afterwards without a
  // change of its own. beat: the whole beat we are in. Returns the band to pick a scene from, or -1.
  int tick(double dt, bool parked, long beat, double beat_s, double loud_db, double bass_db, double floor_db);
  const Vibe &vibe() const { return v_; }
 private:
  Vibe v_; bool resync_ = true; int applied_ = -1, seen_ = -1; long since_ = 0, last_bar_ = -1;
};

}  // namespace scenes
