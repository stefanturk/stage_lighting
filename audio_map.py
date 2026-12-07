"""The desk's channel labels, shared by video_streamer and stage_lighting (the owner, 2026-12-02).

ONE file, ~/.config/steezy/audio_map.json, that either app may read. The lights write it (step 2): they make it from their own
settings the first time, keep it up to date when kick/snare change, and follow it when it is edited. Byte-for-byte the same file lives in both repos (vsapp/audio_map.py and
stage_lighting/audio_map.py; a test in each checks the other), so both apps read the map the same way. Standard library only.

    {"version": 1, "rev": 0, "device": "",
     "groups": {"mixes": [1..10], "inputs": [11..32], "drums": [20, 25, ...]},   drums are some of the inputs
     "names":  {"11": "Guit1", ...},                                              channel -> name; no entry = no name
     "roles":  {"stream": [7, 8], "beat": [9, 10]}}                                what viewers hear; what the lights follow

Rules: a channel is a mix or an input, never both; drums are inputs; the stream comes from the mixes; the beat from the mixes or
the inputs; a role is one or two channels. A missing part takes today's value quietly. A broken part takes today's value and
says what was wrong, so a bad edit can never stop a show. `rev` counts saves (for the later editing step: a save that was
based on an older rev is refused).

Sound cards (step 4, the owner 2026-12-02: each card keeps its own labels; only a card plugged in can be picked):
    "device":   the PREFERRED card, picked by the user; "" = the mixer (a Ui24), found as today
    "in_use":   the card the lights really have open, whose labels are the groups/names/roles above ("" = the mixer)
    "channels": how many inputs that card has (0 = not known); a save naming a channel past it is refused
    "cards":    {name: {groups, names, roles, channels}}: the labels of every other card seen, kept for when it comes back
Readers that only want the channels in use (the video app) read the top level, as before."""
import copy
import json
import os
import re
import tempfile

try:
    import fcntl
except ImportError:            # not on Windows: saves there are not locked between apps
    fcntl = None

VERSION = 1
DEFAULT_PATH = os.path.join(os.path.expanduser("~"), ".config", "steezy", "audio_map.json")
MAX_CHANNEL = 64
NAME_MAX = 40
DEVICE_MAX = 120
MAX_CARDS = 32               # stored cards kept (step 4): plenty for every interface ever plugged in
GROUPS = ("mixes", "inputs", "drums")
ROLES = ("stream", "beat")

# The lights' own code defaults (stage_lighting ui24_audio.py): what they use when settings.json names no channels.
LIGHTS_BEAT = [25, 26]
LIGHTS_STREAM = [7, 8]

# A Ui24's factory USB layout (Ui24R user manual, 9.0.2 "Selecting input channels on your DAW"): USB 1-2 are the Master L/R
# fader, 3-10 are AUX 1-8, 11-32 are channels 1-22 (inputs 1-20, then the stereo line in). A mixer the app has never seen
# starts here: the lights and the stream follow the main mix (1+2) until someone picks other channels on the Channels screen,
# which is saved. A saved map (its names and chosen channels) is never changed by these defaults.
_FACTORY_NAMES = dict([("1", "Main L"), ("2", "Main R")] + [(str(c), "Aux %d" % (c - 2)) for c in range(3, 11)]
                      + [(str(c), "Ch %d" % (c - 10)) for c in range(11, 33)])
_DEFAULTS = {
    "version": VERSION,
    "rev": 0,
    "device": "",
    "in_use": "",
    "channels": 0,
    "groups": {"mixes": list(range(1, 11)),                   # Main L/R and AUX 1-8 on USB 1-10
               "inputs": list(range(11, 33)),                 # the mixer's channels on USB 11-32 (video_streamer records these)
               "drums": []},
    "names": dict(_FACTORY_NAMES),
    "roles": {"stream": [1, 2],                               # the main mix: streamed, and put in the USB camera's file
              "beat": [1, 2]},                                # the lights follow the main mix too
    "cards": {},
}


def defaults():
    """Today's map, a fresh copy every time."""
    return copy.deepcopy(_DEFAULTS)


def _channel(x):
    return isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= MAX_CHANNEL


def _channels(v):
    """A list of distinct valid channels, or None."""
    if not isinstance(v, list) or not all(_channel(c) for c in v) or len(set(v)) != len(v):
        return None
    return list(v)


def _groups(raw, problems):
    if raw is None:
        return defaults()["groups"]
    if not isinstance(raw, dict):
        problems.append("groups: not a list of groups; using the usual groups")
        return defaults()["groups"]
    base = defaults()["groups"]
    out = {}
    for g in GROUPS:
        chans = _channels(raw.get(g, base[g]))
        if chans is None:
            problems.append("groups: %s has a channel that is not a number from 1 to %d, or one twice; using the usual groups"
                            % (g, MAX_CHANNEL))
            return defaults()["groups"]
        out[g] = sorted(chans)
    if set(out["mixes"]) & set(out["inputs"]):
        problems.append("groups: a channel is both a mix and an input; using the usual groups")
        return defaults()["groups"]
    if not set(out["drums"]) <= set(out["inputs"]):
        problems.append("groups: drums must be inputs; using the usual groups")
        return defaults()["groups"]
    return out


def _role(name, raw, allowed, problems):
    """The role's channels when they are one or two of `allowed`; else today's value if that fits, else none."""
    def fits(v):
        chans = _channels(v)
        return chans if chans is not None and 1 <= len(chans) <= 2 and set(chans) <= allowed else None
    if raw is not None:
        got = fits(raw)
        if got is not None:
            return got
    usual = fits(defaults()["roles"][name])
    where = "the mixes" if name == "stream" else "the mixes or the inputs"
    if raw is not None:
        problems.append("roles: %s must be one or two channels from %s; %s" % (name, where, "using %s" % usual if usual else "none set"))
    elif usual is None:
        problems.append("roles: %s is not set and the usual channels are no longer in %s; none set" % (name, where))
    return usual or []


def _names(raw, problems):
    if raw is None:
        return defaults()["names"]
    if not isinstance(raw, dict):
        problems.append("names: not a list of names; using the usual names")
        return defaults()["names"]
    out = {}
    for k, v in raw.items():
        try:
            c = int(k)
        except (TypeError, ValueError):
            c = 0
        if not _channel(c) or str(c) != str(k).strip():
            problems.append("names: %r is not a channel from 1 to %d" % (k, MAX_CHANNEL))
            continue
        if not isinstance(v, str):
            problems.append("names: channel %d's name is not text" % c)
            continue
        v = " ".join(v.split())[:NAME_MAX].strip()
        if v:
            out[str(c)] = v
    return out


def validate(obj):
    """(the map to use, [what was wrong, in words]). Never raises; anything unusable becomes today's value."""
    problems = []
    if not isinstance(obj, dict):
        return defaults(), ["the audio map is not a map; using the usual one"]
    rev = obj.get("rev", 0)
    if not (isinstance(rev, int) and not isinstance(rev, bool) and rev >= 0):
        problems.append("rev: not a count; using 0")
        rev = 0
    device = obj.get("device", "")
    if not isinstance(device, str) or len(device) > DEVICE_MAX:
        problems.append("device: not a sound card's name; using the desk")
        device = ""
    groups = _groups(obj.get("groups"), problems)
    roles_raw = obj.get("roles")
    if roles_raw is not None and not isinstance(roles_raw, dict):
        problems.append("roles: not a list of roles; using the usual roles")
        roles_raw = None
    roles_raw = roles_raw or {}
    roles = {"stream": _role("stream", roles_raw.get("stream"), set(groups["mixes"]), problems),
             "beat": _role("beat", roles_raw.get("beat"), set(groups["mixes"]) | set(groups["inputs"]), problems)}
    in_use = obj.get("in_use", "")
    if not isinstance(in_use, str) or len(in_use) > DEVICE_MAX:
        problems.append("in_use: not a sound card's name; using the desk")
        in_use = ""
    channels = obj.get("channels", 0)
    if not _count(channels):
        problems.append("channels: not a count from 0 to %d; using 0 (not known)" % MAX_CHANNEL)
        channels = 0
    return ({"version": VERSION, "rev": rev, "device": device.strip(), "in_use": in_use.strip(), "channels": channels,
             "groups": groups, "names": _names(obj.get("names"), problems), "roles": roles,
             "cards": _cards(obj.get("cards"), problems)}, problems)


def _count(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_CHANNEL


def _labels(raw, problems):
    """One card's labels {groups, names, roles, channels}, checked by the same rules as the card in use."""
    groups = _groups(raw.get("groups"), problems)
    roles_raw = raw.get("roles") if isinstance(raw.get("roles"), dict) else {}
    if raw.get("roles") is not None and not isinstance(raw.get("roles"), dict):
        problems.append("roles: not a list of roles")
    roles = {"stream": _role("stream", roles_raw.get("stream"), set(groups["mixes"]), problems),
             "beat": _role("beat", roles_raw.get("beat"), set(groups["mixes"]) | set(groups["inputs"]), problems)}
    channels = raw.get("channels", 0)
    if not _count(channels):
        problems.append("channels: not a count")
        channels = 0
    return {"groups": groups, "names": _names(raw.get("names"), problems), "roles": roles, "channels": channels}


def _cards(raw, problems):
    """The labels of the cards not in use. A broken entry is dropped (and said); it never touches the card in use."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        problems.append("cards: not a list of sound cards; none kept")
        return {}
    out = {}
    for name, labels in raw.items():
        if len(out) >= MAX_CARDS:
            problems.append("cards: more than %d; the rest dropped" % MAX_CARDS)
            break
        mine = []
        got = _labels(labels, mine) if isinstance(labels, dict) and isinstance(name, str) and len(name) <= DEVICE_MAX else None
        if got is None or mine:
            problems.append("cards: %r dropped (%s)" % (name, "; ".join(mine) or "not a card's labels"))
            continue
        out[name] = got
    return out


def load(path=None):
    """(the map, [what was wrong]) from the shared file. No file = today's map and nothing wrong. Never writes, never raises."""
    path = path or DEFAULT_PATH
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
    except FileNotFoundError:
        return defaults(), []
    except (OSError, ValueError) as e:
        return defaults(), ["%s could not be read (%s); using the usual map" % (path, type(e).__name__)]
    return validate(obj)


def group_of(m, ch):
    """"mixes", "inputs" or None."""
    for g in ("mixes", "inputs"):
        if ch in m["groups"][g]:
            return g
    return None


def is_drum(m, ch):
    return ch in m["groups"]["drums"]


def name_of(m, ch):
    return m["names"].get(str(ch)) or "Ch %d" % ch


def stream_channels(m):
    return list(m["roles"]["stream"])


def beat_channels(m):
    return list(m["roles"]["beat"])


def same_roles(a, b):
    return a["roles"] == b["roles"]


def from_lights(ui24, base=None):
    """(map, problems): `base` (default today's map) with the roles the lights use now (their settings.json "ui24" block: beat_channels,
    video_tap_channels, else their code defaults). Problems say which of the lights' channels break the rules."""
    m = copy.deepcopy(base) if base is not None else defaults()
    ui24 = ui24 if isinstance(ui24, dict) else {}
    m.setdefault("roles", {})
    m["roles"]["beat"] = ui24.get("beat_channels", LIGHTS_BEAT)
    m["roles"]["stream"] = ui24.get("video_tap_channels", LIGHTS_STREAM)
    return validate(m)


def card_name(raw):
    """A card's name without ALSA's numbers, which change from boot to boot: "Ui24: USB Audio (hw:3,0)" ->
    "Ui24"."""
    s = re.sub(r"\s*\(hw:[^)]*\)\s*$", "", " ".join(str(raw or "").split()))
    return s.split(":", 1)[0].strip() if ":" in s else s


def _card_key(raw):
    return card_name(raw).lower()


def same_card(a, b):
    """True when two names are the same card (case, ALSA's numbers, and the short name ignored). "" is the mixer (a Ui24)."""
    ka, kb = _card_key(a), _card_key(b)
    if not ka or not kb:
        return "ui24" in (ka or kb) if (ka or kb) else True
    return ka == kb or ka in kb or kb in ka


# Interfaces whose USB layout is known (2026-12-02). "main": the main mix comes last (the Zoom LiveTraks) or at 17/18 (the
# Behringer XR18 / X18 and Midas MR18); "plain": an interface with inputs only (1+2 are taken as the mix, as for any other).
# Anything else is guessed the same way as "plain", and the Inputs screen says it was guessed. The Behringer X32's USB card has
# no fixed main-mix slot, so it is left out (guessed).
_KNOWN = (("ui24", "ui24"), ("xr18", "17-18"), ("mr18", "17-18"), ("x18", "17-18"), ("livetrak", "last"), ("zoom l-", "last"),
          ("scarlett", "plain"), ("focusrite", "plain"), ("clarett", "plain"), ("motu", "plain"), ("presonus", "plain"),
          ("audient", "plain"), ("apollo", "plain"), ("babyface", "plain"), ("fireface", "plain"), ("ssl", "plain"),
          ("usb aux", "plain"))


def _known(name):
    k = _card_key(name)
    for pat, kind in _KNOWN:
        if k and pat in k:
            return kind
    return None


def known_interface(name):
    """True when the interface's layout is known (the table above), so its first labels were not a guess."""
    return _known(name) is not None


def fresh_labels(channels, name=""):
    """Labels for a card seen for the first time. A Ui24 gets its factory layout (main mix on 1+2); a known mixer its main mix where that mixer puts
    it; otherwise 1-2 channels are mixes, and with more, 1+2 are the mix and the rest inputs. Stream and beat start on the
    mix."""
    n = channels if _count(channels) and channels > 0 else 2
    kind = _known(name)
    if kind == "ui24" and (not channels or channels >= 32):
        d = defaults()
        return {"groups": d["groups"], "names": d["names"], "roles": d["roles"], "channels": channels if _count(channels) else 0}
    if kind == "17-18" and n >= 18:
        mixes = [17, 18]
    elif kind == "last" and n >= 4:
        mixes = [n - 1, n]
    else:
        mixes = list(range(1, min(n, 2) + 1))
    return {"groups": {"mixes": mixes, "inputs": [c for c in range(1, n + 1) if c not in mixes], "drums": []}, "names": {},
            "roles": {"stream": list(mixes), "beat": list(mixes)}, "channels": channels if _count(channels) else 0}


def _highest(labels):
    chans = [c for g in GROUPS for c in labels["groups"][g]] + [c for r in ROLES for c in labels["roles"][r]]
    chans += [int(k) for k in labels["names"]]
    return max(chans) if chans else 0


def switch_card(m, name, channels):
    """The map with `name` as the card in use: the labels in use now are stored under their card, and the new card's own
    labels (or fresh ones) come to the top. The same card again only updates the channel count."""
    m = copy.deepcopy(m)
    count = channels if _count(channels) else 0
    if same_card(m.get("in_use", ""), name):
        m["channels"] = count
        return m
    cards = m.setdefault("cards", {})
    cards[m.get("in_use", "")] = {"groups": m["groups"], "names": m["names"], "roles": m["roles"], "channels": m.get("channels", 0)}
    key = next((k for k in cards if k != m.get("in_use", "") and same_card(k, name)), None)
    labels = cards.pop(key) if key is not None else None
    if labels is None or (count and _highest(labels) > count):
        labels = fresh_labels(count, name)
    m.update(groups=labels["groups"], names=labels["names"], roles=labels["roles"], channels=count, in_use=card_name(name))
    return m


class Conflict(Exception):
    """The file was saved by someone else since the rev this save was based on. `current` is the map as it is now."""
    def __init__(self, current):
        Exception.__init__(self, "the audio map changed (now rev %d)" % current["rev"])
        self.current = current


def save(m, path=None, base_rev=None):
    """Write `m` as the next rev and return what was written. Refused with ValueError (the problems, in words) when `m` breaks a
    rule, and with Conflict when `base_rev` is given and the file is no longer at that rev. Atomic: a reader sees the old file or
    the new one, never half. A lock file beside it keeps two apps' saves from crossing."""
    path = path or DEFAULT_PATH
    m, problems = validate(m)
    if not problems and m["channels"] and _highest(m) > m["channels"]:
        problems = ["the card in use has only %d channels; channel %d is past them" % (m["channels"], _highest(m))]
    if problems:
        raise ValueError("; ".join(problems))
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    with open(path + ".lock", "a") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        current, _ = load(path)
        if base_rev is not None and current["rev"] != base_rev:
            raise Conflict(current)
        m["rev"] = current["rev"] + 1
        fd, tmp = tempfile.mkstemp(prefix=".audio_map.", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(m, f, indent=1, sort_keys=True)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return m
