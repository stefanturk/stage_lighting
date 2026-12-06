#!/usr/bin/env python3
"""Every input gets a live meter, whether or not it is assigned to anything.

Picking which mixer channel carries the kick has been trial and error against a running show,
twice costing a whole debugging session to a channel that turned out to be silent all along.
The fix is a peak per input published every block, so choosing a channel is "watch which bar
moves". That only helps if three things hold, and each has its own silent failure mode:

  - the peak is published for UNASSIGNED channels too (otherwise it cannot help you choose)
  - channel N lands at index N-1 (config counts from 1, the array from 0; an off-by-one here
    points every meter at its neighbour and looks entirely plausible)
  - the reader trims to the channel count the device reported (a fixed 32 would draw sixteen
    dead bars under a 16-input mixer and invite exactly the wrong conclusion)

No hardware needed.

    python3 hil/test_channel_meters.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import ui24_audio as u                                             # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    import numpy as np

    print("the reader publishes a peak for every channel")
    # A block where each channel carries a different, known amplitude, so a shuffled or
    # off-by-one mapping cannot pass by accident.
    n_ch = 30
    block = np.zeros((256, n_ch), dtype="float32")
    for ch in range(n_ch):
        block[:, ch] = (ch + 1) / 100.0          # ch1 -> 0.01, ch30 -> 0.30
    block[10, 8] = -0.5                          # a negative peak on channel 9 (index 8)

    src = u.Ui24Source.__new__(u.Ui24Source)
    src._np = np
    src.channel_levels = []
    src._lvl_hold, src._lvl_t = None, 0.0        # normally __init__'s; see LEVEL_HOLD_S
    src.input_gain = 1.0                         # ditto; unity, so the levels below are the block's
    src.beat_channels, src.beat_mode = [9, 10], "split"
    src.vox_channels = [21]
    published = []
    src.on_levels = published.append

    # Everything after the levels block needs state this bare instance does not have; the
    # levels publish happens first on purpose, so stop there.
    try:
        src._process(np, block)
    except Exception:
        pass

    lv = src.channel_levels
    check("one level per input channel", len(lv) == n_ch, "%d of %d" % (len(lv), n_ch))
    check("...handed to the callback as well", len(published) == 1 and published[0] is lv)
    check("channel 1 lands at index 0", abs(lv[0] - 0.01 * 32767) < 1.0, "%.0f raw" % lv[0])
    check("channel 30 lands at index 29", abs(lv[29] - 0.30 * 32767) < 1.0, "%.0f raw" % lv[29])
    check("a negative peak counts", abs(lv[8] - 0.5 * 32767) < 1.0,
          "channel 9 read %.0f, not its 0.09 positive level" % lv[8])
    check("unassigned channels are published too", lv[14] > 0,
          "channel 15 is in no config anywhere and still meters %.0f" % lv[14])

    print("the levels cross the process boundary intact")
    shared = sl._AudioShared()

    def _publish_levels(levels):
        n = min(len(levels), 32)
        for i in range(n):
            shared.channel_levels[i] = float(levels[i])
        shared.channel_count = n
    _publish_levels(lv)

    det = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)
    det.shared = shared
    out = det.channel_levels
    check("the reader sees exactly what was written", len(out) == n_ch
          and abs(out[29] - lv[29]) < 0.001)
    check("...and stops at the real channel count", len(out) == 30,
          "not the struct's fixed 32, which would draw 2 dead bars")

    print("a mixer bigger than the struct does not corrupt it")
    # The struct is a fixed 32 doubles in BOTH processes; a 64-input mixer must be truncated by
    # the writer, not allowed to run off the end of shared memory.
    _publish_levels([float(i) for i in range(64)])
    check("a 64-input mixer is truncated to 32", det_len(det) == 32, "%d" % det_len(det))
    check("...and the last kept channel is right", abs(det.channel_levels[31] - 31.0) < 0.001)

    print("with no mixer attached there is nothing to draw")
    empty = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)
    empty.shared = sl._AudioShared()
    check("no source means an empty list, not 32 zero bars", empty.channel_levels == [])

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    return 0 if not FAILED else 1


def det_len(det):
    return len(det.channel_levels)


if __name__ == "__main__":
    sys.exit(main())
