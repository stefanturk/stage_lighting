#!/usr/bin/env python3
"""Follow spot, engine side (2026-12-14): a swivel set to "Follow: <instrument>" turns toward a tagged person.

Whole chain with the simulated rig and a hand-driven clock (no threads, no real time):
positions are posted -> the swivel pans along its x -> pan curve, smoothed and speed-limited -> lost for 1.5 s
holds -> lost for 4 s drifts slowly home and lets go -> the laser stays OFF the whole time a head follows.
And the promise that matters most: with Follow Off every scene is byte-for-byte what it was.

    python3 hil/test_follow_spot.py
"""
import os
import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._legacy_dmx import pin as _pin_legacy                 # noqa: E402
_pin_legacy(sl)

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


HM, FS = sl.HeadMotion, sl.FollowSpot
SAVED = []
sl.save_settings_keys = lambda **kw: SAVED.append(kw)             # never write the real settings.json
sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
HM._loop = lambda self: None            # no background thread: this file drives every tick
ENG = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
ENG.sim_devices("2x1,2xhead", "drop")
DMX = sl.dmx_output()
A, B = DMX.head_starts[:2]
DT = 0.025


def fresh(scene, setup=None):
    random.seed(7)                      # scenes pick random colours: the same run twice must be the same run
    DMX.head_override.clear()           # the output is shared between runs: a run must not inherit the last one's look
    DMX.head_blank.clear()
    DMX.head_tint = {}
    DMX.white_only, DMX.head_hold, DMX.head_full = False, False, None
    DMX.lasers_on = True
    for i in range(len(DMX.buf)):
        DMX.buf[i] = 0
    hm = HM(ENG)
    ENG.heads = hm
    hm.spots = {"stage": {str(A): [10.0, 50.0], str(B): [10.0, 50.0]}}
    if setup:
        setup(hm)
    ENG.set_scene(scene, instant=True, reason="test")
    return hm


def frames(scene, secs, each=None, setup=None):
    """[(pos A, pos B, bytes of the swivels' DMX)] per tick, clock starting at 5000."""
    hm = fresh(scene, setup)
    out, t = [], 5000.0
    for i in range(int(secs / DT)):
        t += DT
        if each:
            each(hm, t, i)
        hm._tick(DMX, t, DT)
        out.append((hm.pos.get(A), hm.pos.get(B), bytes(DMX.buf[min(A, B):max(A, B) + 16])))
    return out, hm


print("Posting a position")
hm = fresh("mirror")
f = hm.follow
check("nobody follows: a post is ignored quietly", f.post("sax", 0.5, 1.0) is False)
f.set_head(A, "Sax")
check("saved as lower case", f.targets == {A: "sax"}, f.targets)
check("matched case-insensitively", f.post("SAX", 0.5, 0.9) is True)
check("an instrument no swivel follows is ignored", f.post("tuba", 0.5, 0.9) is False)
check("too unsure is ignored", f.post("sax", 0.5, 0.1) is False)
check("a stale stamp is lost, not here", f.post("sax", 0.5, 0.9, t=100.0, wall=200.0) is False)
check("a fresh stamp is taken", f.post("sax", 0.5, 0.9, t=199.5, wall=200.0) is True)
check("nonsense is ignored, not raised",
      all(f.post(*a) is False for a in (("sax", "x", 1), (None, 0.5, 1), ("sax", float("nan"), 1), ("sax", 0.5, None))))
check("x outside 0..1 is clamped", f.post("sax", 7.0, 1.0) is True and f._seen["sax"][0] == 1.0)

print("The whole chain: follow -> lost -> hold -> drift home -> let go (ocean: a laser scene)")
CURVE = [[0.0, -40.0], [0.5, 10.0], [1.0, 60.0]]            # pan = -40 + 100 x


def chain(hm_, t, i):
    if i == 0:
        hm_.follow.set_head(A, "sax")
        hm_.follow.set_angle("cam1")
        hm_.follow.set_curve(A, "cam1", CURVE)
        DMX.lasers_on = True
    sec = i * DT
    if sec < 4.0:                                   # a person at x = 0.2 (pan -10) ...
        hm_.follow.post("sax", 0.2, 0.9, now=t)
    elif sec < 8.0:                                 # ... who walks to x = 0.9 (pan 50)
        hm_.follow.post("sax", 0.9, 0.9, now=t)
    # after 8 s: nobody


rows, hm = frames("ocean", 30.0, chain)
pa = [r[0][0] if r[0] else None for r in rows]
second = lambda s: pa[int(s / DT)]                  # noqa: E731
check("the head follows x = 0.2 (pan about -20)", abs(second(3.9) - (-20.0)) < 2.0, round(second(3.9), 2))
check("...then x = 0.9 (pan about 50)", abs(second(7.9) - 50.0) < 3.0, round(second(7.9), 2))
steps = [abs(pa[i + 1] - pa[i]) for i in range(len(pa) - 1) if pa[i] is not None and pa[i + 1] is not None]
check("never faster than the speed limit (+ the override glide)", max(steps) <= (FS.MAX_DEG_S * 1.0 + 1.0) * DT * 3.0 + 1e-6,
      round(max(steps) / DT, 1))
hold = [second(s) for s in (9.6, 10.0, 11.0, 11.9)]       # lost from 8.0; hold is 9.5 .. 12.0
check("lost for over 1.5 s: it holds", max(hold) - min(hold) < 0.5, [round(h, 2) for h in hold])
home_pan = 10.0                                            # the Stage spot's pan
drift = [second(s) for s in (12.5, 14.0, 15.0, 16.0)]
check("lost for 4 s: it drifts home, slowly",
      all(abs(drift[i + 1] - home_pan) <= abs(drift[i] - home_pan) + 1e-6 for i in range(3))
      and abs(drift[0] - 50.0) > 0.5, [round(d, 2) for d in drift])
check("...no faster than HOME_DEG_S", abs(drift[1] - drift[0]) / 1.5 <= FS.HOME_DEG_S * 1.05 + 0.5,
      round(abs(drift[1] - drift[0]) / 1.5, 2))
check("...and lets go once home", not hm.follow.active(A), hm.follow.phase(A))

# the laser stays off the whole time the head follows (and the other head keeps its laser scene)
_laser = {"A": [], "B": []}


def laser_probe(hm_, t, i):
    chain(hm_, t, i)


base_lv, lv_a = [], []
hmb = fresh("ocean")                                # the same scene, nobody following: the laser DOES play
DMX.lasers_on = True
t = 5000.0
for i in range(int(9.0 / DT)):
    t += DT
    hmb._tick(DMX, t, DT)
    base_lv.append(hmb._laser_lv.get(A, 0.0))
hm3 = fresh("ocean")
t = 5000.0
for i in range(int(9.0 / DT)):
    t += DT
    chain(hm3, t, i)
    hm3._tick(DMX, t, DT)
    if i * DT > 1.0:
        lv_a.append(hm3._laser_lv.get(A, 0.0))
check("(the scene's own laser does play on that head when nobody follows)", max(base_lv) > 0.5, max(base_lv))
check("laser forced off on the following head", max(lv_a) == 0.0, max(lv_a))
check("the following head is overridden (white spot), the other is not", A in hm3._ov_now and B not in hm3._ov_now,
      (sorted(hm3._ov_now),))
check("the saved curve is stored per head per angle",
      hm3.follow.curve_of(A, "cam1") == [list(p) for p in CURVE] and hm3.follow.curve_of(B, "cam1") is None)

print("An uncalibrated head still follows, roughly, around its Stage spot")
hmu = fresh("mirror")
hmu.follow.set_head(A, "sax")
hmu.follow.post("sax", 1.0, 1.0, now=6000.0)
t = 6000.0
for _ in range(120):
    t += DT
    hmu._tick(DMX, t, DT)
    hmu.follow.post("sax", 1.0, 1.0, now=t)
check("x = 1 -> Stage pan + the default span", abs(hmu.pos[A][0] - (10.0 + FS.DEFAULT_SPAN_DEG)) < 3.0, hmu.pos[A])

print("A swivel limit is honoured")
hml = fresh("mirror", lambda h: h.spots.update({"limit_l": {str(A): [30.0, 45.0]}, "limit_r": {str(A): [-30.0, 45.0]}}))
hml.follow.set_head(A, "sax")
hml.follow.set_curve(A, "", CURVE)
t = 6000.0
for _ in range(240):
    t += DT
    hml.follow.post("sax", 1.0, 1.0, now=t)
    hml._tick(DMX, t, DT)
check("it never pans past the limit", hml.pos[A][0] <= 30.0 + 1e-6, hml.pos[A])

print("Follow OFF changes nothing (byte for byte)")


def same(x, y, noisy=()):
    """Every tick: both swivels' positions equal and every DMX byte equal -- except the few bytes that are not even
    repeatable between two runs of the SAME code (a colour that drifts on the wall clock): those within 2 levels."""
    if len(x) != len(y) or any(p[:2] != q[:2] for p, q in zip(x, y)):
        return False
    for p, q in zip(x, y):
        for k, (u, v) in enumerate(zip(p[2], q[2])):
            if u != v and not (k in noisy and abs(u - v) <= 2):
                return False
    return True


VERIFIED = []
for scene in ("mirror", "ocean", "jellyfish"):         # (Sparkle, Radar, Rainbow, Checkers use real-time randomness: they flake even run to run)
    base, _ = frames(scene, 20.0)
    again, _ = frames(scene, 20.0)
    third, _ = frames(scene, 20.0)
    noisy = {k for o in (again, third) for p, q in zip(base, o) for k, (u, v) in enumerate(zip(p[2], q[2])) if u != v}
    if not (same(base, again, noisy) and len(noisy) <= 4):
        # a scene that is not even the same twice under a hand-driven clock cannot prove anything here
        print("  --   %-62s %s" % ("(%s is not repeatable under the hand clock: skipped)" % scene, sorted(noisy)))
        continue
    VERIFIED.append(scene)

    def used_then_off(hm_, t, i):
        if i == 0:
            hm_.follow.set_head(A, "sax")
            hm_.follow.set_head(B, "sax")
            hm_.follow.post("sax", 0.3, 1.0, now=t)
            hm_.follow.set_head(A, None)
            hm_.follow.set_head(B, "")
    off, _ = frames(scene, 20.0, used_then_off)
    check("Follow turned off again: identical to never having used it (%s)" % scene, same(base, off, noisy))

    def nobody_seen(hm_, t, i):
        if i == 0:
            hm_.follow.set_head(A, "sax")
        hm_.follow.post("trumpet", 0.3, 1.0, now=t)             # not the instrument this swivel follows
    ignored, _ = frames(scene, 20.0, nobody_seen)
    check("set to follow with nobody seen: its scene plays untouched (%s)" % scene, same(base, ignored, noisy))

check("at least three scenes could be proven this way", len(VERIFIED) >= 3, VERIFIED)

print("A dark stage: a following swivel goes dark with it, like a mic light")
seen = {}


def dark_then_wake(hm_, t, i):
    if i == 0:
        hm_.follow.set_head(A, "sax")
        hm_.follow.set_angle("cam1")
        hm_.follow.set_curve(A, "cam1", CURVE)
    hm_.follow.post("sax", 0.9, 0.9, now=t)
    if i == 200:
        seen["off"] = (DMX.head_override.get(A), hm_.follow.active(A))
        ENG.set_scene("ocean", instant=True, reason="test")      # the stage wakes
    if i == 400:
        seen["on"] = (DMX.head_override.get(A), hm_.follow.active(A))


frames("off", 12.0, dark_then_wake)
check("stage Off: the swivel is not taken over (no spot, nothing following)", seen["off"] == (None, False), seen.get("off"))
check("stage wakes: the swivel follows again", seen["on"][0] is not None and seen["on"][1], seen.get("on"))

print("Settings round trip")
f1 = FS(hm)
f1.load({"follow_heads": {"70": "Sax", "x": "bad"}, "follow_curves": {"70": {"cam1": [[0.5, 3], [0.1, -3]]}},
         "follow_angle": "cam1", "follow_max_deg_s": 9999})
check("malformed heads are skipped as a whole, never half-loaded", f1.targets == {}, f1.targets)
f1.load({"follow_heads": {"70": "Sax"}, "follow_curves": {"70": {"cam1": [[0.5, 3], [0.1, -3]]}},
         "follow_angle": "cam1", "follow_max_deg_s": 9999})
check("heads / curve (sorted by x) / angle load", f1.targets == {70: "sax"} and f1.curve_of(70) == [[0.1, -3.0], [0.5, 3.0]]
      and f1.angle == "cam1", (f1.targets, f1.curve_of(70)))
check("the speed limit is clamped to its range", f1.max_deg_s == FS.MAX_DEG_S_RANGE[1], f1.max_deg_s)
f1.load({"follow_heads": "garbage", "follow_curves": 5})
check("garbage settings = nobody follows, no crash", f1.targets == {} and f1.curves == {})

print()
print("FAILED: %s" % FAILED if FAILED else "All good.")
sys.exit(1 if FAILED else 0)
