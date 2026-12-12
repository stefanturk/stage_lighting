#!/usr/bin/env python3
"""The mic-light band filters sleep when mic lights are off and no meter is open (2026-12-11: ~10 points of a Pi core).

    python3 hil/test_mic_filters_sleep.py
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui24_audio as u                                             # noqa: E402
from _src import stage_source                                       # noqa: E402

FAILED = []


def check(name, ok, detail=""):
    print(("  ok   " if ok else "  FAIL ") + name + ("  " + str(detail) if detail else ""))
    if not ok:
        FAILED.append(name)


class C(object):
    closed = False

    def _push(self, b):
        pass


def make(filt):
    cfg = {"beat_channels": [9, 10], "beat_mode": "split",
           "mic_lights": [{"channel": 21, "threshold": 100.0, "filter": filt}]}
    s = u.Ui24Source(cfg)
    s._np = np
    s._n_channels = 32
    s._taps = u._lowpass_taps(np)
    s._vox_taps = u._bandpass_taps(np, u.VOX_BAND_HZ[0], u.VOX_BAND_HZ[1], u.MIC_TAPS_16K, u.OUTPUT_RATE)
    s._toms_taps = u._bandpass_taps(np, u.TOMS_BAND_HZ[0], u.TOMS_BAND_HZ[1], u.MIC_TAPS_4K, u.MIC_RATE2)
    s._vox_low_taps = u._lowpass_taps(np, u.MIC_TAPS_4K, u.VOX_LOW_HZ, u.MIC_RATE2)
    s._aa2_taps = u._lowpass_taps(np, 33, u.MIC_ANTIALIAS2_HZ, u.OUTPUT_RATE)
    s._tail = {}
    s.kick, s.snare = C(), C()
    return s


def loud_block():
    t = np.arange(384) / 48000.0
    d = np.zeros((384, 32), dtype="float32")
    d[:, 20] = (0.6 * np.sin(2 * np.pi * 800 * t)).astype("float32")     # channel 21: a loud 800 Hz tone, inside the vox band
    return d


def run(src, n=40):
    d = loud_block()
    for _ in range(n):
        src._process(np, d)
    return float(src.mic_raw[0])


print("filters on (default, and when needed): the loud tone is seen")
s = make("vox")
check("default (no mic_needed set) runs the filters", run(s) > 100.0)
s = make("vox")
s.mic_needed = lambda: True
check("mic_needed True runs the filters", run(s) > 100.0)

print("filters asleep: switch off and no meter open")
s = make("vox")
s.mic_needed = lambda: False
check("the vox slot reads silence", run(s) == 0.0)
s = make("toms")
s.mic_needed = lambda: False
check("the toms slot reads silence", run(s) == 0.0)
s = make("none")
s.mic_needed = lambda: False
check("a 'none' slot is cheap and keeps working", run(s) > 100.0)

print("wiring")
src = stage_source()
check("the capture child hands the source a mic_needed built from the shared flags",
      "src.mic_needed = lambda: bool(shared.mic_master) or time.time() < shared.mic_meter_until" in src)
check("POST /mic_meter pings the detector", 'self.path == "/mic_meter"' in src and "note_mic_meter()" in src)
check("/state publishes whether the filters are awake", '"mic_filters_active": bool(engine.audio_tempo.mic_filters_active)' in src and
      "def mic_filters_active(self)" in src)
check("the switch tells the detector (startup and POST)", src.count("set_mic_master(engine.mic_light_enabled)") == 2)
ui = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")).read()
check("the audio panel pings while open and stops on close", "_micMeterTimer = setInterval(_micMeterPing, 4000)" in ui and
      "clearInterval(_micMeterTimer)" in ui)

print("FAIL" if FAILED else "PASS")
sys.exit(1 if FAILED else 0)
