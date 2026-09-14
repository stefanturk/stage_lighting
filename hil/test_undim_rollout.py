#!/usr/bin/env python3
"""Coming out of Dim rolls out, exactly like pressing the scene by hand.

Reported 2026-09-13: *"There doesn't seem to be a rollout when auto dim undims. It just goes
straight to the scene without a rollout. I feel like it used to rollout, but not the current
version"* — and, correctly, *"It definitely correctly fades BACK to dim after music turns back
off"*. Dim-enter passes `visual_instant=False`; all three dim-EXIT branches had been passing
True since 2026-09-02.

The 2026-09-02 change was made for a real reason: with the roll-out running, un-revealed slots
keep showing the outgoing scene, and bulbs are usually revealed LAST — so leaving Dim they hold
the dark Pulse look for a few seconds while strips already show the new scene ("bulbs come on
the wrong color"). Skipping the roll-out hid that, at the cost of the roll-out itself.

What settles it is that an undim and a manual scene press are the SAME CALL once
visual_instant is False:

    manual click -> request_scene(name, reason="user")                      -> set_scene(instant=False)
    undim        -> request_scene(name, instant=True, visual_instant=False) -> set_scene(instant=False)

`instant` bypasses only the beat-quantized switch queue (WHEN the switch lands); `visual_instant`
alone controls the roll-out (HOW it looks). So there is no separate mechanism to build, and no
way for an undim to look different from a hand press. That equivalence is what this file pins —
it is the entire argument for the change.

Nothing here needs lights, a desk, or the router.

    python3 hil/test_undim_rollout.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Tap(object):
    beat_seconds = 0.5


class _Eng(object):
    """Enough SceneEngine to run the REAL request_scene and record what reaches set_scene."""
    request_scene = sl.SceneEngine.request_scene

    def __init__(self, beat_sync=True):
        self.beat_sync = beat_sync
        self.tap = _Tap()
        self.phase_origin = 0.0
        self._switch_timer = None
        self.pending_scene = None
        self.pending_reason = None
        self._manual_park_at = 0.0
        self.landed = []            # (name, instant) as set_scene actually received it

    def set_scene(self, name, instant=False, reason="?"):
        self.landed.append((name, instant))


def main():
    print("instant vs visual_instant do different jobs")
    e = _Eng()
    e.request_scene("disco", instant=True, visual_instant=False, reason="dim-exit-resumed")
    check("instant=True bypasses the beat queue, so the switch lands now",
          len(e.landed) == 1, "landed %s" % (e.landed,))
    check("...but visual_instant=False means set_scene still gets instant=False",
          e.landed == [("disco", False)], "landed %s" % (e.landed,))

    e = _Eng()
    e.request_scene("disco", instant=True, reason="hold")
    check("a hold/preview still snaps (visual_instant defaults to instant)",
          e.landed == [("disco", True)], "landed %s" % (e.landed,))

    print("an undim and a manual press are the same call")
    # A manual press with beat_sync off takes the same immediate route, so the two are directly
    # comparable without waiting on a Timer.
    manual = _Eng(beat_sync=False)
    manual.request_scene("disco", reason="user")
    undim = _Eng(beat_sync=False)
    undim.request_scene("disco", instant=True, visual_instant=False, reason="dim-exit-resumed")
    check("both land the same (scene, instant) pair at set_scene",
          manual.landed == undim.landed,
          "manual=%s undim=%s" % (manual.landed, undim.landed))
    check("and that pair is the roll-out one, not the snap one",
          undim.landed == [("disco", False)], "%s" % (undim.landed,))

    print("every dim-exit branch asks for the roll-out, and dim-enter still does")
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "stage_lighting.py")).read()
    body = src[src.index("    def _exit_pulse_fallback"):]
    body = body[:body.index("\n    def ", 10)]
    calls = [ln.strip() for ln in body.splitlines()
             if "request_scene(" in ln and not ln.strip().startswith("#")]
    check("all three dim-exit branches are present", len(calls) == 3,
          "%d found" % len(calls))
    check("none of them snaps any more",
          all("visual_instant=False" in c for c in calls),
          "\n        " + "\n        ".join(calls))
    for want in ("dim-exit-resumed-restore", "dim-exit-resumed", "dim-exit-restore"):
        check("...including the %s branch" % want,
              any(want in c and "visual_instant=False" in c for c in calls))

    enter = src[src.index("    def _enter_pulse_fallback"):]
    enter = enter[:enter.index("\n    def ", 10)]
    check("dim-ENTER is unchanged — fading back to Dim already worked",
          'reason="dim-enter", instant=True, visual_instant=False' in enter)

    # Code lines only — the comments in both methods deliberately quote the old
    # `visual_instant=True` setting to record why it was there and what reinstating the
    # roll-out costs, and that prose must not be what this check reads.
    def _code(text):
        return [ln for ln in text.splitlines() if not ln.strip().startswith("#")]

    check("no dim path snaps the visuals any more",
          not any("visual_instant=True" in ln for ln in _code(body) + _code(enter)),
          "the 2026-09-02 setting is gone from the code in both directions")

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
