#!/usr/bin/env python3
"""Differential test: the strip worker's slew must match the in-process flush loop's, exactly.

Why this exists. Moving strip output onto worker processes meant re-implementing
SceneEngine._slew_toward as _strip_worker_slew, because the worker has no engine to read
attributes off. Two copies of the same easing arithmetic is precisely the setup where a
divergence lands as "the strips look a bit wrong sometimes, on some scenes" — a symptom with no
error, no log line, and no reliable repro. So instead of trusting that the copies agree, this
runs both over the same scripted sequences, tick by tick, and requires byte-identical output.

Covers the four behaviours the two share, since each is a separate chance to diverge:
  snap (slew 0)  ·  steady-state slew  ·  the scene-entry fade window (including the
  outgoing-generation exemption)  ·  the STRIP_ENTRY_FROM_BLACK dim-down ease.

Pure in-process arithmetic — no network, no router, no processes. Run it before any deploy that
touches either implementation:  python3 hil/test_strip_slew_parity.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                      # noqa: E402

IP = "10.99.0.1"
SLOT = 0
NSEG = 8


class _FakeEngine:
    """The handful of attributes _slew_toward actually reads. Using the real class would drag in
    drivers, threads and a settings file for four lines of state."""
    STRIP_DIM_EASE_S = sl.SceneEngine.STRIP_DIM_EASE_S
    STRIP_ENTRY_FADE_S = sl.SceneEngine.STRIP_ENTRY_FADE_S

    def __init__(self):
        self._strip_wire = {}
        self._strip_slew_s = 0.0
        self._strip_entry_until = 0.0
        self._strip_dim_until = 0.0
        self._strip_dim_target = {}
        self._strip_seg_outgoing = set()

    _slew_toward = sl.SceneEngine._slew_toward


def _now_patch(t):
    """_slew_toward calls time.monotonic() internally; the worker takes `now` as an argument.
    Pinning the clock is what lets both be stepped through the identical timeline."""
    sl.time.monotonic = lambda: t


def run_case(name, steps, slew_s, entry_after, dim_after, outgoing_segs=()):
    """Drive both implementations over `steps` frames and compare every tick.

    steps: list of (dt, target_colors). entry_after/dim_after: seconds from t0 that the
    corresponding window stays open (0 = never opened)."""
    real_monotonic = sl.time.monotonic
    tmp = None
    try:
        eng = _FakeEngine()
        # The bus is now an mmap both processes open by path rather than an inherited
        # RawArray, so even a single-process test needs somewhere to put it.
        tmp = tempfile.mkdtemp(prefix="slewparity")
        bus = sl.StripBus(os.path.join(tmp, "bus"), create=True)
        bus.attach(IP, NSEG)
        wire, dim_snap = {}, {}

        t = 1000.0
        entry_until = (t + entry_after) if entry_after else 0.0
        dim_until = (t + dim_after) if dim_after else 0.0
        DIM_FRAC = 0.15

        eng._strip_slew_s = slew_s
        eng._strip_entry_until = entry_until
        eng._strip_dim_until = dim_until
        eng._strip_seg_outgoing = {(IP, s) for s in outgoing_segs}
        bus.set_ctl(SLOT, slew_s=slew_s, entry_until=entry_until,
                    dim_until=dim_until, dim_frac=DIM_FRAC if dim_after else 0.0)
        for s in outgoing_segs:
            bus.set_outgoing(SLOT, s, True)

        # Prime both with the same displayed color, then hand the engine the dim target it
        # would have captured from its own wire at scene-switch time — the worker derives the
        # same thing itself from dim_frac, which is the one place the two paths differ by
        # construction, so it is exactly what needs proving equivalent.
        prime = [(20 * (i + 1), 10, 200 - 10 * i) for i in range(NSEG)]
        _now_patch(t)
        eng._slew_toward(IP, prime, 0.025)
        sl._strip_worker_slew(bus, wire, dim_snap, SLOT, prime, 0.025, t)
        if dim_after:
            eng._strip_dim_target[IP] = [(r * DIM_FRAC, g * DIM_FRAC, b * DIM_FRAC)
                                         for (r, g, b) in eng._strip_wire[IP]]

        for i, (dt, target) in enumerate(steps):
            t += dt
            _now_patch(t)
            a = eng._slew_toward(IP, target, dt)
            b = sl._strip_worker_slew(bus, wire, dim_snap, SLOT, target, dt, t)
            if list(a) != list(b):
                print("FAIL %s: tick %d (t=%+.3f)" % (name, i, t - 1000.0))
                for k, (x, y) in enumerate(zip(a, b)):
                    if x != y:
                        print("   seg %d: in-process %s  worker %s" % (k + 1, x, y))
                return False
        print("  ok  %-34s %d ticks" % (name, len(steps)))
        return True
    finally:
        sl.time.monotonic = real_monotonic
        if tmp:
            for f in os.listdir(tmp):
                os.unlink(os.path.join(tmp, f))
            os.rmdir(tmp)


def main():
    solid = [(200, 40, 90)] * NSEG
    other = [(0, 180, 255)] * NSEG
    # A moving target, which is the case that actually stresses the ease: a fade whose
    # destination changes underneath it (Checkers' beat swap, a location cascade).
    def moving(i):
        return [((i * 7 + s * 11) % 256, (i * 3) % 256, (255 - i * 5) % 256)
                for s in range(NSEG)]

    cases = [
        ("snap (slew 0, no windows)",
         [(0.025, solid if i % 2 else other) for i in range(40)], 0.0, 0, 0, ()),
        ("steady slew 0.5s",
         [(0.025, solid) for _ in range(40)], 0.5, 0, 0, ()),
        ("steady slew, moving target",
         [(0.025, moving(i)) for i in range(60)], 0.5, 0, 0, ()),
        ("entry fade, slew 0",
         [(0.025, solid) for _ in range(120)], 0.0, 2.0, 0, ()),
        ("entry fade + outgoing exemption",
         [(0.025, moving(i)) for i in range(120)], 0.0, 2.0, 0, (1, 3, 8)),
        ("entry fade over a slew",
         [(0.025, other) for _ in range(120)], 0.5, 2.0, 0, (2,)),
        ("dim-down ease into entry fade",
         [(0.025, solid) for _ in range(120)], 0.0, 2.0, 0.35, ()),
        # Ragged frame timing: a stalled tick must snap the same way in both.
        ("uneven dt (stalls)",
         [(0.025 if i % 7 else 0.31, moving(i)) for i in range(80)], 0.5, 1.0, 0, (4,)),
    ]
    ok = True
    print("strip slew parity: in-process _slew_toward vs worker _strip_worker_slew")
    for args in cases:
        ok = run_case(*args) and ok
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
