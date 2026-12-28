#!/usr/bin/env python3
"""Swivels against what the scenes REALLY paint (2026-12-28). test_swivel_looks feeds each swivel a steady colour, and so
missed that Jellyfish's fading paint left the RGB+Laser ones nearly black while they turned.

Real scene threads, real driver, real HeadMotion; only the wire is missing. Four swivels, six bulbs, two strips.

    python3 hil/test_dark_scene_swivels.py            all, a few at a time side by side
    python3 hil/test_dark_scene_swivels.py jellyfish  one scene
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LIT = ("jellyfish", "ripple", "mirror", "rainbow", "layers", "normie")
PARKED = ("stars", "ocean", "sparkle")
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail), flush=True)
    if not ok:
        FAILED.append(label)


def one(scene, secs=11.0):
    import stage_lighting as sl
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    sl.DmxOutput._ensure_thread = lambda self: None
    sl.HeadMotion._loop = lambda self: None
    eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices("2x45,6x1", "drop")
    o = sl.dmx_configure({"backend": "null", "enabled": True, "gamma": 1.0, "heads": {"count": 2}, "wheel": {"count": 2}})
    m = eng.light_map + ["dmx:%d" % s for s in (340, 260, 280, 350)]
    eng.light_map, eng.real = m, sl.GoveeDriver(m)
    eng.virtual.resize(len(m))
    eng._resolve_seg_counts()
    hm = eng.heads = sl.HeadMotion(eng)
    state, orig = {}, eng._set_slot

    def spy(slot, r, g, b, on=True, *a, **k):
        state[slot] = (max(r, g, b), on)
        return orig(slot, r, g, b, on, *a, **k)
    eng._set_slot = spy
    eng.set_scene(scene, instant=True, reason="test")
    t0 = last = time.monotonic()
    lit, pos, glow, black_on = {s: [] for s in o.head_starts}, {s: [] for s in o.head_starts}, [], 0
    while time.monotonic() - t0 < secs:
        now = time.monotonic()
        hm._tick(o, now, max(0.001, now - last))
        last = now
        f = o._wheel_masked(bytes(o.buf), now)
        if now - t0 > 5.0:                      # past the way in
            for s in o.head_starts:
                h = o.profile(s)
                dim = f[s - 1 + h["dimmer"] - 1]
                c = 255 if s in o.wheel_starts else max(f[s - 1 + k - 1] for k in h["rgbw"])
                lit[s].append(dim * c / 65025.0)
                pos[s].append(hm.pos[s])
            now_on = list(state.values())
            glow.append(sum(v > 12 and on for v, on in now_on) / float(max(1, len(now_on))))
            black_on += sum(v < 3 and on for v, on in now_on)
        time.sleep(0.025)
    share = {s: round(sum(v > 0.15 for v in lit[s]) / float(len(lit[s])), 2) for s in lit}
    moved = {s: round(max(abs(a[0] - pos[s][0][0]) + abs(a[1] - pos[s][0][1]) for a in pos[s]), 1) for s in pos}
    if scene in LIT:
        check("%-9s every swivel's beam is really on" % scene, min(share.values()) > 0.85, share)
    if scene in PARKED:
        check("%-9s the new swivels are dark and hold still" % scene,
              all(share[s] == 0 and moved[s] == 0 for s in o.wheel_starts), (share, moved))
        check("%-9s ...while the laser ones still move" % scene, all(moved[s] > 1 for s in o.rgb_head_starts), moved)
    if scene == "jellyfish":
        g = sum(glow) / len(glow)
        check("jellyfish about 3/4 of the stage glows", 0.62 < g < 0.86, "%.2f (%.2f to %.2f)" % (g, min(glow), max(glow)))
        check("jellyfish a dark light is OFF, so a beat flash can't light it", black_on == 0, black_on)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        one(sys.argv[1])
    todo, bad = list(LIT + PARKED), []
    while todo:
        batch, todo = todo[:5], todo[5:]
        runs = [(s, subprocess.Popen([sys.executable, "-W", "ignore", os.path.abspath(__file__), s],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)) for s in batch]
        for s, p in runs:
            out = p.communicate(timeout=90)[0]
            print("\n".join(l for l in out.splitlines() if l.startswith("  ") and ("ok " in l[:6] or "FAIL" in l[:7])) or out[-1500:])
            if p.returncode or "ok " not in out:
                bad.append(s)
    print("FAILED: %s" % bad if bad else "all ok")
    sys.exit(1 if bad else 0)
