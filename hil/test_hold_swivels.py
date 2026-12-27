#!/usr/bin/env python3
"""Hold scenes' swivels (2026-12-27): quick at every speed, lit from the start, faster with the speed
knob; All leans 45 over the crowd. The real HeadMotion and DmxOutput on a hand-run clock.

    python3 hil/test_hold_swivels.py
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


def lit_share(rows, s):
    return sum(1 for r in rows if r[s][0] > 0) / float(len(rows))


def travel(p):
    return sum(abs(b - a) for a, b in zip(p, p[1:]))


for scene in ("lightsabers", "siren", "everywhereallatonce", "strobe"):
    per = []
    for sp in range(4):
        ENG.scene_speeds[scene] = sp
        r = Rig()
        r.play("all", 3)
        rows = r.play(scene, 2.0)
        if sp == 0:
            moved = {s: travel(r.pans[s]) for s in r.all}
            check("%s, Slow: every swivel sweeps in the first 2 s" % scene, min(moved.values()) > 60,
                  {s: round(v) for s, v in moved.items()})
            if scene != "strobe":           # it flashes
                # The Color-Wheel swivels stay dark while their wheel turns: 1.4 s at worst (Siren's two-colour beam)
                share = {s: lit_share(rows, s) for s in r.all}
                check("%s: lit from the start" % scene,
                      min(share[s] for s in r.rgb) > 0.95 and min(share[s] for s in r.wh) > 0.25,
                      {s: round(v, 2) for s, v in share.items()})
        rows = r.play(scene, 9)
        if scene != "strobe":
            check("%s, speed %d: never dark again" % (scene, sp), min(lit_share(rows, s) for s in r.all) > 0.99)
        per.append(r.hm._cycle_s)
    check("%s: each speed is quicker than the last" % scene, all(a > b * 1.1 for a, b in zip(per, per[1:])),
          [round(p, 1) for p in per])

r = Rig()
r.play("lightsabers", 6)
a, b = r.rgb[:2]
mid = [round(x + y, 1) for x, y in zip(r.pans[a][80:], r.pans[b][80:])]
check("lightsabers: left and right go opposite ways", max(mid) - min(mid) < 1.0, (min(mid), max(mid)))

r = Rig()
r.play("all", 8)
check("All: 45 from straight up, still", all(abs(r.leans[s][-1] - 45) < 0.5 and travel(r.pans[s][-40:]) < 0.1
                                             for s in r.all), {s: r.leans[s][-1] for s in r.all})
HALF = [HM.HEAD_MOVES[s]["swing_s"] for s in ("lightsabers", "siren")]
check("Lightsabers and Siren: half the speed of the other two, at every setting",
      all(h == tuple(2 * x for x in HM.HEAD_MOVES["everywhereallatonce"]["swing_s"]) for h in HALF), HALF)

print("each swivel's own forward")
r = Rig()
q = [str(s) for s in sorted(r.all)]
r.hm.spots = {"audience": {q[0]: [-11.4, 88.5]}, "limit_l": {q[0]: [92, 60], q[1]: [104, 60], q[2]: [40, 60]},
              "limit_r": {q[0]: [-80, 60], q[1]: [-142, 60]}}
want = {q[0]: -11.4, q[1]: -19.0, q[2]: -45.0, q[3]: -45.0}
r.play("all", 8)
check("All faces the Audience spot, else the middle of Left and Right, else the usual angle",
      all(abs(r.pans[int(s)][-1] - w) < 0.2 for s, w in want.items()), {s: r.pans[int(s)][-1] for s in want})
r.play("off", 3)
r.hm.glide_t0, r.hm._rollout = r.t, None
x0 = r.t
r.hm._rollout = ("mirror", x0, dict(r.hm.pos))
r.hm.scene = "mirror"
sides = r.hm._sides(r.out)
pose = {s: r.hm._rollout_pose(int(s), sides[int(s)], x0 + HM.ROLLOUT_STAGES[0] + 0.1)[0] for s in want}
check("the wake-up X is made around it too",
      all(abs(pose[s][0] - (want[s] + HM.ROLLOUT_X[0] * sides[int(s)])) < 0.2 for s in want), pose)
r.hm._rollout, r.hm.scene = None, "off"
r.hm.spots = {"audience": {q[0]: [-11.4, 88.5]}}       # (limits would trim one side)
r.play("mirror", 20)
mid = {s: (max(r.pans[int(s)]) + min(r.pans[int(s)])) / 2 for s in want}
check("...and so are the scenes", all(abs(mid[s] - want[s]) < 6 for s in (q[0], q[3])), mid)

print("Hollywood's speed knob sets how low")
low, cyc = [], []
for sp in range(4):
    ENG.scene_speeds["hollywood"] = sp
    r = Rig()
    r.play("hollywood", 90)
    low.append(max(max(r.leans[s][200:]) for s in r.all))
    cyc.append(round(r.hm._cycle_s, 1))
check("lower at each speed, never past 45 or so", all(x < y for x, y in zip(low, low[1:])) and low[0] <= 33 and 38 <= low[3] <= 48,
      [round(x) for x in low])
hist = [HM._pace(r.hm, "hollywood")]
for sp in range(4):
    ENG.scene_speeds["hollywood"] = sp
    hist.append(HM._pace(r.hm, "hollywood"))
check("...at one speed", len(set(hist)) == 1, hist)
ENG.scene_speeds["hollywood"] = 0
r.play("hollywood", 20)
ENG.scene_speeds["hollywood"] = 3
r.play("hollywood", 3)
step = max(abs(y - x) for s in r.all for x, y in zip(r.leans[s], r.leans[s][1:]))
check("...and turning it mid-scene doesn't jump", step < 1.5, round(step, 2))

print("\n%s" % ("FAILED: %d" % len(FAILED) if FAILED else "all ok"))
sys.stdout.flush()
os._exit(1 if FAILED else 0)
