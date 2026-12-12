#!/usr/bin/env python3
"""Shared capture (2026-12-11): ui24.shared_device opens the dsnoop PCM, falls back to the plain device when it will not
open, and the reader gives its PCM back after a run of read errors so a replug can reopen.

    python3 hil/test_shared_capture.py
"""
import os
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np                                                  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class FakeSD(types.ModuleType):
    def __init__(self, devices, start_fails=(), read_fails=False):
        types.ModuleType.__init__(self, "sounddevice")
        self.devices = devices
        self.start_fails = set(start_fails)
        self.read_fails = read_fails
        self.streams = []
        self.default = types.SimpleNamespace(device=[0, 0])
        sdself = self

        class InputStream(object):
            def __init__(self, device, channels, **kw):
                self.device, self.channels = device, channels
                self.active = False
                self.stopped = self.closed = False
                sdself.streams.append(self)

            def start(self):
                if self.device in sdself.start_fails:
                    raise RuntimeError("cannot start")
                self.active = True

            def read(self, n):
                if sdself.read_fails:
                    raise RuntimeError("read error: No such device")
                time.sleep(0.005)
                return np.zeros((n, self.channels), dtype="float32"), False

            def stop(self):
                self.stopped = True

            def close(self):
                self.closed = True
        self.InputStream = InputStream

    def query_devices(self, idx=None):
        return self.devices if idx is None else self.devices[idx]

    def _terminate(self):
        pass

    def _initialize(self):
        pass


def dev(name, ch):
    return {"name": name, "max_input_channels": ch}


HW = dev("Ui24R: USB Audio (hw:2,0)", 32)
SHARED = dev("desk_shared", 32)
import ui24_audio as ua                                             # noqa: E402


def open_with(sd, cfg):
    sys.modules["sounddevice"] = sd
    cfg = dict({"device": "Ui24", "beat_channels": [25, 26], "mic_lights": []}, **cfg)
    src = ua.Ui24Source(cfg)
    src.open()
    return src


print("shared_device opens the shared PCM")
sd = FakeSD([dev("default", 2), HW, SHARED])
s = open_with(sd, {"shared_device": "desk_shared"})
check("it is the shared PCM that opens", sd.streams[-1].device == 2 and s.shared_active, str([x.device for x in sd.streams]))
check("started once, 32 channels", sd.streams[-1].active and sd.streams[-1].channels == 32)
s.close()

print("falls back to the plain device")
sd = FakeSD([dev("default", 2), HW])
s = open_with(sd, {"shared_device": "desk_shared"})
check("not listed: the plain mixer opens", sd.streams[-1].device == 1 and not s.shared_active)
check("the reason is kept", "not listed" in (s.shared_error or ""), s.shared_error)
s.close()
sd = FakeSD([dev("default", 2), HW, SHARED], start_fails=(2,))
s = open_with(sd, {"shared_device": "desk_shared"})
check("will not start: the plain mixer opens, started", sd.streams[-1].device == 1 and sd.streams[-1].active)
check("...and the failed shared stream was closed", any(x.device == 2 and x.closed for x in sd.streams))
s.close()

print("without the setting nothing changes")
sd = FakeSD([dev("default", 2), HW, SHARED])
s = open_with(sd, {})
check("plain mixer, started by open()", sd.streams[-1].device == 1 and sd.streams[-1].active and not s.shared_active)
s.close()

print("a run of read errors gives the PCM back")
sd = FakeSD([dev("default", 2), HW, SHARED])
s = open_with(sd, {"shared_device": "desk_shared"})
st = sd.streams[-1]
sd.read_fails = True
t0 = time.time()
while not st.closed and time.time() - t0 < 5:
    time.sleep(0.05)
check("stopped and closed within a few seconds", st.stopped and st.closed, "%.1fs" % (time.time() - t0))
check("the source reports the error (the caller rebuilds it)", s.error is not None)
check("the source is not closed itself", not s._closed)
s.close()
sd.read_fails = False
s2 = open_with(sd, {"shared_device": "desk_shared"})
check("a new source opens the PCM again at once", sd.streams[-1].active and sd.streams[-1] is not st)
s2.close()

print("FAILED: " + ", ".join(FAILED) if FAILED else "PASS")
sys.exit(1 if FAILED else 0)
