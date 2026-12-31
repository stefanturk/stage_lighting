#!/usr/bin/env python3
"""Golden vectors for Beat Light, made by RUNNING Stage Lighting's own code (read only): the flash of one light from strip_worker.py, and
the _fire_pulse_* shapes from parts/15 with the PULSE_* numbers from parts/14. Its timer threads run here at once on a pretend clock.
Usage: gen_beat_vectors.py [path to stage_lighting]  ->  beat_vectors.txt"""
import ast, hashlib, math, os, random, re, sys, types
SL = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
F15, F14, FW, F21 = "parts/15_engine_color_pulse.py", "parts/14_engine_strips_field.py", "strip_worker.py", "parts/21_scene_engine.py"
src = {f: open(os.path.join(SL, f)).read() for f in (F15, F14, FW, F21)}

fns = {}
for node in ast.parse(src[FW]).body:
    if isinstance(node, ast.FunctionDef) and node.name in ("_pulse_peak", "_pulse_flash", "_pulse_blend"):
        exec(compile(ast.Module([node], []), FW, "exec"), fns)
flash = fns["_pulse_flash"]

class Clock:
    t = 0.0
    def time(self): return self.t
    monotonic = time
    def sleep(self, s): self.t += s
clock = Clock()
class Thread:
    def __init__(self, target=None, daemon=None, **k): self.f = target
    def start(self): t = clock.t; self.f(); clock.t = t
ns = {"time": clock, "threading": types.SimpleNamespace(Thread=Thread), "math": math, "random": random, "_PULSE_KEEP": object()}
mixin = next(n for n in ast.parse(src[F15]).body if isinstance(n, ast.ClassDef))
keep = [n for n in mixin.body if (isinstance(n, ast.FunctionDef) and (n.name.startswith("_fire_pulse") or n.name in ("_pulse_rise_s", "_pulse_depth")))
        or (isinstance(n, ast.Assign) and n.targets[0].id == "BEAT_TINT")]
mixin.body, mixin.bases = keep, []
exec(compile(ast.Module([mixin], []), F15, "exec"), ns)
consts = {m[0]: float(m[1]) for m in re.findall(r"(?m)^    (PULSE_\w+) = ([\d.]+)", src[F14])}
consts["PULSE_STEPS_MAX"] = int(consts["PULSE_STEPS_MAX"])

class Engine(ns[mixin.name]):
    real = None; tempo_source = "audio"
    def __init__(s, style, beat_s, conf):
        s.pulse_style = style; s.tap = types.SimpleNamespace(beat_seconds=beat_s); s.audio_tempo = types.SimpleNamespace(confidence=conf)
        s._pulse_gen = 0; s._pulse_soft_rise_bi = s._pulse_reverse_build_bi = None; s.log = []; clock.t = 0.0
    def _pulse_cycle_begin(s): pass
    def _pulse_cycle_end(s): pass
    def _set_pulse_cap(s, cap, bulbs=True, strips=True): pass
    def _set_pulse_blend(s, b, bulbs=True, strips=True, force=False):
        if bulbs: s.log.append((clock.t, b))
for k, v in consts.items(): setattr(Engine, k, v)

out = ["# Beat Light vectors, from Stage Lighting (gen_beat_vectors.py)"]
for f in (F15, F14, FW): out.append("# sha1 %s %s" % (os.path.basename(f), hashlib.sha1(src[f].encode()).hexdigest()[:12]))
R = random.Random(7)
cool = ast.literal_eval(re.search(r"(?m)^    COOL_WHITE_RGB\s*=\s*(\([^)]*\))", src[F21]).group(1))
out.append("W %d %d %d" % tuple(cool))
for name, sid in (("all", 10), ("layers", 5), ("ocean", 2), ("checkers", 3), ("disco", 4), ("split", 6), ("heartbeat", 7), ("core", 8), ("everywhereallatonce", 11)):
    m = ns[mixin.name].BEAT_TINT.get(name)
    assert m is None or m[0] == "white", "a tint the plug does not know: %s" % (m,)
    out.append("T %d %.6f" % (sid, m[1] if m else 0))
for i in range(400):                                   # F r g b capped blend w tr tg tb -> r g b
    c = [R.choice((0, 1, 2, 3, R.randrange(256), R.randrange(40))) for _ in range(3)]
    cap, bl, w = R.choice((5.0, None)), R.choice((0.0, 0.4, R.random())), R.choice((0.0, 0.15, 0.25))
    t = [R.randrange(100, 256) for _ in range(3)]
    o = flash(*c, cap, bl, (w, *t) if w else None)
    out.append("F %d %d %d %d %.17g %.17g %d %d %d %d %d %d" % (*c, cap is not None, bl, w, *t, *o))
ST = ["soft", "medium", "hard", "reverse"]
def emit(kind, style, beat_s, span, to, d, log):       # kind style beat span to_beat depth n  t blend ...
    out.append("%s %d %.17g %.17g %.17g %.17g %d %s" % (kind, style, beat_s, span, to, d, len(log), " ".join("%.17g %.17g" % p for p in log)))
for beat_s in (0.27, 0.4, 0.5, 0.62, 1.1):
    for stride in (1, 2, 4, 8):
        for d in (0.6, 1.0):
            span = stride * beat_s
            for s in range(3):
                e = Engine(ST[s], beat_s, d); e._pulse_flash_span_s = span
                if s < 2:
                    to = e._pulse_rise_s(span); e._fire_pulse_pre_rise(4, to); emit("R", s, beat_s, span, to, d, e.log); e.log = []
                e._fire_pulse_flash(4 if s < 2 else None); emit("D", s, beat_s, span, 0, d, e.log)
            e = Engine("reverse", beat_s, d); e._fire_pulse_reverse_build(4, span); emit("B", 3, beat_s, span, span, d, e.log)
            e.log = []; e._fire_pulse_reverse_release(4); emit("L", 3, beat_s, span, 0, d, e.log)
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "beat_vectors.txt"), "w").write("\n".join(out) + "\n")
print("beat_vectors.txt: %d lines" % len(out))
