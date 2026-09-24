#!/usr/bin/env python3
"""Holding a light during a location scene must not kill the scene.

Found on the rig 2026-09-24 (crash.log): three THREAD-DEATHs in four seconds, each
    _drift_loop -> _apply_drift_to_scene -> _set_indices -> _highlight_blend(i, *base, ...)
    TypeError: _highlight_blend() missing 1 required positional argument: 'on'
followed by SCENE-THREAD-DIED scene=front. _set_indices passed a held or fading light's colour
without its on-state. Any hold did it — a tap on the map, a mic light, a release fade — in any
location scene (Front/Back/Left/Right/Center/Centerfront).

On a simulated rig, in Front, with a bulb held and then fading back:
  1. _set_indices (the call that raised) paints without an exception, both for a light in the
     zone and one outside it.
  2. The scene thread and drift keep running for several seconds of hold + release.

    python3 hil/test_location_hold.py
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
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    died = []
    real_log = sl._crash_log
    sl._crash_log = lambda msg, *a, **k: (died.append(msg) if "DIED" in msg or "DEATH" in msg
                                          else None, real_log(msg, *a, **k))[1]
    try:
        eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
        sl._engine_ref[0] = eng
        eng.sim_devices("2x15,8x1", "drop")
        eng.scene_drifts["front"] = 1.0
        eng.set_scene("front", instant=True, reason="test")
        time.sleep(1.0)
        bulbs = [i for i, ip in enumerate(eng.light_map)
                 if ip is not None and i not in eng._strip_indices]
        zone = list(eng._active_indices)
        inside = [b for b in bulbs if b in zone]
        outside = [b for b in bulbs if b not in zone]
        print("1. _set_indices with held lights")
        for label, pick in (("in the zone", inside), ("outside the zone", outside)):
            if not pick:
                continue
            eng.set_ui_highlight([pick[0]])
            try:
                eng._set_indices(zone, *eng.live_color)
                err = None
            except Exception as e:                       # noqa: BLE001 — the bug WAS this
                err = e
            check("a held light %s paints without raising" % label, err is None, repr(err))
            eng.set_ui_highlight([])
            try:
                eng._set_indices(zone, *eng.live_color)  # now fading back down
                err = None
            except Exception as e:                       # noqa: BLE001
                err = e
            check("...and while it fades back", err is None, repr(err))
        print("2. the scene survives a hold")
        eng.set_ui_highlight(bulbs[:2])
        time.sleep(2.0)
        eng.set_ui_highlight([])
        time.sleep(2.0)
        check("no scene or drift thread died", not died, died[:2])
        check("still in Front", eng.current == "front", eng.current)
    finally:
        sl.SETTINGS_PATH = real_path
        sl._crash_log = real_log
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
