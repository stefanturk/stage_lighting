#!/usr/bin/env python3
"""The capture self-heal must be bounded by the SILENCE, not by the function call.

Measured on the live rig 2026-09-08: 66 AUDIO-HEAL records in 56 minutes in an empty room —
a mixer-gain re-apply every 30s and a device reopen every 60s, forever, all night.

The code intends otherwise. Its comment says "each step fires at most once per silence", and
`healed_gain` / `healed_reopen` / `silence_started` exist to enforce that. They are locals of
_capture_loop, and the reopen step's own `break` returns to _run, which calls _capture_loop
again — so the heal destroys the scope the bound lives in and every flag resets to False. The
counter meant to stop the loop was reset by the loop.

The same defect exists twice, in _capture_loop and in the snare loop, with the same shape.

What "bounded" has to mean here: a genuinely quiet room and a genuinely dead dongle look
identical from inside the process, so giving up entirely is wrong — a dongle that dies mid-set
must still be recovered. So the heal escalates instead: fast at first (a real failure is caught
in a minute), then further and further apart while the silence continues, capped. Any real sound
resets it completely, so the next failure is caught fast again.

    python3 hil/test_audio_heal_backoff.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def _run(heal, seconds, step=1.0, silent=True, t0=0.0):
    """Drive `seconds` of continuous silence (or sound) and return the actions fired."""
    acts, t = [], t0
    while t < t0 + seconds:
        a = heal.step(t, silent)
        if a:
            acts.append((round(t, 1), a))
        t += step
    return acts


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-56s %s" % ("ok" if ok else "FAIL", name, detail))

    HOUR = 3600.0

    print("an empty room does not heal forever")
    h = sl._SilenceHeal()
    acts = _run(h, HOUR)
    reopens = [t for t, a in acts if a == "reopen"]
    old = int(HOUR / (2 * sl.AUDIO_SIGNAL_RECHECK_S))
    check("an hour of silence is not ~60 reopens", len(reopens) <= 10,
          "%d reopens (old rule: %d)" % (len(reopens), old))
    check("...and the live 66-heals-in-56-min figure is gone", len(acts) <= 20,
          "%d heal records in an hour (live measured: 66 in 56 min)" % len(acts))

    print("but it never gives up — a dongle can die during a quiet passage")
    check("it is still healing at the end of the hour",
          any(t > HOUR * 0.6 for t, _ in acts),
          "last heal at t=%.0fs" % (acts[-1][0] if acts else -1.0))
    h8 = sl._SilenceHeal()
    check("still healing 8 hours in", len(_run(h8, 8 * HOUR)) > len(acts),
          "an overnight silence keeps retrying, just slowly")

    print("a real failure is still caught quickly")
    h = sl._SilenceHeal()
    first = _run(h, 200.0)
    check("the first gain re-apply lands at ~30s",
          first and first[0][1] == "gain"
          and abs(first[0][0] - sl.AUDIO_SIGNAL_RECHECK_S) <= 2.0,
          "first action %s" % repr(first[0] if first else None))
    check("the first reopen lands at ~60s",
          any(a == "reopen" and abs(t - 2 * sl.AUDIO_SIGNAL_RECHECK_S) <= 2.0
              for t, a in first),
          "actions: %s" % repr(first[:3]))
    check("gain is always tried before the reopen",
          [a for _, a in first][:2] == ["gain", "reopen"])

    print("hearing sound resets it completely")
    h = sl._SilenceHeal()
    _run(h, HOUR)                                  # a long silence, deep into backoff
    h.step(HOUR, False)                            # ...then the band starts playing
    after = _run(h, 200.0, t0=HOUR + 1.0)
    check("the next silence heals fast again, not on the stretched interval",
          after and abs(after[0][0] - (HOUR + 1.0) - sl.AUDIO_SIGNAL_RECHECK_S) <= 2.0,
          "first action after sound: %s" % repr(after[0] if after else None))

    print("the interval is capped, not unbounded")
    h = sl._SilenceHeal()
    acts = _run(h, 12 * HOUR, step=5.0)
    gaps = [b - a for a, b in zip([t for t, x in acts if x == "reopen"],
                                  [t for t, x in acts if x == "reopen"][1:])]
    check("the gap between reopens stops growing", gaps and max(gaps[-3:]) <= 4 * sl.AUDIO_HEAL_MAX_INTERVAL_S,
          "last gaps %s, cap %.0fs" % ([round(g) for g in gaps[-3:]], sl.AUDIO_HEAL_MAX_INTERVAL_S))
    check("...and a 12h silence stays a handful of reopens per hour",
          len([t for t, a in acts if a == "reopen"]) / 12.0 <= 5.0,
          "%.1f reopens/hour" % (len([t for t, a in acts if a == "reopen"]) / 12.0))

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
