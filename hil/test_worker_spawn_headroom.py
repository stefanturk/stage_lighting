#!/usr/bin/env python3
"""The startup headroom check must account for swap now that the router has some.

The check refuses to spawn strip workers unless MemAvailable covers
STRIP_WORKER_MEM_FLOOR_MB + STRIP_WORKER_MEM_PER_PROC_MB per worker. It was written for a box
with NO swap at all, where MemAvailable really was the whole story and overcommitting meant the
OOM killer picked the outcome.

zram was installed 2026-09-09 (48MB, lz4). MemAvailable does not count SwapFree, so the check
now reads the box as tighter than it is: at a healthy ~15MB available it demands 16MB for two
workers and quietly falls back to the in-process flush loop at ~20Hz — which is SLOWER than the
one worker it replaced. A guard that makes the rig worse on a healthy box is the failure the
constant's own comment warns about ("an earlier, hand-picked 8.0 ... would have quietly refused
to spawn on a healthy box, which is a worse failure than being slightly optimistic").

Swap is credited at half its free space and capped, because swap is not RAM: a page that lands
in zram costs a decompress to touch again, and the 40Hz flush loop cannot pay that on hot state.
It is real headroom against the box dying, not against the box being slow — which is exactly the
distinction this check is about, since the runtime guard is what handles going under.

    python3 hil/test_worker_spawn_headroom.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-56s %s" % ("ok" if ok else "FAIL", name, detail))

    real_mem, real_swap = sl._mem_available_kb, sl._swap_free_kb
    try:
        need2 = (sl.STRIP_WORKER_MEM_FLOOR_MB
                 + sl.STRIP_WORKER_MEM_PER_PROC_MB * 2)

        print("the swapless box behaves exactly as before")
        sl._swap_free_kb = lambda: 0
        sl._mem_available_kb = lambda: int(14.9 * 1024)
        check("15MB and no swap still cannot take 2 workers",
              sl._spawn_headroom_mb() < need2,
              "headroom %.1fMB < need %.1fMB" % (sl._spawn_headroom_mb(), need2))
        sl._mem_available_kb = lambda: int(20.0 * 1024)
        check("...and 20MB with no swap still can",
              sl._spawn_headroom_mb() >= need2,
              "headroom %.1fMB" % sl._spawn_headroom_mb())

        print("free zram counts, at a discount")
        sl._mem_available_kb = lambda: int(14.9 * 1024)
        sl._swap_free_kb = lambda: int(33.0 * 1024)      # the rig's normal free zram
        h = sl._spawn_headroom_mb()
        check("the live rig's 14.9MB + 33MB free zram clears 2 workers",
              h >= need2, "headroom %.1fMB vs need %.1fMB" % (h, need2))
        check("...but swap is NOT credited 1:1",
              h < 14.9 + 33.0, "headroom %.1fMB, raw sum would be 47.9MB" % h)
        check("...and the credit is capped",
              sl._spawn_headroom_mb() - 14.9 <= sl.STRIP_WORKER_SWAP_CREDIT_MAX_MB + 0.01,
              "credit %.1fMB, cap %.1fMB"
              % (h - 14.9, sl.STRIP_WORKER_SWAP_CREDIT_MAX_MB))

        print("a genuinely starved box is still refused")
        sl._mem_available_kb = lambda: int(3.0 * 1024)
        sl._swap_free_kb = lambda: int(46.0 * 1024)
        check("3MB free with plenty of swap still refuses 2 workers",
              sl._spawn_headroom_mb() < need2,
              "headroom %.1fMB — swap cannot rescue a box this tight"
              % sl._spawn_headroom_mb())

        print("unreadable /proc must not fabricate headroom")
        sl._mem_available_kb = lambda: None
        sl._swap_free_kb = lambda: int(46.0 * 1024)
        check("no MemAvailable (a dev Mac) returns None, not a number",
              sl._spawn_headroom_mb() is None)
        sl._mem_available_kb = lambda: int(14.9 * 1024)
        sl._swap_free_kb = lambda: None
        check("unreadable swap degrades to memory-only, not to a crash",
              abs(sl._spawn_headroom_mb() - 14.9) < 0.01,
              "headroom %.1fMB" % sl._spawn_headroom_mb())
    finally:
        sl._mem_available_kb, sl._swap_free_kb = real_mem, real_swap

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
