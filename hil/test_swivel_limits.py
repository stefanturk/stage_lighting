#!/usr/bin/env python3
"""Swivel left/right limits (Pointing > Left limit / Right limit, 2026-11-24).

A swivel against a wall gets a pan range it may use. A scene whose move would cross a limit is
squeezed into the range (same timing, smaller swing, still reaching the limit at its far end); a
scene that stays inside plays exactly as before. Spots aimed by hand (Disco Ball, mics, the
Pointing page, saved Audience/Stage/Background spots) are not limited.

    python3 hil/test_swivel_limits.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._legacy_dmx import pin as _pin_legacy                 # noqa: E402
_pin_legacy(sl)   # layout-3 addresses: these tests are about behaviour

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def near(a, b, tol=1e-6):
    return abs(a - b) <= tol


HM = sl.HeadMotion

print("The squeeze")
f = HM._squeeze(-30, 40, -90, 90)
check("inside_is_identity", all(near(f(p), p) for p in (-30, 0, 17.5, 40)))
f = HM._squeeze(-200, 40, -90, 90)
check("one_side_reaches_limit",
      near(f(-200), -90) and near(f(40), 40) and near(f(-80), -90 + 130 * (120 / 240)),
      (f(-200), f(40), f(-80)))
f = HM._squeeze(-220, 220, -60, 100)
check("both_sides", near(f(-220), -60) and near(f(220), 100) and near(f(0), 20),
      (f(-220), f(220), f(0)))
f = HM._squeeze(120, 200, -90, 90)
check("outside_uses_whole_range", near(f(120), -90) and near(f(200), 90), (f(120), f(200)))
f = HM._squeeze(150, 150, -90, 90)
check("zero_width_scene", near(f(150), 90), f(150))
f = HM._squeeze(-100, 100, -90, 90)
check("never_past_a_limit", -90 <= f(-130) <= 90 and -90 <= f(130) <= 90, (f(-130), f(130)))

print("Reading the limits")
hm = HM.__new__(HM)
hm.spots = {"limit_l": {"70": [80, 45]}, "limit_r": {"70": [-50, 45]}}
check("limits_of both", hm._limits_of(70) == (-50.0, 80.0), hm._limits_of(70))
hm.spots = {"limit_l": {"70": [-50, 45]}, "limit_r": {"70": [80, 45]}}
check("limits_of inverted are swapped", hm._limits_of(70) == (-50.0, 80.0), hm._limits_of(70))
hm.spots = {"limit_l": {"70": [80, 45]}}
check("limits_of left only", hm._limits_of(70) == (-HM.MAX_PAN_DEG, 80.0), hm._limits_of(70))
hm.spots = {"limit_r": {"70": [-50, 45]}}
check("limits_of right only", hm._limits_of(70) == (-50.0, HM.MAX_PAN_DEG), hm._limits_of(70))
hm.spots = {"disco": {"70": [10, 10]}}
check("limits_of none", hm._limits_of(70) is None)
check("limit spots are Pointing targets", set(HM.LIMIT_SPOTS) <= set(HM.SPOTS))

print("Moving heads (simulated rig, ticks driven by hand)")
import tempfile                                                    # noqa: E402
from pathlib import Path                                           # noqa: E402
sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
HM._loop = lambda self: None            # no background thread: this file drives every tick
ENG = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
ENG.sim_devices("2x1,2xhead", "drop")
DMX = sl.dmx_output()
A, B = DMX.head_starts[:2]


def run(scene, spots=None, secs=30.0, setup=None, probe_at=None):
    """{start: [(pan, tilt), ...]} for `secs` of `scene` on a fresh HeadMotion."""
    hm = HM(ENG)
    ENG.heads = hm
    hm.spots = {k: dict(v) for k, v in (spots or {}).items()}
    if setup:
        setup(hm)
    ENG.set_scene(scene, instant=True, reason="test")
    t, out = 5000.0, {A: [], B: []}
    for i in range(int(secs / 0.025)):
        t += 0.025
        if probe_at is not None and i == probe_at:
            team = hm._team(DMX)
            for s, (k, n, side, d) in team.items():
                hm._pan_range(s, k, n, side, d, t, max(0.25, min(2.0, ENG.tap.beat_seconds)), ENG,
                              (-60.0, 100.0))
        hm._tick(DMX, t, 0.025)
        for s in (A, B):
            out[s].append(hm.pos.get(s))
    return out, hm


LIM = {"limit_l": {str(A): [100.0, 45.0]}, "limit_r": {str(A): [-60.0, 45.0]}}
for scene in ("mirror", "rainbow", "radar"):
    base, _ = run(scene)
    other, _ = run(scene, {"limit_l": {str(B): [100.0, 45.0]}, "limit_r": {str(B): [-60.0, 45.0]}})
    wide, _ = run(scene, {"limit_l": {str(A): [220.0, 45.0]}, "limit_r": {str(A): [-220.0, 45.0]}})
    check("unlimited_head_unchanged (%s)" % scene, base[A] == other[A] and base[A] == wide[A])

sq, _ = run("mirror", LIM)
pans = [p[0] for p in sq[A][400:] if p]
check("limited_spin_stays_inside", all(-60.0 - 1e-6 <= p <= 100.0 + 1e-6 for p in pans),
      (round(min(pans), 1), round(max(pans), 1)))
check("limited_spin_reaches_both_limits", min(pans) <= -57.0 and max(pans) >= 97.0,
      (round(min(pans), 1), round(max(pans), 1)))
check("...the other head still swings its full width",
      min(p[0] for p in sq[B][400:] if p) < -150.0)

rb, _ = run("rainbow", LIM)
check("fold_negative_tilt (Rainbow never leans past upright)",
      all(p[1] >= 0.0 for p in rb[A][400:] if p), min(p[1] for p in rb[A][400:] if p))
check("...the unlimited head still does", min(p[1] for p in rb[B][400:] if p) < -45.0)

dsp = dict(LIM, disco={str(A): [150.0, 10.0]})
dc, _ = run("mirror", dsp, setup=lambda hm: setattr(hm, "disco", True))
check("override_not_squeezed (Disco Ball goes to its spot outside the limits)",
      dc[A][-1] is not None and abs(dc[A][-1][0] - 150.0) < 1.0, dc[A][-1])

stp = dict(LIM, stage={str(A): [170.0, 50.0]})
s_lim, _ = run("stage", stp)
s_free, _ = run("stage", {"stage": {str(A): [170.0, 50.0]}})
check("saved_spot_scene_exempt (Stage with a saved spot)", s_lim[A] == s_free[A])

p0, _ = run("radar", LIM)
p1, _ = run("radar", LIM, probe_at=600)
check("sampling_restores_state", p0[A] == p1[A] and p0[B] == p1[B])

_, hm = run("mirror", LIM, secs=1.0)
live_spots = hm.spots
_t = hm._team(DMX)
k_, n_, side_, d_ = _t[A]
hm.__dict__["_range_cache"] = {}
hm._pan_range(A, k_, n_, side_, d_, 9999.0, 0.5, ENG, (-60.0, 100.0))
check("sampling_never_touches_the_live_object (a Pointing tap mid-measure survives)",
      hm.spots is live_spots)

hm = HM(ENG)
hm.spots = {k: dict(v) for k, v in LIM.items()}
hm.clear_spot("limit_l", A)
check("clear_removes_limit", hm._limits_of(A) == (-60.0, HM.MAX_PAN_DEG), hm._limits_of(A))
hm.clear_spot("limit_r", A)
check("...both cleared: no limit", hm._limits_of(A) is None)

print("Front / back limits (the lean, 2026-12-11)")
hm = HM.__new__(HM)
hm.spots = {"limit_f": {"70": [0, 50]}, "limit_b": {"70": [0, -20]}}
check("tilt_limits_of both", hm._tilt_limits_of(70) == (-20.0, 50.0), hm._tilt_limits_of(70))
hm.spots = {"limit_f": {"70": [0, 50]}}
check("tilt_limits_of front only", hm._tilt_limits_of(70) == (-HM.MAX_LEAN_DEG, 50.0), hm._tilt_limits_of(70))
hm.spots = {"limit_b": {"70": [0, -20]}}
check("tilt_limits_of back only", hm._tilt_limits_of(70) == (-20.0, HM.MAX_LEAN_DEG), hm._tilt_limits_of(70))
hm.spots = {}
check("tilt_limits_of none", hm._tilt_limits_of(70) is None)
check("front/back are Pointing targets", {"limit_f", "limit_b"} <= set(HM.SPOTS))
TL = {"limit_f": {str(A): [0.0, 40.0]}, "limit_b": {str(A): [0.0, -15.0]}}
for scene in ("mirror", "rainbow", "radar"):
    base, _ = run(scene)
    other, _ = run(scene, {"limit_f": {str(B): [0.0, 40.0]}, "limit_b": {str(B): [0.0, -15.0]}})
    check("unlimited_head_unchanged tilt (%s)" % scene, base[A] == other[A])
    lim, _ = run(scene, TL)
    ts = [p[1] for p in lim[A][400:] if p]
    check("lean stays inside front/back (%s)" % scene, all(-15.0 - 1e-6 <= t <= 40.0 + 1e-6 for t in ts),
          (round(min(ts), 1), round(max(ts), 1)))
    free = [p[1] for p in base[A][400:] if p]
    check("...and the unlimited lean was wider (%s)" % scene, max(free) > 40.5 or min(free) < -15.5,
          (round(min(free), 1), round(max(free), 1)))
both, _ = run("mirror", dict(LIM, **TL))
check("left/right and front/back together",
      all(-60.0 - 1e-6 <= p[0] <= 100.0 + 1e-6 and -15.0 - 1e-6 <= p[1] <= 40.0 + 1e-6 for p in both[A][400:] if p))
hm = HM(ENG)
hm.spots = {k: dict(v) for k, v in TL.items()}
hm.clear_spot("limit_f", A)
check("clear_removes_front", hm._tilt_limits_of(A) == (-15.0, HM.MAX_LEAN_DEG))
hm.clear_spot("limit_b", A)
check("...both cleared: no limit", hm._tilt_limits_of(A) is None)

print("The page (ui/index.html)")
import re                                                          # noqa: E402
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "ui", "index.html"), encoding="utf-8") as fh:
    UI = fh.read()
m = re.search(r"const PT_SPOTS = (\[.*?\]);", UI, re.S)
spots = m.group(1) if m else ""
check("Left limit and Right limit are Pointing targets, after the others",
      "['limit_l', 'Left limit']" in spots and "['limit_r', 'Right limit']" in spots
      and spots.index("'mic4'") < spots.index("'limit_l'") < spots.index("'limit_r'"), spots)
check("...no Stationary tab on them", "limit" not in re.search(r"const PT_STAT_SPOTS = \[.*?\];", UI).group(0))
check("No limit button sends point_clear", "No limit" in UI and "point_clear" in UI)
fav = UI[UI.index("function buildFavoritesView"):UI.index("function _updateFavoritesRings")]
check("Favorites buttons hold-to-try via attachHoldBehavior", "attachHoldBehavior(" in fav)
check("...and no onclick (a release would also toggle the favorite)", "onclick" not in fav)
ahb = UI[UI.index("function attachHoldBehavior"):UI.index("async function tap()")]
check("attachHoldBehavior takes options", re.search(r"function attachHoldBehavior\(btn, sceneName, opts", ahb) is not None)

# 2026-12-22: aiming a Left/Right limit on the Pointing page holds the beam level, whatever lean is saved.
import time as _t
_hm = HM.__new__(HM)
_hm._aim = 0.0
_hm.spots = {"limit_l": {"7": [100.0, 20.0]}, "audience": {"7": [10.0, 30.0]}}
_hm.point_seen_t = _t.monotonic()
_hm.point_edit = None
_hm.follow = type("F", (), {"targets": {}, "cal": None})()
for _name, _want in (("limit_l", (100.0, 90.0)), ("audience", (10.0, 30.0))):
    _hm.point_preview = _name
    _r = _hm._override(7, 1, "ocean")
    check("pointing %s -> %s" % (_name, _want), _r is not None and tuple(_r[0]) == _want, _r)

print("\n%s" % ("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED)))
sys.exit(1 if FAILED else 0)
