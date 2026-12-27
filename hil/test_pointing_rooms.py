#!/usr/bin/env python3
"""Pointing: Reset all and Rooms (2026-11-24).

A room is a named copy of the Pointing setup, in three parts: Lights (swivel spots + limits,
Stationary ticks, Disco Ball ticks), Lasers (highest/lowest/straight) and Audio (mic channel
mapping + kick/snare channels). Save / Load / Reset all take the same ticked parts and leave the
unticked ones alone.

    python3 hil/test_pointing_rooms.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
sl.AUDIO_MAP_PATH = os.path.join(tempfile.mkdtemp(), "audio_map.json")   # Rooms write the shared audio map: never the real one
sl.HeadMotion._loop = lambda self: None
ENG = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
ENG.sim_devices("2x15,2x1,2xhead", "drop")
hm = ENG.heads
A = sl.dmx_output().head_starts[0]


def settle():
    """save_settings_keys writes on a thread: wait until the file shows what the engine holds."""
    import time
    time.sleep(0.4)


def file():
    return json.loads(sl.SETTINGS_PATH.read_text())


def setup_room_one():
    hm.spots = {"audience": {str(A): [10.0, 20.0]}, "limit_l": {str(A): [80.0, 60.0]}}
    hm.scorp_limits = {"1": [80.0, -50.0, 5.0]}
    hm.disco_off = {A}
    ENG.spot_lights = {"stage": {"light-x"}}
    ENG.set_mic_lights([{"channel": 21, "threshold": 30.0, "lights": [0, 1], "enabled": True},
                        {"channel": 22, "threshold": 31.0, "lights": [2], "enabled": False}])
    ENG._beat_channels = [27, 28]


print("Snapshot, reset and apply")
setup_room_one()
snap_all = sl.room_snapshot(ENG, sl.ROOM_PARTS)
check("snapshot has the three parts", set(snap_all) == {"lights", "lasers", "audio"}, set(snap_all))
check("lights part holds spots, Stationary ticks, Disco ticks",
      snap_all["lights"]["head_spots"]["limit_l"][str(A)] == [80.0, 60.0]
      and snap_all["lights"]["spot_lights"] == {"stage": ["light-x"]}
      and snap_all["lights"]["head_disco_off"] == [A], snap_all["lights"])
check("lasers part holds the limits", snap_all["lasers"]["scorp_limits"] == {"1": [80.0, -50.0, 5.0]})
check("audio part holds mic slots and beat channels",
      snap_all["audio"]["mic_lights"][0]["channel"] == 21
      and snap_all["audio"]["beat_channels"] == [27, 28], snap_all["audio"])
json.dumps(snap_all)            # must be plain JSON

only_lasers = sl.room_snapshot(ENG, ("lasers",))
check("an unticked part is not in the snapshot", set(only_lasers) == {"lasers"})

sl.room_reset(ENG, ("lights", "lasers"))
check("reset clears lights", hm.spots == {} and hm.disco_off == set() and ENG.spot_lights == {})
check("reset clears lasers (the full range again)",
      hm.scorp_limits == {} and hm.scorp_limits_of(1) == (100.0, -100.0))
check("...and leaves the unticked audio alone",
      ENG._mic_lights_cfg[0]["channel"] == 21 and ENG._beat_channels == [27, 28])
check("no limit after reset", hm._limits_of(A) is None)
settle()
check("reset reaches settings.json",
      file().get("head_spots") == {} and file().get("scorp_limits") == {}, {k: file().get(k) for k in ("head_spots", "scorp_limits")})

sl.room_apply(ENG, snap_all, sl.ROOM_PARTS)
check("apply puts the lights back", hm.spots["limit_l"][str(A)] == [80.0, 60.0]
      and hm.disco_off == {A} and ENG.spot_lights == {"stage": {"light-x"}})
check("apply puts the lasers back", hm.scorp_limits_of(1) == (80.0, -50.0)
      and hm.scorp_straight_of(1) == 5.0)
check("apply puts the audio back",
      [s["channel"] for s in ENG._mic_lights_cfg] == [21, 22]
      and ENG._mic_lights_cfg[1]["enabled"] is False and ENG._beat_channels == [27, 28])

sl.room_reset(ENG, sl.ROOM_PARTS)
check("full reset also empties the audio mapping",
      all(s["channel"] is None and not s["lights"] for s in ENG._mic_lights_cfg)
      and ENG._beat_channels == [25, 26], (ENG._mic_lights_cfg, ENG._beat_channels))

sl.room_apply(ENG, snap_all, ("lasers",))
check("apply only touches the ticked parts", hm.scorp_limits_of(1) == (80.0, -50.0)
      and hm.spots == {})
sl.room_apply(ENG, {"lights": snap_all["lights"]}, ("lights", "lasers", "audio"))
check("a room missing a part leaves that part alone", hm.scorp_limits_of(1) == (80.0, -50.0)
      and hm.spots["limit_l"][str(A)] == [80.0, 60.0])

print("The room list")
setup_room_one()
check("a good name is trimmed", sl.room_name_ok("  Garage  ") == "Garage")
check("an empty name is refused", sl.room_name_ok("   ") is None)
check("a very long name is refused", sl.room_name_ok("x" * 41) is None)
check("not text is refused", sl.room_name_ok(None) is None and sl.room_name_ok(5) is None)

sl.room_save(ENG, "Garage", ("lights", "lasers"))
rooms = sl.room_list()
check("saved room is listed with its parts", rooms == {"Garage": ["lights", "lasers"]}, rooms)
check("an unticked part is not in the stored room",
      "audio" not in file()["rooms"]["Garage"], file()["rooms"]["Garage"].keys())

hm.spots, hm.scorp_limits = {}, {}
check("load puts a stored room back", sl.room_load(ENG, "Garage", ("lights", "lasers"))
      and hm.spots["limit_l"][str(A)] == [80.0, 60.0] and hm.scorp_limits_of(1) == (80.0, -50.0))
check("loading an unknown room says no", sl.room_load(ENG, "Nope", sl.ROOM_PARTS) is False)
check("deleting works", sl.room_delete("Garage") and sl.room_list() == {})
check("deleting an unknown room says no", sl.room_delete("Garage") is False)
sl.room_save(ENG, "Garage", ("lights",))
sl.room_save(ENG, "Garage", ("lasers",))
check("saving the same name replaces it", sl.room_list() == {"Garage": ["lasers"]}, sl.room_list())

print("Undo right after Reset or Load")
sl._ROOM_UNDO.clear()
setup_room_one()
sl.room_reset(ENG, ("lights", "lasers"))
check("reset emptied them", hm.spots == {} and hm.scorp_limits == {})
check("undo puts the reset parts back", sl.room_undo(ENG) is True
      and hm.spots["limit_l"][str(A)] == [80.0, 60.0] and hm.scorp_limits_of(1) == (80.0, -50.0))
check("undo only goes back once", sl.room_undo(ENG) is False)
sl.room_save(ENG, "Other", ("lights",))
hm.spots = {"audience": {str(A): [1.0, 2.0]}}
sl.room_load(ENG, "Other", ("lights",))
check("undo also undoes a load", sl.room_undo(ENG) is True
      and hm.spots == {"audience": {str(A): [1.0, 2.0]}}, hm.spots)

print("Undo a Save or a Delete")
sl._ROOM_UNDO.clear()
for n in list(sl.room_list()):
    sl.room_delete(n)
sl._ROOM_UNDO.clear()
sl.room_save(ENG, "Fresh", ("lights",))
check("undo of a brand-new save removes it", sl.room_undo(ENG) is True and sl.room_list() == {}, sl.room_list())
sl.room_save(ENG, "Old", ("lights",)); first = file()["rooms"]["Old"]
hm.spots = {"audience": {str(A): [3.0, 4.0]}}
sl.room_save(ENG, "Old", ("lights", "lasers"))
check("undo of a replace puts the old room back", sl.room_undo(ENG) is True
      and file()["rooms"]["Old"] == first and sl.room_list() == {"Old": ["lights"]}, sl.room_list())
sl.room_delete("Old")
check("undo of a delete brings the room back", sl.room_undo(ENG) is True and "Old" in sl.room_list())

print("Defaults")
hm.spots, hm.scorp_limits = {}, {}
check("limits are unset by default for every swivel", hm._limits_of(A) is None)
check("lasers default to the whole range", hm.scorp_limits_of(1) == (100.0, -100.0))
ends = [hm._spot_default(n, 1) for n in ("limit_l", "limit_r", "limit_f", "limit_b")]
check("No limit points at the real ends of travel", [e[0] for e in ends[:2]] == [hm.MAX_PAN_DEG, -hm.MAX_PAN_DEG]
      and [e[1] for e in ends[2:]] == [hm.MAX_LEAN_DEG, -hm.MAX_LEAN_DEG], ends)

print("The page (ui/index.html)")
import re                                                          # noqa: E402
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "ui", "index.html"), encoding="utf-8") as fh:
    UI = fh.read()
check("the drag pads are gone", 'class="pt-pad' not in UI and "wirePointPad" not in UI
      and "wireLaserPad" not in UI)
check("lights have four arrow buttons, lasers two",
      len(re.findall(r'data-dir="[lrud]"', UI[UI.index('id="pt-pad"'):UI.index('<!-- The role ticks')])) == 4
      and len(re.findall(r'data-dir="[ud]"', UI[UI.index('id="pl-pad"'):UI.index('id="pl-readout"')])) == 2)
bar = UI[UI.index('<div class="panel-footer device-filter-actions page-actions">', UI.index('id="pointing-modal"')):]
bar = bar[:bar.index('</div>\n    </div>')]
check("Reset all is in Rooms, not Pointing", "openRoomSheet('reset')" not in bar and UI.count("openRoomSheet('reset')\"") == 1
      and UI.index("openRoomSheet('reset')\"") > UI.index('id="pt-sheet"'))
menu = UI[UI.index('id="pointing-btn"'):UI.index('class="bar-pair"', UI.index('id="pointing-btn"'))]
check("Rooms sits in the main menu between Pointing and Undo/Done",
      'id="saving-btn"' in menu and "openRoomSheet('rooms')" in menu and "Rooms</button>" in menu)
check("keyboard arrows are handled", "ArrowLeft" in UI and "_ptStep(dir, PT_TAP)" in UI)
check("Rooms is a full page, not a popup", 'id="pt-sheet" class="device-filter-modal page-modal' in UI)
check("Yes / No appears only for Save, Load, Delete and Reset (a small window)",
      all(w in UI for w in ("_prConfirm(`Load Room", "_prConfirm(`Delete Room", "_prConfirm(exists", "_prConfirm(`Clear"))
      and "_twoTap" not in UI)

print("\n%s" % ("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED)))
sys.exit(1 if FAILED else 0)
