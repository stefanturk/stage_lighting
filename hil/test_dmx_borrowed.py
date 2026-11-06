#!/usr/bin/env python3
"""The borrowed DMX fixtures (2026-11-02), bytes on the wire, no engine.

ADJ Mega Hex Par, 8-channel mode, at 260, 270, ...: colours split into R G B W A, UV only when
asked, dimmer full, shutter open (0-31 would be LEDs off), strobe-dark zeroes the colours, and
the Fixed pars stop below 260.

Chauvet Scorpion Dual RGB ILS at 400, 410, played by HeadMotion._tick_scorp: mode held at DMX,
colour by the lights' vote (0 = laser off), off in scenes with no feel (Disco), one at a time
in Lightsabers, strobing in Strobe, the LASER button and the Lasers box, tilt kept in its window.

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

    print("6. Scorpion addresses and channels")
    sc = sl.DmxOutput({"backend": "null", "count": 6, "scorp": {"count": 2}, "hex": {"count": 4}})
    check("Scorpions at 400, 410", sc.scorp_starts == [400, 410], sc.scorp_starts)
    check("on Map, last", sc.addresses()[-2:] == ["dmx:400", "dmx:410"], sc.addresses())
    before = bytes(sc.buf[399:420])
    sc.set_rgb(400, 255, 0, 0)
    check("a scene pixel never writes over its channels", bytes(sc.buf[399:420]) == before)
    check("primed dark, tilt at home", sc.buf[401] == 0 and sc.buf[405] == 64)
    sc.set_scorp(400, tilt=127)
    check("tilt held inside the aim window", sc.buf[405] == 64 + 12, sc.buf[405])
    nl = sl.DmxOutput({"backend": "null", "scorp": {"count": 2, "lasers": False}})
    nl.set_scorp(400, colour=54)
    check("Lasers box off: colour held 0", nl.buf[401] == 0)

    print("7. Scorpions by scene")

    class Tap:
        beat_seconds = 0.5

    class Virt:
        _lights = []

    class Eng:
        current = "ocean"
        scene_speeds = {}
        tap = Tap()
        virtual = Virt()
        beat = 0

        def _beat_index(self, beat_s):
            return self.beat

    eng = Eng()
    hm = object.__new__(sl.HeadMotion)
    hm.engine = eng
    hm.laser_held_t = None
    hm._scorp_col, hm._scorp_want, hm._scorp_vote_t = "multi", ("multi", 0.0), 0.0
    blue = {"r": 0, "g": 0, "b": 255, "on": True}

    def tick(scene, lights=None, t=0.0):
        eng.current = scene
        eng.virtual._lights = lights if lights is not None else [blue] * 6
        for k in range(3):              # past the vote's hold time
            hm._tick_scorp(sc, t + k * 0.7)

    def cols():
        return [sc.buf[st - 1 + 2] for st in sc.scorp_starts]

    tick("ocean", t=10.0)
    check("Ocean: both lit, blue, zigzag, DMX mode",
          cols() == [70, 70] and sc.buf[400] == (16 - 1) * 8 + 4 and sc.buf[399] == 0,
          (cols(), sc.buf[400]))
    tick("disco", t=20.0)
    check("Disco: off", cols() == [0, 0], cols())
    tick("lightsabers", t=30.0)
    check("Lightsabers: one at a time", sorted(cols()) == [0, 70], cols())
    eng.beat = 1
    tick("lightsabers", t=31.0)
    a = cols()
    eng.beat = 2
    tick("lightsabers", t=32.0)
    check("...and they take turns", a != cols() and sorted(cols()) == [0, 70], (a, cols()))
    tick("radar", t=40.0)
    check("Radar (toned down): the first one only", cols() == [70, 0], cols())
    rainbow = [{"r": r, "g": g, "b": b, "on": True}
               for r, g, b in ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0))]
    tick("rainbow", rainbow, t=50.0)
    check("Rainbow: a split vote is the laser's multi-colour", cols() == [22, 22], cols())
    tick("strobe", t=60.0)
    check("Strobe: lit and strobing", cols() == [70, 70] and sc.buf[402] > 4, sc.buf[402])
    hm.laser_held_t = sl.time.monotonic()
    tick("disco", t=70.0)
    check("LASER button held: on even in Disco", cols() == [70, 70], cols())
    hm.laser_held_t = None
    eng.light_map = ["dmx:100", "dmx:400", "dmx:410"]
    eng._ui_highlight = {2}
    tick("disco", t=75.0)
    check("finger on the 2nd: only it lights, even in Disco", cols() == [0, 70], cols())
    check("...and Map rings it green", hm.scorp_lit == {410}, hm.scorp_lit)
    eng._ui_highlight = set()
    tick("disco", t=76.0)
    check("...lift the finger: off", cols() == [0, 0] and not hm.scorp_lit, cols())
    eng._mic_held = {1}
    tick("disco", t=76.5)
    check("a hot mic on the 1st lights it like a finger", cols() == [70, 0], cols())
    eng._mic_held = set()
    eng._mapping_active, eng._mapping_scorp = True, 400
    tick("ocean", t=77.0)
    check("Remap: only the one being placed shows", cols() == [22, 0], cols())
    eng._mapping_active = False
    nl2 = sl.DmxOutput({"backend": "null", "scorp": {"count": 2, "lasers": False}})
    eng.current = "ocean"
    hm._tick_scorp(nl2, 80.0)
    check("Lasers box off: dark in Ocean", [nl2.buf[401], nl2.buf[411]] == [0, 0])
    mf = sl.DmxOutput({"backend": "null", "scorp": {"count": 2}})
    f = mf._strobe_masked(bytes(sc.buf))
    check("strobe-dark (held scene button) turns them off", f[401] == 0 and f[411] == 0)
    hm.scorp_try = {"pattern": 20, "colour": 54, "tilt": 120, "zoom": 40}
    tick("disco", t=90.0)
    check("scorp_try: held as sent, even in Disco, tilt not clamped, pan middle",
          cols() == [54, 54] and sc.buf[400] == 19 * 8 + 4 and sc.buf[405] == 120
          and sc.buf[403] == 40 and sc.buf[404] == 64, list(sc.buf[399:409]))
    A = sl.DmxOutput.SCORP_AIM_DMX
    check("aim translator: +100 up = 32, 0 straight = 64, -100 down = 96, clamped",
          (A(100), A(0), A(-100), A(250), A(50)) == (32, 64, 96, 32, 48))
    hm.scorp_try = {"pattern": 22, "colour": 54, "up": 50, "side": -100}
    tick("disco", t=90.5)
    check("scorp_try up/side go through the translator",
          sc.buf[405] == 48 and sc.buf[404] == 96, list(sc.buf[399:409]))
    hm.scorp_try = {"pattern": 22, "colour": 70, "each": [{}, {"colour": 38}], "zoom_wave": 8}
    tick("disco", t=90.7)
    z = (sc.buf[403], sc.buf[413])
    check("scorp_try each: per-unit colour; zoom_wave: the two opposite",
          cols() == [70, 38] and abs(z[0] + z[1] - 127) <= 1, (cols(), z))
    hm.scorp_try = {"pattern": 22, "colour": 255, "up_wave": 20}
    tick("disco", t=90.8)
    check("scorp_try up_wave stays inside the clean 32..96 aim", 32 <= sc.buf[405] <= 96,
          sc.buf[405])
    hm.scorp_try = None
    tick("disco", t=91.0)
    check("...cleared: back to the scene (Disco off)", cols() == [0, 0], cols())
    bad = [k for k in sl.HeadMotion.SCORP_FEEL if k not in sl.SceneEngine.SCENE_NAMES]
    check("every SCORP_FEEL scene is a real scene id", not bad, bad)

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.exit(0 if not FAILED else 1)


if __name__ == "__main__":
    main()
