"""The desk's channel labels, shared by video_streamer and stage_lighting (the owner, 2026-12-02).

ONE file, ~/.config/steezy/audio_map.json, that either app may read. This module only READS it (step 1): nothing writes it yet,
and no part of either app acts on it yet. Byte-for-byte the same file lives in both repos (vsapp/audio_map.py and
stage_lighting/audio_map.py; a test in each checks the other), so both apps read the map the same way. Standard library only.

    {"version": 1, "rev": 0, "device": "",
     "groups": {"mixes": [1..10], "inputs": [11..32], "drums": [20, 25, ...]},   drums are some of the inputs
     "names":  {"11": "Guit1", ...},                                              channel -> name; no entry = no name
     "roles":  {"stream": [7, 8], "beat": [9, 10]}}                                what viewers hear; what the lights follow

Rules: a channel is a mix or an input, never both; drums are inputs; the stream comes from the mixes; the beat from the mixes or
the inputs; a role is one or two channels. A missing part takes today's value quietly. A broken part takes today's value and
says what was wrong, so a bad edit can never stop a show. `rev` counts saves (for the later editing step: a save that was
based on an older rev is refused). `device` is the sound card the channels belong to; "" means the desk, found as today."""
import copy
import json
import os

VERSION = 1
DEFAULT_PATH = os.path.join(os.path.expanduser("~"), ".config", "steezy", "audio_map.json")
MAX_CHANNEL = 64
NAME_MAX = 40
DEVICE_MAX = 120
GROUPS = ("mixes", "inputs", "drums")
ROLES = ("stream", "beat")

# the owner's channel list (2026-11-25; also video_streamer's settings "channel_names"): USB 11-32 are the desk's inputs 1-22.
_INPUT_NAMES = ["Guit1", "Guit2", "Guit3", "Guit4", "Bass", "Trump", "Sax", "Keys", "Keys", "Tom F", "Vox F",
                "Vox L", "Vox R", "Vox B", "Kick", "Snare", "OH L", "OH R", "Tom L", "Tom R", "Ipod L", "Ipod R"]
_DEFAULTS = {
    "version": VERSION,
    "rev": 0,
    "device": "",
    "groups": {"mixes": list(range(1, 11)),                   # the desk's mixes on USB 1-10
               "inputs": list(range(11, 33)),                 # its inputs on USB 11-32 (video_streamer records these)
               "drums": [20, 25, 26, 27, 28, 29, 30]},       # Tom F, Kick, Snare, OH L, OH R, Tom L, Tom R
    "names": {str(c): n for c, n in zip(range(11, 33), _INPUT_NAMES)},
    "roles": {"stream": [7, 8],                               # the show mix: streamed, and put in the USB camera's file
              "beat": [9, 10]},                               # the owner 2026-12-02: the lights follow 9+10 on his Pi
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
    return ({"version": VERSION, "rev": rev, "device": device.strip(), "groups": groups,
             "names": _names(obj.get("names"), problems), "roles": roles}, problems)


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
