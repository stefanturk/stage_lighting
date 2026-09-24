#!/usr/bin/env python3
"""Fast scene switching on a --sim copy of the live rig must never crash a scene thread.

Live 2026-09-23: Mirror/Subdivide's per-segment entry fade went NEGATIVE for segments whose reveal
was still ahead, extrapolating colours to -135 / >255. _set_slot stored them in _strip_raw_buf,
_bri_apply indexed its 256-entry table with them, and every later scene blending from that buffer
died the same way -- ~2000 SCENE-CRASH lines a minute locally, "Fireworks looks glitchy" on the rig.
Unfixed this reports hundreds of crashes; fixed, zero."""
import json, os, random, subprocess, sys, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECS = float(sys.argv[1]) if len(sys.argv) > 1 else 45
PORT = 9122
SPEC = "1x45,2x42,1x12,8x1"
SCENES = ["subdivide", "mirror", "sparkle", "disco", "fireworks", "pulse", "checkers", "subdivide"]


def req(path, post=False):
    r = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path),
                               data=b"" if post else None, method="POST" if post else "GET")
    with urllib.request.urlopen(r, timeout=10) as f:
        return json.loads(f.read() or b"{}")


env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
proc = subprocess.Popen([sys.executable, "-u", "stage_lighting.py", "--sim", SPEC, "--port", str(PORT),
                         "--strip-workers", "2"], cwd=ROOT, env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
try:
    for _ in range(300):
        try:
            req("/state"); break
        except Exception:
            time.sleep(0.1)
    random.seed(1)
    t_end = time.time() + SECS
    n = 0
    while time.time() < t_end:
        req("/scene/" + random.choice(SCENES), post=True); n += 1
        time.sleep(random.choice([0.15, 0.3, 0.5, 0.8, 1.5]))
    time.sleep(1.2)
    ev = [e for e in req("/metrics?events=1")["events"] if e[1] in ("SCENE-CRASH", "THREAD-DEATH")]
    print("switches %d  crashes %d" % (n, len(ev)))
    for e in ev[:5]:
        print("  ", e[3])
    print("PASS" if not ev else "FAIL", "no scene crashes under fast switching")
    sys.exit(1 if ev else 0)
finally:
    proc.terminate()
    try:
        proc.wait(5)
    except Exception:
        proc.kill()
