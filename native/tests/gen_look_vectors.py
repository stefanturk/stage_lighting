#!/usr/bin/env python3
"""Golden vectors for the brightness window and white warmth, made by running Stage Lighting's own _bri_new_v_table, _bri_apply and _warm_white
(read only). Usage: gen_look_vectors.py [path to stage_lighting]  ->  look_vectors.txt"""
import ast, hashlib, os, random, re, sys
SL = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
F16, F17, F21 = ("parts/16_engine_set_scene.py", "parts/17_engine_brightness_crossfade.py", "parts/21_scene_engine.py")
src = {f: open(os.path.join(SL, f)).read() for f in (F16, F17, F21)}
want, body = {"_bri_new_v_table", "_bri_apply", "_warm_white", "_full_warm_white"}, []
for f in (F16, F17):
    for c in ast.parse(src[f]).body:
        if isinstance(c, ast.ClassDef): body += [n for n in c.body if isinstance(n, ast.FunctionDef) and n.name in want]
assert {n.name for n in body} == want
cls = ast.parse("class E: pass").body[0]; cls.body = body
ns = {}; exec(compile(ast.Module([cls], []), "engine", "exec"), ns)
white = {k: ast.literal_eval(re.search(r"(?m)^    %s\s*=\s*(\([^)]*\))" % k, src[F21]).group(1)) for k in ("HIGHLIGHT_BULB_WARM_WHITE", "COOL_WHITE_RGB")}
e = ns["E"](); e.current = "ocean"; e.DARK_REST_SCENES = e.PULSE_HERO_SCENES = frozenset(); e._bri_tbl = {}; e.live_color = (255, 255, 255)
e.BRI_REF_MIN = float(re.search(r"(?m)^BRI_REF_MIN = ([\d.]+)", open(os.path.join(SL, "strip_worker.py")).read()).group(1))
for k, v in white.items(): setattr(e, k, v)
out = ["# brightness and warmth vectors, from Stage Lighting (gen_look_vectors.py)"]
for f in (F16, F17): out.append("# sha1 %s %s" % (os.path.basename(f), hashlib.sha1(src[f].encode()).hexdigest()[:12]))
R = random.Random(3)
for i in range(600):
    lo = R.choice((0, 0, R.randrange(0, 81))); hi = R.choice((100, R.randrange(lo + 20, 101)))
    c = [R.randrange(256) for _ in range(3)] if i % 3 else [R.choice((0, R.randrange(30))) for _ in range(3)]
    if 0 < max(c) and max(c) - min(c) <= 2: c[0] = min(255, c[0] + 9)      # greys borrow the scene colour there, the plug keeps them
    if 0 < max(c) < 13: c[1] = 13                                          # under 5 %: the plug slides, see look.h
    if (lo, hi) == (0, 100): lo = 1
    e.bri_min_dmx, e.bri_max_dmx = lo / 100.0, hi / 100.0
    on = max(c) > 0
    out.append("B %d %d %d %d %d %d %d %d" % (lo, hi, *c, *e._bri_apply(*c, on, strip="dmx")[:3]))
for w in range(0, 101, 5):
    e.white_warmth = w / 100.0; out.append("W %d %d %d %d %d %d %d" % (w, *e._warm_white(), *e._full_warm_white()))
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "look_vectors.txt"), "w").write("\n".join(out) + "\n")
print("look_vectors.txt: %d lines" % len(out))
