#!/usr/bin/env python3
"""Channel audition (2026-12-26): DmxOutput.try_channels holds a free channel for a short time, then
lets go by itself; it refuses channels a configured light owns; it never holds longer than 3 s.

    python3 hil/test_dmx_try.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


d = sl.DmxOutput({"backend": "null", "count": 2, "heads": {"count": 2}})
try:
    r = d.try_channels({"441": 255}, 0.3)
    check("free channel is held", d.buf[440] == 255 and r["held"] == [441], str(r))
    time.sleep(0.6)
    check("and lets go by itself", d.buf[440] == 0)
    own = d.par_start(0)
    r = d.try_channels({str(own): 200, "441": 9}, 0.2)
    check("a par's channel is refused", d.buf[own - 1] != 200 and r["refused"] == [own], str(r))
    check("the free one beside it still works", d.buf[440] == 9)
    time.sleep(0.5)
    r = d.try_channels({"442": 255}, 99)
    check("hold time is capped at 3 s", r["secs"] == 3.0, str(r["secs"]))
    d.buf[441] = 0
    r = d.try_channels({"0": 1, "513": 1}, 0.2)
    check("out-of-range channels are refused", sorted(r["refused"]) == [0, 513] and not r["held"], str(r))
    r = d.try_channels({"441": 255, "440": 255}, 0.2, keep=True)
    time.sleep(0.5)
    check("keep holds channel 441", d.buf[440] == 255 and r["kept"] == [441], str(r))
    check("but never the fog channel (440)", d.buf[439] == 0, str(d.buf[439]))
    r = d.try_channels({}, clear=True)
    check("clear lets everything go", d.buf[440] == 0 and r["kept"] == [], str(r))
finally:
    d.stop()
print("\n%s" % ("ALL OK" if not FAILED else "FAILED: %s" % FAILED))
sys.exit(1 if FAILED else 0)
