#!/usr/bin/env python3
"""Swivel Color-Wheel (MINGJIE 60W, 9-channel mode) on the DmxOutput.

The wheel swivel rides the head machinery (pan/tilt/mirroring) but has its own channel table:
1 pan 2 tilt 3 colour 4 pattern 5 strobe 6 dimmer 7 speed 8 auto 9 RESET. Brightness is the
dimmer; the reset channel must never leave 0 (250-255 held 5 s resets the head).

    python3 hil/test_dmx_wheel.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def ch(d, start, n):
    return d.buf[start - 1 + n - 1]


D = sl.DmxOutput
print("placement")
d = D({"backend": "null", "count": 0, "enabled": True, "heads": {"count": 2},
       "wheel": {"count": 2}})
check("wheel starts A340, A350", d.wheel_starts == [340, 350], d.wheel_starts)
check("RGB swivels unchanged at A260, A280", d.rgb_head_starts == [260, 280], d.rgb_head_starts)
check("wheel heads are heads (pan/tilt/mirroring code sees them)",
      d.head_starts == [260, 280, 340, 350] and d.is_head(340) and d.is_wheel(340))
check("Map offers swivels then wheel swivels",
      d.addresses() == ["dmx:260", "dmx:280", "dmx:340", "dmx:350"], d.addresses())
check("count 0 = none", D({"backend": "null"}).wheel_starts == [])
check("capped at 4", len(D({"backend": "null", "wheel": {"count": 99}}).wheel_starts) == 4)

print("channels")
s = 340
check("parked at home, dark: pan/tilt home, dimmer 0",
      ch(d, s, 1) != 0 and ch(d, s, 2) == 128 and ch(d, s, 6) == 0, (ch(d, s, 1), ch(d, s, 2), ch(d, s, 6)))
check("pattern/strobe/auto/RESET held 0", all(ch(d, s, n) == 0 for n in (4, 5, 8, 9)))
check("RGB swivel's dimmer still full (colour carries level)", ch(d, 260, 4) == 255)
d.set_head(s, pan=10, tilt=200)
check("set_head writes ch1/ch2", ch(d, s, 1) == 10 and ch(d, s, 2) == 200)
d.set_head(s, ring=True, laser=1.0)
check("no ring/laser on a wheel head (nothing else changed)",
      all(ch(d, s, n) == 0 for n in (4, 5, 8, 9)) and ch(d, s, 3) == 5)
d.set_rgb(s, 255, 255, 255)
full = ch(d, s, 6)
d.set_rgb(s, 100, 0, 0)
part = ch(d, s, 6)
check("brightness is the dimmer: full > part > 0", full == 255 and 0 < part < full, (full, part))
d.set_rgb(s, 0, 0, 0)
check("black = dimmer 0", ch(d, s, 6) == 0)
check("colour channel stays in 0..139 (never the auto-change range)", ch(d, s, 3) <= 139)
check("RESET still 0 after painting", ch(d, s, 9) == 0 and ch(d, s, 8) == 0)
check("a wheel swivel's paint left the RGB swivels alone", ch(d, 260, 4) == 255
      and all(ch(d, 260, n) == 0 for n in (6, 7, 8, 9)))

print("the real wheel")
pick = D.wheel_colour_dmx
check("the palette lands on its slots", [pick(*c) for c in (
    (255, 0, 0), (255, 70, 0), (255, 130, 0), (255, 210, 0), (0, 255, 0), (0, 230, 255), (0, 60, 255),
    (170, 0, 255), (255, 0, 220), (255, 255, 255))] == [15, 55, 55, 25, 45, 75, 35, 65, 65, 5],
    [pick(*c) for c in ((255, 70, 0), (255, 130, 0), (255, 210, 0), (0, 60, 255), (255, 0, 220))])
check("a dim red is still red, a pale blue is white", pick(40, 0, 0) == 15 and pick(200, 200, 255) == 5)
edge = (128, 255, 0)
check("a colour between two slots stays on the one it is on",
      pick(170, 255, 0, 25) == 25 and pick(150, 255, 0, 45) == 45, (pick(*edge, 25), pick(*edge, 45)))
d.set_rgb(s, 0, 0, 255)
check("the map dot shows the colour", d.head_look(s)[0] == "#0000ff", d.head_look(s))
f = lambda slot: bytes(d.buf[:s - 1 + 2]) + bytes([slot]) + bytes(d.buf[s + 2:])
lit = lambda slot, t: d._wheel_masked(f(slot), t)[s - 1 + 5]
d._wheel_at.clear(); d._wheel_dark.clear()
seen = [lit(35, 0), lit(35, .1), lit(75, 1.0), lit(75, 1.55), lit(75, 1.65), lit(65, 2.1), lit(65, 2.35), lit(65, 2.45)]
check("dark while the wheel turns, longer for a longer turn", [x > 0 for x in seen] ==
      [True, True, False, False, True, False, False, True], seen)
d._wheel_at.clear(); d._wheel_dark.clear()
fast = [d._wheel_masked(f((15, 75)[int(t / .25) % 2]), t) for t in (k * .025 for k in range(400))]
on = sum(1 for x in fast if x[s - 1 + 5]) / 400.0
check("a scene faster than the wheel still shows light", on > 0.25, on)
check("...and only turns in the dark", all(a[s + 1] == b[s + 1] or not b[s - 1 + 5] for a, b in zip(fast, fast[1:])))
d._wheel_at.clear(); d._wheel_dark.clear()

d.wheel_whip = True
w = [d._wheel_masked(f(35), 10 + t) for t in (0, .5, .75, 1.35, 1.45)]
check("the whip goes end to end every 0.7 s", [x[s + 1] for x in w] == [75, 75, 5, 5, 75], [x[s + 1] for x in w])
check("...and stays lit", all(x[s - 1 + 5] for x in w))
d.wheel_whip = False
check("letting go: dark, then back on the scene's colour",
      [lit(35, 11.5) > 0, lit(35, 12.5) > 0] == [False, True] and d._wheel_masked(f(35), 13)[s + 1] == 35)

r = d.override_heads({340: 7, 348: 255, 347: 9, 10: 5})
o = d._overridden(bytes(d.buf), sl.time.monotonic())
check("override: pan held, RESET / own shows / other lights refused", (o[339], o[347], o[346]) == (7, 0, 0)
      and r["refused"] == [10, 347, 348], r)
late = d._overridden(bytes(d.buf), sl.time.monotonic() + 301)
check("override lets go by itself, and on {}", late == bytes(d.buf) and not d._over and not d.override_heads({})["held"])

print("slots")
old = D.WHEEL_SLOTS
D.WHEEL_SLOTS = [(0, (255, 255, 255)), (20, (255, 0, 0)), (40, (0, 0, 255))]
check("nearest slot: red -> 20, blue -> 40, white -> 0",
      [D.wheel_colour_dmx(*c) for c in ((250, 10, 10), (10, 10, 250), (255, 255, 250))] == [20, 40, 0])
d.set_rgb(s, 255, 0, 0)
check("set_rgb sends the slot", ch(d, s, 3) == 20, ch(d, s, 3))
D.WHEEL_SLOTS = [(0, (255, 255, 255)), (200, (255, 0, 0))]
check("a slot in the auto-change range is clamped", D.wheel_colour_dmx(255, 0, 0) == 139)
D.WHEEL_SLOTS = old

print("strobe mask, off, reconfigure")
d.set_rgb(s, 255, 255, 255)
d.set_rgb(350, 255, 255, 255)
m = d._strobe_masked(bytes(d.buf))
check("strobe_dark zeroes the wheel dimmers", m[s - 1 + 5] == 0 and m[349 + 5] == 0)
check("...and keeps pan/tilt", m[s - 1] == d.buf[s - 1] and m[s] == d.buf[s])
d2 = D({"backend": "null", "enabled": True, "wheel": {"count": 1, "on": False}})
d2.set_rgb(340, 255, 255, 255)
check("switched off: stays dark", ch(d2, 340, 6) == 0)
check("switched off: not offered on Map", d2.addresses() == [])
check("any_heads_on follows the wheel row",
      d.any_heads_on and not D({"backend": "null", "heads": {"count": 1, "on": False}}).any_heads_on)
d3 = D({"backend": "null", "enabled": True, "wheel": {"count": 1}})
d3.set_rgb(340, 255, 255, 255)
sl._DMX[0] = d3
d4 = sl.dmx_configure({"backend": "null", "enabled": True, "wheel": {"count": 1}, "heads": {"count": 0}})
check("reconfigure keeps the wheel's picture", ch(d4, 340, 6) == 255)
d5 = sl.dmx_configure({"backend": "null", "enabled": True, "wheel": {"count": 0}})
check("removed wheel swivel goes dark (not left lit)", ch(d5, 340, 6) == 0)
check("is_par is not fooled by a wheel address", not d.is_par(340))

print("head_look reads the dimmer")
d.set_rgb(s, 255, 255, 255)
check("head_look white at full", d.head_look(s)[0] == "#ffffff", d.head_look(s))

print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.exit(1 if FAILED else 0)
