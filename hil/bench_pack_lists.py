#!/usr/bin/env python3
"""Cost of send_multitrack for different channel lists (not a test). python3 hil/bench_pack_lists.py"""
import os, sys, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u


class Sink(object):
    def sendto(self, b, a):
        return len(b)


blk = (np.random.default_rng(1).standard_normal((384, 32)) * 0.3).astype("float32")
for name, lst in (("32 contiguous", list(range(1, 33))), ("22 contiguous (11-32)", list(range(11, 33))),
                  ("gappy 24 (7,8,11-32)", [7, 8] + list(range(11, 33))), ("8 (1-8)", list(range(1, 9)))):
    tap = u.VideoTap(); tap.multitrack = lst; tap._mt_sock = Sink()
    for _ in range(300):
        tap.send_multitrack(np, blk)
    best = 1e9
    for _ in range(5):
        n = 2000
        t0 = time.perf_counter()
        for _ in range(n):
            tap.send_multitrack(np, blk)
        best = min(best, (time.perf_counter() - t0) / n * 1e3)
    print("%-26s %.3f ms/block = %.2f%% of a core" % (name, best, best * 0.125 * 100))
