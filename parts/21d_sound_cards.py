"""Picking the sound card (2026-12-02, group 3 step 4; the owner's rulings):
  - only a card plugged in now can be picked; the pick is the PREFERRED card (the shared audio map's "device");
  - when several are plugged in the preferred one wins; plugged in late, the lights switch to it by themselves;
    until then they use what they find, as today (the Ui24 mixer, else the aux dongles / the default input);
  - each card keeps its own labels: the map's top level is the card in use, the others wait in "cards".

The parent decides which card the capture opens and tells it in ONE command (card + its kick/snare + stream), so a switch
is one rebuild: one short gap in the lights' and the stream's sound, as for a kick/snare change.
Listing never opens a card: on the Pi it reads /proc/asound; on the Mac a short-lived helper process asks PortAudio
(a fresh process sees cards plugged in since the lights started; the capture's own PortAudio cannot without a restart).
"""
import subprocess as _sc_subprocess

SOUND_CARDS_LISTER = None      # tests: a callable -> [{"name", "channels"}] or None (cannot list)
SOUND_CARDS_WATCH_S = 15.0     # how often the watch looks for the preferred card (the same pace as the aux -> mixer recheck)
_SOUND_CARDS_CACHE = [0.0, None]
_SOUND_CARDS_CACHE_S = 5.0

_MAC_LISTER = ("import json, sounddevice as sd\n"
               "dflt = sd.default.device[0]\n"
               "print(json.dumps([{'name': d['name'], 'max_input_channels': d['max_input_channels'], 'default': i == dflt} "
               "for i, d in enumerate(sd.query_devices())]))\n")


def aux_entry(dongles):
    """The USB Aux input made of `dongles` mono dongles (2026-12-02: two dongles are one stereo input)."""
    return {"name": AUX_CARD, "channels": min(2, dongles), "dongles": dongles,
            "label": "USB Aux (2 dongles, stereo)" if dongles >= 2 else "USB Aux (1 dongle)"}


def parse_asound_cards(cards_text, read_stream):
    """[{"name", "channels"}] for the USB cards that can record, from /proc/asound/cards and each card's stream0.
    The Pi's own outputs (headphones, HDMI) and playback-only USB boxes are left out. The mono aux dongles are ONE entry,
    USB Aux (the capture opens them the way it always has: kick/left = the first, snare/right = the second)."""
    out, dongles, at = [], 0, None
    for line in (cards_text or "").splitlines():
        s = line.strip()
        if not s or not s[0].isdigit() or "USB-Audio" not in s or " - " not in s:
            continue
        try:
            idx = int(s.split(None, 1)[0])
        except ValueError:
            continue
        name = s.split(" - ", 1)[1].strip()
        chans = capture_channels_of(read_stream(idx))
        if chans == 1 and "ui24" not in name.lower():
            dongles += 1
            at = len(out) if at is None else at
        elif chans > 0:
            out.append({"name": name, "channels": chans})
    if dongles:
        out.insert(at, aux_entry(dongles))
    return out


# Inputs that are other apps' virtual devices, not sound coming into the Mac: Zoom's and Teams' meeting audio, loopback
# drivers, streaming tools (2026-12-06: "ZoomAudioDevice" showed up as a card and would have been a fallback input).
_VIRTUAL_INPUTS = ("zoomaudiodevice", "microsoft teams", "blackhole", "soundflower", "loopback audio", "instagram",
                   "obs virtual", "krisp", "descript", "camtasia")


def is_virtual_input(name):
    n = (name or "").lower()
    return any(v in n for v in _VIRTUAL_INPUTS)


def parse_mac_cards(text, kinds=None):
    """The Mac helper's JSON -> [{"name", "channels"[, "default"][, "kind"]}] for every input device, or None when it is not
    that. `kinds` is name -> how it is connected ("usb", "builtin", "bluetooth", "virtual", ...; see _mac_kinds). Virtual
    inputs (another app's device, by kind or by name) are left out."""
    kinds = kinds or {}
    try:
        out = []
        for d in json.loads(text):
            name = str(d["name"])
            if int(d.get("max_input_channels", 0)) <= 0 or kinds.get(name) == "virtual" or is_virtual_input(name):
                continue
            c = {"name": name, "channels": int(d["max_input_channels"])}
            if d.get("default"):
                c["default"] = True
            if kinds.get(name):
                c["kind"] = kinds[name]
            out.append(c)
        return out
    except Exception:
        return None


def parse_mac_kinds(text):
    """system_profiler SPAudioDataType -json -> {device name: "usb" | "builtin" | "bluetooth" | "virtual" | ...}."""
    try:
        items = json.loads(text)["SPAudioDataType"][0]["_items"]
        return {str(x["_name"]): str(x.get("coreaudio_device_transport", "")).replace("coreaudio_device_type_", "")
                for x in items if x.get("_name")}
    except Exception:
        return {}


def _mac_kinds():
    try:
        r = _sc_subprocess.run(["system_profiler", "SPAudioDataType", "-json"], capture_output=True, text=True, timeout=4.0)
        return parse_mac_kinds(r.stdout) if r.returncode == 0 else {}
    except Exception:
        return {}


TAP_BAD_FOR_S = 300.0     # after the helper reported "waiting" or "silent", the automatic pick leaves it alone this long


def computer_output_entry(status=None, now=None):
    """The "Computer output" card, or None when this computer cannot offer it (not a Mac on 14.2+, or no helper in the app).
    "ok" is False while the helper last said it is waiting for the macOS permission or heard nothing at all: the automatic
    pick then skips it (it falls back to the mic) and the card's label says where to allow it. A bad report ages out after
    TAP_BAD_FOR_S, so the next look tries again (a permission given in the meantime is found that way)."""
    if ui24_audio.tap_helper_path() is None:
        return None
    st = status if status is not None else ui24_audio.read_tap_status()
    now = time.time() if now is None else now
    bad = bool(st) and st.get("state") in ("waiting", "silent", "unavailable") and now - st.get("t", 0) < TAP_BAD_FOR_S
    label = "Computer output (what this Mac plays)"
    if bad:
        label = ("Computer output: allow it in System Settings > Privacy & Security > Screen & System Audio Recording "
                 "(using the microphone until then)")
    return {"name": ui24_audio.COMPUTER_CARD, "channels": 2, "kind": "computer", "label": label, "ok": not bad}


def computer_output_added(cards):
    """`cards` with the Computer output card added when this computer offers it (a Mac only). None stays None."""
    if cards is None or sys.platform != "darwin":
        return cards
    entry = computer_output_entry()
    return list(cards) + [entry] if entry and not any(c.get("kind") == "computer" for c in cards) else cards


def _list_sound_cards_now():
    text = _asound_cards_text()
    if text is not None:
        return parse_asound_cards(text, _read_stream0)
    try:
        r = _sc_subprocess.run([sys.executable, "-c", _MAC_LISTER], capture_output=True, text=True, timeout=4.0)
    except Exception:
        return None
    got = parse_mac_cards(r.stdout, _mac_kinds()) if r.returncode == 0 else None
    return computer_output_added(got)


def list_sound_cards(fresh=False):
    """The cards plugged in now, [{"name", "channels"}], or None when they cannot be listed here. Cached for a few seconds."""
    if SOUND_CARDS_LISTER is not None:
        return SOUND_CARDS_LISTER()
    now = time.monotonic()
    if not fresh and _SOUND_CARDS_CACHE[1] is not None and now - _SOUND_CARDS_CACHE[0] < _SOUND_CARDS_CACHE_S:
        return [dict(c) for c in _SOUND_CARDS_CACHE[1]]
    got = _list_sound_cards_now()
    _SOUND_CARDS_CACHE[0], _SOUND_CARDS_CACHE[1] = now, got
    return [dict(c) for c in got] if got is not None else None


def _cards_ok():
    """audio_map.py is new enough for sound cards (a two-run pideploy ships the parts before it)."""
    return audio_map is not None and hasattr(audio_map, "switch_card")


def choose_card(listed, preferred, in_use, platform=None):
    """The card the lights should use: the preferred one if plugged in, else the mixer if plugged in, else on a Mac the next
    best (the owner 2026-12-06: Mixer > other USB > Computer output > Mic): another USB interface, then the built-in mic. A
    Bluetooth headset's mic is never picked by itself (it would drop the headphones into call quality). Else None."""
    listed = listed or []
    if preferred:
        for c in listed:
            if audio_map.same_card(preferred, c["name"]):
                return c
    for c in listed:
        if audio_map.same_card("", c["name"]):
            return c
    if (platform or sys.platform) == "darwin":
        usb = [c for c in listed if c.get("kind") == "usb"]
        if usb:
            return usb[0]
        # Then the Mac's own sound, unless the helper says it has no permission yet (then the mic, below).
        comp = [c for c in listed if c.get("kind") == "computer" and c.get("ok", True)]
        if comp:
            return comp[0]
        builtin = [c for c in listed if c.get("kind") == "builtin"] or \
                  [c for c in listed if not c.get("kind") and c.get("default")]
        return builtin[0] if builtin else None
    return None


def _card_ui24(ui24, m):
    """ui24 settings with the map's card in use (when it is not the plain mixer) and its kick/snare and stream."""
    new, changed = _ui24_with_roles(ui24, m)
    if m.get("in_use") and new.get("device") != m["in_use"]:
        new["device"] = m["in_use"]
        changed = True
    return new, changed


def audio_card_switch(engine, card):
    """Make `card` ({"name", "channels"}) the card in use: the map swaps labels, settings.json and the capture follow in one
    command. False when it already is, or the map cannot be written."""
    if not _cards_ok():
        return False
    with _audio_map_lock:
        path = _am_path()
        for _ in range(3):
            cur, problems = audio_map.load(path)
            if problems:
                _am_note("sound card not switched, the audio map is broken: %s" % "; ".join(problems))
                return False
            same = audio_map.same_card(cur["in_use"], card["name"])
            if same and cur["channels"] == card.get("channels", 0):
                return False
            m = audio_map.switch_card(cur, card["name"], card.get("channels", 0))
            try:
                m = audio_map.save(m, path, base_rev=cur["rev"])
                if same:
                    return False          # the same card, only its channel count learnt: nothing to reopen
                break
            except audio_map.Conflict:
                continue
            except (ValueError, OSError) as e:
                _am_note("sound card not switched: %s" % e)
                return False
        else:
            return False
    before = dict(load_settings().get("ui24") or {})
    after, _ = _card_ui24(before, m)
    after["device"] = m["in_use"] or audio_map.card_name(card["name"])

    def _put(data):
        u = dict(data.get("ui24") or {})
        for k in ("device", "beat_channels", "video_tap_channels"):
            u[k] = after[k] if k in after else u.get(k)
        data["ui24"] = {k: v for k, v in u.items() if v is not None}
    mutate_settings(_put)
    engine._beat_channels = list(audio_map.beat_channels(m))
    print("[audio_map] sound card -> %s (%d channels)" % (after["device"], card.get("channels", 0)))
    engine.audio_tempo.set_card(after["device"], audio_map.beat_channels(m), audio_map.stream_channels(m))
    return True


def audio_card_tick(engine):
    """One look for the right card (the watch, and right after a pick). True if the lights switched."""
    if not _cards_ok():
        return False
    try:
        if not ui24_audio.desk_on(load_settings().get("ui24")):
            return False                              # the mixer input is off in the lights: not ours to switch
        m, problems = audio_map.load(_am_path())
        if problems:
            return False
        card = choose_card(list_sound_cards(), m["device"], m["in_use"])
        if card is None:
            return False
        if audio_map.same_card(card["name"], m["in_use"]) and (not card.get("channels") or card["channels"] == m["channels"]):
            return False
        return audio_card_switch(engine, card)
    except Exception as e:
        _am_note("sound card watch: %s" % e)
        return False


def audio_card_watch_start(engine):
    def _loop():
        while True:
            time.sleep(SOUND_CARDS_WATCH_S)
            audio_card_tick(engine)
    threading.Thread(target=_loop, name="sound-cards", daemon=True).start()


def audio_devices_get():
    """GET /audio_devices: the cards plugged in now, which is preferred and which in use."""
    if not _cards_ok():
        return {"available": False, "note": "this install's audio_map.py is too old for picking a sound card"}
    m, problems = audio_map.load(_am_path())
    listed = list_sound_cards()
    known = getattr(audio_map, "known_interface", lambda n: True)
    cards = [dict(c, preferred=audio_map.same_card(m["device"], c["name"]),
                  in_use=audio_map.same_card(m["in_use"], c["name"]),
                  guessed=c.get("channels", 0) > 2 and not known(c["name"])) for c in (listed or [])]
    return {"available": True, "listed": listed is not None, "cards": cards, "preferred": m["device"], "in_use": m["in_use"],
            "enabled": ui24_audio.desk_on(load_settings().get("ui24")), "problems": problems}
