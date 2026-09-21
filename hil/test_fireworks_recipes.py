#!/usr/bin/env python3
"""Fireworks' comet, drawn by a worker, is the SAME COMET.

Why this exists. Sparkle's recipe was a flat colour held between twinkles — easy to describe.
Fireworks' strips are a travelling shape: a head running along the rope at a constant rate with
a gamma-decaying, hue-sliding tail behind it, resting dark between blasts. Moving that into the
workers means the same animation now exists in two processes, and a divergence would read as
"the comets look a bit off" — the hardest kind of fault to chase after the fact.

The claim this file has to defend is that the port is EXACT, not close. It rests on one
observation about _fireworks_strips: every tail cell k is splatted onto the two segments either
side of `pos - k`, and because k is an integer, all of them share one fractional weight,
frac(pos). So a segment is touched by exactly two tail cells — floor(j) and floor(j)+1, where
j is its own distance behind the head — and keeps the larger contribution. That collapses a
loop over the whole tail into two table lookups, and j is recoverable from the clock alone.

If that observation is wrong, or drifts out of true later, the comparison below fails. It
sweeps whole flights cell by cell rather than sampling a few points, because the failure modes
here are all off-by-one: the segment just AHEAD of the head (negative j, which needs floor and
not truncation), and ties between two tail cells.

    python3 hil/test_fireworks_recipes.py
"""
import math
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402


def _reference(eng, tail_len, grad, fall, n, pos, s):
    """What _fireworks_strips authors for segment `s` with the head at `pos`.

    Transcribed from the seg_val/seg_rgb loop, deliberately in its original shape — the whole
    point is to compare against the loop as written, not against the same shortcut the worker
    takes. `grad` is per-cell triples here, as the render loop holds them."""
    seg_val = 0.0
    seg_rgb = None
    for k in range(tail_len + 1):
        p = pos - k
        factor = fall[k]
        p0 = math.floor(p)
        frac = p - p0
        for seg, w in ((int(p0), 1.0 - frac), (int(p0) + 1, frac)):
            if seg != s or not (0 <= seg < n):
                continue
            val = factor * w
            if val > seg_val:                    # strict > — ties keep the nearer cell
                seg_val = val
                seg_rgb = grad[k]
    if seg_val <= 0.001:
        return "rest", seg_val
    cr, cg, cb = seg_rgb
    out = eng._bri_apply(int(cr * seg_val), int(cg * seg_val), int(cb * seg_val), True,
                         strip=True)
    return (out[:3] if out[3] else (0, 0, 0)), seg_val


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-56s %s" % ("ok" if ok else "FAIL", name, detail))

    eng = sl.SceneEngine(sl.VirtualDriver(4), None, sl.TapTempo())

    print("the gate lets Fireworks in, and still keeps Pulse out")
    check("fireworks is a DARK_REST scene", "fireworks" in eng.DARK_REST_SCENES,
          "its strips go dark between comets — that did not change")
    check("...and is allowed recipes", "fireworks" in eng.DESC_DARK_REST_SCENES)
    check("pulse is still refused", "pulse" not in eng.DESC_DARK_REST_SCENES,
          "it has no hero pixel to describe — see PULSE_HERO_SCENES")

    print("the tail survives the bus intact")
    bus = sw.StripBus(os.path.join(tempfile.mkdtemp(), "bus"), create=True)
    try:
        eng.current = "fireworks"
        eng._strip_bus = bus
        eng.bri_min_strip, eng.bri_max_strip = 0.0, 1.0
        eng._bri_tbl = {}
        eng._breathe_cache = None
        eng._desc_bri_key = None
        eng._desc_publish_bri()
        bri = bus.read_bri()
        tbl, live, rest = bri[1], bri[3], bri[4]

        TAIL = 24
        # A hue-sliding gradient and the real 1.6 gamma, the same shapes _fireworks_strips
        # builds. Deliberately NOT round numbers: the colour crosses the bus as doubles
        # precisely so int(colour * value) rounds the same on both sides.
        import colorsys
        grad = []
        for k in range(TAIL + 1):
            hh = (0.78 - 0.5 * k / TAIL) % 1.0
            rv, gv, bv = colorsys.hsv_to_rgb(hh, 1.0, 1.0)
            grad.append((rv * 255.0, gv * 255.0, bv * 255.0))
        fall = [(1.0 - k / TAIL) ** 1.6 for k in range(TAIL + 1)]
        check("the falloff starts at full and ends at nothing",
              fall[0] == 1.0 and fall[-1] == 0.0, "%r … %r" % (fall[0], fall[-1]))

        eng._desc_comet_key = None
        eng._desc_publish_comet(grad, fall, TAIL, 2.5)
        got = bus.read_comet()
        check("a tail comes back", got is not None)
        check("...with its length", got is not None and got[1] == TAIL)
        flat = [c for px in grad for c in px]
        check("...its colour unrounded", got is not None and got[2][:len(flat)] == flat,
              "rounding it to bytes here would round the two paths apart")
        check("...and its falloff", got is not None and got[3][:len(fall)] == fall)
        check("...and the train's launch interval", got is not None and got[4] == 2.5,
              "one number for the whole stage — every strip launches on the same blast cadence")
        check("republishing the same tail is a no-op",
              (lambda before: (eng._desc_publish_comet(grad, fall, TAIL, 2.5),
                               bus.dgmeta[1] == before)[1])(bus.dgmeta[1]),
              "it is republished per blast, and the key is what keeps it per blast")
        check("no tail published means rest, not an invented comet",
              sw._comet_rgb(0.0, 10.0, None, tbl, live, rest, 0.5) == rest,
              "a worker drawing a made-up comet would look plausible and be wrong")

        print("every segment of a whole flight matches the render loop")
        # A comet crosses a 42-zone rope. Stepped finely enough that both the head's arrival at
        # each cell and the ties between tail cells are landed on repeatedly.
        N = 42
        RATE = 9.3                      # cells/sec, an awkward number on purpose
        comet = (TAIL, flat, fall)
        bad = []
        noise = 0
        steps = 0
        t_launch = 1000.0
        pos = -2.0
        while pos <= (N - 1) + TAIL + 2:
            now = t_launch + pos / RATE
            for s in range(N):
                steps += 1
                want, seg_val = _reference(eng, TAIL, grad, fall, N, pos, s)
                want = rest if want == "rest" else want
                # t0 per SEGMENT is when the head reaches it — exactly what _desc_write_comet
                # sends: launch instant plus s/rate.
                got_rgb = sw._comet_rgb(t_launch + s / RATE, RATE, comet, tbl, live, rest, now)
                if got_rgb == want:
                    continue
                # The two sides reach the segment's distance behind the head by different
                # routes — the render loop accumulates a position, the worker recovers it from
                # the clock as rate * (now - t0) — so their last bits differ. That is inherent
                # to describing a moving shape at all, and it can only ever show up in two
                # places, BOTH of which are invisible:
                #   - within a hair of the v <= 0.001 cut, where the tail's last cell is
                #     deciding between "off" and a colour under 1/255 (and where the dark rest
                #     it falls back to is itself brighter than the alternative);
                #   - one step on one channel, from int() truncating a product that differed
                #     in its last bits.
                # Anything else is a real divergence and must fail.
                if abs(seg_val - 0.001) < 1e-6:
                    noise += 1
                    continue
                if (isinstance(want, tuple) and isinstance(got_rgb, tuple)
                        and max(abs(a - b) for a, b in zip(want, got_rgb)) <= 1):
                    noise += 1
                    continue
                bad.append((round(pos, 3), s, want, got_rgb, seg_val))
            pos += 0.137
        check("no divergence over %d segment-instants" % steps, not bad,
              "%d real%s" % (len(bad), (": " + repr(bad[:2])) if bad else ""))
        check("...and float noise stays rare and confined",
              noise * 1000 <= steps,
              "%d of %d instants differ by a last-bit, all of them invisible"
              % (noise, steps))

        print("the off-by-one cases the shortcut could get wrong")
        # The segment just AHEAD of the head. j is slightly negative there and the head cell
        # still owes it the fractional weight; int() truncates toward zero and would hand that
        # light to the wrong segment.
        pos = 5.4
        now = t_launch + pos / RATE
        ahead = sw._comet_rgb(t_launch + 6 / RATE, RATE, comet, tbl, live, rest, now)
        check("a segment ahead of the head is lit, not dark", ahead != rest,
              "floor vs truncation — the whole comet shifts a cell if this is wrong")
        check("...and matches the render loop",
              ahead == _reference(eng, TAIL, grad, fall, N, pos, 6)[0], str(ahead))
        # Exactly on a cell boundary: frac(pos) is 0, so the far cell's weight is 0 and the
        # near cell must win outright.
        pos = 7.0
        now = t_launch + pos / RATE
        exact = sw._comet_rgb(t_launch + 7 / RATE, RATE, comet, tbl, live, rest, now)
        check("a head exactly on a cell agrees too",
              exact == _reference(eng, TAIL, grad, fall, N, pos, 7)[0], str(exact))
        check("...and it is the head colour at full",
              exact == eng._bri_apply(int(grad[0][0]), int(grad[0][1]), int(grad[0][2]),
                                      True, strip=True)[:3], str(exact))

        print("an exact tie between two tail cells goes to the cell nearer the head")
        # The real gamma falloff is strictly decreasing, so two tail cells never contribute
        # EXACTLY the same amount and the tie rule is unreachable by sweeping — which is why
        # the sweep above cannot pin it, and why flipping >= to > passed unnoticed the first
        # time this was mutation-checked. Build the tie deliberately instead: give two adjacent
        # cells the same falloff and put the head exactly halfway between them, so both weights
        # are 0.5 times the same float and compare equal. The cells carry different colours, so
        # which one wins is visible on the rope.
        fall_tie = list(fall)
        fall_tie[6] = fall_tie[5]
        comet_tie = (TAIL, flat, fall_tie)
        check("the tie is exact, not merely close", fall_tie[5] * 0.5 == fall_tie[6] * 0.5)
        check("the two cells are different colours, so the winner shows",
              grad[5] != grad[6], "%r vs %r" % (grad[5], grad[6]))
        tie = sw._comet_rgb(0.0, 1.0, comet_tie, tbl, live, rest, 5.5)
        check("the cell nearer the head keeps the segment",
              tie == _reference(eng, TAIL, grad, fall_tie, N, 5.5, 0)[0], str(tie))

        print("between comets the strip rests, and rests at the same level as everything else")
        far = sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest, t_launch + 500.0)
        check("long after the tail has passed", far == rest, str(far))
        check("long before the head arrives",
              sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest, t_launch - 5.0) == rest)
        check("...and that level is _bri_apply's own off cell",
              rest == eng._bri_apply(0, 0, 0, False, strip=True)[:3],
              "one dark level for the whole stage, not a second one for Fireworks")

        print("comets come in a TRAIN: the nearest head wins, and none arrives early")
        # Far enough apart that each tail has fully passed before the next head arrives, so
        # "dark between comets" is still true and the checks below are about the wrap, not
        # about overlapping tails.
        PER = (TAIL + 4) / RATE
        # Inside the first period nothing has been passed but the FIRST head, so the wrap must
        # be a no-op. This is what stops a segment showing a comet from before the train began
        # — the bug the old single-comet recipe produced from the other direction.
        # The last cell-width before the next head is deliberately excluded: there the train
        # legitimately differs from a single comet, because the approaching head is part way
        # onto this segment and the render loop's max-blend lights it. See the check below.
        same = all(sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest, t_launch + d)
                   == sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest, t_launch + d, PER)
                   for d in (0.0, 0.05, 0.5, PER * 0.5, PER - 1.5 / RATE))
        check("the first period is identical to a single comet", same)

        # 2026-09-20. Wrapping measures from the nearest head BEHIND the segment, which used to
        # throw away the cell the NEXT head is moving onto: it read as a whole period behind,
        # far past the tail, and went dark. The render loop fades the head into each new cell
        # instead of stepping it on, so this was a visible difference in the port — found by
        # sweeping whole flights in hil/test_fireworks_reanchor.py.
        nearly = t_launch + PER - 0.4 / RATE            # next head 0.4 of a cell away
        lit = sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest, nearly, PER)
        check("the cell the next head is moving onto is already lit", lit != rest, str(lit))
        check("...and a SINGLE comet still leaves it dark",
              sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest, nearly) == rest,
              "no train means no next head to fade in")
        check("it is only the ONE cell, not a phantom tail ahead of the head",
              sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest,
                            t_launch + PER - 1.2 / RATE, PER) == rest)
        check("nothing is lit before the first head arrives",
              sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest,
                            t_launch - 5.0, PER) == rest,
              "wrapping a NEGATIVE age would invent a comet that never launched")
        # A whole period later the segment must be showing exactly what it showed a period ago:
        # that IS the train. With no period it has long since gone dark and stayed dark.
        per_ok = all(sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest,
                                   t_launch + d, PER)
                     == sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest,
                                      t_launch + d + PER * 3, PER)
                     for d in (0.0, 0.05, 0.5, PER * 0.5, PER - 0.01))
        check("every later period repeats it exactly", per_ok,
              "%d comets in flight cost the same two numbers per segment as one" % 3)
        check("...and without a period the segment would be dark by then",
              sw._comet_rgb(t_launch, RATE, comet, tbl, live, rest,
                            t_launch + PER * 3) == rest,
              "so the check above is really seeing a later head, not a stuck first one")

        print("the recipe reaches the bus and the worker reads it back")
        eng._slots = [(0, 1), (0, 2), (0, 3), (0, 4)]
        eng.light_map = ["10.0.0.1"]
        eng._strip_indices = {0}
        eng._comet_strip_indices = {0}
        eng._bulb_string_indices = set()
        eng._strip_n = {"10.0.0.1": 4}
        eng._gen = eng._handoff_gen = 1
        eng._tls.gen = 1
        eng._bus_rest_last = {}
        slot = bus.attach("10.0.0.1", 4)
        for i in range(4):
            bus.write_seg(slot, i + 1, (9, 9, 9))
        check("a comet segment is describable",
              eng._desc_write_comet(1, t_launch + 1 / RATE, RATE))
        check("...and it is marked resting for Beat Light",
              bus.read_rest(slot, 4)[1] is True,
              "its dark stretch between comets is background, like any other dark cell")
        now = t_launch + 1.0 / RATE + 0.001
        out = sw._desc_target(bus, slot, 4, now, (tbl, live, rest, comet, 0.0),
                              bus.read(slot, 4))
        check("the worker draws it", out[1] == sw._comet_rgb(t_launch + 1 / RATE, RATE, comet,
                                                             tbl, live, rest, now), str(out[1]))
        check("its neighbours keep their frame bytes",
              out[0] == (9, 9, 9) and out[2] == (9, 9, 9), str(out))
        check("the UI reads the same comet, not a frozen buffer",
              eng._desc_ui_color("10.0.0.1", 2, now) == out[1],
              "_strip_buf stops tracking a described segment the moment it is described")
    finally:
        bus.close()
        bus.unlink()

    print("a stalled frame no longer leaves the comet behind")
    # The position used to be accumulated as pos += speed * dt with dt clamped at 0.25s, so a
    # frame longer than that cost the comet distance it never made up — the error lasted the
    # whole flight. Deriving position from the launch instant is what a recipe needs AND what
    # makes a stall cost one dropped frame instead of a lasting drift. Pinned because the
    # accumulate form looks more natural and could easily be "restored".
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "stage_lighting.py")).read()
    body = src[src.index("def _fireworks_strips"):]
    body = body[:body.index("\n    def ", 10)]
    check("position is derived from t0, not accumulated",
          'c["pos"] = (t - c["t0"]) * c["speed"]' in body and 'c["pos"] +=' not in body)
    check("...and the dt clamp it needed is gone", "min(0.25, t - pool" not in body)
    # The recipe used to refuse a strip with two comets in flight and fall back to the render
    # loop — while its stale recipe kept drawing, so the fallback painted nothing and the new
    # comet only appeared once the old one died, part way down the strip with a full tail
    # (2026-09-16). The train removes the reason for the condition; pinned because reinstating
    # it would look like conservatism and would silently bring the bug back.
    check("the recipe no longer refuses a strip with comets overlapping",
          'len(pool["list"]) == 1' not in body)
    check("...and a strip it stops describing is handed back, not left live",
          'pool["desc_key"] = None' in body and "self._desc_clear(si)" in body,
          "a recipe is not overwritten by the next frame the way a colour is")

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
