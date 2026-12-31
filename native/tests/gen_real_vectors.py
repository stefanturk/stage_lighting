#!/usr/bin/env python3
"""Answers for more.cpp from Stage Lighting's real scene loops (see real_scene.py). Writes real_vectors.txt.
case <scene> <n> <rows> <live bits> <speed> <drift> <beat_s> <r> <g> <b> <seed> <frames>, then <frame no> <n x rrggbb> lines."""
import hashlib, os, sys
import real_scene as R

IDS = {"checkers": 3, "disco": 4, "layers": 5, "split": 6, "heartbeat": 7, "core": 8, "strobe": 9,
       "rainbow": 12, "normie": 13, "mirror": 14, "subdivide": 15, "shift": 16, "aurora": 17, "sparkle": 18, "radar": 19, "jellyfish": 20,
       "ghosts": 21, "ripple": 22, "stars": 23, "siren": 24, "lightsabers": 25, "fireworks": 26, "chase": 27}
NO_ARGS = ("strobe", "stars", "siren", "lightsabers")
MAPS = [(8, 1, ()), (5, 1, (1,)), (9, 2, (3,)), (12, 3, (2, 5)), (20, 4, (0, 7)), (1, 1, ()), (32, 1, ())]
LOOKS = [(1, .5, .5, (255, 60, 10)), (0, 0.0, .43, (20, 60, 255)), (3, 1.0, .36, (200, 0, 130)), (2, .25, .61, (90, 255, 90)), (3, .1, .5, (255, 255, 255)), (1, .8, .48, (255, 0, 0)), (2, .6, .4, (0, 200, 255))]
EVERY, FRAMES = 31, 1000
if __name__ == "__main__":
    out = ["# made by gen_real_vectors.py: Stage Lighting's own scene loops, run on a fake clock"]
    for f in ("12_ocean_and_segments.py", "13_engine_glide_intro.py", "14_engine_strips_field.py", "17_engine_brightness_crossfade.py", "18_engine_hb_pulse.py", "19_engine_core_siren.py", "21_scene_engine.py"):
        out.append("# sha1 %s %s" % (f, hashlib.sha1(open(os.path.join(R.SL, "parts", f), "rb").read()).hexdigest()[:12]))
    for name, sid in IDS.items():
        for k, ((n, rows, holes), (sp, dr, beat, rgb)) in enumerate(zip(MAPS, LOOKS)):
            seed = 1000 * sid + k + 1
            fr = R.run("_%s_loop" % name, seed=seed, args=() if name in NO_ARGS else None, n=n, rows=rows, holes=set(holes), scene=name, speed=sp, drift=dr, rgb=rgb, beat_s=beat, frames=FRAMES, instant=name != "disco")     # Disco's own roll-out is part of the scene on the plug
            assert len(fr) == FRAMES, (name, k, len(fr))
            out.append("case %d %d %d %s %d %r %r %d %d %d %d %d" % (sid, n, rows, "".join("0" if i in holes else "1" for i in range(n)), sp, dr, beat, *rgb, seed, FRAMES))
            for j in list(range(3)) + list(range(EVERY, FRAMES, EVERY)): out.append("%d %s" % (j, "".join("%02x%02x%02x" % c for c in fr[j][1])))
    open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "real_vectors.txt"), "w").write("\n".join(out) + "\n")
    print("real_vectors.txt: %d cases from the real loops" % (len(IDS) * len(MAPS)))
