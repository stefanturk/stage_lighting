#!/usr/bin/env python3
"""Picking the sound card (2026-12-02, group 3 step 4): parts/21d_sound_cards.py and its hooks in the capture.

the owner's rulings:
- Only a card plugged in now can be picked. The pick is the PREFERRED card: when several are plugged in it wins, and if it
  is plugged in late the lights switch to it by themselves. Until then they use what they find (the Ui24, as today).
- Each card keeps its own labels (the shared audio map): switching back to the Ui24 brings its groups, names, stream and
  kick/snare back.

No hardware needed: a fake card list, a fake engine, a temporary map and an in-memory settings.json.

    python3 hil/test_sound_cards.py
"""
import json
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import audio_map as am                                             # noqa: E402
import ui24_audio as u                                             # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


# What a Pi with the mixer, a Scarlett, a playback-only USB box and its own outputs shows in /proc/asound.
CARDS = """ 0 [Headphones     ]: bcm2835_headpho - bcm2835 Headphones
                      bcm2835 Headphones
 1 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0
                      vc4-hdmi-0
 3 [Ui24           ]: USB-Audio - Ui24
                      Ui24 at usb-xhci-hcd.0-1.2, high speed
 4 [USB            ]: USB-Audio - Scarlett 2i2 USB
                      Focusrite Scarlett 2i2 USB at usb-xhci-hcd.0-1.3, high speed
 5 [Speaker        ]: USB-Audio - USB Speaker
                      Generic USB Speaker at usb-xhci-hcd.0-1.4, full speed
"""
STREAMS = {
    3: "Ui24 at usb\n\nPlayback:\n  Interface 1\n    Altset 1\n    Channels: 32\n\nCapture:\n  Interface 2\n"
       "    Altset 1\n    Format: S32_LE\n    Channels: 32\n",
    4: "Scarlett\n\nPlayback:\n  Interface 1\n    Channels: 2\n\nCapture:\n  Status: Stop\n  Interface 2\n    Altset 1\n"
       "    Channels: 2\n",
    5: "Speaker\n\nPlayback:\n  Interface 1\n    Channels: 2\n",
}
UI24 = {"name": "Ui24", "channels": 32}
SCARLETT = {"name": "Scarlett 2i2 USB", "channels": 2}


class _Tempo(object):
    def __init__(self):
        self.cards, self.beat, self.tap = [], [], []

    def set_card(self, device, beat, tap):
        self.cards.append((device, list(beat), list(tap))); return True

    def set_beat_channels(self, c):
        self.beat.append(list(c)); return True

    def set_tap_channels(self, c):
        self.tap.append(list(c)); return True


class _Engine(object):
    def __init__(self):
        self._beat_channels = [9, 10]
        self.audio_tempo = _Tempo()


SETTINGS = {}


def _fake_settings(ui24):
    SETTINGS.clear(); SETTINGS["ui24"] = dict(ui24)
    sl.load_settings = lambda: json.loads(json.dumps(SETTINGS))

    def _mutate(fn):
        d = json.loads(json.dumps(SETTINGS)); fn(d); SETTINGS.clear(); SETTINGS.update(d)
    sl.mutate_settings = _mutate


def fresh_map(**kw):
    sl.AUDIO_MAP_PATH = os.path.join(tempfile.mkdtemp(), "steezy", "audio_map.json")
    m = am.defaults(); m["names"]["11"] = "Lead"
    m["roles"] = {"stream": [7, 8], "beat": [9, 10]}       # a saved map whose owner picked his own mixes (not the factory 1+2)
    m.update(kw)
    am.save(m, sl.AUDIO_MAP_PATH)
    return sl.AUDIO_MAP_PATH


def plugged(*cards):
    sl.SOUND_CARDS_LISTER = lambda: [dict(c) for c in cards]


def listing():
    print("listing the cards plugged in now")
    got = sl.parse_asound_cards(CARDS, lambda i: STREAMS.get(i))
    check("the Pi: USB cards that can record, with their channel counts", got == [UI24, SCARLETT], "%s" % got)
    check("nothing to read: an empty list", sl.parse_asound_cards("", lambda i: None) == [])
    mac = json.dumps([{"name": "MacBook Pro Microphone", "max_input_channels": 1},
                      {"name": "MacBook Pro Speakers", "max_input_channels": 0},
                      {"name": "Ui24", "max_input_channels": 32}])
    got = sl.parse_mac_cards(mac)
    check("the Mac: every input device, with its channels", got == [{"name": "MacBook Pro Microphone", "channels": 1}, UI24],
          "%s" % got)
    check("the Mac: garbage from the helper is no list", sl.parse_mac_cards("Traceback ...") is None)


def choosing():
    print("which card the lights use")
    ch = sl.choose_card
    check("nothing picked: the desk", ch([SCARLETT, UI24], "", "") == UI24)
    check("the picked card wins when it is plugged in", ch([UI24, SCARLETT], "Scarlett 2i2 USB", "") == SCARLETT)
    check("the picked card away: the desk", ch([UI24], "Scarlett 2i2 USB", "Scarlett 2i2 USB") == UI24)
    check("neither: no change", ch([{"name": "Other", "channels": 2}], "Scarlett 2i2 USB", "") is None)
    check("ALSA's numbers do not matter", ch([{"name": "Scarlett 2i2 USB: Audio (hw:2,0)", "channels": 2}], "Scarlett 2i2 USB", "")
          is not None)


def switching():
    print("switching cards keeps each card's own labels")
    p = fresh_map()
    _fake_settings({"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    e = _Engine()
    check("switch to the Scarlett", sl.audio_card_switch(e, SCARLETT))
    m = am.load(p)[0]
    check("the map now holds the Scarlett's labels", (m["in_use"], m["roles"], m["channels"]) ==
          ("Scarlett 2i2 USB", {"stream": [1, 2], "beat": [1, 2]}, 2), "%s" % m["roles"])
    check("settings.json opens the Scarlett with its channels", {k: SETTINGS["ui24"].get(k) for k in
          ("device", "beat_channels", "video_tap_channels")} == {"device": "Scarlett 2i2 USB", "beat_channels": [1, 2],
                                                                 "video_tap_channels": [1, 2]}, "%s" % SETTINGS["ui24"])
    check("the capture gets ONE command (one rebuild, one gap)", e.audio_tempo.cards == [("Scarlett 2i2 USB", [1, 2], [1, 2])]
          and not e.audio_tempo.beat and not e.audio_tempo.tap, "%s" % e.audio_tempo.cards)
    check("the engine's kick/snare follow", e._beat_channels == [1, 2])
    check("back to the desk", sl.audio_card_switch(e, UI24))
    m = am.load(p)[0]
    check("its own labels come back", (m["names"].get("11"), m["roles"]) == ("Lead", {"stream": [7, 8], "beat": [9, 10]}),
          "%s" % m["roles"])
    check("...and the capture opens it with them", e.audio_tempo.cards[-1] == ("Ui24", [9, 10], [7, 8]),
          "%s" % e.audio_tempo.cards[-1:])
    n = len(e.audio_tempo.cards)
    check("the same card again does nothing", not sl.audio_card_switch(e, UI24) and len(e.audio_tempo.cards) == n)


def watching():
    print("the watch: a late plug-in switches over, once")
    p = fresh_map(device="Scarlett 2i2 USB")
    _fake_settings({"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    e = _Engine()
    plugged(UI24)
    check("picked card not plugged in: the mixer stays", not sl.audio_card_tick(e) and not e.audio_tempo.cards)
    plugged(UI24, SCARLETT)
    check("plugged in late: the lights switch to it", sl.audio_card_tick(e) and am.load(p)[0]["in_use"] == "Scarlett 2i2 USB")
    check("the next look does nothing (no loop)", not sl.audio_card_tick(e) and len(e.audio_tempo.cards) == 1)
    plugged(UI24)
    check("pulled out: back to the mixer, with its labels", sl.audio_card_tick(e) and am.load(p)[0]["roles"]["beat"] == [9, 10])
    plugged()
    check("nothing plugged in: no change", not sl.audio_card_tick(e))
    sl.SOUND_CARDS_LISTER = lambda: None
    check("cards that cannot be listed: no change", not sl.audio_card_tick(e))
    fresh_map(device="Scarlett 2i2 USB")
    _fake_settings({"enabled": False, "beat_channels": [9, 10]})   # off only when said so (2026-12-06: no key = on)
    plugged(UI24, SCARLETT)
    check("the mixer input switched off in the lights: hands off", not sl.audio_card_tick(e))
    with open(sl.AUDIO_MAP_PATH, "w") as f:
        f.write("{broken")
    _fake_settings({"enabled": True})
    check("a broken map: hands off, and it is left alone", not sl.audio_card_tick(e) and open(sl.AUDIO_MAP_PATH).read() == "{broken")


def at_start():
    print("at start the preferred card is opened first time")
    fresh_map(device="Scarlett 2i2 USB")
    plugged(UI24, SCARLETT)
    got, changed = sl.audio_map_at_start({"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    check("the capture starts on the Scarlett with its labels", changed and (got.get("device"), got["beat_channels"],
          got["video_tap_channels"]) == ("Scarlett 2i2 USB", [1, 2], [1, 2]), "%s" % got)
    fresh_map()
    plugged(UI24, SCARLETT)
    got, changed = sl.audio_map_at_start({"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    check("nothing picked: exactly as before", not changed and "device" not in got, "%s" % got)
    fresh_map(device="Scarlett 2i2 USB")
    got, changed = sl.audio_map_at_start({"enabled": False, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    check("desk input off in the lights: no card switch", "device" not in got, "%s" % got)


def posting():
    print("picking a card through POST /audio_map")
    p = fresh_map()
    _fake_settings({"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    e = _Engine()
    plugged(UI24)
    m = am.load(p)[0]; m["device"] = "Scarlett 2i2 USB"
    code, out = sl.audio_map_post(e, {"map": m, "rev": m["rev"]})
    check("a card not plugged in is refused", code == 400 and "plugged in" in " ".join(out.get("problems", [])), "%s %s" % (code, out))
    check("...and nothing changed", am.load(p)[0]["device"] == "" and not e.audio_tempo.cards)
    plugged(UI24, SCARLETT)
    m = am.load(p)[0]; m["device"] = "Scarlett 2i2 USB"; m["in_use"] = "made up"; m["cards"] = {}
    code, out = sl.audio_map_post(e, {"map": m, "rev": m["rev"]})
    got = am.load(p)[0]
    check("a plugged-in card is picked and switched to", code == 200 and (got["device"], got["in_use"]) ==
          ("Scarlett 2i2 USB", "Scarlett 2i2 USB"), "%s %s" % (code, out.get("error") or out.get("problems")))
    check("the reply is the map as it is now", out.get("map", {}).get("rev") == got["rev"])
    check("the desk's labels were stored, not lost to the made-up fields", got["cards"].get("", {}).get("names", {}).get("11") == "Lead",
          "%s" % list(got["cards"]))
    _fake_settings({"beat_channels": [9, 10]})
    m = am.load(p)[0]; m["device"] = ""
    code, out = sl.audio_map_post(e, {"map": m, "rev": m["rev"]})
    check("picking a card switches the mixer input on", code == 200 and SETTINGS["ui24"].get("enabled") is True, "%s" % SETTINGS)
    sl.SOUND_CARDS_LISTER = lambda: None
    m = am.load(p)[0]; m["device"] = "Scarlett 2i2 USB"
    code, out = sl.audio_map_post(e, {"map": m, "rev": m["rev"]})
    check("no card list at all: a new pick is refused", code == 400, "%s" % code)
    m = am.load(p)[0]; m["names"]["12"] = "Rhythm"
    code, out = sl.audio_map_post(e, {"map": m, "rev": m["rev"]})
    check("...but labels can still be edited", code == 200, "%s %s" % (code, out))


def capture():
    print("the capture child")
    w = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    w._ui24_lock = threading.RLock()
    w.ui24_cfg = {"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]}

    class _Src(object):
        closed = False

        def close(self):
            self.closed = True
    w._ui24 = src = _Src()
    w._ui24_next_try = 1e9
    w._ui24_error_since = None
    w.set_card("Scarlett 2i2 USB", [1, 2], [1, 2])
    check("set_card rebuilds the source once with the new card", src.closed and w._ui24 is None and
          (w.ui24_cfg["device"], w.ui24_cfg["beat_channels"], w.ui24_cfg["video_tap_channels"]) == ("Scarlett 2i2 USB", [1, 2], [1, 2]))
    w._ui24 = src2 = _Src()
    w.set_card("Scarlett 2i2 USB", [1, 2], [1, 2])
    check("the same card again never interrupts the show", not src2.closed)
    w.ui24_cfg = {"beat_channels": [9, 10], "video_tap_channels": [7, 8]}      # started with the mixer input off (the Mac)
    w._ui24 = None
    w.set_card("Scarlett 2i2 USB", [1, 2], [1, 2])
    check("a pick switches the mixer input on in the running child too", w.ui24_cfg.get("enabled") is True)
    old = sl._asound_cards_text
    try:
        sl._asound_cards_text = lambda: CARDS
        sl.set_desk_card("")
        check("dongles: the mixer is never one", sl._detect_usb_dongle_dsp_paths() == ["/dev/dsp4", "/dev/dsp5"],
              "%s" % sl._detect_usb_dongle_dsp_paths())
        sl.set_desk_card("Scarlett 2i2 USB")
        check("dongles: nor is the picked card", sl._detect_usb_dongle_dsp_paths() == ["/dev/dsp5"],
              "%s" % sl._detect_usb_dongle_dsp_paths())
        sl.set_desk_card("")
    finally:
        sl._asound_cards_text = old

    print("a small card opens even with mic lights on the desk's higher channels")

    class _SD(object):
        class default(object):
            device = (-1, -1)

        def query_devices(self, idx=None):
            d = [{"name": "Scarlett 2i2 USB", "max_input_channels": 2}]
            return d if idx is None else d[idx]

        def _terminate(self):
            pass

        def _initialize(self):
            pass

        def InputStream(self, **kw):
            return object()
    try:
        import numpy  # noqa: F401
    except ImportError:
        print("  skip (no numpy here)")
        return
    s = u.Ui24Source({"device": "Scarlett 2i2 USB", "beat_channels": [1, 2],
                      "mic_lights": [{"channel": 22, "lights": ["1"]}]})
    s._np = numpy
    try:
        s._open_stream(_SD(), fresh=False)
        ok, err = True, ""
    except Exception as ex:
        ok, err = False, repr(ex)
    check("opens: a mic light past its channels just hears silence", ok, err)
    s.beat_channels = [9, 10]
    try:
        s._open_stream(_SD(), fresh=False)
        ok = False
    except RuntimeError:
        ok = True
    check("kick/snare past its channels is still refused", ok)


def main():
    old = sl.SOUND_CARDS_LISTER
    try:
        listing()
        choosing()
        switching()
        watching()
        at_start()
        posting()
        capture()
    finally:
        sl.SOUND_CARDS_LISTER = old
    print("PASS" if not FAILED else "FAILED: %s" % FAILED)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
