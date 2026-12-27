#!/usr/bin/env python3
"""Point and stay (2026-12-27): Chase, Layers, Core and Normie animate into a place, hold it still, go dark, go on to
the next. The real HeadMotion and DmxOutput on a hand-run clock.

    python3 hil/test_swivel_stations.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(HERE, "test_hold_swivels.py"), encoding="utf-8").read()
exec(compile(src[:src.index("def lit_share")], os.path.join(HERE, "test_hold_swivels.py"), "exec"))
DT = 0.025


def move(r, s):
    """Degrees a second, tick by tick."""
    return [max(abs(b - a), abs(d - c)) / DT for a, b, c, d in zip(r.pans[s], r.pans[s][1:], r.leans[s], r.leans[s][1:])]


STATIONS = [k for k, v in HM.HEAD_MOVES.items() if v["block"] == "station"]
check("the four scenes", sorted(STATIONS) == ["chase", "core", "layers", "normie"], STATIONS)
ENG.staged_color = RED
for sc in STATIONS:
    ENG.scene_speeds[sc] = 2
    r = Rig()
    r.play("all", 4)
    rows = r.play(sc, 75)
    a = r.rgb[0]
    v = {s: move(r, s) for s in r.all}
    lit = [row[a][0] > 0 for row in rows]
    check("%s: animates in, lit" % sc, all(sum(x * DT for x in v[s][:120]) > 50 for s in r.all) and all(lit[20:120]),
          {s: round(sum(x * DT for x in v[s][:120])) for s in r.all})
    check("%s: then still" % sc, all(max(v[s][125:300]) < 0.5 for s in r.all), {s: round(max(v[s][125:300]), 2) for s in r.all})
    check("%s: never whips a lit beam" % sc, max(x for x, l in zip(v[a][40:], lit[41:]) if l) < 260,
          round(max(x for x, l in zip(v[a][40:], lit[41:]) if l)))
    runs, n = [], 0
    for x in lit[1:]:
        if not x:
            n += 1
        elif n:
            runs.append(n * DT)
            n = 0
    if sc == "normie":
        check("normie: lit in one place all scene", not runs and max(v[a][125:]) < 0.5 and lit[-1])
        continue
    check("%s: goes dark between places, about 2.5 s" % sc, len(runs) >= 2 and all(1.5 < x < 3.2 for x in runs), runs)
    still = [round(r.pans[a][i]) for i in range(len(rows)) if i > 125 and max(v[a][max(0, i - 40):i]) < 0.5 and lit[i]]
    places = sorted(set(still))
    check("%s: several places" % sc, len(places) >= 3, places)
    ons = [i for i in range(130, len(lit)) if lit[i] and not lit[i - 1]]
    again = [sum(x * DT for x in v[a][i + 4:i + 124]) > 40 for i in ons if i + 124 < len(v[a])]
    check("%s: %s" % (sc, "moves in the dark after the first" if sc == "core" else "animates every time"),
          again and all(x == (sc != "core") for x in again), again)
r = Rig()
r.play("all", 3)
r.hm._x_want = ("chase", 0)
import time                                                        # noqa: E402
r.play("off", 0.1)
r.hm._x_want = ("chase", r.t)
r.play("chase", sum(HM.ROLLOUT_STAGES[:3]) - 0.2)
check("the wake-up X plays first, then the animation", r.hm.phase == r.hm._station0)
r.play("chase", 1)
check("...which then runs", r.hm.phase > r.hm._station0)
print("\n%s" % ("FAILED: %d" % len(FAILED) if FAILED else "all ok"))
sys.stdout.flush()
os._exit(1 if FAILED else 0)
