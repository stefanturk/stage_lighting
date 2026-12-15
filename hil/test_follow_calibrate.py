#!/usr/bin/env python3
"""Calibrate follow (2026-12-14): find where a swivel's beam lands in a camera picture, one pan step at a time, and fit a
steady pan -> x line.

Synthetic cameras only (a picture drawn from what the simulated swivel is REALLY doing: its pan after the engine has slewed
it there, and whether its white LED is on). No video app, no rig. The pieces: the bright-spot finder, the monotone fit, and
the whole run -- including the plain failures (a beam that is never seen, a camera that never makes a new picture, a video
app that is down, Stop) and the promise to put the old scene back whatever happens.

    python3 hil/test_follow_calibrate.py
"""
import io
import json
import os
import random
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._legacy_dmx import pin as _pin_legacy                 # noqa: E402
_pin_legacy(sl)

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


W, H = 320, 180


def picture(blob_x=None, amp=150.0, seed=1, blobs=()):
    """A noisy dark room as JPEG bytes, with a bright blob at blob_x (0..1 across) when given."""
    rng = np.random.RandomState(seed)
    img = 18.0 + rng.randn(H, W) * 3.0
    yy, xx = np.mgrid[0:H, 0:W]
    for bx, a in ([(blob_x, amp)] if blob_x is not None else []) + list(blobs):
        img += a * np.exp(-(((xx - bx * W) ** 2) / (2 * 5.0 ** 2) + ((yy - 90) ** 2) / (2 * 7.0 ** 2)))
    out = io.BytesIO()
    Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).save(out, "JPEG", quality=90)
    return out.getvalue()


gray = lambda data: sl.follow_decode_gray(data)               # noqa: E731

print("The bright-spot finder")
base = gray(picture(None, seed=1))
for bx in (0.1, 0.35, 0.5, 0.8, 0.95):
    x = sl.follow_find_spot(base, gray(picture(bx, seed=2)))
    check("a blob at %.2f is found there" % bx, x is not None and abs(x - bx) < 0.015, x)
check("no blob: nothing found (noise is not a beam)", sl.follow_find_spot(base, gray(picture(None, seed=3))) is None)
check("a faint smudge is not a beam", sl.follow_find_spot(base, gray(picture(0.5, amp=20.0, seed=4))) is None)
x = sl.follow_find_spot(base, gray(picture(None, seed=5, blobs=[(0.3, 90.0), (0.7, 200.0)])))
check("two bright things: the brighter one", x is not None and abs(x - 0.7) < 0.02, x)
check("a blob already in the baseline is ignored (a lamp that is always on)",
      sl.follow_find_spot(gray(picture(0.2, seed=6)), gray(picture(0.2, seed=7))) is None)

print("The monotone fit")
pts = [(-60 + 15 * i, 0.15 + 0.7 * i / 8 + (0.004 if i % 2 else -0.004)) for i in range(9)]
curve, rms = sl.follow_fit_curve(pts)
xs = [c[0] for c in curve]
ps = [c[1] for c in curve]
check("a slightly noisy line gives an x-ascending, pan-rising curve",
      xs == sorted(xs) and ps == sorted(ps) and len(curve) >= 2 and rms < 0.02, (round(rms, 4), len(curve)))
curve, _ = sl.follow_fit_curve([(p, 1.0 - x) for p, x in pts])
check("a swivel that sweeps the picture the other way round: x still ascends, pan falls",
      [c[0] for c in curve] == sorted(c[0] for c in curve) and [c[1] for c in curve] == sorted((c[1] for c in curve), reverse=True))
try:
    sl.follow_fit_curve([(-60, 0.2), (-30, 0.8), (0, 0.1), (30, 0.9), (60, 0.15), (90, 0.85)])
    check("a spot that jumps about is refused", False)
except ValueError as e:
    check("a spot that jumps about is refused, in plain words", "jumped around" in str(e), str(e))
check("a pooled flat run still gives strictly rising x",
      all(b[0] > a[0] for a, b in zip(*(lambda c: (c, c[1:]))(sl.follow_fit_curve([(0, 0.2), (10, 0.5), (20, 0.5), (30, 0.8)])[0]))))

print("The whole run on the simulated rig")
HM = sl.HeadMotion
sl.save_settings_keys = lambda **kw: None
sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
HM._loop = lambda self: None
ENG = sl.SceneEngine(sl.VirtualDriver(6), None, sl.TapTempo())
sl._engine_ref[0] = ENG
ENG.sim_devices("2x1,2xhead", "drop")
DMX = sl.dmx_output()
A, B = DMX.head_starts[:2]
DT = 0.025


class Rig(object):
    """A hand clock, the engine ticking through every wait, and a camera drawing what the swivel really does."""
    def __init__(self, x_of_pan=lambda p: 0.5 + p / 150.0, visible=lambda p: True, fresh_after=2, outage=False):
        random.seed(3)
        DMX.head_override.clear()
        DMX.head_blank.clear()
        DMX.lasers_on = True
        self.hm = HM(ENG)
        ENG.heads = self.hm
        self.hm.spots = {"stage": {str(A): [0.0, 50.0], str(B): [0.0, 50.0]}}
        ENG.set_scene("mirror", instant=True, reason="test")
        self.t = 5000.0
        self.x_of_pan, self.visible, self.fresh_after, self.outage = x_of_pan, visible, fresh_after, outage
        self.cap, self.polls, self.seq = 0, 0, 0
        self.log = []                      # (commanded lit, pan the head really was at) per picture taken
        self.wanted = []
        self.cal = sl.FollowCalibrator(ENG, fetch=self.fetch, sleep=self.sleep)
        self.cal.PHOTO_WAIT_S = 5.0
        self.cal.POLL_S = 0.2
        self._img = self._shoot()

    def sleep(self, secs):
        for _ in range(max(1, int(secs / DT))):
            self.t += DT
            self.hm._tick(DMX, self.t, DT)
        self.hm.follow.posts += 0

    def _shoot(self):
        self.seq += 1
        ov = DMX.head_override.get(A)
        lit = ov is not None and ov[0] > 128
        pan = (self.hm.pos.get(A) or (0.0, 0.0))[0]
        self.log.append((lit, pan))
        x = self.x_of_pan(pan)
        return picture(x if (lit and self.visible(pan) and 0.0 < x < 1.0) else None, seed=100 + self.seq)

    def fetch(self, url, etag, timeout=4.0):
        self.wanted.append(url)
        if self.outage:
            return 0, b"", None
        if url.endswith("/state"):
            return 200, json.dumps({"angles": [{"id": "cam1", "name": "Front",
                                                "people": [{"id": "p1", "instrument": "Sax"},
                                                           {"id": "p2", "instrument": "Drums"}]},
                                               {"id": "cam2", "name": "Side", "people": []}]}).encode(), None
        if not url.endswith("/api/tile/cam1.jpg"):
            return 404, b"", None
        tag = '"%d"' % self.cap
        if etag is None:
            return 200, self._img, tag
        self.polls += 1
        if self.fresh_after is not None and self.polls >= self.fresh_after:
            self.polls = 0
            self.cap += 1
            self._img = self._shoot()
            return 200, self._img, '"%d"' % self.cap
        return 304, b"", etag


def scene_name():
    return getattr(ENG, "current", None)


r = Rig()
before = scene_name()
r.cal.run(A, "cam1")
st = r.cal.status()
check("the run succeeds", st["status"] == "done", st["message"])
pts = [p for p in st["points"] if p["x"] is not None]
check("it found the beam at every one of the 9 steps", len(st["points"]) == 9 and len(pts) == 9, len(pts))
check("...across the whole swing, low pan to high pan", st["points"][0]["pan"] < -50 and st["points"][-1]["pan"] > 50,
      [p["pan"] for p in st["points"]])
c = r.hm.follow.curve_of(A, "cam1")
check("the line is saved for this head and this camera", c is not None and len(c) >= 2 and r.hm.follow.curve_of(B, "cam1") is None, c)


def pan_at(x):
    return sl.FollowSpot._pan_for(r.hm.follow, A, x, 0.0) if False else None


fs = r.hm.follow
fs.angle = "cam1"
check("x = 0.5 maps to pan about 0 (the camera's own line: x = 0.5 + pan/150)",
      abs(fs._pan_for(A, 0.5, 0.0) - 0.0) < 3.0, round(fs._pan_for(A, 0.5, 0.0), 2))
check("x = 0.7 maps to pan about 30", abs(fs._pan_for(A, 0.7, 0.0) - 30.0) < 3.0, round(fs._pan_for(A, 0.7, 0.0), 2))
check("the dark picture came first (light OFF), every other picture had the light ON",
      r.log[0][0] is False and all(l for l, _ in r.log[2:]), [l for l, _ in r.log])
check("each picture was taken after the swivel had settled (no picture while it was still travelling)",
      all(abs(r.log[i + 1][1] - r.log[i][1]) < 40 for i in range(1, len(r.log) - 1)) and r.log[-1][1] > 50, [round(p) for _, p in r.log])
check("the pictures asked for are that camera's tile photos",
      any(u.endswith("/api/tile/cam1.jpg") and "127.0.0.1:9200" in u for u in r.wanted))
check("the video app was told someone is looking (its /state asked)", any(u.endswith("/state") for u in r.wanted))
check("the hold on the swivel is let go", fs.cal is None)
check("the scene that was playing is back", scene_name() == before, (before, scene_name()))
check("a picture of the dark room is kept for the page", len(r.cal.photo) > 100)

print("Undo")
fs.set_curve(B, "cam1", [[0.1, -5.0], [0.9, 5.0]])
prior = [list(p) for p in fs.curve_of(A, "cam1")]
r2 = Rig(x_of_pan=lambda p: 0.5 + p / 120.0)
r2.hm.follow.set_curve(A, "cam1", [[0.2, -10.0], [0.8, 10.0]])
r2.cal.run(A, "cam1")
new = r2.hm.follow.curve_of(A, "cam1")
check("a second run replaces the line", new != [[0.2, -10.0], [0.8, 10.0]], new)
check("Undo puts the line it had before back", r2.cal.undo() and r2.hm.follow.curve_of(A, "cam1") == [[0.2, -10.0], [0.8, 10.0]],
      r2.hm.follow.curve_of(A, "cam1"))
check("...and only once", r2.cal.undo() is False)
r3 = Rig()
r3.cal.run(A, "cam1")
check("Undo after a first-ever run forgets the line", r3.cal.undo() and r3.hm.follow.curve_of(A, "cam1") is None)

print("A swivel with a limit stays inside it")
r4 = Rig()
r4.hm.spots.update({"limit_l": {str(A): [20.0, 45.0]}, "limit_r": {str(A): [-30.0, 45.0]}})
r4.cal.run(A, "cam1")
ps = [p["pan"] for p in r4.cal.status()["points"]]
check("every step is inside the limits", min(ps) >= -30.0 - 1e-6 and max(ps) <= 20.0 + 1e-6, (min(ps), max(ps)))

print("The plain failures (and the stage is put back every time)")
r5 = Rig(visible=lambda p: False)
b5 = scene_name()
r5.cal.run(A, "cam1")
s5 = r5.cal.status()
check("a beam that is never seen fails, in plain words", s5["status"] == "failed" and "could not see this swivel's beam" in s5["message"]
      and "0 of 9" in s5["message"], s5["message"])
check("...nothing saved, the hold let go, the scene back",
      r5.hm.follow.curve_of(A, "cam1") is None and r5.hm.follow.cal is None and scene_name() == b5)
r6 = Rig(visible=lambda p: -20 <= p <= 20)
r6.cal.run(A, "cam1")
s6 = r6.cal.status()
check("a beam seen at only a few angles still fails (not enough to trust)",
      s6["status"] == "failed" and r6.hm.follow.curve_of(A, "cam1") is None, (s6["message"], [p["x"] for p in s6["points"]]))
r7 = Rig(visible=lambda p: -40 <= p <= 40)
r7.cal.run(A, "cam1")
s7 = r7.cal.status()
c7 = r7.hm.follow.curve_of(A, "cam1")
check("a beam that leaves the picture at the ends is fine: the line covers what was seen",
      s7["status"] == "done" and c7 and c7[0][0] > 0.2 and c7[-1][0] < 0.8, (s7["message"], c7))
r8 = Rig(fresh_after=None)
r8.cal.PHOTO_WAIT_S = 0.05
r8.cal.sleep = lambda s: time.sleep(0.01)
b8 = scene_name()
r8.cal.run(A, "cam1")
s8 = r8.cal.status()
check("a camera that never makes a new picture fails (no stale picture is ever used)",
      s8["status"] == "failed" and "not made a new picture" in s8["message"], s8["message"])
check("...scene back, hold let go", r8.hm.follow.cal is None and scene_name() == b8)
r9 = Rig(outage=True)
r9.cal.run(A, "cam1")
s9 = r9.cal.status()
check("a video app that is down fails in plain words, naming where it looked",
      s9["status"] == "failed" and "video app" in s9["message"] and "127.0.0.1:9200" in s9["message"], s9["message"])
r10 = Rig()
orig_sleep = r10.cal.sleep
n = [0]


def stop_soon(secs):
    n[0] += 1
    if n[0] == 8:
        r10.cal.cancel()
    orig_sleep(secs)


r10.cal.sleep = stop_soon
b10 = scene_name()
r10.cal.run(A, "cam1")
s10 = r10.cal.status()
check("Stop ends the run, saves nothing, puts everything back",
      s10["status"] == "failed" and s10["message"] == "Stopped." and r10.hm.follow.curve_of(A, "cam1") is None
      and r10.hm.follow.cal is None and scene_name() == b10, s10["message"])
ok, msg = r10.cal.start(A, "")
check("no camera chosen: it says so instead of guessing", ok is False and "camera" in msg, msg)
ok, msg = r10.cal.start(9999, "cam1")
check("a swivel that is not set up is refused", ok is False and "not set up" in msg, msg)

print("The calibration hold moves ONLY that swivel and kills its laser")
r11 = Rig()
r11.hm.follow.cal = {"head": A, "pan": 33.0, "tilt": 50.0, "lit": 1.0, "until": time.monotonic() + 60}
r11.sleep(3.0)
check("the held swivel is at the pan", abs(r11.hm.pos[A][0] - 33.0) < 1.0, r11.hm.pos.get(A))
check("the other swivel is playing its scene", r11.hm.pos[B] != (33.0, 50.0) and B not in r11.hm._ov_now)
check("the held swivel's laser is off", r11.hm._laser_lv.get(A, 0.0) == 0.0)
r11.hm.follow.cal["until"] = time.monotonic() - 1
r11.sleep(0.5)
check("a hold that lapsed (the run died) lets go by itself", A not in r11.hm._ov_now)

print("What a swivel can be told to follow")
fs = r.hm.follow
fs.set_head(B, "tuba")
info = sl.follow_instruments(fs, fetch=r.fetch)
check("the video app's tagged people, per camera", info["reachable"] and info["angles"] == [
    {"id": "cam1", "name": "Front", "instruments": ["Drums", "Sax"]}], info)
check("an instrument already chosen is still offered", info["chosen"] == ["tuba"], info["chosen"])
r.outage = True
info = sl.follow_instruments(fs, fetch=r.fetch)
check("video app down: nothing offered, but it says so and the chosen ones remain",
      info["reachable"] is False and info["angles"] == [] and info["chosen"] == ["tuba"], info)

print()
print("FAILED: %s" % FAILED if FAILED else "All good.")
sys.exit(1 if FAILED else 0)
