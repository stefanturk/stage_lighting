#!/usr/bin/env python3
"""ui24_audio: the capture buffer is big enough to ride out a late reader (2026-12-03: the the mixer's ALSA buffer was 48 ms, so at a
loaded Pi's load of 5 one late read overflowed it and PortAudio spent ~2.07 s restarting; video_streamer heard it as a 2 s hole in the
show sound). The stream is asked for CAPTURE_LATENCY_S of buffer.

    python3 hil/test_ui24_capture_buffer.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u                                             # noqa: E402


class FakeSd:
    def __init__(self):
        self.kw = None

    def InputStream(self, **kw):
        self.kw = kw
        return object()


def main():
    fails = []
    if not (0.2 <= getattr(u, "CAPTURE_LATENCY_S", 0) <= 0.5):
        fails.append("CAPTURE_LATENCY_S is missing or outside 0.2-0.5 s: %r" % getattr(u, "CAPTURE_LATENCY_S", None))
    import numpy as np
    src = u.Ui24Source.__new__(u.Ui24Source)
    src._np = np
    src.cfg = {}                       # _open_stream reads cfg["shared_device"] (shared capture)
    src.device, src.beat_channels = "ui24", (1, 2)
    src.mic_slots = []
    sd = FakeSd()
    real = u._find_device
    u._find_device = lambda sd_, dev, fresh=False: (3, {"name": "Ui24", "max_input_channels": 32})
    try:
        src._open_stream(sd, fresh=False)
    except Exception as e:                                         # only the stream open matters, not the rest of the setup
        fails.append("open failed before the stream was made: %r" % e)
    finally:
        u._find_device = real
    if sd.kw is None or sd.kw.get("latency") != getattr(u, "CAPTURE_LATENCY_S", object()):
        fails.append("InputStream was not given latency=CAPTURE_LATENCY_S: %r" % (sd.kw,))
    for f in fails:
        print("FAIL:", f)
    print("PASS" if not fails else "FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
