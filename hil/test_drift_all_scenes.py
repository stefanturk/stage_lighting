#!/usr/bin/env python3
"""Admin's "all scenes colour drift" knob: one POST sets every scene's drift (2026-12-06).

Runs a --sim server from a temporary copy of the program (so the saved presets of the real
settings.json are not touched), POSTs /drift {all:true}, and reads every scene's drift back.

    python3 hil/test_drift_all_scenes.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 9137
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _url(path):
    return "http://127.0.0.1:%d%s" % (PORT, path)


def _get(path, timeout=3):
    with urllib.request.urlopen(_url(path), timeout=timeout) as r:
        return json.loads(r.read())


def _post(path, body):
    req = urllib.request.Request(_url(path), data=json.dumps(body).encode(), method="POST")
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.loads(r.read())


work = tempfile.mkdtemp()
for name in ("stage_lighting.py", "audio_map.py", "ui24_audio.py", "strip_worker.py"):
    if os.path.exists(os.path.join(ROOT, name)):
        shutil.copy(os.path.join(ROOT, name), work)
shutil.copytree(os.path.join(ROOT, "parts"), os.path.join(work, "parts"))
shutil.copytree(os.path.join(ROOT, "ui"), os.path.join(work, "ui"))
proc = subprocess.Popen([sys.executable, "-u", os.path.join(work, "stage_lighting.py"), "--sim", "4x15,8x1",
                         "--port", str(PORT), "--strip-workers", "0"], cwd=work,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
try:
    for _ in range(200):
        if proc.poll() is not None:
            raise SystemExit("server exited early:\n" + proc.stdout.read().decode("utf8", "replace"))
        try:
            _get("/state", timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    else:
        raise SystemExit("server never answered")
    time.sleep(6)                        # the boot sequence settles on its scene first
    print("one scene, as before")
    _post("/drift", {"amount": 0.8})
    time.sleep(0.4)
    d = _get("/state")["scene_drifts"]
    check("only the running scene changed", sorted(set(d.values())) == [0.8] and len(d) == 1, d)
    print("all scenes")
    _post("/drift", {"all": True, "amount": 0.25})
    time.sleep(0.4)
    st = _get("/state")
    d = st["scene_drifts"]
    check("every scene has the one value", set(d.values()) == {0.25}, sorted(set(d.values())))
    check("and many scenes were set, not just one", len(d) >= 20, len(d))
    check("the running scene follows (live drift 0.25)", abs(st.get("drift", -1) - 0.25) < 1e-6, st.get("drift"))
    print("all scenes, but the colour cannot drift")
    _post("/drift", {"all": True, "amount": 0.6, "apply_current": False})
    time.sleep(0.4)
    st = _get("/state")
    check("every scene is 0.6", set(st["scene_drifts"].values()) == {0.6})
    check("the running scene's live drift was left alone", abs(st.get("drift", -1) - 0.25) < 1e-6, st.get("drift"))
    print("one named scene (Admin undo puts scenes back one by one)")
    cur = _get("/state")["scene"] if "scene" in _get("/state") else None
    other = next(n for n in _get("/state")["scene_drifts"] if n != cur)
    _post("/drift", {"scene": other, "amount": 0.9})
    time.sleep(0.4)
    st = _get("/state")
    check("that scene changed", st["scene_drifts"][other] == 0.9, st["scene_drifts"][other])
    check("the others stayed at 0.6", sum(1 for v in st["scene_drifts"].values() if v == 0.6) == len(st["scene_drifts"]) - 1)
    check("and the running scene's live drift was not touched", abs(st.get("drift", -1) - 0.25) < 1e-6, st.get("drift"))
finally:
    proc.kill()
    shutil.rmtree(work, ignore_errors=True)
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.exit(1 if FAILED else 0)
