#!/usr/bin/env python3
"""Fireworks: a comet in flight must not be erased when the next blast re-anchors the train.

Reported from the rig 2026-09-20: "Fireworks at ultra on some BPM makes every other commet die
at the midpoint. This doesnt happen on the other ones."

It was real, and it happened at EVERY speed -- ultra is just where nothing else covers the hole.
Each blast sets `pool["anchor"] = t` and the strip is re-described with `t0 = anchor + k / speed`
per segment: the instant the train's first head reaches spatial index k. At the moment of a blast
that value is in the FUTURE for every segment past index 0. strip_worker._comet_rgb deliberately
refuses to wrap a negative age --

    if period > 0.0 and age >= 0.0:
        age -= period * (age // period)

-- documented as "a segment can never show a phantom comet from before the train actually
started". So those segments fell through to rest_color and went dark, throwing away the previous
blast's SECOND comet, which at that exact instant is a little past the middle of the strip.

The fix back-dates the published t0 by whole train periods (comet_desc_t0). That is
phase-preserving, because the worker measures age modulo `period` and the blast interval is
exactly FIREWORKS_COMETS_PER_BLAST periods -- the same head instants, just no longer in the
future. strip_worker.py is untouched; its guard is right for the single-comet and entry cases.

This drives the real strip_worker._comet_rgb against the real render-loop tail maths, sweeping
whole blast boundaries frame by frame. The gap it fills: hil/test_fireworks_recipes.py pins the
worker's output only WITHIN one description and never crosses a re-anchor, which is how this
shipped.

    python3 hil/test_fireworks_reanchor.py
"""
import inspect as _i
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-56s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def tier(speed_idx, n, beat_s):
    """Everything _fireworks_strips derives for one strip at one speed setting."""
    spread_s = max(0.05, beat_s * sl.SceneEngine.SPEED_EXPLODE[speed_idx])
    period = max(0.05, spread_s / sl.SceneEngine.FIREWORKS_COMETS_PER_BLAST)
    tail_frac = sl.SceneEngine.STRIP_COMET_TAIL_FRAC[speed_idx]
    tail_len = max(1, int(round(n * tail_frac)))
    speed = max(1.0, n / max(0.05, spread_s * sl.SceneEngine.STRIP_COMET_CROSS_FRAC))
    fall = [(1.0 - k / tail_len) ** 1.6 for k in range(tail_len + 1)]
    # The blast interval. The train relaunches from index 0 every `period`; a blast re-anchors it.
    blast_s = period * sl.SceneEngine.FIREWORKS_COMETS_PER_BLAST
    return spread_s, period, tail_len, speed, fall, blast_s


def render_val(heads, n, tail_len, fall, seg, t):
    """What _fireworks_strips' seg_val loop authors for `seg` — the truth the worker must match.

    Transcribed from the loop as written (splat every tail cell onto the two segments either
    side of pos - k, keep the largest), not from the worker's two-lookup shortcut."""
    best = 0.0
    for t0 in heads:
        pos = (t - t0) * RATE
        for k in range(tail_len + 1):
            p = pos - k
            p0 = math.floor(p)
            frac = p - p0
            for s, w in ((int(p0), 1.0 - frac), (int(p0) + 1, frac)):
                if s == seg and 0 <= s < n:
                    best = max(best, fall[k] * w)
    return best


RATE = 0.0   # set per tier; render_val reads it


def sweep(n, beat_s, speed_idx, back_date):
    """Walk two blast intervals frame by frame and count segments the worker blanks while the
    render loop says a comet is on them.

    `back_date` False reproduces the pre-fix publish exactly, so the same sweep proves the
    fixture really does catch the bug."""
    global RATE
    spread_s, period, tail_len, speed, fall, blast_s = tier(speed_idx, n, beat_s)
    RATE = speed
    # A flat gradient with real hue (not greyscale, which would send _bri_lut_apply down its
    # borrow-the-scene-colour branch) and a straight-through brightness table: this test is about
    # whether a segment is DRAWN at all, so the colour maths is deliberately kept out of the way.
    grad = [255, 40, 0] * (tail_len + 1)
    comet = (tail_len, grad, fall)
    tbl = [i / 255.0 for i in range(256)]
    live = (255, 40, 0)
    worst = (0, None)

    t = 0.0
    anchor = 0.0
    published = {}          # spatial index -> t0 handed to the worker
    heads = []              # launch instants of every comet in the train
    next_launch = 0.0
    dark = 0
    lit_checked = 0
    dt = 1.0 / 40.0         # the scene loop's own frame rate
    while t <= 2.5 * blast_s:
        if t >= anchor + blast_s - 1e-9 and t > 0:
            anchor = t                     # the blast re-anchors the train
            next_launch = t
            published = {}
        while next_launch <= t + 1e-9:
            heads.append(next_launch)
            next_launch += period
        heads = [h for h in heads if (t - h) * speed <= (n - 1) + tail_len + 2]
        if not published:
            for k in range(n):
                published[k] = (sl.comet_desc_t0(anchor, k, speed, period, t) if back_date
                                else anchor + k / speed)
        for seg in range(n):
            want = render_val(heads, n, tail_len, fall, seg, t)
            if want <= 0.001:
                continue                    # the render loop says dark too — nothing to compare
            lit_checked += 1
            got = sw._comet_rgb(published[seg], speed, comet, tbl, live, "REST", t, period)
            if got == "REST":
                dark += 1
                if seg > (worst[1] or -1):
                    worst = (dark, seg)
        t += dt
    return dark, lit_checked, worst[1], n


def main():
    beat_s = 0.5                                    # 120 BPM
    print("the back-date itself")
    # 42 segments, ultra, at 120 BPM — the reported case.
    spread_s, period, tail_len, speed, _fall, blast_s = tier(3, 42, beat_s)
    now = 100.0
    plain = [now + k / speed for k in range(42)]
    dated = [sl.comet_desc_t0(now, k, speed, period, now) for k in range(42)]
    check("no published t0 is ever in the future", all(d <= now + 1e-9 for d in dated),
          "latest %.4fs before now" % (now - min(dated)))
    check("...and the plain expression was, for almost every segment",
          sum(1 for p in plain if p > now) == 41, "%d of 42 segments"
          % sum(1 for p in plain if p > now))
    off = [round((p - d) / period, 9) for p, d in zip(plain, dated)]
    check("every one moved by a WHOLE number of train periods",
          all(abs(o - round(o)) < 1e-9 for o in off), "offsets %s" % sorted(set(off))[:5])
    check("so the worker sees the identical phase", all(o >= 0 for o in off))
    past = sl.comet_desc_t0(now - 10.0, 0, speed, period, now)
    check("a t0 already in the past is left alone", abs(past - (now - 10.0)) < 1e-12)
    check("period 0 (a single comet) is left alone",
          sl.comet_desc_t0(now, 5, speed, 0.0, now) == now + 5 / speed)

    print("and on the rig's strips, no comet is erased mid-flight")
    for n in (42, 45):
        for idx, label in enumerate(("slow", "med", "fast", "ultra")):
            dark, checked, at, _n = sweep(n, beat_s, idx, back_date=True)
            check("%d segments, %s" % (n, label), dark == 0,
                  "%d of %d lit segment-frames blanked%s"
                  % (dark, checked, (", furthest at segment %s" % at) if at else ""))

    print("the same sweep on the OLD publish — proving it catches the bug")
    for idx, label in enumerate(("slow", "med", "fast", "ultra")):
        dark, checked, at, n = sweep(42, beat_s, idx, back_date=False)
        check("%s: the old code really did blank a flying comet" % label, dark > 0,
              "%d of %d lit segment-frames went dark, from segment %s (%.0f%% along)"
              % (dark, checked, at, 100.0 * (at or 0) / (n - 1)))

    print("the scene publishes through the helper, and the worker is untouched")
    src = _i.getsource(sl.SceneEngine._fireworks_strips)
    check("the comet description is back-dated", "comet_desc_t0(" in src)
    check("the raw expression is gone", 'pool["anchor"] + k / speed' not in src)
    wsrc = _i.getsource(sw._comet_rgb)
    check("the worker still refuses a negative age",
          "if period > 0.0 and age >= 0.0:" in wsrc,
          "its guard is right for the single-comet and entry cases")

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
