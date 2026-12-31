#!/usr/bin/env python3
"""Remap: pull a few lights off the map mid-show, then put them where they belong.

The design is "the back half of Mapping, short-circuited". Phase "pick" runs with the show
completely untouched — selecting a light colours a dot on the iPad and sends nothing to any
bulb. Phase "place" is an ORDINARY mapping session whose state place_remap() seeded, so from
there on the identify chase, the overlay, assign/Retry/Flip/Skip/Undo and _finish_mapping are
all the shipping code, running on 3 lights instead of 9.

That reuse is what makes the feature cheap, and it is also where the danger is: _finish_mapping
was written to commit a WHOLE stage from scratch. Three of its steps had to learn that some
lights were never in this session at all —

  * the map itself (it started from a blank grid, which would wipe every retained light),
  * each retained strip's direction (rebuilt from this session's assignments alone, so a
    retained strip would come back running backwards with nothing in the UI to explain it),
  * the stable device ids the health monitor needs to find a light again after a DHCP move
    (rebuilt from this scan alone, so a retained light that was quiet would lose its id).

Those three are the reason this file exists. Everything is driven through the real SceneEngine
methods; the only things stubbed are their collaborators — drivers, disk, and the identify
chase — never a method under test.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_remap.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-64s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


# ---------------------------------------------------------------------------------------------
# _finish_mapping's savers spawn DAEMON THREADS that rewrite the repo's real settings.json — the
# live rig's light map, strip directions and device ids. Patch them before a single check runs,
# and assert at the end that the real file was never touched. (See test_mapping_skip.py, where
# an earlier draft survived that only because the interpreter exited first.)
_REAL_SETTINGS = sl.SETTINGS_PATH
_SETTINGS_BEFORE = _REAL_SETTINGS.read_bytes() if _REAL_SETTINGS.exists() else None

_WRITES = {"map": None, "keys": None}
_PREV_SETTINGS = {"device_id_map": {}}


sl.save_settings = lambda m: _WRITES.__setitem__("map", list(m))
sl.save_settings_keys = lambda **k: _WRITES.__setitem__("keys", dict(k))
sl.GoveeDriver = lambda m: None
sl.load_settings = lambda: dict(_PREV_SETTINGS)


class _Virtual(object):
    def __init__(self, n=0):
        self.n = n

    def resize(self, n):
        self.n = n

    def set_light(self, *a, **k):
        pass


class _Eng(object):
    """The real remap + mapping decision methods on a stub that owns nothing but state."""
    start_remap = sl.SceneEngine.start_remap
    toggle_remap_position = sl.SceneEngine.toggle_remap_position
    place_remap = sl.SceneEngine.place_remap
    cancel_remap = sl.SceneEngine.cancel_remap
    _remap_new_ips = sl.SceneEngine._remap_new_ips
    _remap_back_to_pick = sl.SceneEngine._remap_back_to_pick
    _clear_remap = sl.SceneEngine._clear_remap
    assign_mapping_position = sl.SceneEngine.assign_mapping_position
    skip_current_light = sl.SceneEngine.skip_current_light
    undo_mapping = sl.SceneEngine.undo_mapping
    def first_preset(self):                # collaborator of _finish_mapping (favorite presets, 2026-12-31; hil/test_favorite_presets.py)
        pass
    cancel_mapping = sl.SceneEngine.cancel_mapping
    done_mapping = sl.SceneEngine.done_mapping
    finish_mapping_scan = sl.SceneEngine.finish_mapping_scan
    _abandon_mapping_scan = sl.SceneEngine._abandon_mapping_scan
    _finish_mapping = sl.SceneEngine._finish_mapping
    _mapping_next = sl.SceneEngine._mapping_next
    _mapping_seed_queue = sl.SceneEngine._mapping_seed_queue
    later_current_light = sl.SceneEngine.later_current_light
    move_light = sl.SceneEngine.move_light
    undo_move_light = sl.SceneEngine.undo_move_light
    add_light = sl.SceneEngine.add_light
    _move_or_add = sl.SceneEngine._move_or_add

    def _identify_end(self):
        pass

    def __init__(self, light_map, scan=None, strips=(), strip_dir=None, strip_ips=("s1", "s4")):
        self._per_segment_skus = set()
        self._strip_ips = set(strip_ips)
        self.light_map = list(light_map)
        self._mapping_active = False
        self._mapping_scanning = False
        self._mapping_error = None
        self._mapping_found_count = 0
        self._mapping_scan_stop = sl.threading.Event()
        self._mapping_scan_gen = 0
        self._mapping_lan_off_entries = []
        self._mapping_touched_lights = False
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_ips = list(scan if scan is not None else [ip for ip in light_map if ip])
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
        self._mapping_grid_size = 0
        self._mapping_grid_configured = False
        self._mapping_old_map = list(light_map)
        self._remap_active = False
        self._remap_phase = None
        self._remap_selected = set()
        self._remap_moves = []
        self._scene_lock = sl.threading.RLock()
        self._gen = 0
        self.cleared_picks = 0
        self._remap_retained = None
        self._remap_scan_ips = []
        self._found_ips = []
        self._remap_prev_scene = None
        self._remap_prev_color = None
        self._strip_indices = set(strips)
        self._strip_dir = dict(strip_dir or {})
        self._seg_placements = {}
        self._seg_disabled = {}
        self.virtual = _Virtual(len(light_map))
        self.real = None
        self.offline_indices = set()
        self.requires_remap = False
        self._simulated = False
        self.current = "ocean"
        self.staged_color = (0, 68, 255)
        # observable side effects
        self.lit = []
        self.scenes = []
        self.frames_sent = 0        # anything that would reach a real light

    # --- collaborators, all stubbed ------------------------------------------------
    def _stop_mapping_loop(self):
        pass

    def _light_mapping_bulb(self, disc_idx):
        # The real one seeds these off the SKU before the chase; assign_mapping_position reads
        # _mapping_seg, so the stub honours that contract. It also drives real lights — which is
        # exactly what the "nothing happens during pick" checks below are counting.
        self._mapping_seg = self._mapping_segs.get(disc_idx, 1)
        self._mapping_dir = self._mapping_dirs.get(disc_idx, 1)
        # The real one also shrinks the iPad's stage preview to the number of lights in THIS
        # session — the one piece of non-mapping state the place phase changes, and therefore the
        # one thing _remap_back_to_pick's restore has to undo. Stubbing it away would make that
        # restore unfalsifiable.
        self.virtual.resize(len(self._mapping_ips))
        self.lit.append(disc_idx)
        self.frames_sent += 1

    def _resolve_seg_counts(self):
        # The real one re-derives which STAGE INDICES hold strips by looking each mapped IP up in
        # _last_scan_devices and calling device_segments(sku). _finish_mapping calls it on the
        # freshly built map and then uses _strip_indices to decide which slots get a direction, so
        # a stub that left the PREVIOUS session's indices in place would quietly grade the wrong
        # slots — it did, and that is what made the "moved strip keeps its direction" check look
        # like a bug in the shipping code.
        self._strip_indices = {i for i, ip in enumerate(self.light_map)
                               if ip in self._strip_ips}

    def _build_slots(self):
        pass

    def _kill(self):
        pass

    def _end_virtual_stage(self):
        pass

    def _clear_mic_light_picks(self):
        self.cleared_picks += 1

    def _set_scene_locked(self, name, **k):
        self.scenes.append(name)
        self.frames_sent += 1

    def _update_staged_color(self, r, g, b, **k):
        self.staged_color = (r, g, b)

    def set_scene(self, name, **k):
        self.current = name
        self.scenes.append(name)
        self.frames_sent += 1

    def start_health_monitor(self):
        pass

    def _place_now(self):
        """place_remap() hands the chase to a daemon thread (set_scene off, 0.1s, light bulb 0).
        Run that body inline instead of sleeping in a test — it is three stubbed calls."""
        self.place_remap()
        if self._remap_phase == "place":
            self.set_scene("off", reason="remap-identify")
            self._light_mapping_bulb(0)


def _eng(**kw):
    return _Eng(**kw)


# A 6-slot stage with 4 lights: two bulbs, two strips. Slots 2 and 5 are empty.
MAP6 = ["b0", "s1", None, "b3", "s4", None]
STRIPS = {1, 4}
DIRS = {1: -1, 4: 1}


print("\n=== Pick: choosing lights does nothing to the stage ===")
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
before = e.frames_sent
e.start_remap()
check("remap opened in the pick phase", e._remap_active and e._remap_phase == "pick",
      "active=%s phase=%s" % (e._remap_active, e._remap_phase))
e.toggle_remap_position(1)
e.toggle_remap_position(3)
check("two lights are pulled", e._remap_selected == {1, 3},
      "selected=%s" % sorted(e._remap_selected))
e.toggle_remap_position(1)
check("tapping again puts one back", e._remap_selected == {3},
      "selected=%s" % sorted(e._remap_selected))
e.toggle_remap_position(2)
check("an empty slot cannot be pulled", e._remap_selected == {3},
      "selected=%s" % sorted(e._remap_selected))
e.toggle_remap_position(99)
check("an off-grid tap is ignored", e._remap_selected == {3},
      "selected=%s" % sorted(e._remap_selected))
check("NOTHING reached the lights during the whole pick phase", e.frames_sent == before,
      "frames=%d scenes=%s" % (e.frames_sent - before, e.scenes))
check("the map itself is untouched", e.light_map == MAP6, "map=%s" % (e.light_map,))
check("the show is still running", e.current == "ocean", "scene=%s" % e.current)

print("\n=== Pick: a light the scan found that isn't on the map is auto-queued ===")
e = _eng(light_map=MAP6, scan=["b0", "s1", "b3", "s4", "NEW1", "NEW2"],
         strips=STRIPS, strip_dir=DIRS)
e.start_remap()
check("both new lights were noticed", e._remap_new_ips() == ["NEW1", "NEW2"],
      "new=%s" % e._remap_new_ips())
check("they are queued even with nothing pulled", e._remap_selected == set())
e._place_now()
check("Place worked on new lights alone", e._remap_phase == "place",
      "phase=%s" % e._remap_phase)
check("the queue is exactly the new lights", e._mapping_ips == ["NEW1", "NEW2"],
      "queue=%s" % (e._mapping_ips,))

print("\n=== Place: the rest of the rig is protected, the holes are open ===")
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e._mapping_error = "no_lights"        # the scan found nothing; the remap must not care
e.start_remap()
e.toggle_remap_position(1)
e.toggle_remap_position(3)
e._place_now()
check("the queue is the pulled lights, in slot order", e._mapping_ips == ["s1", "b3"],
      "queue=%s" % (e._mapping_ips,))
check("exactly the retained slots are locked", e._mapping_assigned_positions == {0, 4},
      "locked=%s" % sorted(e._mapping_assigned_positions))
check("nothing is marked unusable — freed AND always-empty slots are targets",
      e._mapping_disabled_positions == set(),
      "disabled=%s" % sorted(e._mapping_disabled_positions))
check("the grid stayed the size of the stage", e._mapping_grid_size == 6,
      "grid=%d" % e._mapping_grid_size)
check("the stage went dark for the identify chase", "off" in e.scenes, "scenes=%s" % e.scenes)
# A remap does not need the scan to have succeeded — the lights are already known. But a scan that
# came back empty leaves _mapping_error set, and the mapping overlay reads that BEFORE it draws the
# placement grid: the operator lands on "No lights found" over an empty stage with the identify
# chase running underneath. Seen for real on the sim, which has no discoverable Govee devices.
check("a failed scan does not poison the placement screen", e._mapping_error is None,
      "error=%s" % e._mapping_error)
check("the first pulled light is being chased", e.lit == [0], "lit=%s" % e.lit)
check("a pulled strip kept the direction it already had", e._mapping_dirs.get(0) == -1,
      "dirs=%s" % e._mapping_dirs)

# a retained slot must be untappable — this is assign_mapping_position's own early return
e.assign_mapping_position(0)
check("tapping a retained light's slot does nothing", e._mapping_assignments == [],
      "assignments=%s" % e._mapping_assignments)
e.assign_mapping_position(5)          # an always-empty slot
check("an always-empty slot accepts a light", e._mapping_assignments == [(0, 5)],
      "assignments=%s" % e._mapping_assignments)
e.assign_mapping_position(1)          # the hole the strip just left
check("a freed slot accepts a light", e._mapping_assignments == [(0, 5), (1, 1)],
      "assignments=%s" % e._mapping_assignments)

print("\n=== Commit: the lights you kept survive it ===")
check("mapping finished", e._remap_active is False, "remap_active=%s" % e._remap_active)
check("retained lights are exactly where they were", e.light_map[0] == "b0" and e.light_map[4] == "s4",
      "map=%s" % (e.light_map,))
check("the pulled lights moved to where they were tapped",
      e.light_map == ["b0", "b3", None, None, "s4", "s1"], "map=%s" % (e.light_map,))
check("the grid did not grow", len(e.light_map) == 6, "len=%d" % len(e.light_map))
check("that is what was written to disk", _WRITES["map"] == ["b0", "b3", None, None, "s4", "s1"],
      "saved=%s" % (_WRITES["map"],))
check("the retained strip kept its direction", e._strip_dir.get(4) == 1,
      "strip_dir=%s" % e._strip_dir)
check("the moved strip carried its direction to its new slot", e._strip_dir.get(5) == -1,
      "strip_dir=%s" % e._strip_dir)

check("a remap can be started again afterwards — the session is fully over",
      e._mapping_touched_lights is False, "touched=%s" % e._mapping_touched_lights)

print("\n=== Commit: a retained light that missed the scan keeps its device id ===")
# The health monitor finds a light again after a DHCP move by its stable id. b0 is retained and
# deliberately absent from _last_scan_ids — it was asleep, or simply never probed.
_PREV_SETTINGS["device_id_map"] = {"0": "ID-B0", "1": "ID-S1", "3": "ID-B3", "4": "ID-S4"}
sl._last_scan_ids.clear()
sl._last_scan_ids.update({"s1": "ID-S1", "b3": "ID-B3"})     # b0 and s4 stayed quiet
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e.toggle_remap_position(1)
e.toggle_remap_position(3)
e._place_now()
e.assign_mapping_position(5)
e.assign_mapping_position(1)
ids = (_WRITES["keys"] or {}).get("device_id_map", {})
check("a retained light that answered nothing kept its id", ids.get("0") == "ID-B0",
      "ids=%s" % ids)
check("a retained strip that answered nothing kept its id", ids.get("4") == "ID-S4",
      "ids=%s" % ids)
check("a moved light's id followed it to its new slot", ids.get("5") == "ID-S1",
      "ids=%s" % ids)
check("an emptied slot carries no stale id", "3" not in ids, "ids=%s" % ids)
sl._last_scan_ids.clear()
_PREV_SETTINGS["device_id_map"] = {}

print("\n=== Done mid-place: what was placed stays, the rest go back to their old spots ===")
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e.toggle_remap_position(1)
e.toggle_remap_position(3)
e._place_now()
first = e._mapping_ips[e._mapping_current]
other = (set((MAP6[1], MAP6[3])) - {first}).pop()
e.assign_mapping_position(5)
e.done_mapping()
check("the placed light has its new spot", e.light_map[5] == first, e.light_map)
check("the one not reached is back where it was", e.light_map[MAP6.index(other)] == other, e.light_map)
check("no light was lost", {x for x in e.light_map if x} == {x for x in MAP6 if x}, e.light_map)
check("strips that stayed keep their direction", all(e._strip_dir.get(i) == d for i, d in DIRS.items()
      if i < 6 and e.light_map[i] == MAP6[i] and i in e._strip_indices), (e._strip_dir, DIRS))
check("the session is over", not e._mapping_active and not e._remap_active)
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e.toggle_remap_position(1)
e._place_now()
e.done_mapping()
check("Done with nothing placed changes nothing", e.light_map == MAP6, e.light_map)
# a full Map left early: every light is in the session, one placed, one left out on purpose
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e._mapping_ips = [ip for ip in MAP6 if ip]
e._mapping_old_map, e._remap_retained, e._mapping_grid_size, e._mapping_active = list(MAP6), None, 6, True
a, out = 0, len(e._mapping_ips) - 1
free = MAP6.index(None) if None in MAP6 else 5
e._mapping_assignments, e._mapping_excluded_disc = [(a, free)], {out}
placed, left_out = e._mapping_ips[a], e._mapping_ips[out]
e.done_mapping()
check("full Map: the placed light moved, once", e.light_map[free] == placed and e.light_map.count(placed) == 1, e.light_map)
check("...the one left out stays out", left_out not in e.light_map, e.light_map)
check("...every other light stays where it was", all(e.light_map[i] == ip for i, ip in enumerate(MAP6)
      if ip and ip not in (placed, left_out) and i != free), (e.light_map, MAP6))

print("\n=== Cancel mid-place: the map comes back and so does the show ===")
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e.toggle_remap_position(1)
e.toggle_remap_position(3)
e._place_now()
e.assign_mapping_position(5)          # place one, then bail
check("light_map is untouched right up to the moment of commit", e.light_map == MAP6,
      "map=%s" % (e.light_map,))
check("...but the iPad's little stage preview HAS shrunk to the queue",
      e.virtual.n == 2, "virtual=%s" % e.virtual.n)
e.cancel_mapping()
check("the map is byte-identical to before the remap", e.light_map == MAP6,
      "map=%s" % (e.light_map,))
# _light_mapping_bulb resizes the virtual stage to the number of lights in the session (2 here).
# That is the one piece of state the place phase really does change outside the mapping block,
# so it is also the one thing Cancel's restore has to actually undo — without it the preview
# comes back as a 2-light stage over a 6-light rig.
check("the stage preview is a full stage again", e.virtual.n == 6, "virtual=%s" % e.virtual.n)
check("the show resumed, it did NOT go to off", e.current == "ocean", "scene=%s" % e.current)
check("the colour came back too", e.staged_color == (0, 68, 255), "color=%s" % (e.staged_color,))
check("we are back on the pick screen", e._remap_active and e._remap_phase == "pick",
      "active=%s phase=%s" % (e._remap_active, e._remap_phase))
check("Cancel cleared the selection", e._remap_selected == set(),
      "selected=%s" % sorted(e._remap_selected))
check("the scan is back in hand for the pick grid", e._mapping_ips == ["b0", "s1", "b3", "s4"],
      "ips=%s" % (e._mapping_ips,))

print("\n=== Undo on the very first light: same, but the selection is kept ===")
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e.toggle_remap_position(1)
e.toggle_remap_position(3)
e._place_now()
e.undo_mapping()
check("the map is byte-identical to before the remap", e.light_map == MAP6,
      "map=%s" % (e.light_map,))
check("the show resumed", e.current == "ocean", "scene=%s" % e.current)
check("we are back on the pick screen", e._remap_phase == "pick", "phase=%s" % e._remap_phase)
check("Undo KEPT the selection", e._remap_selected == {1, 3},
      "selected=%s" % sorted(e._remap_selected))

print("\n=== A strip and a bulb are interchangeable in a freed slot ===")
# Per-segment placement was retired 2026-09-10 — every device, strip or bulb, takes exactly one
# grid slot — so swapping a strip and a bulb is just two ordinary taps.
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e.toggle_remap_position(1)            # a strip
e.toggle_remap_position(3)            # a bulb
e._place_now()
e.assign_mapping_position(3)          # strip s1 into the bulb's old slot
e.assign_mapping_position(1)          # bulb b3 into the strip's old slot
check("the strip took the bulb's slot and vice versa",
      e.light_map == ["b0", "b3", None, "s1", "s4", None], "map=%s" % (e.light_map,))

print("\n=== Too many lights for the stage: the extras just stay off ===")
e = _eng(light_map=MAP6, scan=["b0", "s1", "b3", "s4", "NEW1", "NEW2", "NEW3"],
         strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e._place_now()                        # 3 new lights, only 2 empty slots (2 and 5)
check("the grid did NOT grow to fit them", e._mapping_grid_size == 6,
      "grid=%d" % e._mapping_grid_size)
e.assign_mapping_position(2)
e.assign_mapping_position(5)
e.skip_current_light()                # nowhere left for NEW3 — skip it
check("the stage is still 6 slots", len(e.light_map) == 6, "len=%d" % len(e.light_map))
check("the skipped light is nowhere on the map", "NEW3" not in e.light_map,
      "map=%s" % (e.light_map,))
check("every original light is still where it was",
      e.light_map == ["b0", "s1", "NEW1", "b3", "s4", "NEW2"], "map=%s" % (e.light_map,))

print("\n=== Remap refuses when it would be the wrong tool ===")
e = _eng(light_map=[None, None, None])
e.start_remap()
check("an unmapped stage sends you to full Map instead", e._remap_active is False,
      "active=%s" % e._remap_active)
e = _eng(light_map=MAP6)
e._mapping_touched_lights = True      # a full Map is already mid-placement
e.start_remap()
check("it will not cut into a Map already placing lights", e._remap_active is False,
      "active=%s" % e._remap_active)

print("\n=== Two remaps in a row ===")
# Remap used to work exactly once per server start: _finish_mapping never cleared
# _mapping_touched_lights, and start_remap refuses while that is set. Found on the sim, not here
# — the earlier checks all drove place_remap() directly and never re-entered through the door.
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e.toggle_remap_position(1)
e.toggle_remap_position(3)
e._place_now()
e.assign_mapping_position(5)
e.assign_mapping_position(1)                       # committed
e._mapping_ips = [ip for ip in e.light_map if ip]  # a fresh scan, as the next Map hold would give
e.start_remap()
check("a second remap opens normally", e._remap_active and e._remap_phase == "pick",
      "active=%s phase=%s" % (e._remap_active, e._remap_phase))
e.toggle_remap_position(0)
check("and its picks register", e._remap_selected == {0},
      "selected=%s" % sorted(e._remap_selected))

print("\n=== Place while the search is still running ===")
# The search now runs until Done (20s+ on slow venue wifi). Place used to be silently refused
# mid-search; it now reads "Done searching" and ends the search, keeping what it found.
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
e.toggle_remap_position(1)
e._mapping_scanning = True
e.place_remap()
check("Place mid-search ends the search", e._mapping_scan_stop.is_set(), "")
check("and places nothing yet", e._remap_phase == "pick" and e.frames_sent == 0,
      "phase=%s frames=%d" % (e._remap_phase, e.frames_sent))

print("\n=== discover_govee_until: when the search ends ===")
_real_dg = sl.discover_govee
_rounds = []
def _fake_dg(**kw):
    _rounds.append(kw)
    return _script[len(_rounds) - 1] if len(_rounds) <= len(_script) else []
sl.discover_govee = lambda timeout=3.0, **kw: _fake_dg(**kw)
try:
    # A slow light turning up on round 3 is kept, in first-heard order, with a live count.
    _script = [["a"], None, ["b", "a"], []]
    counts = []
    got = sl.discover_govee_until(sl.threading.Event(), on_found=lambda f: counts.append(len(f)),
                                  round_s=0, quiet_s=0.05, max_s=5)
    check("keeps lights found on later rounds", got == ["a", "b"], "got=%s" % got)
    check("live count goes 1, 2", counts == [1, 2], "counts=%s" % counts)
    check("later rounds never re-arm every strip",
          all(r.get("rearm_on_new") is False for r in _rounds), "")
    # The wide bridged sweep only runs every Nth round; the rest ask known lights by name.
    _rounds[:] = []; _script = [[]] * 7
    sl._last_scan_devices["192.168.68.77"] = "H7087"      # heard earlier, not yet this search
    sl.discover_govee_until(sl.threading.Event(), round_s=0, quiet_s=60, max_s=0.2)
    sweeps = [i for i, r in enumerate(_rounds) if r.get("bridge_sweep")]
    check("the wide sweep runs only every %dth round" % sl.MAP_BRIDGE_SWEEP_EVERY,
          len(_rounds) > sl.MAP_BRIDGE_SWEEP_EVERY
          and all(i % sl.MAP_BRIDGE_SWEEP_EVERY == 0 for i in sweeps) and 0 in sweeps,
          "rounds=%d sweeps=%s" % (len(_rounds), sweeps[:4]))
    check("a light heard before is asked by name",
          all("192.168.68.77" in r["hint_ips"] for r in _rounds), "")
    sl._last_scan_devices.pop("192.168.68.77", None)
    # A reply read by another caller sharing port 4002 (strip watchdog, health monitor) counts.
    _rounds[:] = []; _script = [[], []]
    sl._last_heard_t["late"] = sl.time.monotonic() + 1     # heard after this search began
    sl._last_heard_t["stale"] = 0.0                         # heard long before it
    got = sl.discover_govee_until(sl.threading.Event(), round_s=0, quiet_s=0.05, max_s=5)
    check("a reply another caller read still counts", "late" in got and "stale" not in got,
          "got=%s" % got)
    sl._last_heard_t.clear()
    # Done: a set stop event ends it before another round.
    _rounds[:] = []; _script = []
    ev = sl.threading.Event(); ev.set()
    got = sl.discover_govee_until(ev, round_s=0, quiet_s=60, max_s=60)
    check("Done stops it at once", got == [] and _rounds == [], "rounds=%d" % len(_rounds))
    # An empty network gives up after quiet_s instead of running to the cap.
    _rounds[:] = []
    t = sl.time.monotonic()
    sl.discover_govee_until(sl.threading.Event(), round_s=0, quiet_s=0.1, max_s=30)
    check("an empty network gives up after the quiet time", sl.time.monotonic() - t < 2, "")
finally:
    sl.discover_govee = _real_dg

print("\n=== the real settings.json was never touched ===")
_after = _REAL_SETTINGS.read_bytes() if _REAL_SETTINGS.exists() else None
check("the live rig's settings.json is byte-identical", _after == _SETTINGS_BEFORE,
      "%s" % _REAL_SETTINGS)

print("\n=== summary ===")

print("\n=== Quick move: tap a light, tap an open square ===")
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
check("moving onto a taken square is refused (never a swap)", not e.move_light(0, 1) and e.light_map == MAP6)
check("moving an empty square is refused", not e.move_light(2, 5))
check("a bulb moves to an open square", e.move_light(0, 2) and e.light_map == [None, "s1", "b0", "b3", "s4", None],
      str(e.light_map))
check("saved straight away", _WRITES["map"] == e.light_map)
check("mic-light picks cleared like any remap", e.cleared_picks == 1)
check("the scene was entered again once", e.scenes[-1] == e.current)
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
e.start_remap()
check("a strip moves", e.move_light(1, 5) and e.light_map[5] == "s1" and e.light_map[1] is None)
check("...and keeps its direction on the new square", e._strip_dir.get(5) == -1 and 1 not in e._strip_dir,
      str(e._strip_dir))
check("...and the strip table follows", e._strip_indices == {4, 5}, str(e._strip_indices))
check("Cancel's restore point follows the moves", e._mapping_old_map == e.light_map)
check("Undo puts it back", e.undo_move_light() and e.light_map == MAP6 and e._strip_dir.get(1) == -1)
check("...and there is nothing left to undo", not e.undo_move_light())
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
check("outside Remap it does nothing", not e.move_light(0, 2) and e.light_map == MAP6)

print("\n=== New lights: from Devices' search, which may still be running; wired lights need no search ===")
_old_dmx = sl._DMX[0]
sl._DMX[0] = sl.DmxOutput({"backend": "null", "enabled": True, "wheel": {"count": 2}})
e = _eng(light_map=["b0", "s1", None, None, None, None], scan=[])
e._mapping_scanning = True
e.start_remap()
check("both wired swivels are offered at once", e._remap_new_ips() == ["dmx:340", "dmx:350"], str(e._remap_new_ips()))
e._found_ips = ["b0", "s1", "new1"]
e._mapping_scanning = False
check("a light found after opening is offered too", e._remap_new_ips() == ["new1", "dmx:340", "dmx:350"],
      str(e._remap_new_ips()))
e.place_remap()
check("Place queues exactly those", e._mapping_ips == ["new1", "dmx:340", "dmx:350"], str(e._mapping_ips))
e._remap_back_to_pick(keep_selection=True)
check("going back to picking still offers them", e._remap_new_ips() == ["new1", "dmx:340", "dmx:350"],
      str(e._remap_new_ips()))
sl._DMX[0] = sl.DmxOutput({"backend": "null", "enabled": True, "wheel": {"count": 1}})
check("a wired light removed in Devices is no longer offered", e._remap_new_ips() == ["new1", "dmx:340"],
      str(e._remap_new_ips()))
print("\n=== Tap an open square: a new wired light goes straight on ===")
sl._DMX[0] = sl.DmxOutput({"backend": "null", "enabled": True, "wheel": {"count": 2}})
e = _eng(light_map=MAP6, strips=STRIPS, strip_dir=DIRS)
check("not outside Remap", not e.add_light("dmx:340", 2))
e.start_remap()
check("not onto a taken square, nor a light that isn't new",
      not e.add_light("dmx:340", 0) and not e.add_light("dmx:999", 2) and not e.add_light("b0", 2))
check("added and saved", e.add_light("dmx:340", 2) and e.light_map[2] == "dmx:340" and _WRITES["map"] == e.light_map,
      str(e.light_map))
check("the other one is still offered, this one is not twice",
      e._remap_new_ips() == ["dmx:350"] and not e.add_light("dmx:340", 5))
check("strips keep their directions, the scene plays on", e._strip_dir.get(1) == -1 and e.scenes[-1] == e.current)
check("Undo takes it off again", e.undo_move_light() and e.light_map == MAP6 and
      e._remap_new_ips() == ["dmx:340", "dmx:350"], str(e.light_map))
sl._DMX[0] = _old_dmx

if FAILED:
    print("  FAIL — %d check(s): %s" % (len(FAILED), ", ".join(FAILED)))
    sys.exit(1)
print("  all checks passed")
