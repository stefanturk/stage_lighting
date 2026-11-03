#!/usr/bin/env python3
"""The borrowed DMX fixtures (2026-11-02), bytes on the wire, no engine.

ADJ Mega Hex Par, 8-channel mode, at 260, 270, ...: colours split into R G B W A, UV only when
asked, dimmer full, shutter open (0-31 would be LEDs off), strobe-dark zeroes the colours, and
the Fixed pars stop below 260.

    PYTHONDONTWRITEBYTECODE=1 python3 hil/test_dmx_borrowed.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def hexch(d, st):
    return list(d.buf[st - 1:st - 1 + sl.DmxOutput.HEX_FOOTPRINT])


def main():
    print("1. Hex Par addresses and the pars' ceiling")
    d = sl.DmxOutput({"backend": "null", "count": 6, "gamma": 1.0, "hex": {"count": 4}})
    check("Hex Pars at 260, 270, 280, 290", d.hex_starts == [260, 270, 280, 290], d.hex_starts)
    check("Map offers them after the pars",
          d.addresses()[-4:] == ["dmx:260", "dmx:270", "dmx:280", "dmx:290"], d.addresses())
    check("16 Fixed pars fit below them", d.max_count() == 16, d.max_count())
    off = sl.DmxOutput({"backend": "null", "hex": {"count": 4, "on": False}})
    check("...and still 16 with the Hex Pars off", off.max_count() == 16 and not off.hex_starts)

    print("2. Hex Par colours")
    d.set_rgb(260, 255, 255, 255)
    check("white: the white LED alone, dimmer 255, shutter open",
          hexch(d, 260) == [0, 0, 0, 255, 0, 0, 255, 48], hexch(d, 260))
    d.set_rgb(260, 255, 128, 0)
    c = hexch(d, 260)
    check("orange: amber plus red, no green/blue/white",
          c[4] > 0 and c[0] > 0 and c[1] == 0 and c[2] == 0 and c[3] == 0, c)
    d.set_rgb(260, 0, 0, 255)
    check("blue: blue alone", hexch(d, 260)[:6] == [0, 0, 255, 0, 0, 0], hexch(d, 260))
    d.set_rgb(260, 0, 0, 0)
    check("black: all colours 0, shutter still open",
          hexch(d, 260)[:6] == [0] * 6 and hexch(d, 260)[7] == 48, hexch(d, 260))

    print("3. Blacklight")
    d.set_hex_uv(255)
    check("UV on every Hex Par", all(d.buf[s - 1 + 5] == 255 for s in d.hex_starts))
    d.set_rgb(270, 10, 20, 30)
    check("...and a repaint keeps it", d.buf[270 - 1 + 5] == 255)
    nouv = sl.DmxOutput({"backend": "null", "hex": {"count": 2, "uv": False}})
    nouv.set_hex_uv(255)
    check("Blacklight box off: UV held 0", all(nouv.buf[s - 1 + 5] == 0 for s in nouv.hex_starts))

    print("4. Strobe dark (held scene button)")
    d.set_rgb(260, 255, 0, 0)
    f = d._strobe_masked(bytes(d.buf))
    check("colours and UV dark, dimmer/shutter kept",
          list(f[259:265]) == [0] * 6 and f[265] == 255 and f[266] == 48, list(f[259:267]))

    print("5. Nickname and brightness kind")
    check("Remap names them DMX Hex Par", d.is_hex(260) and not d.is_hex(100))

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.exit(0 if not FAILED else 1)


if __name__ == "__main__":
    main()
