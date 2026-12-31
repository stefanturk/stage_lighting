#!/usr/bin/env python3
"""The strip worker's C++ maths (native/strips.cpp) against its Python, packet for packet.

Two buses get the same random writes: painted colours, sawtooth / rest / comet recipes, eases, scene entries with
outgoing pieces, dim-downs, brightness windows, Beat Light flashes with and without cap and tint, disabled pieces,
changing piece counts, re-arms. One goes through the Python steps of worker_main, the other through NativeStrips, and
every message that would reach a strip must be the same bytes at the same moment. Nothing touches the network.
Builds the C++ first; on a machine with no compiler it says so and passes (that machine runs the Python).

    python3 hil/test_native_strips.py
"""
import os
import random
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import strip_worker as sw                                          # noqa: E402

NOW = [1000.0]
sent = []


class _Clock:
    monotonic = staticmethod(lambda: NOW[0])
    sleep = staticmethod(lambda s: None)
    strftime = staticmethod(time.strftime)


def make_bus():
    return sw.StripBus(tempfile.mktemp(prefix="nat_"), create=True)


def py_tick(bus, drv, st, ips, off, dt, forced):
    now = NOW[0]
    fresh = bus.read_bri()
    st["bri"] = fresh or st["bri"]
    if bus.dgmeta[1] != st["cg"]:
        c = bus.read_comet()
        if c:
            st["cg"], st["comet"], st["per"] = c[0], c[1:4], c[4]
    for ip, slot in ips.items():
        n = bus.segn[slot]
        target, bri = bus.read(slot, n), st["bri"]
        if bri is not None and bus.has_desc(slot, n):
            target = sw._desc_target(bus, slot, n, now, (bri[1], bri[3], bri[4], st["comet"], st["per"]), target)
        colors = sw._strip_worker_slew(bus, st["wire"], st["snap"], slot, target, dt, now)
        drv.set_rest(ip, bus.read_rest(slot, n))
        for k in off.get(ip, ()):
            if k < len(colors):
                colors[k] = (0, 0, 0)
        drv.frame(ip, colors, force=forced)


def nat_tick(bus, drv, nat, st, ips, off, dt, forced):
    st["bri"] = bus.read_bri() or st["bri"]
    if bus.dgmeta[1] != st["cg"]:
        c = bus.read_comet()
        if c:
            st["cg"], st["comet"], st["per"] = c[0], c[1:4], c[4]
    nat.set_bri(st["bri"])
    nat.set_comet(st["cg"], st["comet"], st["per"])
    for ip, slot in ips.items():
        n = bus.segn[slot]
        colors = nat.colors(slot, n, NOW[0], dt)
        if off.get(ip):
            ba = bytearray(colors)
            for k in off[ip]:
                if k < n:
                    ba[k * 3:k * 3 + 3] = b"\0\0\0"
            colors = bytes(ba)
        drv.frame_native(nat, ip, slot, colors, force=forced)


def compare(seed, ticks=700):
    R = random.Random(seed)
    A, B = make_bus(), make_bus()
    da, db = sw.StripDriver(), sw.StripDriver()
    nat = sw.NativeStrips(B, sw.native_lib())
    sa = dict(bri=None, cg=-1.0, comet=None, per=0.0, wire={}, snap={})
    sb = dict(bri=None, cg=-1.0, comet=None, per=0.0)
    ips, off, frames, wrong, pseq = {}, {}, 0, 0, 0
    counts = [1, 12, 15, 42, 45, 120, 128]
    col = lambda: R.choice([(R.randrange(256), R.randrange(256), R.randrange(256)), (0, 0, 0), (9, 9, 9), (255, 60, 10), (R.randrange(6), 0, R.randrange(6))])

    def both(name, *a, **k):
        for b in (A, B):
            getattr(b, name)(*a, **k)
    for s in range(3):
        ip = "10.99.0.%d" % s
        both("attach", ip, R.choice(counts))
        ips[ip] = A.slot_of[ip]
    drivers = (da, db)
    for t in range(ticks):
        dt = R.choice([.025, .025, .025, .024, .031, .2])
        NOW[0] += dt
        now = NOW[0]
        for ip, slot in ips.items():
            n = A.segn[slot]
            for _ in range(R.choice([0, 1, 4, n])):
                seg, m = R.randrange(1, n + 1), R.random()
                if m < .45:
                    both("write_seg", slot, seg, col())
                    if R.random() < .3:
                        both("clear_desc", slot, seg)
                elif m < .65:
                    both("write_desc", slot, seg, col(), now + R.uniform(-1, .2), R.choice([0., .1, .5, 2.]), R.choice([1.0, .6, R.random()]))
                elif m < .75:
                    both("write_desc_rest", slot, seg)
                elif m < .95:
                    both("write_desc_comet", slot, seg, now + R.uniform(-2, .5), R.choice([5., 20., 60., R.uniform(1, 90)]))
                else:
                    both("write_rest", slot, seg, R.random() < .5)
                both("set_outgoing", slot, seg, R.random() < .3)
        x = R.random()
        if t == 5 or x < .03:
            lo, hi = sorted((R.random(), R.random()))
            tbl = [-1.0 if (i == 0 or (lo < .1 and i < 4)) else lo + (hi - lo) * i / 255 for i in range(256)]
            both("set_bri_table", tbl, hi, R.choice([(255., 60., 10.), (0., 0., 0.), (12.5, 200., 7.)]), R.choice([(0, 0, 0), (12, 3, 1)]))
        elif t == 9 or x < .05:
            tail = R.choice([4, 19, 60])
            both("set_comet_table", [tuple(R.uniform(0, 255) for _ in range(3)) for _ in range(tail + 1)], [max(0., 1 - k / tail) for k in range(tail + 1)], tail, R.choice([0., .5, 1.0, 2.0]))
        elif x < .09:
            both("set_ctl_all", slew_s=R.choice([0., .2, .35, 3.0]))
        elif x < .11:
            both("set_ctl_all", entry_until=now + R.choice([.1, 1., 2.]))
        elif x < .13:
            both("set_ctl_all", dim_until=now + R.choice([.1, .3]), dim_frac=R.random())
        elif x < .14:
            ip = R.choice(list(ips))
            n = R.choice(counts)
            for b in (A, B):
                b.segn[ips[ip]] = n
        elif x < .15:
            ip = R.choice(list(ips))
            for d in drivers:
                d.rearm(ip)
            sa["wire"].pop(ips[ip], None)
            sa["snap"].pop(ips[ip], None)
            nat.forget(ips[ip])
        elif x < .17:
            off = {R.choice(list(ips)): [R.randrange(50) for _ in range(3)]} if R.random() < .7 else {}
        elif x < .35:
            bl, cap = R.choice([1.0, 0.0, .5, R.random()]), R.choice([5.0, None, 3.0])
            ti = R.choice([None, (.25, 255, 230, 200), (.5, -1, 0, 0), (.15, 0, 0, 0)])
            for d in drivers:
                d.pulse_blend, d.pulse_cap, d.pulse_tint = bl, cap, ti
            pseq = 1
        forced, pseq = bool(pseq), 0
        sent.clear()
        py_tick(A, da, sa, ips, off, dt, forced)
        want = list(sent)
        sent.clear()
        nat_tick(B, db, nat, sb, ips, off, dt, forced)
        frames += len(want)
        if want != sent:
            wrong += 1
            if wrong < 3:
                i = next((i for i, (a, b) in enumerate(zip(want, sent)) if a != b), -1)
                print("  seed %d tick %d: %d against %d packets, first difference in %d" % (seed, t, len(want), len(sent), i))
                print("   ", want[i], "\n   ", sent[i])
    nat.close()
    for b in (A, B):
        b.close()
        b.unlink()
    return frames, wrong


def main():
    ok = [subprocess.run([sys.executable, os.path.join(ROOT, "native", "build.py"), "--check"]).returncode == 0]
    subprocess.run([sys.executable, os.path.join(ROOT, "native", "build.py")])
    lib = sw.native_lib()
    if lib is None:
        print("  no C++ on this machine: nothing to compare, the Python runs")
        return 0
    real_send, real_time = sw._sendto_safe, sw.time
    sw._sendto_safe = lambda sock, pkt, ip, port, kind: sent.append((ip, kind, pkt)) or True
    sw.time = _Clock
    try:
        tot = [compare(s) for s in range(40)]
    finally:
        sw._sendto_safe, sw.time = real_send, real_time
    frames, wrong = sum(a for a, _ in tot), sum(b for _, b in tot)
    print("  %d packets compared, %d moments wrong" % (frames, wrong))
    ok += [wrong == 0, frames > 20000]
    os.environ["STAGE_NATIVE"] = "0"
    ok.append(sw.native_lib() is None)
    print("  %s STAGE_NATIVE=0 switches it off" % ("ok  " if ok[-1] else "FAIL"))
    print("native strips: %s" % ("ALL OK" if all(ok) else "FAILED"))
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
