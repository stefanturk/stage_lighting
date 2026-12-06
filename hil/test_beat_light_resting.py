#!/usr/bin/env python3
"""Beat Light leaves a scene's dark background alone and flashes only its hero pixel.

Sparkle, Fireworks and Chase sit almost entirely dark with one bright thing moving through
them. Before this, a beat flashed EVERY pixel, background included — the whole stage strobed
and buried the very spark the flash was meant to pick out. _bri_apply now labels a pixel
`resting` when it is that dark background AND the scene is one of PULSE_HERO_SCENES, and each
of the three output paths (sim driver, real bulb driver, strip worker) skips the flash for it.

Pulse/"Dim" is deliberately NOT in that set: it is one breathing whole-device color with no
hero pixel to single out, so it keeps flashing its floor in sync exactly as before.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_beat_light_resting.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Eng(object):
    """Just enough SceneEngine to run the real _bri_apply — same shape as the one in
    test_bri_lut_parity.py, which is the file that pins the arithmetic itself."""
    BRI_REF_MIN = sl.SceneEngine.BRI_REF_MIN
    STRIP_REF_MIN = sl.SceneEngine.STRIP_REF_MIN
    STRIP_MIN_GAIN = sl.SceneEngine.STRIP_MIN_GAIN
    DARK_REST_SCENES = sl.SceneEngine.DARK_REST_SCENES
    PULSE_HERO_SCENES = sl.SceneEngine.PULSE_HERO_SCENES
    DARK_REST_MIN = sl.SceneEngine.DARK_REST_MIN
    _bri_apply = sl.SceneEngine._bri_apply
    _dark_rest_rgb = sl.SceneEngine._dark_rest_rgb
    _rest_rgb = sl.SceneEngine._rest_rgb
    STRIP_BLACK_GAP_SCENES = sl.SceneEngine.STRIP_BLACK_GAP_SCENES
    _bri_new_v_table = sl.SceneEngine._bri_new_v_table

    def __init__(self, scene):
        self.current = scene
        self.bri_min_strip, self.bri_max_strip = 0.0, 0.43
        self.bri_min_bulb, self.bri_max_bulb = 0.0, 0.87
        self.live_color = (0, 68, 255)
        self._bri_tbl = {}
        self._breathe_cache = None


def _eng(scene):
    return _Eng(scene)


class _HeldEng(_Eng):
    """_Eng plus the few attributes the REAL _set_light touches, so the held path can run.

    Deliberately built on the real method (`_set_light = sl.SceneEngine._set_light`) rather than
    a copy: the bug this covers was a branch in that method leaving a variable unbound, which a
    reimplementation would not have reproduced."""
    _set_light = sl.SceneEngine._set_light
    _highlight_blend = sl.SceneEngine._highlight_blend
    _highlight_color = sl.SceneEngine._highlight_color
    HIGHLIGHT_BULB_WARM_WHITE = sl.SceneEngine.HIGHLIGHT_BULB_WARM_WHITE
    COOL_WHITE_RGB = sl.SceneEngine.COOL_WHITE_RGB
    _warm_white = sl.SceneEngine._warm_white
    _front_white_live = lambda self: False     # Front White off: not what this covers
    _warm_hold = sl.SceneEngine._warm_hold

    def __init__(self, scene):
        _Eng.__init__(self, scene)
        self.light_map = ["10.0.0.1"]
        self.real = True
        self._highlight = {0}          # index 0 is being held
        self._highlight_fade = {}
        self._strip_indices = set()    # a plain bulb, so it takes the _dispatch_real path
        self._bulb_string_indices = set()
        self._strip_roll = set()
        self._highlight_ease = {}
        self._last_frame_t = 0.0
        self.white_warmth = 1.0
        self.dispatched = []
        self.virtual = self

    # stubs for the collaborators _set_light calls
    def set_light(self, *a, **k):
        pass

    def _mic_boost(self, index):
        return 0.0

    def _note_fill_raw(self, *a, **k):
        pass

    def _dispatch_real(self, index, r, g, b, on, force=False, resting=False):
        self.dispatched.append((index, resting))


def _held_light_engine():
    return _HeldEng("sparkle")


def main():
    print("_bri_apply labels the dark background, and only in the right scenes")
    for scene in ("sparkle", "fireworks", "chase"):
        e = _eng(scene)
        out = e._bri_apply(0, 0, 0, False, strip=True)
        check("%s's dark background is marked resting" % scene, out[4] is True, str(out))
        lit = e._bri_apply(255, 255, 255, True, strip=True)
        check("%s's hero pixel is NOT" % scene, lit[4] is False, str(lit))

    e = _eng("pulse")
    out = e._bri_apply(0, 0, 0, False, strip=True)
    check("pulse/Dim is never marked, so it still flashes in sync", out[4] is False,
          "one breathing color, no hero pixel to single out")
    check("...but it still gets the dark-rest floor it had before",
          bool(out[0] or out[1] or out[2]), str(out[:3]))

    e = _eng("disco")
    check("a scene with no dark rest at all reports False",
          e._bri_apply(0, 0, 0, False, strip=True)[4] is False)

    print("the simulator's driver skips a resting light")
    d = sl.VirtualDriver(4)
    d.set_light(0, 100, 100, 100, True, resting=False)
    d.set_light(1, 100, 100, 100, True, resting=True)
    d.pulse_blend = 0.0                 # full flash
    st = d.state()
    check("the hero light is boosted", st[0]["r"] > 100, "%d" % st[0]["r"])
    check("the resting light is untouched", st[1]["r"] == 100, "%d" % st[1]["r"])
    d.set_all(50, 50, 50, True)
    check("a whole-fleet write clears every rest flag", not any(d._resting))

    print("the real bulb driver skips a resting bulb")
    g = sl.GoveeDriver.__new__(sl.GoveeDriver)
    g._ips = ["10.0.0.1", "10.0.0.2"]
    g._last, g._last_t, g._last_true, g._resting = {}, {}, {}, {}
    g.pulse_blend, g.pulse_cap, g.pulse_tint = 0.0, 5.0, None
    g.min_send_s = 0.0
    sent = []
    g._pkt = lambda r, gg, b: (r, gg, b)
    g._sock = None
    real_send = sl._sendto_safe
    sl._sendto_safe = lambda sock, msg, ip, port, tag: (sent.append((ip, msg)), True)[1]
    try:
        g._resting["10.0.0.1"] = False
        g._send_ip("10.0.0.1", 100, 100, 100, True)
        g._resting["10.0.0.2"] = True
        g._send_ip("10.0.0.2", 100, 100, 100, True)
    finally:
        sl._sendto_safe = real_send
    by_ip = dict(sent)
    check("the hero bulb is boosted", by_ip["10.0.0.1"][0] > 100, str(by_ip["10.0.0.1"]))
    check("the resting bulb gets its true color", by_ip["10.0.0.2"] == (100, 100, 100),
          str(by_ip["10.0.0.2"]))

    print("the strip worker skips a resting segment")
    # Driven through the REAL StripDriver.frame() rather than a copy of its blend expression --
    # a copy would only prove this test agrees with itself. The wire bytes are read back out of
    # what frame() decided to transmit.
    import threading
    drv = sw.StripDriver.__new__(sw.StripDriver)
    drv._rest, drv._razer_t, drv._last_wire = {}, {}, {}
    drv._last_frame, drv._last_fill, drv._last_fill_wire, drv._last_t = {}, {}, {}, {}
    drv._lock = threading.Lock()
    drv._sock = None
    drv.pulse_blend, drv.pulse_cap, drv.pulse_tint = 0.0, 5.0, None
    drv.KEEPALIVE_S = 1.0
    IP = "10.0.0.9"
    drv._razer_t[IP] = 0.0              # already armed: skip the wake ritual
    drv.set_rest(IP, [False, True, False])
    drv._send_razer = lambda ip, pt: True
    drv.frame_packet = lambda cols: bytes(c for rgb in cols for c in rgb)
    drv.frame(IP, [(100, 100, 100)] * 3, force=True)
    wire = drv._last_wire[IP]
    check("segment 0 (hero) is boosted", wire[0][0] > 100, str(wire[0]))
    check("segment 1 (resting) is untouched", wire[1] == (100, 100, 100), str(wire[1]))
    check("segment 2 (hero) is boosted", wire[2][0] > 100, str(wire[2]))
    check("the TRUE target is still recorded unboosted",
          drv._last_frame[IP] == [(100, 100, 100)] * 3,
          "a reassert must re-derive from the real color, not from a boosted one")

    print("the mask survives the shared-memory bus")
    import tempfile
    path = os.path.join(tempfile.mkdtemp(), "bus")
    bus = sw.StripBus(path, create=True)
    slot = bus.attach("10.0.0.9", 4)
    bus.write_rest(slot, 2, True)
    check("one segment set, read back", bus.read_rest(slot, 4) == [False, True, False, False],
          str(bus.read_rest(slot, 4)))
    bus.write_rest_all(slot, False, 4)
    check("cleared in bulk", bus.read_rest(slot, 4) == [False] * 4)

    print("a HELD or mic-lit light still dispatches — it is never a rest pixel")
    # Regression, 2026-09-13. _set_light has two branches into _bri_apply and only the second
    # one bound the `resting` flag, while the non-strip dispatch below passes it unconditionally.
    # So touching any bulb raised UnboundLocalError and killed the whole HTTP request. It never
    # showed up in this file's other checks because they all stub _set_light out; this one drives
    # the real method. Found in the sim log, not by a test — hence this one.
    eng = _held_light_engine()
    try:
        eng._set_light(0, 10, 20, 30, True)
        ok, why = True, ""
    except Exception as exc:
        ok, why = False, "%s: %s" % (type(exc).__name__, exc)
    check("holding a bulb does not raise", ok, why)
    check("and the held bulb is dispatched as NOT resting",
          eng.dispatched and eng.dispatched[-1][1] is False,
          "dispatched %s" % (eng.dispatched[-1:],))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
