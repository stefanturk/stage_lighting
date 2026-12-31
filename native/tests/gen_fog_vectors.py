#!/usr/bin/env python3
"""Answers for fog.cpp from Stage Lighting's REAL FogMachine and DmxOutput on a fake clock. Writes fog_vectors.txt: made-up evenings, one line a step.
new | t <now> <scene> <dim exit> <music> <blocked> <puff> <level> <ready> | h <now> <press> <level> <why> <level out> | r <now> <press> <level out>
s <wait> <puff_s> <level> <auto> <wake> <scene> <now> <the cleaned six> | k (skip) | w <now> (restart) | c <now> <scene> <rgb in> <rgb live> <rgb out>"""
import hashlib, os, sys, tempfile, types
from pathlib import Path
import real_scene as R
sl = R.sl
IDS = {"off": 0, "dim": 1, "ocean": 2, "checkers": 3, "strobe": 9, "rainbow": 12, "shift": 16, "sparkle": 18, "radar": 19, "stars": 23, "siren": 24, "lightsabers": 25, "chase": 27, "all": 10, "hollywood": 30}
WHY = {None: 0, "wake": 1, "scene": 2, "button": 3}; HOLD = {"over": 1, "busy": 2, "max": 3}
sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"; sl.SETTINGS_PATH.write_text("{}")
sl.DmxOutput._ensure_thread = lambda self: None; sl.time = R.Clock; sl._diag_record = lambda *a, **k: None
out = ["# made by gen_fog_vectors.py: Stage Lighting's own fog code, run on a fake clock"]
for f in ("04_dmx_driver.py", "21g_fog.py"): out.append("# sha1 %s %s" % (f, hashlib.sha1(open(os.path.join(R.SL, "parts", f), "rb").read()).hexdigest()[:12]))
names = list(IDS); assert sl.FogMachine.BEAM_SCENES <= set(names)
for ev in range(12):
    r = R.Rand(100 + ev); R.Clock.now = 5.0; sl._DMX[0] = None
    o = sl.dmx_configure({"backend": "null", "enabled": True, "fog": {"on": True}})
    eng = types.SimpleNamespace(current="off", _dim_exit_mono=-1e9, _auto_silent_active=False, audio_tempo=types.SimpleNamespace(no_signal=False), live_color=(255, 0, 0), _mapping_active=False)
    sl._engine_ref[0] = eng; m = sl.FogMachine(eng); out.append("new"); press = 0; holding = None
    def setting(**d):
        got = m.set(d); q = dict(old, **d); old.update(got)
        out.append("s %r %r %r %d %d %d %r %r %r %d %d %d %d" % (float(q["wait_min"]), float(q["puff_s"]), float(q["puff_level"]), q["auto"], q["on_wake"], q["on_scene"], R.Clock.now, got["wait_min"], got["puff_s"], got["puff_level"], got["auto"], got["on_wake"], got["on_scene"]))
    old = dict(m.cfg); setting(auto=True, wait_min=r.choice([.2, 1, 1, 2, 90]), puff_s=r.choice([.02, .1, .5, 3, 40]), puff_level=r.choice([10, 48, 60, 100, 200, 300]))
    for k in range(900):
        R.Clock.now += r.choice([.1, .1, .1, .1, .15, .4, 3.0, 25.0] if holding is None else [.1, .1, .15, .15, .6 if r.random() < .05 else .1])
        now = R.Clock.now; q = r.random()
        if holding is not None:
            a = m.hold("p%d" % holding, r.choice([48, 64, 100, 255])) ; out.append("h %r p%d %d %d" % (now, holding, 0 if a["fog"] else HOLD[a["why"]], o.fog_now(now)))
            out[-1] = out[-1].replace("p%d " % holding, "p%d %d " % (holding, o._fog_level if a["fog"] else 48), 1)
            if q < .03: m.release("p%d" % holding); out.append("r %r p%d %d" % (now, holding, o.fog_now(now)))
            if q < .03 or not a["fog"] and q < .6: holding = None
            if .5 < q < .53: a = m.hold("other%d" % k, 64); out.append("h %r other%d 64 %d %d" % (now, k, 0 if a["fog"] else HOLD[a["why"]], o.fog_now(now)))
        elif q < .02: press += 1; holding = press if r.random() < .8 else max(1, press - 1)
        elif q < .05: eng.current = r.choice(names)
        elif q < .07: eng._dim_exit_mono = now
        elif q < .08: eng._auto_silent_active = not eng._auto_silent_active
        elif q < .09: eng.audio_tempo.no_signal = not eng.audio_tempo.no_signal
        elif q < .10: eng._mapping_active = not eng._mapping_active
        elif q < .11: m.skip_wait(); out.append("k")
        elif q < .115: m.restart_wait(); out.append("w %r" % now)
        elif q < .13: setting(auto=r.random() < .8, on_wake=r.random() < .7, on_scene=r.random() < .8)
        why = m.tick()
        out.append("t %r %d %r %d %d %d %d %r" % (now, IDS[eng.current], eng._dim_exit_mono, m._music(), eng._mapping_active, WHY[why], o.fog_now(now), m.ready_in(now)))
        if k % 6 == 0:
            c = tuple(r.choice([0, 0, r.randrange(30), r.randrange(256)]) for _ in range(3)) if r.random() < .8 else (0, 0, 0); eng.live_color = tuple(r.randrange(256) for _ in range(3)) if r.random() < .95 else (0, 0, 0)
            o._fog_rgb = [c, c]; g = o._fog_kicked(now)[0]; out.append("c %r %d %d %d %d %d %d %d %d %d %d" % ((now, IDS[eng.current]) + c + eng.live_color + tuple(g)))
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fog_vectors.txt"), "w").write("\n".join(out) + "\n")
print("fog_vectors.txt: 12 made-up evenings with the real fog rules, %d lines" % len(out)); sys.stdout.flush(); os._exit(0)
