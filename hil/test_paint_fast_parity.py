#!/usr/bin/env python3
"""_set_slot's short path for plain strip segments must leave everything exactly as the long one.

Two engines get the same random calls and the same random events (holds, fades, rollouts, scene handoffs, entry
gates, colour washes, brightness thumbs, scene names, segment counts, recycled bus slots); one has PAINT_FAST off.
After every step the strip buffers, the shared memory the workers read, the UI square and the counters must match.
Nothing is started and nothing is sent.

    python3 hil/test_paint_fast_parity.py
"""
import os
import random
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402

NOW = [500.0]
E = sl.SceneEngine
IPS = ["10.9.0.1", "10.9.0.2", "dmx:40", "10.9.0.4", None, "10.9.0.6"]
SEGS = {0: 42, 1: 15, 2: 2, 3: 12, 4: 8}
SCENES = ["aurora", "rainbow", "sparkle", "fireworks", "chase", "checkers", "off", "hollywood", "core", "split", "all"]


class Eng(E):
    live_color = (255, 60, 10)

    def __init__(self, fast):                    # not SceneEngine's own: that one starts threads
        self.PAINT_FAST = fast
        self.lit = []
        self.virtual = sl.VirtualDriver(len(IPS))
        self.real = types.SimpleNamespace(set_light=lambda *a, **k: self.lit.append(a))
        self.light_map = list(IPS)
        self._slots = [(d, s) for d, n in SEGS.items() for s in (range(n, 0, -1) if d == 1 else range(1, n + 1))] + [(5, 0)]   # strip 1 is flipped
        self._slot_seg_pos = {i: s - 1 for i, (_, s) in enumerate(self._slots) if s}
        self._strip_n = {IPS[d]: n for d, n in SEGS.items() if IPS[d]}
        self._bulb_string_indices, self._strip_indices = {3}, set(SEGS)
        self._strip_lock = sl._WaitLock()
        self._strip_buf, self._strip_rest_buf, self._strip_raw_buf = {}, {}, {}
        self._bus_outg_last, self._bus_rest_last, self._strip_seg_outgoing, self._strip_keys = {}, {}, set(), {}
        self._strip_bus = sw.StripBus(tempfile.mktemp(prefix="paint_"), create=True)
        self._strip_cfg_dirty = False
        self._tls = types.SimpleNamespace(gen=3)
        self._gen, self._outgoing_gen, self._handoff_gen, self._outgoing_deadline = 3, -2, -1, 0.0
        self._reveal_claimed, self._reveal_claimed_at, self._reveal_last_claim = set(), {}, 0.0
        self._gate_strips_flag, self._entry_gate, self._color_wash = False, None, None
        self._highlight, self._highlight_fade, self._highlight_segs, self._strip_roll = set(), {}, set(), {}
        self._breathe_cache = None
        self._dim_off_ips, self._bri_tbl, self.current, self._last_frame_t = frozenset(), {}, "aurora", 0.0
        for k in ("strip", "bulb", "dmx", "head", "hex", "wheel"):
            setattr(self, "bri_min_" + k, 0.0)
            setattr(self, "bri_max_" + k, 1.0)

    def _worker_send_all(self, msg):
        return True

    def _set_light(self, dev, r, g, b, on=True, force=False):
        self.lit.append((dev, r, g, b, on, force))

    def _strip_dark_now(self, ip):
        return True

    # Not under test; anything repeatable will do.
    def _roll_seg_boosted(self, roll, pos, now):
        return pos % 3 == 0

    def _highlight_color(self, r, g, b, warm=False):
        return 255, 255, g, True

    def _highlight_blend(self, dev, r, g, b, on, warm=False):
        return r, 200, b, True

    def _wash_remap(self, slot, r, g, b):
        return b, r, g

    def state(self):
        b = self._strip_bus
        return (self._strip_buf, self._strip_rest_buf, self._strip_raw_buf, self._strip_seg_outgoing, self._bus_outg_last,
                self._bus_rest_last, bytes(b.frame), bytes(b.rest), bytes(b.outg), self.virtual.state(), self.lit,
                self._reveal_claimed_at, self._last_frame_t, self._entry_gate)


def event(R, now):
    """One random change, as a function to run on both engines."""
    x, d, on = R.randrange(15), R.choice(list(SEGS)), R.random() < .5
    seg = R.randrange(1, SEGS[d] + 1)
    lo, hi = sorted((round(R.random(), 2), round(R.random(), 2)))
    nm, k, w, sc = R.choice(["strip", "strip", "dmx", "bulb"]), R.choice([.3, 2.]), R.random() < .7, R.choice(SCENES)
    n = R.choice([5, 20, SEGS[d]])
    reveal = {s: now + R.uniform(-.2, .6) for s in range(80)}

    def go(e):
        if x == 0: e._highlight = {d} if on else set()
        elif x == 1: e._highlight_segs = {(d, seg)} if on else set()
        elif x == 2: e._highlight_fade = {R2: {} for R2 in ((d, seg), d)} if on else {}
        elif x == 3: e._strip_roll = {d: []} if on else {}
        elif x in (4, 5): setattr(e, "bri_min_" + nm, 0.0 if on else lo); setattr(e, "bri_max_" + nm, hi)
        elif x in (6, 7): e.current = sc
        elif x == 8: e._entry_gate = {"until": now + .6, "reveal": reveal} if on else None
        elif x == 9: e._color_wash = {"remap": w} if on else None
        elif x == 10:                               # a scene switch: the new generation takes over from the old
            e._outgoing_gen, e._gen = e._gen, e._gen + 1
            e._handoff_gen = e._gen if on else -1
            e._outgoing_deadline = now + k
            e._reveal_claimed, e._reveal_claimed_at = set(), {}
        elif x == 11: e._dim_off_ips = frozenset([IPS[0]]) if on and w else frozenset()
        elif x == 12 and IPS[d]: e._strip_n[IPS[d]] = n
        elif x == 13: e._bus_detach(IPS[0])
        elif x == 14: e.live_color = (10, 200, 90) if on else (0, 0, 0)
    return go


def main():
    real_time, bad, painted, fast = sl.time, 0, 0, [0]
    sl.time = types.SimpleNamespace(monotonic=lambda: NOW[0], time=lambda: NOW[0], sleep=lambda s: None)
    plain = E._paint_seg_plain

    def counted(self, *a):
        fast[0] += 1
        return plain(self, *a)
    Eng._paint_seg_plain = counted
    try:
        for seed in range(60):
            R, a, b = random.Random(seed), Eng(True), Eng(False)
            for step in range(150):
                NOW[0] += R.choice([.025, .025, .025, .4])
                if R.random() < .3:
                    go = event(R, NOW[0])
                    go(a), go(b)
                elif R.random() < .15:              # back to the ordinary case, where the short path lives
                    for e in (a, b):
                        e._highlight, e._highlight_fade, e._highlight_segs, e._strip_roll = set(), {}, set(), {}
                        e._entry_gate = e._color_wash = None
                        e._dim_off_ips = frozenset()
                gen = R.choice([a._gen] * 8 + [a._outgoing_gen, -1, a._gen - 2])
                calls = []
                for s in range(len(a._slots)):
                    if R.random() < .7:
                        c = R.choice([(R.randrange(256), R.randrange(256), R.randrange(256)), (0, 0, 0), (255, 60, 10), (90, 91, 90), (1, 0, 4)])
                        calls.append((s,) + c + (R.random() < .85, R.random() < .03, R.random() < .03))
                counts = []
                for e in (a, b):
                    before = dict(sl._PHASE)
                    e._tls.gen = gen
                    for c in calls:
                        e._set_slot(c[0], c[1], c[2], c[3], c[4], force=c[5], raw=c[6])
                    counts.append([sl._PHASE[k] - before[k] for k in ("seg_offered", "seg_skipped")])
                painted += len(calls)
                sa, sb = a.state(), b.state()
                if sa != sb or counts[0] != counts[1]:
                    bad += 1
                    if bad < 4:
                        print("  seed %d step %d scene %s: part %s differs, counters %s" % (
                            seed, step, a.current, [i for i, (p, q) in enumerate(zip(sa, sb)) if p != q], counts))
            for e in (a, b):
                e._strip_bus.close()
                e._strip_bus.unlink()
    finally:
        sl.time = real_time
    ok = bad == 0 and fast[0] > 50000
    print("  %d segments painted, %d by the short path, %d steps differ" % (painted, fast[0], bad))
    print("paint parity: %s" % ("ALL OK" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
