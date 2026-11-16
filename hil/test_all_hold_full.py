#!/usr/bin/env python3
"""Holding All = full brightness (2026-11-15): _all_rgb scales the hue so its top channel is 255
while _all_full is set; the flag is raised by a held /scene/all or the tap chase on All, and
dropped by the next /scene, tapchase_stop.

    PYTHONDONTWRITEBYTECODE=1 python3 hil/test_all_hold_full.py
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._src import stage_source                                  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class E(object):
    _all_full = False
    _all_rgb = sl.SceneEngine._all_rgb
    _hold_strobe = None
    _tm_tapchase = None
    _tapchase_active = False
    current = "all"


def main():
    e = E()
    check("not held: colour untouched", e._all_rgb((0, 0, 139)) == (0, 0, 139))
    e._all_full = True
    check("held: dark blue goes to full blue", e._all_rgb((0, 0, 139)) == (0, 0, 255), e._all_rgb((0, 0, 139)))
    check("held: hue kept (orange-ish 200,100,0)", e._all_rgb((200, 100, 0)) == (255, 127, 0), e._all_rgb((200, 100, 0)))
    check("held: already full stays", e._all_rgb((255, 40, 0)) == (255, 40, 0))
    check("held: black stays black", e._all_rgb((0, 0, 0)) == (0, 0, 0))
    src = stage_source()
    check("server: held /scene/all raises the flag, any other /scene clears it",
          '_all_full = bool("held=1" in query and name == "all")' in src)
    check("tap chase on All raises it, stop clears it",
          '_all_full = self.current == "all"' in src and src.count("self._all_full = False") >= 2)
    check("the All scene paints through _all_rgb (entry + maintenance loop)",
          src.count("_all_rgb(") >= 3)
    print("FAILED: %s" % FAILED if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
