#!/usr/bin/env python3
"""An address that isn't a par's must not be painted like one (a switched-off Scorpion on Map used
to get mode=255 and a colour, i.e. its own auto show with the laser on).

    PYTHONDONTWRITEBYTECODE=1 python3 hil/test_dmx_orphan.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-60s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    d = sl.DmxOutput({"backend": "null", "count": 3, "gamma": 1.0})
    before = bytes(d.buf)
    d.set_rgb(400, 255, 255, 255)           # a Scorpion's address with no Scorpion configured
    d.set_rgb(15, 255, 255, 255)           # between two pars
    d.set_rgb(40, 255, 255, 255)           # one past the last par
    check("strangers write nothing", bytes(d.buf) == before)
    d.set_rgb(20, 10, 20, 30)
    check("a real par still paints (dimmer 255, RGB on 2-4)",
          list(d.buf[19:23]) == [255, 10, 20, 30], list(d.buf[19:23]))
    print("FAILED: %s" % FAILED if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
