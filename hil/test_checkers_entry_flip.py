#!/usr/bin/env python3
"""Checkers rolls out in time with the beat, and hands over without a flip.

2026-09-21: *"Checkers seems to do a 'quick flip' right after the rollout is complete. This has
been the case for a while. Why doesnt it just flip the checkers while it rolls out if needed
(if enough time has gone by, for the ones that have been rolled out), and why does it do a flip
at the very end, even on slow"*.

It did, and for two reasons at once. _checkers_entry painted ONE fixed parity for the whole
sweep while the beat grid ran on underneath it, so by the time a slow rollout finished, the
pattern on stage was several beats stale — and the main loop's first frame snapped straight to
the grid's current parity. On top of that the complement cells were revealed at a flat colour
and the loop's first frame immediately re-flashed them at the top of their decay envelope, so
there was a jump even on the beats where the parity happened to agree.

This file pins both halves from the outside — it never reads a private attribute, only the
colours the scene paints:

  · the board flips DURING the rollout: a slot revealed one swap later than another slot of the
    same parity is painted the other colour
  · nothing flips AT handover: every slot's first paint after the rollout matches its last
    paint during it

    python3 hil/test_checkers_entry_flip.py
"""
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import stage_lighting as sl                                        # noqa: E402
import test_split_sparkle_scope as harness                         # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def is_primary(c):
    """The primary is the staged colour, pure red here. The complement is a pale cyan."""
    return c[0] > c[1] and c[0] > c[2]


def run(speed=0, cross=False):
    clock = harness.Clock()
    eng, painted = harness.engine(clock, frames=600)
    eng.row_layout = 4                       # the multi-row branch, as on the rig
    sl.SceneEngine._build_slots(eng)
    eng.current = 'checkers'
    eng.scene_speeds = {'checkers': speed}
    eng._instant = False                     # a real, timed rollout
    eng.staged_color = (255, 0, 0)
    eng.phase_origin = clock.t
    if cross:
        # Put a swap boundary 0.6s into a ~1.2s rollout. Without this a Slow rollout (4s swap)
        # usually fits inside one window, and the handover check below would be satisfied by a
        # stale-parity entry that happened to agree — measured: it was.
        eng.phase_origin = clock.t - (eng.tap.beat_seconds
                                      * sl.SceneEngine.SPEED_BEATS[speed] - 0.6)
    eng.beat_latency = 0.0
    eng._beat_edge = lambda *a, **k: None
    eng._comet_strip_indices = set(harness.SEG_COUNTS)

    boundary = {}
    real_entry = sl.SceneEngine._checkers_entry

    def entry(self, *a, **k):
        out = real_entry(self, *a, **k)
        # Split the recording by POSITION, not by frame number: the loop's first frames run
        # before the next stop.wait(), so they carry the same frame number as the rollout's
        # last paints and a frame-number split silently put them on the rollout's side —
        # which hid a real brightness jump. [[measure-downstream-of-the-transformation]]
        boundary['i'] = len(painted)
        boundary['frame'] = self._tls.stop.frames
        return out

    sl.SceneEngine._checkers_entry = entry
    real_time = sl.time
    sl.time = clock
    try:
        sl.SceneEngine._checkers_loop(eng, 255, 0, 0)
    finally:
        sl.time = real_time
        sl.SceneEngine._checkers_entry = real_entry
    return eng, painted, boundary.get('i'), boundary.get('frame')


def main():
    # Two runs, because the two claims need different conditions to be meaningful. A Slow swap
    # is 8 beats (4s) and this fixture's rollout is ~1.2s, so a Slow rollout only crosses a beat
    # boundary when it happens to start near one — which is exactly why the reported flip was
    # intermittent on Slow and constant everywhere else. The flip-during-rollout claim is
    # therefore measured at Ultra, where several swaps genuinely pass while the board fills.
    print("1. Ultra: the board flips WHILE it rolls out")
    eng, painted, cut, cut_f = run(speed=3)
    swap_s = eng.tap.beat_seconds * sl.SceneEngine.SPEED_BEATS[3]

    check("the entry ran and then handed over", cut is not None and cut > 0,
          "handover after %s paints, %.2f s of fake clock" % (cut, (cut_f or 0) / 40.0))
    check("...over more than one swap period",
          cut_f is not None and (cut_f / 40.0) > swap_s,
          "rollout %.2f s vs swap period %.2f s" % ((cut_f or 0) / 40.0, swap_s))

    entry_paints = painted[:cut]
    check("the rollout painted something", len(entry_paints) > 20,
          "%d paints during the rollout" % len(entry_paints))

    # Each slot's FIRST paint is the one the rollout gave it. Two slots of the same parity that
    # landed in different swap windows must have been painted differently — that IS the flip
    # happening mid-rollout. The old fixed-parity entry gave every slot of a parity the same
    # colour no matter when it landed, so this was 0 of 2 groups, not 2.
    first = {}
    for f, s, r, g, b in entry_paints:
        first.setdefault(s, (r, g, b))
    rows = sl.SceneEngine._rows_slots(eng)
    group_a, group_b = sl.SceneEngine._checker_groups(eng, rows, sl.SceneEngine.CHECKERS_BLOCKS)
    mixed = sum(1 for group in (group_a, group_b)
                if len({is_primary(first[s]) for s in group if s in first}) == 2)
    check("a parity group is not one colour end to end", mixed == 2,
          "%d of 2 groups contain both colours" % mixed)

    print("2. Slow, with a swap landing mid-rollout: nothing flips at the handover")
    eng, painted, cut, cut_f = run(speed=0, cross=True)
    entry_paints = painted[:cut]
    after = painted[cut:]
    check("both phases of the scene painted something",
          len(entry_paints) > 20 and len(after) > 20,
          "%d during, %d after" % (len(entry_paints), len(after)))

    # Every slot's last paint before the handover against its first paint after it. A flip is a
    # change of WHICH colour, not of brightness — the complement is decaying on either side.
    last_before, first_after = {}, {}
    for f, s, r, g, b in entry_paints:
        last_before[s] = (r, g, b)
    for f, s, r, g, b in after:
        first_after.setdefault(s, (r, g, b))
    flipped = [s for s in last_before if s in first_after
               and is_primary(last_before[s]) != is_primary(first_after[s])]
    check("no slot changes colour across the handover", not flipped,
          "%d of %d slots flipped%s" % (len(flipped), len(first_after),
                                        (", e.g. %s" % flipped[:5]) if flipped else ""))
    check("...and the handover was actually observed", len(first_after) > 20,
          "%d slots seen on both sides" % len(first_after))

    # Guard: the run has to actually cross a swap while rolling out, or a stale-parity entry
    # would agree by luck and the check above would be vacuous.
    first = {}
    for f, s, r, g, b in entry_paints:
        first.setdefault(s, (r, g, b))
    rows = sl.SceneEngine._rows_slots(eng)
    group_a, group_b = sl.SceneEngine._checker_groups(eng, rows, sl.SceneEngine.CHECKERS_BLOCKS)
    mixed = sum(1 for group in (group_a, group_b)
                if len({is_primary(first[s]) for s in group if s in first}) == 2)
    check("a swap really did land inside this rollout", mixed == 2,
          "%d of 2 groups contain both colours" % mixed)

    # Brightness continuity, not just hue: a complement cell revealed flat and then re-flashed
    # by the loop's first frame jumps even when the parity agrees. That was the other half of
    # the reported flip.
    jumps = [abs(max(last_before[s]) - max(first_after[s]))
             for s in last_before if s in first_after and not is_primary(last_before[s])]
    check("a complement cell lands on its live envelope, not a flat colour",
          jumps and max(jumps) <= 12,
          "worst brightness jump %d of 255 over %d cells" % (max(jumps) if jumps else -1,
                                                             len(jumps)))

    print()
    if FAILED:
        print("FAILED: %s" % ", ".join(FAILED))
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
