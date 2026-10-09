#!/usr/bin/env python3
"""Colour tap, then a scene tap straight after: the old scene keeps its old colour.

Asked for 2026-10-08: "Scene 1 with Color 1 -> Color 2 Tap, then quickly -> Scene 2 tap. Scene 1
with Color 1 is unafected by this behavior, until the bloom overcomes it with scene 2 with
color 2." Window COLOR_THEN_SCENE_S (1s, the user's pick).

On a simulated rig, Ocean in red:
  1. blue, then Rainbow 0.5s later: the OUTGOING Ocean paints red, the incoming Rainbow blue-ish.
  2. blue, then Rainbow 1.5s later: too late to count as one move, the outgoing Ocean stays blue.

    python3 hil/test_color_then_scene.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def run(eng, gap):
    eng._update_staged_color(255, 0, 0)
    eng.set_scene("ocean", instant=True, reason="test")
    time.sleep(2.5)
    out = []
    orig = eng._set_slot

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        if eng._outgoing_active():
            out.append((time.monotonic(), r, g, b))
        return orig(slot, r, g, b, on=on, force=force, raw=raw)

    eng._set_slot = spy
    try:
        eng._update_staged_color(0, 0, 255)
        time.sleep(gap)
        t_sw = time.monotonic()
        eng.set_scene("rainbow", reason="test")
        time.sleep(1.5)
    finally:
        eng._set_slot = orig
    late = [w for w in out if w[0] > t_sw + 0.45]
    red = sum(1 for _, r, g, b in late if r > b)
    return late, red


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        eng = sl.SceneEngine(sl.VirtualDriver(8), None, sl.TapTempo())
        sl._engine_ref[0] = eng
        eng.sim_devices("4x1,1x45,2x42,1x12", "drop")
        eng.scene_drifts["ocean"] = 0.0
        eng.scene_drifts["rainbow"] = 0.0

        print("1. colour then scene within 1s: the old scene goes back to red")
        late, red = run(eng, 0.5)
        check("the outgoing scene kept painting", len(late) > 50, "%d writes" % len(late))
        check("...in red", late and red / float(len(late)) > 0.9, "%d of %d red" % (red, len(late)))

        print("2. colour, a pause, then scene: the old scene stays blue")
        late, red = run(eng, 1.5)
        check("the outgoing scene kept painting", len(late) > 50, "%d writes" % len(late))
        check("...in blue", late and red / float(len(late)) < 0.1, "%d of %d red" % (red, len(late)))
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)


if __name__ == "__main__":
    main()
