#!/usr/bin/env python3
"""Strip output: the wire path, the shared-memory bus, and the worker process itself.

**This module must never import stage_lighting.** That is the entire reason it exists, and it
is load-bearing rather than stylistic. A strip worker runs as its own OS process on a router
with 118MB of RAM and no swap, so what it costs to *start* is the whole design constraint:

    bare python3                                              4.2MB
    + socket, struct, base64, json, mmap, select, ctypes      6.4MB   <- this module
    + stage_lighting                                         28.2MB   <- fatal

Measured on the live router 2026-09-08. The previous design forked the main process instead,
which looks free — a fork shares its parent's pages — and is not: CPython refcounts every
object it touches, so a forked worker doing sustained independent work private-copies the
interpreter page by page and drifts from ~1MB toward ~28MB over minutes. Live with two of them
the rig held 35Hz for several minutes and then went to load average 47 with /state dead, SSH
unable to finish a banner exchange, and *nothing having crashed*. A spawned worker has no
parent heap to diverge from: 6.4MB on the first tick and 6.4MB an hour later.

So the dependency is inverted. Rather than stage_lighting owning StripDriver and the worker
holding a second copy of it — two implementations of a wire protocol, free to drift apart in
exactly the way that produces "the strips look slightly wrong sometimes" — the wire path lives
HERE and stage_lighting imports it. One copy, driven by both processes.

Two consequences of that inversion to keep in mind when editing:

  · Mutable module globals (_SIM_WIRE, _SIM_IPS, _TX_STRIP_FRAMES) live here, and must be read
    through the module (`strip_worker._SIM_WIRE`), never imported by name — a `from … import
    _SIM_WIRE` binds a copy that never sees a later write.
  · Anything this module needs from the program at large arrives as a hook (tx_fail_hook) or an
    argument, never as an import.
"""
import base64
import ctypes
import json
import mmap
import os
import select
import socket
import sys
import threading
import time
from collections import deque

# ── Shared layout ────────────────────────────────────────────────────────────────
# Defined once, here, and imported by stage_lighting. Both processes index the same bytes of
# the same mapping, so a skew between two copies of these numbers would not raise anything —
# it would quietly paint the wrong strip the wrong color.
STRIP_MAX_DEVICES = 128        # ceiling on simultaneously-driven strips
STRIP_MAX_SEGS = 128           # >= SEG_MAX (120), so any real strip fits. Raised from 64 on
                               # 2026-09-16: 64 was chosen when 42 was believed to be the largest
                               # real count, and it silently capped strips that have more cells
                               # than that (the H619Z lit only its first stretch because the razer
                               # packet declares len(colors) and the firmware leaves the rest
                               # dark). Both processes index the same bytes of this mapping, so
                               # changing it shifts every array offset — parent and workers must
                               # always be restarted together, which a deploy already does.
STRIP_MAX_WORKERS = 8          # ceiling on workers, for the stats block's size
# Per-strip control block, 4 doubles: slew seconds, entry-fade deadline, dim deadline, dim
# fraction. The dim ease (STRIP_ENTRY_FROM_BLACK) targets a dimmed copy of what the strip is
# CURRENTLY SHOWING, and that displayed state lives in whichever process runs the slew — so we
# send the fraction and let the worker apply it to its own wire, rather than shipping a whole
# target frame the main process would first have to reconstruct.
_STRIP_CTL_N = 4
# Per-worker stats, 7 doubles: ticks, frames sent, late ticks, worst lateness ms, cpu seconds,
# heartbeat (monotonic) so the parent can tell a wedged worker from an idle one, and the
# cumulative packets this worker sent to the air load test's catcher (_AIR_TX).
_STRIP_STAT_N = 7

# ── Segment recipes (Lever B) ────────────────────────────────────────────────────
# A recipe says what a segment SHOULD BE DOING, rather than what colour it is this instant, so
# a worker can evaluate its own 40Hz frames instead of waiting for the render loop to paint
# every segment of every strip every frame. The render loop then writes only when a segment's
# behaviour CHANGES.
#
# Modes:
#   DESC_MODE_COLOUR (0) — no recipe; the `frame` array is authoritative. This is the
#       pre-Lever-B behaviour and stays the default, so an un-described segment behaves
#       exactly as it always has.
#   DESC_MODE_SAW (1) — sawtooth brightness envelope: full at t0, falling linearly to the
#       floor at t0+tau. The arithmetic is SceneEngine._saw_frac + _set_slot_env, ported.
#   DESC_MODE_REST (2) — this segment is a DARK_REST_SCENES background rest: the scene turned
#       it OFF, and instead of true black it shows the dim ambient level (see
#       SceneEngine._dark_rest_rgb). Carries no colour of its own — it paints whatever rest
#       colour was published alongside the brightness table, which is the same value for every
#       resting segment on the stage.
#
#       This mode is why Sparkle can use recipes at all. _bri_lut_apply deliberately holds only
#       the LIT path, so until now a scene with dark cells was refused outright by
#       _desc_active — and Sparkle is 70% dark cells by design, i.e. exactly the scene that had
#       the most to gain. The rest level is a pure function of the brightness window and
#       live_color, both of which the worker already holds, so it is published rather than
#       re-derived: SceneEngine._dark_rest_rgb applies a clamp this side must not guess at.
#   DESC_MODE_COMET (3) — Fireworks' strip comet: a head travelling along the strip at a
#       constant rate with a gamma-decaying, hue-sliding tail behind it, resting between
#       comets. dt0 is when the HEAD reaches THIS segment and dtau is the head's rate in
#       cells/sec, so the only per-segment state is those two numbers; everything about the
#       tail's shape and colour is one published table shared by every segment of every strip.
#
#       Comets come in a TRAIN, not one at a time: they launch at a fixed interval (`period`,
#       published in dgmeta) at a fixed rate, so several are in flight at once and dt0 is when
#       the FIRST one reached this segment. Every later head reaches it exactly `period` after
#       the one before, which is why wrapping the age into a single period is exact rather than
#       an approximation: it measures from the NEAREST head behind the segment, and the nearest
#       head is precisely the one the render loop's max-blend keeps. A whole pool of overlapping
#       comets therefore still costs two numbers per segment.
#
#       Before this, a second comet in flight made the recipe inexpressible, so the strip fell
#       back to the render loop mid-blast WHILE ITS STALE RECIPE KEPT DRAWING — the workers own
#       a described segment outright, so main's frames went nowhere and the new comet only
#       became visible when the old one died, already half way down the strip with its tail
#       fully formed. Reported 2026-09-16, worse the slower the speed (a longer tail keeps the
#       previous comet alive further into the next blast). See also
#       [[a-recipe-outlives-a-stale-frame]].
#
#       Why this is exact rather than an approximation, which is the whole reason it is worth
#       doing. In _fireworks_strips every tail cell k is splatted across the two segments
#       either side of `pos - k`, with weights taken from frac(pos - k). Because k is an
#       integer, floor and frac of `pos - k` differ from those of `pos` only by k — every tail
#       cell shares ONE fractional weight. So a segment s is touched by exactly two tail cells,
#       k = floor(j) and k+1, where j = pos - s is that segment's own distance behind the head,
#       and it keeps whichever contribution is larger (ties to the nearer cell, because the
#       render loop scans k ascending and overwrites only on a strict >). j is recoverable here
#       as rate * (now - t0), which is why this mode needs no per-frame help from the render
#       loop at all.
#
# Stored struct-of-arrays rather than one interleaved block: each array is indexed
# slot*STRIP_MAX_SEGS + (seg-1), and the hot path reads only the two or three it needs.
#
# t0 is a c_double and must stay one. It is an ABSOLUTE CLOCK_MONOTONIC reading, which on a
# box that has been up a while is ~1e6 and rising; float32 carries ~7 significant digits, so a
# c_float t0 would quantise to ~0.1s and the envelope would visibly stair-step. tau and peak
# are bounded small values and are safe narrow.
DESC_MODE_COLOUR = 0
DESC_MODE_SAW = 1
DESC_MODE_REST = 2
DESC_MODE_COMET = 3

# BRI_REF_MIN, duplicated from SceneEngine for the same reason STRIP_ENTRY_FADE_S is: the
# envelope arithmetic needs it and this module cannot import SceneEngine. SceneEngine takes its
# value from here, so there is exactly one.
BRI_REF_MIN = 0.05

# The brightness window, as the 256-entry lookup table SceneEngine._bri_new_v_table already
# reduces it to (m = max(r,g,b) -> remapped value, or -1.0 for "this pixel goes dark"), plus
# the ceiling, live_color, and a generation counter.
#
# The table rather than bri_min/bri_max, because _bri_apply is a NONLINEAR remap: a worker
# given the two thumbs would have to re-derive the curve AND know scene state it deliberately
# does not have, and a worker given the envelope's two endpoint colours already corrected
# would have to lerp between them, which is a different curve and therefore a visible change.
# Passing the table makes parity exact by construction.
#
# On the bus rather than the config channel because the thumbs are EASED (BRI_EASE_S), so the
# table moves every frame for the length of an ease — that is a shared array, not a message.
_BRI_TBL_N = 256
_BRI_META_N = 5          # ceiling, live r, live g, live b, generation

# Scene-entry timings. They live here because _strip_worker_slew needs them and this module
# cannot import SceneEngine; SceneEngine takes its class attributes from these names, so there
# is still exactly one value for each.
STRIP_ENTRY_FADE_S = 2.0
STRIP_DIM_EASE_S = 0.15

# ── Device simulation ────────────────────────────────────────────────────────────
# None = off (normal operation), "loopback" or "drop" = on. Set at startup (--sim), by
# POST /sim, or — in a worker — by a config message. Read on every packet, see _sendto_safe.
_SIM_WIRE = None
_SIM_IPS = set()
_TX_STRIP_FRAMES = 0     # cumulative razer frames sent to strips (see StripDriver._send_razer)

# ── Air load test ────────────────────────────────────────────────────────────────
# Fake strips added ON TOP of a running rig (POST /sim with mixed=true). Their packets are built
# exactly as a real strip's and then really sent — to one catcher machine on the wifi instead of
# to a light, so they cost real airtime without aiming a single extra packet at a real device.
# Separate from _SIM_* on purpose: the test can run over a real rig (no _SIM_WIRE at all) or over
# a --sim one, and the two must not share a destination. _AIR_TX counts what the kernel accepted
# for the catcher, so the catcher's own count gives the loss in the air.
_AIR_IPS = set()
_AIR_CATCHER = None      # (ip, port) or None
_AIR_TX = 0

# Set by stage_lighting to its _diag_tx_fail. Left None in a worker process, which has no
# diagnostics ring to record into — and must not grow one, since the whole point of this
# module is what it does NOT drag in.
tx_fail_hook = None


def sim_set(wire, ips):
    """Turn device simulation on or off for this process. The one writer of these globals."""
    global _SIM_WIRE, _SIM_IPS
    _SIM_WIRE = wire if wire in ("loopback", "drop") else None
    _SIM_IPS = set(ips or ())


def air_set(ips, catcher=None):
    """Start or stop the air load test's redirect in this process. The one writer of _AIR_IPS
    and _AIR_CATCHER. No catcher means no redirect at all: fake addresses with nowhere to go are
    dropped here rather than sent to 10.99.0.x."""
    global _AIR_IPS, _AIR_CATCHER
    _AIR_CATCHER = (str(catcher[0]), int(catcher[1])) if catcher else None
    _AIR_IPS = set(ips or ())


def _sendto_safe(sock, pkt, ip, port, kind):
    """Send one UDP packet with one immediate retry on OSError, then log-and-drop.
    Used by every Govee send site so failures are visible in bulb_diag.log instead
    of silently vanishing — the retry heals a one-off transient error (e.g. a bridge
    hiccup); if the retry also fails, the packet is dropped exactly like today, but
    now recorded (rate-limited) so a burst of failures shows up in forensics.

    This is also the device-simulation intercept, and it is the ONLY one, because it is the
    single choke point every real light packet passes through (the exceptions are the
    discovery scans and the mapping chase, both of which sim disables outright). Intercepting
    here means everything upstream still runs byte-for-byte: the JSON/razer packet build, the
    base64 and XOR checksum, both driver locks, the rate caps and keepalives, StripDriver's
    _last_wire dedupe, the 40Hz flush loop's per-strip work, and _diag_tx accounting. That is
    the point — a simulated rig has to cost what a real one costs, or it proves nothing. A
    SimGoveeDriver subclass would have had to override exactly this one call anyway, across
    six construction sites plus a StripDriver that is built inside SceneEngine.__init__ and
    never injected: strictly more code for strictly less fidelity."""
    if isinstance(ip, str) and ip.startswith("dmx:"):
        # A wired DMX fixture's light_map address (stage_lighting.is_dmx), not a host. Its colour
        # goes out through DmxOutput; every network path is supposed to skip it already, and this
        # is the backstop so a missed one costs nothing instead of a resolver lookup per packet.
        return False
    if ip in _AIR_IPS:
        # Byte-for-byte what the fake strip would have got, across the air to the catcher.
        # Counted only when the kernel took it, so sent-minus-caught is loss on the way rather
        # than a local send error. Failures are swallowed for the same reason as loopback's below.
        global _AIR_TX
        dest = _AIR_CATCHER
        if dest is not None:
            try:
                sock.sendto(pkt, dest)
                _AIR_TX += 1
            except OSError:
                pass
        return True
    if _SIM_WIRE is not None and ip in _SIM_IPS:
        if _SIM_WIRE == "drop":
            return True
        # "loopback": do a REAL sendto to a discard port. The syscall, the buffer copy and the
        # kernel path are genuinely part of the load being measured, so keeping them keeps
        # tx_pps honest. Failures here are swallowed rather than routed to tx_fail_hook: a
        # kernel that surfaces the ICMP port-unreachable asynchronously would otherwise
        # manufacture a TXFAIL storm and poison the very telemetry this exists to gather.
        try:
            sock.sendto(pkt, ("127.0.0.1", 9))
        except OSError:
            pass
        return True
    try:
        sock.sendto(pkt, (ip, port))
        return True
    except OSError:
        try:
            sock.sendto(pkt, (ip, port))
            return True
        except OSError as e2:
            if tx_fail_hook is not None:
                try:
                    tx_fail_hook(ip, kind, str(e2))
                except Exception:
                    pass
            return False


def _pulse_peak(r, g, b, cap=3.0):
    """Downbeat pulse peak: scale (r,g,b) up so its brightest channel hits 255, preserving hue —
    an actual "snap to full brightness", not a fixed multiply. A fixed factor (e.g. x1.7) barely
    moves an already-bright pixel and clips unevenly across channels for saturated colors; scaling
    to the pixel's own headroom makes every lit pixel hit true full brightness at the peak (a
    pixel already at max channel 255 is returned unchanged — physically can't go brighter). Near-
    black is also passed through unboosted (threshold 2, not 0) — GoveeDriver stores "off" bulbs
    as (1,1,1), not (0,0,0), and normalizing THAT to max would flash every off bulb full white.

    `cap` bounds how many times brighter than its own current value a pixel can be pushed —
    without it, a very dim pixel (e.g. (5,5,20)) gets scaled ~12x to near-full-white, an absolute
    swing so much bigger than what a bright pixel gets that the decay ramp (see _fire_pulse_flash)
    reads as a glitchy wobble on dim segments while barely showing on bright ones. `cap=None`
    reproduces the original uncapped scale-to-255 behavior (used by Beat Light's "hard" mode);
    capping at <= the natural scale always keeps every channel <=255 already, so no extra clamping
    is needed here — that's handled downstream by _pulse_blend regardless."""
    mx = max(r, g, b)
    if mx <= 2:
        return (r, g, b)
    scale = 255.0 / mx
    if cap is not None:
        scale = min(scale, cap)
    return (r * scale, g * scale, b * scale)


def _pulse_flash(r, g, b, cap, blend, tint=None):
    """Beat Light on one pixel: _pulse_peak, optionally leaned toward a tint, then _pulse_blend.

    `tint` (2026-10-18: "Beat light should do color change in addition to intensity change for
    some of the more boring scenes, even changing to white on some") is None or (w, tr, tg, tb):
    the peak moves w of the way to that colour at the peak's own brightness; tr < 0 means the
    pixel's own complement (hue + 180, same saturation), so the flash is the opposite colour.
    The flash fades back to the scene colour along the same blend ramp as ever."""
    pr, pg, pb = _pulse_peak(r, g, b, cap)
    if tint is not None and tint[0] > 0.0:
        pm = max(pr, pg, pb)
        if pm > 2:
            w = tint[0]
            if tint[1] < 0:
                mn = min(pr, pg, pb)
                tr, tg, tb = pm + mn - pr, pm + mn - pg, pm + mn - pb
            else:
                k = pm / float(max(tint[1], tint[2], tint[3], 1))
                tr, tg, tb = tint[1] * k, tint[2] * k, tint[3] * k
            pr, pg, pb = pr + (tr - pr) * w, pg + (tg - pg) * w, pb + (tb - pb) * w
    return _pulse_blend((r, g, b), (pr, pg, pb), blend)


def _pulse_blend(orig, peak, blend):
    """Interpolate from `peak` (blend=0, the flash) back down to `orig` (blend=1, the scene's
    true color), clamped/rounded to int RGB."""
    r = peak[0] * (1 - blend) + orig[0] * blend
    g = peak[1] * (1 - blend) + orig[1] * blend
    b = peak[2] * (1 - blend) + orig[2] * blend
    return (min(255, max(0, int(r))), min(255, max(0, int(g))), min(255, max(0, int(b))))


class StripDriver:
    """Per-segment AND whole-device color for Govee RGBIC strips over LAN. Keyed by IP — one
    instance drives every strip.

    Per-segment uses RAZER STREAMING (DreamView/Chroma mode): activate once, then each UDP packet
    carries the WHOLE strip as one raw RGB frame (`BB 00 FA B0 00 <count> <r,g,b x count> <XOR>`,
    base64 in a `razer` cmd). Frames are replace-latest — the firmware renders the newest frame and
    a dropped packet self-heals on the next one. HARDWARE-PROVEN on the H618F at 40 FPS (2026-07-07).
    The old `ptReal 33 05 15 01` opcode path was removed: the MCU services those from a tiny buffer
    and silently DROPS commands under burst (measured: 60-opcode burst lost its final marker), which
    was the root cause of the multi-segment lag/desync.

    A whole-device `fill` is the universal fallback (one colorwc/frame) used by every non-segment
    scene — never send colorwc while razer mode is active (unknown interaction); exit razer first
    (razer_exit). Every send is try/except-wrapped: a strip error can never take down the show.

    NOTE (multi-process): the razer-armed set (_razer_t) and the dedupe caches below are
    per-instance, and with workers running there are two instances per strip — the engine's and
    the owning worker's — while the strip itself has only ONE real state. Anything that changes
    that real state must be forwarded to the other side, or a worker goes on streaming frames at
    a strip that stopped listening and the strip sits black with nothing logged. See
    SceneEngine._strips_razer_exit; this cost a live outage on 2026-09-08."""
    PORT = 4003
    MIN_SEND_S = 0.07   # rate-cap for fill() only; frame() paces itself (flush loop 25ms = throttle)
    # Re-send an unchanged fill/frame at most this often (heals drops).
    KEEPALIVE_S = 1.0
    # There is deliberately NO separate keepalive or send-rate cap for bridge strips any more.
    #
    # There were two, both added on theories about the the home network strip: BRIDGE_KEEPALIVE_S =
    # 0.35 (2026-08-28, "a bridge hop needs faster healing" after the strip sat frozen through
    # sustained packet loss) and BRIDGE_MIN_SEND_S = 1/12 s (2026-09-02, "40 UDP frames/sec over
    # a double-hop bridge is overloading the link and tripping the strip's onboard green
    # fallback"). Removed 2026-09-09 at the user's direction — they never accepted the
    # send-rate root cause, and they want every strip driven identically.
    #
    # So what comes back if the bridged strip misbehaves again is the 12Hz cap
    # (min_interval=1/12.0) or a 0.35s keepalive, passed per-ip at the two frame() call sites —
    # here in worker_main and in SceneEngine._strip_flush_loop. Do not re-add them globally:
    # 0.35s across every strip measurably raised idle CPU (~3x more resends/sec, all the time).
    #
    # ── The silent streaming-mode exit, and why nothing re-asserts automatically ──────────────
    #
    # THE BUG, which is real and still OPEN: the physical strip can silently exit streaming mode
    # while staying perfectly reachable, and then sits frozen on one colour until something
    # forces a fresh activation. ~1-2x/week. Root-caused live 2026-08-29: replaying
    # razer-OFF/ON re-synced a stuck strip instantly, with no restart, proving our own state was
    # never corrupt — the STRIP had dropped out on its own. Trigger still unpinned; a brief
    # bridge-hop blip is the leading suspect (the link tested clean by ping during the incident,
    # so whatever it is, it is shorter than a snapshot).
    #
    # IT CANNOT BE DETECTED. _strip_watchdog_loop probes discovery (4001/4002), which proves
    # reachability and nothing else — `lan=Y` never flipped while the strip was frozen. Govee's
    # devStatus query on 4003 times out for a HEALTHY device just as it does for a stuck one
    # (measured 2026-08-29 against three known-good lights), so it is not a liveness signal.
    # Razer frames are unacknowledged. There is no probe. Do not go looking for one again
    # without new information — that ground is covered.
    #
    # WHAT WE DID, AND WHY IT IS GONE. 2026-08-29 added BRIDGE_RAZER_REARM_S = 10.0: an
    # unconditional razer-ON at every bridge-subnet strip every 10s, to bound the freeze. It was
    # cleared as safe by a live A/B showing no visible blink on a redundant activation — but
    # that A/B measured an H618F, the device at that address AT THAT TIME. Device identity is
    # the serial, not the address, and the address now holds a 42-segment H61D3: precisely the
    # SKU documented below as blinking on every redundant razer-ON, forever. The user reported
    # the rope "flickers dark every 10 seconds or so". It was this, aimed at the one SKU it was
    # proven unsafe for. Removed 2026-09-16.
    #
    # A 2026-09-16 attempt to keep it but fire only on evidence (missed probe / uplink change,
    # with a slow backstop) was reverted: it fired MORE, because this rope chronically misses
    # probes across the bridge so the "recent miss" gate was permanently true, and because the
    # re-assertion was broadcast to every worker and each one transmitted — two razer-ONs per
    # trigger, the second landing inside the first's re-init.
    #
    # RECOVERY IS NOW MANUAL: POST /strips/resync ("Re-sync Strips" in the Health panel) runs
    # razer-OFF then a full re-arm on every armed strip — the exact sequence proven to unstick
    # it live. The user chose this trade knowingly: a freeze now persists until he presses the
    # button, rather than self-healing within 10s, because he is normally at the rig and the
    # blink was constant while the freeze is weekly.
    #
    # Before re-adding ANY automatic resend: it must not blink the H61D3. That is the whole
    # constraint, and no amount of cleverness about WHEN to fire addresses it — the packet
    # itself is what costs a visible re-init. Per-SKU special-casing is ruled out by the user
    # ("don't treat this rope as special"); every strip is driven identically.
    # Razer activation is sent ONCE per arming (first frame after start/rearm/razer_exit), never
    # periodically: a redundant razer-ON mid-stream makes some SKUs visibly re-init streaming mode
    # (the H61D3 rope blinked once per re-send, forever — confirmed by tcpdump + live A/B).
    # Power-cycle recovery is handled by the engine's strip watchdog (_strip_watchdog_loop), which
    # probes armed strips and calls rearm() when one drops and returns. A power-cycled strip drops
    # out of streaming mode and would otherwise ignore frames until a mode change.
    RAZER_ON_PT = "uwABsQEK"    # BB 00 01 B1 01 0A — enter streaming mode
    RAZER_OFF_PT = "uwABsQAL"   # BB 00 01 B1 00 0B — leave streaming mode

    def __init__(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._lock = threading.Lock()
        # Both caches hold the TRUE requested target (pre pulse_blend transform), not whatever was
        # actually transmitted — dirty-tracking compares against the true target (so a scene
        # repeating the same true color still dedupes normally), and Beat Light's pulse_reassert()
        # re-sends from these so it always re-derives from the real target, never from its own
        # previous boosted output, and is never stomped by a scene's concurrent write (both paths
        # go through fill()/frame(), which apply whatever pulse_blend currently is).
        self._last_frame = {}  # ip -> [(r,g,b) per segment] last razer frame requested
        self._last_fill = {}   # ip -> (r,g,b,on) last whole-device color requested
        # ...and the POST-pulse_blend bytes actually transmitted, which is what the dirty checks
        # compare: a Beat Light blend change makes an otherwise-unchanged frame/fill genuinely
        # dirty (so the 40 Hz flush loop propagates the blend by itself, no extra resends), and a
        # true-color change that doesn't alter the wire bytes sends nothing.
        self._last_wire = {}       # ip -> [(r,g,b) per segment] last razer frame TRANSMITTED
        self._last_fill_wire = {}  # ip -> (r,g,b) last whole-device color TRANSMITTED
        self._last_t = {}      # ip -> monotonic time of last actual send
        self._razer_t = {}     # ip -> monotonic time razer activation was last sent
        self._rest = {}        # ip -> [bool per segment], Beat Light rest mask — see set_rest
        self.pulse_blend = 1.0   # 1.0 = normal (no effect); 0.0 = full flash peak
        self.pulse_cap = 5.0     # max peak multiplier; None = uncapped (Beat Light "hard" mode)
        self.pulse_tint = None   # the flash's tint, see _pulse_flash

    def _send_razer(self, ip, pt_b64):
        msg = json.dumps({"msg": {"cmd": "razer", "data": {"pt": pt_b64}}}).encode()
        # Counted separately from the bulbs' _TX_PKTS: strip frames were never counted at all,
        # and they are exactly the traffic the "Sparkle defeats the _last_wire dedupe, so every
        # 40Hz flush emits a full frame instead of throttling to the 1Hz keepalive" theory is
        # about. Without this the theory is untestable. Plain += under the GIL, no lock — this
        # is per-strip-per-flush-tick.
        global _TX_STRIP_FRAMES
        _TX_STRIP_FRAMES += 1
        _sendto_safe(self._sock, msg, ip, self.PORT, "razer")

    @staticmethod
    def frame_packet(colors):
        """One razer frame: the whole strip's colors in a single packet (LedFx 'pre_dreams' header)."""
        pkt = [0xBB, 0x00, 0xFA, 0xB0, 0x00, len(colors)]
        for (r, g, b) in colors:
            pkt += [int(r) & 0xFF, int(g) & 0xFF, int(b) & 0xFF]
        c = 0
        for x in pkt:
            c ^= x
        pkt.append(c)
        return bytes(pkt)

    def fill(self, ip, r, g, b, on=True, force=False):
        """Whole-device single color (the universal fallback). on=False -> near-black (keeps the
        strip powered, like the floods). Dirty-tracked + rate-capped, mirroring GoveeDriver."""
        if ip is None:
            return
        if not on:
            r, g, b = 1, 1, 1
        r, g, b = int(r), int(g), int(b)
        now = time.monotonic()
        with self._lock:
            sr, sg, sb = (r, g, b)
            if on and self.pulse_blend != 1.0:
                sr, sg, sb = _pulse_flash(r, g, b, self.pulse_cap, self.pulse_blend, self.pulse_tint)
            sr, sg, sb = int(sr), int(sg), int(sb)
            same = self._last_fill_wire.get(ip) == (sr, sg, sb)   # wire bytes — see __init__ note
            since = now - self._last_t.get(ip, 0.0)
            if not force:
                if same and since < self.KEEPALIVE_S:
                    return
                if not same and since < self.MIN_SEND_S:
                    return
            pkt = json.dumps({"msg": {"cmd": "colorwc", "data": {
                "color": {"r": sr, "g": sg, "b": sb},
                "colorTemInKelvin": 0}}}).encode()
            if not _sendto_safe(self._sock, pkt, ip, self.PORT, "colorwc"):
                return
            self._last_fill[ip] = (r, g, b, on)   # true target — see __init__ note
            self._last_fill_wire[ip] = (sr, sg, sb)
            self._last_frame.pop(ip, None)   # a whole-device fill invalidates the frame cache
            self._last_wire.pop(ip, None)
            self._last_t[ip] = now

    def set_rest(self, ip, rest):
        """Which of this strip's segments are Beat Light background rests (see frame()). Kept
        per-ip on the driver rather than passed through frame() so the flush loop's call shape,
        and every other caller of frame(), stay exactly as they were."""
        self._rest[ip] = rest

    def _arm(self, ip, now):
        """The one-time wake before the first frame; see frame(). Caller holds self._lock."""
        # pin firmware brightness before activating — dimming is done in color math,
        # so the strip's own brightness must stay 100 no matter what the Govee app did
        msg = json.dumps({"msg": {"cmd": "brightness", "data": {"value": 100}}}).encode()
        _sendto_safe(self._sock, msg, ip, self.PORT, "brightness")
        # The settle exists to let real firmware wake without flickering. There is no
        # firmware in sim, and paying it there would be actively harmful: these sleeps
        # are held UNDER self._lock, so N simulated strips serialize 0.2s x N on the
        # first flush tick — 8 strips = 1.6s of wedged flush loop, which would show up
        # as a fake stall and discredit the very telemetry being validated.
        # (Holding the global lock across these is arguably wrong for real hardware
        # too — the ritual only needs per-IP serialization — but that is a separate
        # change, and frame_late_flush spiking on every real re-arm is now visible
        # evidence for it rather than a hunch.)
        _settle = 0.0 if _SIM_WIRE else 0.1
        if _settle:
            time.sleep(_settle)
        self._send_razer(ip, self.RAZER_ON_PT)
        self._razer_t[ip] = now
        if _settle:
            time.sleep(_settle)

    def frame(self, ip, colors, force=False, keepalive=None, min_interval=None):
        """Stream one whole-strip razer frame. `colors` is a list of (r,g,b), one per resolved
        segment (its length IS the device's segment count — never hardcoded). Activates razer
        mode on the first frame after arming only: brightness -> activate -> brief settle, the
        LedFx wake ritual. Never re-sent mid-stream — a redundant razer-ON visibly re-inits
        streaming on some SKUs (H61D3 blinked once per re-send); a strip that power-cycles is
        re-armed by the engine's strip watchdog via rearm(). Identical frames are skipped until
        `keepalive` seconds (default KEEPALIVE_S), then re-sent once — an idempotent refresh
        that heals any dropped frame (no per-segment dirty tracking needed). `min_interval`
        additionally caps how often CHANGED frames may send at all; every caller currently
        leaves it None (uncapped, up to the flush loop's own 40Hz). Both overrides are kept
        because they are how a single misbehaving ip would be throttled again without
        penalising the rest — see the note above where the bridge constants used to live."""
        if ip is None or not colors:
            return 0
        if keepalive is None:
            keepalive = self.KEEPALIVE_S
        now = time.monotonic()
        with self._lock:
            if ip not in self._razer_t:
                self._arm(ip, now)
            colors = [(int(c[0]), int(c[1]), int(c[2])) for c in colors]
            send_colors = colors
            if self.pulse_blend != 1.0:
                # `resting` marks the DARK_REST_SCENES background pixels — the dark field behind
                # a spark or a chase dot. Boosting those on a beat strobes the whole strip and
                # buries the very pixel the flash is meant to pick out, so they are passed
                # through untouched and only the hero segments take the flash.
                rest = self._rest.get(ip) or ()
                send_colors = [
                    (r, g, b) if (i < len(rest) and rest[i])
                    else _pulse_flash(r, g, b, self.pulse_cap, self.pulse_blend, self.pulse_tint)
                    for i, (r, g, b) in enumerate(colors)]
            same = self._last_wire.get(ip) == send_colors   # wire bytes — see __init__ note
            since = now - self._last_t.get(ip, 0.0)
            if not force and same and since < keepalive:
                return 0
            if not force and min_interval and since < min_interval:
                return 0
            self._send_razer(ip, base64.b64encode(self.frame_packet(send_colors)).decode())
            self._last_frame[ip] = colors   # true target — see __init__ note
            self._last_wire[ip] = send_colors
            self._last_fill[ip] = None   # a razer frame invalidates the whole-device cache
            self._last_fill_wire.pop(ip, None)
            self._last_t[ip] = now
        return 1

    def frame_native(self, nat, ip, slot, colors, force=False):
        """frame() for the C++ path: `colors` is 3 bytes a piece, and the flash and the packet are
        built in C++. Same wake, same dirty check, same keepalive, same bytes sent."""
        now = time.monotonic()
        with self._lock:
            if ip not in self._razer_t:
                self._arm(ip, now)
            send = colors if self.pulse_blend == 1.0 else nat.flash(
                slot, colors, self.pulse_blend, self.pulse_cap, self.pulse_tint)
            if not force and self._last_wire.get(ip) == send \
                    and now - self._last_t.get(ip, 0.0) < self.KEEPALIVE_S:
                return 0
            global _TX_STRIP_FRAMES
            _TX_STRIP_FRAMES += 1
            _sendto_safe(self._sock, nat.packet(send), ip, self.PORT, "razer")
            self._last_wire[ip] = send
            self._last_t[ip] = now
        return 1

    def rearm(self, ip):
        """Forget an ip's razer-activation state so the next frame() redoes the full first-time
        activation (brightness pin -> razer ON -> settle -> repaint). Called by the engine's strip
        watchdog when an armed strip was observed to drop and come back (power cycle / Wi-Fi
        drop) — its razer mode died with it, and blind periodic re-activation is not an option
        (it visibly blinks some SKUs mid-stream, see frame())."""
        with self._lock:
            self._razer_t.pop(ip, None)
            self._last_frame.pop(ip, None)
            self._last_wire.pop(ip, None)
            self._last_t.pop(ip, None)

    def razer_exit(self, ip):
        """Leave streaming mode (so colorwc works again) and forget razer state. Harmless if the
        strip was never in razer mode — used when a strip stops being driven per-segment (e.g. its
        SKU toggles out of sku_per_segment) and after scans as restart insurance (a server restart
        must not strand a strip ignoring colorwc)."""
        if ip is None:
            return
        with self._lock:
            self._send_razer(ip, self.RAZER_OFF_PT)
            self._razer_t.pop(ip, None)
            self._last_frame.pop(ip, None)
            self._last_wire.pop(ip, None)

    def invalidate(self, ip):
        """Forget all cached per-segment / whole-device state for an ip so the next send repaints
        it from scratch. Used when a strip stops being driven per-segment so a later return to
        strip mode can't be silently skipped by a stale dirty cache."""
        with self._lock:
            self._last_frame.pop(ip, None)
            self._last_fill.pop(ip, None)
            self._last_wire.pop(ip, None)
            self._last_fill_wire.pop(ip, None)
            self._last_t.pop(ip, None)

    def pulse_reassert(self, final=False):
        """Beat Light: nudge strips toward the current pulse_blend. Razer-frame strips are
        deliberately NOT resent mid-ramp — the 40 Hz flush loop re-derives every frame under the
        live blend by itself (frame()'s dirty check compares post-blend wire bytes), so an extra
        resend per blend step only pushed the frame rate past the hardware-proven 40 FPS (55+ fps
        with back-to-back sub-4ms doubles, measured — part of the packet-burst overload that made
        soft mode strobe; see GoveeDriver.pulse_reassert). Fills have no flush loop, so they're
        re-sent here through fill()'s own dirty check + rate cap. `final=True` (a ramp's last
        step, hard mode's edges) forces both paths so the peak/true-color restore lands
        immediately instead of waiting out a flush tick or a rate-cap window."""
        if final:
            for ip, colors in list(self._last_frame.items()):
                if colors:
                    self.frame(ip, colors, force=True)
        for ip, last in list(self._last_fill.items()):
            if last:
                r, g, b, on = last
                self.fill(ip, r, g, b, on, force=final)


# ── The shared-memory frame bus ──────────────────────────────────────────────────
# Transport is plain shared memory, not a queue: at 100 strips x 15 segments x 40Hz a queue
# would be 4000 pickled messages/sec and would cost more than the work it carries. Main writes
# target colors into a flat byte array; workers read their own slots. Writes are single-element
# ctypes stores, atomic under the GIL, so no lock is needed on the frame data — the worst case
# is one frame showing a half-updated colour, which is invisible at 40Hz.
#
# The backing store is one mmap of a file on tmpfs (RAM-backed on the router, so no flash
# wear), NOT multiprocessing.RawArray. RawArray's handles are inherited through fork for free
# but cannot cross a spawn, and spawning is precisely what makes a worker cost 6MB instead of
# 28MB — an mmap of a named path has no inheritance semantics at all: both sides simply open
# the same file. It is also what lets a worker be a plain subprocess.Popen of this script
# rather than a multiprocessing.Process, which would re-import __main__ (i.e. all of
# stage_lighting) in the child and put the 28MB straight back.
#
# Field order is largest-alignment-first (doubles, then ints, then bytes) so every typed view
# starts on a natural boundary — mmap gives us a page-aligned base, and unaligned loads on the
# router's MIPS core are at best slow.
_LAYOUT = (
    ("pulse", ctypes.c_double, 3),
    ("ctl", ctypes.c_double, STRIP_MAX_DEVICES * _STRIP_CTL_N),
    ("stats", ctypes.c_double, STRIP_MAX_WORKERS * _STRIP_STAT_N),
    ("segn", ctypes.c_int, STRIP_MAX_DEVICES),
    # RESERVED, deliberately kept. This was a per-slot change counter bumped by write_seg /
    # write_all — 60 ctypes increments per frame at the current rig size, 1500 at the 100x15
    # target — and nothing ever read it: the worker re-reads bus.read(slot, n) unconditionally
    # on every one of its own 40Hz ticks and decides about sending downstream, in
    # StripDriver.frame's dirty check. The increments are gone; the FIELD stays, because every
    # array after it is addressed by a running offset computed from this table and both
    # processes index the same bytes — dropping it would silently shift `frame` and `outg`
    # under any worker running an older build.
    ("gen", ctypes.c_int, STRIP_MAX_DEVICES),
    ("frame", ctypes.c_ubyte, STRIP_MAX_DEVICES * STRIP_MAX_SEGS * 3),
    ("outg", ctypes.c_ubyte, STRIP_MAX_DEVICES * STRIP_MAX_SEGS),
    # Segment recipes — see DESC_MODE_* above. APPENDED, and new fields must keep being
    # appended: every array here is addressed by a running offset summed from this table, so
    # inserting anything above would silently shift `frame` and `outg` under a worker running
    # an older build. ~139KB on tmpfs, taking the bus from 37KB to ~176KB.
    ("dmode", ctypes.c_ubyte, STRIP_MAX_DEVICES * STRIP_MAX_SEGS),
    ("dcol", ctypes.c_ubyte, STRIP_MAX_DEVICES * STRIP_MAX_SEGS * 3),
    ("dpeak", ctypes.c_ubyte, STRIP_MAX_DEVICES * STRIP_MAX_SEGS),
    ("dtau", ctypes.c_float, STRIP_MAX_DEVICES * STRIP_MAX_SEGS),
    ("dt0", ctypes.c_double, STRIP_MAX_DEVICES * STRIP_MAX_SEGS),
    ("britbl", ctypes.c_double, _BRI_TBL_N),
    ("brimeta", ctypes.c_double, _BRI_META_N),
    # Beat Light rest flags, parallel to `frame`: 1 where that segment is a DARK_REST_SCENES
    # background pixel rather than the scene's own hero pixel, so the per-beat flash skips it.
    # APPENDED for the same reason as dmode above — anything inserted higher silently shifts
    # every array after it under a worker running an older build.
    ("rest", ctypes.c_ubyte, STRIP_MAX_DEVICES * STRIP_MAX_SEGS),
    # The DARK_REST_SCENES rest colour (see DESC_MODE_REST) — ONE rgb triple for the whole
    # stage, not a per-segment value, because SceneEngine._dark_rest_rgb is a function of the
    # brightness window and live_color only. Written inside set_bri_table's seqlock (before the
    # generation bump) so a worker can never pair this frame's rest colour with last frame's
    # table. Appended, for the reason given above `dmode`.
    ("drest", ctypes.c_double, 3),
    # Fireworks' comet tail (see DESC_MODE_COMET), shared by every segment of every strip: the
    # per-tail-cell colour and brightness falloff, plus the tail length and a generation.
    # Doubles, not bytes, for the colour: the render loop authors int(colour * value) from an
    # UNROUNDED gradient, so rounding it here first would round the two paths apart.
    # Republished once per blast, which is the only time either can change. Appended, for the
    # reason given above `dmode`.
    ("dgrad", ctypes.c_double, (STRIP_MAX_SEGS + 1) * 3),
    ("dfall", ctypes.c_double, STRIP_MAX_SEGS + 1),
    # tail_len, generation, period. `period` is the comet TRAIN's launch interval in seconds
    # (see DESC_MODE_COMET) — one number for the whole stage, because every strip launches on
    # the same blast cadence. Widening the LAST array in the table moves no other offset, which
    # is why the period goes here rather than into a new appended array.
    ("dgmeta", ctypes.c_double, 3),
    # Beat Light's flash tint (see _pulse_flash): weight, r, g, b; r < 0 = the complement.
    # Appended, for the reason given above `dmode`.
    ("ptint", ctypes.c_double, 4),
)


def _bus_size():
    total = 0
    for _name, ctype, n in _LAYOUT:
        total += ctypes.sizeof(ctype) * n
    return total


BUS_BYTES = _bus_size()


class StripBus:
    """Shared-memory frame bus between the main process and the strip output workers.

    Slot-indexed rather than ip-keyed: an ip is assigned a fixed slot on attach, and every
    array is indexed by that slot. Keeping the layout fixed means a remap does not have to
    reallocate or re-synchronise anything — it just rewrites the ip->slot map and bumps the
    config generation.

    `slot_of` and `_free` are main-process-only bookkeeping: they are ordinary dicts, not
    shared, because a worker's copy would go stale the moment the map changed. Workers get the
    live ip->slot map through their config channel instead."""

    def __init__(self, path, create=False):
        self.path = path
        if create:
            # O_TRUNC so a leftover file from a killed instance can't hand us its stale frame
            # data as our starting state.
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.ftruncate(fd, BUS_BYTES)
                self._mm = mmap.mmap(fd, BUS_BYTES)
            finally:
                os.close(fd)
        else:
            fd = os.open(path, os.O_RDWR)
            try:
                self._mm = mmap.mmap(fd, BUS_BYTES)
            finally:
                os.close(fd)
        off = 0
        for name, ctype, n in _LAYOUT:
            setattr(self, name, (ctype * n).from_buffer(self._mm, off))
            off += ctypes.sizeof(ctype) * n
        self.slot_of = {}          # ip -> slot (main process only)
        self._free = list(range(STRIP_MAX_DEVICES))
        self._lock = threading.Lock()
        if create:
            self.pulse[0], self.pulse[1], self.pulse[2] = 1.0, 5.0, 0.0
            self.ptint[0] = 0.0

    def close(self):
        """Drop every typed view before unmapping — ctypes keeps the buffer exported, and mmap
        refuses to close while an export is outstanding (BufferError)."""
        for name, _ctype, _n in _LAYOUT:
            setattr(self, name, None)
        try:
            self._mm.close()
        except (BufferError, ValueError):
            pass

    def unlink(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass

    # ── main-process writers ────────────────────────────────────────────────
    def attach(self, ip, n_seg):
        """Give `ip` a slot (idempotent). Returns the slot, or None if we're full."""
        with self._lock:
            slot = self.slot_of.get(ip)
            if slot is None:
                if not self._free:
                    return None
                slot = self._free.pop(0)
                self.slot_of[ip] = slot
            self.segn[slot] = min(int(n_seg), STRIP_MAX_SEGS)
            return slot

    def detach(self, ip):
        with self._lock:
            slot = self.slot_of.pop(ip, None)
            if slot is None:
                return
            self.segn[slot] = 0
            # A slot is recycled, so a stale recipe would otherwise be inherited by whatever
            # strip lands here next — the same class of bug _bus_attach's force-repaint fixed
            # for the frame bytes.
            self.clear_desc_slot(slot)
            self._free.append(slot)

    def write_seg(self, slot, seg, col):
        o = (slot * STRIP_MAX_SEGS + (seg - 1)) * 3
        self.frame[o] = col[0] & 255
        self.frame[o + 1] = col[1] & 255
        self.frame[o + 2] = col[2] & 255

    def write_all(self, slot, col, n):
        o = slot * STRIP_MAX_SEGS * 3
        r, g, b = col[0] & 255, col[1] & 255, col[2] & 255
        self.frame[o:o + n * 3] = bytes((r, g, b)) * n

    def read(self, slot, n):
        o = slot * STRIP_MAX_SEGS * 3
        raw = bytes(self.frame[o:o + n * 3])
        return [(raw[i * 3], raw[i * 3 + 1], raw[i * 3 + 2]) for i in range(n)]

    def write_rest(self, slot, seg, resting):
        self.rest[slot * STRIP_MAX_SEGS + (seg - 1)] = 1 if resting else 0

    def write_rest_all(self, slot, resting, n):
        o = slot * STRIP_MAX_SEGS
        self.rest[o:o + n] = bytes((1 if resting else 0,)) * n

    def read_rest(self, slot, n):
        o = slot * STRIP_MAX_SEGS
        return [bool(v) for v in self.rest[o:o + n]]

    def set_ctl(self, slot, slew_s=None, entry_until=None, dim_until=None, dim_frac=None):
        b = slot * _STRIP_CTL_N
        if slew_s is not None:
            self.ctl[b] = slew_s
        if entry_until is not None:
            self.ctl[b + 1] = entry_until
        if dim_until is not None:
            self.ctl[b + 2] = dim_until
        if dim_frac is not None:
            self.ctl[b + 3] = dim_frac

    def set_ctl_all(self, **kw):
        """Same, applied to every attached slot — the scene-switch case, where slew/entry/dim are
        engine-wide scalars rather than per-strip values."""
        for slot in list(self.slot_of.values()):
            self.set_ctl(slot, **kw)

    def set_outgoing(self, slot, seg, on):
        self.outg[slot * STRIP_MAX_SEGS + (seg - 1)] = 1 if on else 0

    def clear_outgoing(self):
        self.outg[:] = bytes(len(self.outg))

    # ── segment recipes ─────────────────────────────────────────────────────
    def write_desc(self, slot, seg, col, t0, tau, peak=1.0):
        """Describe one segment as a sawtooth envelope (see DESC_MODE_SAW).

        `col` is the segment's colour at FULL freshness — the worker authors the value down
        the envelope from there, so this is written once per behaviour change rather than once
        per frame. peak is 0..1 and quantises to 1/255, which is finer than the 8-bit output
        it ends up driving."""
        i = slot * STRIP_MAX_SEGS + (seg - 1)
        o = i * 3
        self.dcol[o] = col[0] & 255
        self.dcol[o + 1] = col[1] & 255
        self.dcol[o + 2] = col[2] & 255
        self.dt0[i] = float(t0)
        self.dtau[i] = float(tau)
        p = int(round(peak * 255.0))
        self.dpeak[i] = 0 if p < 0 else (255 if p > 255 else p)
        # Mode LAST: it is the flag the worker gates on, so every field it will read is
        # already in place by the time the recipe becomes live. The two processes share these
        # bytes with no lock, and this ordering is what makes that safe.
        self.dmode[i] = DESC_MODE_SAW

    def write_desc_rest(self, slot, seg):
        """Describe one segment as a background rest (see DESC_MODE_REST).

        No colour, no clock: a resting segment shows the published rest colour and holds it
        until its mode changes. That is the whole reason a mostly-dark scene is cheap to
        describe — Sparkle's ~70% dark segments become one byte each, written once when they
        go dark rather than repainted black on every one of the render loop's frames."""
        self.dmode[slot * STRIP_MAX_SEGS + (seg - 1)] = DESC_MODE_REST

    def write_desc_comet(self, slot, seg, t0, rate):
        """Describe one segment as a point on Fireworks' comet path (see DESC_MODE_COMET).

        `t0` is the CLOCK_MONOTONIC instant the comet's head reaches THIS segment and `rate` is
        the head's speed in cells/sec. Between them they give the worker the segment's distance
        behind the head at any later instant, which is all it needs — the tail's shape and
        colour come from the published table. Written once per blast per segment, and it covers
        the whole blast: before the head arrives and after the tail has passed, the same recipe
        evaluates to the rest level."""
        i = slot * STRIP_MAX_SEGS + (seg - 1)
        self.dt0[i] = float(t0)
        self.dtau[i] = float(rate)
        self.dmode[i] = DESC_MODE_COMET     # mode last — see write_desc

    def set_comet_table(self, grad, fall, tail_len, period=0.0):
        """Publish Fireworks' tail: colour and brightness falloff per tail cell (main only).

        Once per blast, not per frame — the gradient only moves when the blast colour, the
        drift or the tail length does. The generation is bumped LAST and read on both sides of
        the copy, the same seqlock set_bri_table uses, so a worker can never pair half of one
        blast's gradient with half of the next one's."""
        n = min(len(fall), STRIP_MAX_SEGS + 1)
        for k in range(n):
            o = k * 3
            self.dgrad[o] = float(grad[k][0])
            self.dgrad[o + 1] = float(grad[k][1])
            self.dgrad[o + 2] = float(grad[k][2])
            self.dfall[k] = float(fall[k])
        self.dgmeta[0] = float(tail_len)
        self.dgmeta[2] = float(period)
        self.dgmeta[1] += 1

    def read_comet(self):
        """(generation, tail_len, grad, fall, period) — or None if no tail is published yet.

        None rather than a default for the same reason read_bri returns None: a worker drawing
        a made-up tail would paint a convincing wrong comet."""
        gen = self.dgmeta[1]
        if gen <= 0:
            return None
        tail_len = int(self.dgmeta[0])
        grad = list(self.dgrad)
        fall = list(self.dfall)
        period = self.dgmeta[2]
        if self.dgmeta[1] != gen:
            return None                  # torn read; the caller keeps what it had
        return gen, tail_len, grad, fall, period

    def clear_desc(self, slot, seg):
        """Drop one segment's recipe — the `frame` array becomes authoritative for it again."""
        self.dmode[slot * STRIP_MAX_SEGS + (seg - 1)] = DESC_MODE_COLOUR

    def clear_desc_slot(self, slot):
        """Drop every recipe on one strip. Used on detach and on a scene switch, so a new
        scene can never inherit the previous one's envelopes."""
        o = slot * STRIP_MAX_SEGS
        self.dmode[o:o + STRIP_MAX_SEGS] = bytes(STRIP_MAX_SEGS)

    def clear_desc_all(self):
        self.dmode[:] = bytes(len(self.dmode))

    def has_desc(self, slot, n):
        """Whether any of the first `n` segments of `slot` carries a recipe. Lets the worker
        skip the whole envelope path for a strip that is still painted the old way."""
        o = slot * STRIP_MAX_SEGS
        return any(self.dmode[o:o + n])

    def set_bri_table(self, tbl, ceiling, live_color, rest_color=(0, 0, 0)):
        """Publish the strip brightness table for the workers (main process only).

        Cheap and rare: SceneEngine._bri_new_v_table already caches on the thumb positions, so
        this is called when the table is genuinely rebuilt, not per frame.

        The generation is bumped LAST and read by the worker on both sides of its copy — a
        seqlock. Without it a worker can copy half of an old table and half of a new one during
        a brightness ease, and the resulting colour belongs to neither."""
        self.britbl[:_BRI_TBL_N] = tbl[:_BRI_TBL_N]
        self.brimeta[0] = float(ceiling)
        self.brimeta[1] = float(live_color[0])
        self.brimeta[2] = float(live_color[1])
        self.brimeta[3] = float(live_color[2])
        self.drest[0] = float(rest_color[0])
        self.drest[1] = float(rest_color[1])
        self.drest[2] = float(rest_color[2])
        self.brimeta[4] += 1

    def read_bri(self):
        """(generation, table, ceiling, live_color, rest_color) — or None if nothing published.

        Returns None rather than a default table on purpose: a worker that evaluates recipes
        against a made-up brightness window would paint plausible-looking wrong colours, which
        is exactly the failure this whole design is trying not to have. No table means fall
        back to the frame bytes."""
        gen = self.brimeta[4]
        if gen <= 0:
            return None
        tbl = list(self.britbl)
        ceiling = self.brimeta[0]
        live = (self.brimeta[1], self.brimeta[2], self.brimeta[3])
        rest = (int(self.drest[0]), int(self.drest[1]), int(self.drest[2]))
        if self.brimeta[4] != gen:
            return None                  # torn read; the caller keeps what it had
        return gen, tbl, ceiling, live, rest

    def set_pulse_tint(self, tint):
        """Beat Light's flash tint for the workers: None or (w, r, g, b), see _pulse_flash.
        The weight goes last so a worker never reads a new weight with an old colour."""
        if tint is None:
            self.ptint[0] = 0.0
            return
        self.ptint[1], self.ptint[2], self.ptint[3] = tint[1], tint[2], tint[3]
        self.ptint[0] = tint[0]

    def set_pulse(self, blend, cap, bump=False):
        self.pulse[0] = blend
        self.pulse[1] = -1.0 if cap is None else cap
        if bump:
            self.pulse[2] += 1


def _saw_frac(t0, tau, now):
    """Sawtooth freshness: 1.0 at t0, falling linearly to 0.0 at t0+tau, clamped.

    Transcribed from SceneEngine._saw_frac. Kept character-for-character rather than
    "equivalent", because the two run in different processes against the same clock and any
    difference shows up as strips that look subtly wrong sometimes."""
    if tau <= 0:
        return 1.0
    x = (now - t0) / tau
    if x <= 0.0:
        return 1.0
    return 0.0 if x >= 1.0 else (1.0 - x)


def _env_rgb(r, g, b, frac, peak):
    """SceneEngine._set_slot_env's value authoring: put the colour's VALUE at `frac` along
    [BRI_REF_MIN .. peak], hue preserved. Returns ints, same truncation as the original."""
    m = r if r > g else g
    if b > m:
        m = b
    if m > 0:
        f = 0.0 if frac < 0.0 else (1.0 if frac > 1.0 else frac)
        target_v = BRI_REF_MIN + (peak - BRI_REF_MIN) * f
        scale = (target_v * 255.0) / m
        return int(r * scale), int(g * scale), int(b * scale)
    return r, g, b


def _bri_lut_apply(r, g, b, tbl, live_color):
    """SceneEngine._bri_apply's LIT path, driven by the published table.

    Only the lit path exists here, and that is a load-bearing restriction, not an omission.
    The branches left behind in the main process are the ones that need scene state:
      · current == 'off'              — the whole scene bypasses the window
      · on == False                   — a cell the scene turned off
      · DARK_REST_SCENES              — an off cell rests at the min floor, not a table entry
    Main only describes a segment when none of those apply (see the eligibility rule where
    recipes are written), so a described segment is always on this path.

    Returns (r, g, b, on)."""
    m = r if r > g else g
    if b > m:
        m = b
    new_v = tbl[m if 0 <= m <= 255 else (0 if m < 0 else 255)]
    if new_v < 0.0:
        return 0, 0, 0, False            # min thumb pulled to 0 -> genuine off stays off
    lo = r if r < g else g
    if b < lo:
        lo = b
    if m <= 0 or (m - lo) <= 2:          # off, or greyscale (no hue) — borrow the scene colour
        r, g, b = live_color
        m = r if r > g else g
        if b > m:
            m = b
        if m <= 0:
            r = g = b = 255
            m = 255
    scale = (new_v * 255.0) / m
    return int(r * scale), int(g * scale), int(b * scale), True


def _comet_rgb(t0, rate, comet, tbl, live_color, rest_color, now, period=0.0):
    """One segment of Fireworks' comet, evaluated (see DESC_MODE_COMET).

    `t0` is when the FIRST head reached this segment and `rate` its speed in cells/sec, so
    j = rate * (now - t0) is how far behind that head this segment is, in cells, right now.
    `period` is the train's launch interval: with it the age is wrapped into one period, so j
    is measured from the NEAREST head instead — the one the render loop's max-blend keeps.
    period <= 0 means a single comet and is byte-for-byte the old behaviour. The wrap is a
    no-op for the first period after t0 (age // period is 0 there), so a segment can never show
    a phantom comet from before the train actually started.
    `comet` is (tail_len, grad, fall) as published by SceneEngine._desc_publish_comet; None
    means no tail has been published and the segment rests rather than inventing one.

    Transcribed from _fireworks_strips' seg_val/seg_rgb loop and exact, not equivalent —
    see the DESC_MODE_COMET note for why two table lookups reproduce that whole loop."""
    v = 0.0
    k = 0
    grad = None
    if comet is not None:
        tail_len, grad, fall = comet
        age = now - t0
        wrapped = False
        if period > 0.0 and age >= 0.0:
            age -= period * (age // period)      # measure from the nearest head behind us
            wrapped = True
            # An age that is an EXACT multiple of the period can floor one short in binary
            # floating point, leaving a residue of very nearly a whole period rather than zero
            # -- i.e. reporting "the tail has just finished passing" at the very instant a head
            # arrives, which is a dark frame in the middle of the comet, not a rounding error.
            # Snap it. The window is 1us, which at any real rate is under 1e-5 of a cell.
            if age > period - 1e-6:
                age = 0.0
        j = age * rate
        # Floor, not truncation: a segment just AHEAD of the head sits at a slightly negative
        # j and still catches the head cell's fractional weight, exactly as floor(pos - k)
        # does in the render loop. int() rounds toward zero and would light its neighbour.
        k1 = int(j // 1.0)
        phi = j - k1
        a = fall[k1] * (1.0 - phi) if 0 <= k1 <= tail_len else 0.0
        k2 = k1 + 1
        b = fall[k2] * phi if 0 <= k2 <= tail_len else 0.0
        # Ties go to k1: the render loop scans tail cells head-first and overwrites only on a
        # strict >, so the cell nearer the head keeps the segment.
        k, v = (k1, a) if a >= b else (k2, b)
        # The segment the NEXT head is moving onto. Wrapping measures from the nearest head
        # BEHIND us, which loses the slightly-negative-j case above whenever a train is running:
        # the cell the head is part way into reads as "a whole period behind", i.e. far past the
        # tail, and goes dark. The render loop's max-blend lights it with the head cell's
        # fractional weight, so the head fades into each new cell instead of stepping onto it.
        # Only ever one cell per head, so the extra lookups are gated on that (2026-09-20, found
        # by sweeping whole flights against the render loop in hil/test_fireworks_reanchor.py).
        if wrapped:
            jn = j - period * rate               # negative: the head has not arrived yet
            if jn > -1.0:
                phn = jn + 1.0                   # floor(jn) == -1, so phi is jn - (-1)
                bn = fall[0] * phn               # k1 == -1 is out of range; only k2 == 0 lights
                if bn > v:
                    k, v = 0, bn
    if v <= 0.001 or grad is None:
        return rest_color                   # between comets — the same dark rest
    o = k * 3
    r, g, b, on = _bri_lut_apply(int(grad[o] * v), int(grad[o + 1] * v), int(grad[o + 2] * v),
                                 tbl, live_color)
    return (r, g, b) if on else (0, 0, 0)


def _desc_target(bus, slot, n, now, bri, frame):
    """The target colours for one strip, evaluating any segments that carry a recipe.

    `frame` is what bus.read(slot, n) gave — the authority for every segment still in
    DESC_MODE_COLOUR, so a strip can be half-described without anything special happening at
    the boundary. `bri` is (tbl, live_color, rest_color, comet, comet_period) — the first
    three from read_bri(), the last two from read_comet() (comet None, in which case comet
    recipes fall back to the rest level rather than inventing a tail). With no table published this is never called
    and the frame bytes stand.

    This is the whole point of Lever B: these colours change on every one of the worker's own
    40Hz ticks without the render loop touching them."""
    tbl, live_color, rest_color, comet, comet_period = bri
    base = slot * STRIP_MAX_SEGS
    out = frame
    for i in range(n):
        mode = bus.dmode[base + i]
        if mode == DESC_MODE_COMET:
            j = base + i
            out[i] = _comet_rgb(bus.dt0[j], bus.dtau[j], comet, tbl, live_color, rest_color,
                                now, comet_period)
            continue
        if mode == DESC_MODE_REST:
            # Static by design — it does NOT animate (see SceneEngine._dark_rest_rgb). It is
            # still evaluated here every tick rather than written into the frame array once,
            # because the rest colour follows live_color and the brightness thumbs, and this
            # is the only place that sees them change without the render loop being involved.
            out[i] = rest_color
            continue
        if mode != DESC_MODE_SAW:
            continue
        j = base + i
        o = j * 3
        frac = _saw_frac(bus.dt0[j], bus.dtau[j], now)
        r, g, b = _env_rgb(bus.dcol[o], bus.dcol[o + 1], bus.dcol[o + 2],
                           frac, bus.dpeak[j] / 255.0)
        r, g, b, on = _bri_lut_apply(r, g, b, tbl, live_color)
        out[i] = (r, g, b) if on else (0, 0, 0)
    return out


def _strip_worker_slew(bus, wire, dim_snap, slot, target, dt, now):
    """Per-segment ease toward `target` — the worker-process twin of SceneEngine._slew_toward.

    Same shape and same arithmetic, reading the shared control block instead of engine
    attributes, with `wire` (currently-displayed float color) and `dim_snap` passed in as the
    caller's own state. Module-level rather than a closure so the two implementations can be run
    against each other directly — see hil/test_strip_slew_parity.py, which exists because a
    silent divergence here would show up as "the strips look slightly wrong sometimes", which is
    close to undebuggable after the fact.

    Plain RGB lerp, NOT an HSV blend: this runs for every segment of every strip on every tick,
    and two colorsys conversions per segment here previously spiked the router's load from ~3
    to 18+."""
    b = slot * _STRIP_CTL_N
    slew_s, entry_until = bus.ctl[b], bus.ctl[b + 1]
    dim_until, dim_frac = bus.ctl[b + 2], bus.ctl[b + 3]
    cur = wire.get(slot)
    if cur is None or len(cur) != len(target):
        wire[slot] = [(float(r), float(g), float(b_)) for (r, g, b_) in target]
        return target
    if now < dim_until:
        # Snapshot the displayed color the first tick of each dim window and ease toward a
        # dimmed copy of THAT, not of the live (already-easing) wire — otherwise the target
        # chases the value it's being lerped into and the ease never lands.
        snap = dim_snap.get(slot)
        if snap is None or snap[0] != dim_until:
            snap = (dim_until, [(r * dim_frac, g * dim_frac, b_ * dim_frac)
                                for (r, g, b_) in cur])
            dim_snap[slot] = snap
        tgt = snap[1]
        out = []
        alpha = min(1.0, (dt / STRIP_DIM_EASE_S) * 3.0)
        for i in range(len(target)):
            cr, cg, cb = cur[i]
            dr, dg, db = tgt[i] if i < len(tgt) else (0.0, 0.0, 0.0)
            cr += (dr - cr) * alpha
            cg += (dg - cg) * alpha
            cb += (db - cb) * alpha
            cur[i] = (cr, cg, cb)
            out.append((int(round(cr)), int(round(cg)), int(round(cb))))
        return out
    entry_active = now < entry_until
    if not entry_active and slew_s <= 0:
        wire[slot] = [(float(r), float(g), float(b_)) for (r, g, b_) in target]
        return target
    obase = slot * STRIP_MAX_SEGS
    out = []
    for i, (tr, tg, tb) in enumerate(target):
        if entry_active and not bus.outg[obase + i]:
            s = max(slew_s, STRIP_ENTRY_FADE_S)
        else:
            s = slew_s
        cr, cg, cb = cur[i]
        if s <= 0:
            cr, cg, cb = float(tr), float(tg), float(tb)
        else:
            alpha = min(1.0, (dt / s) * 3.0)
            cr += (tr - cr) * alpha
            cg += (tg - cg) * alpha
            cb += (tb - cb) * alpha
        cur[i] = (cr, cg, cb)
        out.append((int(round(cr)), int(round(cg)), int(round(cb))))
    return out


# ── The same maths in C++ (native/strips.cpp) ─────────────────────────────────────
NATIVE_VERSION = 2


def native_lib():
    """The compiled maths, or None: not built on this machine, an older build, or STAGE_NATIVE=0."""
    if os.environ.get("STAGE_NATIVE") == "0":
        return None
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", "build",
                        "strips-%s-%s.so" % (sys.platform, os.uname().machine))
    try:
        lib = ctypes.CDLL(path)
        if lib.sl_native_version() != NATIVE_VERSION:
            return None
        return lib
    except (OSError, AttributeError):
        return None


class NativeWindow:
    """The strip brightness window over a whole strip at once, in C++ (sl_window). For the main
    program's _paint_field; None from native_window() means it does the same in Python."""

    def __init__(self, lib):
        p = ctypes.c_void_p
        lib.sl_window.argtypes = [ctypes.c_char_p, ctypes.c_int, p, p, p, p]
        self._fn = lib.sl_window
        self._tbl = self._tbl_c = None

    def __call__(self, raw, n, tbl, live):
        """raw: 3 bytes a segment. Returns (3 windowed bytes a segment, dark flags or None)."""
        if tbl is not self._tbl:                # one list object per thumb position, see _bri_new_v_table
            self._tbl_c, self._tbl = (ctypes.c_double * 256)(*tbl), tbl
        out, dark = ctypes.create_string_buffer(n * 3), ctypes.create_string_buffer(n)
        k = self._fn(raw, n, self._tbl_c, (ctypes.c_double * 3)(*live), out, dark)
        return out.raw, (dark.raw if k else None)


def native_window():
    lib = native_lib()
    return NativeWindow(lib) if lib is not None else None


class NativeStrips:
    """_desc_target + _strip_worker_slew + the flash + the packet, in C++. Holds each strip's
    displayed colours itself (the worker's `wire` and `dim_snap`), so use one or the other."""

    def __init__(self, bus, lib):
        d, i, p = ctypes.c_double, ctypes.c_int, ctypes.c_void_p
        lib.sl_strips_new.restype = p
        lib.sl_strips_new.argtypes = [i, i, i] + [p] * 9
        lib.sl_strips_free.argtypes = [p]
        lib.sl_strips_forget.argtypes = [p, i]
        lib.sl_strips_bri.argtypes = [p, p, p, p]
        lib.sl_strips_comet.argtypes = [p, i, p, p, d]
        lib.sl_strips_colors.argtypes = [p, i, i, d, d, p]
        lib.sl_strips_flash.argtypes = [p, i, i, ctypes.c_char_p, d, d, d, d, d, d, p]
        lib.sl_strips_packet.argtypes = [ctypes.c_char_p, i, p, i]
        self._lib = lib
        self._bri_gen = self._comet_gen = None
        self._out = (ctypes.c_ubyte * (STRIP_MAX_SEGS * 3))()
        self._pkt = ctypes.create_string_buffer(STRIP_MAX_SEGS * 4 + 100)
        self._ctx = lib.sl_strips_new(STRIP_MAX_DEVICES, STRIP_MAX_SEGS, _STRIP_CTL_N, *[
            ctypes.addressof(getattr(bus, a)) for a in
            ("frame", "rest", "outg", "dmode", "dcol", "dpeak", "dtau", "dt0", "ctl")])
        if not self._ctx:
            raise RuntimeError("native strips: too many segments")

    def set_bri(self, bri):
        if bri is not None and bri[0] != self._bri_gen:
            self._bri_gen = bri[0]
            self._lib.sl_strips_bri(self._ctx, (ctypes.c_double * 256)(*bri[1]),
                                    (ctypes.c_double * 3)(*bri[3]), (ctypes.c_int * 3)(*bri[4]))

    def set_comet(self, gen, comet, period):
        if comet is not None and gen != self._comet_gen:
            self._comet_gen = gen
            k = STRIP_MAX_SEGS + 1
            grad, fall = list(comet[1])[:k * 3], list(comet[2])[:k]
            self._lib.sl_strips_comet(self._ctx, comet[0], (ctypes.c_double * (k * 3))(*grad),
                                      (ctypes.c_double * k)(*fall), period)

    def colors(self, slot, n, now, dt):
        self._lib.sl_strips_colors(self._ctx, slot, n, now, dt, self._out)
        return ctypes.string_at(self._out, n * 3)

    def flash(self, slot, colors, blend, cap, tint):
        w, r, g, b = tint if tint is not None else (0.0, 0.0, 0.0, 0.0)
        self._lib.sl_strips_flash(self._ctx, slot, len(colors) // 3, colors, blend,
                                  -1.0 if cap is None else cap, w, r, g, b, self._out)
        return ctypes.string_at(self._out, len(colors))

    def packet(self, colors):
        n = self._lib.sl_strips_packet(colors, len(colors) // 3, self._pkt, len(self._pkt))
        return self._pkt.raw[:n]

    def forget(self, slot):
        self._lib.sl_strips_forget(self._ctx, slot)

    def close(self):
        if self._ctx:
            self._lib.sl_strips_free(self._ctx)
            self._ctx = None


# ── The worker process ───────────────────────────────────────────────────────────
# Control channel is this process's STDIN, carrying newline-delimited JSON, and that choice
# does three jobs at once that previously needed three mechanisms:
#
#   · a config message (a JSON object) replaces the multiprocessing.Queue
#   · an EMPTY line is the Beat Light wake — a strip flash has to go out now, not on the next
#     25ms boundary, and a tight sub-poll would burn a real slice of a MIPS core doing nothing
#     99% of the time. select() on one fd gives an Event's semantics for free.
#   · EOF is "stop", and that one is the important one: it means an orphaned worker whose
#     parent died — killed by SIGKILL, replaced by os.execv, OOM-killed — notices and exits by
#     itself. The forked design needed the parent to stay alive and well enough to reap its
#     children, which is exactly what it wasn't during the failures that mattered.
_CFG_POLL_S = 0.25          # config is slow-moving by definition; see the drain loop
_TICK_S = 0.025             # 40Hz


def _worker_log(path, line):
    """Append to the crash log without importing the program that owns it. Never raises."""
    if not path:
        return
    try:
        with open(path, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))
    except OSError:
        pass


def _read_msgs(stdin_fd, buf, timeout):
    """Wait up to `timeout` for control input, then drain everything already buffered.

    Returns (messages, woken, eof). `buf` is a mutable bytearray carried across calls: a pipe
    write is not guaranteed to arrive as whole lines, so a partial tail has to survive until
    the rest of it shows up.
    """
    msgs, woken, eof = [], False, False
    # Block once for the tick's remaining time, then keep reading with a zero timeout until the
    # pipe is drained — so a burst of config plus wakes is consumed in one pass rather than one
    # message per 25ms tick.
    wait = max(0.0, timeout)
    while True:
        try:
            ready = select.select([stdin_fd], [], [], wait)[0]
        except (OSError, ValueError):
            return msgs, woken, True
        if not ready:
            break
        try:
            chunk = os.read(stdin_fd, 65536)
        except OSError:
            return msgs, woken, True
        if not chunk:
            eof = True                # writer closed: the parent is gone (see the block above)
            break
        buf.extend(chunk)
        wait = 0.0
    # Parse whole lines only. A pipe write is not guaranteed to arrive line-aligned, so a
    # partial tail stays in `buf` and is completed by a later call.
    while True:
        nl = buf.find(b"\n")
        if nl < 0:
            break
        line = bytes(buf[:nl])
        del buf[:nl + 1]
        if not line.strip():
            woken = True              # bare newline = pulse wake
            continue
        try:
            msgs.append(json.loads(line.decode()))
        except ValueError:
            pass                      # a malformed line must never stop the show
    return msgs, woken, eof


def apply_msgs(cfg, msgs):
    """Fold control messages into `cfg`; return the (rearm ips, forget slots) they carried.

    Separate from the loop so the parent's side of this contract can be tested against the
    exact code the worker runs — the failure this guards against is not a crash but a worker
    quietly holding stale state (which strips it owns, whether one is armed), which is how the
    strips ended up black after a remap.
    """
    rearm, forget = [], []
    for msg in msgs:
        # "rearm"/"forget" are events, not state, so they're collected out of the message
        # rather than merged into cfg. rearm exists because the razer-activation handshake
        # lives in each process's own StripDriver: the main process is the thing that detects a
        # strip having power-cycled (or takes one out of streaming mode itself, during a
        # remap), so it has to forward that here or this worker goes on streaming frames at a
        # strip that stopped listening.
        rearm.extend(msg.pop("rearm", ()))
        forget.extend(msg.pop("forget", ()))
        if "sim_wire" in msg:
            sim_set(msg.pop("sim_wire"), msg.pop("sim_ips", ()))
        if "air_ips" in msg:
            air_set(msg.pop("air_ips"), msg.pop("air_catcher", None))
        # JSON has no set type, so the two set-valued fields arrive as lists.
        for key in ("bridge", "suppress"):
            if key in msg:
                msg[key] = set(msg[key])
        cfg.update(msg)
    return rearm, forget


def worker_main(bus_path, wid, n_workers, log_path=None, stdin_fd=0):
    """One strip output worker. Owns every strip whose slot satisfies slot %% n_workers == wid.

    Runs the identical pipeline the in-process flush loop ran — read targets, ease them
    (_strip_worker_slew), honour disabled segments and per-device delay, hand to StripDriver —
    but on its own core, with its own socket, for its own shard. Nothing here touches the scene
    engine; the only inputs are the shared mapping and the control channel.

    Deliberately defensive: this process must never be able to take down the show. Every
    iteration is wrapped, and a crash is left to the parent's watchdog to relaunch."""
    try:
        os.nice(-2)                      # output pacing matters more than background work
    except OSError:
        pass
    bus = StripBus(bus_path)
    drv = StripDriver()
    nat = None                           # the C++ maths; None = everything below runs in Python
    try:
        lib = native_lib()
        if lib is not None:
            nat = NativeStrips(bus, lib)
    except Exception as e:
        _worker_log(log_path, "strip worker %d: C++ maths not used: %r" % (wid, e))
    cfg = {"ips": {}, "delay": {}, "bridge": set(), "disabled": {}, "suppress": set(),
           # Wire rate, pushed from the parent (SceneEngine.strip_flush_hz). Defaulted
           # here so a worker that somehow ticks before its first config still streams at
           # the rate every other part of this file assumes.
           "flush_hz": 1.0 / _TICK_S}
    wire = {}                            # slot -> [(r,g,b) floats] currently displayed
    dim_snap = {}                        # slot -> (dim_until, [target floats]) for the dim ease
    delay_hist = {}
    bri = None                           # (generation, table, ceiling, live_color, rest_color)
    comet = None                         # (tail_len, grad, fall) — Fireworks' tail, or None
    comet_gen = -1.0
    comet_period = 0.0                   # the train's launch interval — see DESC_MODE_COMET
    last_pulse_seq = -1.0
    sbase = wid * _STRIP_STAT_N
    stats = bus.stats
    prev_t = time.monotonic()
    next_tick = prev_t + _TICK_S
    inbuf = bytearray()

    while True:
        try:
            now = time.monotonic()
            dt = now - prev_t
            prev_t = now
            blend, cap, pseq = bus.pulse[0], bus.pulse[1], bus.pulse[2]
            drv.pulse_blend = blend
            drv.pulse_cap = None if cap < 0 else cap
            tw = bus.ptint[0]
            drv.pulse_tint = (tw, bus.ptint[1], bus.ptint[2], bus.ptint[3]) if tw > 0.0 else None
            forced = (pseq != last_pulse_seq)
            last_pulse_seq = pseq
            # Refresh the brightness table only when its generation moves. A torn read returns
            # None and we keep the copy we had — one tick of a slightly-stale window is
            # invisible, half of two windows is not.
            if bri is None or bus.brimeta[4] != bri[0]:
                fresh = bus.read_bri()
                if fresh is not None:
                    bri = fresh
            # Same shape, same reason — once per blast rather than once per tick, and a torn
            # read leaves the previous tail standing for one tick.
            if bus.dgmeta[1] != comet_gen:
                fresh = bus.read_comet()
                if fresh is not None:
                    comet_gen, comet, comet_period = fresh[0], fresh[1:4], fresh[4]
            if nat is not None:
                nat.set_bri(bri)
                nat.set_comet(comet_gen, comet, comet_period)
            sent = 0
            for ip, slot in cfg["ips"].items():
                if slot % n_workers != wid or ip in cfg["suppress"]:
                    continue
                n = bus.segn[slot]
                if n <= 0:
                    continue
                if nat is not None:
                    # The same steps as below, in C++ (see NativeStrips).
                    colors = nat.colors(slot, n, now, dt)
                    off_idx = cfg["disabled"].get(ip)
                    if off_idx:
                        ba = bytearray(colors)
                        for k in off_idx:
                            if 0 <= k < n:
                                ba[k * 3:k * 3 + 3] = b"\0\0\0"
                        colors = bytes(ba)
                    delay = cfg["delay"].get(ip, 0.0)
                    if delay > 0:
                        dq = delay_hist.setdefault(ip, deque())
                        dq.append((now, colors))
                        colors = None
                        while dq and dq[0][0] <= now - delay:
                            colors = dq.popleft()[1]
                        while len(dq) > 200:
                            dq.popleft()
                    else:
                        delay_hist.pop(ip, None)
                    if colors is not None:
                        sent += drv.frame_native(nat, ip, slot, colors, force=forced)
                    continue
                target = bus.read(slot, n)
                # Lever B: segments carrying a recipe are evaluated HERE, on this worker's own
                # 40Hz tick, instead of being repainted by the render loop every frame. With no
                # recipes (or no published brightness table) this is exactly the old path.
                if bri is not None and bus.has_desc(slot, n):
                    target = _desc_target(bus, slot, n, now,
                                          (bri[1], bri[3], bri[4], comet, comet_period),
                                          target)
                colors = _strip_worker_slew(bus, wire, dim_snap, slot, target, dt, now)
                # Beat Light rest mask for this strip, read every tick alongside the colors so a
                # segment crossing in/out of "resting" takes effect on the very next frame.
                drv.set_rest(ip, bus.read_rest(slot, n))
                off_idx = cfg["disabled"].get(ip)
                if off_idx:
                    for k in off_idx:
                        if 0 <= k < len(colors):
                            colors[k] = (0, 0, 0)
                # Every strip is driven identically now — no bridge special case. See the
                # note where BRIDGE_KEEPALIVE_S/BRIDGE_MIN_SEND_S used to live for what was
                # removed and how to put it back per-ip if the bridged strip misbehaves.
                keepalive = None            # -> StripDriver.frame's KEEPALIVE_S default
                min_interval = None         # -> uncapped, i.e. the flush loop's own 40Hz
                delay = cfg["delay"].get(ip, 0.0)
                if delay <= 0:
                    delay_hist.pop(ip, None)
                    sent += drv.frame(ip, colors, force=forced, keepalive=keepalive,
                                      min_interval=min_interval) or 0
                    continue
                dq = delay_hist.setdefault(ip, deque())
                dq.append((now, colors))
                send = None
                while dq and dq[0][0] <= now - delay:
                    send = dq.popleft()
                while len(dq) > 200:
                    dq.popleft()
                if send is not None:
                    sent += drv.frame(ip, send[1], force=forced, keepalive=keepalive,
                                      min_interval=min_interval) or 0
            stats[sbase] += 1
            stats[sbase + 1] += sent
            try:
                stats[sbase + 4] = time.clock_gettime(time.CLOCK_THREAD_CPUTIME_ID)
            except (AttributeError, OSError):
                pass
            stats[sbase + 5] = now
            stats[sbase + 6] = float(_AIR_TX)
        except Exception as e:
            _worker_log(log_path, "strip worker %d error (continuing): %r" % (wid, e))

        now = time.monotonic()
        # Live from config, so turning the knob takes effect on the next tick. Lateness is
        # judged against the CURRENT period too — at a lower rate a tick 25ms behind is simply
        # not late, and counting it would make frame_late_flush fire because someone turned a
        # dial rather than because anything went wrong.
        tick_s = 1.0 / max(1.0, float(cfg.get("flush_hz") or (1.0 / _TICK_S)))
        if now - next_tick > tick_s:
            stats[sbase + 2] += 1
            stats[sbase + 3] = max(stats[sbase + 3], (now - next_tick) * 1000.0)
            next_tick = now + tick_s
        else:
            next_tick += tick_s

        try:
            msgs, _woken, eof = _read_msgs(stdin_fd, inbuf,
                                           max(0.0, next_tick - time.monotonic()))
        except Exception as e:
            _worker_log(log_path, "strip worker %d control-channel error: %r" % (wid, e))
            msgs, eof = [], False
        if eof:
            _worker_log(log_path, "strip worker %d: control channel closed, exiting" % wid)
            break
        try:
            rearm, forget = apply_msgs(cfg, msgs)
            for ip in rearm:
                drv.rearm(ip)
                forget.append(cfg["ips"].get(ip, -1))
            for slot in forget:
                wire.pop(slot, None)
                dim_snap.pop(slot, None)
                if nat is not None:
                    nat.forget(slot)
        except Exception as e:
            _worker_log(log_path, "strip worker %d config error: %r" % (wid, e))

    if nat is not None:
        nat.close()
    bus.close()


def main(argv):
    if len(argv) < 4:
        sys.stderr.write("usage: strip_worker.py <bus-path> <wid> <n-workers> [log-path]\n")
        return 2
    worker_main(argv[1], int(argv[2]), int(argv[3]),
                argv[4] if len(argv) > 4 else None)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
