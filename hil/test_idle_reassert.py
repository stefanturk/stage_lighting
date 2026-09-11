#!/usr/bin/env python3
"""A bulb that misses a write during a static scene must not stay wrong forever.

This is the test for the 2026-09-08 "two lights stuck green" bug, and for the whole class the
user has hit more than once. The mechanism is not a race in the usual sense — it is an
assumption: dirty-tracking treats a SENT packet as an ARRIVED packet. That is safe while frames
keep coming (the next one corrects any loss) and unsafe the moment a scene goes static, because
then there is no next frame. Off is static, so the window is not milliseconds — it is as long as
the room stays quiet. Measured live: 1939 seconds of silent Off with zero packets sent, the
engine and the driver both certain the rig was black, two bulbs physically green.

Govee bulbs drop off wifi and rejoin on their own (twice on the day this was found), so "the
bulb was not on the air for one write" is a normal event, not an exotic one.

The wire is faked at exactly one point — _sendto_safe — so everything above it, the dirty check,
the rate cap, the keepalive and the reassert loop, is the real code.

    python3 hil/test_idle_reassert.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

BULB = "10.98.0.1"
STRIP = "10.98.0.9"


class _Wire(object):
    """Records what reaches each ip, and can black-hole one of them (a bulb off the air)."""

    def __init__(self):
        self.sent = {}
        self.deaf = set()

    def install(self):
        def fake(sock, pkt, ip, port, what):
            if ip in self.deaf:
                return True          # the send SUCCEEDS locally — UDP never tells us otherwise.
            self.sent.setdefault(ip, []).append(pkt)
            return True
        self._real = sl._sendto_safe
        sl._sendto_safe = fake

    def restore(self):
        sl._sendto_safe = self._real

    def count(self, ip):
        return len(self.sent.get(ip, []))


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-52s %s" % ("ok" if ok else "FAIL", name, detail))

    wire = _Wire()
    wire.install()
    try:
        drv = sl.GoveeDriver([BULB, STRIP])

        print("the failure, reproduced")
        drv.set_light(0, 0, 255, 0, True, force=True)          # green: the scene before Off
        check("bulb took the green write", wire.count(BULB) == 1)

        wire.deaf.add(BULB)                                    # bulb drops off wifi
        drv.set_light(0, 0, 0, 0, on=False, force=True)        # Off transition, double-written
        drv.set_light(0, 0, 0, 0, on=False, force=True)
        wire.deaf.discard(BULB)                                # bulb rejoins, still green
        before = wire.count(BULB)

        # A static scene now sends nothing at all. Without the idle reassert the driver is
        # certain this bulb is black and will never speak to it again.
        for _ in range(20):
            drv.set_light(0, 0, 0, 0, on=False)                # unforced, as a repaint would be
        check("dirty-tracking suppresses every further write", wire.count(BULB) == before,
              "%d packets" % (wire.count(BULB) - before))
        check("...so the bulb is stranded on its old color", drv._last.get(BULB) == (1, 1, 1))

        print("the fix")
        drv.reassert_stale(0.0)
        check("a staleness sweep re-sends the true color", wire.count(BULB) == before + 1)
        check("...and it is the OFF color, not the stale green",
              wire.sent[BULB][-1] == sl.GoveeDriver._pkt(1, 1, 1))

        print("what it must not do")
        n_strip = wire.count(STRIP)
        drv.set_light(1, 5, 6, 7, True, force=True)            # strip touched via the bulb path
        drv.reassert_stale(0.0, skip_ips={STRIP})
        check("a strip gets no colorwc from the reassert", wire.count(STRIP) == n_strip + 1,
              "razer streaming must not be interrupted")

        # The bulb the scene IS painting must cost nothing — that is what bounds this sweep to
        # one packet per UNPAINTED bulb per interval however big the rig gets.
        drv.set_light(0, 9, 9, 9, True, force=True)
        n = wire.count(BULB)
        drv.reassert_stale(5.0)
        check("a bulb written moments ago is not swept", wire.count(BULB) == n)

        # Beat Light shares _reassert now; its unforced/min_delta behaviour must be unchanged.
        drv.set_light(0, 200, 200, 200, True, force=True)
        n = wire.count(BULB)
        drv._last_t[BULB] = time.monotonic()                   # inside the rate cap
        drv.beat_light_reassert(final=False)
        check("Beat Light's unforced reassert still respects the caps", wire.count(BULB) == n)
        drv.beat_light_reassert(final=True)
        check("...and final=True still forces through", wire.count(BULB) == n + 1)

        print("the loop's trigger")
        eng = sl.SceneEngine.__new__(sl.SceneEngine)
        eng.real = drv
        eng.light_map = [BULB, STRIP]
        eng._strip_indices = {1}
        eng._mapping_active = False
        eng._idle_reassert_stop = sl.threading.Event()
        eng.IDLE_REASSERT_S = 0.15
        t = sl.threading.Thread(target=sl.SceneEngine._idle_reassert_loop, args=(eng,), daemon=True)
        t.start()
        # A scene actively painting this bulb must cost it nothing extra. "Painting" means real
        # packets, so the test has to move the color — a repeated identical write is deduped and
        # is, correctly, indistinguishable from silence as far as the bulb is concerned.
        # Paced slower than MIN_SEND_S so every frame is a real packet and the count is exact —
        # at a faster frame rate the driver's own rate cap, not this loop, sets the number.
        n = wire.count(BULB)
        for i in range(8):
            drv.set_light(0, 10 + i, 20, 30, True)
            time.sleep(0.06)
        painted = wire.count(BULB) - n
        # <= rather than == : the driver's rate cap may still swallow a frame if one lands early.
        # The direction that matters is that the sweep never ADDS to what the scene sent.
        check("a bulb the scene is painting gets no extra packets", painted <= 8,
              "%d packets for 8 frames" % painted)
        n = wire.count(BULB)                                   # the scene stopped painting it
        time.sleep(0.45)
        healed = wire.count(BULB) - n
        check("a static stage IS re-asserted, repeatedly", healed >= 2, "%d packets" % healed)
        # Map drives bulbs with its own direct UDP sends; re-pushing the scene colour underneath
        # an identify blink would fight the operator for the bulb they are trying to find.
        eng._mapping_active = True
        n = wire.count(BULB)
        time.sleep(0.45)
        check("nothing is re-asserted while Map is open", wire.count(BULB) == n,
              "%d packets during mapping" % (wire.count(BULB) - n))
        eng._mapping_active = False
        time.sleep(0.35)
        check("...and it resumes once Map closes", wire.count(BULB) > n)

        eng._idle_reassert_stop.set()
        t.join(timeout=1.0)
        check("the loop stops when asked", not t.is_alive())
    finally:
        wire.restore()

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
