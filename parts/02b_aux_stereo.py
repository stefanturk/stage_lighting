"""USB Aux as one stereo input for video_streamer (2026-12-02, the owner: "two identical USB Aux should combine into stereo").

The left dongle and the right dongle are read by two capture loops (kick and snare), each as mono, in ~0.5 s bursts that do
not arrive at the same moments. AuxStereo pairs them into one stereo stream: each side's samples are lined up by WHEN they
were recorded, estimated as (arrival time - samples so far / rate), taking the earliest-looking value over the last 20 s (a
late burst only ever makes it look later). The dongles' USB endpoints are synchronous (clocked by the USB bus), so their
clocks do not really drift apart; a drift is still followed, within a few tens of milliseconds at 0.1%. When the two disagree by more than a few milliseconds the side that is
ahead loses its oldest samples, which also takes care of two clocks drifting apart. A side that stops for over SOLO_S lets
the other one go out alone in mono, as it did before; one dongle only is mono from the start.
"""
import array as _as_array
import collections as _as_collections
import threading as _as_threading
import time as _as_time


def _interleave(left, right):
    """Two equally long runs of int16 mono samples -> one run of stereo frames (L, R)."""
    a = _as_array.array("h", left)
    b = _as_array.array("h", right)
    out = _as_array.array("h", bytes(2 * len(left)))
    out[0::2] = a
    out[1::2] = b
    return out.tobytes()


class AuxStereo(object):
    WINDOW_S = 20.0      # how far back the earliest-looking arrival is looked for (40 bursts: one of them came on time)
    TOL_S = 0.003        # left and right further apart than this: line them up again
    SOLO_S = 1.5         # the other side silent this long: this side goes out alone, in mono
    MAX_BUF_S = 2.0      # never hold more than this of one side

    def __init__(self, send, clock=_as_time.monotonic):
        self._send_fn = send            # send(pcm, rate, channels)
        self._clock = clock
        self._lock = _as_threading.Lock()
        self.drops = 0                  # times a side lost samples to line the two up
        self.sends_failed = 0
        self.reset(2)

    def reset(self, sides):
        with self._lock:
            self.sides = int(sides)
            self._buf = [bytearray(), bytearray()]
            self._rate = [None, None]
            self._total = [0, 0]
            self._used = [0, 0]
            self._orig = [_as_collections.deque(), _as_collections.deque()]    # (arrival, when its first sample looks recorded)
            self._first = [None, None]
            self._last = [None, None]

    def restart(self, side, sides):
        """One capture loop (re)opened its dongle: its count starts again; the other side carries on."""
        with self._lock:
            self.sides = int(sides)
            self._buf[side] = bytearray()
            self._rate[side] = None
            self._total[side] = self._used[side] = 0
            self._orig[side].clear()
            self._first[side] = self._last[side] = None

    def buffered_s(self):
        with self._lock:
            return max(len(self._buf[s]) / 2.0 / self._rate[s] for s in (0, 1) if self._rate[s]) if any(self._rate) else 0.0

    def _out(self, pcm, rate, nch):
        try:
            self._send_fn(bytes(pcm), rate, nch)
        except Exception:
            self.sends_failed += 1

    def _origin(self, s):
        return min(v for _, v in self._orig[s])

    def _solo(self, s, rate):
        """Send side s alone (mono) and forget the other side's leftovers."""
        if self._buf[s]:
            self._out(self._buf[s], rate, 1)
            self._used[s] += len(self._buf[s]) // 2
            self._buf[s] = bytearray()
        o = 1 - s
        self._used[o] += len(self._buf[o]) // 2
        self._buf[o] = bytearray()

    def push(self, side, raw, rate):
        """One chunk of int16 mono from dongle `side` (0 = left, 1 = right) at `rate` Hz."""
        if not raw:
            return
        rate = int(rate)
        now = self._clock()
        with self._lock:
            s, o = side, 1 - side
            if self._rate[s] != rate:
                self._rate[s] = rate
            self._buf[s] += raw
            self._total[s] += len(raw) // 2
            if self._first[s] is None:
                self._first[s] = now
            self._last[s] = now
            q = self._orig[s]
            q.append((now, now - self._total[s] / float(rate)))     # a late burst only ever makes this look later
            while now - q[0][0] > self.WINDOW_S:
                q.popleft()
            if self.sides < 2:
                self._solo(s, rate)
                return
            if self._rate[o] is not None and self._rate[o] != rate:
                self._buf[1] = bytearray()               # two different rates cannot be paired: the left side, as before
                self._solo(0, self._rate[0])
                return
            other_quiet = (self._last[o] is None and now - self._first[s] > self.SOLO_S) or \
                          (self._last[o] is not None and now - self._last[o] > self.SOLO_S)
            if other_quiet:
                self._solo(s, rate)
                return
            if self._rate[o] is None:
                self._cap(s, rate)
                return
            # line the two up by when their oldest held samples were recorded
            head = [self._origin(k) + self._used[k] / float(rate) for k in (0, 1)]
            diff = head[0] - head[1]
            if abs(diff) > self.TOL_S:
                early = 1 if diff > 0 else 0             # that side's oldest samples are from before the other's
                n = min(int(round(abs(diff) * rate)), len(self._buf[early]) // 2)
                if n > 0:
                    del self._buf[early][:2 * n]
                    self._used[early] += n
                    self.drops += 1
            n = min(len(self._buf[0]), len(self._buf[1])) // 2
            if n > 0:
                self._out(_interleave(bytes(self._buf[0][:2 * n]), bytes(self._buf[1][:2 * n])), rate, 2)
                del self._buf[0][:2 * n]
                del self._buf[1][:2 * n]
                self._used[0] += n
                self._used[1] += n
            self._cap(s, rate)

    def _cap(self, s, rate):
        extra = len(self._buf[s]) // 2 - int(self.MAX_BUF_S * rate)
        if extra > 0:
            del self._buf[s][:2 * extra]
            self._used[s] += extra
            self.drops += 1


def _aux_stereo_send(pcm, rate, nch):
    import ui24_audio
    ui24_audio.TAP.send_aux(pcm, rate, nch)


AUX_STEREO = AuxStereo(_aux_stereo_send)     # the one the capture child's two dongle loops share
