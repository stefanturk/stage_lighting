#!/usr/bin/env python3
"""Choosing which mixer channel carries the kick must take effect while you are still at the mixer.

Beat channels are baked into Ui24Source when it opens -- they index columns of the audio block --
so changing the setting alone does nothing to a running source. That failure is invisible: a
channel that was saved but never reached the capture child behaves EXACTLY like a channel that
was the wrong choice, and the only way to tell them apart is to restart and try again. Two
debugging sessions have already gone into that gap.

So the rebuild is tested for what actually matters: that the source is torn down (which is what
makes both capture loops fall back and reopen), that the new channels are what the next open
will use, and -- the opposite hazard -- that a no-op change does NOT tear down a working feed
mid-show.

No hardware needed.

    python3 hil/test_beat_channel_repoint.py
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Src(object):
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def _worker(beat=(25, 26)):
    w = sl._AudioCaptureWorker.__new__(sl._AudioCaptureWorker)
    w._ui24_lock = threading.RLock()   # set by __init__, bypassed here
    w.ui24_cfg = {"enabled": True, "beat_channels": list(beat)}
    w._ui24 = _Src()
    w._ui24_next_try = 1e9        # deliberately far in the future: a rebuild must reset this,
    w._ui24_error_since = 12.0    # otherwise the feed stays dark for the whole cooldown
    return w


def main():
    print("a new choice rebuilds the source")
    w = _worker()
    src = w._ui24
    w.set_beat_channels([9, 10])
    check("the running source is torn down", src.closed,
          "closing it is what makes both capture loops reopen")
    check("...and dropped, so the next poll reopens", w._ui24 is None)
    check("the next open will use the new channels",
          w.ui24_cfg["beat_channels"] == [9, 10], "%s" % w.ui24_cfg["beat_channels"])
    check("...immediately, not after a cooldown", w._ui24_next_try == 0.0,
          "a stale cooldown would leave the rig deaf for up to %.0fs" % sl.AUDIO_UI24_RETRY_S)
    check("...with the dead-stream clock cleared", w._ui24_error_since is None)

    print("a change that changes nothing must NOT interrupt the show")
    w = _worker(beat=(9, 10))
    src = w._ui24
    w.set_beat_channels([9, 10])
    check("re-picking the same channels is a no-op", not src.closed and w._ui24 is src)
    w.set_beat_channels([])
    check("an empty list is ignored, not obeyed", not src.closed and w._ui24 is src,
          "a half-filled picker must not silence the beat")

    print("string channel numbers from JSON are accepted")
    # The UI posts JSON; a select's value arrives as a string often enough that an == against
    # ints would quietly rebuild the source on every single poll.
    w = _worker(beat=(9, 10))
    src = w._ui24
    w.set_beat_channels(["9", "10"])
    check("'9' and 9 are the same channel", not src.closed,
          "otherwise the source rebuilds forever and never delivers a block")

    print("with no source open yet it just records the choice")
    w = _worker()
    w._ui24 = None
    w.set_beat_channels([9, 10])
    check("no crash, config updated", w.ui24_cfg["beat_channels"] == [9, 10])

    print("the parent hands it to the child rather than acting locally")
    # self._ui24 lives only in the capture process; a parent that tried to do this itself would
    # update nothing the audio path reads.
    det = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)
    sent = []

    class _Q(object):
        def put_nowait(self, m):
            sent.append(m)
    det.cmd_q = _Q()
    check("set_beat_channels enqueues for the child",
          det.set_beat_channels([9, 10]) and sent == [("set_beat_channels", [9, 10])], "%s" % sent)

    class _Full(object):
        def put_nowait(self, m):
            raise RuntimeError("full")
    det.cmd_q = _Full()
    check("...and reports failure instead of raising", det.set_beat_channels([1, 2]) is False,
          "the UI says 'restart to apply' rather than claiming success")

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
