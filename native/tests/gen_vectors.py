#!/usr/bin/env python3
"""Golden vectors for the plug's Dim and Ocean scenes, made from the Stage Lighting Python.

Read-only on stage_lighting: the module-level Ocean functions are executed from the real source
file (ocean_dark_centres, ocean_dark_mask, ocean_hue_at, ocean_ripple_span, OCEAN_* constants).
Three things live inside closures or methods there and cannot be imported, so they are
TRANSCRIBED below, each with its source line: _wave and _slot_v (bulb branch). Dim is EXEC'd from the real source.
The sha1 of both source files is written into the vectors file, so a change in Stage Lighting is
visible as a different hash (re-run this script and the C++ test to see whether it still agrees).

Rig: 16 RGB pars in one row, x = 0..15, y = 0 (the default rig). Bulbs only, no strips, no wash.
Usage: gen_vectors.py [path to stage_lighting]  ->  writes vectors.txt next to this file.
"""
import colorsys, hashlib, math, os, random, sys, time

SL = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OCEAN_SRC = os.path.join(SL, "parts/12_ocean_and_segments.py")
SCENE_SRC = os.path.join(SL, "parts/16_engine_set_scene.py")
DIM_SRC = os.path.join(SL, "parts/17_engine_brightness_crossfade.py")

ns = {"math": math, "random": random, "time": time, "colorsys": colorsys}
exec(compile(open(OCEAN_SRC).read(), OCEAN_SRC, "exec"), ns)

_S21 = open(os.path.join(SL, "parts/21_scene_engine.py")).read()
def table(name, path=None):                       # a speed table straight from the source, so a retune there shows up as a failing C++ test
    import ast, re
    return [float(v) for v in ast.literal_eval(re.search(r"(?m)^    %s\s*=\s*(\[[^\]]*\])" % name, open(path).read() if path else _S21).group(1))]
SPEED_BEATS = table("SPEED_BEATS")
WAVE_CHOP = [1.0, 1.0, 0.55, 0.30]     # parts/16_engine_set_scene.py (_ocean_thread)
DIM_BASE, BULB_TAU = 0.45, 0.09        # same place
X_FRONT = 0.85


def wave(x, t, chop=1.0):             # transcribed: 16_engine_set_scene.py _wave
    h = 0.55 * math.sin(2 * math.pi * (1.0 * x - 0.60 * t))
    h += 0.30 * chop * math.sin(2 * math.pi * (1.8 * x - 1.05 * t) + 1.7)
    h += 0.15 * chop * math.sin(2 * math.pi * (3.1 * x - 0.35 * t) + 4.1)
    return h


class Ocean:
    """_ocean_thread's single-row path (the front row only), one frame per step()."""
    def __init__(self, n):
        self.n = n
        self.xy = [(float(i), 0.0) for i in range(n)]
        self.wave_t = self.hue_t = self.dark_t = 0.0
        self.v_ema = {}
        xs = [p[0] for p in self.xy]; ys = [p[1] for p in self.xy]
        self.min_x, self.max_x, self.min_y, self.max_y = min(xs), max(xs), min(ys), max(ys)
        self.max_d = max((self.max_x - self.min_x) + (self.max_y - self.min_y), 1)
        self.umap = [((x - self.min_x) + (y - self.min_y)) / float(self.max_d) for x, y in self.xy]
        self.dark_n = max(2, int(round(n / float(ns["OCEAN_DARK_SLOTS_PER_PATCH"]))))
        self.margin = ns["OCEAN_DARK_RADIUS"] * 1.0   # _slot_scale is 1.0 for bulbs

    def slot_v(self, slot, hh, dt):   # transcribed: _slot_v, bulb branch
        target = DIM_BASE + (1.0 - DIM_BASE) * (0.5 + 0.5 * hh)
        prev = self.v_ema.get(slot, target)
        alpha = min(1.0, (dt / BULB_TAU) * 3.0) if dt > 0 else 1.0
        v = prev + (target - prev) * alpha
        self.v_ema[slot] = v
        return v

    def step(self, dt, beat_s, speed, drift, rgb):
        bs = beat_s * SPEED_BEATS[speed]
        self.wave_t = (self.wave_t + dt / bs) % 20.0
        self.hue_t = (self.hue_t + dt / (bs * ns["OCEAN_HUE_TIME_SCALE"])) % 20.0
        self.dark_t = (self.dark_t + dt / (bs * ns["OCEAN_DARK_TIME_SCALE"])) % 20.0
        ripple = ns["ocean_ripple_span"](drift)
        ext = (self.min_x, self.min_y, self.max_x, self.max_y)
        cs = ns["ocean_dark_centres"](self.dark_t, ext, self.dark_n, self.margin)
        h, s, v = colorsys.rgb_to_hsv(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255)
        n_r = max(self.n - 1, 1)
        out = []
        for si in range(self.n):
            stagger = (si / n_r - 0.5) * 0.08
            hh = wave(X_FRONT + stagger, self.wave_t, WAVE_CHOP[speed])
            hue = ns["ocean_hue_at"](h, self.umap[si], ripple, self.hue_t)
            dark = ns["ocean_dark_mask"](self.xy[si][0], self.xy[si][1], cs, ns["OCEAN_DARK_RADIUS"])
            vv = v * self.slot_v(si, hh, dt) * dark
            r2, g2, b2 = colorsys.hsv_to_rgb(hue, s, vv)
            out.append((int(r2 * 255), int(g2 * 255), int(b2 * 255)))
        return out


def _load_dim():
    """Dim (id "dim"): the real DIM_* constants, _dim_gain and _dim_rgb are sliced out of
    17_engine_brightness_crossfade.py and executed as is (EXEC'd, exact). Only the one-line loop body
    (every light shows _dim_rgb of the live colour) is written here."""
    t = open(DIM_SRC).read()
    a = t.index("    DIM_V        ="); b = t.index("    def _dim_loop")
    seg = t[a:b]
    d = {"math": math}
    exec("class _D:\n" + seg, d)
    return d["_D"]


_DIM = _load_dim()


class Dim:
    """_dim_loop's steady frame: one constant colour, no time, no speed (it no longer breathes)."""
    def __init__(self): pass
    def step(self, dt, beat_s, speed, rgb):
        return [_DIM._dim_rgb(rgb[0], rgb[1], rgb[2])]


class Checkers:
    """_checkers_loop's steady 1-row loop. _faded_complement is the real source (exec'd); _saw_frac and _set_slot_env are
    transcribed (14_engine_strips_field.py); the default brightness window is an identity map (BRI_REF_MIN 0.05, strip_worker.py)."""
    PEAK, BRI_REF_MIN = 0.70, 0.05
    def __init__(self, n): self.n = n; self.t = 0.0; self.phase = 0; self.col = None
    def step(self, dt, beat_s, speed, rgb):
        if self.col is None: self.col = rgb
        bs = beat_s * SPEED_BEATS[speed]
        self.t += dt
        bi = int(self.t // bs)
        if bi != self.phase:
            self.phase = bi
            if bi % 2 == 0: self.col = rgb
        x = (self.t - bi * bs) / bs
        frac = 1.0 if x <= 0.0 else (0.0 if x >= 1.0 else 1.0 - x)
        sec = faded_complement(self.col)
        m = max(sec)
        if m > 0:
            target_v = self.BRI_REF_MIN + (self.PEAK - self.BRI_REF_MIN) * max(0.0, min(1.0, frac))
            scale = (target_v * 255.0) / m
            flash = tuple(int(c * scale) for c in sec)
        else:
            flash = sec
        return [tuple(self.col) if (i % 2 == 0) == (bi % 2 == 0) else flash for i in range(self.n)]


class Xs:
    """The xorshift32 stream scenes.cpp uses, so the Python replays the exact same random numbers as the C++."""
    def __init__(self, seed): self.s = seed
    def rnd01(self):
        s = self.s
        s ^= (s << 13) & 0xFFFFFFFF; s ^= s >> 17; s ^= (s << 5) & 0xFFFFFFFF
        self.s = s
        return (s >> 8) / 16777216.0
    def uniform(self, a, b): return a + (b - a) * self.rnd01()


def _grab(src, name):
    import re, textwrap
    m = re.search(r"(?m)^( *)def %s\(.*?(?=^\1(?:def |@)|\Z)" % name, src, re.S)
    return textwrap.dedent(m.group(0))


_ns2 = dict(ns); _ns2.update({"colorsys": colorsys})
exec(_grab(open(DIM_SRC).read(), "_faded_complement").replace("(self, base, value=0.40)", "(base, value=0.40)"), _ns2)
faded_complement = _ns2["_faded_complement"]


_xs = Xs(0)
_ns3 = dict(ns); _ns3["random"] = _xs
_dsrc = open(os.path.join(SL, "parts/19_engine_core_siren.py")).read()
exec(_grab(_dsrc, "_hue_gap"), _ns3)
exec(_grab(_dsrc, "_disco_hue").replace("(self, ", "(", 1).replace("self._hue_gap", "_hue_gap"), _ns3)
DISCO_SPEED = table("SPEED_DISCO")   # parts/21_scene_engine.py SPEED_DISCO
DISCO_FILL = 8.0                       # DISCO_FILL_CHANGES_PER_BEAT
DENSITY_STEPS = [int(v) for v in table("DENSITY_STEPS")]   # same file, DENSITY_STEPS


class Disco:
    """_disco_loop, one row of bulbs, steady state. _disco_hue/_hue_gap/hue_add are the real source (exec'd); the loop is transcribed."""
    def __init__(self, n):
        self.n = n; self.t = 0.0; self.last_tick = -1; self.filling = True; self.pos = 0
        self.hue = [None] * n; self.t0 = [0.0] * n
        _xs.s = 0x9E3779B9
        self.order = list(range(n)); self._shuffle()
    def _shuffle(self):
        o = self.order
        for i in range(len(o) - 1, 0, -1):
            j = int(_xs.rnd01() * (i + 1)); o[i], o[j] = o[j], o[i]
    def step(self, dt, beat_s, speed, drift, rgb):
        self.t += dt
        h, _, _ = colorsys.rgb_to_hsv(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255)
        variation = 0.1 + max(0.0, min(1.0, drift)) * 0.4
        interval = beat_s / (DISCO_FILL if self.filling else DISCO_SPEED[speed])
        tick = int(self.t // interval)
        per_tick = 1 + sum(self.n > t for t in DENSITY_STEPS)
        if tick != self.last_tick:
            self.last_tick = tick
            changed = scanned = 0
            while changed < per_tick and scanned < len(self.order):
                if self.pos >= len(self.order):
                    self._shuffle(); self.pos = 0; self.filling = False
                slot = self.order[self.pos]; self.pos += 1; scanned += 1
                prev = self.hue[slot]
                self.hue[slot] = _ns3["_disco_hue"](h, variation, [prev] if prev is not None else [])
                self.t0[slot] = self.t; changed += 1
        tau = 2.0 * max(interval, (self.n / max(1, per_tick)) * interval)
        out = []
        for slot in range(self.n):
            hue = self.hue[slot]
            if hue is None: out.append((0, 0, 0)); continue
            dr, dg, db = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
            r, g, b = int(dr * 255), int(dg * 255), int(db * 255)
            x = (self.t - self.t0[slot]) / tau
            frac = 1.0 if x <= 0.0 else (0.0 if x >= 1.0 else 1.0 - x)
            m = max(r, g, b)
            if m > 0:
                scale = ((Checkers.BRI_REF_MIN + (1.0 - Checkers.BRI_REF_MIN) * max(0.0, min(1.0, frac))) * 255.0) / m
                r, g, b = int(r * scale), int(g * scale), int(b * scale)
            out.append((r, g, b))
        return out


SPEED_STROBE = table("SPEED_STROBE")   # parts/21_scene_engine.py


class Strobe:
    """_strobe_loop: every light shows the colour on the lit half, black on the other; drift walks the hue per flash (4 s per wheel)."""
    def __init__(self): self.t = 0.0; self.last_tick = None; self.parity = None; self.cur = (0, 0, 0)
    def step(self, dt, beat_s, speed, drift, rgb):
        self.t += dt
        half = max(0.03, beat_s * SPEED_STROBE[speed] / 2)
        tick = int(self.t // half)
        if self.parity is None: self.parity = tick % 2
        if tick != self.last_tick:
            self.last_tick = tick
            if tick % 2 == self.parity:
                r, g, b = rgb
                if drift > 0:
                    h, s_, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
                    h = _ns3["hue_add"](h, self.t * drift / 4.0)
                    fr, fg, fb = colorsys.hsv_to_rgb(h, s_, v)
                    r, g, b = int(fr * 255), int(fg * 255), int(fb * 255)
                self.cur = (r, g, b)
            else:
                self.cur = (0, 0, 0)
        return [self.cur]


# ---------------- Layers, Core, Heartbeat, Split: transcribed single-row loops ----------------
_hue_add = ns["hue_add"]   # the real one (identity warm wheel)
SPEED_WAVE = table("SPEED_WAVE")   # parts/21_scene_engine.py:172


def hold_hue(rgb, t, drift, cycle_s):     # 19_engine_core_siren.py _hold_hue (eased colour = the colour passed in)
    r, g, b = rgb
    h, s_, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    h = _hue_add(h, t * drift / cycle_s)
    return h, (s_ if (r or g or b) else 1.0)


def hue_rgb(h, s=1.0, v=1.0):               # _hue_rgb
    fr, fg, fb = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return int(fr * 255), int(fg * 255), int(fb * 255)


def smooth(x):
    x = 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)
    return x * x * (3.0 - 2.0 * x)


def crossfade_rgb(a, b, e, lv):             # 18_engine_hb_pulse.py _crossfade_rgb, LAYERS_MID_LV 0.8
    c = [a[j] + (b[j] - a[j]) * e for j in range(3)]
    m = max(c) or 1.0
    want = 255.0 * lv * (1.0 - (1.0 - 0.8) * math.sin(math.pi * e))
    return tuple(int(min(255.0, x * want / m)) for x in c)


def light_x(i, n): return i / (n - 1) if n > 1 else 0.5


class Layers:
    """_layers_loop with one band (every light on the front row: dist 0). beats = t / beat_s."""
    def __init__(self, n): self.n = n; self.t = 0.0; self.wave_ph = 0.0
    def step(self, dt, beat_s, speed, drift, rgb):
        self.t += dt
        self.wave_ph += dt / (beat_s * SPEED_WAVE[speed] * 2.0)
        beats = self.t / beat_s
        h, sat = hold_hue(rgb, self.t, drift, 32.0)
        cols = (hue_rgb(h, sat, 1.0), hue_rgb(_hue_add(h, 0.5), sat, 1.0))
        swaps = math.floor(beats / 16.0)
        into = (beats - swaps * 16.0) / 6.0
        new, old = cols[swaps % 2], cols[(swaps + 1) % 2]
        out = []
        for i in range(self.n):
            w = 0.5 + 0.5 * math.sin(2 * math.pi * (light_x(i, self.n) * 1.2 - self.wave_ph))
            out.append(crossfade_rgb(old, new, smooth(into), 0.45 + (1.0 - 0.45) * w))
        return out


def swell(since):                           # _core_loop's swell, RISE 0.25, FALL 0.6
    since %= 1.0
    if since < 0.25: return smooth(since / 0.25)
    if since < 0.25 + 0.6: return 0.5 + 0.5 * math.cos(math.pi * (since - 0.25) / 0.6)
    return 0.0


class Core:
    """_core_loop on a map with no background/audience rows: |x-0.5| < 0.25 core, < 0.375 one row out, else two."""
    def __init__(self, n): self.n = n; self.t = 0.0
    def step(self, dt, beat_s, speed, drift, rgb):
        self.t += dt
        f = ((self.t / beat_s) / SPEED_BEATS[speed]) % 1.0
        h, sat = hold_hue(rgb, self.t, drift, 32.0)
        core = hue_rgb(h, sat, 1.0); outer = hue_rgb(_hue_add(h, 0.5), sat, 1.0)
        out = []
        for i in range(self.n):
            e = abs(light_x(i, self.n) - 0.5)
            d = 0 if e < 0.25 else (1 if e < 0.375 else 2)
            if d == 0:
                out.append(hue_rgb(h, sat, 0.9 + 0.1 * swell(f - 0.0))); continue
            w = swell(f - 0.15 * (d - 1) - 0.0)
            out.append(crossfade_rgb(outer, core, w, 0.8 + (1.0 - 0.8) * w))
        return out


HB_STRIDE = table("HEARTBEAT_STRIDE_BEATS", DIM_SRC)   # HEARTBEAT_STRIDE_BEATS


def hb_envelope(elapsed, decay_s):         # 17_engine_brightness_crossfade.py _hb_envelope, HB_BRIGHT_HOLD 0.5, HB_COLOR_HOLD 0.8
    if decay_s <= 0: return 0.0, 0.0
    e = min(1.0, max(0.0, elapsed / decay_s))
    def fall(hold):
        if e <= hold: return 1.0
        f = 1.0 - (e - hold) / (1.0 - hold)
        return f * f * (3 - 2 * f)
    return fall(0.5), fall(0.8)


class Heartbeat:
    """_heartbeat_loop, one row of bulbs (mirror pairs, 3 stages per sweep, no follow_tap). Random draws use the shared xorshift stream."""
    def __init__(self, n):
        self.n = n; self.t = 0.0; self.cur_bi = -1
        _xs.s = 0x68E31DA4
        self.hue_unit = [_xs.uniform(-1.0, 1.0) for _ in range(n)]
        self.hsv = [None] * n; self.active = {}; self.cluster = set()
        pairs = []; lo, hi = 0, n - 1
        while lo < hi: pairs.append((lo, hi)); lo += 1; hi -= 1
        if lo == hi: pairs.append((lo,))
        self.order = list(range(len(pairs))); self.pairs = pairs
        self._shuffle(self.order)
        self.sizes = self._sizes(len(pairs)); self.pos = 0; self.stage = 0; self.prev = set()
    def _shuffle(self, o):
        for i in range(len(o) - 1, 0, -1):
            j = int(_xs.rnd01() * (i + 1)); o[i], o[j] = o[j], o[i]
    def _sizes(self, n):
        base, rem = divmod(n, 3)
        sz = [base + 1] * rem + [base] * (3 - rem)
        self._shuffle(sz); return sz
    def _deal(self):
        if self.stage >= len(self.sizes):
            self._shuffle(self.order); self.pos = self.stage = 0
            self.sizes = self._sizes(len(self.order))
            head = self.sizes[0]; swap_from = head
            for i in range(min(head, len(self.order))):
                if self.order[i] not in self.prev: continue
                while swap_from < len(self.order) and self.order[swap_from] in self.prev: swap_from += 1
                if swap_from >= len(self.order): break
                self.order[i], self.order[swap_from] = self.order[swap_from], self.order[i]; swap_from += 1
        take = self.sizes[self.stage]; self.stage += 1
        got = self.order[self.pos:self.pos + take]; self.pos += take; self.prev = set(got)
        return got
    def step(self, dt, beat_s, speed, drift, rgb):
        self.t += dt
        stride_s = beat_s * HB_STRIDE[speed]; decay_s = max(0.05, stride_s * 0.92)
        bi = int(self.t // stride_s)
        if bi != self.cur_bi:
            self.cur_bi = bi
            picked = []
            for pi in self._deal(): picked.extend(self.pairs[pi])
            ofs = _xs.uniform(-1.0, 1.0)
            for u in picked: self.hue_unit[u] = ofs; self.hsv[u] = None
            self.cluster = set(picked)
            for u in picked: self.active[u] = self.t
        h, s_, v = colorsys.rgb_to_hsv(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255)
        breathe = 0.5 + 0.5 * math.sin(2 * math.pi * self.t / 4.0)
        floor_frac = 0.15 + (0.35 - 0.15) * breathe
        hue_var = 0.03 + max(0.0, min(1.0, drift)) * (0.30 - 0.03)
        out = []
        for u in range(self.n):
            if self.hsv[u] is None: self.hsv[u] = (_hue_add(h, self.hue_unit[u] * hue_var), s_, v)
            uh, us, uv = self.hsv[u]
            bc = colorsys.hsv_to_rgb(uh, us, uv); ac = colorsys.hsv_to_rgb(_hue_add(uh, 0.5), us, uv)
            if u not in self.cluster:
                out.append((int(bc[0] * 255 * floor_frac), int(bc[1] * 255 * floor_frac), int(bc[2] * 255 * floor_frac))); continue
            vm, cm = hb_envelope(self.t - self.active[u], decay_s)
            x = floor_frac + (1.0 - floor_frac) * vm
            c = [(bc[k] + (ac[k] - bc[k]) * cm) * 255 for k in range(3)]
            out.append((int(c[0] * x), int(c[1] * x), int(c[2] * x)))
        return out


SPEED_SPLIT = table("SPEED_SPLIT")   # parts/21_scene_engine.py:143


class Split:
    """_split_loop, one row of bulbs (every slot weighs 10), steady state: begins fully primary and wipes back. Bulbs never sparkle."""
    def __init__(self, n):
        self.n = n; self.t = 0.0; self.init = False
        _xs.s = 0xC2B2AE35
    def _pick(self, prev_first):
        n = self.n
        tracks = [list(range(n)), list(range(n))[::-1]]
        if prev_first is not None:
            tracks = [t for t in tracks if t[0] != prev_first] or tracks
        return tracks[min(len(tracks) - 1, int(_xs.rnd01() * len(tracks)))]
    def step(self, dt, beat_tap, speed, drift, rgb):
        n = self.n; W = 10.0; w_total = W * n; period = 2.0 * w_total
        if not self.init:
            self.init = True
            self.track = self._pick(None)
            self.rv, self.gv, self.bv = rgb
            self.bulb_sec = {i: faded_complement(rgb) for i in range(n)}
            self.sec_base = {i: tuple(rgb) for i in range(n)}
            self.prim_of = {}; self.since = {}; self.was_sec = {i: False for i in range(n)}
            self.pos_f = w_total; self.prev_cyc = self.pos_f % period
        self.t += dt
        tier = 1 if n < 16 else 2 ** int(math.floor(math.log2(n / 8.0)))
        step_s = max(0.03, beat_tap * SPEED_SPLIT[speed] / tier)
        self.pos_f += dt / step_s
        cyc = self.pos_f % period
        if cyc < self.prev_cyc:
            self.rv, self.gv, self.bv = rgb
            self.prim_of.clear()
            self.track = self._pick(self.track[0])
            cyc = self.pos_f % period
        self.prev_cyc = cyc
        boundary = cyc if cyc <= w_total else period - cyc
        w_cum = [W * j for j in range(n)]
        import bisect
        b_int = min(max(bisect.bisect_right(w_cum, boundary) - 1, 0), n - 1)
        b_frac = (boundary - w_cum[b_int]) / W
        b_frac = 0.0 if b_frac < 0.0 else (1.0 if b_frac > 1.0 else b_frac)
        ramp_s = 4.0 * max(0.05, beat_tap)
        cur = (self.rv, self.gv, self.bv)
        out = [None] * n
        for j, idx in enumerate(self.track):
            sec_now = j > b_int
            if sec_now and not self.was_sec[idx]:
                self.since[idx] = self.t; self.sec_base[idx] = cur
            self.was_sec[idx] = sec_now
            if j < b_int:
                pr = self.prim_of.setdefault(idx, cur)
                remaining = w_total - w_cum[j]
                if remaining > 0:
                    frac = 1.0 - (cyc - w_cum[j]) / (2.0 * remaining)
                    m = max(pr)
                    if m > 0:
                        f = 0.0 if frac < 0.0 else (1.0 if frac > 1.0 else frac)
                        scale = ((Checkers.BRI_REF_MIN + (1.0 - Checkers.BRI_REF_MIN) * f) * 255.0) / m
                        out[idx] = tuple(int(c * scale) for c in pr)
                    else:
                        out[idx] = tuple(pr)
                else:
                    out[idx] = tuple(pr)
                self.bulb_sec[idx] = faded_complement(pr); self.sec_base[idx] = pr
                continue
            if j == b_int:
                if cyc <= w_total: self.prim_of[idx] = cur
                e = self.prim_of.get(idx, cur); s_ = self.bulb_sec[idx]
                out[idx] = tuple(int(s_[k] + (e[k] - s_[k]) * b_frac) for k in range(3))
                continue
            since = self.since.get(idx)
            if since is not None:
                age = self.t - since
                if age < ramp_s:
                    self.bulb_sec[idx] = faded_complement(self.sec_base[idx], value=0.15 + (0.40 - 0.15) * (age / ramp_s))
                else:
                    del self.since[idx]
            out[idx] = tuple(self.bulb_sec[idx])
        return out


def dts(n, dt, jitter):
    """First frame dt=0 (clock start), then steady frames; `jitter` mixes in a few slow frames."""
    out = [0.0]
    for i in range(1, n):
        out.append(dt * (3.0 if jitter and i % 17 == 0 else 1.0))
    return out


def main():
    cases = []
    colours = {"red": (255, 0, 0), "blue": (0, 0, 255), "amber": (255, 140, 0), "white": (255, 255, 255)}
    # Ocean: 4 speeds x colours, drift 0 and 0.5, with and without slow frames; 16 pars, 40 Hz, 30 s
    for speed in range(4):
        for cname in ("red", "blue", "amber", "white"):
            for drift in (0.0, 0.5):
                cases.append(("ocean", f"ocean_s{speed}_{cname}_d{int(drift*100)}", speed, drift, colours[cname], 0.5, 16,
                              dts(1200, 0.025, jitter=(speed % 2 == 1))))
    cases.append(("ocean", "ocean_s1_red_d0_beat0.4_n9", 1, 0.0, colours["red"], 0.4, 9, dts(800, 0.025, False)))
    cases.append(("ocean", "ocean_s1_blue_d100_n1", 1, 1.0, colours["blue"], 0.5, 1, dts(400, 0.025, False)))
    cases.append(("ocean", "ocean_wrap_s3", 3, 0.5, colours["amber"], 0.3, 16, dts(6000, 0.0125, False)))  # past the 20.0 wrap
    for speed in range(4):
        for cname in ("red", "blue", "white"):
            cases.append(("dim", f"dim_s{speed}_{cname}", speed, 0.0, colours[cname], 0.5, 1,
                          dts(1500, 0.025, jitter=(speed == 2))))
    cases.append(("dim", "dim_dark_colour", 1, 0.0, (3, 2, 1), 0.5, 1, dts(300, 0.025, False)))   # the max(1, ...) floor
    for nm, c in (("green", (0, 255, 0)), ("yellow", (255, 255, 0)), ("purple", (128, 0, 128)), ("navy", (0, 0, 128)),
                  ("pink", (255, 80, 160)), ("teal", (0, 160, 140)), ("black", (0, 0, 0)), ("dimred", (60, 0, 0))):
        cases.append(("dim", f"dim_{nm}", 1, 0.0, c, 0.5, 1, dts(120, 0.025, False)))   # the hue boost, per colour
    cases.append(("dim", "dim_wrap_s3", 3, 0.0, colours["amber"], 0.3, 1, dts(5000, 0.0125, False)))  # past phase wrap

    for speed in range(4):
        for cname in ("red", "blue", "amber", "white"):
            cases.append(("checkers", f"checkers_s{speed}_{cname}", speed, 0.0, colours[cname], 0.5, 16, dts(1500, 0.025, jitter=(speed % 2 == 1))))
    cases.append(("checkers", "checkers_s2_amber_beat0.3_n7", 2, 0.0, colours["amber"], 0.3, 7, dts(2400, 0.0125, False)))
    cases.append(("checkers", "checkers_s0_dark_n2", 0, 0.0, (3, 2, 1), 0.5, 2, dts(600, 0.025, False)))

    for speed in range(4):
        for cname in ("red", "amber", "white"):
            cases.append(("disco", f"disco_s{speed}_{cname}", speed, 0.5, colours[cname], 0.5, 16, dts(2400, 0.025, jitter=(speed % 2 == 1))))
    cases.append(("disco", "disco_s1_blue_d0_n9", 1, 0.0, colours["blue"], 0.4, 9, dts(1600, 0.025, False)))
    cases.append(("disco", "disco_s3_amber_d100_n32", 3, 1.0, colours["amber"], 0.5, 32, dts(2400, 0.025, False)))   # per_tick 2
    cases.append(("disco", "disco_s0_red_n1", 0, 0.3, colours["red"], 0.5, 1, dts(1200, 0.025, False)))
    for speed in range(4):
        for drift in (0.0, 0.5, 1.0):
            cases.append(("strobe", f"strobe_s{speed}_d{int(drift*100)}", speed, drift, colours["amber"], 0.5, 1, dts(1200, 0.0125, jitter=(speed % 2 == 0))))
    cases.append(("strobe", "strobe_s3_white_d100", 3, 1.0, colours["white"], 0.3, 1, dts(800, 0.0125, False)))   # half-period floor 30 ms
    cases.append(("strobe", "strobe_s2_blue_d50_beat0.3", 2, 0.5, colours["blue"], 0.3, 1, dts(1000, 0.0125, False)))

    for speed in range(4):
        for cname in ("red", "amber", "white"):
            cases.append(("layers", f"layers_s{speed}_{cname}", speed, 0.5, colours[cname], 0.5, 16, dts(3000, 0.05, jitter=(speed % 2 == 1))))
            cases.append(("core", f"core_s{speed}_{cname}", speed, 0.5, colours[cname], 0.5, 16, dts(2000, 0.025, jitter=(speed % 2 == 1))))
            cases.append(("heartbeat", f"heartbeat_s{speed}_{cname}", speed, 0.5, colours[cname], 0.5, 16, dts(3000, 0.025, jitter=(speed % 2 == 1))))
            cases.append(("split", f"split_s{speed}_{cname}", speed, 0.0, colours[cname], 0.5, 16, dts(6000, 0.05, jitter=(speed % 2 == 1))))
    cases.append(("layers", "layers_blue_d0_n9", 1, 0.0, colours["blue"], 0.4, 9, dts(3000, 0.05, False)))
    cases.append(("core", "core_blue_d100_n9", 2, 1.0, colours["blue"], 0.4, 9, dts(1500, 0.025, False)))
    cases.append(("heartbeat", "heartbeat_blue_d0_n9", 1, 0.0, colours["blue"], 0.4, 9, dts(3000, 0.025, False)))   # lone middle light
    cases.append(("heartbeat", "heartbeat_n1", 2, 0.3, colours["red"], 0.5, 1, dts(600, 0.025, False)))
    cases.append(("heartbeat", "heartbeat_n32_amber_d100", 3, 1.0, colours["amber"], 0.5, 32, dts(2400, 0.025, False)))
    cases.append(("split", "split_blue_n9", 1, 0.0, colours["blue"], 0.4, 9, dts(4000, 0.025, False)))
    cases.append(("split", "split_n2", 3, 0.0, colours["red"], 0.5, 2, dts(1500, 0.025, False)))
    cases.append(("split", "split_n1", 3, 0.0, colours["red"], 0.5, 1, dts(600, 0.025, False)))
    cases.append(("split", "split_n32_s3", 3, 0.0, colours["amber"], 0.5, 32, dts(6000, 0.0125, False)))

    here = os.path.dirname(os.path.abspath(__file__))
    sha = lambda p: hashlib.sha1(open(p, "rb").read()).hexdigest()[:12]
    with open(os.path.join(here, "vectors.txt"), "w") as f:
        f.write(f"# golden vectors, made by gen_vectors.py from stage_lighting (git {os.popen('git -C '+SL+' rev-parse --short HEAD').read().strip()})\n")
        f.write(f"# sha1 12_ocean_and_segments.py {sha(OCEAN_SRC)}\n# sha1 16_engine_set_scene.py {sha(SCENE_SRC)}\n# sha1 17_engine_brightness_crossfade.py {sha(DIM_SRC)}\n")
        # every other Stage Lighting file a transcribed scene copies from (native/SCENE_SOURCES.md); check_vectors.sh reads these
        for extra in ("14_engine_strips_field.py", "18_engine_hb_pulse.py", "19_engine_core_siren.py", "21_scene_engine.py"):
            f.write(f"# sha1 {extra} {sha(os.path.join(SL, 'parts', extra))}\n")
        f.write("# case <scene> <name> <speed> <drift> <r> <g> <b> <beat_s> <n> <frames>;  then per frame either `dt` alone (step only) or `dt r0 g0 b0 r1 g1 b1 ...` (step, then check)\n")
        total = 0
        for scene, name, speed, drift, rgb, beat_s, n, steps in cases:
            f.write(f"case {scene} {name} {speed} {drift} {rgb[0]} {rgb[1]} {rgb[2]} {beat_s} {n} {len(steps)}\n")
            st = {"ocean": lambda: Ocean(n), "checkers": lambda: Checkers(n), "disco": lambda: Disco(n), "strobe": lambda: Strobe(), "layers": lambda: Layers(n), "core": lambda: Core(n), "heartbeat": lambda: Heartbeat(n), "split": lambda: Split(n)}.get(scene, Dim)()
            for k, dt in enumerate(steps):
                out = st.step(dt, beat_s, speed, drift, rgb) if scene in ("ocean", "disco", "strobe", "layers", "core", "heartbeat", "split") else st.step(dt, beat_s, speed, rgb)
                if k < 10 or k % 8 == 0 or k == len(steps) - 1:   # every frame is stepped; only checkpoints are written
                    f.write(repr(dt) + " " + " ".join(f"{c[0]} {c[1]} {c[2]}" for c in out) + "\n")
                    total += 1
                else:
                    f.write(repr(dt) + "\n")
    print(f"{len(cases)} cases, {total} checked frames -> vectors.txt")

if __name__ == "__main__":
    main()
