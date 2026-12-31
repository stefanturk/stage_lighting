#!/usr/bin/env python3
"""Golden vectors for the scenes on a map of 1 to 4 rows with empty places.

Every row, column, zone, band and track rule is the REAL Stage Lighting code: the methods are cut out of its source and run on a
small stand-in engine (Geo). The per-frame maths is transcribed here like in gen_vectors.py (whose helpers this reuses).
Usage: gen_map_vectors.py [path to stage_lighting]  ->  writes map_vectors.txt"""
import colorsys, hashlib, math, os, sys
import gen_vectors as G

PARTS = os.path.join(G.SL, "parts")
src = lambda f: open(os.path.join(PARTS, f)).read()
S13, S14, S17, S18, S19, S21 = (src(f) for f in ("13_engine_glide_intro.py", "14_engine_strips_field.py",
    "17_engine_brightness_crossfade.py", "18_engine_hb_pulse.py", "19_engine_core_siren.py", "21_scene_engine.py"))
xs = G._xs


class _Rand:                                  # random.choice on the stream the C++ uses
    @staticmethod
    def choice(a): return a[min(len(a) - 1, int(xs.rnd01() * len(a)))]


ns = {"math": math, "random": _Rand, "colorsys": colorsys}
for line in S21.splitlines():                 # SLOT_* names and the three sets
    if line.startswith(("SLOT_", "FRONT_SIDE_SLOTS", "BACK_SIDE_SLOTS", "STAGE_SLOTS")): exec(line, ns)


def _method(s, name):
    code = G._grab(s, name)
    if name == "_center_slice": code = "@staticmethod\n" + code
    return "\n".join("    " + l for l in code.splitlines())


body = "class Geo:\n    _strip_indices = ()\n    row_variant = 'audience'\n    grid_cols = 0\n    _per_seg_cell_slot = {}\n    _slot_seg_pos = {}\n    _seg_disabled = {}\n"
for s, names in ((S13, ["_two_rows", "_multi_row", "_row_slots", "_cols", "_rows"]),
                 (S14, ["_cell", "_rows_for", "_stage_rows", "_front", "_back", "_live", "_center_slice", "_center_width", "_center",
                        "_slot_zone", "_left", "_right", "_rows_slots", "_field_extents", "_field_u_map"]),
                 (S17, ["_split_corner_track"]), (S18, ["_row_bands"]), (S19, ["_hold_units"])):
    for n in names: body += _method(s, n) + "\n"
exec(body, ns)


class Geo(ns["Geo"]):
    def __init__(self, n, rows, holes):
        self.light_map = [None if i in holes else "dmx:%d" % i for i in range(n)]
        self.row_layout = rows
        self._slots = [(i, 0) for i in range(n)]
        self._slot_xy = [self._cell(i) for i in range(n)]
    def _n(self): return len(self.light_map)
    def _n_geom(self): return len(self.light_map)
    def _n_slots(self): return len(self.light_map)
    def live(self): return [i for i, ip in enumerate(self.light_map) if ip is not None]


class Ocean(G.Ocean):
    def __init__(self, geo):
        super().__init__(geo._n()); self.geo = geo; self.v_ema = {}
        self.xy = geo._slot_xy; self.umap = geo._field_u_map()
        self.min_x, self.min_y, self.max_x, self.max_y = geo._field_extents()[:4]
    def step(self, dt, beat_s, speed, drift, rgb):
        N = G.ns; bs = beat_s * G.SPEED_BEATS[speed]; chop = G.WAVE_CHOP[speed]
        self.wave_t = (self.wave_t + dt / bs) % 20.0
        self.hue_t = (self.hue_t + dt / (bs * N["OCEAN_HUE_TIME_SCALE"])) % 20.0
        self.dark_t = (self.dark_t + dt / (bs * N["OCEAN_DARK_TIME_SCALE"])) % 20.0
        ripple = N["ocean_ripple_span"](drift)
        cs = N["ocean_dark_centres"](self.dark_t, (self.min_x, self.min_y, self.max_x, self.max_y), self.dark_n, self.margin)
        h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
        sr = self.geo._rows_slots(); out = [(0, 0, 0)] * self.n
        for ri, row in enumerate(sr):
            for si, slot in enumerate(row):
                if self.geo._multi_row(): hh = G.wave(ri / max(len(sr) - 1, 1), self.wave_t, chop)
                else:
                    stagger = (si / max(len(row) - 1, 1) - 0.5) * 0.08
                    hh = G.wave((0.85 if ri == len(sr) - 1 else 0.15) + stagger, self.wave_t, chop)
                hue = N["ocean_hue_at"](h, self.umap[slot], ripple, self.hue_t)
                dark = N["ocean_dark_mask"](self.xy[slot][0], self.xy[slot][1], cs, N["OCEAN_DARK_RADIUS"])
                c = colorsys.hsv_to_rgb(hue, s, v * self.slot_v(slot, hh, dt) * dark)
                out[slot] = tuple(int(q * 255) for q in c)
        return out


class Checkers(G.Checkers):
    def __init__(self, geo): super().__init__(2); self.geo = geo
    def step(self, dt, beat_s, speed, drift, rgb):
        a, b = super().step(dt, beat_s, speed, rgb)     # what an even and an odd light show now
        g = self.geo; out = [(0, 0, 0)] * g._n()
        if g._multi_row(): side = {i: (g._cell(i)[0] + g._cell(i)[1]) % 2 for i in g.live()}
        else: side = {i: k % 2 for k, i in enumerate([d for d in g._back() + g._front() if g.light_map[d] is not None])}
        for i, p in side.items(): out[i] = b if p else a
        return out


class Disco(G.Disco):                          # only live places take a turn, so run it on them and spread the result out
    def __init__(self, geo): self.geo = geo; self.lv = geo.live(); super().__init__(len(self.lv))
    def step(self, *a):
        out = [(0, 0, 0)] * self.geo._n()
        for i, c in zip(self.lv, super().step(*a)): out[i] = c
        return out


class Layers:
    def __init__(self, geo):
        self.n = geo._n(); self.t = self.ph = 0.0; self.units = geo._hold_units(); bands = geo._row_bands(self.units)
        fi = next((q for q, (_m, f) in enumerate(bands) if f), len(bands) - 1)
        self.dist = {i: abs(q - fi) for q, (m, _f) in enumerate(bands) for i in m}
    def step(self, dt, beat_s, speed, drift, rgb):
        self.t += dt; self.ph += dt / (beat_s * G.SPEED_WAVE[speed] * 2.0); beats = self.t / beat_s
        h, sat = G.hold_hue(rgb, self.t, drift, 32.0)
        cols = (G.hue_rgb(h, sat, 1.0), G.hue_rgb(G._hue_add(h, 0.5), sat, 1.0)); out = [(0, 0, 0)] * self.n
        for i, (sl, x, _row) in enumerate(self.units):
            d = self.dist[i]; local = beats - d * 1.0; swaps = math.floor(local / 16.0); into = (local - swaps * 16.0) / 6.0
            new, old = cols[(d + swaps) % 2], cols[(d + swaps + 1) % 2]; way = 1 if d % 2 == 0 else -1
            w = 0.5 + 0.5 * math.sin(2 * math.pi * (x * 1.2 - way * self.ph))
            out[sl[0]] = G.crossfade_rgb(old, new, G.smooth(into), 0.45 + (1.0 - 0.45) * w)
        return out


class Core:
    def __init__(self, geo):
        self.n = geo._n(); self.t = 0.0; units = self.units = geo._hold_units(); bands = geo._row_bands(units)
        stage = set(geo._slot_zone(ns["SLOT_STAGE_BACK"])) | set(geo._slot_zone(ns["SLOT_STAGE_FRONT"])) if geo._multi_row() else set()
        mid = [q for q, (m, _f) in enumerate(bands) if any(units[i][0][0] in stage for i in m)]; out = self.out = {}
        if mid and len(mid) < len(bands):        # from here to the end of __init__: copied from _core_loop
            for q, (m, _f) in enumerate(bands):
                for i in m: out[i] = min(abs(q - k) for k in mid)
            xs_ = sorted(set(round(x, 6) for _sl, x, _row in units))
            if len(xs_) >= 3:
                for i, (_sl, x, _row) in enumerate(units):
                    if out[i] == 0 and round(x, 6) in (xs_[0], xs_[-1]): out[i] = 1
        else:
            for i, (_sl, x, _row) in enumerate(units):
                e = abs(x - 0.5); out[i] = 0 if e < 0.25 else (1 if e < 0.375 else 2)
    def step(self, dt, beat_s, speed, drift, rgb):
        self.t += dt; f = ((self.t / beat_s) / G.SPEED_BEATS[speed]) % 1.0; h, sat = G.hold_hue(rgb, self.t, drift, 32.0)
        core = G.hue_rgb(h, sat, 1.0); outer = G.hue_rgb(G._hue_add(h, 0.5), sat, 1.0); res = [(0, 0, 0)] * self.n
        for i, (sl, _x, _row) in enumerate(self.units):
            d = self.out[i]
            if d == 0: res[sl[0]] = G.hue_rgb(h, sat, 0.9 + 0.1 * G.swell(f)); continue
            w = G.swell(f - 0.15 * (d - 1)); res[sl[0]] = G.crossfade_rgb(outer, core, w, 0.8 + (1.0 - 0.8) * w)
        return res


class Heartbeat(G.Heartbeat):                 # runs on the live lights, with pairs made inside each row as in mirror_pairs
    def __init__(self, geo):
        self.geo = geo; self.lv = lv = geo.live(); super().__init__(len(lv))
        xs.s = 0x68E31DA4; self.hue_unit = [xs.uniform(-1.0, 1.0) for _ in lv]
        where = {sl[0]: (x, row) for sl, x, row in geo._hold_units()}; rows = {}
        for u, cell in enumerate(lv): x, row = where[cell]; rows.setdefault(row, []).append((x, u))
        self.pairs = []
        for row in rows.values():
            row.sort(); lo, hi = 0, len(row) - 1
            while lo < hi: self.pairs.append((row[lo][1], row[hi][1])); lo += 1; hi -= 1
            if lo == hi: self.pairs.append((row[lo][1],))
        self.order = list(range(len(self.pairs))); self._shuffle(self.order); self.sizes = self._sizes(len(self.pairs))
    def step(self, *a):
        out = [(0, 0, 0)] * self.geo._n()
        for i, c in zip(self.lv, super().step(*a)): out[i] = c
        return out


class Split(G.Split):
    def __init__(self, geo): self.geo = geo; super().__init__(geo._n())
    def _pick(self, prev_first): return self.geo._split_corner_track(None if prev_first is None else [prev_first])


class Everywhere:
    """_everywhere_thread: the zones are the real methods, get_indices and the timing are transcribed."""
    SPEED = G.table("SPEED_EVERYWHERE")
    def __init__(self, geo):
        self.g = geo; self.t = None
        self.cycle = ['left', 'right', 'front', 'back', 'center', 'right', 'left', 'back', 'front', 'center'] if geo._back() else \
                     ['left', 'right', 'front', 'center', 'right', 'left', 'front', 'center']
    def idx(self, loc):
        g = self.g; L = g._live
        return set({'front': lambda: L(g._front()) or L(g._back()) or g._front(), 'back': lambda: L(g._back()) or L(g._front()) or g._front(),
                    'left': lambda: L(g._left()) or L(g._right()) or g._left(), 'right': lambda: L(g._right()) or L(g._left()) or g._right(),
                    'center': lambda: L(g._center()) or g._center()}[loc]())
    @staticmethod
    def hi(c):
        m = max(c); return tuple(int(q * (255.0 / m)) for q in c) if m > 0 else (255, 196, 137)
    def step(self, dt, beat_s, speed, drift, rgb):
        dim = lambda c: tuple(int(q * 0.04) for q in c); iv = max(0.05, beat_s * self.SPEED[speed])
        if self.t is None:
            self.t = self.t0 = 0.0; self.seq = 1; self.held = rgb; self.fl = self.hi(rgb); self.cur = self.idx(self.cycle[0]); self.last = 0
            self.cell = [self.fl if i in self.cur else dim(rgb) for i in range(self.g._n())]
        else: self.t += dt
        tick = int(self.t // iv); since = self.t - self.t0; p = self.held
        if since < 0.1:
            e = since / 0.1; e = e * e * (3 - 2 * e); p = tuple(int(self.fl[k] + (self.held[k] - self.fl[k]) * e) for k in range(3))
        for i in self.cur: self.cell[i] = p
        if tick != self.last:
            self.last = tick; nxt = self.idx(self.cycle[self.seq % len(self.cycle)]); self.seq += 1; d = dim(self.held)
            self.held = rgb; self.fl = self.hi(rgb); self.t0 = self.t
            for i in nxt: self.cell[i] = self.fl
            for i in self.cur - nxt: self.cell[i] = d
            self.cur = nxt
        return list(self.cell)


MAPS = [("2x4", 8, 2, ()), ("2x8hole", 16, 2, (3, 9)), ("3x5", 15, 3, ()), ("3x6tail", 18, 3, (16, 17)), ("4x4", 16, 4, ()),
        ("4x8", 32, 4, ()), ("4x5noaud", 20, 4, (15, 16, 17, 18, 19)), ("3x4nofront", 12, 3, (4, 5, 6, 7)), ("3x11", 33, 3, (32,)),
        ("4x3side", 12, 4, (0, 3, 6, 9)), ("1x8hole", 8, 1, (0, 4)), ("2x3backempty", 6, 2, (0, 1, 2)), ("3x1", 3, 3, ()), ("4x12", 48, 4, tuple(range(1, 48, 3)))]
SCENES = [("ocean", Ocean, 400, .025), ("checkers", Checkers, 400, .05), ("disco", Disco, 700, .025), ("layers", Layers, 900, .05), ("core", Core, 400, .05),
          ("heartbeat", Heartbeat, 900, .05), ("split", Split, 3000, .1), ("everywhere", Everywhere, 500, .05)]
COLS = [(255, 140, 0), (0, 60, 255), (255, 255, 255)]


def main():
    here = os.path.dirname(os.path.abspath(__file__)); total = cases = 0
    with open(os.path.join(here, "map_vectors.txt"), "w") as f:
        f.write("# map vectors, made by gen_map_vectors.py; row and zone rules are Stage Lighting's own code\n")
        for fn in ("13_engine_glide_intro.py", "14_engine_strips_field.py", "17_engine_brightness_crossfade.py", "18_engine_hb_pulse.py", "19_engine_core_siren.py", "21_scene_engine.py"):
            f.write(f"# sha1 {fn} {hashlib.sha1(open(os.path.join(PARTS, fn), 'rb').read()).hexdigest()[:12]}\n")
        for mi, (mname, n, rows, holes) in enumerate(MAPS):
            for si, (sname, cls, frames, dt) in enumerate(SCENES):
                speed = (mi + si) % 4; drift = (0.0, 0.5, 1.0)[(mi + 2 * si) % 3]; rgb = COLS[(mi + si) % 3]; beat = (0.5, 0.4)[mi % 2]
                if sname == "checkers" and rows == 1 and holes and holes[0] == 0: pass
                st = cls(Geo(n, rows, set(holes))); cases += 1
                f.write(f"case {sname} {sname}_{mname} {speed} {drift} {rgb[0]} {rgb[1]} {rgb[2]} {beat} {n} {frames} {rows} {' '.join(map(str, holes))}\n")
                for k in range(frames):
                    d = dt if k else 0.0; out = st.step(d, beat, speed, drift, rgb)
                    if k < 4 or k % 25 == 0 or k == frames - 1:
                        f.write(repr(d) + " " + " ".join("%d %d %d" % tuple(c) for c in out) + "\n"); total += 1
                    else: f.write(repr(d) + "\n")
    print(f"{cases} cases, {total} checked frames -> map_vectors.txt")


if __name__ == "__main__":
    main()
