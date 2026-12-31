#!/usr/bin/env python3
"""Front White holds the Stage Front row white in every scene but the Normal row (2026-12-27: the Hold row too).
The real SceneEngine playing each scene, with its DMX pars on a null output.

    python3 hil/test_front_white_hold.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl.SETTINGS_PATH.write_text("{}")
sl.HeadMotion._loop = lambda self: None
SENT = []
sl.DmxOutput._send = lambda self, frame: SENT.append(bytes(frame))
out = sl.dmx_configure({"backend": "null", "enabled": True, "count": 8, "gamma": 1.0, "fog": {"on": True}})
eng = sl.SceneEngine(sl.VirtualDriver(9), None, sl.TapTempo())
sl._engine_ref[0] = eng
eng.light_map = ["dmx:%d" % out.par_start(k) for k in range(8)] + ["dmx:%d" % out.fog_start]
eng.real = sl.GoveeDriver(eng.light_map)
eng.virtual.resize(9)
eng.row_layout = 3
eng._resolve_seg_counts()
eng.live_color = eng.staged_color = (255, 0, 0)
eng.front_white_on = True
time.sleep(1.1)                         # past FRONT_WHITE_REFRESH_S
front = sorted(eng._front_white_targets())
check("there is a front row to hold", 0 < len(front) < 8, front)


def lamps(f, i):
    st = out.par_start(i)
    return tuple(f[st - 1 + o - 1] for o in out.rgb)


def play(scene, secs=1.2):
    eng.set_scene(scene, instant=True, reason="test")
    time.sleep(0.4)
    n = len(SENT)
    seen = []
    t = time.monotonic()
    while time.monotonic() - t < secs:
        v = eng.virtual.state()
        seen.append([(v[i]["r"], v[i]["g"], v[i]["b"]) for i in front])
        time.sleep(0.02)
    return seen, SENT[n:]


white = lambda c: min(c) > 100
for sc in sl.SceneEngine.HOLD_SCENES + ["core"]:
    seen, frames = play(sc)
    check("%s: white on the map and on the wire, every frame" % sc, frames and all(white(c) for s in seen for c in s)
          and all(white(lamps(f, i)) for f in frames for i in front), len(frames))
seen, frames = play("all")
check("All takes the front row back", not any(white(c) for c in seen[-1]), seen[-1])
for rows, want in ((2, [4, 5, 6, 7]), (1, list(range(8)))):      # 2026-12-30: the row labelled "front" on small maps too
    eng.row_layout = rows
    eng._resolve_seg_counts()
    time.sleep(1.1)
    got = sorted(eng._front_white_targets())
    check("%d row(s): the front row is held" % rows, got == want, got)
    front = got
    seen, frames = play("core")
    check("%d row(s): white on the map and on the wire" % rows, frames and all(white(c) for s in seen for c in s)
          and all(white(lamps(f, i)) for f in frames for i in front), len(frames))
    others = [i for i in range(8) if i not in front]
    check("%d row(s): the other lights keep the scene" % rows, not any(min(lamps(f, i)) > 230 for f in frames[len(frames) // 2:] for i in others), others)   # Core itself gets pale (168), never full white
eng.row_layout = 3
eng._resolve_seg_counts()
time.sleep(1.1)
front = sorted(eng._front_white_targets())
eng.front_white_on = False
seen, _ = play("audience")
check("switched off: Audience has its own colour there", not any(white(c) for s in seen for c in s))
check("the fog machine is a cloud on the map", sl._light_shapes(eng).get("8") == "cloud", sl._light_shapes(eng))
eng.set_scene("off", instant=True, reason="test")
print("\n%s" % ("FAILED: %d" % len(FAILED) if FAILED else "all ok"))
sys.stdout.flush()
os._exit(1 if FAILED else 0)
