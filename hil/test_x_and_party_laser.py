#!/usr/bin/env python3
"""A swivel whose beam stays dark in the next scene skips the wake-up X and goes straight to the scene's own move, and
the Laser Background's lasers play in every scene that has the big lasers on (2026-12-31). The real HeadMotion and
DmxOutput on a pretend rig; nothing is sent.

    python3 hil/test_x_and_party_laser.py
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-70s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
HM, OUT, E = sl.HeadMotion, sl.DmxOutput, sl.SceneEngine
HM._loop = lambda self: None
OUT._ensure_thread = lambda self: None
ENG = E(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
NOW = [5000.0]
ENG._beat_frac = lambda s: (NOW[0] / s) % 1.0        # the beat grid on the test's own clock (Heartbeat's turns)


class Rig:
    def __init__(self, rgb=1, wheel=1, lasers=True):
        sl._DMX[0] = None
        self.o = o = sl.dmx_configure({"backend": "null", "enabled": True, "gamma": 1.0, "wheel": {"count": wheel},
                                       "heads": {"count": rgb, "on": rgb > 0, "lasers_on": lasers}, "amki": {"on": True, "count": 1}})
        self.rgb, self.wh = (list(o.rgb_head_starts) if rgb else []), list(o.wheel_starts)
        ENG.light_map = ["dmx:%d" % s for s in self.rgb + self.wh]
        ENG.virtual.resize(max(1, len(ENG.light_map)))
        self.hm, self.t = HM(ENG), 5000.0
        ENG.heads = self.hm

    def play(self, scene, secs):
        """[{head: (pan, lean)}] a tick; .x: the heads that were in the X."""
        ENG.current, ENG.live_color = scene, (255, 0, 0)
        rows, self.x, self.lit = [], set(), set()
        for _ in range(int(secs / 0.025)):
            self.t += 0.025
            NOW[0] = self.t
            for s in self.rgb + self.wh:
                self.o.set_rgb(s, 255, 0, 0)
            self.hm._tick(self.o, self.t, 0.025)
            self.hm._tick_amki(self.o, self.t, 0.025)
            for s in self.rgb + self.wh:
                if self.hm._rollout_pose(s, 1, self.t) is not None:
                    self.x.add(s)
                if self.hm.beam.get(s, 0) > 0.5:
                    self.lit.add(s)
            rows.append(dict(self.hm.pos))
        return rows

    def wake(self, scene, held=False):
        self.play("dim", 3)
        if held:
            self.hm.rollout(scene)
            self.hm._x_want = (scene, self.t)
        else:
            ENG._dim_exit_prev_mono, ENG._dim_exit_mono = -1e9, self.t
        rows = self.play(scene, 5)
        return rows


print("who does the X")
r = Rig()
R, W = r.rgb[0], r.wh[0]
for scene, want in (("rainbow", {R, W}), ("mirror", {R, W}), ("ghosts", {R, W}), ("jellyfish", {R, W}), ("ocean", set()), ("sparkle", set()),
                    ("stars", set()), ("aurora", {W})):
    r.wake(scene)
    check("waking into %s: %s" % (scene, {0: "none", 1: "the color-wheel one", 2: "both"}[len(want)]), r.x == want, r.x)
r.wake("ocean", held=True)
check("holding Ocean: none", r.x == set(), r.x)
r.wake("rainbow", held=True)
check("holding Rainbow: both", r.x == {R, W}, r.x)
r.wake("dim", held=True)
check("holding Dim: none", r.x == set(), r.x)

print("...and then it is the scene's normal move")
for scene in ("ocean", "stars"):
    a, b = Rig(), Rig()
    woke = a.wake(scene)
    b.play("dim", 3)
    plain = b.play(scene, 5)
    far = max(abs(p[s][k] - q[s][k]) for p, q in zip(woke, plain) for s in (R, W) for k in (0, 1))
    check("%s: exactly as without the X" % scene, far < 1e-6, far)

print("rigs where those scenes do light the beams keep it")
r = Rig(rgb=0, wheel=1)
r.wake("ocean")
check("only color-wheel swivels: Ocean lights them, so the X stays", r.x == set(r.wh) and r.lit == set(r.wh), (r.x, r.lit))
r = Rig(lasers=False)
r.wake("ocean")
check("lasers off in Devices: Ocean is light, so the X stays", r.x == {R, W} and r.lit == {R, W}, (r.x, r.lit))

print("the party laser (Laser Background)")
at = OUT.AMKI_CH


def fires(r, scene, secs=14):
    r.play("off", 3)
    top = 0
    for _ in range(int(secs / 0.5)):
        r.play(scene, 0.5)
        top = max([top] + [r.o.buf[r.o.amki_start - 1 + at[k] - 1] for k in HM.AMKI_LASER_ORDER])
    return top > 100


none = Rig(rgb=0, wheel=0)
want = {s for s, look in HM.SCORP_LOOK.items() if look[0]}
got = {s for s in HM.SCORP_LOOK if s != "discoball" and fires(none, s)}
check("no swivels and no big laser: on in all %d big laser scenes, no others" % len(want), got == want, sorted(got ^ want))
none.o.amki_lasers_on = False
check("its Lasers box still switches it off", not fires(none, "rainbow"))
none.o.amki_lasers_on = True
none.play("off", 2)
none.hm.laser_held = True
check("the LASER button fires it, with no swivels too", fires(none, "all"))
none.hm.laser_held = False
ENG._mapping_active = True
check("dark while lights are being placed", not fires(none, "rainbow", 6))
ENG._mapping_active = False
print("FAILED: %s" % FAILED if FAILED else "all ok")
sys.exit(1 if FAILED else 0)
