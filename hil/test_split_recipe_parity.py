#!/usr/bin/env python3
"""Split's comet trail is a sawtooth — prove the recipe form is the SAME curve.

Split never looked like a recipe candidate because its envelope is written in terms of wipe
POSITION, not time:

    frac = 1.0 - (cyc - j) / (2 * (n - j))          cyc advances 1 per beat_s seconds

The recipe form states it once as (t0, tau) and lets the worker evaluate _saw_frac. The claim
this file pins is that the two are algebraically identical, with

    tau = 2 * (n - j) * beat_s
    t0  = now - (cyc - j) * beat_s

If that is wrong the comet trail decays at the wrong rate — a visual change nobody asked for,
and one that would be very hard to attribute after the fact.

    python3 hil/test_split_recipe_parity.py
"""
import bisect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    saw = sl.SceneEngine._saw_frac
    worst = 0.0
    worst_at = None
    cases = 0
    # Since 2026-09-21 the wipe's position is WEIGHTED: a strip segment still costs one step,
    # a bulb costs SPLIT_BULB_STEP_MULT of them (the user asked for the front to crawl over
    # bulbs). So "slot index j" in the formulas above became "weighted distance W[j] along the
    # track", and the total n became WT. The claim is unchanged and so is the algebra; what
    # this sweep now has to cover is tracks where consecutive slots are NOT one step apart.
    MULT = 10.0

    def weights(pattern):
        """(W, WT) for a track described as a string of 'b' (bulb) and 's' (segment)."""
        W, tot = [], 0.0
        for c in pattern:
            W.append(tot)
            tot += MULT if c == 'b' else 1.0
        return W, tot

    # Sweep the real shape of the scene: rig shapes, both legs of the ping-pong, every slot
    # behind the front, and a range of step times.
    tracks = [
        's' * 8,                       # strips only — the pre-weighting case, unchanged
        'b' * 6,                       # bulbs only
        'bbss' * 5,                    # alternating, the awkward one
        'b' * 4 + 's' * 42 + 'b' * 2,  # the real rig's shape: a few bulbs, a long rope
    ]
    for pattern in tracks:
        W, WT = weights(pattern)
        n = len(pattern)
        period = 2 * WT
        for beat_s in (0.05, 0.12, 0.5, 1.0, 3.0):
            for cyc_i in range(0, int(period * 4)):
                cyc = cyc_i / 4.0
                boundary = cyc if cyc <= WT else period - cyc
                b_int = min(max(bisect.bisect_right(W, boundary) - 1, 0), n - 1)
                now = 1000.0 + cyc * beat_s      # arbitrary epoch; only differences matter
                for j in range(0, b_int):
                    remaining = WT - W[j]
                    if remaining <= 0:
                        continue
                    want = 1.0 - (cyc - W[j]) / (2.0 * remaining)
                    got = saw(now - (cyc - W[j]) * beat_s, 2.0 * remaining * beat_s, now)
                    cases += 1
                    d = abs(want - got)
                    if d > worst:
                        worst, worst_at = d, (n, beat_s, cyc, j, want, got)
    check("the recipe form is the same curve, everywhere", worst < 1e-9,
          "%d cases, worst |diff| = %.3g%s" % (
              cases, worst, "" if worst_at is None else " at n=%d beat_s=%g cyc=%g j=%d" % worst_at[:4]))

    # Fixture guard: without this the sweep could be all-'s' tracks, where W[j] == j and the
    # weighting is invisible — the generalised claim would then be pinned by nothing.
    Wb, WTb = weights('b' * 6)
    Ws, WTs = weights('s' * 6)
    check("the sweep really does weight bulbs differently", abs(WTb / WTs - MULT) < 1e-9,
          "6 bulbs = %g steps, 6 segments = %g" % (WTb, WTs))

    # The envelope must be FULL as the front passes and EXHAUSTED as it reverts, or the trail
    # would be the wrong length regardless of its shape being right.
    W, WT = weights('bsssbsssbsssbss')
    beat_s = 0.4
    for j in (0, 7, 14):
        tau = 2.0 * (WT - W[j]) * beat_s
        at_pass = saw(0.0, tau, 0.0)                              # cyc == W[j]
        at_revert = saw(0.0, tau, (2 * WT - W[j] - W[j]) * beat_s)  # cyc == 2WT - W[j]
        check("slot %2d: full as the front passes, dark as it reverts" % j,
              abs(at_pass - 1.0) < 1e-9 and at_revert <= 1e-9,
              "pass=%.3f revert=%.3f" % (at_pass, at_revert))

    print("the scene actually uses it")
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "stage_lighting.py")).read()
    body = src[src.index("def _split_loop"):]
    body = body[:body.index("\n    def ", 10)]
    check("_split_loop describes the trail", "desc_prim.add(light_idx)" in body)
    check("...and releases it when the front reverts", "self._desc_clear(light_idx)" in body,
          "otherwise the worker decays the old primary under the secondary")
    check("...and restates when the step time moves", "DESC_TAU_TOL" in body)
    check("...in weighted steps, not slot indices", "w_cum[j]" in body and "SPLIT_BULB_STEP_MULT" in body,
          "the trail must be measured the same way the front moves")

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
