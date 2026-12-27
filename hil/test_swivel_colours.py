#!/usr/bin/env python3
"""The two kinds of swivel wear one colour (2026-12-27), and the Color-Wheel ones take up a drifting stage colour
only at a good moment: the end of a move's cycle or while dark. The real HeadMotion and DmxOutput, hand-run clock.

    python3 hil/test_swivel_colours.py
"""
import colorsys
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(HERE, "test_hold_swivels.py"), encoding="utf-8").read()
exec(compile(src[:src.index("def lit_share")], os.path.join(HERE, "test_hold_swivels.py"), "exec"))
SLOTS = dict(OUT.WHEEL_SLOTS)
NOW = [0.0]                             # the beat grid runs on the rigs' hand-run clock too
_tick = HM._tick
HM._tick = lambda self, dmx, now, dt: (NOW.__setitem__(0, now), _tick(self, dmx, now, dt))[1]
ENG._beat_index = lambda period: int(NOW[0] // period)
ENG._beat_frac = lambda period: (NOW[0] % period) / period
SKIP = HM.MIXED_SCENES | HM.WHEEL_OFF | HM.WHITE_LED | {
    "off", "dim", "normie", "checkers", "discoball", "aurora", "siren"} | {k for k, v in HM.HEAD_FULL.items() if v == "full"}
SAME = sorted(set(HM.HEAD_MOVES) - SKIP)
hue = lambda x: tuple(int(255 * v) for v in colorsys.hsv_to_rgb(x % 1.0, 1, 1))


def wire(c):
    """An RGB swivel's four LEDs as a plain colour at full."""
    c = [v + c[3] for v in c[:3]]
    return tuple(int(round(255.0 * v / max(c))) for v in c)


def near(a, b):
    return max(abs(x - y) for x, y in zip(a, b)) <= 14


def drift(scene, secs, period=60.0):
    """`scene` while the stage colour goes round the wheel once every `period` s."""
    r, rows = Rig(), []
    r.play("all", 2)
    for i in range(int(secs / 0.1)):
        ENG.scene_speeds[scene] = 3 if scene == "layers" else 1     # (it stays put half a minute at Normal)
        rows += r.play(scene, 0.1, hue(i * 0.1 / period))
    return r, rows


print("one colour on all of them: " + ", ".join(SAME))
bad, seen = {}, {}
for sc in SAME:
    r, rows = drift(sc, 75)
    pal = lambda v: SPLITS.get(v) or [SLOTS[v]]
    n = off = 0
    for row in rows[60:]:
        w = {row[s][1] for s in r.wh if row[s][0]}
        for s in r.rgb:
            if len(w) == 1 and row[s][0]:
                n += 1
                off += not any(near(wire(row[s][1]), c) for c in pal(next(iter(w))))
    seen[sc] = [row[r.wh[0]][1] for row in rows]
    if not n or off > 0.03 * n:
        bad[sc] = (off, n)
check("the RGB ones show what the wheels show", not bad, bad)
runs = {sc: [i for i, (a, b) in enumerate(zip(v, v[1:])) if a != b and i > 60] for sc, v in seen.items()}
check("the wheels follow the stage colour as it drifts", all(runs.values()), {k: len(v) for k, v in runs.items()})
gap = {sc: min([(b - a) * 0.025 for a, b in zip(v, v[1:])] or [99]) for sc, v in runs.items()}
check("...at most every 8 bars", min(gap.values()) >= 32 * 0.5 - 0.1, gap)
r, rows = drift("ghosts", 60)
split = [i for i in range(61, len(rows)) if rows[i][r.wh[0]][1] != rows[i - 1][r.wh[0]][1]]
check("both wheels turn together", split and all(rows[i][r.wh[1]][1] == rows[i][r.wh[0]][1] for i in split))

print("a colour somebody picks")
r = Rig()
ENG.staged_color = RED
r.play("chase", 10, RED)
ENG.staged_color = BLUE
rows = r.play("chase", 2, BLUE)
check("...is taken at once", {row[s][1] for row in rows[30:] for s in r.wh} == {35}, {row[s][1] for row in rows for s in r.wh})
ENG.staged_color = RED

print("Siren: both kinds flash the same two colours")
r = Rig()
rows = r.play("siren", 8)[80:]
halves = SPLITS[rows[-1][r.wh[0]][1]]
got = {wire(row[s][1]) for row in rows for s in r.rgb if row[s][0]}
check("the RGB ones flip between the wheel's halves", len(got) == 2 and all(any(near(g, h) for h in halves) for g in got), got)

print("the fog machine's lights in the lasers' scenes")
r = Rig(dict(BOTH, fog={"on": True}))
r.out.set_fog_lights([RED, BLUE])
r.out._fog_kick_from = 1e9              # as if it had just fogged
glow = lambda: max(r.out._fog_lights(r.t).values())
for sc in sorted(HM.WHEEL_OFF) + ["aurora", "jellyfish"]:
    r.play("mirror", 2)
    up = glow()
    r.play(sc, 2)
    check("%s: dark, lit in the scene before" % sc, up == 255 and glow() == 0, (up, glow()))
r.out.lasers_on = False
r.play("stars", 2)
check("lasers switched off: they stay on", glow() == 255, glow())
r.play("aurora", 2)
check("...but not in Aurora, which has its rings either way", glow() == 0, glow())

print("many-coloured scenes")
rows = Rig().play("disco", 6, paint=lambda s, t: BLUE if s % 20 else RED)
r = Rig(dict(BOTH, wheel={"count": 0}))
rows = r.play("chase", 4, (200, 90, 10))[60:]
check("no Color-Wheel swivels: the stage's exact colour", all(near(wire(row[s][1]), (255, 115, 13)) for row in rows for s in r.rgb if row[s][0]))
r = Rig()
rows = r.play("ghosts", 6, (255, 255, 255))[80:]
check("a white stage keeps the RGB ones white beside a split", all(near(wire(row[s][1]), (255, 255, 255)) for row in rows for s in r.rgb if row[s][0]))
print("\n%s" % ("FAILED: %d" % len(FAILED) if FAILED else "all ok"))
sys.stdout.flush()
os._exit(1 if FAILED else 0)
