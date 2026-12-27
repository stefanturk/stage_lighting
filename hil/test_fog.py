#!/usr/bin/env python3
"""Fog machine (2026-12-26): fog always ends by itself, one shared wait, every block holds.
No server, no lights: a null DmxOutput and a stub engine with a fake clock for the rules; real time
only for what goes out on the wire.

    python3 hil/test_fog.py
"""
import os
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


CFG = {"backend": "null", "count": 2, "fog": {"on": True}}
MIN = 60.0


def engine(**kw):
    at = types.SimpleNamespace(no_signal=False)
    return types.SimpleNamespace(**dict(dict(
        current="aurora", audio_tempo=at, _auto_silent_active=False, _dim_exit_mono=-1e9,
        _mapping_active=False, _remap_active=False, _sim_devices=False), **kw))


def machine(eng=None, **cfg):
    """A fog machine started an hour ago, auto-fog on for just as long, no puff yet."""
    m = sl.FogMachine(eng or engine())
    m.set(dict({"auto": True}, **cfg))
    t0 = time.monotonic()
    m._started = m._auto_since = t0 - 3600
    return m, t0


print("on the wire")
out = sl.dmx_configure(dict(CFG))
wire = lambda: out.last_frame[439]
out.fog(200, 0.3)
time.sleep(0.12)
check("fog reaches channel 440", wire() == 200, str(wire()))
check("no other fog machine channel is touched", not any(out.last_frame[440:452]))
time.sleep(0.4)
check("and ends by itself", wire() == 0)
out.fog(10, 0.3)
time.sleep(0.12)
check("a level too weak to fog becomes the weakest that does", wire() == 48, str(wire()))
out.fog_stop()
time.sleep(0.1)
check("fog_stop is off at once", wire() == 0)
out.fog(200, 9999)
check("one ask is capped at 10 s", out._fog_until - time.monotonic() <= 10.0)
out._fog_from -= 30.5
out.fog(200, 10)
check("a run renewed over and over is capped too", out._fog_until - time.monotonic() <= 0.6)
out.fog_stop()
out.fog(200, 5)
time.sleep(0.1)
sl.fog_shutdown()
check("shutting down sends fog off first", wire() == 0)
out.fog(200, 5)
time.sleep(0.1)
out = sl.dmx_configure(dict(CFG, count=3))
time.sleep(0.15)
check("changing the DMX setup mid-fog stops it", wire() == 0 and out.sent > 0, "sent %d" % out.sent)
check("channel test refuses the fog machine's channels",
      out.try_channels({"440": 255, "452": 9})["refused"] == [440, 452])

print("the button")
m, t = machine()
m.HOLD_MAX_S = 3.0
r = m.hold("a", 100, t)
check("a press fogs, at the nearest strength step", r["fog"] and out.fog_now(time.monotonic()) == 64, str(r))
check("without another beat it ends within half a second", out._fog_until - time.monotonic() <= 0.5)
check("a second screen can't join in", m.hold("b", 255, t + 0.2)["why"] == "busy")
m.hold("a", 255, t + 0.3)
check("strength follows the finger", out.fog_now(time.monotonic()) == 255)
for k in range(4, 30):
    r = m.hold("a", 255, t + k / 10.0)
check("still on just before the limit", r["fog"], str(r))
r = m.hold("a", 255, t + 3.0)
check("stops at the longest hold", r.get("why") == "max" and not out.fog_now(time.monotonic()), str(r))
check("and the same press can't start again", m.hold("a", 255, t + 3.1)["why"] == "over")
m.hold("c", 90, t + 5)
m.release("c", t + 5.2)
check("letting go stops it", not out.fog_now(time.monotonic()))
check("a late beat after letting go does nothing", m.hold("c", 90, t + 5.3)["why"] == "over")
check("the button restarts the auto wait", abs(m.ready_in(t + 5.2) - 600) < 1)

print("auto-fog")
eng = engine()
m, t = machine(eng)
check("nothing happens on its own", m.tick(t) is None)
eng._dim_exit_mono = t
check("waking from Auto Dim puffs", m.tick(t) == "wake")
check("at the weakest setting, for half a second",
      out.fog_now(time.monotonic()) == 48 and out._fog_until - time.monotonic() <= 0.5)
out.fog_stop()
eng.current = "chase"
check("a beam scene too soon is skipped", m.tick(t + 9 * MIN) is None)
check("and not saved for later", m.tick(t + 11 * MIN) is None)
eng.current = "aurora"
check("a scene without beams doesn't puff", m.tick(t + 12 * MIN) is None)
eng.current = "ocean"
check("a beam scene puffs once the wait is over", m.tick(t + 13 * MIN) == "scene")
eng._dim_exit_mono = t + 14 * MIN
check("all triggers share one wait", m.tick(t + 14 * MIN) is None)

m, t = machine()
m._last = t
check("no fog just because time passed", all(m.tick(t + k * MIN) is None for k in range(1, 200)))
long = []
for level, secs in ((48, 0.1), (52, 0.1), (64, 0.1), (48, 2.0)):
    m.set({"puff_level": level, "puff_s": secs})
    long.append(m.puff_len())
check("a 0.1 s puff is lengthened only when too weak to show", long == [0.5, 0.5, 0.1, 2.0], long)
m, t = machine()
m._last = t
m.engine._dim_exit_mono = t + 5
check("still waiting", m.tick(t + 5) is None and m.ready_in(t + 5) > 500)
m.skip_wait()
check("skipping the wait makes no fog by itself", m.ready_in(t + 6) == 0 and m.tick(t + 6) is None)
m.engine._dim_exit_mono = t + 7
check("...but the next trigger puffs", m.tick(t + 7) == "wake")
m.engine._dim_exit_mono = t + 60
check("...once: the wait is back", m.tick(t + 60) is None and m.ready_in(t + 60) > 500)
m.skip_wait()
m.hold("skip", 48, t + 100)
m.release("skip", t + 101)
check("the hold button brings it back too", m.ready_in(t + 101) > 590)
m, t = machine()
m._last = t - 3000
was_ready = m.ready_in(t) == 0
m.restart_wait(t)
m.engine._dim_exit_mono = t + 5
check("restarting the wait while ready: no fog, a whole wait again",
      was_ready and m.ready_in(t) == m._wait_s() and m.tick(t + 5) is None)
out.fog_stop()
m, t = machine(auto=False)
m._last = t - 3000
check("off: never", m.tick(t) is None)
m.set({"auto": True}, t)
check("switching it on doesn't puff on the spot", m.tick(t + 1) is None)
m, t = machine(on_wake=False, on_scene=False)
m.engine._dim_exit_mono, m.engine.current = t, "chase"
check("each trigger has its own switch", m.tick(t) is None)

for label, kw in (("a quiet room", {"_auto_silent_active": True}),
                  ("no sound card", {"audio_tempo": types.SimpleNamespace(no_signal=True)}),
                  ("the lights Off", {"current": "off"}),
                  ("mapping", {"_mapping_active": True})):
    fires = []
    for k in ({}, kw):                  # the same moment without it does puff
        m, t = machine(engine(**dict({"current": "ocean"}, **k)))
        if "current" in kw:
            m.engine._dim_exit_mono = t
        else:
            m._seen_scene = "aurora"
        fires.append(m.tick(t))
        out.fog_stop()
    check("blocked by " + label, fires[0] and fires[1] is None, fires)
m, t = machine(engine(_auto_silent_active=True))
m.engine._dim_exit_mono = t
check("a wake-up counts as music", m.tick(t) == "wake")
out.fog_stop()
m, t = machine()
m._started = t
m.engine._dim_exit_mono = t + 60
check("blocked for one wait after start-up", m.tick(t + 60) is None)
m, t = machine()
m.engine._dim_exit_mono = t
check("(a puff is running)", m.tick(t) == "wake" and out.fog_now(time.monotonic()))
m.set({"auto": False}, t + 0.1)
check("switching auto off stops a puff that is running", not out.fog_now(time.monotonic()))
m, t = machine()
m.hold("x", 60, t)
check("no auto puff during a press", m.tick(t + 0.1) is None)
out.fog_stop()

print("settings and the device switch")
c = m.set({"wait_min": 0, "puff_s": 99, "hold_level": 90, "puff_level": float("nan"), "bogus": 1})
check("numbers are kept in range, junk is dropped",
      (c["wait_min"], c["puff_s"], c["puff_level"]) == (1, 10, 48) and not {"bogus", "hold_level"} & set(c), str(c))
check("strength snaps to a step, an old saved one too",
      [m.set({"puff_level": v})["puff_level"] for v in (1, 60, 101, 150, 250)] == [48, 64, 64, 144, 255])
check("the wait goes up to an hour", m.set({"wait_min": 999})["wait_min"] == 60)
check("auto-fog starts off", sl.FogMachine(engine()).cfg["auto"] is False)
check("the page is told about it", m.state()["auto"] is True)
out = sl.dmx_configure(dict(CFG, fog={"on": False}))
check("unticked in Devices: gone from the page", m.state() is None)
check("unticked: the button does nothing", m.hold("z", 99)["why"] == "none" and not out.fog(99, 1))
m, t = machine()
check("unticked: no auto puff", m.tick(t) is None)
out.stop()

print("\n%s" % ("ALL OK" if not FAILED else "%d FAILED: %s" % (len(FAILED), FAILED)))
sys.exit(1 if FAILED else 0)
