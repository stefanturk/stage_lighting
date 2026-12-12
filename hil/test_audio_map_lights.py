#!/usr/bin/env python3
"""The lights and the shared audio map (2026-12-02, step 2): parts/21c_audio_map.py.

- First start with no map: the map is made from what the lights use now, and nothing about the lights changes.
- A map edited elsewhere (the video app, another iPad): its stream and kick/snare channels win at the next start, and at once
  when saved through POST /audio_map.
- The lights' own kick/snare picker and Rooms keep the map in step, so the two never drift.
- A broken map is ignored: the lights keep their own settings. Nothing here may stop the lights.

No hardware needed. Uses a temporary map and an in-memory settings.json; the real files are never touched.

    python3 hil/test_audio_map_lights.py
"""
import json
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import audio_map as am                                             # noqa: E402

# audio_map_at_start asks the machine's real sound cards and switches the map to one (2026-12-02); on a Mac with a
# 1-channel input that made channel 7 "past the card". These cases are about the map, not the host: no cards.
sl.list_sound_cards = lambda: []

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def fresh_map_path():
    sl.AUDIO_MAP_PATH = os.path.join(tempfile.mkdtemp(), "steezy", "audio_map.json")
    return sl.AUDIO_MAP_PATH


class _Tempo(object):
    def __init__(self):
        self.beat, self.tap = [], []

    def set_beat_channels(self, c):
        self.beat.append(list(c)); return True

    def set_tap_channels(self, c):
        self.tap.append(list(c)); return True


class _Engine(object):
    def __init__(self, beat):
        self._beat_channels = list(beat)
        self.audio_tempo = _Tempo()


SETTINGS = {}


def _fake_settings():
    sl.load_settings = lambda: json.loads(json.dumps(SETTINGS))

    def _mutate(fn):
        d = json.loads(json.dumps(SETTINGS)); fn(d); SETTINGS.clear(); SETTINGS.update(d)
    sl.mutate_settings = _mutate


class _Src(object):
    closed = False

    def close(self):
        self.closed = True


def _worker(tap=(7, 8)):
    w = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    w._ui24_lock = threading.RLock()
    w.ui24_cfg = {"enabled": True, "beat_channels": [9, 10], "video_tap_channels": list(tap)}
    w._ui24 = _Src()
    w._ui24_next_try = 1e9
    w._ui24_error_since = 12.0
    return w


def main():
    _fake_settings()

    print("first start, no map yet")
    p = fresh_map_path()
    ui24 = {"beat_channels": [9, 10], "video_tap_channels": [7, 8], "enabled": True}
    got, changed = sl.audio_map_at_start(ui24)
    check("the lights change nothing", got == ui24 and not changed)
    m, problems = am.load(p)
    check("the map is made from the lights' channels", os.path.exists(p) and m["roles"] == {"stream": [7, 8], "beat": [9, 10]}
          and not problems, "%s" % m["roles"])
    p = fresh_map_path()
    lister, sl.SOUND_CARDS_LISTER = sl.SOUND_CARDS_LISTER, (lambda: [])     # nothing plugged in: no card switch
    try:
        got, changed = sl.audio_map_at_start({})
    finally:
        sl.SOUND_CARDS_LISTER = lister
    # 2026-12-06: a blank install starts on the map's defaults (the main mix, USB 1+2), not the lights' old code defaults
    # 25-26 (Kick and Snare), and the lights get them on that same first start.
    check("settings with no channels: the map's defaults go in the map", am.load(p)[0]["roles"] == {"stream": [1, 2], "beat": [1, 2]},
          "%s" % am.load(p)[0]["roles"])
    check("...and reach the lights on the first start", changed and got.get("beat_channels") == [1, 2], "%s" % got)

    print("first start, the lights' channels break the map's rules")
    p = fresh_map_path()
    got, changed = sl.audio_map_at_start({"video_tap_channels": [25, 26]})
    check("the lights change nothing", got == {"video_tap_channels": [25, 26]} and not changed)
    check("no map is written", not os.path.exists(p))
    check("...and the reason is kept for /audio_map", "stream" in sl.audio_map_note())

    print("a map edited elsewhere wins at start")
    p = fresh_map_path()
    d = am.defaults(); d["roles"]["beat"] = [25, 26]; d["roles"]["stream"] = [1, 2]
    am.save(d, p, base_rev=0)
    got, changed = sl.audio_map_at_start({"beat_channels": [9, 10], "enabled": True})
    check("kick/snare and stream come from the map", changed and got["beat_channels"] == [25, 26]
          and got["video_tap_channels"] == [1, 2] and got["enabled"] is True, "%s" % got)

    print("a broken map is ignored")
    p = fresh_map_path()
    os.makedirs(os.path.dirname(p))
    with open(p, "w") as f:
        f.write("{broken")
    got, changed = sl.audio_map_at_start({"beat_channels": [9, 10]})
    check("the lights keep their own channels", got == {"beat_channels": [9, 10]} and not changed)
    check("the broken file is left for someone to look at", open(p).read() == "{broken")

    print("the lights' own kick/snare picker keeps the map in step")
    p = fresh_map_path()
    sl.audio_map_at_start({"beat_channels": [9, 10]})
    check("a new pick is written", sl.audio_map_follow_lights({"beat_channels": [25, 26]})
          and am.load(p)[0]["roles"]["beat"] == [25, 26])
    rev = am.load(p)[0]["rev"]
    check("the same pick again writes nothing", not sl.audio_map_follow_lights({"beat_channels": [25, 26]})
          and am.load(p)[0]["rev"] == rev)
    d = am.load(p)[0]; d["names"]["7"] = "Stream L"; am.save(d, p)
    sl.audio_map_follow_lights({"beat_channels": [9, 10]})
    check("names someone else set are kept", am.load(p)[0]["names"]["7"] == "Stream L")
    check("a pick outside the map's groups is not written",
          not sl.audio_map_follow_lights({"beat_channels": [40]}) and am.load(p)[0]["roles"]["beat"] == [9, 10])

    print("a map saved through the lights applies at once")
    p = fresh_map_path()
    SETTINGS.clear(); SETTINGS.update({"ui24": {"beat_channels": [9, 10], "video_tap_channels": [7, 8], "enabled": True}})
    e = _Engine([9, 10])
    d = am.defaults(); d["roles"]["beat"] = [25, 26]; d["roles"]["stream"] = [7, 8]   # the stream the settings already have
    code, out = sl.audio_map_post(e, {"map": d, "rev": 0})
    check("saved", code == 200 and out["map"]["rev"] == 1, "%s %s" % (code, out))
    check("kick/snare follow live", e._beat_channels == [25, 26] and e.audio_tempo.beat == [[25, 26]])
    check("settings.json keeps it for the next start", SETTINGS["ui24"]["beat_channels"] == [25, 26]
          and SETTINGS["ui24"]["enabled"] is True)
    check("an unchanged stream does not rebuild the mixer feed", e.audio_tempo.tap == [])
    d = am.load(p)[0]; d["roles"]["stream"] = [1, 2]
    code, out = sl.audio_map_post(e, {"map": d, "rev": d["rev"]})
    check("a new stream pair reaches the feed", code == 200 and e.audio_tempo.tap == [[1, 2]]
          and SETTINGS["ui24"]["video_tap_channels"] == [1, 2])

    print("refusals")
    code, out = sl.audio_map_post(e, {"map": am.defaults(), "rev": 0})
    check("a save based on an old rev is refused with the map as it is now", code == 409 and out["map"]["rev"] == 2)
    bad = am.load(p)[0]; bad["roles"]["stream"] = [25, 26]
    code, out = sl.audio_map_post(e, {"map": bad, "rev": bad["rev"]})
    check("a map that breaks a rule is refused, with the reason", code == 400 and any("stream" in x for x in out["problems"]))
    check("...and nothing changed", am.load(p)[0]["roles"]["stream"] == [1, 2] and e.audio_tempo.tap == [[1, 2]])
    code, out = sl.audio_map_post(e, {"rev": 2})
    check("no map at all is refused", code == 400)

    print("settings that name no channels (the lights' built-in 25+26 / 7+8)")
    fresh_map_path()
    SETTINGS.clear(); SETTINGS.update({"ui24": {"enabled": True}})
    e = _Engine([25, 26])
    d = am.defaults(); d["roles"]["beat"] = [9, 10]; d["roles"]["stream"] = [7, 8]   # the lights' built-in stream, unchanged
    try:
        code, out = sl.audio_map_post(e, {"map": d, "rev": 0})
    except Exception as ex:
        code, out = "raised", repr(ex)
    check("a kick/snare change saves and applies", code == 200 and e._beat_channels == [9, 10]
          and SETTINGS["ui24"].get("beat_channels") == [9, 10], "%s %s" % (code, out if code != 200 else ""))
    check("...the built-in stream is left as it is", e.audio_tempo.tap == []
          and SETTINGS["ui24"].get("video_tap_channels", [7, 8]) == [7, 8])

    print("the capture child rebuilds the mixer feed for a new stream pair")
    w = _worker()
    src = w._ui24
    w.set_tap_channels([1, 2])
    check("the source is torn down and reopens with 1+2", src.closed and w._ui24 is None
          and w.ui24_cfg["video_tap_channels"] == [1, 2] and w._ui24_next_try == 0.0)
    w = _worker()
    src = w._ui24
    w.set_tap_channels([7, 8])
    w.set_tap_channels([])
    check("the same pair, or none, never interrupts the show", not src.closed and w._ui24 is src)

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
