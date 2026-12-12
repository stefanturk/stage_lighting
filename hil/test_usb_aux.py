#!/usr/bin/env python3
"""The two USB Aux dongles as ONE stereo input (2026-12-02, test feedback block 1a). the owner's rulings:
- two identical mono dongles are one input, "USB Aux": the first is the left side (and the kick), the second the right
  (and the snare). One dongle alone is the same input in mono.
- the input he picks wins; with nothing picked the mixer wins; a pick that is unplugged falls back to what's left.
- a "Swap left/right" swaps the stream sides and kick/snare together (for the dongles: which dongle is which).
- the stream to video_streamer is stereo: left = one dongle, right = the other, paired through a small buffer because the
  two dongles are separate USB devices (their blocks arrive in ~0.5 s bursts, not at the same moments).

No hardware needed.

    python3 hil/test_usb_aux.py
"""
import json
import os
import random
import struct
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import audio_map as am                                             # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


# the owner's Pi, 2026-12-02: the mixer and two C-Media mono dongles (same name), plus the Pi's own outputs.
CARDS = """ 0 [Headphones     ]: bcm2835_headpho - bcm2835 Headphones
                      bcm2835 Headphones
 3 [Ui24           ]: USB-Audio - Ui24
                      Ui24 at usb-0000:01:00.0-1.4, high speed
 4 [Device         ]: USB-Audio - USB Audio Device
                      C-Media Electronics Inc. USB Audio Device at usb-0000:01:00.0-1.2.3.1, full spe
 5 [Device_1       ]: USB-Audio - USB Audio Device
                      C-Media Electronics Inc. USB Audio Device at usb-0000:01:00.0-1.2.3.2, full spe
"""
MONO = "C-Media\n\nCapture:\n  Status: Stop\n  Interface 2\n    Altset 1\n    Format: S16_LE\n    Channels: 1\n"
STREAMS = {3: "Ui24\n\nCapture:\n  Interface 2\n    Channels: 32\n", 4: MONO, 5: MONO}
UI24 = {"name": "Ui24", "channels": 32}
AUX = {"name": "USB Aux", "channels": 2, "dongles": 2, "label": "USB Aux (2 dongles, stereo)"}


def listing():
    print("the dongles are listed as one input")
    got = sl.parse_asound_cards(CARDS, lambda i: STREAMS.get(i))
    check("two dongles: one stereo 'USB Aux' entry", got == [UI24, AUX], "%s" % got)
    one = "\n".join(CARDS.splitlines()[:6])
    got = sl.parse_asound_cards(one, lambda i: STREAMS.get(i))
    check("one dongle: the same input, in mono", got == [UI24, {"name": "USB Aux", "channels": 1, "dongles": 1,
                                                                 "label": "USB Aux (1 dongle)"}], "%s" % got)
    scar = CARDS + " 6 [USB            ]: USB-Audio - Scarlett 2i2 USB\n                      Focusrite\n"
    streams = dict(STREAMS)
    streams[6] = "S\n\nCapture:\n    Channels: 2\n"
    got = sl.parse_asound_cards(scar, lambda i: streams.get(i))
    check("a real 2-channel card stays its own entry", got == [UI24, AUX, {"name": "Scarlett 2i2 USB", "channels": 2}],
          "%s" % got)


def choosing():
    print("which input the lights use")
    ch = sl.choose_card
    check("nothing picked: the mixer", ch([UI24, AUX], "", "") == UI24)
    check("USB Aux picked: it wins over the mixer", ch([UI24, AUX], "USB Aux", "") == AUX)
    check("USB Aux picked but unplugged: the mixer", ch([UI24], "USB Aux", "USB Aux") == UI24)
    check("a 2-channel interface that calls itself 'USB Audio Device' is not USB Aux",
          not sl.is_aux_card("USB Audio Device") and sl.is_aux_card(" usb  aux "))


SETTINGS = {}


def _fake_settings(ui24, aux=None):
    SETTINGS.clear(); SETTINGS["ui24"] = dict(ui24)
    if aux is not None:
        SETTINGS["aux"] = dict(aux)
    sl.load_settings = lambda: json.loads(json.dumps(SETTINGS))

    def _mutate(fn):
        d = json.loads(json.dumps(SETTINGS)); fn(d); SETTINGS.clear(); SETTINGS.update(d)
    sl.mutate_settings = _mutate


class _Tempo(object):
    def __init__(self):
        self.cards = []

    def set_card(self, device, beat, tap):
        self.cards.append((device, list(beat), list(tap))); return True

    def set_beat_channels(self, c):
        return True

    def set_tap_channels(self, c):
        return True


class _Engine(object):
    def __init__(self):
        self._beat_channels = [9, 10]
        self.audio_tempo = _Tempo()


def switching():
    print("switching to USB Aux and back")
    sl.AUDIO_MAP_PATH = os.path.join(tempfile.mkdtemp(), "steezy", "audio_map.json")
    d0 = am.defaults()
    d0["roles"] = {"stream": [7, 8], "beat": [9, 10]}      # the mixer's own labels (the shipped defaults are neutral, 1/2, now)
    am.save(d0, sl.AUDIO_MAP_PATH)
    _fake_settings({"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    e = _Engine()
    check("switch to USB Aux", sl.audio_card_switch(e, AUX))
    m = am.load(sl.AUDIO_MAP_PATH)[0]
    check("its labels: kick = left dongle, snare = right, stream L+R", (m["in_use"], m["roles"], m["channels"]) ==
          ("USB Aux", {"stream": [1, 2], "beat": [1, 2]}, 2), "%s %s" % (m["in_use"], m["roles"]))
    check("the capture is told in one command", e.audio_tempo.cards == [("USB Aux", [1, 2], [1, 2])], "%s" % e.audio_tempo.cards)
    check("back to the mixer with its own labels", sl.audio_card_switch(e, UI24) and
          e.audio_tempo.cards[-1] == ("Ui24", [9, 10], [7, 8]), "%s" % e.audio_tempo.cards[-1:])


def swapping():
    print("Swap left/right")
    sl.AUDIO_MAP_PATH = os.path.join(tempfile.mkdtemp(), "steezy", "audio_map.json")
    am.save(am.defaults(), sl.AUDIO_MAP_PATH)
    _fake_settings({"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    e = _Engine()
    sl.audio_card_switch(e, AUX)
    plugged = [UI24, AUX]
    sl.SOUND_CARDS_LISTER = lambda: [dict(c) for c in plugged]
    m = am.load(sl.AUDIO_MAP_PATH)[0]
    m["roles"] = {"stream": [2, 1], "beat": [2, 1]}         # what the Swap button sends
    calls = []
    e.audio_tempo.set_beat_channels = lambda c: calls.append(("beat", list(c))) or True
    e.audio_tempo.set_tap_channels = lambda c: calls.append(("stream", list(c))) or True
    code, out = sl.audio_map_post(e, {"map": m, "rev": m["rev"]})
    m = am.load(sl.AUDIO_MAP_PATH)[0]
    check("swapped: the map keeps right-then-left for stream and kick/snare",
          code == 200 and m["roles"] == {"stream": [2, 1], "beat": [2, 1]}, "%s %s" % (code, out.get("problems") or m["roles"]))
    check("...and the capture is told", ("beat", [2, 1]) in calls and ("stream", [2, 1]) in calls, "%s" % calls)


def capture():
    print("the capture child on USB Aux")
    w = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    w._ui24_lock = threading.RLock()
    w.ui24_cfg = {"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]}
    w._ui24 = None
    w._ui24_next_try = 0.0
    w._ui24_error_since = None
    w._aux_gen = 0
    w.set_card("USB Aux", [1, 2], [1, 2])
    opened = []
    import ui24_audio as u
    old_open = u.open_source
    u.open_source = lambda cfg: (opened.append(cfg) or (None, "fake"))
    try:
        check("USB Aux picked: the mixer is not opened", w._ui24_source() is None and not opened, "%s" % opened)
        check("...nor does it take over from the dongles", not w._better_source_available("/dev/dsp4"))
    finally:
        u.open_source = old_open
    import ui24_audio as _u
    _u.TAP.multitrack = []
    w.ui24_cfg = {"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8], "video_tap_multitrack": [1, 2, 11, 12]}
    w.set_card("USB Aux", [1, 2], [1, 2])
    check("USB Aux with no mixer ever opened still tells the tap what to record (else Ch01/Ch02 are never made)",
          _u.TAP.multitrack == [1, 2, 11, 12], "%s" % _u.TAP.multitrack)
    _u.TAP.multitrack = []
    g = w._aux_gen
    w.set_card("USB Aux", [2, 1], [2, 1])
    check("a swap reopens the dongles (new generation)", w._aux_gen > g)
    g = w._aux_gen
    w.set_beat_channels([1, 2])
    w.set_tap_channels([1, 2])
    check("...also when it comes as kick/snare + stream changes", w._aux_gen > g)
    w.ui24_cfg = {"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]}
    g = w._aux_gen
    w.set_beat_channels([25, 26])
    check("on the mixer a kick/snare change does not touch the dongles", w._aux_gen == g)
    w.ui24_cfg = dict(w.ui24_cfg, device="USB Aux")
    old = sl._asound_cards_text, sl._read_stream0
    try:
        sl._asound_cards_text = lambda: CARDS
        sl._read_stream0 = lambda i: STREAMS.get(i)
        sl.set_desk_card("USB Aux")
        check("both dongles are found", sl._detect_usb_dongle_dsp_paths() == ["/dev/dsp4", "/dev/dsp5"],
              "%s" % sl._detect_usb_dongle_dsp_paths())
        sl.set_desk_card("USB Audio Device")
        check("an old pick of a dongle's own name no longer hides both dongles",
              sl._detect_usb_dongle_dsp_paths() == ["/dev/dsp4", "/dev/dsp5"], "%s" % sl._detect_usb_dongle_dsp_paths())
        sl.set_desk_card("")
        w.ui24_cfg = dict(w.ui24_cfg, device="USB Aux", beat_channels=[1, 2], video_tap_channels=[1, 2])
        check("kick = first dongle, snare = second", (w._aux_dongle(0), w._aux_dongle(1)) == ("/dev/dsp4", "/dev/dsp5"))
        check("left side of the stream = the first dongle", (w._aux_side("/dev/dsp4"), w._aux_side("/dev/dsp5")) == (0, 1))
        w.ui24_cfg = dict(w.ui24_cfg, beat_channels=[2, 1], video_tap_channels=[2, 1])
        check("swapped: kick = second dongle, snare = first", (w._aux_dongle(0), w._aux_dongle(1)) == ("/dev/dsp5", "/dev/dsp4"))
        check("swapped: left side = the second dongle", (w._aux_side("/dev/dsp4"), w._aux_side("/dev/dsp5")) == (1, 0))
        w.ui24_cfg = {"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]}
        check("mixer unplugged, aux not picked: first dongle is kick, as always",
              (w._aux_dongle(0), w._aux_dongle(1), w._aux_side("/dev/dsp4")) == ("/dev/dsp4", "/dev/dsp5", 0))
    finally:
        sl._asound_cards_text, sl._read_stream0 = old


# ---- the stereo pairing ------------------------------------------------------------------------------------------------
RATE = 48000
BURST_S = 0.5


class _Sink(object):
    def __init__(self):
        self.stereo, self.mono = [], []

    def send(self, pcm, rate, nch):
        (self.stereo if nch == 2 else self.mono).append(pcm)


def _ramp(start, n, speed=1.0):
    """Samples that say when they were recorded: a sample taken at frame f of the room's timeline holds f mod 30000
    (a dongle running `speed` times fast takes its samples 1/speed frames apart)."""
    return struct.pack("<%dh" % n, *[int(round(start + k / speed)) % 30000 for k in range(n)])


def _simulate(seconds, l_open=0.0, r_open=0.0, r_speed=1.0, r_until=None, jitter=0.05, seed=1):
    """Two dongles delivering 0.5 s bursts of the same room into one pairer. Returns the sink and the pairer."""
    rnd = random.Random(seed)
    t = [0.0]
    sink = _Sink()
    p = sl.AuxStereo(sink.send, clock=lambda: t[0])
    events = []
    for side, opened, speed in ((0, l_open, 1.0), (1, r_open, r_speed)):
        n = int(round(BURST_S * RATE * speed))        # samples per burst (a fast dongle hands over a few more)
        at = opened
        while at + BURST_S <= seconds and (side == 0 or r_until is None or at < r_until):
            events.append((at + BURST_S + rnd.uniform(0, jitter), side, at * RATE, n, speed))
            at += BURST_S
    p.reset(2)
    for when, side, start, n, speed in sorted(events):
        t[0] = when
        p.push(side, _ramp(start, n, speed), RATE)
    return sink, p


def _pairs(sink):
    out = []
    for pcm in sink.stereo:
        v = struct.unpack("<%dh" % (len(pcm) // 2), pcm)
        out.extend(zip(v[0::2], v[1::2]))
    return out


def _skew(pairs):
    worst = 0
    for l, r in pairs:
        d = abs(l - r)
        worst = max(worst, min(d, 30000 - d))
    return worst


def pairing():
    print("the stereo pairing of two dongles")
    sink, p = _simulate(20.0)
    pairs = _pairs(sink)
    check("both sides arrive: stereo goes out, no mono", len(pairs) > 18 * RATE and not sink.mono, "%d frames, %d mono" % (len(pairs), len(sink.mono)))
    check("left and right are the same moment (within 10 ms)", _skew(pairs[RATE * 2:]) <= RATE // 100,
          "worst %d frames" % _skew(pairs[RATE * 2:]))
    sink, p = _simulate(20.0, r_open=0.2)
    pairs = _pairs(sink)[RATE * 2:]
    check("opened 0.2 s apart: still lined up (within 10 ms)", _skew(pairs) <= RATE // 100, "worst %d frames" % _skew(pairs))
    # The dongles' endpoints are synchronous (clocked by the USB bus, "(SYNC)" in stream0), so they do not drift; 100 ppm
    # is the worst a USB audio clock is specified to; 0.1% is far past that and only has to stay smooth and bounded.
    sink, p = _simulate(600.0, r_speed=1.0001)
    pairs = _pairs(sink)
    check("one dongle 100 ppm fast for 10 min: stays lined up (within 12 ms)", not sink.mono and
          _skew(pairs[RATE * 2:]) <= RATE * 12 // 1000, "worst %d frames, %d mono" % (_skew(pairs[RATE * 2:]), len(sink.mono)))
    sink, p = _simulate(600.0, r_speed=1.001)
    pairs = _pairs(sink)
    check("one dongle 0.1% fast for 10 min: stays stereo", not sink.mono and len(pairs) > 590 * RATE, "%d mono" % len(sink.mono))
    check("...within 30 ms", _skew(pairs[RATE * 2:]) <= RATE * 3 // 100, "worst %d frames" % _skew(pairs[RATE * 2:]))
    check("...and the buffer does not grow", p.buffered_s() < 1.5, "%.2f s" % p.buffered_s())
    sink, p = _simulate(20.0, r_until=8.0)
    mono = sum(len(x) for x in sink.mono) // 2
    check("the right dongle stops: the left carries on in mono", mono > 9 * RATE, "%d mono frames" % mono)
    check("...and nothing piles up", p.buffered_s() < 1.5, "%.2f s" % p.buffered_s())
    t = [0.0]
    sink = _Sink()
    p = sl.AuxStereo(sink.send, clock=lambda: t[0])
    p.reset(1)
    p.push(0, _ramp(0, 2400), RATE)
    check("one dongle only: mono straight away", len(sink.mono) == 1 and not sink.stereo)
    p.reset(2)
    p.push(0, _ramp(0, 2400), RATE)
    t[0] = 0.1
    p.push(1, _ramp(0, 2400), 44100)
    check("two dongles at different rates: the left side in mono", not sink.stereo and len(sink.mono) >= 2, "%d/%d" % (len(sink.stereo), len(sink.mono)))


def naming():
    print("the lights say which input is really in use")
    d = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)

    class _Shared(object):
        source_kind, source_ch, channel_count = sl.AUDIO_SOURCE_DESK, 1, 32
    d.shared = _Shared()
    d._card_dev = ""
    check("the Ui24: Ui24, 32 channels", (d.card_name, d.card_channels) == ("Ui24", 32),
          "%s %s" % (d.card_name, d.card_channels))
    import queue
    d.cmd_q = queue.Queue()
    d.set_card("Scarlett 2i2 USB: Audio (hw:2,0)", [1, 2], [1, 2])
    d.shared.channel_count = 2
    check("a picked 2-channel card: its own name, not 'mixer'", (d.card_name, d.card_channels) == ("Scarlett 2i2 USB", 2),
          "%s %s" % (d.card_name, d.card_channels))
    d.shared.source_kind, d.shared.source_ch = sl.AUDIO_SOURCE_AUX, 2
    check("the dongles: USB Aux, 2 channels", (d.card_name, d.card_channels) == ("USB Aux", 2), "%s %s" % (d.card_name, d.card_channels))
    d.shared.source_kind = sl.AUDIO_SOURCE_NONE
    check("nothing: no name", (d.card_name, d.card_channels) == ("", 0))


def rooms():
    print("Rooms / Reset all on a 2-channel input")
    sl.AUDIO_MAP_PATH = os.path.join(tempfile.mkdtemp(), "steezy", "audio_map.json")
    d0 = am.defaults()
    d0["roles"] = {"stream": [7, 8], "beat": [9, 10]}      # the mixer's own labels (the shipped defaults are neutral, 1/2, now)
    am.save(d0, sl.AUDIO_MAP_PATH)
    _fake_settings({"enabled": True, "beat_channels": [9, 10], "video_tap_channels": [7, 8]})
    e = _Engine()
    sl.audio_card_switch(e, AUX)
    told = []
    e._mic_lights_cfg = []
    e.heads = None
    e.set_mic_lights = lambda slots: None
    e.audio_tempo.set_mic_slots = lambda s: None
    e.audio_tempo.set_beat_channels = lambda c: told.append(list(c)) or True
    sl.room_reset(e, ["audio"])
    check("Reset all keeps kick/snare on the dongles (25/26 do not exist there)", e._beat_channels == [1, 2] and
          SETTINGS["ui24"]["beat_channels"] == [1, 2] and told[-1:] == [[1, 2]], "%s %s %s" % (e._beat_channels, SETTINGS["ui24"], told))
    sl.room_apply(e, {"audio": {"mic_lights": [], "beat_channels": [9, 10]}}, ["audio"])
    check("a mixer room's kick/snare likewise", e._beat_channels == [1, 2], "%s" % e._beat_channels)
    check("...and the the mixer's own stay stored for when it is back",
          am.load(sl.AUDIO_MAP_PATH)[0]["cards"].get("", {}).get("roles", {}).get("beat") == [9, 10],
          "%s" % am.load(sl.AUDIO_MAP_PATH)[0]["cards"].get("", {}).get("roles"))
    sl.audio_card_switch(e, UI24)
    sl.room_apply(e, {"audio": {"mic_lights": [], "beat_channels": [25, 26]}}, ["audio"])
    check("on the mixer a room's kick/snare apply as before", e._beat_channels == [25, 26], "%s" % e._beat_channels)


def guessed():
    print("an interface the lights do not know is said to be guessed")
    sl.AUDIO_MAP_PATH = os.path.join(tempfile.mkdtemp(), "steezy", "audio_map.json")
    am.save(am.defaults(), sl.AUDIO_MAP_PATH)
    _fake_settings({"enabled": True})
    sl.SOUND_CARDS_LISTER = lambda: [dict(UI24), dict(AUX), {"name": "Mystery 16", "channels": 16}]
    got = {c["name"]: c.get("guessed") for c in sl.audio_devices_get()["cards"]}
    check("unknown 16-channel interface: guessed; the mixer and USB Aux: not",
          got == {"Ui24": False, "USB Aux": False, "Mystery 16": True}, "%s" % got)


def main():
    old = sl.SOUND_CARDS_LISTER
    try:
        rooms()
        guessed()
        naming()
        listing()
        choosing()
        switching()
        swapping()
        capture()
        pairing()
    finally:
        sl.SOUND_CARDS_LISTER = old
    print("PASS" if not FAILED else "FAILED: %s" % FAILED)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
