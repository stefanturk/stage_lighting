#!/usr/bin/env python3
"""Golden vectors for the plug's All, Everywhere and colour-ease code, made from Stage Lighting's rules.

Read-only on stage_lighting. These live inside engine methods, so they are TRANSCRIBED, each with its source:
  _all_rgb              parts/16_engine_set_scene.py:1280   (held All = brightest channel to 255)
  everywhereallatonce   parts/16_engine_set_scene.py:394-501 (single row: CYCLE without 'back'; zones from
                        parts/14_engine_strips_field.py _left/_right/_front/_center; floor LOCATION_REST_MIN 0.04,
                        EVERYWHERE_FLASH_S 0.1, SPEED_EVERYWHERE read from the source, beats per switch)
  _highlight_color      parts/16_engine_set_scene.py:1754
  _live_color_eased     parts/21_scene_engine.py:1750  (smoothstep, straight RGB, int); 2.0 s in Dim/Heartbeat else 0.35 s
The plug has no beat tracker, so Everywhere's switch grid starts at scene start: tick = floor(t / interval).
Usage: gen_wash_vectors.py -> writes wash_vectors.txt next to this file.
"""
import ast, hashlib, math, os, random, re, sys
SL = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
srcs = ["parts/16_engine_set_scene.py", "parts/14_engine_strips_field.py", "parts/21_scene_engine.py"]
sha = hashlib.sha1("".join(open(os.path.join(SL, p)).read() for p in srcs).encode()).hexdigest()
rng = random.Random(20261223)
LOCATION_REST_MIN, FLASH = 0.04, 0.1
SPEED = ast.literal_eval(re.search(r"(?m)^    SPEED_EVERYWHERE\s*=\s*(\[[^\]]*\])", open(os.path.join(SL, srcs[2])).read()).group(1))
CYCLE = ['left', 'right', 'front', 'center', 'right', 'left', 'front', 'center']

def all_rgb(rgb, held):
    if not held: return rgb
    top = max(rgb)
    if top <= 0 or top >= 255: return rgb
    k = 255.0 / top
    return tuple(min(255, int(round(c * k))) for c in rgb)

def highlight(r, g, b):
    m = max(r, g, b); chroma = m - min(r, g, b)
    if m <= 0 or chroma <= 2:
        r, g, b = r, g, b            # live_color IS (r,g,b) here
        m = max(r, g, b)
    if m <= 0: return 255, 196, 137
    scale = 255.0 / m
    return int(r * scale), int(g * scale), int(b * scale)

def zone(loc, n):
    front = list(range(n)); bf = len(front) // 3
    if loc == 'front': return set(front)
    if loc == 'left': return set(front[:bf + 1])
    if loc == 'right': return set(front[len(front) - 1 - bf:])
    return set(front[bf:len(front) - bf] or front[:1])

class Everywhere:
    def __init__(s, n): s.n = n; s.init = False
    def step(s, dt, beat_s, speed, live):
        n = s.n; interval = max(0.05, beat_s * SPEED[speed])
        if not s.init:
            s.init = True; s.t = 0.0; s.switch_t = 0.0; s.seq = 1
            s.held = tuple(live); s.flash = highlight(*live)
            s.cur = zone(CYCLE[0], n)
            dim = tuple(int(c * LOCATION_REST_MIN) for c in live)
            s.cell = [s.flash if i in s.cur else dim for i in range(n)]
            s.last_tick = 0
        else: s.t += dt
        tick = int(math.floor(s.t / interval))
        since = s.t - s.switch_t
        if since < FLASH:
            e = since / FLASH; e = e * e * (3 - 2 * e)
            p = tuple(int(s.flash[k] + (s.held[k] - s.flash[k]) * e) for k in range(3))
        else: p = s.held
        for i in s.cur: s.cell[i] = p
        if tick != s.last_tick:
            s.last_tick = tick
            nxt = zone(CYCLE[s.seq % len(CYCLE)], n); s.seq += 1
            off = s.cur - nxt
            dim = tuple(int(c * LOCATION_REST_MIN) for c in s.held)
            s.held = tuple(live); s.flash = highlight(*live); s.switch_t = s.t
            for i in nxt: s.cell[i] = s.flash
            for i in off: s.cell[i] = dim
            s.cur = nxt
        return list(s.cell)

def rc(): return tuple(rng.choice([0, 0, 1, 2, 80, 255, rng.randrange(256)]) for _ in range(3))
out = ["# All, Everywhere and colour-ease vectors (transcribed from Stage Lighting). src sha1 %s" % sha]
cases = 0; frames = 0
for r, g, b in [(255, 70, 0), (0, 0, 0), (255, 255, 255), (10, 20, 30), (1, 0, 0), (200, 100, 0), (0, 90, 255), (128, 128, 128)] + [rc() for _ in range(40)]:
    for held in (0, 1):
        out.append("all %d %d %d %d %d %d %d" % (r, g, b, held, *all_rgb((r, g, b), held))); cases += 1
for k in range(14):
    n = rng.choice([1, 2, 3, 5, 8, 16, 16, 31, 32]); speed = rng.choice([0, 1, 2, 3, 2]); beat = rng.choice([0.25, 0.5, 0.75, 1.0])
    ev = Everywhere(n); rows = []; t = 0.0; dur = 14.0
    live = rc() if k % 3 else (255, 70, 0)
    while t < dur:
        dt = rng.choice([0.0, 0.02, 0.025, 0.03, 0.05, 0.1]); t += dt
        if rng.random() < 0.02: live = rc()   # the live colour drifts / changes
        rows.append((dt, tuple(live), ev.step(dt, beat, speed, live)))
    out.append("everywhere ev%d_n%d_sp%d_beat%g %d %d %r %d" % (k, n, speed, beat, n, speed, beat, len(rows)))
    for dt, live_c, cells in rows:
        out.append("%r %d %d %d | %s" % (dt, *live_c, " ".join("%d %d %d" % c for c in cells)))
    cases += 1; frames += len(rows)

def ce_fade(scene): return 2.0 if scene in (1, 7) else 0.35
for k in range(12):
    scene = rng.choice([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]); fs = ce_fade(scene)
    rows = []; shown = None; t = 0.0; target = None; frm = None
    cur = rc()
    for f in range(160):
        dt = rng.choice([0.0, 0.02, 0.025, 0.05, 0.1])
        if f % 55 == 0 or rng.random() < 0.01: cur = rc()
        if shown is None:
            shown = cur; frm = cur; target = cur; t = 0.0
        else:
            if cur != target: frm = shown; target = cur; t = 0.0
            else: t += dt
            e = t / fs
            if e >= 1.0: shown = target
            else:
                e = e * e * (3 - 2 * e)
                shown = tuple(int(frm[i] + (target[i] - frm[i]) * e) for i in range(3))
        rows.append((dt, cur, shown))
    out.append("ease ce%d_scene%d %d %r %d" % (k, scene, scene, fs, len(rows)))
    for dt, c, sh in rows: out.append("%r %d %d %d | %d %d %d" % (dt, *c, *sh))
    cases += 1; frames += len(rows)
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "wash_vectors.txt"), "w").write("\n".join(out) + "\n")
print("cases", cases, "frames", frames)
