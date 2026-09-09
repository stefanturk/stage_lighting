#!/usr/bin/env python3
"""The frame-phase instrument must not repeat cProfile's failure.

_WaitLock is no longer wired to SceneEngine._strip_lock — it was, for one afternoon, and
measured 0 contended acquires out of 15,271 on the live rig, which killed the theory it existed
to test and earned its own removal from the hot path. It stays in the module, and under test
here, as the instrument to swap back in when contention is next suspected: at the 100x15 target
this lock would be taken 1500 times per frame and the answer could genuinely change.

Background, and the reason this file exists at all. On 2026-09-09 cProfile was pointed at the
scene render loop. It reported _bri_apply at 24% and _dark_breathe_rgb at 16%; both were then
made nearly free, and scene_hz moved by 0.00x (6ffaf2d). The profiler was charging per CALL, and
the loop makes ~16.7k tiny calls per frame, so the small frequent things absorbed time they had
never spent. Any replacement instrument has to be structurally incapable of that, and "I read the
code and it looks fine" is not the standard — the previous conclusion also looked fine.

So this asserts the two structural properties that make _WaitLock and _PHASE trustworthy:

1. **The lock instrument costs nothing when uncontended.** An uncontended acquire must take the
   fast path and record NO wait time. If it timed every acquire, it would scale with acquisition
   count — precisely cProfile's bug — and _strip_lock is acquired once per segment per frame.
2. **It actually measures contention when contention is real.** An instrument that reports zero
   is only useful if it is capable of reporting non-zero, so a genuinely blocked acquire must
   show up in both lock_wait_s and lock_blocked_n.

Plus the plain correctness of _WaitLock as a mutex, since it now guards every strip write:
mutual exclusion, non-blocking acquire, and re-usability after release.

    python3 hil/test_frame_phase_instrument.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def _reset():
    for k in sl._PHASE:
        sl._PHASE[k] = 0 if isinstance(sl._PHASE[k], int) else 0.0


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    print("an uncontended lock is never timed (the cProfile trap)")
    _reset()
    lk = sl._WaitLock()
    for _ in range(5000):
        with lk:
            pass
    check("5000 uncontended acquires recorded", sl._PHASE["lock_acq_n"] == 5000,
          "acq_n=%d" % sl._PHASE["lock_acq_n"])
    check("...but zero of them counted as blocked", sl._PHASE["lock_blocked_n"] == 0,
          "blocked_n=%d" % sl._PHASE["lock_blocked_n"])
    check("...and zero wait time attributed", sl._PHASE["lock_wait_s"] == 0.0,
          "wait_s=%r" % sl._PHASE["lock_wait_s"])

    print("real contention IS measured, and roughly correctly")
    _reset()
    lk = sl._WaitLock()
    HOLD_S = 0.25
    holding = threading.Event()

    def hog():
        with lk:
            holding.set()
            time.sleep(HOLD_S)

    t = threading.Thread(target=hog)
    t.start()
    holding.wait(2.0)
    t0 = time.monotonic()
    with lk:                      # must block until the hog lets go
        pass
    blocked_real = time.monotonic() - t0
    t.join()
    check("the blocked acquire was counted", sl._PHASE["lock_blocked_n"] == 1,
          "blocked_n=%d" % sl._PHASE["lock_blocked_n"])
    # Generous band: this runs on a loaded 4-core MIPS box under hil/, and the assertion that
    # matters is "the instrument saw the stall", not the third decimal place.
    got = sl._PHASE["lock_wait_s"]
    check("wait time is within 50%% of the real block", 0.5 * blocked_real <= got <= 1.5 * blocked_real + 0.05,
          "measured=%.3fs real=%.3fs" % (got, blocked_real))

    print("_WaitLock is a correct mutex (it now guards every strip write)")
    lk = sl._WaitLock()
    check("acquire(False) succeeds when free", lk.acquire(False) is True)
    check("...and fails while held", lk.acquire(False) is False)
    check("locked() reports held", lk.locked() is True)
    lk.release()
    check("...and free after release", lk.locked() is False)
    check("re-acquirable after release", lk.acquire(False) is True)
    lk.release()

    # Mutual exclusion under real concurrency: a counter incremented non-atomically by several
    # threads must land exactly, or the lock is not a lock.
    lk = sl._WaitLock()
    box = {"n": 0}

    def bump():
        for _ in range(2000):
            with lk:
                v = box["n"]
                time.sleep(0)          # force a GIL switch point inside the critical section
                box["n"] = v + 1

    ths = [threading.Thread(target=bump) for _ in range(4)]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    check("mutual exclusion holds under 4 threads", box["n"] == 8000, "n=%d" % box["n"])

    print("the phase counters are wired into the telemetry contract")
    check("scene_body_ms is a published series", "scene_body_ms" in sl.TM_SERIES)
    check("seg_dedupe_pct is a published series", "seg_dedupe_pct" in sl.TM_SERIES)
    # The lock series was retired once it measured zero on the rig; a series that can only ever
    # report one value is the latched-telemetry bug, not a health field.
    check("the retired strip_lock_ms series is gone", "strip_lock_ms" not in sl.TM_SERIES)

    print("stack sampler reports shape, and is off unless asked")
    check("sampler defaults to off", sl._STACK_SAMPLER_ON is False)
    rep = sl._stack_sample_report(5)
    check("report has the line and function rollups",
          isinstance(rep.get("rows"), list) and isinstance(rep.get("by_fn"), list))
    check("report separates pacer idle from work",
          "idle_pct" in rep and "work_samples" in rep)
    # The rollup must aggregate, not truncate-then-sum: a function spread over many lines has
    # to out-rank a single hot line, which is the whole reason by_fn exists.
    sl._STACK_SAMPLES.clear()
    for i in range(10):
        sl._STACK_SAMPLES["_runner | stage_lighting.py:%d spread_fn" % (100 + i)] = 3
    sl._STACK_SAMPLES["_runner | stage_lighting.py:1 hot_line_fn"] = 20
    sl._STACK_SAMPLES["_runner | threading.py:316 wait"] = 500
    rep = sl._stack_sample_report(5, "_runner")
    check("by_fn ranks the spread function above the hot line",
          rep["by_fn"][0][0] == "spread_fn" and rep["by_fn"][0][1] == 30,
          "top=%r" % (rep["by_fn"][0],))
    check("pacer wait counted as idle, not work",
          rep["idle_samples"] == 500 and rep["work_samples"] == 50,
          "idle=%d work=%d" % (rep["idle_samples"], rep["work_samples"]))
    sl._STACK_SAMPLES.clear()

    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
