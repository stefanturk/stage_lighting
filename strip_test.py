#!/usr/bin/env python3
"""Direct-to-strip protocol experiments for the H618F (Venue A Strip).

Talks straight to the strip over LAN (no server involved). Each phase is one
invocation so Claude can run them one at a time while the owner watches the strip.

  python3 strip_test.py baseline       # colorwc R->G->B, 1s apart (should be instant)
  python3 strip_test.py fifo           # burst 60 ptReal seg-toggles, then GREEN marker
  python3 strip_test.py jump           # 40-opcode burst, then immediate colorwc WHITE
  python3 strip_test.py razer-static   # enable razer, show RED/WHITE/BLUE thirds 5s
  python3 strip_test.py razer-motion   # razer rainbow scroll 20 FPS x 10s
  python3 strip_test.py razer-stress   # razer rainbow scroll 40 FPS x 10s
  python3 strip_test.py razer-stop     # razer all-dark frame (instant?) + deactivate
  python3 strip_test.py restore        # deactivate razer + colorwc warm white

  Pattern prototypes (raw hardware, ~30 FPS, ~10s each — pick favorites to build scenes around):
  python3 strip_test.py comet          # single bouncing dot with a decaying tail
  python3 strip_test.py fireworks      # several random comets, randomized tail hues
  python3 strip_test.py sparkle        # breathing band, soft grow/shrink edges
  python3 strip_test.py ocean          # multi-component traveling brightness wave
  python3 strip_test.py split          # primary color wipes in and recedes, continuously

  Smoothness A/B demos (old in-app look, faithfully replicated, vs new smooth target):
  python3 strip_test.py rainbow-old    # today's in-app Rainbow on the strip, warts and all
  python3 strip_test.py rainbow-new    # smooth target: drift-gated scroll + gamma swell
  python3 strip_test.py rainbow-ab     # old 10s -> dark beat -> new 10s, back to back
  python3 strip_test.py sparkle-old    # today's in-app Sparkle band, warts and all
  python3 strip_test.py sparkle-new    # smooth target: gamma edges + drift hue shimmer
  python3 strip_test.py sparkle-ab     # old 10s -> dark beat -> new 10s, back to back
  python3 strip_test.py ocean-old      # today's in-app Ocean wave, warts and all
  python3 strip_test.py ocean-new      # smooth target: float wave + gamma swell
  python3 strip_test.py ocean-ab       # old 10s -> dark beat -> new 10s, back to back
  python3 strip_test.py chase-old      # today's in-app Chase strip blobs, warts and all
  python3 strip_test.py chase-new      # smooth target: smoothstep blobs + drift hue
  python3 strip_test.py chase-ab       # old 10s -> dark beat -> new 10s, back to back
  python3 strip_test.py fireworks-old  # today's in-app Fireworks comets, warts and all
  python3 strip_test.py fireworks-new  # smooth target: long gamma tails + drift hue
  python3 strip_test.py fireworks-ab   # old 10s -> dark beat -> new 10s, back to back
  Knobs for the -new/-ab phases: --rspeed 0..3 (Slow..Ultra), --drift 0..1, --bri lo,hi

  --header 0xFA|0x0E|0x20   razer header variant (default 0xFA = LedFx pre_dreams)
  --ip 192.168.68.55        strip address (DHCP moves it; default below is last-known)
"""
import base64
import colorsys
import json
import math
import random
import socket
import sys
import time

IP = "192.168.68.56"   # H618F strip — DHCP moves it; override with --ip if unreachable
PORT = 4003
N = 15  # segments

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def send_json(obj):
    sock.sendto(json.dumps(obj).encode(), (IP, PORT))


def colorwc(r, g, b):
    send_json({"msg": {"cmd": "colorwc", "data": {
        "color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0}}})


def brightness(v=100):
    send_json({"msg": {"cmd": "brightness", "data": {"value": v}}})


# ── ptReal (the BLE-tunnel lane the server currently uses) ──────────────────
def _finish(b):
    c = 0
    for x in b:
        c ^= x
    return bytes(list(b) + [0] * (19 - len(b)) + [c])


def seg_packet(r, g, b, segs):
    m = 0
    for s in segs:
        m |= 1 << (s - 1)
    return _finish([0x33, 0x05, 0x15, 0x01, int(r), int(g), int(b),
                    0, 0, 0, 0, 0] + list(m.to_bytes(7, "little")))


def pt_real(cmds):
    send_json({"msg": {"cmd": "ptReal", "data": {
        "command": [base64.b64encode(c).decode() for c in cmds]}}})


# ── razer (the streaming lane) ───────────────────────────────────────────────
HDR2 = 0xFA  # 0xFA pre_dreams / 0x0E razer chroma / 0x20 govee desktop


def razer_on():
    send_json({"msg": {"cmd": "razer", "data": {"pt": "uwABsQEK"}}})  # BB 00 01 B1 01 0A


def razer_off():
    send_json({"msg": {"cmd": "razer", "data": {"pt": "uwABsQAL"}}})  # BB 00 01 B1 00 0B


def razer_frame(colors):
    """colors: list of (r,g,b), one per segment — the WHOLE strip in one packet."""
    flat = []
    for (r, g, b) in colors:
        flat += [int(r) & 0xFF, int(g) & 0xFF, int(b) & 0xFF]
    pkt = [0xBB, 0x00, HDR2, 0xB0, 0x00, len(colors)] + flat
    c = 0
    for x in pkt:
        c ^= x
    pkt.append(c)
    send_json({"msg": {"cmd": "razer", "data": {"pt": base64.b64encode(bytes(pkt)).decode()}}})


def rainbow(offset):
    return [tuple(int(v * 255) for v in colorsys.hsv_to_rgb((i / N + offset) % 1.0, 1.0, 1.0))
            for i in range(N)]


# ── Extra pattern prototypes — raw hardware demos to pick favorites from ────────────────────
HEAD = (255, 255, 255)
TAIL = (255, 60, 0)


def _mix(a, b, f):
    return tuple(int(a[i] + (b[i] - a[i]) * f) for i in range(3))


def _splat(cols, pos, direction, head_col, tail_col, tail_len=6, decay=0.55):
    """Max-blend a comet (head + decaying, anti-aliased tail) onto `cols` in place."""
    for k in range(tail_len + 1):
        p = pos - direction * k
        s0 = int(p // 1)
        frac = p - s0
        base = 1.0 if k == 0 else decay ** k
        col = head_col if k == 0 else tail_col
        for s, w in ((s0, 1 - frac), (s0 + 1, frac)):
            if 0 <= s < N:
                v = base * w
                cols[s] = tuple(max(cols[s][i], int(col[i] * v)) for i in range(3))


def comet_frame(pos, direction=1):
    cols = [(0, 0, 0)] * N
    _splat(cols, pos, direction, HEAD, TAIL)
    return cols


class Fireworks:
    """Several short comets flying in random directions with randomized tail hues — the raw
    hardware version of the app's _fireworks_strips rewrite."""

    def __init__(self):
        self.comets = []
        self.next_spawn = 0.0

    def frame(self, t, dt, spawn_rate=1.6, max_comets=6):
        while self.next_spawn <= t and len(self.comets) < max_comets:
            hue = random.random()
            tr, tg, tb = (int(v * 255) for v in colorsys.hsv_to_rgb(hue, 1.0, 1.0))
            self.comets.append({
                "pos": random.uniform(0, N - 1),
                "dir": random.choice((1, -1)),
                "speed": random.uniform(4.0, 9.0),
                "tail": (tr, tg, tb),
            })
            self.next_spawn = t + random.expovariate(spawn_rate)
        alive = []
        for c in self.comets:
            c["pos"] += c["dir"] * c["speed"] * dt
            if -7 <= c["pos"] <= N - 1 + 7:
                alive.append(c)
        self.comets = alive
        cols = [(0, 0, 0)] * N
        for c in self.comets:
            _splat(cols, c["pos"], c["dir"], HEAD, c["tail"])
        return cols


def sparkle_frame(t, period=3.0):
    """Breathing band: grows/shrinks with soft edges, in a fixed accent color."""
    lo, hi = (30, 10, 60), (255, 60, 255)
    frac = (t % period) / period
    tri = frac * 2 if frac < 0.5 else 2 - frac * 2   # 0->1->0 triangle
    size = tri * (N * 0.6)
    center = N / 2.0
    edge_w = 2.0
    cols = []
    for i in range(N):
        d = abs(i - center)
        if d > size:
            cols.append(lo)
        else:
            e = max(0.0, min(1.0, min(d, size - d) / edge_w))
            cols.append(_mix(lo, hi, e))
    return cols


def ocean_frame(t):
    """Multi-component traveling brightness wave in a blue-teal, same shape as the reworked Ocean."""
    base = (20, 140, 255)
    cols = []
    for i in range(N):
        x = i / max(N - 1, 1)
        h = 0.55 * math.sin(2 * math.pi * (1.0 * x - 0.6 * t))
        h += 0.30 * math.sin(2 * math.pi * (1.8 * x - 1.05 * t) + 1.7)
        h += 0.15 * math.sin(2 * math.pi * (3.1 * x - 0.35 * t) + 4.1)
        v = 0.30 + 0.70 * (0.5 + 0.5 * h)
        cols.append(tuple(int(c * v) for c in base))
    return cols


# ── Rainbow A/B: old in-app look vs new smooth target ───────────────────────
def rainbow_old_frame(t):
    """Faithful replication of today's in-app _rainbow_loop strip output at default settings
    (speed button 1, drift 0.5, brightness thumbs at rest, red primary) — including the
    _bri_apply(strip=True) window that remaps the scene's 0.30..1.0 band onto 0..1.0, which
    is what crushes the dim side of the roaming wave to full black with coarse int steps."""
    start_h = 0.0                       # red primary
    variation = 0.1 + 0.5 * 0.4         # drift knob at its 0.5 default -> ±0.3 hue swing
    phase = (t / 40.0) % 1.0            # SPEED_RAINBOW[1] hue cycle
    fr = (t / 14.0) % 2.0               # WAVE_ROAM_S[1] triangle roam
    wp = fr if fr <= 1.0 else 2.0 - fr
    cols = []
    for j in range(N):
        x = j / (N - 1)
        hue = (start_h + variation * math.sin(2 * math.pi * (x + phase))) % 1.0
        rv, gv, bv = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        wb = max(0.0, math.cos(math.pi * min(abs(x - wp), 0.5) * 2))
        value = 0.30 + 0.70 * wb
        r_, g_, b_ = int(rv * 255 * value), int(gv * 255 * value), int(bv * 255 * value)
        # _bri_apply(strip=True) at default thumbs: window (v-0.30)/0.70, floor -> true black
        m = max(r_, g_, b_)
        norm = max(0.0, min(1.0, (m / 255.0 - 0.30) / 0.70))
        if m == 0 or norm <= 0.001:
            cols.append((0, 0, 0))
        else:
            s = norm * 255.0 / m
            cols.append((int(r_ * s), int(g_ * s), int(b_ * s)))
    return cols


SPEED_RAINBOW = [60.0, 40.0, 20.0, 10.0]   # Slow / Med / Fast / Ultra — hue cycle seconds (as in app)
WAVE_ROAM_S   = [24.0, 14.0, 8.0, 4.0]     # matching swell roam seconds (as in app)


def rainbow_new_frame(t, speed=1, drift=0.5, bri_lo=0.0, bri_hi=1.0, start_h=0.0):
    """Smooth target Rainbow, parametrized on the app's live controls so it imports cleanly:
    - speed button (0=Slow .. 3=Ultra) -> hue cycle rate AND swell roam rate (same tables as app)
    - color drift knob (0..1) -> hue range: ±(0.1 + 0.4*drift) around the primary, same as app
    - brightness thumbs -> the swell's EXACT output floor/ceiling (default 0%..100%);
      gamma shapes only the CURVE between them, so the endpoints map 1:1 when ported.
    Float math end-to-end — the dim side breathes down smoothly instead of stepping to black."""
    variation = 0.1 + drift * 0.4
    phase = (t / SPEED_RAINBOW[speed]) % 1.0
    fr = (t / WAVE_ROAM_S[speed]) % 2.0
    wp = fr if fr <= 1.0 else 2.0 - fr
    cols = []
    for j in range(N):
        x = j / (N - 1)
        hue = (start_h + variation * math.sin(2 * math.pi * (x + phase))) % 1.0
        rv, gv, bv = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        d = min(abs(x - wp) / 0.75, 1.0)
        wb = 0.5 + 0.5 * math.cos(math.pi * d)   # soft full-width cosine swell, no hard edge
        v = bri_lo + (bri_hi - bri_lo) * (wb ** 2.0)
        cols.append((int(rv * 255 * v + 0.5), int(gv * 255 * v + 0.5), int(bv * 255 * v + 0.5)))
    return cols


def _play(frame_fn, dur, fps=30):
    """Steady single-clock playback — the new delivery model."""
    t0 = time.time()
    while True:
        t = time.time() - t0
        if t >= dur:
            break
        razer_frame(frame_fn(t))
        time.sleep(1 / fps)


def _play_old_pipeline(frame_fn, dur):
    """Replays the server's delivery chain: the scene renders on its own 24 Hz grid and the
    strip flush loop samples the LATEST frame on an independent 20 Hz grid (sample-and-hold),
    so frames get doubled/dropped irregularly — the judder the app adds on top of the math."""
    t0 = time.time()
    frame = frame_fn(0.0)
    next_render = 0.0
    next_send = 0.0
    while True:
        t = time.time() - t0
        if t >= dur:
            break
        if t >= next_render:
            frame = frame_fn(next_render)
            next_render += 1 / 24
        if t >= next_send:
            razer_frame(frame)
            next_send += 1 / 20
        time.sleep(0.002)


# ── Sparkle A/B: old in-app look vs new smooth target ───────────────────────
SPEED_SPARKLE = [12.0, 6.0, 3.0, 1.5]   # Slow / Med / Fast / Ultra (as in app)
N_DEVICES = 9                            # rig device count — the app paces the band off this


def _strip_window(r, g, b):
    """The app's _bri_apply(strip=True) at default thumbs: remaps the 30%..100% authored
    band onto 0..100% — 30% floors crush to true black, everything comes out as coarse ints."""
    m = max(r, g, b)
    norm = max(0.0, min(1.0, (m / 255.0 - 0.30) / 0.70))
    if m == 0 or norm <= 0.001:
        return (0, 0, 0)
    s = norm * 255.0 / m
    return (int(r * s), int(g * s), int(b * s))


class _Band:
    """The in-app breathing band state: head grows to 70% of the ring, then the tail chases
    it down to 30%, forever — continuous floats, wrapping around the strip."""

    def __init__(self, speed):
        self.head = 0.0
        self.tail = 0.0
        self.brightening = True
        self.rate = (max(1, N_DEVICES) * 2) / SPEED_SPARKLE[speed]   # cells/sec, app formula
        self.hi_len = N * 0.70
        self.lo_len = max(0.5, N * 0.30)
        self.prev_t = None

    def advance(self, t):
        dt = 0.0 if self.prev_t is None else max(0.0, t - self.prev_t)
        self.prev_t = t
        if self.brightening:
            self.head += self.rate * dt
            if self.head - self.tail >= self.hi_len:
                self.brightening = False
        else:
            self.tail += self.rate * dt
            if self.head - self.tail <= self.lo_len:
                self.brightening = True
        return self.tail % N, self.head - self.tail


class SparkleOld(_Band):
    """Faithful replication of today's in-app _sparkle_loop strip output at default settings
    (speed Med, red primary, thumbs at rest): band between lo=30% and hi=70% of primary with
    a linear EDGE_W ramp, pushed through the strip window (lo -> black, hi -> ~57% duty)."""
    EDGE_W = 1.5

    def frame(self, t):
        tail_pos, lit = self.advance(t)
        primary = (255, 0, 0)
        hi = tuple(max(1, int(c * 0.70)) for c in primary)
        lo = tuple(max(1, int(c * 0.30)) for c in primary)
        cols = []
        for ci in range(N):
            d = (ci - tail_pos) % N
            if d > lit:
                col = lo
            else:
                e = max(0.0, min(1.0, min(d, lit - d, self.EDGE_W) / self.EDGE_W))
                col = _mix(lo, hi, e)
            cols.append(_strip_window(*col))
        return cols


class SparkleNew(_Band):
    """Smooth Sparkle: same breathing-band DNA, float math end-to-end, app controls mapped:
    - speed (0=Slow..3=Ultra): same SPEED_SPARKLE pacing table as the app
    - drift (0..1): hue shimmer range ±(0.1 + 0.4*drift) around the primary, cycling slowly
    - bri_lo/bri_hi: the band's EXACT output floor/ceiling (default 0%..100%);
      smoothstep + gamma shape only the edge CURVE, endpoints map 1:1 when ported."""
    EDGE_W = 2.5

    def __init__(self, speed=1, drift=0.5, bri_lo=0.0, bri_hi=1.0, start_h=0.0):
        super().__init__(speed)
        # drift 0 -> NO hue drift (solid primary); 0.6 factor keeps the approved 0.5-default
        # look identical (±0.3). (The app really drives this via the whole-stage long-term
        # color drift, not per-scene hue math — modeling that is out of scope here.)
        self.variation = drift * 0.6
        self.hue_cycle = SPEED_SPARKLE[speed] * 2.0   # hue shimmer rides the same speed control
        self.bri_lo, self.bri_hi = bri_lo, bri_hi
        self.start_h = start_h

    def frame(self, t):
        tail_pos, lit = self.advance(t)
        # ONE hue for the whole strip, drifting over TIME only — the strip is a single color at any
        # instant (like the bulbs / the stage's live_color), never a spatial gradient. On port,
        # replace this with the app's live_color hue.
        hue = (self.start_h + self.variation * math.sin(2 * math.pi * t / self.hue_cycle)) % 1.0
        rv, gv, bv = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        cols = []
        for ci in range(N):
            d = (ci - tail_pos) % N
            if d > lit:
                e = 0.0
            else:
                e = max(0.0, min(1.0, min(d, lit - d, self.EDGE_W) / self.EDGE_W))
                e = e * e * (3 - 2 * e)               # smoothstep: no corner at the edge ends
            v = self.bri_lo + (self.bri_hi - self.bri_lo) * (e ** 2.0)   # gamma-even ramp
            cols.append((int(rv * 255 * v + 0.5), int(gv * 255 * v + 0.5), int(bv * 255 * v + 0.5)))
        return cols


def split_frame(t, period=3.0):
    """Primary color wipes in from one end, then recedes, continuously (no hard segment snap)."""
    primary, secondary = (255, 140, 0), (40, 20, 10)
    frac = (t % (2 * period)) / period
    boundary = frac * N if frac <= 1.0 else (2 - frac) * N
    cols = []
    for i in range(N):
        d = boundary - i
        if d >= 1:
            cols.append(primary)
        elif d <= 0:
            cols.append(secondary)
        else:
            cols.append(_mix(secondary, primary, d))
    return cols


# ── Ocean / Chase / Fireworks A/B: old in-app look vs new smooth target ──────
# App tempo + speed tables (mirrored from stage_lighting.py so pacing matches the real scenes).
BEAT_S        = 0.6                      # DEFAULT_BPM 100 -> beat_seconds; the rig's at-rest tempo
SPEED_BEATS   = [16.0, 8.0, 4.0, 2.0]   # Ocean/backfront beat multiplier (Slow..Ultra, as in app)
SPEED_EXPLODE = [6.0, 4.0, 2.0, 1.5]    # Fireworks burst spread, beats/cycle (Slow..Ultra, as in app)

OCEAN_BASE_H = 0.55   # teal-blue primary


def _ocean_wave(x, wt):
    """The app's three-component traveling wave (_wave in _ocean_thread): chop riding a swell.
    Amplitudes sum to 1.0 so the result stays in [-1, 1]."""
    h  = 0.55 * math.sin(2 * math.pi * (1.0 * x - 0.60 * wt))
    h += 0.30 * math.sin(2 * math.pi * (1.8 * x - 1.05 * wt) + 1.7)
    h += 0.15 * math.sin(2 * math.pi * (3.1 * x - 0.35 * wt) + 4.1)
    return h


def ocean_old_frame(t, speed=1):
    """Faithful in-app Ocean (backfront) strip output at Med speed, drift 0.5. The scene value
    spans exactly 0.30..1.0, so _bri_apply(strip=True) remaps it CLEANLY back to 0..1 — unlike
    Rainbow, Ocean does NOT crush to black in the window. The -old roughness here is int coarseness
    plus the 24Hz->20Hz sample-and-hold judder (via _play_old_pipeline), not the window."""
    beat_s = BEAT_S * SPEED_BEATS[speed]
    wt = (t / beat_s) % 20.0
    spread = 0.05 + 0.5 * 0.15   # app hue fan at drift 0.5
    cols = []
    for i in range(N):
        x = i / max(N - 1, 1)
        h = _ocean_wave(x, wt)
        value = 0.30 + 0.70 * (0.5 + 0.5 * h)   # DIM_BASE + swing*(0.5+0.5*h), exactly as app
        hue = (OCEAN_BASE_H + (x - 0.5) * spread + h * 0.05) % 1.0
        rv, gv, bv = colorsys.hsv_to_rgb(hue, 0.85, 1.0)
        cols.append(_strip_window(int(rv * 255 * value), int(gv * 255 * value), int(bv * 255 * value)))
    return cols


def ocean_new_frame(t, speed=1, drift=0.5, bri_lo=0.0, bri_hi=1.0, base_h=OCEAN_BASE_H):
    """Smooth Ocean: same multi-component wave, float math + steady 30 FPS + exact brightness
    endpoints. speed -> SPEED_BEATS wave rate; drift -> hue spread around teal (0 = solid teal,
    NO rainbow — the spread stays a small ± around the base, never a full spectral sweep);
    bri thumbs -> the wave's EXACT trough/crest, gamma shapes only the curve between them."""
    beat_s = BEAT_S * SPEED_BEATS[speed]
    wt = (t / beat_s) % 20.0
    spread = drift * 0.18   # 0 -> solid teal; ~0.09 at the 0.5 default (a touch richer than the app fan)
    cols = []
    for i in range(N):
        x = i / max(N - 1, 1)
        h = _ocean_wave(x, wt)
        w = 0.5 + 0.5 * h
        v = bri_lo + (bri_hi - bri_lo) * (w ** 1.4)   # gentle gamma; troughs breathe down, no int snap
        # Small ± hue lean tied to wave height (temporal) plus a slight spatial fan — magnitude
        # kept tiny so it reads as ocean color variation, not a rainbow scroll.
        hue = (base_h + spread * (h * 0.6 + (x - 0.5) * 0.5)) % 1.0
        rv, gv, bv = colorsys.hsv_to_rgb(hue, 0.85, 1.0)
        cols.append((int(rv * 255 * v + 0.5), int(gv * 255 * v + 0.5), int(bv * 255 * v + 0.5)))
    return cols


# ── Chase strip: drifting soft blobs ─────────────────────────────────────────
CHASE_BLOB_LEN   = 2.0                   # full-bright core width (cells), CHASE_STRIP_BLOB_LEN
CHASE_BLOB_SPEED = (2.5, 5.0)            # cells/sec, app blob drift range (beat-independent)
CHASE_SPEED_MULT = [0.3, 0.5, 0.85, 1.4]  # rspeed Slow..Ultra scales -new blob drift speed (2x slower)
SPEED_CHASE_MIN  = [0.30, 0.20, 0.10, 0.0]   # app background floor fraction by speed


class _ChaseBlobs:
    """Shared drifting-blob state: nb=N//6 short blobs, each re-picking a random direction and
    speed on its own 0.4-1.6s timer (the app's strip-blob model — beat-independent wandering)."""

    def __init__(self, spd_lo, spd_hi):
        nb = max(1, N // 6)
        self._rng = (spd_lo, spd_hi)
        self.blobs = [{"pos": random.uniform(0, N), "dir": random.choice((1, -1)),
                       "speed": random.uniform(spd_lo, spd_hi),
                       "next_turn": random.uniform(0.4, 1.6)}
                      for _ in range(nb)]
        self.prev_t = None

    def advance(self, t):
        dt = 0.0 if self.prev_t is None else max(0.0, min(0.25, t - self.prev_t))
        self.prev_t = t
        lo, hi = self._rng
        for b in self.blobs:
            if t >= b["next_turn"]:
                b["dir"] = random.choice((1, -1))
                b["speed"] = random.uniform(lo, hi)
                b["next_turn"] = t + random.uniform(0.4, 1.6)
            b["pos"] = (b["pos"] + b["dir"] * b["speed"] * dt) % N


class ChaseOld(_ChaseBlobs):
    """Faithful in-app Chase strip: 2 soft blobs (linear EDGE_W=1.5 both sides) drifting over a
    dim floor the window crushes to black; blob core is the value-maxed primary. Pushed through
    the strip window + the 24->20 Hz old pipeline judder."""
    EDGE_W = 1.5

    def __init__(self, speed=1):
        # App blobs are beat-independent -> the speed button does NOT change their drift; use the
        # base range verbatim. (Only the background floor tracks the speed button.)
        super().__init__(*CHASE_BLOB_SPEED)
        self.floor = SPEED_CHASE_MIN[speed]

    def frame(self, t):
        self.advance(t)
        primary = (255, 0, 0)
        fr = tuple(int(c * self.floor) for c in primary)
        half = CHASE_BLOB_LEN / 2.0
        cols = []
        for ci in range(N):
            best = 0.0
            for b in self.blobs:
                d = abs(ci - b["pos"])
                d = min(d, N - d)
                if d <= half:
                    f = 1.0
                elif d <= half + self.EDGE_W:
                    f = 1.0 - (d - half) / self.EDGE_W
                else:
                    f = 0.0
                if f > best:
                    best = f
            col = tuple(int(fr[k] + (primary[k] - fr[k]) * best) for k in range(3))
            cols.append(_strip_window(*col))
        return cols


class ChaseNew(_ChaseBlobs):
    """Smooth Chase: same drifting blobs, smoothstep+gamma edges, float, steady 30 FPS.
    - speed (0=Slow..3=Ultra): scales blob drift via CHASE_SPEED_MULT (now 2x slower)
    - drift (0..1): TIME hue drift range for the WHOLE strip as one color (0 = solid primary) —
      no per-blob hues; the strip is a single hue drifting over time, like the bulbs
    - bri_lo/bri_hi: EXACT background floor / blob peak (default 0..1); with bri_lo=0 the gaps
      between blobs go all the way to true black. Endpoints map 1:1 when ported."""
    EDGE_W = 2.0

    def __init__(self, speed=1, drift=0.5, bri_lo=0.0, bri_hi=1.0, start_h=0.0):
        mult = CHASE_SPEED_MULT[speed]
        super().__init__(CHASE_BLOB_SPEED[0] * mult, CHASE_BLOB_SPEED[1] * mult)
        self.variation = drift * 0.6      # 0 -> solid primary; matches the approved Sparkle drift
        self.hue_cycle = 12.0
        self.bri_lo, self.bri_hi, self.start_h = bri_lo, bri_hi, start_h

    def frame(self, t):
        self.advance(t)
        # ONE hue for the whole strip this frame, drifting over time (port -> live_color).
        hue = (self.start_h + self.variation * math.sin(2 * math.pi * t / self.hue_cycle)) % 1.0
        rv, gv, bv = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        half = CHASE_BLOB_LEN / 2.0
        cols = []
        for ci in range(N):
            best = 0.0
            for b in self.blobs:
                d = abs(ci - b["pos"])
                d = min(d, N - d)
                if d <= half:
                    f = 1.0
                elif d <= half + self.EDGE_W:
                    e = 1.0 - (d - half) / self.EDGE_W
                    f = e * e * (3 - 2 * e)   # smoothstep: no corner where the edge meets the floor
                else:
                    f = 0.0
                if f > best:
                    best = f
            v = self.bri_lo + (self.bri_hi - self.bri_lo) * (best ** 2.0)   # gamma edge; 0 in gaps
            cols.append((int(rv * 255 * v + 0.5), int(gv * 255 * v + 0.5), int(bv * 255 * v + 0.5)))
        return cols


# ── Fireworks strip: center-out comet pool ───────────────────────────────────
STRIP_COMET_MAX      = 6
STRIP_COMET_SPEED    = (4.0, 9.0)        # cells/sec, randomized per comet
STRIP_COMET_TAIL_LEN = 6                 # app tail length (cells)
STRIP_COMET_DECAY    = 0.6               # app per-cell tail falloff
FW_SPEED_MULT        = [0.7, 1.0, 1.6, 2.4]   # rspeed Slow..Ultra scales -new comet speed


class _CometPool:
    """Center-out comet pool (the app's _fireworks_strips): comets spawn AT the strip center and
    fly outward, exponential inter-arrival paced by the burst tempo (SPEED_EXPLODE), each a
    continuous float position with a decaying tail. Tail cells are anti-aliased across the two
    nearest integer segments."""

    def __init__(self, speed=1, variation=0.0, comet_speed_mult=1.0,
                 spawn_rate=None, comet_max=STRIP_COMET_MAX):
        self.spread_s = BEAT_S * SPEED_EXPLODE[speed]
        # Default spawn rate tracks the burst tempo (app-faithful for -old); -new overrides it
        # with a density target so concurrency (and thus darkness) is even across speeds.
        self.spawn_rate = spawn_rate if spawn_rate is not None else 2.5 / max(0.2, self.spread_s)
        self.variation = variation
        self.cs_lo = STRIP_COMET_SPEED[0] * comet_speed_mult
        self.cs_hi = STRIP_COMET_SPEED[1] * comet_speed_mult
        self.comet_max = comet_max
        self.list = []
        self.prev_t = None
        self.next_spawn = 0.0

    def advance(self, t, base_h):
        dt = 0.0 if self.prev_t is None else max(0.0, min(0.25, t - self.prev_t))
        self.prev_t = t
        center = (N - 1) / 2.0
        while self.next_spawn <= t and len(self.list) < self.comet_max:
            hue = (base_h + self.variation * math.sin(2 * math.pi * random.random())) % 1.0
            tr, tg, tb = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
            pos = max(0, min(N - 1, center + random.uniform(-1.0, 1.0)))
            dirn = 1 if pos >= center else -1
            self.list.append({"pos": pos, "dir": dirn,
                              "speed": random.uniform(self.cs_lo, self.cs_hi),
                              "tail": (tr * 255, tg * 255, tb * 255)})
            self.next_spawn = t + random.expovariate(self.spawn_rate)
        pad = STRIP_COMET_TAIL_LEN + 1
        alive = []
        for c in self.list:
            c["pos"] += c["dir"] * c["speed"] * dt
            if -pad <= c["pos"] <= (N - 1) + pad:
                alive.append(c)
        self.list = alive


class FireworksOld(_CometPool):
    """Faithful in-app Fireworks strip: center-out comets, head=primary, tail=hue, brightness
    DECAY^k down the tail, all pushed through the window (which crushes the tail to ~2 visible
    cells) + the 24->20 Hz old pipeline judder."""

    def __init__(self, speed=1):
        super().__init__(speed, variation=0.1 + 0.5 * 0.4)   # app: 0.1 + drift*0.4 at drift 0.5
        self.head = (255, 0, 0)
        self.base_h, _, _ = colorsys.rgb_to_hsv(*(c / 255.0 for c in self.head))

    def frame(self, t):
        self.advance(t, self.base_h)
        seg_val = [0.0] * N
        seg_col = [(0, 0, 0)] * N
        for c in self.list:
            for k in range(STRIP_COMET_TAIL_LEN + 1):
                p = c["pos"] - c["dir"] * k
                base_factor = 1.0 if k == 0 else STRIP_COMET_DECAY ** k
                s0 = math.floor(p)
                frac = p - s0
                col = self.head if k == 0 else c["tail"]
                for s, w in ((int(s0), 1.0 - frac), (int(s0) + 1, frac)):
                    if 0 <= s < N:
                        val = base_factor * w
                        if val > seg_val[s]:
                            seg_val[s] = val
                            seg_col[s] = col
        cols = []
        for s in range(N):
            v = seg_val[s]
            if v <= 0.02:
                cols.append((0, 0, 0))
            else:
                cr, cg, cb = seg_col[s]
                cols.append(_strip_window(int(cr * v), int(cg * v), int(cb * v)))
        return cols


class FireworksNew(_CometPool):
    """Smooth Fireworks: same center-out comets, LONGER tail that falls off with a smooth gamma
    curve into the EXACT bri floor (no window crush killing it at ~2 cells), float + steady 30 FPS.
    - speed (0=Slow..3=Ultra): comet speed (FW_SPEED_MULT); spawn rate is set to a fixed density
      TARGET so ~1.3 comets are on the strip at ANY speed — gaps/darkness show at slow too, and
      fewer overlaps means far less flicker
    - drift (0..1): TIME hue drift range for the WHOLE strip as one color (0 = solid primary).
      Every comet (head and tail) shares that single hue, so overlapping comets no longer flicker
      between different colors — they only ever differ in brightness
    - bri_lo/bri_hi: EXACT tail floor / head peak (default 0..1). Endpoints map 1:1 when ported."""
    TAIL_LEN = 9
    TARGET_CONCURRENT = 1.3

    def __init__(self, speed=1, drift=0.5, bri_lo=0.0, bri_hi=1.0, start_h=0.0):
        mult = FW_SPEED_MULT[speed]
        avg_speed = (STRIP_COMET_SPEED[0] + STRIP_COMET_SPEED[1]) / 2.0 * mult
        span = N + self.TAIL_LEN
        rate = self.TARGET_CONCURRENT * avg_speed / span   # even concurrency across all speeds
        super().__init__(speed, variation=0.0, comet_speed_mult=mult, spawn_rate=rate, comet_max=4)
        self.hue_var = drift * 0.6      # TIME hue drift range for the single strip color
        self.hue_cycle = 12.0
        self.bri_lo, self.bri_hi, self.start_h = bri_lo, bri_hi, start_h

    def frame(self, t):
        self.advance(t, self.start_h)   # spawn hue unused — recolored uniformly below
        # ONE strip hue this frame (head + all tails share it), drifting over time (port -> live_color).
        hue = (self.start_h + self.hue_var * math.sin(2 * math.pi * t / self.hue_cycle)) % 1.0
        cr0, cg0, cb0 = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        seg_val = [0.0] * N
        for c in self.list:
            for k in range(self.TAIL_LEN + 1):
                p = c["pos"] - c["dir"] * k
                base_factor = (1.0 - k / self.TAIL_LEN) ** 1.6   # smooth gamma falloff to 0
                s0 = math.floor(p)
                frac = p - s0
                for s, w in ((int(s0), 1.0 - frac), (int(s0) + 1, frac)):
                    if 0 <= s < N:
                        val = base_factor * w
                        if val > seg_val[s]:
                            seg_val[s] = val
        cols = []
        for s in range(N):
            v = self.bri_lo + (self.bri_hi - self.bri_lo) * seg_val[s]   # seg_val already gamma-shaped
            cols.append((int(cr0 * 255 * v + 0.5), int(cg0 * 255 * v + 0.5), int(cb0 * 255 * v + 0.5)))
        return cols


def main():
    global HDR2, IP
    args = sys.argv[1:]
    if "--header" in args:
        i = args.index("--header")
        HDR2 = int(args[i + 1], 16)
        del args[i:i + 2]
    if "--ip" in args:
        i = args.index("--ip")
        IP = args[i + 1]
        del args[i:i + 2]
    speed_mult = 1.0
    if "--speed" in args:
        i = args.index("--speed")
        speed_mult = float(args[i + 1])
        del args[i:i + 2]
    # Rainbow-new app-control knobs (defaults = Med speed, drift 50%, full 0%..100% swell)
    rb = {"speed": 1, "drift": 0.5, "bri_lo": 0.0, "bri_hi": 1.0}
    if "--rspeed" in args:      # 0=Slow 1=Med 2=Fast 3=Ultra
        i = args.index("--rspeed")
        rb["speed"] = int(args[i + 1])
        del args[i:i + 2]
    if "--drift" in args:
        i = args.index("--drift")
        rb["drift"] = float(args[i + 1])
        del args[i:i + 2]
    if "--bri" in args:         # e.g. --bri 0.1,1.0
        i = args.index("--bri")
        lo, hi = args[i + 1].split(",")
        rb["bri_lo"], rb["bri_hi"] = float(lo), float(hi)
        del args[i:i + 2]
    rainbow_new = lambda t: rainbow_new_frame(t, **rb)
    ocean_new = lambda t: ocean_new_frame(t, **rb)
    ocean_old = lambda t: ocean_old_frame(t, rb["speed"])
    phase = args[0] if args else "baseline"

    if phase == "baseline":
        print("colorwc RED"); colorwc(255, 0, 0); time.sleep(1)
        print("colorwc GREEN"); colorwc(0, 255, 0); time.sleep(1)
        print("colorwc BLUE"); colorwc(0, 0, 255)
        print("done — each change should have been instant")

    elif phase == "fifo":
        # Prime: whole strip dim white so a change is visible
        pt_real([seg_packet(40, 40, 40, range(1, N + 1))])
        time.sleep(1.5)
        print("bursting 60 single-segment toggles (seg 1+8+15 red/blue alternating)...")
        t0 = time.time()
        for i in range(60):
            col = (255, 0, 0) if i % 2 == 0 else (0, 0, 255)
            pt_real([seg_packet(*col, [1, 8, 15])])
            time.sleep(0.005)  # ~same pacing as server flush bursts
        t1 = time.time()
        # marker: everything green in ONE opcode
        pt_real([seg_packet(0, 255, 0, range(1, N + 1))])
        print(f"burst sent in {t1 - t0:.2f}s + GREEN marker at t=0")
        print("WATCH: how many seconds until the whole strip turns GREEN?")
        for s in range(1, 31):
            time.sleep(1)
            print(f"  t={s}s")
        print("done")

    elif phase == "jump":
        pt_real([seg_packet(40, 40, 40, range(1, N + 1))])
        time.sleep(1.5)
        print("bursting 40 toggles, then IMMEDIATE colorwc WHITE...")
        for i in range(40):
            col = (255, 0, 0) if i % 2 == 0 else (0, 0, 255)
            pt_real([seg_packet(*col, [1, 8, 15])])
            time.sleep(0.005)
        colorwc(255, 255, 255)
        print("colorwc WHITE sent at t=0")
        print("WATCH: instant white? does flicker stop (queue cleared) or resume?")
        for s in range(1, 16):
            time.sleep(1)
            print(f"  t={s}s")
        print("done")

    elif phase == "razer-static":
        print(f"header byte2 = {HDR2:#04x}")
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        cols = [(255, 0, 0)] * 5 + [(255, 255, 255)] * 5 + [(0, 0, 255)] * 5
        print("frame: RED third / WHITE third / BLUE third — holding 5s")
        razer_frame(cols)
        time.sleep(0.5)
        razer_frame(cols)  # resend once in case of UDP drop
        time.sleep(5)
        print("done — leaving razer mode ACTIVE (run razer-stop or restore to exit)")

    elif phase == "razer-motion":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("rainbow scroll, 20 FPS x 10s — WATCH for smoothness/lag")
        t0 = time.time()
        n = 0
        while time.time() - t0 < 10:
            razer_frame(rainbow((time.time() - t0) / 3.0))
            n += 1
            time.sleep(1 / 20)
        print(f"sent {n} frames — did motion stay smooth and stop INSTANTLY at the end?")

    elif phase == "razer-stress":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("rainbow scroll, 40 FPS x 10s")
        t0 = time.time()
        n = 0
        while time.time() - t0 < 10:
            razer_frame(rainbow((time.time() - t0) / 2.0))
            n += 1
            time.sleep(1 / 40)
        print(f"sent {n} frames — smooth? instant stop?")

    elif phase == "razer-stop":
        print("all-dark frame (should be INSTANT), then deactivate")
        razer_frame([(0, 0, 0)] * N)
        time.sleep(2)
        razer_off()
        print("done")

    elif phase == "restore":
        razer_off(); time.sleep(0.2)
        colorwc(255, 180, 100)
        print("razer off, strip warm white")

    elif phase == "comet":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        speed = 10.0 * speed_mult   # cells/sec
        print(f"single bouncing comet w/ tail, 30 FPS x 10s, speed={speed:.1f} cells/sec (--speed {speed_mult})")
        t0 = time.time()
        period = 2 * (N - 1) if N > 1 else 1
        while time.time() - t0 < 10:
            lin = ((time.time() - t0) * speed) % period
            pos, direction = (lin, 1) if lin <= N - 1 else (period - lin, -1)
            razer_frame(comet_frame(pos, direction))
            time.sleep(1 / 30)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "fireworks":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("multi-comet fireworks, 30 FPS x 12s")
        fw = Fireworks()
        t0 = time.time()
        prev = t0
        while time.time() - t0 < 12:
            now = time.time()
            razer_frame(fw.frame(now - t0, now - prev))
            prev = now
            time.sleep(1 / 30)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "sparkle":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("breathing sparkle band, 30 FPS x 10s")
        t0 = time.time()
        while time.time() - t0 < 10:
            razer_frame(sparkle_frame(time.time() - t0))
            time.sleep(1 / 30)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "ocean":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("traveling brightness wave, 30 FPS x 12s")
        t0 = time.time()
        while time.time() - t0 < 12:
            razer_frame(ocean_frame((time.time() - t0) * 0.35))
            time.sleep(1 / 30)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "split":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("continuous wipe in/out, 30 FPS x 12s")
        t0 = time.time()
        while time.time() - t0 < 12:
            razer_frame(split_frame(time.time() - t0))
            time.sleep(1 / 30)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "rainbow-old":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("OLD in-app Rainbow (24Hz tick -> 20Hz flush, window crush) x 10s")
        _play_old_pipeline(rainbow_old_frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "rainbow-new":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print(f"NEW smooth Rainbow x 10s — {rb}")
        _play(rainbow_new, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "sparkle-old":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("OLD in-app Sparkle band (24Hz tick -> 20Hz flush, window crush) x 10s")
        _play_old_pipeline(SparkleOld(rb["speed"]).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "sparkle-new":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print(f"NEW smooth Sparkle x 10s — {rb}")
        _play(SparkleNew(**rb).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "sparkle-ab":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("A: OLD in-app Sparkle — 10s")
        _play_old_pipeline(SparkleOld(rb["speed"]).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("   (dark beat)")
        time.sleep(1.5)
        print(f"B: NEW smooth Sparkle — 10s — {rb}")
        _play(SparkleNew(**rb).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "rainbow-ab":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("A: OLD in-app Rainbow — 10s")
        _play_old_pipeline(rainbow_old_frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("   (dark beat)")
        time.sleep(1.5)
        print(f"B: NEW smooth Rainbow — 10s — {rb}")
        _play(rainbow_new, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "ocean-old":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("OLD in-app Ocean (24Hz tick -> 20Hz flush, int steps) x 10s")
        _play_old_pipeline(ocean_old, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "ocean-new":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print(f"NEW smooth Ocean x 10s — {rb}")
        _play(ocean_new, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "ocean-ab":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("A: OLD in-app Ocean — 10s")
        _play_old_pipeline(ocean_old, 10)
        razer_frame([(0, 0, 0)] * N)
        print("   (dark beat)")
        time.sleep(1.5)
        print(f"B: NEW smooth Ocean — 10s — {rb}")
        _play(ocean_new, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "chase-old":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("OLD in-app Chase strip blobs (window crush + 24->20Hz judder) x 10s")
        _play_old_pipeline(ChaseOld(rb["speed"]).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "chase-new":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print(f"NEW smooth Chase x 10s — {rb}")
        _play(ChaseNew(**rb).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "chase-ab":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("A: OLD in-app Chase — 10s")
        _play_old_pipeline(ChaseOld(rb["speed"]).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("   (dark beat)")
        time.sleep(1.5)
        print(f"B: NEW smooth Chase — 10s — {rb}")
        _play(ChaseNew(**rb).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "fireworks-old":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("OLD in-app Fireworks comets (window crush + 24->20Hz judder) x 10s")
        _play_old_pipeline(FireworksOld(rb["speed"]).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "fireworks-new":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print(f"NEW smooth Fireworks x 10s — {rb}")
        _play(FireworksNew(**rb).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    elif phase == "fireworks-ab":
        brightness(100); time.sleep(0.1)
        razer_on(); time.sleep(0.1)
        print("A: OLD in-app Fireworks — 10s")
        _play_old_pipeline(FireworksOld(rb["speed"]).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("   (dark beat)")
        time.sleep(1.5)
        print(f"B: NEW smooth Fireworks — 10s — {rb}")
        _play(FireworksNew(**rb).frame, 10)
        razer_frame([(0, 0, 0)] * N)
        print("done — dark frame sent, razer still active")

    else:
        print(__doc__)


if __name__ == "__main__":
    main()
