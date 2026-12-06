#!/usr/bin/env python3
"""The audio backlog ceiling is learned per INPUT, not once per process.

Reported from the rig 2026-09-23, after unplugging the mixer so it fell back to Aux: "it says
the aux was 0.2 seconds behind the whole time". /metrics showed it was worse than lag:
audio_backlog_s pinned at 0.192 and audio_shed_rate at 0.64 — both streams throwing away 0.32s of
every 0.51s burst.

Cause: the capture loops learn the device's delivery granule once and keep it for the life of the
process (so the ~60s self-heal reopen can't reset the learning). The desk's granule is 0.016s ->
ceiling 0.19s. The aux dongle delivers 0.512s at a time, so under the desk's ceiling every burst
was over the limit and got cut.

What this file pins:
  * switching input gives the new input its OWN ceiling (fresh, i.e. learn, if never seen);
  * switching back restores the old input's learned ceiling and partial learning;
  * reopening the SAME input keeps what was learned (the self-heal case);
  * the first input adopts a pre-seeded ceiling (what the other hil tests rely on);
  * both capture loops call _swap_granule before they read the ceiling.

    python3 hil/test_granule_per_input.py
"""
import inspect
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _worker():
    w = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    w._ui24_lock = threading.RLock()   # set by __init__, bypassed here
    w._lag_max_chunks = w._snare_lag_max_chunks = None
    w._learn_bursts = []
    w._granule_dev = w._snare_granule_dev = None
    w._granule_saved, w._snare_granule_saved = {}, {}
    return w


class _Desk:
    """Stands in for a Ui24 consumer: anything that is not a /dev/dsp path string."""


def main():
    print("kick stream")
    w = _worker()
    w._swap_granule(_Desk())
    w._lag_max_chunks = 12            # the desk's ceiling, as the loop would learn it
    w._learn_bursts.extend([1] * 60)
    w._swap_granule(_Desk())          # a self-heal reopen: a NEW consumer object, same mixer
    check("reopening the mixer keeps its ceiling", w._lag_max_chunks == 12)
    w._swap_granule("/dev/dsp3")
    check("switching to aux does not keep the desk's ceiling", w._lag_max_chunks is None)
    check("...and learns aux from scratch", w._learn_bursts == [])
    w._learn_bursts.append(16)
    w._lag_max_chunks = 96
    w._swap_granule("/dev/dsp3")
    check("reopening aux keeps aux's ceiling", w._lag_max_chunks == 96)
    w._swap_granule(_Desk())
    check("switching back to the mixer restores its ceiling", w._lag_max_chunks == 12)
    check("...and its learning", len(w._learn_bursts) == 60)
    w._swap_granule("/dev/dsp3")
    check("and aux gets its own back again", w._lag_max_chunks == 96 and w._learn_bursts == [16])

    print("snare stream")
    w = _worker()
    w._snare_lag_max_chunks = 12
    w._swap_granule(_Desk(), snare=True)
    check("the first input adopts a pre-seeded ceiling", w._snare_lag_max_chunks == 12)
    w._swap_granule("/dev/dsp5", snare=True)
    check("switching to aux does not keep the desk's ceiling", w._snare_lag_max_chunks is None)
    w._snare_lag_max_chunks = 96
    w._swap_granule(_Desk(), snare=True)
    check("switching back restores the desk's", w._snare_lag_max_chunks == 12)
    check("the kick stream is untouched by the snare's swap", w._lag_max_chunks is None)

    print("wiring")
    for name, attr in (("_capture_loop", "self._lag_max_chunks"),
                       ("_snare_capture_loop", "self._snare_lag_max_chunks")):
        src = inspect.getsource(getattr(sl._AudioCaptureWorker, name))
        sw, rd = src.find("self._swap_granule(device"), src.find("lag_max_chunks = " + attr)
        check("%s swaps before it reads the ceiling" % name, 0 <= sw < rd, "swap@%d read@%d" % (sw, rd))

    print("\n%s" % ("PASS" if not FAILED else "FAIL: %s" % FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
