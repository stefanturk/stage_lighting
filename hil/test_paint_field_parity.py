#!/usr/bin/env python3
"""_paint_field (a whole frame at once) must leave everything as _set_slot for each light would.

Three engines get the same random frames and the same random events (see test_paint_fast_parity.py): whole frames with
the C++ window, whole frames with the Python one, and light by light on _set_slot's full path. The strip buffers, the
shared memory the workers read, the UI square and the counters must match after every frame. Nothing is sent.

    python3 hil/test_paint_field_parity.py
"""
import os
import random
import subprocess
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import test_paint_fast_parity as T                                 # noqa: E402
sl, sw = T.sl, T.sw


def state(e):
    s = list(e.state())
    s[5] = {k for k, v in e._bus_rest_last.items() if v}            # "not resting" may be written down or not
    s[10] = sorted(e.lit)                                          # single lights may come in another order
    return s


def main():
    subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), "native", "build.py")])
    native = sw.native_window()
    if native is None:
        print("  no C++ on this machine: only the Python is compared")
    whole, frames, bad, real_time = [0], 0, 0, sl.time
    sl.time = types.SimpleNamespace(monotonic=lambda: T.NOW[0], time=lambda: T.NOW[0], sleep=lambda s: None)
    strip = T.E._paint_strip

    def counted(self, *a):
        r = strip(self, *a)
        whole[0] += r
        return r
    T.Eng._paint_strip = counted
    try:
        for seed in range(60):
            R, es = random.Random(seed), [T.Eng(True), T.Eng(True), T.Eng(False)]
            es[0]._native_window, es[1]._native_window = native or False, False
            n = len(es[0]._slots)
            for step in range(150):
                T.NOW[0] += R.choice([.025, .025, .025, .4])
                if R.random() < .25:
                    go = T.event(R, T.NOW[0])
                    for e in es:
                        go(e)
                elif R.random() < .2:
                    for e in es:
                        e._highlight, e._highlight_fade, e._highlight_segs, e._strip_roll = set(), {}, set(), {}
                        e._entry_gate = e._color_wash = None
                        e._dim_off_ips = frozenset()
                gen = R.choice([es[0]._gen] * 10 + [es[0]._outgoing_gen, -1])
                flat, frame = R.random() < .2, {}
                for s in range(n):
                    if flat or R.random() < (1.0 if step % 4 else .99):
                        frame[s] = R.choice([(R.randrange(256), R.randrange(256), R.randrange(256))] * 3
                                            + [(0, 0, 0), None, (255, 60, 10), (90, 91, 90), (1, 0, 4)])
                if flat:
                    frame = dict.fromkeys(frame, R.choice([None, (0, 0, 0), (200, 10, 90)]))
                got = []
                for i, e in enumerate(es):
                    e._tls.gen, before = gen, dict(sl._PHASE)
                    if i < 2:
                        e._paint_field(frame)
                    else:
                        for s, c in frame.items():
                            e._set_slot(s, *(c or (0, 0, 0)), on=c is not None)
                    got.append([sl._PHASE[k] - before[k] for k in ("seg_offered", "seg_skipped")])
                frames += 1
                st = [state(e) for e in es]
                for i, name in ((0, "C++"), (1, "Python")):
                    if st[i] != st[2] or got[i] != got[2]:
                        bad += 1
                        if bad < 5:
                            print("  %s: seed %d step %d scene %s: part %s differs, counters %s" % (name, seed, step, es[0].current, [
                                k for k, (p, q) in enumerate(zip(st[i], st[2])) if p != q], got))
            for e in es:
                e._strip_bus.close()
                e._strip_bus.unlink()
    finally:
        sl.time = real_time
    ok = bad == 0 and whole[0] > 5000
    print("  %d frames, %d strips painted whole, %d frames differ" % (frames, whole[0], bad))
    print("field parity: %s" % ("ALL OK" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
