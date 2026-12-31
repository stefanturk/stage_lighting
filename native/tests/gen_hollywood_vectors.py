#!/usr/bin/env python3
"""hollywood_vectors.txt: the order Stage Lighting's own _hollywood_tour goes in on many maps, and its favorite presets.
tour <lights> <rows> <a 0/1 a square: is a light there> : <the order>
preset <id> : <scenes>"""
import hashlib, os, random, sys, types
HERE = os.path.dirname(os.path.abspath(__file__)); SL = os.path.dirname(os.path.dirname(HERE)); sys.path.insert(0, SL)
import stage_lighting as sl                                        # noqa: E402
E = sl.SceneEngine
out = ["# made by gen_hollywood_vectors.py from Stage Lighting's _hollywood_tour, _grid_pos and FAVORITE_PRESETS"]
for f in ("16_engine_set_scene.py", "17_engine_brightness_crossfade.py", "19_engine_core_siren.py"):
    out.append("# sha1 %s %s" % (f, hashlib.sha1(open(os.path.join(SL, "parts", f), "rb").read()).hexdigest()[:12]))
r = random.Random(7)
for rows in (1, 2, 3, 4):
    for k in range(40):
        cols = r.randint(1, 48 // rows); n = rows * cols
        on = [r.random() < (1.0 if k % 2 else 0.6) for _ in range(n)]
        me = types.SimpleNamespace(row_layout=rows, _n_geom=lambda: n, _multi_row=lambda: rows >= 3 and n >= 3, _two_rows=lambda: rows == 2 and n >= 2, _cols=lambda: cols)
        ids = [i for i in range(n) if on[i]]
        tour = E._hollywood_tour([E._grid_pos(me, i) for i in ids])
        out.append("tour %d %d %s : %s" % (n, rows, "".join(str(int(v)) for v in on), " ".join(str(ids[t]) for t in tour)))
for k, v in E.FAVORITE_PRESETS.items():
    out.append("preset %s : %s" % (k, " ".join(v[1].split())))
open(os.path.join(HERE, "hollywood_vectors.txt"), "w").write("\n".join(out) + "\n")
print("hollywood_vectors.txt: %d lines" % len(out)); sys.stdout.flush(); os._exit(0)
