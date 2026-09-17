#!/usr/bin/env python3
"""The worker's envelope must produce the SAME BYTES as the render loop's (Lever B, step 2).

Lever B moves the sawtooth brightness envelope out of the render loop and into the strip
workers, so they can evaluate their own 40Hz frames instead of being painted every frame. That
means the same arithmetic now exists in two processes, and a silent divergence between them
reads as "the strips look slightly wrong sometimes" — close to undebuggable after the fact.
hil/test_strip_slew_parity.py exists for exactly this reason and is this file's template.

The reference is not a transcription: it calls the REAL SceneEngine methods
(_saw_frac / _set_slot_env's authoring / _bri_apply), so a future change to either side that
does not change the other fails here.

    python3 hil/test_envelope_parity.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402


def _reference(eng, r, g, b, frac, peak):
    """What the main process writes to the bus for one enveloped strip segment today.

    Mirrors _set_slot_env -> (_set_slot's plain path) -> _bri_apply(strip=True). The parts of
    _set_slot skipped here are the ones main keeps: holds, rollouts, entry gates, crossfade
    blends. A described segment is by construction not under any of them."""
    m = max(r, g, b)
    if m > 0:
        f = 0.0 if frac < 0.0 else (1.0 if frac > 1.0 else frac)
        target_v = eng.BRI_REF_MIN + (peak - eng.BRI_REF_MIN) * f
        scale = (target_v * 255.0) / m
        r, g, b = int(r * scale), int(g * scale), int(b * scale)
    return eng._bri_apply(r, g, b, True, strip=True)


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-56s %s" % ("ok" if ok else "FAIL", name, detail))

    eng = sl.SceneEngine(sl.VirtualDriver(4), None, sl.TapTempo())
    eng.current = "disco"          # a real recipe scene: not 'off', not a DARK_REST scene

    print("the constant is shared, not copied")
    check("BRI_REF_MIN has one value", sl.SceneEngine.BRI_REF_MIN == sw.BRI_REF_MIN,
          "%r vs %r" % (sl.SceneEngine.BRI_REF_MIN, sw.BRI_REF_MIN))

    print("_saw_frac is identical across the process boundary")
    bad = []
    for t0 in (0.0, 1234567.0):
        for tau in (0.0, 0.05, 0.5, 2.0):
            for dt in (-0.1, 0.0, 0.001, 0.02, 0.25, 0.499, 0.5, 1.0, 3.0):
                a = sl.SceneEngine._saw_frac(t0, tau, t0 + dt)
                c = sw._saw_frac(t0, tau, t0 + dt)
                if a != c:
                    bad.append((t0, tau, dt, a, c))
    check("every (t0, tau, now) agrees exactly", not bad, "%d disagreement(s)" % len(bad))

    print("the full envelope agrees for every colour x window x freshness")
    colours = [(255, 0, 0), (0, 255, 0), (12, 200, 255), (200, 100, 50), (255, 255, 255),
               (1, 1, 1), (0, 0, 0), (128, 129, 130), (255, 254, 253), (7, 3, 0)]
    windows = [(0.0, 1.0), (0.0, 0.5), (0.25, 1.0), (0.5, 0.6), (1.0, 1.0), (0.0, 0.0)]
    fracs = [0.0, 0.001, 0.1, 0.25, 0.5, 0.75, 0.999, 1.0]
    peaks = [1.0, 0.70, 0.5, 0.2]
    n = 0
    bad = []
    for (bmin, bmax) in windows:
        eng.bri_min_strip, eng.bri_max_strip = bmin, bmax
        eng._bri_tbl = {}                      # force the table to rebuild for this window
        tbl, ceiling, _eff_min = eng._bri_new_v_table(True)
        live = eng.live_color
        for col in colours:
            for frac in fracs:
                for peak in peaks:
                    n += 1
                    want = _reference(eng, col[0], col[1], col[2], frac, peak)
                    # the worker's path, from the values that actually cross the bus
                    qpeak = int(round(peak * 255.0)) / 255.0
                    r, g, b = sw._env_rgb(col[0], col[1], col[2], frac, qpeak)
                    got = sw._bri_lut_apply(r, g, b, tbl, live)
                    wr, wg, wb, won = want[:4]
                    if peak != qpeak:
                        # peak is quantised to 1/255 on the bus; compare against the reference
                        # fed the SAME quantised peak, so this measures divergence and not
                        # the (deliberate, documented) quantisation.
                        wr, wg, wb, won = _reference(eng, col[0], col[1], col[2], frac, qpeak)[:4]
                    if (wr, wg, wb, won) != got:
                        bad.append(((bmin, bmax), col, frac, peak, (wr, wg, wb, won), got))
    check("byte-for-byte across %d combinations" % n, not bad,
          "%d disagreement(s)%s" % (len(bad), (": " + repr(bad[:2])) if bad else ""))

    print("peak survives the trip across the bus")
    check("1/255 is finer than the 8-bit output it drives",
          abs(int(round(0.70 * 255.0)) / 255.0 - 0.70) < 1.0 / 255.0)

    print("a described segment overrides the frame bytes; its neighbours do not")
    import tempfile
    bus = sw.StripBus(os.path.join(tempfile.mkdtemp(), "bus"), create=True)
    try:
        eng.bri_min_strip, eng.bri_max_strip = 0.0, 1.0
        eng._bri_tbl = {}
        tbl, ceiling, _eff_min = eng._bri_new_v_table(True)
        bus.set_bri_table(tbl, ceiling, eng.live_color)
        got = bus.read_bri()
        check("the table crosses the bus intact", got is not None and got[1] == list(tbl))
        check("...with its ceiling and live colour",
              got[2] == ceiling and tuple(int(v) for v in got[3]) == tuple(eng.live_color))

        slot = bus.attach("10.0.0.1", 4)
        frame = [(9, 9, 9)] * 4
        for i, c in enumerate(frame):
            bus.write_seg(slot, i + 1, c)
        now = 1000.0
        bus.write_desc(slot, 2, (255, 0, 0), t0=now, tau=1.0, peak=1.0)
        out = sw._desc_target(bus, slot, 4, now, (got[1], got[3], got[4], None, 0.0), bus.read(slot, 4))
        check("the described segment is evaluated, not read",
              out[1] == _reference(eng, 255, 0, 0, 1.0, 1.0)[:3], str(out[1]))
        check("undescribed segments keep their frame bytes",
              out[0] == (9, 9, 9) and out[2] == (9, 9, 9) and out[3] == (9, 9, 9), str(out))

        print("the envelope actually moves between render frames")
        vals = []
        for k in range(6):
            o = sw._desc_target(bus, slot, 4, now + k * 0.025,
                                (got[1], got[3], got[4], None, 0.0), bus.read(slot, 4))
            vals.append(o[1][0])
        check("six worker ticks give six different reds, with no repaint",
              len(set(vals)) == 6, str(vals))
        check("...and it decays", vals == sorted(vals, reverse=True), str(vals))

        print("with no table published, nothing is evaluated")
        bus2 = sw.StripBus(os.path.join(tempfile.mkdtemp(), "bus2"), create=True)
        try:
            check("read_bri returns None rather than a plausible default",
                  bus2.read_bri() is None,
                  "a made-up window would paint convincing wrong colours")
        finally:
            bus2.close(); bus2.unlink()
    finally:
        bus.close()
        bus.unlink()

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
