#include "touch.h"
#include <stdio.h>
#include <stdlib.h>
using namespace scenes;
static int fails = 0, checks = 0;
static void chk(bool ok, const char* w) { checks++; if (!ok) { fails++; printf("  FAIL %s\n", w); } }
int main() {
  Stage sg; bool live[16]; for (int i = 0; i < 16; i++) live[i] = i != 5; sg.build(16, 1, live);
  const Rgb W{255, 196, 137}, S{10, 20, 200}; Rgb b[16]; TouchLights t;
  int jump = 0; Rgb was = S;
  for (int k = 0; k < 60; k++) {                            // hold light 3 for 1 s, let go, 0.5 s
    for (int i = 0; i < 16; i++) b[i] = S;
    t.apply(0.025, k < 40 ? 1u << 3 : 0, W, b, sg);
    int d = abs(b[3].r - was.r); if (d > jump) jump = d; was = b[3];
    if (k == 30) chk(b[3].r == 255 && b[3].g == 196 && b[3].b == 137, "a held light is warm white");
    chk(b[2].r == 10 && b[4].b == 200, "its neighbours keep the scene");
  }
  chk(b[3].r == 10 && b[3].b == 200 && !t.busy(), "and goes back when let go"); chk(jump < 40, "in and out are smooth");
  for (int k = 0; k < 8; k++) { b[0] = S; t.apply(0.025, k % 2, W, b, sg); chk(b[0].r < 60, "quick taps never jump"); }
  t.reset();
  HoldChase c; c.start(2, false); int hits = 0, last = -1, order = 1, empty = 0;
  for (int k = 0; k < 400; k++) {                           // 10 s at 120: 40 half beats
    for (int i = 0; i < 16; i++) b[i] = Rgb{0, 0, 0};
    c.step(k * 0.05, sg, Rgb{0, 0, 128}, t); t.apply(0.025, 0, W, b, sg);
    if (b[5].b) empty++;
    for (int i = 0; i < 16; i++) if (b[i].b > 250 && i != last) { hits++; if (last >= 0 && i != (last == 4 ? 6 : (last + 1) % 16)) order = 0; last = i; }
    chk(!c.dark(), "a comet never blacks out");
  }
  chk(hits == 40, "one light per half beat, at full colour"); chk(order, "in order, round and round"); chk(!empty, "an empty place is skipped");
  c.stop(); c.start(11, false); t.reset(); int dark = 0; bool first = true;
  for (int k = 0; k < 80; k++) { c.step(7.3 + k * 0.05, sg, S, t); if (k == 0) first = c.dark(); dark += c.dark(); }
  chk(!first && dark > 32 && dark < 48 && !t.busy(), "Everywhere strobes, opens lit, no comet");
  c.stop(); chk(!c.dark() && !c.on(), "stop ends it lit");
  { // a strip: the white runs out from the plug, and off the end when let go
    const uint8_t pc[3] = {1, 20, 1}; const bool fl[3] = {false, false, false}, fr[3] = {false, true, false}; bool on[3] = {true, true, true};
    for (int way = 0; way < 2; way++) {
      Stage a; a.build(3, 1, on, pc, nullptr, way ? fr : fl); Rgb c[22]; TouchLights q; const int plug = a.wire(1, 0), end = a.wire(1, 19); chk(plug == (way ? 20 : 1) && end == (way ? 1 : 20), "the plug end");
      int most = 0; bool only = true, tail = false;
      for (int k = 0; k < 160; k++) {
        for (Rgb& x : c) x = S; q.apply(0.025, k < 20 ? 2 : 0, W, c, a); int lit = 0; for (int i = 1; i < 21; i++) lit += c[i].r == 255; if (lit > most) most = lit;
        only &= c[0].r == 10 && c[21].r == 10; if (k == 2) chk(c[plug].r == 255 && c[end].r == 10, "it starts at the plug"); if (k > 30 && c[end].r == 255 && c[plug].r == 10) tail = true;
      }
      chk(most > 5 && most < 12 && only && tail && !q.busy(), "a lit stretch runs off the end, the neighbours keep the scene");
      HoldChase h; h.start(2, false); int fires = 0; for (int k = 0; k < 200; k++) { for (Rgb& x : c) x = Rgb{0, 0, 0}; h.step(k * 0.05, a, Rgb{0, 0, 128}, q); q.apply(0.025, 0, W, c, a); fires += c[end].b == 255; }
      chk(fires > 10, "the comet runs along it too");
    }
  }
  printf("touch: %d checks, %d failed\n", checks, fails); return fails != 0;
}
