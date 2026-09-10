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
    # Sweep the real shape of the scene: rig sizes, both legs of the ping-pong, every slot
    # behind the front, and a range of step times.
    for n in (8, 15, 20, 68):
        period = 2 * n
        for beat_s in (0.05, 0.12, 0.5, 1.0, 3.0):
            for cyc_i in range(0, period * 4):
                cyc = cyc_i / 4.0
                boundary = cyc if cyc <= n else period - cyc
                b_int = int(boundary)
                now = 1000.0 + cyc * beat_s      # arbitrary epoch; only differences matter
                for j in range(0, b_int):
                    if n - j <= 0:
                        continue
                    want = 1.0 - (cyc - j) / (2.0 * (n - j))
                    got = saw(now - (cyc - j) * beat_s, 2.0 * (n - j) * beat_s, now)
                    cases += 1
                    d = abs(want - got)
                    if d > worst:
                        worst, worst_at = d, (n, beat_s, cyc, j, want, got)
    check("the recipe form is the same curve, everywhere", worst < 1e-9,
          "%d cases, worst |diff| = %.3g%s" % (
              cases, worst, "" if worst_at is None else " at n=%d beat_s=%g cyc=%g j=%d" % worst_at[:4]))

    # The envelope must be FULL as the front passes and EXHAUSTED as it reverts, or the trail
    # would be the wrong length regardless of its shape being right.
    n, beat_s = 15, 0.4
    for j in (0, 7, 14):
        tau = 2.0 * (n - j) * beat_s
        at_pass = saw(0.0, tau, 0.0)                       # cyc == j
        at_revert = saw(0.0, tau, (2 * n - j - j) * beat_s)  # cyc == 2n - j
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

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
