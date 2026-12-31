#!/usr/bin/env python3
"""Answers for scorp.cpp from Stage Lighting's REAL HeadMotion._tick_scorp and DmxOutput, run on a fake clock. Writes scorp_vectors.txt.
case <n> <rows> <places> then n x (addr place hi lo straight), place -1 = not on the map
run <seconds> <scene> <speed> <beat_s> <rgb> <lasers> <glide> <linear> <opening> <touched laser> <pointed laser> <limit>
at <tick> <hex of every laser's 10 channels>"""
import hashlib, os, sys, tempfile, math
from pathlib import Path
import real_scene as R
sl = R.sl
NAMES = ['off', 'dim', 'ocean', 'checkers', 'disco', 'layers', 'split', 'heartbeat', 'core', 'strobe', 'all', 'everywhereallatonce', 'rainbow', 'normie', 'mirror', 'subdivide', 'shift', 'aurora', 'sparkle', 'radar', 'jellyfish', 'ghosts', 'ripple', 'stars', 'siren', 'lightsabers', 'fireworks', 'chase', 'stage', 'audience', 'hollywood', 'discoball']
def seed_of(key):
    h = 2166136261
    for c in key.encode(): h = ((h ^ c) * 16777619) & 0xFFFFFFFF
    return h or 1
class Rnd(R.Rand):
    Random = staticmethod(lambda key: R.Rand(seed_of(key)))
DT, EVERY = 0.05, 5
def look(i, t, rgb, j):
    """Made-up lights: half the runs two colours side by side, some of them dark now and then."""
    r, g, b = rgb if (j % 4 != 1 or i % 2) else (rgb[2], rgb[0], rgb[1])
    if j % 4 == 2: r, g, b = [(255, 0, 0), (255, 220, 0), (0, 255, 0), (0, 230, 255), (0, 0, 255), (255, 0, 200)][(i + int(t / 3)) % 6]
    lv = 0.0 if j % 5 == 3 and int(t / 2 + i / 3) % 2 else 0.5 + 0.5 * math.sin(t * .8 + i)
    return int(r * lv), int(g * lv), int(b * lv)
def main():
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"; sl.SETTINGS_PATH.write_text("{}")
    sl.HeadMotion._loop = lambda self: None; sl.DmxOutput._ensure_thread = lambda self: None; sl.time = R.Clock; sl.random = Rnd(1)
    out = ["# made by gen_scorp_vectors.py: Stage Lighting's own Scorpion code, run on a fake clock"]
    for f in ("04_dmx_driver.py", "05_head_motion.py"): out.append("# sha1 %s %s" % (f, hashlib.sha1(open(os.path.join(R.SL, "parts", f), "rb").read()).hexdigest()[:12]))
    # (rows, places on the map, where each laser stands, its limits)
    RIGS = [(1, 8, [0, 7], [(100, 0, 0)] * 2), (1, 7, [3], [(60, -20, 10)]), (2, 12, [0, 5, 8, None], [(100, -100, 0), (80, 10, 40), (30, 5, 0), (100, 0, 0)]), (3, 15, [2, 10, 14], [(100, -100, 0)] * 3), (1, 5, [0, 1, 2, 4], [(50, 50, 50), (100, 0, 90), (100, 20, 20), (90, 0, 0)])]
    LOOKS = [(1, .5, (255, 60, 10)), (0, .43, (20, 60, 255)), (3, .36, (200, 0, 130)), (2, .61, (90, 255, 90)), (3, .5, (255, 255, 255)), (2, .4, (0, 200, 255))]
    ticks = 0
    for ri, (rows, places, where, lim) in enumerate(RIGS):
        R.Clock.now = 0.0; sl._DMX[0] = None; n = len(where)
        o = sl.dmx_configure({"backend": "null", "enabled": True, "scorp": {"count": n}}); starts = o.scorp_starts; assert len(starts) == n
        e = R.Engine(n=places, rows=rows, holes=set(), scene="off", speed=1, drift=0, rgb=(0, 0, 0), beat_s=.5, frames=1); e.grid_cols = places // rows if rows > 2 else 0
        e.light_map = [None] * places
        for s, w in zip(starts, where):
            if w is not None: e.light_map[w] = "dmx:%d" % s
        sl._engine_ref[0] = e; hm = sl.HeadMotion(e); e.heads = hm; hm.scorp_limits = {str(s): list(map(float, v)) for s, v in zip(starts, lim)}
        out.append("case %d %d %d " % (n, rows, places) + " ".join("%d %d %g %g %g" % (s, -1 if w is None else w, *v) for s, w, v in zip(starts, where, lim)))
        for j in range(len(NAMES) * 2):
            sc = (j * 7 + ri * 5) % len(NAMES); name = NAMES[sc]; sp, beat, rgb = LOOKS[(j + ri) % 6]; las = j % 8 != 7; gl = j % 6 != 4; lin = (j // 32 + ri) % 2 == 0; op = j % 9 == 2
            touch = j % n if j % 5 == 1 else -1; point = j % n if j % 10 == 4 else -1; limit = ["hi", "lo", "straight"][j % 3]
            o.scorp_lasers_on, o.scorp_glide_on, o.scorp_linear_on = las, gl, lin; hm.opening_now = lambda now, op=op: op
            e.current = name; e.scene_speeds = {name: sp}; e.tap = R.Tap(beat); hm.scorp_point = {"laser": starts[point], "limit": limit} if point >= 0 else None
            e._ui_highlight = {where[touch]} if touch >= 0 and where[touch] is not None else set(); secs = 12
            out.append("run %d %d %d %r %d %d %d %d %d %d %d %d %d %d" % (secs, sc, sp, beat, *rgb, las, gl, lin, op, touch if e._ui_highlight else -1, point, j % 3))
            for k in range(int(secs / DT)):
                t = hm.scorp_point_t = R.Clock.now; e._fw_phase = (t * .37) % 1.0
                for i in range(places): c = look(i, t, rgb, j); e.virtual.set_light(i, *c, max(c) > 0)
                hm._tick_scorp(o, t)
                if k % EVERY == 0: out.append("at %d %s" % (k, "".join(bytes(o.buf[s - 1:s + 9]).hex() for s in starts)))
                ticks += 1; R.Clock.now = t + DT
    open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "scorp_vectors.txt"), "w").write("\n".join(out) + "\n")
    print("scorp_vectors.txt: %d ticks of the real Scorpion code" % ticks); sys.stdout.flush(); os._exit(0)
main()
