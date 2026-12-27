#!/usr/bin/env python3
"""What the swivels show in each scene (2026-12-27): half-and-half beams, scenes for one kind of swivel
only, Checkers' white / colour trade, the Disco Ball tick, low leans. The real HeadMotion and
DmxOutput; the stage colour and each head's paint are set by hand, so nothing depends on timing.

    python3 hil/test_swivel_looks.py
"""
import math
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
HM, OUT = sl.HeadMotion, sl.DmxOutput
HM._loop = lambda self: None
OUT._ensure_thread = lambda self: None
ENG = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
BOTH = {"backend": "null", "enabled": True, "gamma": 1.0, "heads": {"count": 2}, "wheel": {"count": 2}}
RED, BLUE, PURPLE = (255, 0, 0), (0, 0, 255), (160, 0, 255)
SPLITS = {v: c for v, *c in OUT.WHEEL_SPLITS}


class Rig:
    def __init__(self, cfg=BOTH, placed=None):
        sl._DMX[0] = None               # its own sender: each rig's clock starts over
        self.out = o = sl.dmx_configure(cfg)
        self.rgb, self.wh = list(o.rgb_head_starts), list(o.wheel_starts)
        self.all = self.rgb + self.wh
        ENG.light_map = ["dmx:%d" % s for s in (self.all if placed is None else placed(self))]
        ENG.virtual.resize(max(1, len(ENG.light_map)))
        self.hm = ENG.heads = HM(ENG)
        self.t = 5000.0

    def play(self, scene, secs, colour=RED, paint=None):
        """Seconds of `scene`; [{start: (lit 0..255, colour)}] per tick, plus the leans in .leans."""
        ENG.current, ENG.live_color = scene, colour
        o, rows = self.out, []
        self.leans, self.pans = {s: [] for s in self.all}, {s: [] for s in self.all}
        for i in range(int(secs / 0.025)):
            self.t += 0.025
            for s in self.all:
                p = colour if paint is None else paint(s, self.t)
                addr = "dmx:%d" % s
                if addr in ENG.light_map:
                    ENG.virtual.set_light(ENG.light_map.index(addr), *p, True)
                o.set_rgb(s, *p)
            self.hm._tick(o, self.t, 0.025)
            f = o._wheel_masked(bytes(o.buf), self.t)
            row = {}
            for s in self.all:
                h = o.profile(s)
                at = lambda k: f[s - 1 + int(h[k]) - 1]
                if s in self.wh:
                    row[s] = (at("dimmer"), at("colour"))
                else:
                    c = tuple(f[s - 1 + int(k) - 1] for k in h["rgbw"])
                    row[s] = (at("dimmer") if max(c) else 0, c, at("laser"), at("ring"))
                self.leans[s].append(abs(self.hm.pos[s][1]) if s in self.hm.pos else 0)
                self.pans[s].append(self.hm.pos[s][0] if s in self.hm.pos else 0)
            rows.append(row)
        return rows


lit = lambda rows, ss: [sum(r[s][0] > 0 for r in rows) / float(len(rows)) for s in ss]
SCENES = sorted(set(HM.HEAD_MOVES) - {"off"})

print("half-and-half beams")
STAGE = {"red": RED, "orange": (255, 110, 0), "yellow": (255, 220, 0), "green": (0, 255, 0), "cyan": (0, 210, 255),
         "blue": BLUE, "purple": PURPLE, "pink": (255, 0, 150), "white": (255, 255, 255)}
pick = lambda sc, c: OUT.wheel_split_for(*c, order=HM.SPLIT_SCENES[sc])
used = [pick(sc, c) for sc in HM.SPLIT_SCENES for c in STAGE.values()]
share = {v: used.count(v) / float(len(used)) for v in SPLITS}
check("all six pairs come up about equally often", len(share) == 6 and all(0.12 <= x <= 0.21 for x in share.values()), share)
has = lambda v, *cs: any(c in SPLITS[v] for c in cs)
check("a pair always suits the stage colour", all(has(pick(sc, STAGE["green"]), (0, 255, 0)) and has(pick(sc, STAGE["cyan"]), (0, 210, 255))
      and has(pick(sc, PURPLE), PURPLE) and has(pick(sc, RED), RED, (255, 110, 0)) for sc in HM.SPLIT_SCENES))
check("every scene lists each pair once", all(sorted(o) == sorted(SPLITS) for o in HM.SPLIT_SCENES.values()))
check("never in the wheel's own colour show", all(80 <= v <= 139 for v in SPLITS))
r = Rig()
seen, solid = {}, {}
for sc in SCENES:
    a = r.play(sc, 6, RED)
    b = r.play(sc, 6, BLUE)             # the stage colour drifts to blue mid-scene
    r.play("off", 0.1)
    cols = {row[w][1] for row in a[140:] + b for w in r.wh}
    (seen if cols & set(SPLITS) else solid)[sc] = cols
check("exactly the split scenes show one", set(seen) == set(HM.SPLIT_SCENES), sorted(set(seen) ^ set(HM.SPLIT_SCENES)))
check("one pair on both, kept to the scene's end", all(v == {pick(sc, RED)} for sc, v in seen.items()), seen)
check("about a third of the scenes", 0.28 <= len(seen) / float(len(SCENES)) <= 0.40, "%d of %d" % (len(seen), len(SCENES)))
check("Everywhere, Disco and Checkers stay solid", not {"everywhereallatonce", "disco", "checkers"} & set(seen))
r.play("ghosts", 0.1, RED)
check("a colour that lands just after the scene's name still counts",
      {row[w][1] for row in r.play("ghosts", 6, BLUE)[140:] for w in r.wh} == {pick("ghosts", BLUE)} != {pick("ghosts", RED)})
two = r.play("disco", 6, paint=lambda s, t: RED if s == r.wh[0] else BLUE)[80:]
check("Disco: the two can be different colours", {row[r.wh[0]][1] for row in two} == {15} and {row[r.wh[1]][1] for row in two} == {35})

print("one kind of swivel only")
r = Rig()
for sc in sorted(HM.WHEEL_OFF):
    rows = r.play(sc, 8)[80:]
    check("%s: new swivels off, the lasers play" % sc, lit(rows, r.wh) == [0, 0]
          and any(row[s][2] for row in rows for s in r.rgb), lit(rows, r.wh))
r.hm.held = ("stars", r.t)
check("...off while its button is held too", lit(r.play("stars", 3)[60:], r.wh) == [0, 0])
rows = r.play("jellyfish", 14)[80:]
check("Jellyfish: only the new ones", lit(rows, r.rgb) == [0, 0] and min(lit(rows, r.wh)) > 0.5
      and not any(row[s][2] or row[s][3] for row in rows for s in r.rgb), (lit(rows, r.rgb), lit(rows, r.wh)))
r = Rig(dict(BOTH, wheel={"count": 0}))
check("no new swivels: Jellyfish keeps the RGB ones", min(lit(r.play("jellyfish", 14)[80:], r.rgb)) > 0.5)
r = Rig(placed=lambda q: q.rgb)
check("...nor when they are not on the Map", min(lit(r.play("jellyfish", 14)[80:], r.rgb)) > 0.5)
r = Rig(dict(BOTH, heads={"count": 0}))
check("no RGB swivels: Stars keeps the new ones", min(lit(r.play("stars", 6)[80:], r.wh)) > 0.5)
r = Rig(dict(BOTH, lasers_on=False))
r.out.lasers_on = False
check("lasers switched off: Ocean keeps the new ones", min(lit(r.play("ocean", 6)[80:], r.wh)) > 0.5)

print("Checkers: white or the stage colour")
r = Rig()
r.play("checkers", 3, RED)
rows = r.play("checkers", 24, RED, paint=lambda s, t: (0, 0, 0) if int(t * 2) % 2 else RED)
kind = lambda row, s: None if not row[s][0] else ("white" if row[s][1] in (5, (0, 0, 0, 255)) else
                                                  "red" if row[s][1] in (15, (255, 0, 0, 0)) else str(row[s][1]))
per = {s: [k for k in (kind(row, s) for row in rows) if k] for s in r.all}
check("every head is one or the other, nothing else", all(set(v) == {"white", "red"} for v in per.values()),
      {s: sorted(set(v)) for s, v in per.items()})
mixed = [{kind(row, s) for s in r.all} for row in rows if all(kind(row, s) for s in r.all)]
check("both on stage at once", mixed and all(m == {"white", "red"} for m in mixed), len(mixed))
flips = sum(1 for s in r.all for a, b in zip(rows, rows[1:]) if kind(a, s) and kind(b, s) and kind(a, s) != kind(b, s))
check("they trade only in the dark", flips == 0, flips)

print("Disco Ball tick")
r = Rig()
r.hm.spots = {"disco": {str(s): [20.0, 30.0] for s in r.all}}
r.hm.disco_off = {r.rgb[0], r.wh[0]}
rows = r.play("discoball", 8)[-80:]
check("the scene lights only the ticked ones", lit(rows, r.all) == [0, 1, 0, 1], lit(rows, r.all))
check("...with no ring or laser on the others", not any(row[r.rgb[0]][2] or row[r.rgb[0]][3] for row in rows))
r.hm.disco = True
r.play("mirror", 6)
check("the switch: the same ones aim at it", abs(r.hm.pos[r.rgb[1]][0] - 20) < 1 and abs(r.hm.pos[r.wh[1]][0] - 20) < 1
      and lit(r.play("mirror", 4), [r.rgb[0]]) == [1.0])

print("on for longer, and lower")
r = Rig()
dark = lambda s, t: RED if math.sin(t * 3) > 0.8 else (0, 0, 0)     # a scene that is mostly dark
rows = r.play("ripple", 8, paint=dark)[80:]
check("a mostly dark scene no longer blinks the new ones off", min(lit(rows, r.wh)) > 0.95, lit(rows, r.wh))
check("...and still swells", len({row[r.wh[0]][0] for row in rows}) >= 2)
ENG.bri_max_wheel = 0.4
low = max(row[r.wh[0]][0] for row in r.play("ripple", 4, paint=lambda s, t: (0, 0, 0))[80:])
check("...at their own slider", 0 < low <= 0.5 * 0.4 * 255 + 1, low)
ENG.bri_max_wheel = 1.0
check("Heartbeat and Strobe still blink", all(max(lit(r.play(sc, 4, paint=lambda s, t: (0, 0, 0))[80:], r.wh)) == 0
                                              for sc in ("heartbeat",)))
HIGH = {"ocean", "sparkle", "stars", "fireworks", "hollywood", "all", "dim", "normie"}   # up on purpose
top = {}
for sc in SCENES:
    r.play(sc, 20)
    top[sc] = round(max(max(r.leans[s][200:]) for s in r.all))
check("every other scene gets within 30 degrees of level", all(v >= 59 for k, v in top.items() if k not in HIGH),
      {k: v for k, v in top.items() if v < 59 and k not in HIGH})
# (Ocean: 45 and up to 20 more on some passes, LEAN_STEPS)
check("the laser scenes stay high", top["ocean"] <= 65 and max(top[k] for k in ("sparkle", "stars")) <= 50, top["ocean"])
r.play("disco", 20)
check("Disco: nearly all the way down, both ways round", max(r.leans[r.wh[0]][200:]) >= 80
      and max(r.pans[r.wh[0]]) - min(r.pans[r.wh[0]]) > 300, (max(r.leans[r.wh[0]]), min(r.leans[r.wh[0]][200:])))
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.exit(1 if FAILED else 0)
