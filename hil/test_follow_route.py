#!/usr/bin/env python3
"""POST /api/follow/position on a REAL (simulated-rig) server, not just the methods behind it (2026-12-14).

The contract with the video app: a tagged person's place arrives several times a second from the Pi itself with NO token;
any other source needs the normal token; a person nobody follows is ignored quietly (200). The route must not become a back
door: a request that came through a proxy, or from another address, is not "the Pi itself".

    python3 hil/test_follow_route.py
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hermetic  # noqa: E402
_PROG = _hermetic.hermetic_copy()          # never this machine's own settings.json
TOKEN = "follow-route-test-token"          # a throwaway, written to the throwaway copy only
with open(os.path.join(os.path.dirname(_PROG), "secrets.local.json"), "w") as _f:
    json.dump({"deploy_auth_token": TOKEN}, _f)

PORT = 9114
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def call(path, body=None, token=None, headers=None, host="127.0.0.1", raw=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["X-Auth-Token"] = token
    h.update(headers or {})
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    r = urllib.request.Request("http://%s:%d%s" % (host, PORT, path), data=data, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=10) as f:
            return f.status, json.loads(f.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


def lan_ip():
    """This machine's own non-loopback address (a request to it arrives from that address, not 127.0.0.1), or None."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None
    finally:
        s.close()


proc = subprocess.Popen([sys.executable, "-u", _PROG, "--sim", "4x45,2xhead", "--port", str(PORT), "--strip-workers", "0"],
                        cwd=os.path.dirname(_PROG), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
try:
    for _ in range(200):
        if proc.poll() is not None:
            raise SystemExit("server exited early:\n" + proc.stdout.read().decode("utf8", "replace"))
        try:
            call("/state")
            break
        except Exception:
            time.sleep(0.1)
    else:
        raise SystemExit("server never answered")

    P = {"instrument": "Sax", "x": 0.4, "conf": 0.9, "t": time.time()}
    print("Before any swivel follows")
    code, body = call("/api/follow/position", P)
    check("from the Pi itself, no token: accepted quietly (200)", code == 200 and body.get("followed") is False, (code, body))
    code, st = call("/follow")
    check("GET /follow says nobody follows", code == 200 and st.get("heads") == {}, st)

    print("Setting a swivel to Follow: Sax")
    start = 10                       # any swivel's first DMX address (the route does not need the head to be real)
    code, _ = call("/heads", {"follow_set": {"head": start, "instrument": "Sax"}}, token=TOKEN)
    check("the swivel is set (200)", code == 200, code)
    code, st = call("/follow")
    check("GET /follow lists it, lower case", st.get("heads") == {str(start): "sax"}, st)

    print("Who may post")
    P["t"] = time.time()
    code, body = call("/api/follow/position", P)
    check("from the Pi itself, no token: taken in", code == 200 and body.get("followed") is True, (code, body))
    P["instrument"] = "SAX"
    code, body = call("/api/follow/position", P)
    check("instrument matched case-insensitively", body.get("followed") is True, body)
    code, body = call("/api/follow/position", dict(P, instrument="tuba"))
    check("an instrument nobody follows: ignored quietly, still 200", code == 200 and body.get("followed") is False, (code, body))
    code, body = call("/api/follow/position", dict(P, instrument=None, x="nonsense"))
    check("nonsense: ignored quietly, still 200", code == 200 and body.get("followed") is False, (code, body))
    code, body = call("/api/follow/position", raw=b"{not json")
    check("broken JSON: ignored quietly, still 200", code == 200 and body.get("followed") is False, (code, body))
    code, body = call("/api/follow/position", dict(P, t=time.time() - 30))
    check("a position stamped 30 s ago is lost, not here", code == 200 and body.get("followed") is False, (code, body))

    code, _ = call("/api/follow/position", P, headers={"X-Forwarded-For": "192.168.8.50"})
    check("via a proxy (X-Forwarded-For) it is NOT the Pi itself: refused without a token", code == 401, code)
    code, _ = call("/api/follow/position", P, headers={"X-Real-IP": "192.168.8.50"})
    check("...X-Real-IP the same", code == 401, code)
    code, body = call("/api/follow/position", P, token=TOKEN, headers={"X-Forwarded-For": "192.168.8.50"})
    check("...with the normal token it is taken in", code == 200 and body.get("followed") is True, (code, body))
    code, _ = call("/api/follow/position", P, token="wrong", headers={"X-Forwarded-For": "192.168.8.50"})
    check("...a wrong token is refused", code == 401, code)

    ip = lan_ip()
    if ip:
        code, _ = call("/api/follow/position", P, host=ip)
        check("from another address (this machine's LAN address) without a token: refused", code == 401, (ip, code))
        code, body = call("/api/follow/position", P, host=ip, token=TOKEN)
        check("...with the normal token: taken in", code == 200 and body.get("followed") is True, (code, body))
    else:
        print("  --   (no LAN address on this machine: the other-address check is skipped)")

    print("It reaches the running engine")
    seen = None
    for _ in range(20):
        call("/api/follow/position", dict(P, t=time.time()))
        time.sleep(0.1)
    code, st = call("/follow")
    seen = (st.get("seen") or {}).get("sax")
    check("the position is on the engine, fresh", seen is not None and seen["age_s"] < 1.0, st.get("seen"))
    check("positions counted", st.get("posts", 0) >= 20, st.get("posts"))

    print("Calibrate follow routes (the run itself is test_follow_calibrate.py)")
    code, st = call("/follow/cal")
    check("idle at first, nothing to undo", code == 200 and st.get("status") == "idle" and st.get("can_undo") is False, st)
    code, body = call("/follow/calibrate", {"head": start, "angle": ""})
    check("no camera chosen: refused in plain words", code == 200 and body.get("ok") is False and "camera" in body.get("message", ""), body)
    code, body = call("/follow/calibrate", {"head": "x"})
    check("a nonsense swivel is refused, not a crash", code == 200 and body.get("ok") is False, body)
    code, body = call("/follow/calibrate/undo", {})
    check("nothing to undo says so", body.get("ok") is False, body)
    code, body = call("/follow/calibrate/cancel", {})
    check("Stop with nothing running is harmless", code == 200 and body.get("ok") is True, body)
    code, _ = call("/follow/cal/photo.jpg")
    check("no picture yet: 404", code == 404, code)
    code, body = call("/follow/instruments")
    check("video app not running: says so, still offers the chosen instrument",
          code == 200 and body.get("reachable") is False and body.get("chosen") == ["sax"], body)
    code, _ = call("/heads", {"follow_video_url": "http://127.0.0.1:1"}, token=TOKEN)
    code, st = call("/follow")
    check("the video app's address can be set", st.get("video_url") == "http://127.0.0.1:1", st.get("video_url"))
    code, _ = call("/heads", {"follow_video_url": "javascript:alert(1)"}, token=TOKEN)
    code, st = call("/follow")
    check("...and only as an http(s) address", st.get("video_url") == "http://127.0.0.1:1", st.get("video_url"))

    print("Follow: Off again")
    code, _ = call("/heads", {"follow_set": {"head": start, "instrument": None}}, token=TOKEN)
    code, st = call("/follow")
    check("the swivel is back to Off", st.get("heads") == {} and st.get("following") == [], st)
    code, body = call("/api/follow/position", P)
    check("a position for an instrument nobody follows is ignored again", body.get("followed") is False, body)
finally:
    proc.terminate()
    try:
        proc.wait(5)
    except Exception:
        proc.kill()

print()
print("FAILED: %s" % FAILED if FAILED else "All good.")
sys.exit(1 if FAILED else 0)
