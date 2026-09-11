#!/usr/bin/env python3
"""Per-loop CPU must SUM across the threads in a loop, and the scene rate must be observable.

Two instrument defects, both found 2026-09-09 while trying to explain why the strips deliver
8.5 fps against a 40Hz target:

1. _LOOP_CPU was one slot per NAME: `_LOOP_CPU[name] = <this thread's cumulative CPU>`. During a
   crossfade there are two scene threads, each with its own independent CLOCK_THREAD_CPUTIME_ID
   counter, both writing that one slot. The sampler's delta then subtracts one thread's clock
   from another's — meaningless, frequently negative, and clamped to 0.0 by the guard that was
   put there to hide it. So cpu_scene is structurally incapable of showing the ~3 second window
   where the rig renders TWO scenes at once, which is exactly the window we suspect of causing
   the stalls.

2. There is no measurement of how fast the scene loop actually turns. Everything downstream is
   inferred from strip_fps, which cannot separate "rendered 40 frames, sent 8" (dedupe — fix is
   dithering) from "only rendered 8" (starvation — dithering makes it worse). Those two have
   opposite fixes, so guessing is not an option.

    python3 hil/test_loop_cpu_attribution.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-56s %s" % ("ok" if ok else "FAIL", name, detail))

    print("two threads under one name are summed, not overwritten")
    sl._LOOP_CPU.clear()
    ready, go = threading.Event(), threading.Event()

    def burner(spin_s):
        sl._loop_cpu("scene")          # first stamp, near 0 for this thread
        t_end = time.monotonic() + spin_s
        n = 0
        while time.monotonic() < t_end:
            n += 1                      # real CPU, not a sleep
        sl._loop_cpu("scene")
        ready.set()
        go.wait(5.0)

    before = sl._loop_cpu_snapshot()
    ts = [threading.Thread(target=burner, args=(0.25,)) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        while not t.is_alive() and not ready.is_set():
            time.sleep(0.01)
    time.sleep(0.6)
    after = sl._loop_cpu_snapshot()
    total = sl._loop_cpu_delta(before, after, "scene")
    per = sl._LOOP_CPU.get("scene", {})
    idents = len(per)
    check("both scene threads are tracked separately", idents >= 2,
          "%d thread(s) in the 'scene' bucket" % idents)
    # Compare the SUM against the single LARGEST contributor, not against an absolute number of
    # seconds. The threads spin to a wall-clock deadline, so under the GIL they share one core and
    # the combined CPU lands near 0.25s no matter how many of them there are — an absolute
    # `total > 0.25` was sitting exactly on that value and flaked whenever the machine was busy
    # (reproduced 1-in-3 with a simulator running alongside). The property under test is
    # "summed, not overwritten", and sum-vs-max tests precisely that: overwriting would make them
    # equal, whatever the absolute CPU happened to be.
    biggest = max(per.values()) if per else 0.0
    check("their CPU adds up instead of overwriting", total > biggest * 1.5,
          "%.3fs summed vs %.3fs from the single busiest thread" % (total, biggest))
    go.set()
    for t in ts:
        t.join(timeout=5.0)

    print("a finished thread's entry does not accumulate forever")
    live = {t.ident for t in threading.enumerate()}
    sl._loop_cpu_prune(live)
    left = len(sl._LOOP_CPU.get("scene", {}))
    check("dead scene threads are pruned", left <= 1,
          "%d entry(ies) left after both threads exited" % left)

    print("a brand-new thread's CPU is not counted as negative")
    sl._LOOP_CPU.clear()
    prev = sl._loop_cpu_snapshot()
    done = threading.Event()

    def fresh():
        sl._loop_cpu("scene")
        t_end = time.monotonic() + 0.15
        while time.monotonic() < t_end:
            pass
        sl._loop_cpu("scene")
        done.set()
    th = threading.Thread(target=fresh)
    th.start()
    done.wait(5.0)
    th.join(timeout=5.0)
    d = sl._loop_cpu_delta(prev, sl._loop_cpu_snapshot(), "scene")
    check("a thread that appeared mid-window counts from zero", d > 0.05,
          "%.3fs (the old rule clamped this whole case to 0.0)" % d)

    print("the scene loop's rate is observable at all")
    check("a scene_ticks counter exists", "scene_ticks" in sl._PACE)
    check("...and scene_hz is a published series", "scene_hz" in sl.TM_SERIES,
          "settles dedupe-vs-starvation without guessing")

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
