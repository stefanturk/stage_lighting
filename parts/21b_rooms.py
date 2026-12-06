"""Rooms (2026-11-24): Pointing's Reset all, and named copies of the whole setup.

A room has three parts, each ticked or not on Save / Load / Reset all:
  lights : swivel spots + left/right limits (head_spots), Stationary ticks (spot_lights),
           Disco Ball ticks (head_disco_off)
  lasers : each Scorpion's highest / lowest / straight (scorp_limits)
  audio  : the mic slots (channel, threshold, lights, enabled, filter) and kick/snare channels
Rooms are stored in settings.json under "rooms" so every iPad and Mac sees the same list.
"""

ROOM_PARTS = ("lights", "lasers", "audio")
ROOM_NAME_MAX = 40
DEFAULT_BEAT_CHANNELS = [25, 26]


def _room_parts(parts):
    return tuple(p for p in ROOM_PARTS if p in (parts or ()))


def room_name_ok(name):
    """The trimmed name, or None when it is not text, empty or too long."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    return name if 0 < len(name) <= ROOM_NAME_MAX else None


def room_snapshot(engine, parts):
    """{part: plain-JSON copy} of the ticked parts of the setup as it is right now."""
    hm, out = engine.heads, {}
    for p in _room_parts(parts):
        if p == "lights":
            out[p] = {"head_spots": {n: {k: list(a) for k, a in v.items()}
                                     for n, v in hm.spots.items()},
                      "spot_lights": {k: sorted(v) for k, v in engine.spot_lights.items() if v},
                      "head_disco_off": sorted(hm.disco_off)}
        elif p == "lasers":
            out[p] = {"scorp_limits": {k: list(v) for k, v in
                                       (getattr(hm, "scorp_limits", None) or {}).items()}}
        else:
            out[p] = {"mic_lights": [dict(s) for s in (engine._mic_lights_cfg or [])],
                      "beat_channels": [int(c) for c in engine._beat_channels]}
    return json.loads(json.dumps(out))


def _empty_part(engine, p):
    if p == "lights":
        return {"head_spots": {}, "spot_lights": {}, "head_disco_off": []}
    if p == "lasers":
        return {"scorp_limits": {}}
    # Audio: the same number of slots, each with no channel and no lights (the channel meters
    # and the slots' own count stay as the Inputs panel expects them).
    n = max(len(engine._mic_lights_cfg or []), ui24_audio.MIC_SLOTS)
    return {"mic_lights": [{"channel": None, "threshold": ui24_audio.DEFAULT_MIC_THRESHOLD,
                            "lights": [], "enabled": True} for _ in range(n)][:ui24_audio.MIC_SLOTS],
            "beat_channels": list(DEFAULT_BEAT_CHANNELS)}


def _beats_that_fit(beats):
    """A room's (or Reset's) kick/snare, unless the input in use is too small for them (2026-12-02: a mixer room or
    Reset's 25/26 on USB Aux or a 2-channel card made the capture refuse the card). Then the input keeps its own; the
    the mixer's stay stored in the audio map for when it is back."""
    try:
        if audio_map is None:
            return beats
        m, problems = audio_map.load(_am_path())
        width = int(m.get("channels") or 0)
        if problems or not m.get("in_use") or not width or all(1 <= c <= width for c in beats):
            return beats
        return list(audio_map.beat_channels(m))
    except Exception:
        return beats


def room_apply(engine, snap, parts):
    """Put the ticked parts of `snap` into the live program and settings.json. A part the
    snapshot lacks is left alone."""
    hm = engine.heads
    for p in _room_parts(parts):
        d = (snap or {}).get(p)
        if not isinstance(d, dict):
            continue
        if p == "lights":
            hm.spots = {str(n): {str(k): [float(a[0]), float(a[1])] for k, a in v.items()}
                        for n, v in (d.get("head_spots") or {}).items() if n in HeadMotion.SPOTS}
            engine.spot_lights = {str(k): {str(a) for a in v}
                                  for k, v in (d.get("spot_lights") or {}).items()
                                  if k in SceneEngine.SPOT_LIGHT_SPOTS}
            hm.disco_off = {int(x) for x in (d.get("head_disco_off") or [])}
            save_settings_keys(head_spots={n: dict(v) for n, v in hm.spots.items()},
                               spot_lights={k: sorted(v) for k, v in engine.spot_lights.items() if v},
                               head_disco_off=sorted(hm.disco_off))
            hm._range_cache = {}
            try:
                engine.refresh_spot_lights()
            except Exception:
                pass
        elif p == "lasers":
            hm.scorp_limits = {str(int(k)): [float(x) for x in v[:3]]
                               for k, v in (d.get("scorp_limits") or {}).items()}
            save_settings_keys(scorp_limits={k: list(v) for k, v in hm.scorp_limits.items()})
        else:
            slots = [{"channel": (int(s["channel"]) if s.get("channel") is not None else None),
                      "threshold": float(s.get("threshold", ui24_audio.DEFAULT_MIC_THRESHOLD)),
                      "lights": [int(x) for x in (s.get("lights") or [])],
                      "enabled": bool(s.get("enabled", True)),
                      "filter": _mic_filter(s.get("filter")), **_mic_learned(s)}
                     for s in (d.get("mic_lights") or [])][:ui24_audio.MIC_SLOTS]
            beats = _beats_that_fit([int(c) for c in (d.get("beat_channels") or DEFAULT_BEAT_CHANNELS)])
            engine.set_mic_lights(slots)
            engine._beat_channels = beats

            def _ui24(data, slots=slots, beats=beats):
                u = dict(data.get("ui24") or {})
                u["mic_lights"], u["beat_channels"] = slots, beats
                data["ui24"] = u
            mutate_settings(_ui24)
            audio_map_follow_lights(dict(load_settings().get("ui24") or {}))   # the shared audio map too
            try:                                  # the running capture child follows at once
                engine.audio_tempo.set_mic_slots(
                    [{"channel": s["channel"], "threshold": s["threshold"], "filter": s["filter"]}
                     for s in slots])
                engine.audio_tempo.set_beat_channels(beats)
            except Exception:
                pass


_ROOM_UNDO = []         # newest last: ("setup", snapshot, parts) for a Reset / Load,
                        # ("room", name, the room as it was or None) for a Save / Delete


def _room_remember(engine, parts):
    _ROOM_UNDO.append(("setup", room_snapshot(engine, parts), tuple(_room_parts(parts))))
    del _ROOM_UNDO[:-5]


def _room_remember_room(name):
    _ROOM_UNDO.append(("room", name, (load_settings().get("rooms") or {}).get(name)))
    del _ROOM_UNDO[:-5]


def _room_put(name, room):
    def _m(data):
        rooms = dict(data.get("rooms") or {})
        if room is None:
            rooms.pop(name, None)
        else:
            rooms[name] = room
        data["rooms"] = rooms
    mutate_settings(_m)


def room_undo(engine):
    """Put back what the last Reset or Load replaced. False when there is nothing to undo."""
    if not _ROOM_UNDO:
        return False
    kind, a, b = _ROOM_UNDO.pop()
    if kind == "room":
        _room_put(a, b)         # a saved room goes back to how it was (or away, if it was new)
    else:
        room_apply(engine, a, b)
    return True


def room_reset(engine, parts):
    _room_remember(engine, parts)
    room_apply(engine, {p: _empty_part(engine, p) for p in _room_parts(parts)}, parts)


def room_list():
    """{name: [parts it holds]} for the page's list."""
    rooms = (load_settings().get("rooms") or {})
    return {n: [p for p in ROOM_PARTS if isinstance(r, dict) and p in r]
            for n, r in rooms.items() if isinstance(r, dict)}


def room_save(engine, name, parts):
    """Store the ticked parts under `name`, replacing a room of that name. Returns the name."""
    name = room_name_ok(name)
    if name is None or not _room_parts(parts):
        return None
    snap = room_snapshot(engine, parts)
    _room_remember_room(name)
    _room_put(name, snap)
    return name


def room_load(engine, name, parts):
    r = (load_settings().get("rooms") or {}).get(name)
    if not isinstance(r, dict):
        return False
    _room_remember(engine, parts)
    room_apply(engine, r, parts)
    return True


def room_delete(name):
    found = []
    if name in (load_settings().get("rooms") or {}):
        _room_remember_room(name)

    def _drop(data):
        rooms = dict(data.get("rooms") or {})
        if name in rooms:
            found.append(1)
            rooms.pop(name)
            data["rooms"] = rooms
    mutate_settings(_drop)
    return bool(found)
