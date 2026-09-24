#!/usr/bin/env python3
"""A Fireworks blast takes the colour you picked, never a half-way blend.

Found in the 2026-09-23 colour survey: each blast commits one colour for its whole life, and it
sampled _live_color_eased() — the 0.35s melt after a colour press. A blast launched inside that
melt kept a mix of the old and new colours (red + green = olive) until the next blast, up to 16
beats later. The blast now reads the target, live_color.

The melt is pinned mid-way here (so every blast launches "inside" it) and the committed blast
colour is checked against the target's hue, allowing the scene's own per-blast hue wobble.

    python3 hil/test_fireworks_blast_color.py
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


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
        sl._engine_ref[0] = eng
        eng.sim_devices("2x15,4x1", "drop")
        eng.scene_speeds["fireworks"] = 3              # a blast every 2 beats
        eng.scene_drifts["fireworks"] = 0.0
        eng._update_staged_color(255, 0, 0)
        eng.set_scene("fireworks", instant=True, reason="test")
        time.sleep(0.5)
        eng._live_color_eased = lambda: (128, 128, 0)   # the melt, frozen half way to olive
        seen = []
        t_end = time.monotonic() + 6.0
        while time.monotonic() < t_end:
            c = eng._fw_blast_color
            if not seen or c != seen[-1]:
                seen.append(c)
            time.sleep(0.02)
        later = seen[1:]                                # blasts launched after the pin
        hues = [colorsys.rgb_to_hsv(*(x / 255.0 for x in c))[0] for c in later]
        off = [min(h, 1 - h) for h in hues]
        check("new blasts were launched", len(later) >= 2, len(later))
        check("every one is in the picked red, not the half-way olive",
              later and max(off) < 0.1, "hues %s" % [round(h, 3) for h in hues])
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
