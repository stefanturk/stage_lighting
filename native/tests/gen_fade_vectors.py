#!/usr/bin/env python3
"""Golden vectors for the plug's scene fade, made from Stage Lighting's own _hsv_lerp_rgb.

Read-only on stage_lighting. _hsv_lerp_rgb is sliced out of parts/21_scene_engine.py and executed as is.
TRANSCRIBED (parts/13_engine_glide_intro.py _crossfade_in): smoothstep e = f*f*(3-2f), start = the frozen
look, blend toward the live target, int() truncation, exact target once f >= 1. Durations: PULSE_ENTRY_FADE_S
2.0 s into Dim (17_engine_brightness_crossfade.py), else max(0.2, 2 beats).
Usage: gen_fade_vectors.py [path to stage_lighting] -> writes fade_vectors.txt next to this file.
"""
import colorsys, hashlib, math, os, random, sys
SL = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(SL, "parts/21_scene_engine.py")
text = open(SRC).read()
a = text.index("def _hsv_lerp_rgb"); b = text.index("def _mic_filter")
ns = {"colorsys": colorsys}
exec(text[a:b], ns)
lerp = ns["_hsv_lerp_rgb"]

def fade_seconds(scene, beat_s):
    return 2.0 if scene == 1 else max(0.2, 2.0 * beat_s)

rng = random.Random(20261222)
def rc(): return tuple(rng.choice([0, 0, 255, rng.randrange(256)]) for _ in range(3))

cases = []
def case(name, scene, beat_s, n, frm, frames):   # frames: list of (dt, targets)
    dur = fade_seconds(scene, beat_s)
    t = 0.0; rows = []
    for dt, tgt in frames:
        t += dt; f = t / dur
        if f >= 1.0: exp = [tuple(x) for x in tgt]
        else:
            e = f * f * (3 - 2 * f)
            exp = [tuple(int(v) for v in lerp(frm[i], tgt[i], e)) for i in range(n)]
        rows.append((dt, tgt, exp))
    cases.append((name, scene, beat_s, n, frm, rows))

fixed = [
    ("black_to_orange_dim", 1, 0.5, [(0, 0, 0)], [(255, 70, 0)]),
    ("red_to_blue_wrap", 2, 0.5, [(255, 0, 0)], [(0, 0, 255)]),
    ("blue_to_red_wrap", 2, 0.5, [(0, 0, 255)], [(255, 0, 0)]),
    ("white_to_green", 3, 0.5, [(255, 255, 255)], [(0, 255, 0)]),
    ("to_black", 4, 0.5, [(200, 120, 30)], [(0, 0, 0)]),
    ("same_colour", 5, 0.5, [(90, 40, 200)], [(90, 40, 200)]),
    ("fast_beat", 6, 0.25, [(255, 0, 110)], [(0, 255, 140)]),
    ("slow_beat", 7, 1.5, [(10, 200, 255)], [(255, 220, 0)]),
]
for name, scene, beat, frm, tgt in fixed:
    dur = fade_seconds(scene, beat)
    frames = []; t = 0.0
    while t < dur + 0.1:
        frames.append((0.025, tgt)); t += 0.025
    case(name, scene, beat, 1, frm, frames)

for k in range(8):   # 16 lights, random looks, a target that keeps moving, jittery frame times
    scene = rng.choice([1, 2, 3, 4, 5, 6, 7, 8]); beat = rng.choice([0.25, 0.5, 0.75, 1.0])
    n = 16; frm = [rc() for _ in range(n)]
    dur = fade_seconds(scene, beat); t = 0.0; frames = []
    while t < dur + 0.2:
        dt = rng.choice([0.0, 0.02, 0.025, 0.03, 0.05, 0.1]); t += dt
        frames.append((dt, [rc() for _ in range(n)]))
    case("random16_%d_scene%d_beat%g" % (k, scene, beat), scene, beat, n, frm, frames)

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fade_vectors.txt"), "w") as o:
    o.write("# Scene fade vectors from Stage Lighting _hsv_lerp_rgb. src sha1 %s\n" % hashlib.sha1(text.encode()).hexdigest())
    o.write("# case <name> <scene> <beat_s> <n> <frames>;  from: n triples;  frame: dt, n target triples, '|', n expected triples\n")
    for name, scene, beat, n, frm, rows in cases:
        o.write("case %s %d %r %d %d\n" % (name, scene, beat, n, len(rows)))
        o.write("from " + " ".join("%d %d %d" % tuple(c) for c in frm) + "\n")
        for dt, tgt, exp in rows:
            o.write("%r " % dt + " ".join("%d %d %d" % tuple(c) for c in tgt) + " | " + " ".join("%d %d %d" % tuple(c) for c in exp) + "\n")
print("cases", len(cases), "frames", sum(len(c[5]) for c in cases))
