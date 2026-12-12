#!/usr/bin/env python3
"""Before/after micro-benchmark of the 32-channel 24-bit pack (not a test). python3 hil/bench_pack_s24.py"""
import os, sys, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u


class Sink(object):
    def sendto(self, b, a):
        return len(b)


blk = (np.random.default_rng(1).standard_normal((384, 32)) * 0.3).astype("float32")
tap = u.VideoTap(); tap.multitrack = list(range(1, 33)); tap._mt_sock = Sink()


def old_send():
    for first, count in ((1, 7), (8, 7), (15, 6), (21, 6), (27, 6)):      # 5 pieces, as the Mac's 9216-byte limit makes them
        pcm = u.pack_s24(np, blk[:, first - 1:first - 1 + count])
        tap._mt_send(u.VST2_HEADER.pack(b"VST2", 0, 48000, count, 24, 1, first) + pcm)


for name, fn in (("old pack + 5 sends", old_send), ("new pack + 5 sends (send_multitrack)", lambda: tap.send_multitrack(np, blk))):
    for _ in range(300):
        fn()
    n = 3000
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    ms = (time.perf_counter() - t0) / n * 1e3
    print("%-40s %.3f ms/block = %.1f%% of a core at 125 blocks/s" % (name, ms, ms * 0.125 * 100))
