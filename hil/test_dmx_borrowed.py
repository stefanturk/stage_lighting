#!/usr/bin/env python3
"""The borrowed DMX fixtures (2026-11-02), bytes on the wire, no engine.

ADJ Mega Hex Par, 8-channel mode, at 260, 270, ...: colours split into R G B W A, UV only when
asked, dimmer full, shutter open (0-31 would be LEDs off), strobe-dark zeroes the colours, and
the Fixed pars stop below 260.

Chauvet Scorpion Dual RGB ILS at 400, 410, played by HeadMotion._tick_scorp from SCORP_LOOK:
shape / movement / colour / symmetry per scene, each laser by its Map place (Mirror, Ripple,
Sides, Alternate, Random), colour by the lights around it, per-laser limits, Pointing > Lasers,
the LASER button (on / boost), a finger or hot mic, Remap, the Lasers box, scorp_try.

    PYTHONDONTWRITEBYTECODE=1 python3 hil/test_dmx_borrowed.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._legacy_dmx import pin as _pin_legacy                 # noqa: E402
_pin_legacy(sl)   # layout-3 addresses: these tests are about behaviour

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
    check("tilt held inside the clean 32..96 stretch", sc.buf[405] == 96, sc.buf[405])
    nl = sl.DmxOutput({"backend": "null", "scorp": {"count": 2, "lasers": False}})
    nl.set_scorp(400, colour=54)
    check("Lasers box off: colour held 0", nl.buf[401] == 0)
    # Colour is a wheel CODE: easing it from cyan (118) to blue (70) swept magenta/yellow.
    eased = set(sc._ease)
    check("no Scorpion channel is eased (colour code must snap)",
          not any(st - 1 + k in eased for st in sc.scorp_starts for k in range(10)),
          sorted(i for i in eased if 399 <= i < 420))
    sc.set_scorp(400, colour=118)
    sc._out[401] = 118.0
    sc.set_scorp(400, colour=70)
    frame, _ = sc._eased(bytes(sc.buf), 0.02)
    check("one frame after cyan -> blue the wire already says blue", frame[401] == 70, frame[401])

    print("7. Scorpions by scene (SCORP_LOOK, symmetry by Map place)")
    HM = sl.HeadMotion
    A = sl.DmxOutput.SCORP_AIM_DMX
    TO = HM.SCORP_SIZE_RAW(HM.SCORP_BREATHE_TO)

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
        frac = 0.0
        light_map = []

        def _beat_index(self, beat_s):
            return self.beat

        def _beat_frac(self, beat_s):
            return self.frac

        def _cell(self, i):
            return (i, 0)

    def rig(n):
        """n Scorpions spread evenly across an 8-wide one-row Map (1 = the centre)."""
        d = sl.DmxOutput({"backend": "null", "scorp": {"count": n}})
        lm = ["x%d" % i for i in range(9)]
        spots = [4] if n == 1 else [round(8 * k / (n - 1)) for k in range(n)]
        for st, i in zip(d.scorp_starts, spots):
            lm[i] = "dmx:%d" % st
        return d, lm

    eng = Eng()
    hm = object.__new__(HM)
    hm.engine = eng
    hm.laser_held_t = None
    hm.scorp_try = None
    hm.scorp_limits, hm.scorp_point, hm.scorp_point_t = {}, None, 0.0
    hm._scorp_save_at = None
    blue = {"r": 0, "g": 0, "b": 255, "on": True}
    red = {"r": 255, "g": 0, "b": 0, "on": True}
    dark = {"r": 0, "g": 0, "b": 0, "on": False}
    sc, eng.light_map = rig(2)

    def tick(scene, lights=None, t=0.0, d=None):
        d = d or sc
        hm._scorp_save_at = None        # never write the real settings.json from a test
        eng.current = scene
        eng.virtual._lights = lights if lights is not None else [blue] * len(eng.light_map)
        hm._scorp_vote_t = -1e9
        for k in range(3):              # past the colour's hold time, same motion clock
            hm._tick_scorp(d, 1000.0 + k * 0.7)
            hm._scorp_vote_t = -1e9
        hm._tick_scorp(d, t)

    def ch(d, key):
        return [d.buf[st - 1 + sl.DmxOutput.SCORP_CH[key] - 1] for st in d.scorp_starts]

    def cols(d=None):
        return ch(d or sc, "colour")

    tick("ocean", t=0.0)
    check("Ocean: both lit, blue, sine waves, DMX mode", cols() == [70, 70]
          and ch(sc, "pattern") == [sl.DmxOutput.SCORP_PAT_DMX(16)] * 2 and sc.buf[399] == 0,
          (cols(), ch(sc, "pattern")))
    check("...Mirror: left at the top while right is at the bottom",
          ch(sc, "tilt") == [A(100), A(-100)], ch(sc, "tilt"))
    check("...pan always straight", ch(sc, "pan") == [64, 64], ch(sc, "pan"))
    tick("ocean", t=HM.SCORP_GLIDE_S / 4)
    check("...a steady glide: a quarter trip = halfway", ch(sc, "tilt") == [A(0), A(0)],
          ch(sc, "tilt"))
    tick("disco", t=0.0)
    check("Disco: on, multi program, dots, breathe, mirrored",
          cols() == [255, 255] and ch(sc, "zoom") == [0, TO]
          and ch(sc, "pattern") == [sl.DmxOutput.SCORP_PAT_DMX(30)] * 2, (cols(), ch(sc, "zoom")))
    tick("chase", t=0.0)
    check("Chase: LASER only = dark", cols() == [0, 0], cols())
    hm.laser_held = True
    tick("chase", t=0.0)
    check("...LASER held: on with its own look (match, long lines)", cols() == [70, 70]
          and ch(sc, "pattern") == [sl.DmxOutput.SCORP_PAT_DMX(22)] * 2, cols())
    tick("ocean", t=HM.SCORP_GLIDE_S / 8)
    check("LASER held in Ocean: boost = multi program, size moving too",
          cols() == [255, 255] and ch(sc, "zoom") != [0, 0], (cols(), ch(sc, "zoom")))
    tick("all", t=5.0)
    check("All with LASER: flat, full size, straight out",
          ch(sc, "tilt") == [64, 64] and ch(sc, "zoom") == [0, 0] and cols() == [70, 70])
    tick("checkers", t=0.0)
    a = cols()
    eng.beat = 1
    tick("checkers", t=0.0)
    check("Checkers (Alternate): neighbours take turns each bar",
          sorted(a) == [0, 70] and cols() == a[::-1], (a, cols()))
    eng.beat = 0
    hm.laser_held = False
    tick("fireworks", t=0.0)
    eng._fw_phase = 0.0
    tick("fireworks", t=0.0)
    z0 = ch(sc, "zoom")
    eng._fw_phase = 0.375
    tick("fireworks", t=0.0)
    zh = ch(sc, "zoom")
    eng._fw_phase = 0.8
    tick("fireworks", t=0.0)
    check("Fireworks: full size at the blast, shrinking, dark the last 25%",
          z0 == [0, 0] and zh == [TO // 2] * 2 and cols() == [0, 0], (z0, zh, cols()))
    # On the swivel lasers' and the AMKI's own laser turn (HeadMotion.TURNS, 2026-11-15): dark in
    # the light half, lit and growing from small across the turn, dark after it.
    lo, hi = HM.TURNS["heartbeat"][1], HM.TURNS["heartbeat"][2]
    eng.frac = 0.0
    tick("heartbeat", t=0.0)
    c_light = cols()
    eng.frac = lo
    tick("heartbeat", t=0.0)
    zs, c_open = ch(sc, "zoom"), cols()
    eng.frac = hi - 0.01
    tick("heartbeat", t=0.0)
    zb, c_end = ch(sc, "zoom"), cols()
    eng.frac = hi + 0.01
    tick("heartbeat", t=0.0)
    check("Heartbeat: Scorpions light on the swivel lasers' turn, small -> grows, then dark",
          c_light == [0, 0] and c_open == [70, 70] and zs == [TO, TO] and zb[0] < 0.1 * TO
          and c_end == [70, 70] and cols() == [0, 0], (c_light, c_open, zs, zb, c_end, cols()))
    eng.frac = 0.0
    zr = set()
    for i in range(20):
        tick("radar", t=i * 0.37)
        zr |= set(ch(sc, "zoom"))
    check("Radar: thin, between smallest and 20%",
          min(zr) >= HM.SCORP_SIZE_RAW(20) and max(zr) <= 127 and len(zr) > 3, sorted(zr))
    half = [red] * 4 + [dark] * 5
    tick("everywhereallatonce", half, t=0.0)
    check("Everywhere (Sides): lit only where its side is lit, in that colour",
          cols() == [38, 0], cols())
    tick("ocean", [red] * 4 + [blue] * 5, t=0.0)
    check("Match by area: red on the left, blue on the right", cols() == [38, 70], cols())
    rainbow = [{"r": r, "g": g, "b": b, "on": True} for r, g, b in
               ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0))] * 3
    tick("shift", rainbow[:9], t=0.0)
    check("a split vote is the laser's multi-colour", 22 in cols(), cols())
    tick("strobe", t=0.0)
    # Strobe's lasers run the unit's own multi-colour program now (the Scorpion style table in 05_head_motion.py says "multi": colour 255 with the program speed),
    # not one colour strobed by the speed knob.
    check("Strobe: lit, running the multi-colour program", cols() == [255, 255]
          and ch(sc, "strobe") == [HM.SCORP_PROGRAM_SPEED] * 2, (cols(), ch(sc, "strobe")))
    tr = set()
    apart = False
    for i in range(60):
        tick("stars", t=i * 3.1)
        tr |= set(ch(sc, "tilt"))
        if ch(sc, "tilt")[0] != ch(sc, "tilt")[1]:
            apart = True
    check("Random (Stars): always inside the range, the lasers don't line up",
          min(tr) >= 32 and max(tr) <= 96 and max(tr) - min(tr) > 50 and apart, sorted(tr))

    d4, eng.light_map = rig(4)
    tick("subdivide", t=0.0, d=d4)
    want = [int(round(TO * (1 - HM._tri(k / 4.0)))) for k in range(4)]
    check("Ripple with 4: a quarter cycle apart, left to right", ch(d4, "zoom") == want,
          (ch(d4, "zoom"), want))
    hm.laser_held = True
    tick("chase", t=0.0, d=d4)
    want = [int(round(TO * (1 - HM._tri(k / 8.0)))) for k in range(4)]
    check("Soft ripple (Dark row): an eighth apart", ch(d4, "zoom") == want, ch(d4, "zoom"))
    hm.laser_held = False
    d1, eng.light_map = rig(1)
    tick("ocean", t=0.0, d=d1)
    check("one laser in the centre: Mirror plays phase 0", ch(d1, "tilt") == [A(100)])
    tick("everywhereallatonce", [dark] * 3 + [red] * 3 + [dark] * 3, t=0.0, d=d1)
    check("...Sides with a centre laser follows the middle lights", cols(d1) == [38], cols(d1))
    tick("checkers", t=0.0, d=d1)
    hm.laser_held = True
    tick("checkers", t=0.0, d=d1)
    check("...Alternate with one laser just stays on", cols(d1) == [70], cols(d1))
    hm.laser_held = False

    sc, eng.light_map = rig(2)
    hm.set_scorp_limit(400, "hi", 50)
    hm.set_scorp_limit(400, "lo", 0)
    hi, lo = hm.scorp_limits_of(400)
    hm.set_scorp_limit(400, "hi", -40)
    check("limits: highest can't go below lowest", hm.scorp_limits_of(400) == (0.0, 0.0),
          hm.scorp_limits_of(400))
    hm.set_scorp_limit(400, "hi", 50)
    tl = set()
    for i in range(30):
        tick("ocean", t=i * 0.9)
        tl.add(ch(sc, "tilt")[0])
    check("...the left laser glides only between its own limits", (hi, lo) == (50.0, 0.0)
          and min(tl) == A(50) and max(tl) == A(0), sorted(tl))
    check("Straight defaults to 0, not the middle of the limits", hm.scorp_straight_of(400) == 0.0)
    hm.set_scorp_limit(400, "straight", 20)
    tick("all", t=0.0)
    check("...set on its own, it's where Breathe / pulses / Flat sit; limits leave it alone",
          hm.scorp_limits_of(400) == (50.0, 0.0) and hm.scorp_straight_of(400) == 20.0, 
          hm.scorp_limits[str(400)])
    hm.set_scorp_limit(400, "hi", 10)
    check("...a limit moved past it keeps it inside", hm.scorp_straight_of(400) == 10.0)
    hm.set_scorp_limit(400, "hi", 50)
    hm.scorp_point, hm.scorp_point_t = {"laser": 410, "limit": "lo"}, sl.time.monotonic()
    hm.set_scorp_limit(410, "lo", -60)
    tick("chase", t=0.0)
    check("Pointing > Lasers: the picked laser lit at its limit, the other plays on (dark)",
          cols() == [0, 70] and ch(sc, "tilt")[1] == A(-60), (cols(), ch(sc, "tilt")))
    st = hm.scorp_state(sc)
    check("...state lists the lasers left to right with their limits",
          [x["label"] for x in st["lasers"]] == ["Left", "Right"]
          and st["limits"]["410"] == [100.0, -60.0, 0.0] and st["point"]["laser"] == 410, st)
    hm.scorp_point_t -= 11.0
    tick("chase", t=0.0)
    check("...quiet 10 s: handed back to the scene", cols() == [0, 0], cols())
    hm.scorp_limits = {}
    eng._mapping_active, eng._mapping_scorp = True, 400
    tick("ocean", t=0.0)
    check("Remap: only the one being placed shows", cols() == [22, 0], cols())
    eng._mapping_active = False
    eng.light_map = ["dmx:100", "dmx:400", "dmx:410"]
    eng._ui_highlight = {2}
    tick("chase", [blue] * 3, t=0.0)
    check("finger on the 2nd: only it lights, even in a LASER-only scene", cols() == [0, 70],
          cols())
    check("...and Map rings it green", hm.scorp_lit == {410}, hm.scorp_lit)
    eng._ui_highlight = set()
    tick("chase", [blue] * 3, t=0.0)
    check("...lift the finger: off", cols() == [0, 0] and not hm.scorp_lit, cols())
    ng = sl.DmxOutput({"backend": "null", "scorp": {"count": 2, "glide": False}})
    tg = set()
    for i in range(10):
        tick("ocean", [blue] * 3, t=i * 1.3, d=ng)
        tg |= set(ch(ng, "tilt"))
    check("Up/down box off: Ocean stays level at straight out", tg == {64} and cols(ng) == [70, 70],
          (sorted(tg), cols(ng)))
    nl2 = sl.DmxOutput({"backend": "null", "scorp": {"count": 2, "lasers": False}})
    tick("ocean", [blue] * 3, t=0.0, d=nl2)
    check("Lasers box off: dark in Ocean", cols(nl2) == [0, 0])
    mf = sl.DmxOutput({"backend": "null", "scorp": {"count": 2}})
    f = mf._strobe_masked(bytes(sc.buf))
    check("strobe-dark (held scene button) turns them off", f[401] == 0 and f[411] == 0)

    hm.scorp_try = {"pattern": 20, "colour": 54, "tilt": 120, "zoom": 40}
    tick("chase", t=0.0)
    check("scorp_try: held as sent, in any scene, tilt not clamped, pan middle",
          cols() == [54, 54] and sc.buf[400] == 19 * 8 + 4 and sc.buf[405] == 120
          and sc.buf[403] == 40 and sc.buf[404] == 64, list(sc.buf[399:409]))
    check("aim translator: +100 up = 32, 0 straight = 64, -100 down = 96, clamped",
          (A(100), A(0), A(-100), A(250), A(50)) == (32, 64, 96, 32, 48))
    hm.scorp_try = {"pattern": 22, "colour": 54, "up": 50, "side": -100}
    tick("chase", t=0.0)
    check("scorp_try up/side go through the translator",
          sc.buf[405] == 48 and sc.buf[404] == 96, list(sc.buf[399:409]))
    hm.scorp_try = None
    tick("chase", t=0.0)
    check("...cleared: back to the scene (Chase dark)", cols() == [0, 0], cols())
    bad = [k for k in HM.SCORP_LOOK if k not in sl.SceneEngine.SCENE_NAMES]
    check("every SCORP_LOOK scene is a real scene id", not bad, bad)
    miss = sorted(sl.SceneEngine.SCENE_NAMES - set(HM.SCORP_LOOK))
    check("...and every scene has a look", not miss, miss)
    bad = [k for k, v in HM.SCORP_LOOK.items() if v[1] not in HM.SCORP_SHAPES]
    check("...with a known shape", not bad, bad)

    # 8. Map outlines by kind of light
    class _D:
        amki_start = 85
        scorp_starts, hex_starts, head_starts = [400], [260], [10]
        def is_scorp(self, x): return x in self.scorp_starts
        def is_hex(self, x): return x in self.hex_starts
        def is_fog(self, x): return False
        def is_head(self, x): return x in self.head_starts
    class _E:
        light_map = ["1.2.3.4", "dmx:85", "dmx:400", "dmx:260", "dmx:10", "dmx:100"]
    keep = sl.dmx_output
    sl.dmx_output = lambda: _D()
    try:
        shp = sl._light_shapes(_E())
    finally:
        sl.dmx_output = keep
    check("Map outlines: Background pentagon, Scorpion star, Hex hexagon, Fixed rounded, rest round",
          shp == {"1": "pentagon", "2": "star", "3": "hexagon", "5": "rounded"}, shp)

    # 9. An `opening` with `half` (Lightsabers until 2026-12-27): both swivels swing together first, then a half lap apart
    lh = object.__new__(HM)
    lh.spec, lh.scene, lh.glide_t0, lh._cycle_s, lh._aim_most = dict(
        block="spin", kind="reset", team="mirror", sync=True, half=True, reverse=True, beats=6, opening=1,
        pan=HM.MAX_PAN_DEG, lean=(60, 88), mode="rise"), "lightsabers", 100.0, 4.0, 0.0

    def lpose(k, now, ph):
        lh.phase = ph
        return lh._spin(lh.spec, k, 2, 1 if k == 0 else -1, "x", 0.0, now, 0.5)
    a, b = lpose(0, 103.0, 1.3), lpose(1, 103.0, 1.3)
    check("Lightsabers opening: both heads on the same lap (mirrored pans, same beam)",
          abs(a[0] + b[0]) < 1e-6 and a[2] == b[2] and lh.opening_now(103.0), (a, b))
    a, b = lpose(0, 120.0, 5.3), lpose(1, 120.0, 5.3)
    check("...after it: a half lap apart (one lit, one dark)",
          not lh.opening_now(120.0) and a[2] != b[2], (a, b))
    check("...the offset eases in over the lap after the opening",
          0.0 < lh._opening_left(lh.spec, 107.0) < 1.0, lh._opening_left(lh.spec, 107.0))

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.exit(0 if not FAILED else 1)


if __name__ == "__main__":
    main()
