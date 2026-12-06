#!/usr/bin/env python3
"""The 2026-09-15 scene makeover, checked on a real simulated rig.

the owner's requests, one section each:
  1. Strobe 2x faster at every speed.
  2. Chase's strip animation 2x faster.
  3. Sparkle's dark BULBS rest at Chase's dim level for the same speed; dark strip segments stay off.
  4. Split sparkles in the opposite colour on its pale side.
  4b. (2026-09-16) ...and white sparkles on its coloured side.
  5. Subdivide glides nonstop (no whole-stage pause each step), 4x faster, dim stripes keep colour.
  6. Subdivide's roll-out stops flashing lights a wrong colour.

Section 6 turned out not to be Subdivide's own code. During a scene crossfade the OUTGOING scene
kept painting through _set_all / _set_raw (whole-device paths that skip _set_slot's "back off a
slot the incoming scene claimed" rule), so bulbs flipped between the two scenes at the 50ms send
cap. Measured All -> Subdivide on --sim: 108 colour blips before, 13 after. It hit every scene
entered from a location scene, so it is tested on the arbitration itself.

Everything runs through a real SceneEngine with sim_devices("4x15,8x1"): real scene threads, real
drivers, only the final sendto diverted. Settings go to a temp file so the live settings.json is
never touched.

    python3 hil/test_scene_makeover.py
"""
import colorsys
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _engine():
    eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices("4x15,8x1", "drop")
    return eng


def _bulbs(eng):
    return [i for i, ip in enumerate(eng.light_map) if ip is not None and i not in eng._strip_indices]


def _hsv(c):
    return colorsys.rgb_to_hsv(*(x / 255.0 for x in c[:3]))


def tables():
    print("1-2. speed tables")
    check("Strobe is 2x at every speed", sl.SceneEngine.SPEED_STROBE == [2.0, 1.0, 0.5, 0.25],
          repr(sl.SceneEngine.SPEED_STROBE))
    check("...and Ultra still clears the bulb send cap at 120 BPM",
          0.5 * sl.SceneEngine.SPEED_STROBE[3] / 2 > sl.GoveeDriver.MIN_SEND_S)
    # 2026-12-06: every scene speed but Split/Strobe/the slow ones was halved (team board item 7).
    check("Chase strip blobs are at the halved speeds (2026-12-06)",
          sl.SceneEngine.SPEED_CHASE_STRIP == [0.3, 0.5, 0.85, 1.4],
          repr(sl.SceneEngine.SPEED_CHASE_STRIP))
    # 2026-09-15 made it 4x faster; 2026-09-23 halved that ("slowed down by a factor of 2").
    check("Subdivide is at the halved speeds (2026-12-06)", sl.SceneEngine.SPEED_SUBDIVIDE == [8.0, 6.4, 4.8, 3.2],
          repr(sl.SceneEngine.SPEED_SUBDIVIDE))
    # The outside-row accent recurs every EDGE_EVERY_NTH stripe steps, a step being
    # SPEED_SUBDIVIDE beats — so its period in beats is the product. 2026-09-23: "the pulsing of
    # a different color happens twice as often as I would like ... maybe even by a factor of 4".
    import inspect, re
    src = inspect.getsource(sl.SceneEngine._subdivide_loop)
    nth = eval(re.search(r"EDGE_EVERY_NTH = (\{[^}]*\})", src).group(1))
    old_period = [a * b for a, b in zip([6, 4, 3, 2], [2.0, 1.6, 1.2, 0.8])]
    ratio = [nth[i] * sl.SceneEngine.SPEED_SUBDIVIDE[i] / old_period[i] for i in range(4)]
    check("Subdivide's accent pulse is 8x rarer than before 2026-09-23 (4x, then the 2026-12-06 halving)",
          all(abs(r - 8.0) < 1e-9 for r in ratio), repr(ratio))


def sparkle(eng):
    print("3. Sparkle's dark bulbs rest at Chase's floor")
    eng.scene_speeds["sparkle"] = 0            # Slow: Chase's floor is 30%
    eng.drift_amount = 0.0
    eng._update_staged_color(255, 0, 0)
    eng.set_scene("sparkle", instant=True, reason="test")
    time.sleep(2.5)
    bulb_ips = [eng.light_map[i] for i in _bulbs(eng)]
    dimmest, dimmest_seg, check_offs = 255, 255, []
    for _ in range(40):                        # ~2s of frames
        with eng.real._lock:
            lvls = [max(eng.real._last_true[ip][:3]) for ip in bulb_ips if ip in eng.real._last_true
                    and eng.real._last_true[ip][3]]
            check_offs += [ip for ip in bulb_ips
                           if ip in eng.real._last_true and not eng.real._last_true[ip][3]]
        if lvls:
            dimmest = min(dimmest, min(lvls))
        segs = [max(c) for cols in eng.strips._last_wire.values() for c in (cols or ())]
        if segs:
            dimmest_seg = min(dimmest_seg, min(segs))
        time.sleep(0.05)
    check("no dark bulb is ever sent as off", not check_offs, repr(check_offs[:3]))
    check("the dimmest bulb sits near 30%% of full, not the ~1%% rest floor", dimmest >= 55,
          "dimmest red channel %d (Chase Slow floor = %d)" % (dimmest, int(255 * 0.30)))
    # Strips keep the dark-rest floor (a few counts, so Beat Light can still flash them), NOT
    # Chase's floor — "it's good to have zero for strips".
    check("dark strip segments stay at the near-black rest, not the bulb floor", dimmest_seg <= 12,
          "dimmest segment max channel %d" % dimmest_seg)


def split(eng):
    print("4. Split sparkles in the opposite colour on its pale side")
    eng.scene_speeds["split"] = 2
    eng.drift_amount = 0.0
    eng._update_staged_color(255, 0, 0)        # complement: cyan
    writes = []
    orig = eng._set_slot

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        writes.append((time.monotonic(), slot, (int(r), int(g), int(b))))
        return orig(slot, r, g, b, on=on, force=force, raw=raw)

    eng._set_slot = spy
    try:
        eng.set_scene("split", instant=True, reason="test")
        # 9s, not 4: a Split sparkle lasts SPLIT_SPARK_ON_MULT (3x) longer since 2026-09-21, so
        # a 4s window caught too few complete light-up-and-hand-back cycles to judge on.
        time.sleep(9.0)
        t_end = time.monotonic()
    finally:
        eng._set_slot = orig

    def is_spark(c):
        # v > 0.6, not > 0.9: the sparkle fades in and out since 2026-09-21, so full strength
        # lasts an instant. Saturation is what actually separates it from the pale secondary
        # (which is this same hue faded HARD toward white, s ~ 0.5, and capped at v 0.40).
        h, s, v = _hsv(c)
        return v > 0.6 and s > 0.8 and abs(h - 0.5) < 0.12

    def is_pale(c):
        h, s, v = _hsv(c)
        return v <= 0.45

    sparks = [w for w in writes if is_spark(w[2])]
    check("saturated cyan sparkles are painted", len(sparks) > 20, "%d spark writes" % len(sparks))
    check("...and none are red-ish (they are the complement, not the primary)",
          not any(abs(_hsv(w[2])[0] - 0.0) < 0.1 and _hsv(w[2])[1] > 0.8 and w in sparks for w in writes))
    # The hazard is Split's sec_written cache: a settled pale slot is not repainted, so an ended
    # sparkle that forgot to invalidate it would sit on the spark colour indefinitely. A live
    # sparkle is repainted every frame, so a slot whose LAST write is a spark and is older than a
    # few frames is one that got stranded. (A spark reached by the wipe legitimately passes
    # through the anti-aliased edge blend, so "what comes next" is not a usable check.)
    # Since 2026-09-21 a sparkle FADES out (SPLIT_SPARK_ATTACK), so the write right after a
    # full-strength spark is a partial mix, not the pale colour — the hand-back is a few frames
    # later. What matters is still that it happens at all, so the spark is remembered per slot
    # and matched against the next pale write on that slot rather than the immediately next one.
    last = {}
    sparked = set()
    handed_back = 0
    for t, slot, c in writes:
        if is_spark(c):
            sparked.add(slot)
        elif is_pale(c) and slot in sparked:
            sparked.discard(slot)
            handed_back += 1
        last[slot] = (t, c)
    stranded = [s for s, (t, c) in last.items() if is_spark(c) and t_end - t > 0.3]
    check("ended sparkles hand back to the pale colour", handed_back > 0, "%d handed back" % handed_back)
    check("...and none is left stranded on the spark colour", not stranded,
          "%d stranded slots" % len(stranded))


def subdivide(eng):
    print("5. Subdivide glides nonstop, and dim stripes keep colour at Drift 0")
    eng.scene_speeds["subdivide"] = 1
    eng.drift_amount = 0.0
    eng._update_staged_color(0, 80, 255)
    eng.set_scene("subdivide", instant=True, reason="test")
    time.sleep(1.5)
    # Rebuild the scene's OWN frames from its _set_slot calls (a slot repeating = a new frame) and
    # rate each frame's whole-stage colour change by its real time gap. Sampling the driver at a
    # fixed rate instead aliases against the render rate and could not tell a smoothstep from a
    # linear glide (calibrated 2026-09-15). Every cell shares one phase, so a smoothstep's flat
    # step ends make the WHOLE stage slow down together: slowest-5%/median was 0.13 on the old
    # code and 0.17-0.19 with smoothstep put back, vs 0.57-0.59 linear run alone. The bar is 0.3,
    # not 0.4: inside a loaded full sweep the linear glide measured 0.37.
    frames, cur, t_first = [], {}, [0.0]
    orig = eng._set_slot

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        if slot in cur:
            frames.append((t_first[0], dict(cur)))
            cur.clear()
        if not cur:
            t_first[0] = time.monotonic()
        cur[slot] = (int(r), int(g), int(b))
        return orig(slot, r, g, b, on=on, force=force, raw=raw)

    eng._set_slot = spy
    try:
        time.sleep(6.0)                        # several diagonal steps at Med
    finally:
        eng._set_slot = orig
    rates = []
    for (ta, a), (tb, b) in zip(frames, frames[1:]):
        if tb > ta:
            rates.append(sum(abs(a[k][i] - b[k][i]) for k in a.keys() & b.keys()
                             for i in range(3)) / (tb - ta))
    rates.sort()
    median = rates[len(rates) // 2] if rates else 0
    p5 = rates[len(rates) // 20] if rates else 0
    check("the scene rendered enough frames to judge", len(rates) > 60, "%d frames" % len(rates))
    check("the stage never parks: slowest 5%% of frames move >= 30%% of median",
          median > 0 and p5 >= 0.3 * median, "p5/median %.2f" % (p5 / median if median else 0))
    bulb_ips = [eng.light_map[i] for i in _bulbs(eng)]
    levels = []
    for _ in range(40):
        with eng.real._lock:
            levels += [max(eng.real._last_true[ip][:3]) for ip in bulb_ips if ip in eng.real._last_true]
        time.sleep(0.05)
    levels.sort()
    dim = levels[len(levels) // 20] if levels else 0
    # Before: dim stripes at Drift 0 sat at the bare bulb brightness floor (15/255).
    check("dim stripes keep colour at Drift 0", dim >= 25, "dimmest 5%% of bulbs at %d/255" % dim)


def crossfade_arbitration(eng):
    print("6. an outgoing scene never paints over what the incoming scene claimed")
    for to in ("subdivide", "mirror"):
        eng.drift_amount = 0.5
        eng._update_staged_color(255, 0, 60)
        eng.set_scene("all", instant=True, reason="test")
        time.sleep(2.0)
        stats = {"bulb": 0, "strip_segs": 0, "outgoing_bulb": 0}
        ip_dev = {ip: i for i, ip in enumerate(eng.light_map)}
        armed = threading.Event()
        orig_set = eng.real.set_light
        orig_fill = eng._strip_fill

        def outgoing():
            return (getattr(eng._tls, "gen", -1) == eng._outgoing_gen
                    and time.monotonic() < eng._outgoing_deadline)

        def spy_set(index, r, g, b, on=True, force=False, resting=False):
            if armed.is_set() and outgoing():
                stats["outgoing_bulb"] += 1
                slots = eng._dev_slot_list(index)
                if slots and slots[0] in eng._reveal_claimed:
                    stats["bulb"] += 1
            return orig_set(index, r, g, b, on=on, force=force, resting=resting)

        def spy_fill(ip, r, g, b, on=True, resting=False):
            if armed.is_set() and outgoing():
                before = list(eng._strip_buf.get(ip, ()))
                orig_fill(ip, r, g, b, on=on, resting=resting)
                after = eng._strip_buf.get(ip, ())
                slots = eng._dev_slot_list(ip_dev.get(ip, -1))
                for k, s in enumerate(slots):
                    if s in eng._reveal_claimed and k < len(after) and k < len(before) \
                            and after[k] != before[k]:
                        stats["strip_segs"] += 1
                return
            return orig_fill(ip, r, g, b, on=on, resting=resting)

        eng.real.set_light = spy_set
        eng._strip_fill = spy_fill
        try:
            armed.set()
            eng.set_scene(to, reason="user")      # a real press: roll-out + crossfade
            time.sleep(2.5)
            armed.clear()
        finally:
            eng.real.set_light = orig_set
            eng._strip_fill = orig_fill
        check("All -> %s: the outgoing scene is still painting (test is live)" % to,
              stats["outgoing_bulb"] > 0, "%d outgoing bulb writes" % stats["outgoing_bulb"])
        check("...but never onto a bulb the incoming scene claimed", stats["bulb"] == 0,
              "%d writes" % stats["bulb"])
        check("...nor onto a claimed strip segment", stats["strip_segs"] == 0,
              "%d segments overwritten" % stats["strip_segs"])


def split_white(eng):
    print("4b. Split sparkles white on its coloured side (2026-09-16)")
    eng.scene_speeds["split"] = 2
    eng.drift_amount = 0.0
    eng._update_staged_color(255, 0, 0)
    log = []                         # (kind, slot) in call order
    described = set()
    orig = (eng._set_slot, eng._desc_active, eng._desc_write, eng._desc_clear,
            eng._desc_publish_bri, eng._desc_clear_all)

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        # Near-white, not exactly white: the sparkle rides an envelope now and only touches
        # (255,255,255) at the instant of its peak, which a 40Hz sampler will almost never see.
        if min(r, g, b) >= 200 and max(r, g, b) - min(r, g, b) <= 12:
            log.append(("white", slot, slot in described))
        return orig[0](slot, r, g, b, on=on, force=force, raw=raw)

    # Lever B stood in for: every coloured-side slot is "described" to a worker, which is the
    # production case on strips. _desc_write honours its contract (True = the worker now owns the
    # segment); _desc_clear hands it back. A white spark painted while a slot is still described
    # is invisible on a real strip, which is exactly the failure this pins.
    def write(slot, *a):
        described.add(slot)
        return True

    def clear(slot):
        described.discard(slot)

    eng._set_slot = spy
    eng._desc_active = lambda: True
    eng._desc_write = write
    eng._desc_clear = clear
    eng._desc_publish_bri = lambda: None
    eng._desc_clear_all = lambda: described.clear()
    try:
        eng.set_scene("split", instant=True, reason="test")
        time.sleep(4.0)
    finally:
        eng.set_scene("off", instant=True, reason="test")
        time.sleep(0.3)
        (eng._set_slot, eng._desc_active, eng._desc_write, eng._desc_clear,
         eng._desc_publish_bri, eng._desc_clear_all) = orig
        for k in ("_set_slot", "_desc_active", "_desc_write", "_desc_clear",
                  "_desc_publish_bri", "_desc_clear_all"):
            eng.__dict__.pop(k, None)

    whites = [w for w in log if w[0] == "white"]
    check("white sparkles are painted on the coloured side", len(whites) > 20,
          "%d white writes over %d slots" % (len(whites), len({w[1] for w in whites})))
    stuck = [w[1] for w in whites if w[2]]
    check("...and every one released its recipe first (else strips never show it)",
          not stuck, "%d painted under a live recipe, e.g. slots %s" % (len(stuck), stuck[:5]))


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        tables()
        eng = _engine()
        sparkle(eng)
        split(eng)
        split_white(eng)
        subdivide(eng)
        crossfade_arbitration(eng)
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
