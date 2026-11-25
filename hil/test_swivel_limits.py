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

print("\n%s" % ("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED)))
sys.exit(1 if FAILED else 0)
