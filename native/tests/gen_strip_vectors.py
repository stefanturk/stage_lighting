#!/usr/bin/env python3
"""Answers for rigs with LED strips, from Stage Lighting's real scene loops (see real_scene.py). Writes strip_vectors.txt.
Lines as in real_vectors.txt; in the bits, 1 = a wired light, a = one on Wi-Fi, 0 = an empty square. p= is how many pieces each light has."""
import hashlib, os
import real_scene as R
import gen_real_vectors as G

IDS = dict(G.IDS, ocean=2, everywhereallatonce=11)
INNER = {"ocean": "_ocean_thread", "everywhereallatonce": "_everywhere_thread"}
#       lights, rows, empty, strips {square: pieces}, plugged in at the other end, bulbs on Wi-Fi
MAPS = [(1, 1, (), {0: 42}, (), ()), (5, 1, (), {1: 15, 3: 12}, (3,), (0,)), (8, 2, (), {0: 45, 5: 15, 6: 15}, (0,), (1, 2)),
        (12, 3, (2,), {5: 42, 6: 42, 9: 12}, (6,), (0, 4)), (20, 4, (0,), {7: 60, 12: 15}, (), (1, 2, 3, 19)), (6, 1, (4,), {1: 84, 2: 20, 5: 7}, (1, 2), ())]
EVERY, FRAMES = 97, 1200
if __name__ == "__main__":
    out = ["# made by gen_strip_vectors.py: Stage Lighting's own scene loops with LED strips in the rig, run on a fake clock"]
    for f in ("12_ocean_and_segments.py", "13_engine_glide_intro.py", "14_engine_strips_field.py", "16_engine_set_scene.py", "17_engine_brightness_crossfade.py", "18_engine_hb_pulse.py", "19_engine_core_siren.py", "21_scene_engine.py"):
        out.append("# sha1 %s %s" % (f, hashlib.sha1(open(os.path.join(R.SL, "parts", f), "rb").read()).hexdigest()[:12]))
    for name, sid in sorted(IDS.items(), key=lambda q: q[1]):
        for k, ((n, rows, holes, strips, flips, air), (sp, dr, beat, rgb)) in enumerate(zip(MAPS, G.LOOKS)):
            seed = 1000 * sid + k + 501
            fr = R.run(INNER.get(name) or "_%s_loop" % name, seed=seed, args=() if name in G.NO_ARGS else None, n=n, rows=rows, holes=set(holes), strips=strips, flips=flips, air=air,
                       scene=name, speed=sp, drift=dr, rgb=rgb, beat_s=beat, frames=FRAMES, instant=name != "disco")
            assert len(fr) == FRAMES, (name, k, len(fr))
            bits = "".join("0" if i in holes else "a" if i in strips or i in air else "1" for i in range(n))
            out.append("case %d %d %d %s %d %r %r %d %d %d %d %d p=%s" % (sid, n, rows, bits, sp, dr, beat, *rgb, seed, FRAMES, ",".join(str(strips.get(i, 1)) for i in range(n))))
            for j in list(range(3)) + list(range(EVERY, FRAMES, EVERY)): out.append("%d %s" % (j, "".join("%02x%02x%02x" % c for c in fr[j][1])))
    open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "strip_vectors.txt"), "w").write("\n".join(out) + "\n")
    print("strip_vectors.txt: %d cases from the real loops" % (len(IDS) * len(MAPS)))
