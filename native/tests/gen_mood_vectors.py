#!/usr/bin/env python3
"""Answers for mood.cpp from Stage Lighting's REAL Vibe (parts/21f_mood_vibe.py), on made-up songs. Writes mood_vectors.txt:
new <floor> <hold_s> | f <loud> <bass> <dt> <band 0..2> <score> <silent> <warm>     (loud, bass and floor are plain amplitudes, as the real one takes them)"""
import hashlib, os, random
H = os.path.dirname(os.path.abspath(__file__)); SRC = os.path.join(H, "..", "..", "parts", "21f_mood_vibe.py")
M = {"__name__": "mood"}; exec(compile(open(SRC).read(), SRC, "exec"), M)
BAND = {"DARK": 0, "STANDARD": 1, "CRAZY": 2}
out = ["# made by gen_mood_vectors.py: Stage Lighting's own Vibe", "# sha1 21f_mood_vibe.py %s" % hashlib.sha1(open(SRC, "rb").read()).hexdigest()[:12]]
seen = set()
for song in range(8):
    r = random.Random(700 + song); gain = 10 ** r.uniform(0, 2); floor = 20 * gain; hold = r.choice([.5, .75, 1.0, 1.4]); v = M["Vibe"](floor, hold_s=hold)
    out.append("new %r %r" % (floor, hold)); loud, bass, left = 1000, 500, 0
    for k in range(2600):
        if left <= 0:       # the next part of the song: a verse, a breakdown, a drop, a gap
            left = r.uniform(3, 25); loud, bass = r.choice([(1000, 500), (300, 40), (120, 20), (4000, 3000), (8000, 6000), (5, 1), (2500, 300)])
        dt = r.choice([.05, .05, .05, .025, .1]); left -= dt
        a, b = gain * loud * r.uniform(.6, 1.4), gain * bass * r.uniform(.4, 1.6); s = v.feed(a, b, dt); seen.add(s.band)
        out.append("f %r %r %r %d %r %d %d" % (a, b, dt, BAND[s.band], s.score, s.silent, s.warm))
assert len(seen) == 3
open(os.path.join(H, "mood_vectors.txt"), "w").write("\n".join(out) + "\n"); print("mood_vectors.txt", len(out))
