#!/usr/bin/env python3
"""Skipping a light during Map leaves it off the stage — and nothing puts it back.

Two behaviours land together here because they are the same promise made twice:

1. "Skip this light" (was "Don't use this light") advances straight to the next light. It used
   to stop the chase and demand a second tap naming which grid cell should become the resulting
   hole. It doesn't any more — the cells you never tap while placing the rest of the lights are
   the holes. Undo has to be able to reverse a Skip, and that is the part with teeth: a Skip
   leaves NO entry in _mapping_assignments, so a naive Undo would pop an unrelated EARLIER
   device off the stack and silently re-open a slot that was already correctly filled.

2. _finish_mapping no longer backfills. Until 2026-09-13 any discovered light that finished the
   session without an assignment was dropped into the first free cell — so a light you skipped
   could still reappear on the stage somewhere, and "more bulbs turned up than I want, leave the
   extras out" was not expressible at all.

Everything here drives the real SceneEngine methods (skip_current_light, undo_mapping,
_finish_mapping) bound onto a stub that supplies only their collaborators — the light drivers,
the settings writer and the identify chase. Reimplementing any of the three would proved nothing.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_mapping_skip.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Virtual(object):
    def resize(self, n):
        self.n = n

    def set_light(self, *a, **k):
        pass


class _Eng(object):
    """The real mapping decision methods on a stub that owns nothing but state.

    The three methods under test are bound from SceneEngine directly. Everything stubbed below is
    a COLLABORATOR of theirs, never one of them: the identify chase (network), the Govee driver
    (network), the settings writer (disk), the slot table and the scene engine itself.
    """
    skip_current_light = sl.SceneEngine.skip_current_light
    undo_mapping = sl.SceneEngine.undo_mapping
    def first_preset(self):                # collaborator of _finish_mapping (favorite presets, 2026-12-31; hil/test_favorite_presets.py)
        pass
    assign_mapping_position = sl.SceneEngine.assign_mapping_position
    _finish_mapping = sl.SceneEngine._finish_mapping
    _end_virtual_stage = sl.SceneEngine._end_virtual_stage   # _finish_mapping leaves Map's virtual stage (2026-10-14)
    def _clear_mic_light_picks(self):      # collaborator of _finish_mapping (mic lights, 2026-10-17); not under test here
        pass

    _clear_remap = sl.SceneEngine._clear_remap      # _finish_mapping calls it; see test_remap.py
    later_current_light = sl.SceneEngine.later_current_light
    _mapping_next = sl.SceneEngine._mapping_next
    _mapping_seed_queue = sl.SceneEngine._mapping_seed_queue

    def __init__(self, ips, grid_size):
        self._per_segment_skus = set()
        self._mapping_active = True
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_ips = list(ips)
        self._mapping_current = 0
        self._mapping_current_seg = 1
        self._mapping_seg = 1
        self._mapping_dir = 1
        self._mapping_assignments = []
        self._mapping_assigned_positions = set()
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()
        self._mapping_dirs = {}
        self._mapping_segs = {}
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_grid_size = grid_size
        self._mapping_grid_configured = True
        self._mapping_old_map = [None] * grid_size
        self._strip_indices = set()
        self._strip_dir = {}
        self._seg_placements = {}
        self._seg_disabled = {}
        self._remap_retained = None
        self._remap_active = False
        self._remap_phase = None
        self._remap_selected = set()
        self._remap_scan_ips = []
        self._remap_prev_scene = None
        self._remap_prev_color = None
        self.light_map = [None] * grid_size
        self.virtual = _Virtual()
        self.real = None
        self.offline_indices = set()
        self.requires_remap = False
        self._simulated = False
        self.current = "disco"
        # what the chase was asked to light, in order — the visible proof of where Undo landed
        self.lit = []
        self.finished = False
        self._mapping_seed_queue()      # what /mapping/grid does before the chase starts

    # --- collaborators, all stubbed ------------------------------------------------
    def _stop_mapping_loop(self):
        pass

    def _light_mapping_bulb(self, disc_idx):
        # The real one seeds these two off the SKU before the chase; assign_mapping_position
        # reads _mapping_seg, so the stub has to honour that contract or the test would be
        # exercising a stale value the shipping code never sees.
        self._mapping_seg = self._mapping_segs.get(disc_idx, 1)
        self._mapping_dir = self._mapping_dirs.get(disc_idx, 1)
        self.lit.append(disc_idx)

    def _resolve_seg_counts(self):
        pass

    def _build_slots(self):
        pass

    def _update_staged_color(self, *a, **k):
        pass

    def set_scene(self, name, **k):
        self.current = name

    def start_health_monitor(self):
        pass


# ---------------------------------------------------------------------------------------------
# _finish_mapping calls save_settings()/save_settings_keys(), and those spawn a DAEMON THREAD
# that rewrites the repo's real settings.json — the live rig's light map, strip directions and
# device ids. Nothing about being "a test" stops that. The first draft of this file left them
# unstubbed and survived only because the interpreter exited before the writer thread got the
# GIL; that is luck, not a passing test. So patch them at module scope, before a single check
# runs, and assert at the end that the real file was never touched.
_REAL_SETTINGS = sl.SETTINGS_PATH
_SETTINGS_BEFORE = _REAL_SETTINGS.read_bytes() if _REAL_SETTINGS.exists() else None

_WRITES = {"map": None, "keys": None}


def _fake_save_settings(light_map):
    _WRITES["map"] = list(light_map)


def _fake_save_settings_keys(**k):
    _WRITES["keys"] = dict(k)


def _fake_driver(light_map):
    return None


sl.save_settings = _fake_save_settings
sl.save_settings_keys = _fake_save_settings_keys
sl.GoveeDriver = _fake_driver


print("\n=== Skip advances, no depopulate tap ===")
e = _Eng(["a", "b", "c"], 3)
e.assign_mapping_position(0)          # a -> slot 0
e.skip_current_light()                # b skipped
check("skip did not park on a depopulate tap", e._mapping_awaiting_depopulate is False,
      "awaiting_depopulate=%s" % e._mapping_awaiting_depopulate)
check("skip advanced to the next light", e._mapping_current == 2,
      "current=%d" % e._mapping_current)
check("the next light was lit for the operator", e.lit[-1] == 2, "lit=%s" % e.lit)
check("the skipped light is recorded as excluded", e._mapping_excluded_disc == {1},
      "excluded=%s" % sorted(e._mapping_excluded_disc))
check("skip claimed no grid position", e._mapping_assigned_positions == {0},
      "assigned=%s" % sorted(e._mapping_assigned_positions))
check("skip disabled no grid position", e._mapping_disabled_positions == set(),
      "disabled=%s" % sorted(e._mapping_disabled_positions))

print("\n=== Undo reverses the Skip, not an earlier light ===")
e.undo_mapping()
check("undo went back to the skipped light", e._mapping_current == 1,
      "current=%d" % e._mapping_current)
check("undo re-lit the skipped light", e.lit[-1] == 1, "lit=%s" % e.lit)
check("undo cleared the exclusion", e._mapping_excluded_disc == set(),
      "excluded=%s" % sorted(e._mapping_excluded_disc))
check("undo did NOT pop the earlier assignment", e._mapping_assignments == [(0, 0)],
      "assignments=%s" % e._mapping_assignments)
check("the earlier light still holds its slot", e._mapping_assigned_positions == {0},
      "assigned=%s" % sorted(e._mapping_assigned_positions))

print("\n=== A skipped light is not backfilled onto the stage ===")
e = _Eng(["a", "b", "c"], 4)
e.assign_mapping_position(0)          # a -> 0
e.skip_current_light()                # b skipped
e.assign_mapping_position(3)          # c -> 3, last light, finishes
check("mapping finished on the last light", e.current == "dim", "scene=%s" % e.current)
check("the skipped light is nowhere on the map", "b" not in (e.light_map or []),
      "map=%s" % (e.light_map,))
check("the placed lights are exactly where they were tapped",
      e.light_map == ["a", None, None, "c"], "map=%s" % (e.light_map,))
check("the committed map is what was written to disk",
      _WRITES["map"] == ["a", None, None, "c"], "saved=%s" % (_WRITES["map"],))

print("\n=== More lights than slots: the leftovers stay off ===")
# The operator's own case: a fourth bulb turned up and they want the stage to stay a 3-light
# stage. Skipping the extra has to be enough; nothing may put it in the spare cell.
e = _Eng(["a", "b", "c", "d"], 4)
e.assign_mapping_position(0)
e.assign_mapping_position(1)
e.assign_mapping_position(2)
e.skip_current_light()                # d skipped, last light, finishes
check("the extra light never reached the map", "d" not in (e.light_map or []),
      "map=%s" % (e.light_map,))
check("the spare cell stayed empty", e.light_map == ["a", "b", "c", None],
      "map=%s" % (e.light_map,))

print("\n=== Later: flick to the light you want, then place it ===")
e = _Eng(["a", "b", "c", "d"], 4)
e.later_current_light()               # a to the back
e.later_current_light()               # b to the back
check("Later showed the next light each time", e.lit[-2:] == [1, 2], "lit=%s" % e.lit)
e.assign_mapping_position(3)          # c -> slot 3
check("after placing, the line is d, a, b", e._mapping_queue == [3, 0, 1],
      "queue=%s" % e._mapping_queue)
e.undo_mapping()                      # un-place c
check("undo #1 brings back c, unplaced", e._mapping_current == 2 and not e._mapping_assignments
      and e._mapping_assigned_positions == set(), "current=%d" % e._mapping_current)
e.undo_mapping()                      # un-Later b
e.undo_mapping()                      # un-Later a
check("three undos return to the start", e._mapping_queue[:1] == [0] and e.lit[-1] == 0
      and sorted(e._mapping_queue) == [0, 1, 2, 3], "queue=%s" % e._mapping_queue)

print("\n=== Later on the last light re-shows it ===")
e = _Eng(["a", "b"], 2)
e.assign_mapping_position(0)
e.later_current_light()
check("still on the last light, nothing recorded", e._mapping_current == 1 and e.lit[-1] == 1
      and e._mapping_history[-1][0] == "place", "hist=%s" % e._mapping_history)

print("\n=== Later'd lights come back round, and the line ends the session ===")
e = _Eng(["a", "b", "c"], 3)
e.later_current_light()               # a back
e.assign_mapping_position(1)          # b -> 1
e.assign_mapping_position(2)          # c -> 2
check("a came back round", e._mapping_current == 0, "current=%d" % e._mapping_current)
e.assign_mapping_position(0)          # a -> 0, line empty
check("an empty line finishes the Map", e.light_map == ["a", "b", "c"],
      "map=%s" % (e.light_map,))

print("\n=== Local lights are placed before bridge lights ===")
_real_load = sl.load_settings
sl.load_settings = lambda: {"bridge_prefixes": ["192.168.68."]}
try:
    e = _Eng(["192.168.68.5", "192.168.8.20", "192.168.68.7", "192.168.8.21"], 4)
finally:
    sl.load_settings = _real_load
check("local first, bridge after, each in found order", e._mapping_queue == [1, 3, 0, 2],
      "queue=%s" % e._mapping_queue)
check("the first light shown is a local one", e._mapping_current == 1,
      "current=%d" % e._mapping_current)

print("\n=== the real settings.json was never touched ===")
_after = _REAL_SETTINGS.read_bytes() if _REAL_SETTINGS.exists() else None
check("the live rig's settings.json is byte-identical", _after == _SETTINGS_BEFORE,
      "%s" % _REAL_SETTINGS)

print("\n=== summary ===")
if FAILED:
    print("  FAIL — %d check(s): %s" % (len(FAILED), ", ".join(FAILED)))
    sys.exit(1)
print("  all checks passed")
