#!/usr/bin/env python3
"""Answers for heads.cpp from Stage Lighting's REAL HeadMotion and DmxOutput, run on a fake clock (see real_scene.py). Writes head_vectors.txt.
case <n> then n x (kind addr placed col row); then one line a tick that is worth checking:
run <seconds> <scene> <speed> <beat_s> <live rgb> <staged rgb> <lasers> <chase> <event> <event arg>   -- plays that long, 25 ticks a second
aims: for every swivel, 7 x (set? pan tilt) for audience, stage, left, right, front, back limit, ball, then hung? no ball? (Pointing's spots; event 4 opens Pointing)
at <tick> <hex of every swivel's channels, then the AMKI laser background's 11>"""
import hashlib, os, sys, tempfile, math
from pathlib import Path
import real_scene as R
sl = R.sl
NAMES = ["off", "dim", "ocean", "checkers", "disco", "layers", "split", "heartbeat", "core", "strobe", "all", "everywhereallatonce", "rainbow", "normie", "mirror", "subdivide",
         "shift", "aurora", "sparkle", "radar", "jellyfish", "ghosts", "ripple", "stars", "siren", "lightsabers", "fireworks", "chase", "stage", "audience", "hollywood", "discoball"]
ZONES = ["left", "right", "front", "back", "center"]
DT, EVERY = 0.04, 7


def seed_of(key):
    h = 2166136261
    for c in key.encode(): h = ((h ^ c) * 16777619) & 0xFFFFFFFF
    return h or 1


class Rnd(R.Rand):
    Random = staticmethod(lambda key: R.Rand(seed_of(key)))     # the moves' own waypoints, drawn the plug's way


def paint_of(scene, i, t, rgb):
    """What a scene might paint: a slow swell for most, hard on and off for some, so every rule about dim and dark beams gets used."""
    if scene in ("jellyfish", "ripple", "sparkle", "subdivide"): lv = max(0.0, math.sin(t * 1.3 + i * 1.1))
    elif scene in ("strobe", "checkers", "heartbeat"): lv = 1.0 if int(t * 2 + i) % 2 else 0.0
    elif scene == "off": lv = 0.0
    elif scene == "dim": lv = 0.12
    else: lv = 0.55 + 0.45 * math.sin(t * 0.7 + i)
    return tuple(int(c * lv) for c in rgb)


def main():
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"; sl.SETTINGS_PATH.write_text("{}")
    sl.HeadMotion._loop = lambda self: None; sl.DmxOutput._ensure_thread = lambda self: None
    sl.time = R.Clock; sl.random = Rnd(1)
    out = ["# made by gen_head_vectors.py: Stage Lighting's own swivel code, run on a fake clock"]
    for f in ("04_dmx_driver.py", "05_head_motion.py", "17_engine_brightness_crossfade.py", "19_engine_core_siren.py", "21_scene_engine.py"):
        out.append("# sha1 %s %s" % (f, hashlib.sha1(open(os.path.join(R.SL, "parts", f), "rb").read()).hexdigest()[:12]))
    # rigs: (laser swivels, wheel swivels, the map: which of them stand where, rows)
    RIGS = [(2, 0, [0, 1], 1), (0, 2, [0, 1], 1), (2, 2, [2, 0, 1, 3], 1), (4, 2, [0, 1, 2, 3, 4, 5], 2), (3, 1, [0, None, 3, 2], 1), (1, 0, [0], 1)]
    # what is set by hand per rig (from the 7th on): one dict a swivel, spot -> (pan, tilt), "hung" -> 1
    SPOT = ["audience", "stage", "limit_l", "limit_r", "limit_f", "limit_b", "disco"]
    AIMS = {6: [dict(limit_l=(40, 0), limit_r=(-120, 0)), dict(limit_l=(10, 0)), dict(limit_r=(-60, 0), limit_f=(0, 50)), dict(limit_f=(0, 40), limit_b=(0, -30), noball=1)],
            7: [dict(limit_f=(0, 35), disco=(80, -40)), dict(limit_b=(0, -45), audience=(-20, 60)), dict(audience=(30, -50), limit_f=(0, 55), stage=(100, 40)), dict(limit_l=(-100, 0), limit_r=(20, 0), limit_f=(0, 60), limit_b=(0, -60))],
            8: [dict(hung=1), dict(hung=1, limit_f=(0, 45), limit_l=(60, 0), limit_r=(-90, 0)), dict(hung=1, stage=(-150, 30)), dict(hung=1, limit_b=(0, 0), limit_f=(0, 0))]}
    RIGS += [(2, 2, [0, 1, 2, 3], 1), (2, 2, [2, 0, 1, 3], 1), (2, 2, [0, 2, 1, 3], 2), (1, 3, [1, 0, 2, 3], 1)]      # the last one: wheel swivels in their 11-channel mode
    LOOKS = [(1, .5, (255, 60, 10)), (0, .43, (20, 60, 255)), (3, .36, (200, 0, 130)), (2, .61, (90, 255, 90)), (3, .5, (255, 255, 255)), (2, .4, (0, 200, 255))]
    ticks = 0
    for ri, (nl, nw, where, rows) in enumerate(RIGS):
        R.Clock.now = 0.0; sl._DMX[0] = None
        o = sl.dmx_configure({"backend": "null", "enabled": True, "gamma": 2.2, "heads": {"count": nl, "on": True}, "wheel": {"count": nw, "fine": ri == 9}, "amki": {"on": True, "count": 1}})
        starts = list(o.rgb_head_starts) + list(o.wheel_starts); assert len(starts) == nl + nw, starts
        e = R.Engine(n=max(1, len(where)), rows=rows, holes=set(), scene="off", speed=1, drift=0, rgb=(0, 0, 0), beat_s=.5, frames=1)
        e.light_map = [None if w is None else "dmx:%d" % starts[w] for w in where]; e._ripple_head = {}
        sl._engine_ref[0] = e; hm = sl.HeadMotion(e); e.heads = hm; hm.disco = False
        aims = AIMS.get(ri, [{}] * len(starts)); hm.spots = {k: {str(s): list(a[k]) for s, a in zip(starts, aims) if k in a} for k in SPOT}; hm.spots = {k: v for k, v in hm.spots.items() if v}
        hm.disco_off = {s for s, a in zip(starts, aims) if a.get("noball")}
        hm.upside_down = {s for s, a in zip(starts, aims) if a.get("hung")}; hm.point_preview = hm.point_edit = None
        row = ["case %d" % len(starts)]
        for i, s in enumerate(starts):
            a = "dmx:%d" % s; on = a in e.light_map; c = e._cell(e.light_map.index(a)) if on else (0, 0)
            row.append("%d %d %d %d %d" % ((2 if o.wheel_fine else 1) if s in o.wheel_starts else 0, s, on, c[0], c[1]))
        out.append(" ".join(row))
        out.append("aims " + " ".join("%s %d %d" % (" ".join("%d %g %g" % ((1,) + tuple(a[k]) if k in a else (0, 0, 0)) for k in SPOT), a.get("hung", 0), a.get("noball", 0)) for a in aims))
        order = [(i * 7 + ri * 5) % len(NAMES) for i in range(len(NAMES))]
        for j, sc in enumerate(order):
            name = NAMES[sc]; sp, beat, rgb = LOOKS[(j + ri) % len(LOOKS)]; staged = LOOKS[(j + ri) % 6][2] if j % 3 else LOOKS[(j + ri + 1) % 6][2]
            lasers, chase = (j + ri) % 2, 1 if j % 5 == 2 else 0
            ev, arg = (1, sc) if j % 4 == 1 else (2, 0) if j % 9 == 3 else (3, j % len(starts)) if j % 6 == 5 else (4, j) if ri >= 6 and j % 7 == 0 else (5, 0) if j % 4 == 2 else (0, 0)
            e.bri_max_head, e.bri_max_wheel = ((1.0, 1.0), (.4, 1.0), (1.0, .3))[ri % 3]
            hm.disco = ev == 5; e._live_color_is_white = bool(sc == 31 and ri % 4 == 3); e.drift_amount = 0.0 if sc == 31 and ri % 4 == 2 else 0.5
            hm.point_preview = SPOT[arg % 7] if ev == 4 else None; hm.point_edit = starts[arg % len(starts)] if ev == 4 and arg % 3 else None
            secs = 14 if name in ("jellyfish", "chase", "radar", "checkers", "core") else 7
            out.append("run %d %d %d %r %d %d %d %d %d %d %d %d %d %d" % (secs, sc, sp, beat, *rgb, *staged, lasers, chase, ev, arg))
            if ev == 1: hm.rollout(name)                            # its button is held
            if ev == 2: e._dim_exit_prev_mono = getattr(e, "_dim_exit_mono", -1e9); e._dim_exit_mono = R.Clock.now        # Auto Dim lets go
            e._ui_highlight = {e.light_map.index("dmx:%d" % starts[arg])} if ev == 3 and "dmx:%d" % starts[arg] in e.light_map else set()
            o.lasers_on = o.amki_lasers_on = bool(lasers); e.current = name; e.scene_speeds = {name: sp}; e.tap = R.Tap(beat); e.staged_color = staged; e._tapchase_active = bool(chase)
            for k in range(int(secs / DT)):
                t = hm.point_seen_t = R.Clock.now; live = tuple(int(c * (0.75 + 0.25 * math.sin(t * .2))) for c in rgb) if j % 2 else rgb
                e.live_color = live; e._everywhere_loc = ZONES[int(t / 1.7) % 5]; paints = []
                for i, s in enumerate(starts):
                    a = "dmx:%d" % s; c = paint_of(name, i, t, live)
                    if a not in e.light_map: c = (0, 0, 0)
                    else: e.virtual.set_light(e.light_map.index(a), *c, max(c) > 0)
                    e._ripple_head[s] = ((t * .31 + i * .2) % 1.0, int(t / 3.1) % 4, (t * .31 + i * .2) % 1.6 < 1.0); o.set_rgb(s, *c)
                o.set_rgb(o.amki_start, *paint_of(name, 9, t, live)); hm._tick(o, t, DT); hm._tick_amki(o, t, DT); f = o._wheel_masked(bytes(o.buf), t)
                if k % EVERY == 0 or k < 2: out.append("at %d %s" % (k, "".join(f[s - 1:s - 1 + o.head_fp(s)].hex() for s in starts) + f[o.amki_start - 1:o.amki_start + 10].hex()))
                ticks += 1; R.Clock.now = t + DT
            if ev == 1: hm.held = None
    r = R.Rand(77); splits = list(sl.HeadMotion.SPLIT_SCENES.items())                 # the colour wheel's own choices, asked directly
    for i in range(3000):
        c = tuple(r.randrange(256) for _ in range(3)); now = r.choice([v for v, _ in o.WHEEL_SLOTS]); name, order = splits[i % len(splits)]
        out.append("pick %d %d %d %d %d %d %d" % (*c, now, o.wheel_colour_dmx(*c, now=now), NAMES.index(name), o.wheel_split_for(*c, order=order)))
    open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "head_vectors.txt"), "w").write("\n".join(out) + "\n")
    print("head_vectors.txt: %d ticks of the real swivel code, %d rigs, %d scenes" % (ticks, len(RIGS), len(NAMES)))
    sys.stdout.flush(); os._exit(0)
main()
