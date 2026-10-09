#!/usr/bin/env python3
"""Colour tap, then a scene tap straight after: the old scene keeps its old colour.

Asked for 2026-10-08: "Scene 1 with Color 1 -> Color 2 Tap, then quickly -> Scene 2 tap. Scene 1
with Color 1 is unafected by this behavior, until the bloom overcomes it with scene 2 with
color 2." The iPad holds a colour tap back 1s; a scene tap inside that second sends the colour ON
the /scene request (?r=&g=&b=), which the handler parks in _ride_color for the switch to stage.

On a simulated rig, Ocean in red:
  1. Rainbow with blue riding along: the OUTGOING Ocean never writes a blue frame, not even one
     (a split-second flash of the new colour was the 323cc81 bug).
  2. Control, blue sent on its own first, then Rainbow: the outgoing Ocean is blue.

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


def run(eng, ride):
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
        if ride:
            eng._ride_color = ("rainbow", 0, 0, 255, False)     # what the /scene handler does
        else:
            eng._update_staged_color(0, 0, 255)
            time.sleep(1.5)
            del out[:]
        eng.set_scene("rainbow", reason="test")
        time.sleep(1.5)
    finally:
        eng._set_slot = orig
    red = sum(1 for _, r, g, b in out if r > b or max(r, g, b) < 8)   # Ocean dips near black
    return out, red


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

        print("1. colour riding the scene tap: the old scene never shows it")
        late, red = run(eng, True)
        check("the outgoing scene kept painting", len(late) > 50, "%d writes" % len(late))
        check("...and every write is red", late and red == len(late), "%d of %d red" % (red, len(late)))
        check("the new scene took blue", eng.staged_color == (0, 0, 255), eng.staged_color)

        print("2. colour sent first, then scene: the old scene is blue")
        late, red = run(eng, False)
        check("the outgoing scene kept painting", len(late) > 50, "%d writes" % len(late))
        check("...in blue", late and red / float(len(late)) < 0.1, "%d of %d red" % (red, len(late)))
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)


if __name__ == "__main__":
    main()
