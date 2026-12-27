#!/usr/bin/env python3
"""Ticking a light on or off in Devices must not touch the others (2026-12-27: the Color-Wheel swivels
flashed white on every tick of the Fixed or RGB+Laser row, because the whole DMX sender was replaced).
A real sender on a fake cable, every frame it sends captured, through every tick Devices has.

    python3 hil/test_dmx_devices_ticks.py
"""
import copy
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-72s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


CFG = {"backend": "serial", "port": "fake", "enabled": True, "count": 2, "pars_on": True, "smooth_s": 0.05, "heads": {"count": 2, "on": True, "lasers_on": True},
       "wheel": {"count": 2, "on": True}, "amki": {"on": True, "count": 1}, "hex": {"count": 1, "on": True},
       "scorp": {"count": 1, "on": True}, "fog": {"on": True}}


def with_(**kw):
    c = copy.deepcopy(CFG)
    for k, v in kw.items():
        if isinstance(v, dict) and k in c:
            c[k].update(v)
        else:
            c[k] = v
    return c


FRAMES = []


def fake_send(self, f):                 # the cable: takes 23 ms a frame, like the real one
    FRAMES.append((time.monotonic(), bytes(f)))
    self.last_frame = f
    time.sleep(0.023)


sl.DmxOutput._send = fake_send
sl._DMX[0] = None
d = sl.dmx_configure(CFG)
W, RGB, PAR = d.wheel_starts, d.rgb_head_starts, [d.par_start(k) for k in range(2)]
d.wheel_slots = {w: d.WHEEL_SPLITS[0][0] for w in W}
d.wheel_pattern = "circle"


def paint():
    d_ = sl._DMX[0]
    for s in W + RGB + PAR + [d_.hex_starts[0] if d_.hex_starts else PAR[0]]:
        d_.set_rgb(s, 200, 30, 40)
    for s in W + RGB:
        d_.set_head(s, 77, 88, 1.0)


paint()
time.sleep(1.5)                 # the wheels have turned, the colours have settled


def chans(f, starts, n):
    return [f[s - 1:s - 1 + n] for s in starts]


def toggle(label, cfg, still, gone=()):
    """Change the setting and back; `still` = {name: (starts, channels)} must not change in any frame."""
    before = chans_all(FRAMES[-1][1], still)
    thread = d._thread
    for c, which in ((cfg, "off"), (CFG, "on")):
        n = len(FRAMES)
        t = time.monotonic()
        sl.dmx_configure(c)
        took = time.monotonic() - t
        time.sleep(0.5)
        got = FRAMES[n:]
        bad = [(k, i) for i, (_, f) in enumerate(got) for k, v in chans_all(f, still).items() if v != before[k]]
        check("%s %s: %s untouched in all %d frames" % (label, which, ", ".join(still), len(got)), got and not bad, bad[:3])
        gap = max(b[0] - a[0] for a, b in zip(FRAMES[max(0, n - 3):], FRAMES[max(0, n - 2):]))
        check("...the sender never paused or restarted", d._thread is thread and thread.is_alive() and gap < 0.15 and took < 0.15,
              "%.0f ms" % (gap * 1000))
        if which == "off":
            for name, chs in gone:
                check("...%s went dark" % name, all(got[-1][1][c_ - 1] == 0 for c_ in chs))


def chans_all(f, still):
    return {k: chans(f, *v) for k, v in still.items()}


ALL = {"new swivels": (W, 9), "RGB swivels": (RGB, 13), "Fixed": (PAR, 4)}
no = lambda *k: {n: v for n, v in ALL.items() if n not in k}
check("the new swivels are lit to begin with", all(FRAMES[-1][1][s - 1 + 5] == 255 or FRAMES[-1][1][s - 1 + 5] > 100 for s in W),
      [list(x) for x in chans(FRAMES[-1][1], W, 9)])
print("every tick in Devices")
toggle("Fixed 3-Color", with_(pars_on=False), no("Fixed"), [("Fixed", [PAR[0] + 1, PAR[0] + 2, PAR[0] + 3])])
toggle("Swivel RGB+Laser", with_(heads={"on": False}), no("RGB swivels", "Fixed"))
paint(); time.sleep(0.5)
toggle("Swivel lasers", with_(heads={"lasers_on": False}), ALL)
toggle("DMX Background", with_(amki={"on": False}), ALL)
toggle("Background LEDs", with_(amki={"leds": False}), ALL)
toggle("6-Color", with_(hex={"on": False}), ALL)
toggle("Scorpion", with_(scorp={"on": False}), ALL)
toggle("Fog machine", with_(fog={"on": False}), ALL)
toggle("Fog machine LEDs", with_(fog={"on": True, "leds": False}), ALL)
toggle("Swivel Color-Wheel", with_(wheel={"on": False}), no("new swivels"), [("new swivels", [s + 5 for s in W])])
paint(); time.sleep(3)
toggle("one Fixed fewer", with_(count=1), {"new swivels": (W, 9), "RGB swivels": (RGB, 13), "first Fixed": (PAR[:1], 4)})
n = len(FRAMES)
sl.dmx_configure(CFG)
time.sleep(0.3)
check("saving the same settings changes nothing", len({f for _, f in FRAMES[n:]}) <= 1)
d.fog(200, 5)
time.sleep(0.1)
sl.dmx_configure(with_(count=1))
time.sleep(0.1)
check("fog still stops on any change", FRAMES[-1][1][d.fog_start - 1] == 0)
sl.dmx_configure(CFG)

print("nothing forgotten")
runtime = {"backend"}
D = sl.DmxOutput
base = D(CFG).__dict__
for name, c in (("spacing", with_(spacing=12)), ("gamma", with_(gamma=1.3)), ("rgb", with_(rgb=[2, 3, 4])), ("delay", with_(delay_s=0.2)),
                ("off", with_(enabled=False)), ("start", with_(start=20)), ("fixed", with_(fixed={5: 9})), ("head", with_(heads={"spacing": 25, "start": 300})),
                ("pars", with_(pars_on=False)), ("heads", with_(heads={"on": False, "lasers_on": False, "count": 1})), ("wheel", with_(wheel={"on": False, "count": 1})),
                ("amki", with_(amki={"on": False, "count": 0, "leds": False, "lasers": False, "uv": False})), ("hex", with_(hex={"on": False, "uv": False, "count": 0})),
                ("scorp", with_(scorp={"on": False, "count": 0, "lasers": False, "glide": False, "linear": False})), ("fog", with_(fog={"on": False, "leds": False})),
                ("smooth", with_(smooth_s=0.3)), ("gap", with_(gap_ms=20)), ("break", dict(CFG, **{"break": "ioctl"}))):
    new = D(c).__dict__
    plain = (bool, int, float, str, bytes, list, tuple, dict, set, frozenset, type(None))
    diff = {k for k in new if isinstance(new[k], plain) and new[k] != base.get(k) and not k.startswith("_t")}
    diff -= {k for k in diff if isinstance(new[k], float) and k.endswith("_t")}
    diff -= {k for k in D(CFG).__dict__ if D(CFG).__dict__[k] != base[k]}       # clocks
    lost = diff - set(D.FIXTURE_ATTRS) - set(D.WIRE_ATTRS)
    check("%s: every value it decides is carried over" % name, not {k for k in lost if k != "buf"}, lost)
check("another output still gets a new sender", sl.dmx_configure(dict(CFG, universe=3)) is not d and d._stop.is_set())
errs = []


def spin():
    try:
        for k in range(20):
            sl.dmx_configure(with_(count=k % 3, universe=3))
    except Exception as e:
        errs.append(e)


ts = [threading.Thread(target=spin) for _ in range(3)]
[t.start() for t in ts]
[t.join() for t in ts]
time.sleep(0.2)
check("many changes at once: one sender, still sending", not errs and sl._DMX[0]._thread.is_alive()
      and sum(t.name == "dmx-out" for t in threading.enumerate()) == 1, errs)
sl._DMX[0].stop()
print("ALL OK" if not FAILED else "FAILED: %s" % ", ".join(FAILED))
sys.stdout.flush()
os._exit(1 if FAILED else 0)
