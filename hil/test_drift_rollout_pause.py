#!/usr/bin/env python3
"""Colour drift holds still while a scene rolls out, then carries on without a jump.

2026-09-23: drift kept wandering the hue (up to ~40 degrees over a 6-beat entry) while a scene
rolled out. Checkers and Split paint the colour they started with for the whole entry, so their
first step afterwards snapped every light to the drifted colour ("by the time they get there, the
colour has changed so it suddenly updates").

Checked on a real simulated rig, drift at maximum:
  1. Checkers (authored entry): live_color is the chosen colour for the whole rollout.
  2. Ocean (gate entry): the same.
  3. After the rollout, drift moves again, starting from the chosen colour (no jump).
  4. An instant switch has no rollout, so drift is not paused.

    python3 hil/test_drift_rollout_pause.py
"""
import colorsys
import os
import sys
import tempfile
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


def _hue(c):
    return colorsys.rgb_to_hsv(*(x / 255.0 for x in c))[0]


def _hdist(a, b):
    d = abs(a - b)
    return min(d, 1 - d)


def rollout(eng, scene):
    print("%s: drift during its rollout" % scene)
    for sc in ("chase", scene):
        eng.scene_drifts[sc] = 1.0                 # maximum drift, fastest drift speed
        eng.scene_speeds[sc] = 3
    eng._update_staged_color(255, 0, 0)
    eng.set_scene("chase", instant=True, reason="test")
    time.sleep(1.0)
    eng._update_staged_color(0, 0, 255)            # re-centre drift on blue
    eng.set_scene(scene, instant=False, reason="test")
    t0 = time.monotonic()
    until = eng._rollout_until
    check("a rollout window was set", until > t0 + 0.5, "%.2fs" % (until - t0))
    chosen = _hue(eng.staged_color)
    worst, samples = 0.0, 0
    while True:
        u = eng._rollout_until
        if u == 0.0 or time.monotonic() >= u - 0.05:
            break
        worst = max(worst, _hdist(_hue(eng.live_color), chosen))
        samples += 1
        time.sleep(0.05)
    check("live colour stays on the chosen colour during the rollout",
          samples > 5 and worst < 0.005, "worst hue offset %.4f over %d samples" % (worst, samples))
    ended = time.monotonic()
    time.sleep(2.5)
    after = _hdist(_hue(eng.live_color), chosen)
    check("drift moves again after the rollout", after > 0.01,
          "hue offset %.3f, %.1fs after the rollout" % (after, time.monotonic() - ended))


def instant(eng):
    print("instant switch")
    eng.set_scene("ocean", instant=True, reason="test")
    check("no drift pause on an instant switch", eng._rollout_until == 0.0,
          repr(eng._rollout_until))


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        eng = _engine()
        rollout(eng, "checkers")
        rollout(eng, "ocean")
        instant(eng)
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
