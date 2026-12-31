// Govee bulbs and strips over Wi-Fi (their "LAN Control"). When a colour goes on the air is Stage Lighting's rule (GoveeDriver._send_ip), checked
// against the real one by test_govee.cpp. Only bulbs that were picked by hand get colours, and only after they answered once since power-up.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "scenes.h"

namespace scenes {

#ifndef PLUG_MAX_PIECES
#define PLUG_MAX_PIECES 120
#endif
constexpr int MAX_BULBS = 28, MAX_STRIPS = 16, MAX_PIECES = PLUG_MAX_PIECES, GOVEE_PORT = 4003, GOVEE_SCAN_PORT = 4001, GOVEE_REPLY_PORT = 4002;
extern const char *const GOVEE_SCAN;                 // the question every Govee light answers
int govee_packet(char *out, size_t cap, Rgb c);      // one colour, as text. Returns its length

class GoveeBulb {
 public:
  // Should a packet go out now? `c` = what the scene wants, `wire` = what to send. A dark bulb gets 1, 1, 1: a true 0 lets its radio nap.
  bool due(Rgb c, double now, Rgb &wire);
  void sent(Rgb wire, double now) { last_ = wire; t_ = now; has_ = true; }
  // True when it is back after missing two questions in a row: it may have lost its power, and a strip then has to be woken again.
  bool answered(double now) { const bool back = heard_ && missed_ >= 2; heard_ = true; heard_t_ = now; quiet_ = false; missed_ = 0; return back; }
  // Ask it "still there?" now? Every 2 s until it first answers, then every 20 s. Three unanswered = quiet: a colour every 5 s only.
  // A strip is asked every 2 s all the time (Stage Lighting: 1.5), because a strip that was unplugged for a moment stays dark until it is woken.
  bool probe(double now, bool strip = false);
  bool ok() const { return heard_ && !quiet_; }
  bool heard() const { return heard_; }
  bool quiet() const { return quiet_; }
  void set_quiet(bool q) { quiet_ = q; }             // (for the test)
 private:
  Rgb last_{0, 0, 0}; double t_ = 0, heard_t_ = 0, probe_t_ = -1e9; int missed_ = 0; bool has_ = false, heard_ = false, quiet_ = false;
};

// A strip streams: every packet holds the color of every piece (Stage Lighting's StripDriver.frame: the unofficial "razer" mode). It is woken once
// (full brightness, streaming on, a tenth of a second between) and never again while it runs: a second wake makes some strips blink.
int govee_pieces(const char *sku);                   // how many pieces a model has: 1 = a bulb, 0 = not in Stage Lighting's list
int govee_frame(char *out, size_t cap, const Rgb *c, int n);
void govee_blend(const Rgb *parts, int np, Rgb *out, int n);      // the strip's parts on the map, spread over its pieces
extern const char *const GOVEE_BRIGHT, *const GOVEE_STREAM_ON, *const GOVEE_STREAM_OFF;
class GoveeStrip {
 public:
  enum Send { NONE, BRIGHT, ON, FRAME };
  Send due(const Rgb *c, int n, double now) const;
  void sent(Send s, const Rgb *c, int n, double now);
  void rearm() { arm_ = 0; n_ = 0; }
  static constexpr double MIN_S = 0.05;              // 20 a second at most. Stage Lighting sends up to 40, but this radio also carries the page
 private:
  static uint32_t mark(const Rgb *c, int n);         // a fingerprint of a frame, to see that nothing changed: a copy each would take 10 KB
  uint32_t last_ = 0; int n_ = 0, arm_ = 0; double t_ = 0, arm_t_ = 0, start_ = 0;
};

}  // namespace scenes
