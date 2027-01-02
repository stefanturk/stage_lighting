// The plug's ears: mic samples in, sound level + tempo + beat out. Pure C++, no Arduino, tested on the Mac with real tracks (test_beat.cpp).
//   samples (16 kHz, -1..1) -> average down to 1 kHz -> split at 150 Hz -> how suddenly each half gets louder, 100 times a second
//   -> tempo: autocorrelation of the last 8 s, ported from Stage Lighting's _TempoEstimator (parts/02_audio_dsp.py)
//   -> beat times: a clock at that tempo, pulled gently toward where the hits are.
// The tempo part is a port; the beat clock is simpler than Stage Lighting's _BeatPLL (one mic, no taps, no snare channel).
// No steady beat = locked() is false, and the scenes keep their stored tempo. It never guesses a beat out of silence.
#pragma once
#include <stdint.h>

namespace scenes {

class BeatTracker {
 public:
  static const int RATE = 16000;        // input sample rate
  static const int DECIM = 16;          // -> 1 kHz
  static const int BIN_LEN = 10;            // 1 kHz samples per bin -> 100 bins a second
  static const int ODF_HZ = 100;
  static const int WIN = 800;           // 8 s of history
  static const int MIN_FILL = 400;      // start guessing after 4 s

  void feed(const float* s, int n);     // any block size; the once-a-second tempo sum runs inside this call
  // Someone tapped: beat_s seconds a beat, the last beat `ago` seconds back. Locks at once. Half or double what the ears hear is kept: people tap
  // the beat they want. Ends with silence, a lost beat, or a clearly different tempo (the next song). Same task as feed().
  void seed(double beat_s, double ago);
  bool tapped() const { return tapped_; }
  bool takeBeat() { bool b = beat_; beat_ = false; return b; }   // true once per beat, only while locked
  bool locked() const { return locked_; }
  double bpm() const { return period_ > 0 ? 60.0 * ODF_HZ / period_ : 0; }
  double beatSeconds() const { return period_ / ODF_HZ; }
  double phase() const { return period_ > 0 ? since_ / period_ : 0; }   // 0..1 through the current beat
  double levelDb() const { return db_; }                          // roughly dB SPL, unweighted, for the ICS-43434
  double bassDb() const { return bass_; }                         // the same meter for what is under 150 Hz
  uint8_t level() const;                                          // 0..100 for the meter and Auto Dim
  bool audible() const { return quiet_ == 0; }                   // sound above the quiet line right now (falls within ~0.3 s)
  double sure() const;                                            // 0..1, how far to trust the beat: Beat Light's depth
  double pulse() const { return pulse_; }                          // 0..1, how steady the beat sounds

 private:
  void bin(float lo, float hi);
  double estimate();                    // period in bins, 0 = no usable pulse
  double gridEnergy(double lag, double phase, int from) const;
  double bestPhase(double lag, int from, double* energy) const;
  void adopt(double p);
  void syncPhase(bool hard);

  float acc_ = 0; int accN_ = 0;                       // decimator
  float lp1_ = 0, lp2_ = 0, pkLo_ = 0, pkHi_ = 0; int binN_ = 0;
  float prevLo_ = 0, prevHi_ = 0, avgLo_ = 0, avgHi_ = 0;
  float ring_[WIN] = {0}; int head_ = 0, fill_ = 0;
  float y_[WIN] = {0};                                 // the ring unrolled, mean removed (scratch)
  int yn_ = 0;
  double sumSq_ = 0; int sumN_ = 0; double db_ = 0, bass_ = 0;    // level
  double period_ = 0, since_ = 0, strength_ = 0, pulse_ = 0;
  double want_ = 0; int votes_ = 0, misses_ = 0;
  int sinceEst_ = 0, quiet_ = 0, warm_ = 0;
  bool locked_ = false, beat_ = false, tapped_ = false;
};

// Sound that arrives in network packets (firmware_eval/macmic.py): "PCM1", u16 sequence, u16 lead in ms, 320 samples of 16-bit sound (little
// endian, 16 kHz = 20 ms). Lost packets are filled in, so a Wi-Fi hiccup does not shift the beat.
class PacketEar {
 public:
  static const int SAMPLES = 320, BYTES = 8 + 2 * SAMPLES;
  bool packet(const uint8_t* d, int len);   // false = not one of ours, ignored
  uint16_t leadMs() const { return lead_; }
  uint32_t lost() const { return lost_; }
  BeatTracker tracker;
 private:
  bool have_ = false; uint16_t seq_ = 0, lead_ = 0; uint32_t lost_ = 0;
  float buf_[SAMPLES] = {0};
};

// The scenes' clock, counted in beats. It runs at the stored tempo until the ears lock on, then slides onto the heard beat by running a
// little fast or slow (never backwards, never a jump). A scene that is fed dt = beats passed * its beat length then steps on the beat.
class BeatClock {
 public:
  // heard: is there a live lock; beat_s: the heard (or stored) beat length; phase: 0..1 heard position in the beat right now
  double advance(double dt, bool heard, double beat_s, double phase);   // returns the beats that passed
  double beats() const { return beats_; }
  double error() const { return err_; }     // how far off the heard beat, in beats (-0.5..0.5)
 private:
  double beats_ = 0, err_ = 0;
};

}  // namespace scenes
