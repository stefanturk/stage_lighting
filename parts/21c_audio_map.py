"""The shared audio map (2026-12-02): ~/.config/steezy/audio_map.json, shared with video_streamer.

The lights own the mixer, so they keep the map and their own settings in step:
  - first start with no map: the map is made from the lights' settings, and nothing about the lights changes;
  - at start, a good map's stream and kick/snare channels win (it may have been edited in the video app);
  - the Mic Light kick/snare picker and Rooms write their change into the map;
  - POST /audio_map saves an edited map (refused if based on an old rev) and applies it at once.
A broken map is ignored and reported on GET /audio_map; it never stops the lights. Mic slots stay the lights' own.
audio_map.py is a byte-for-byte copy of video_streamer's vsapp/audio_map.py. An install without it runs as before.
"""
try:
    import audio_map
except ImportError:          # an older install that was never sent audio_map.py
    audio_map = None

AUDIO_MAP_PATH = None        # None: audio_map.DEFAULT_PATH. Tests point it at a temporary file.
_audio_map_lock = threading.Lock()
_AUDIO_MAP_NOTE = [""]       # the last reason the map was not used or not written, for GET /audio_map


def audio_map_note():
    return _AUDIO_MAP_NOTE[0]


def _am_note(text):
    _AUDIO_MAP_NOTE[0] = text
    if text:
        print("[audio_map] %s" % text)


def _am_path():
    return AUDIO_MAP_PATH or audio_map.DEFAULT_PATH


def _am_ints(v, default):
    try:
        return [int(c) for c in (v if v is not None else default)]
    except (TypeError, ValueError):
        return list(default)


def _ui24_with_roles(ui24, m):
    """(ui24 with the map's kick/snare and stream channels, whether anything changed). Only those two keys are touched."""
    new = dict(ui24 or {})
    changed = False
    beat, stream = audio_map.beat_channels(m), audio_map.stream_channels(m)
    if _am_ints(new.get("beat_channels"), audio_map.LIGHTS_BEAT) != beat:
        new["beat_channels"] = beat
        changed = True
    if _am_ints(new.get("video_tap_channels"), audio_map.LIGHTS_STREAM) != stream:
        new["video_tap_channels"] = stream
        changed = True
    return new, changed


def audio_map_at_start(ui24):
    """(the ui24 settings to start with, whether they differ from `ui24`). Never raises."""
    if audio_map is None:
        return ui24, False
    try:
        with _audio_map_lock:
            path = _am_path()
            if not os.path.exists(path):
                # Channels the lights' settings don't name come from the map's own defaults (beat 9+10, the mix the Pi follows),
                # not the lights' old code defaults: a blank install used to start the map on 25-26, Kick and Snare (2026-12-06).
                seed, d = dict(ui24 or {}), audio_map.defaults()["roles"]
                seed.setdefault("beat_channels", list(d["beat"]))
                seed.setdefault("video_tap_channels", list(d["stream"]))
                m, problems = audio_map.from_lights(seed)
                if problems:
                    _am_note("no audio map made: the lights' channels break its rules (%s)" % "; ".join(problems))
                    return ui24, False
                try:
                    audio_map.save(m, path, base_rev=0)   # then on below like any map: its channels and card reach the lights
                except audio_map.Conflict:
                    pass                    # made by someone else a moment ago: read theirs below
            m, problems = audio_map.load(path)
            if problems:
                _am_note("audio map ignored, the lights keep their own channels: %s" % "; ".join(problems))
                return ui24, False
            _am_note("")
            if ui24_audio.desk_on(ui24) and _cards_ok():
                # Step 4: open the preferred card first time if it is plugged in (else the mixer), with its own labels.
                card = choose_card(list_sound_cards(), m["device"], m["in_use"])
                if card is not None and not (audio_map.same_card(card["name"], m["in_use"])
                                             and card.get("channels", 0) == m["channels"]):
                    try:
                        m = audio_map.save(audio_map.switch_card(m, card["name"], card.get("channels", 0)), path,
                                           base_rev=m["rev"])
                    except (audio_map.Conflict, ValueError, OSError) as e:
                        _am_note("sound card not chosen at start: %s" % e)
            return _card_ui24(ui24, m) if _cards_ok() else _ui24_with_roles(ui24, m)
    except Exception as e:
        _am_note("audio map not used at start: %s" % e)
        return ui24, False


def audio_map_follow_lights(ui24):
    """The lights' kick/snare or stream channels changed (Mic Light picker, a Room): put them in the map. True if written."""
    if audio_map is None:
        return False
    try:
        with _audio_map_lock:
            path = _am_path()
            for _ in range(3):
                cur, problems = audio_map.load(path)
                if problems:
                    _am_note("audio map not updated, it is broken: %s" % "; ".join(problems))
                    return False
                m, problems = audio_map.from_lights(ui24, cur)
                if problems:
                    _am_note("audio map not updated: %s" % "; ".join(problems))
                    return False
                if audio_map.same_roles(m, cur) and os.path.exists(path):
                    return False
                try:
                    audio_map.save(m, path, base_rev=cur["rev"])
                    _am_note("")
                    return True
                except audio_map.Conflict:
                    continue                # someone saved in between: redo it on top of theirs
            return False
    except Exception as e:
        _am_note("audio map not updated: %s" % e)
        return False


def audio_map_apply(engine, m):
    """A saved map's stream and kick/snare into settings.json and the running capture. {"beat_live", "stream_live"}."""
    before = dict(load_settings().get("ui24") or {})
    after, changed = _card_ui24(before, m)
    out = {"beat_live": False, "stream_live": False}
    if not changed:
        return out

    keys = [k for k in ("device", "beat_channels", "video_tap_channels") if k in after and after[k] != before.get(k)]

    def _put(data):
        u = dict(data.get("ui24") or {})
        for k in keys:                      # only what changed: a key the lights leave to their built-in value stays out
            u[k] = after[k]
        data["ui24"] = u
    mutate_settings(_put)
    if "device" in keys:                    # another card: one command, one rebuild
        engine._beat_channels = list(after.get("beat_channels", engine._beat_channels))
        live = engine.audio_tempo.set_card(after["device"], audio_map.beat_channels(m), audio_map.stream_channels(m))
        return {"beat_live": live, "stream_live": live}
    if "beat_channels" in keys:
        engine._beat_channels = list(after["beat_channels"])
        out["beat_live"] = engine.audio_tempo.set_beat_channels(engine._beat_channels)
    if "video_tap_channels" in keys:
        out["stream_live"] = engine.audio_tempo.set_tap_channels(after["video_tap_channels"])
    return out


def audio_map_get():
    if audio_map is None:
        return {"available": False, "note": "this install has no audio_map.py"}
    m, problems = audio_map.load(_am_path())
    return {"available": True, "map": m, "problems": problems, "note": audio_map_note()}


def audio_map_post(engine, body):
    """(HTTP status, reply) for POST /audio_map {"map": {...}, "rev": the rev it was based on}."""
    if audio_map is None:
        return 503, {"error": "this install has no audio_map.py"}
    if not isinstance(body, dict) or not isinstance(body.get("map"), dict):
        return 400, {"problems": ["no map sent"]}
    rev = body.get("rev")
    new = dict(body["map"])
    try:
        with _audio_map_lock:
            cur, _ = audio_map.load(_am_path())
            for k in ("in_use", "channels", "cards"):      # the lights keep these: an editor only changes labels and the pick
                if k in cur:
                    new[k] = cur[k]
            picked = new.get("device", "")
            if not isinstance(picked, str):
                return 400, {"problems": ["device: not a sound card's name"]}
            repick = picked.strip() != cur["device"] if not _cards_ok() else (
                not audio_map.same_card(picked, cur["device"]) or (picked == "") != (cur["device"] == ""))
            if repick and picked:
                if not _cards_ok():
                    return 400, {"problems": ["this install's audio_map.py is too old for picking a sound card"]}
                listed = list_sound_cards()
                if listed is None:
                    return 400, {"problems": ["the sound cards cannot be listed here, so a new one cannot be picked"]}
                if not any(audio_map.same_card(picked, c["name"]) for c in listed):
                    return 400, {"problems": ["%s is not plugged in: only a card plugged in now can be picked" % picked]}
                new["device"] = audio_map.card_name(picked)
            saved = audio_map.save(new, _am_path(), base_rev=rev if isinstance(rev, int) else None)
    except audio_map.Conflict as c:
        return 409, {"map": c.current, "error": "changed by someone else since you opened it"}
    except ValueError as e:
        return 400, {"problems": str(e).split("; ")}
    except OSError as e:
        return 500, {"error": "could not save: %s" % e}
    _am_note("")
    if repick:
        def _on(data):
            data["ui24"] = dict(data.get("ui24") or {}, enabled=True)     # a pick means: listen to that card
        mutate_settings(_on)
        card = choose_card(list_sound_cards(), saved["device"], saved["in_use"])
        if card is not None and audio_card_switch(engine, card):
            return 200, {"map": audio_map.load(_am_path())[0], "applied": {"beat_live": True, "stream_live": True, "card": True}}
    return 200, {"map": saved, "applied": audio_map_apply(engine, saved)}
