#!/usr/bin/env python3
"""Golden vectors for tap tempo, made by running Stage Lighting's own TapTempo (read only) on made-up tapping: steady, shaky, missed taps,
slips, tempo changes, pauses. Usage: gen_tap_vectors.py [path to stage_lighting]  ->  tap_vectors.txt"""
import ast, hashlib, os, random, sys
SL = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
F = "parts/01_tap_tempo.py"
text = open(os.path.join(SL, F)).read()
class Clock:
    now = 0.0
    @classmethod
    def time(cls): return cls.now
want = {"AUDIO_PLL_BPM_MIN", "AUDIO_PLL_BPM_MAX"}
body = [n for n in ast.parse(text).body if (isinstance(n, ast.ClassDef) and n.name == "TapTempo")
        or (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in want)]
ns = {"time": Clock}; exec(compile(ast.Module(body, []), F, "exec"), ns)
out = ["# tap tempo vectors, from Stage Lighting (gen_tap_vectors.py): N = new tapper, T <time> <bpm shown> <bpm of these taps, 0 = none>",
       "# sha1 01_tap_tempo.py %s" % hashlib.sha1(text.encode()).hexdigest()[:12]]
R = random.Random(5)
for run in range(300):
    tt = ns["TapTempo"](); out.append("N"); t = 10.0
    for part in range(R.choice((1, 1, 2, 3))):
        beat = 60.0 / R.uniform(45, 230); jit = R.choice((0.0, 0.008, 0.025, 0.05))
        for i in range(R.randrange(2, 45)):
            t += beat * R.choice((1,) * 14 + (2, 1.4 if jit else 1))
            Clock.now = round(t + R.gauss(0, jit), 4); shown = tt.tap()
            out.append("T %.4f %.1f %.6f" % (Clock.now, shown, tt.tap_bpm or 0))
        t = Clock.now + R.choice((0, 0, 3.0, 6.0))
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tap_vectors.txt"), "w").write("\n".join(out) + "\n")
print("tap_vectors.txt: %d lines" % len(out))
