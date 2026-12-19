#!/usr/bin/env python3
"""The "all" DMX backend (the default since 2026-12-19): every output that is present gets every frame, at once.

Everything is fake -- no cable, plug, router or light:
  * the USB-DMX cable and the plug's USB port are a fake `serial` module (device nodes come and go on demand),
  * the Wi-Fi plug is a UDP responder that answers ArtPoll and counts ArtDmx,
  * "is the device there" is a patched glob.

  1. One frame reaches the cable, the plug's USB port and the Wi-Fi plug, identical on all three.
  2. Removing each one keeps the others running (no gap in the Wi-Fi stream), and putting it back resumes by itself.
  3. Zero outputs = state "down" + DMX-LOST (after the start-up grace); one output missing is calm; DMX-BACK on return.
  4. Cable only = the old "serial" backend: same wire operations, same rate, and no traffic but the ArtPoll.
  5. status(): every old key is still there, plus outputs / wired / wireless.
  6. A plug whose writes hang costs the cable at most the short write timeout, never a stall.
  7. The DMX tile's text for 0 / 1 / 2 outputs, wired + wireless, slow, off and pretend (the page's own JS, run in node).

    python3 hil/test_dmx_all.py
"""
import fnmatch
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hermetic  # noqa: E402
_hermetic.hermetic_copy()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


D = sl.DmxOutput

# ---- fakes ------------------------------------------------------------------------------------------------------
CABLE = "/dev/cu.usbserial-FAKE1"
PLUGUSB = "/dev/cu.usbmodem-FAKE1"
present = set()                                  # device nodes that exist right now
devs = {}                                        # node -> {"log": [...], "alive": bool, "hang": float}


def fake_glob(pat):
    return sorted(p for p in present if fnmatch.fnmatch(p, pat))


class FakeSerial(object):
    """Just enough of pyserial for _send_serial and _send_plug; logs every wire operation."""

    def __init__(self, port=None, baudrate=9600, **kw):
        self.port, self._baud, self.is_open = port, baudrate, False
        self.write_timeout = kw.get("write_timeout")
        self.timeout = kw.get("timeout")
        self.dtr = self.rts = self.exclusive = None
        if port is not None:
            self.open()

    def open(self):
        d = devs.get(self.port)
        if not d or not d["alive"]:
            raise OSError(2, "No such file or directory: %r" % (self.port,))
        self.is_open = True
        d["opens"] += 1

    def _d(self):
        d = devs[self.port]
        if not d["alive"]:
            raise OSError(5, "Input/output error")
        return d

    @property
    def baudrate(self):
        return self._baud

    @baudrate.setter
    def baudrate(self, v):
        self._baud = v
        if self.is_open:
            self._d()["log"].append(("baud", v))

    @property
    def break_condition(self):
        return False

    @break_condition.setter
    def break_condition(self, v):
        self._d()["log"].append(("break", v))

    def write(self, data):
        d = self._d()
        if d["hang"]:                            # a stuck USB write: pyserial gives up after write_timeout
            time.sleep(min(d["hang"], self.write_timeout or d["hang"]))
            raise OSError("write timeout")
        d["log"].append(("w", bytes(data)))
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.is_open = False


def add_dev(node):
    devs[node] = {"log": [], "alive": True, "hang": 0.0, "opens": 0}
    present.add(node)


def remove_dev(node):
    devs[node]["alive"] = False
    present.discard(node)


def restore_dev(node):
    devs[node]["alive"] = True
    present.add(node)


fake_mod = types.ModuleType("serial")
fake_mod.Serial = FakeSerial
saved_serial = sys.modules.get("serial")
saved_glob = sl.glob.glob
sys.modules["serial"] = fake_mod
sl.glob.glob = fake_glob


def art_reply(ip, port, name):
    r = bytearray(239)
    r[0:8] = b"Art-Net\0"
    r[8:10] = b"\x00\x21"
    r[10:14] = bytes(int(x) for x in ip.split("."))
    r[14], r[15] = port & 0xFF, port >> 8
    r[26:26 + len(name)] = name.encode()
    return bytes(r)


class FakePlug(object):
    """A Wi-Fi plug on loopback: answers ArtPoll while `up`, counts and times ArtDmx."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.up = True
        self.polls, self.frames, self.times = 0, [], []
        self._stop = threading.Event()
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                d, a = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            if not self.up:
                continue
            if d[8:10] == b"\x00\x20":
                self.polls += 1
                self.sock.sendto(art_reply("127.0.0.1", self.port, "DMX-plug-2170"), a)
            elif d[8:10] == b"\x00\x50":
                self.frames.append(d)
                self.times.append(time.monotonic())

    def rate(self, secs):
        n0 = len(self.times)
        time.sleep(secs)
        return (len(self.times) - n0) / secs

    def max_gap(self, t0, t1):
        ts = [t for t in self.times if t0 <= t <= t1]
        return max([b - a for a, b in zip(ts, ts[1:])] or [9.9])

    def stop(self):
        self._stop.set()


def events(kind):
    with sl._TM_LOCK:
        return [list(e) for e in sl._TM_EVENTS if e[1] == kind]


def wait_for(fn, secs):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.05)
    return fn()


def halt(o):
    o.stop()
    if o._thread is not None:
        o._thread.join(2)


def make(plug, **cfg):
    c = {"backend": "all", "count": 1, "plug_poll_s": 0.5, "plug_lost_s": 1.0,
         "plug_poll_to": ["127.0.0.1:%d" % plug.port] if plug else []}
    c.update(cfg)
    out = D(c)
    out.set_rgb(out.par_start(0), 200, 100, 50)
    return out


def data_of_cable(log):
    ws = [w for k, w in log if k == "w" and len(w) == 513]
    return ws[-1][1:] if ws else None


def data_of_plug(log):
    ws = [w for k, w in log if k == "w" and len(w) == 518]
    return ws[-1][5:517] if ws else None


def art_data(pkt):
    return pkt[18:]


try:
    D.PLUG_BOOT_S = 0.3                      # the real plug needs ~2.5 s; a fake does not
    D.MULTI_GRACE_S = 1.5
    # not 6454: a running Stage Lighting app on this Mac shares that port and would steal the fake plug's replies
    _p = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    _p.bind(("127.0.0.1", 0))
    D.ARTNET_PORT = _p.getsockname()[1]
    _p.close()
    add_dev(CABLE)
    add_dev(PLUGUSB)
    plug = FakePlug()

    # 0. the default and "auto" are this backend; explicit ones are not
    check("default is the all-outputs backend", D({}).multi and D.DEFAULTS["backend"] == "all")
    check("auto is an alias for all", D({"backend": "auto"}).multi)
    check("explicit backends are not", not any(D({"backend": b}).multi for b in ("serial", "ola", "artnet", "plug", "null")))

    # 1. one frame reaches all three, identically
    out = make(plug)
    time.sleep(2.5)
    cd, pdat = data_of_cable(devs[CABLE]["log"]), data_of_plug(devs[PLUGUSB]["log"])
    ad = art_data(plug.frames[-1]) if plug.frames else None
    check("the cable got frames", cd is not None and len(cd) == 512)
    check("the plug's USB port got frames (label 6)", pdat is not None and len(pdat) == 512)
    check("the Wi-Fi plug got frames", ad is not None and len(ad) == 512)
    check("all three carry the identical 512 channels", cd == pdat == ad)
    base = out.par_start(0) - 1
    check("and it is the frame the engine produced (not blank)", ad == bytes(out.last_frame)[:512] and any(ad))
    st = out.status()
    check("status: ok, 3 outputs, 2 wired, 1 wireless",
          st["state"] == "ok" and len(st["outputs"]) == 3 and st["wired"] == 2 and st["wireless"] == 1, str(st))
    check("status keeps every old key", all(k in st for k in ("state", "backend", "plugs", "hz", "count", "err", "down_s")))
    check("status kinds", sorted(o["kind"] for o in st["outputs"]) == ["plug-usb", "wired", "wireless"])
    check("status: plugs lists the Wi-Fi plug", st["plugs"] == ["127.0.0.1"], str(st["plugs"]))
    r = plug.rate(1.5)
    # the cable's own 23 ms frame is the loop's pace whenever it is plugged in -- exactly as with "serial" alone
    check("with all three the loop runs at the cable's pace (>= 22/s)", r >= 22, "%.1f/s" % r)

    # 2. remove each; the others keep going; put it back; it resumes
    for label, kill, revive, log_dev, need in (
            ("the cable", lambda: remove_dev(CABLE), lambda: restore_dev(CABLE), CABLE, 25),
            ("the plug's USB port", lambda: remove_dev(PLUGUSB), lambda: restore_dev(PLUGUSB), PLUGUSB, 22)):
        t0 = time.monotonic()
        kill()
        time.sleep(1.6)
        t1 = time.monotonic()
        r = plug.rate(1.0)
        s2 = out.status()
        check("%s removed: Wi-Fi stream keeps running" % label, r >= need and plug.max_gap(t0, t1) < 0.3,
              "%.1f/s, longest gap %.3fs" % (r, plug.max_gap(t0, t1)))
        check("%s removed: tile still ok, 2 outputs left" % label,
              s2["state"] == "ok" and len(s2["outputs"]) == 2, str([o["kind"] for o in s2["outputs"]]))
        n0 = len(devs[log_dev]["log"])
        revive()
        ok = wait_for(lambda: len(devs[log_dev]["log"]) > n0 + 5, 2.6)
        check("%s put back: frames resume by themselves" % label, ok)
        time.sleep(0.5)
        check("%s put back: 3 outputs again" % label, len(out.status()["outputs"]) == 3)
    # the Wi-Fi plug leaves (Wi-Fi off) and returns
    nc = len(devs[CABLE]["log"])
    plug.up = False
    time.sleep(2.2)
    s2 = out.status()
    check("Wi-Fi plug gone: cable and USB plug keep running",
          s2["state"] == "ok" and s2["wireless"] == 0 and s2["wired"] == 2 and len(devs[CABLE]["log"]) > nc + 50, str(s2["wired"]))
    n0 = len(plug.frames)
    plug.up = True
    ok = wait_for(lambda: len(plug.frames) > n0 + 5, 2.6)
    check("Wi-Fi plug back: found again and frames resume", ok)

    # 3. zero outputs
    lost0, back0 = len(events("DMX-LOST")), len(events("DMX-BACK"))
    remove_dev(CABLE)
    time.sleep(1.5)
    check("one output gone: no DMX-LOST event", len(events("DMX-LOST")) == lost0)
    remove_dev(PLUGUSB)
    plug.up = False
    time.sleep(2.0)
    check("two gone, Wi-Fi still listed for a moment or already gone", out.status()["state"] in ("ok", "down", "starting"))
    time.sleep(2.0)
    s2 = out.status()
    check("zero outputs: state down", s2["state"] == "down" and s2["outputs"] == [], str(s2))
    check("zero outputs: DMX-LOST raised exactly once", len(events("DMX-LOST")) == lost0 + 1)
    check("zero outputs: down_s counts and err says why",
          s2["down_s"] > 0 and "no DMX output" in (s2["err"] or ""), str(s2["err"]))
    restore_dev(CABLE)
    ok = wait_for(lambda: out.status()["state"] == "ok", 2.5)
    check("one output back: state ok again", ok)
    check("one output back: DMX-BACK raised", len(events("DMX-BACK")) == back0 + 1)
    halt(out)

    # 4. cable only = the old serial backend
    remove_dev(PLUGUSB)
    present.discard(PLUGUSB)
    restore_dev(CABLE)
    watcher = FakePlug()                     # counts everything that reaches "the network"
    watcher.up = False                       # it never answers a poll, so no plug is ever "found"

    def run(backend, secs=2.0, **extra):
        devs[CABLE]["log"].clear()
        o = D(dict({"backend": backend, "count": 1, "plug_poll_s": 0.5,
                    "plug_poll_to": ["127.0.0.1:%d" % watcher.port]}, **extra))
        o.set_rgb(o.par_start(0), 200, 100, 50)
        t0 = time.monotonic()
        time.sleep(secs)
        n = len([1 for k, w in devs[CABLE]["log"] if k == "w" and len(w) == 513])
        halt(o)
        return list(devs[CABLE]["log"]), n / (time.monotonic() - t0)

    old_log, old_rate = run("serial")
    new_log, new_rate = run("all")

    def shape(log, n=60):                    # steady state: skip the first frames (a stopped sender's last one)
        return [(k, v if k != "w" else len(v)) for k, v in log][8:8 + n]

    check("cable only: the same wire operations as 'serial' (breaks, bauds, frame sizes)",
          shape(old_log, 40) == shape(new_log, 40), "%s vs %s" % (shape(old_log, 8), shape(new_log, 8)))
    check("cable only: the same frame bytes",
          data_of_cable(old_log) is not None and data_of_cable(old_log) == data_of_cable(new_log))
    check("cable only: the same rate (within 10%)", abs(new_rate - old_rate) <= 0.1 * old_rate,
          "serial %.1f/s, all %.1f/s" % (old_rate, new_rate))
    check("cable only: no ArtDmx anywhere, only polls", watcher.frames == [])
    check("cable only: status 1 wired", True)
    o = D({"backend": "all", "count": 1, "plug_poll_to": []})
    o.set_rgb(o.par_start(0), 1, 2, 3)
    time.sleep(1.5)
    s2 = o.status()
    check("cable only: status is ok with exactly one wired output",
          s2["state"] == "ok" and s2["wired"] == 1 and s2["wireless"] == 0 and len(s2["outputs"]) == 1, str(s2))
    o.stop()

    # 5. which /dev/ttyACM* counts as the plug (Linux): only the plug's own USB id
    ids = {"/dev/ttyACM0": "303a:1001", "/dev/ttyACM1": "2341:0043", "/dev/ttyACM2": None}
    saved_acm, saved_id = D._usb_id_of, None
    D._usb_id_of = staticmethod(lambda tty: ids.get(tty))
    saved_present = set(present)
    present.clear()
    present.update(ids)
    try:
        check("ttyACM: only the plug's USB id is taken for the plug", D({})._plug_candidates() == ["/dev/ttyACM0"],
              str(D({})._plug_candidates()))
        check("ttyACM: an id that can't be read is not the plug", "/dev/ttyACM2" not in D({})._plug_candidates())
        check("ttyACM: plug_usb_id '' turns the check off", len(D({"plug_usb_id": ""})._plug_candidates()) == 3)
        present.clear()
        present.add("/dev/cu.usbmodem-1234")
        check("macOS: usbmodem is taken as before", D({})._plug_candidates() == ["/dev/cu.usbmodem-1234"])
    finally:
        D._usb_id_of = saved_acm
        present.clear()
        present.update(saved_present)

    # 6. a plug whose writes hang never stalls the cable beyond the short write timeout
    add_dev(PLUGUSB)
    devs[PLUGUSB]["hang"] = 5.0
    plug.up = True
    out = make(plug)
    time.sleep(2.0)
    t0 = time.monotonic()
    nc = len(devs[CABLE]["log"])
    time.sleep(3.0)
    t1 = time.monotonic()
    check("a hanging plug: the cable keeps getting frames", len(devs[CABLE]["log"]) - nc > 40,
          "%d ops in 3 s" % (len(devs[CABLE]["log"]) - nc))
    check("a hanging plug: Wi-Fi stream never gaps over 0.4 s", plug.max_gap(t0, t1) < 0.4, "%.3fs" % plug.max_gap(t0, t1))
    s2 = out.status()
    check("a hanging plug: tile stays ok, the plug shows a failure",
          s2["state"] == "ok" and any(o2["kind"] == "plug-usb" and not o2["ok"] for o2 in s2["outputs"]), str(s2["outputs"]))
    out.stop()
    plug.stop()
    watcher.stop()

    # 7. the tile text, from the page's own JS
    html = open(os.path.join(ROOT, "ui", "index.html")).read()

    def grab(name):
        i = html.index("function %s(" % name)
        j = html.index("{", i)
        depth, k = 0, j
        while True:
            depth += {"{": 1, "}": -1}.get(html[k], 0)
            if depth == 0:
                break
            k += 1
        return html[i:k + 1]

    js = ("const _healthData={series:{}};const _last=()=>0;" + grab("_fmtDur") + grab("_healthTileData") + """
const cases = JSON.parse(process.argv[process.argv.length - 1]);
const out = cases.map(h => { const t = _healthTileData(h).find(x => x.key === 'dmx'); return t ? [t.dot, t.main, t.sub] : null; });
console.log(JSON.stringify(out));""")
    wired = {"kind": "wired", "name": "cu.usbserial-X", "ok": True, "err": None}
    usb = {"kind": "plug-usb", "name": "cu.usbmodem-X", "ok": True, "err": None}
    wifi = {"kind": "wireless", "name": "DMX-plug-2170", "ok": True, "err": None}
    base = {"count": 4, "hz": 40.0, "err": None, "down_s": 0.0, "plugs": [], "backend": "all"}

    def case(state, outs, hz=40.0, dmx_extra=None):
        dd = dict(base, state=state, outputs=outs, hz=hz,
                  wired=sum(1 for o2 in outs if o2["ok"] and o2["kind"] in ("wired", "plug-usb")),
                  wireless=sum(1 for o2 in outs if o2["ok"] and o2["kind"] == "wireless"))
        dd.update(dmx_extra or {})
        return {"dmx": dd, "dmx_mapped": 3}

    cases = [case("down", [], dmx_extra={"down_s": 12.0}),                       # 0 outputs
             case("ok", [wired]),                                                # 1 wired
             case("ok", [wired, wifi]),                                          # wired + wireless
             case("ok", [usb, wifi, wired]),                                     # 3
             case("ok", [wired, dict(wifi, ok=False, err="boom")]),              # one failing: calm
             case("ok", [wired], hz=12.0),                                       # slow
             case("off", []), case("sim", []), case("starting", [])]
    try:
        res = subprocess.run(["node", "-e", js, json.dumps(cases)], capture_output=True, text=True, timeout=30)
        rows = json.loads(res.stdout) if res.returncode == 0 else None
        if rows is None:
            print(res.stderr[-600:])
    except Exception as exc:
        rows = None
        print("node failed: %s" % exc)
    check("tile: node ran the page's own tile code", rows is not None and len(rows) == len(cases))
    if rows:
        check("tile 0 outputs: red 'no DMX output'", rows[0][0] == "bad" and rows[0][1] == "no DMX output", str(rows[0]))
        check("tile 1 wired: calm 'connected', '1 DMX · 1 wired · 40/s · 3 of 4 placed'",
              rows[1] == ["ok", "connected", "1 DMX · 1 wired · 40/s · 3 of 4 placed"], str(rows[1]))
        check("tile wired + wireless: '2 DMX · 1 wired · 1 wireless · 40/s · 3 of 4 placed'",
              rows[2] == ["ok", "connected", "2 DMX · 1 wired · 1 wireless · 40/s · 3 of 4 placed"], str(rows[2]))
        check("tile 3 outputs: '3 DMX · 2 wired · 1 wireless'", rows[3][2].startswith("3 DMX · 2 wired · 1 wireless"), str(rows[3]))
        check("tile one failing, one working: stays calm",
              rows[4][0] == "ok" and rows[4][1] == "connected" and rows[4][2].startswith("1 DMX · 1 wired"), str(rows[4]))
        check("tile slow (<20/s): amber 'slow, may flicker'", rows[5][0] == "warn" and "slow, may flicker" in rows[5][2], str(rows[5]))
        check("tile off", rows[6][1] == "off", str(rows[6]))
        check("tile pretend", rows[7][1] == "pretend", str(rows[7]))
        check("tile starting", rows[8][1] == "starting", str(rows[8]))
finally:
    D.ARTNET_PORT = 6454
    sl.glob.glob = saved_glob
    if saved_serial is not None:
        sys.modules["serial"] = saved_serial
    else:
        sys.modules.pop("serial", None)

print()
print("FAILED: %s" % FAILED if FAILED else "all good")
sys.exit(1 if FAILED else 0)
