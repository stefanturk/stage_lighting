#!/usr/bin/env python3
"""_SessionMetrics.snapshot: same numbers, without wedging the instrument.

snapshot() feeds the Health panel AND hil/thresholds.py, so the values it returns are load
bearing — a decimation change that quietly shifted them would move every threshold underneath
us at the same time, and nothing would look wrong. Every value assertion here is therefore
against an INDEPENDENT reference implementation written from the docstring, not against a
recorded output of the code under test; comparing the code to itself would pass just as
happily after a rewrite broke it.

The last two tests are the actual bug. Decimating inside the ring lock made one slow reader
block `add_sample`, i.e. the 1Hz sampler, i.e. every other series in the file — measured
2026-09-10 on the live rig as /metrics returning nothing at all for 30s+ while `?events=1`
(which never touches the ring) answered in 0.9s.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-52s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def reference(ring, since, max_points):
    """What snapshot is specified to return, written out longhand.

    Deliberately the slow, obvious version: `since` is the first index the caller has NOT seen,
    the window is clamped to what the ring still holds, and a decimation bucket reports max for
    a spike detector and mean for everything else."""
    seq, n = ring.seq, ring.n
    first = max(int(since), seq - n, 0)
    count = seq - first
    if count <= 0:
        return {"first": seq, "next": seq, "stride": 1,
                "series": {name: [] for name in ring.names}}
    stride = 1 if count <= max_points else -(-count // max_points)   # ceil
    series = {}
    for name in ring.names:
        buf = ring._buf[name]
        flat = [buf[(first + k) % n] for k in range(count)]
        if stride == 1:
            picked = flat
        else:
            picked = []
            for k in range(0, count, stride):
                chunk = flat[k:k + stride]
                picked.append(max(chunk) if name in sl.TM_SERIES_MAX
                              else sum(chunk) / len(chunk))
        series[name] = [round(x, 4) for x in picked]
    return {"first": first, "next": seq, "stride": stride, "series": series}


def fill(ring, count, fn):
    """Write `count` samples, value fn(i) for every series."""
    for i in range(count):
        ring.add_sample({name: fn(i) for name in ring.names})


def same(a, b):
    if a["first"] != b["first"] or a["next"] != b["next"] or a["stride"] != b["stride"]:
        return False, "header %s vs %s" % (
            (a["first"], a["next"], a["stride"]), (b["first"], b["next"], b["stride"]))
    for name in a["series"]:
        if a["series"][name] != b["series"][name]:
            return False, "%s: %s... vs %s..." % (
                name, a["series"][name][:4], b["series"][name][:4])
    return True, ""


def main():
    print("values match the specification, window by window")

    # Under the ring's depth: every sample survives, stride 1, no wrap.
    r = sl._SessionMetrics(window_s=300, sample_s=1.0)
    fill(r, 200, lambda i: i * 0.5)
    ok, why = same(r.snapshot(0), reference(r, 0, sl.TM_MAX_POINTS))
    check("a partially-filled ring, whole history", ok, why or "%d samples" % r.seq)

    # The cursor contract: passing `next` straight back yields no overlap and no gap.
    half = r.snapshot(0)["next"] // 2
    ok, why = same(r.snapshot(half), reference(r, half, sl.TM_MAX_POINTS))
    check("...and from a mid-history cursor", ok, why or "since=%d" % half)

    # Past the end of the ring: the caller is up to date. Must be cheap and must still hand
    # back a usable cursor, or an incremental poller has nothing to poll with next time.
    s = r.snapshot(r.seq + 1000)
    check("a cursor beyond the newest sample returns empty",
          s["next"] == r.seq and all(v == [] for v in s["series"].values()),
          "next=%d" % s["next"])

    # WRAPPED. The read range straddles the end of the array, which is where an off-by-one in
    # index arithmetic hides — and the only case the modulo in the original existed for.
    r2 = sl._SessionMetrics(window_s=120, sample_s=1.0)
    fill(r2, int(r2.n * 2.5), lambda i: (i % 97) * 1.0)
    ok, why = same(r2.snapshot(0), reference(r2, 0, sl.TM_MAX_POINTS))
    check("a wrapped ring, whole history", ok, why or "seq=%d n=%d" % (r2.seq, r2.n))

    # A `since` older than the ring still holds must clamp to what survives, not read garbage
    # off the front of the array.
    ok, why = same(r2.snapshot(1), reference(r2, 1, sl.TM_MAX_POINTS))
    check("...asked for more history than it kept", ok,
          why or "clamped to first=%d" % r2.snapshot(1)["first"])

    print("decimation")

    # Forced decimation: a bucket must report MAX for a spike detector and MEAN for the rest.
    # Averaging a 400ms stall across a 20-sample bucket erases the thing the panel exists to
    # find, which is why TM_SERIES_MAX exists at all.
    r3 = sl._SessionMetrics(window_s=4000, sample_s=1.0)
    fill(r3, 3000, lambda i: float(i % 50))
    s = r3.snapshot(0, max_points=100)
    ok, why = same(s, reference(r3, 0, 100))
    check("stride > 1 matches the specification", ok, why or "stride=%d" % s["stride"])
    check("...and it actually decimated", s["stride"] > 1 and len(s["series"]["cpu_load1"]) <= 100,
          "stride=%d, %d points" % (s["stride"], len(s["series"]["cpu_load1"])))

    spike = next(iter(sl.TM_SERIES_MAX))
    calm = next(n for n in sl.TM_SERIES if n not in sl.TM_SERIES_MAX)
    check("a spike detector reports its bucket's max, not its mean",
          max(s["series"][spike]) > max(s["series"][calm]),
          "%s peaks %.1f vs %s %.1f" % (spike, max(s["series"][spike]),
                                        calm, max(s["series"][calm])))

    print("the sampler keeps running while a big read is served")

    # THE BUG. Build a deep ring by writing the arrays directly — add_sample'ing 40k samples
    # would itself take longer than the thing being measured, and the values are irrelevant
    # here, only the depth is.
    big = sl._SessionMetrics(window_s=40000, sample_s=1.0)
    for name in big.names:
        buf = big._buf[name]
        for i in range(0, big.n, 7):     # sparse: enough variation to defeat any shortcut
            buf[i] = float(i % 1000)
    big.seq = big.n

    ticks = [0]
    stop = threading.Event()

    def sampler():
        """Stands in for _metrics_sampler: writes as fast as it can, counted."""
        vals = {name: 1.0 for name in big.names}
        while not stop.is_set():
            big.add_sample(vals)
            ticks[0] += 1

    t = threading.Thread(target=sampler, daemon=True)
    t.start()

    # Measure the writer's OWN free-running rate first. Comparing "ticks during the read"
    # against an absolute number would just be measuring this machine; comparing it against
    # the same writer moments earlier is what isolates the lock.
    time.sleep(0.3)
    base_t0, base_n = time.time(), ticks[0]
    time.sleep(0.3)
    base_rate = (ticks[0] - base_n) / (time.time() - base_t0)

    before = ticks[0]
    t0 = time.time()
    big.snapshot(1)
    elapsed = time.time() - t0
    during_rate = (ticks[0] - before) / max(1e-6, elapsed)
    stop.set()
    t.join(timeout=2.0)

    check("a full-depth read finishes promptly", elapsed < 2.0,
          "%.2fs for %d samples x %d series" % (elapsed, big.n, len(big.names)))
    # The real fix, and the one a fast machine can still hide: not merely "quick", but "did not
    # hold the ring lock for the whole read". Held throughout, the writer gets a couple of turns
    # in the gaps and its rate collapses to near zero — which is exactly what the 1Hz sampler
    # did on the rig, and why sample_slip_ms spiked whenever anyone opened the Health panel.
    share = during_rate / max(1e-6, base_rate)
    check("...without starving the writer", share > 0.25,
          "writer kept %.0f%% of its own rate (%.0f/s of %.0f/s)"
          % (share * 100, during_rate, base_rate))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
