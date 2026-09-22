#!/usr/bin/env python3
"""Sparkle keeps sparkling until the comet reaches it. It stopped doing that, and here is why.

Reported from the rig 2026-09-20: "When comet of fireworks rolls out on a strip, the old scene
seems to freeze instead of continue playing until the comet gets there ... While sparkle is still
sparkling, fireworks should take over as the comet passes over the sparkles. This already works,
but the first scene (sparkles) seems to pause as soon as fireworks start. I've seen it work
better, I think."

They had. It is NOT a recipes-era bug and turning recipes off would not have changed it.

The soft handoff -- keeping the outgoing scene's thread alive so it animates whatever the new
scene has not revealed yet -- was gated on `bool(SCENE_ENTRY.get(name))`. Commit fc46253 removed
Fireworks from SCENE_ROLLOUT, on purpose, to kill a centre-out bloom reveal the user did not
want. SCENE_ENTRY is derived from SCENE_ROLLOUT, so that also, silently, turned the handoff off.
Fireworks then took the `else: self._kill()` branch: the outgoing scene died at the switch and
the comet wiped a single FROZEN SNAPSHOT of its last frame (self._fw_entry['prev'], captured once
at entry). A photo of Sparkle, not Sparkle.

Three things had to change together, and all three are checked below:
  · SELF_REVEAL_SCENES makes Fireworks handoff-eligible without putting the bloom gate back.
  · _fireworks_strips stops painting the snapshot over segments the head has not reached, so the
    outgoing scene's live writes are what lands there.
  · _set_slot's strip exemption no longer applies, so the outgoing scene backs off a segment the
    moment the comet claims it -- otherwise both generations paint every wiped segment every
    frame and the comet flickers against the old scene.

    python3 hil/test_fireworks_handoff.py
"""
import inspect
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    eng = sl.SceneEngine(sl.VirtualDriver(8), None, sl.TapTempo())

    print("Fireworks is handoff-eligible, WITHOUT getting its reveal gate back")
    check("fireworks is a self-revealing scene", "fireworks" in eng.SELF_REVEAL_SCENES)
    check("...and is still out of SCENE_ROLLOUT", "fireworks" not in eng.SCENE_ROLLOUT,
          "putting it back would restore the bloom the user rejected")
    check("...so it still has no entry gate", eng.SCENE_ENTRY.get("fireworks") is None)
    src = inspect.getsource(sl.SceneEngine._set_scene_locked)
    check("the handoff gate asks about both", "OWN_REVEAL_SCENES" in src
          and "self.SCENE_ENTRY.get(name)" in src)

    print("a real Sparkle -> Fireworks switch keeps the old thread alive")
    eng.set_scene("sparkle", reason="test")
    time.sleep(0.25)
    check("sparkle is running", eng._thread is not None and eng._thread.is_alive())
    sparkle_thread, sparkle_gen = eng._thread, eng._gen
    eng.set_scene("fireworks", reason="test")
    check("the outgoing thread was kept, not killed",
          eng._outgoing_thread is sparkle_thread and eng._outgoing_gen == sparkle_gen,
          "outgoing gen %s" % eng._outgoing_gen)
    check("...and it is genuinely still running", sparkle_thread.is_alive())
    left = eng._outgoing_deadline - time.monotonic()
    spread_s = max(0.05, eng.tap.beat_seconds
                   * eng.SPEED_EXPLODE[eng.scene_speeds.get("fireworks", 1)])
    check("the window is the comet's own wipe, not a gate deadline",
          0 < left <= eng.SELF_REVEAL_HANDOFF_MULT * spread_s + 0.5,
          "%.2fs of a %.2fs ceiling (%.1f x the %.2fs blast interval)"
          % (left, eng.SELF_REVEAL_HANDOFF_MULT * spread_s,
             eng.SELF_REVEAL_HANDOFF_MULT, spread_s))
    check("the outgoing generation may still paint",
          not sl.SceneEngine._stale_writer(eng, sparkle_gen),
          "_stale_writer says it is live")

    print("and the window can be closed early without stalling a render loop")
    wsrc = inspect.getsource(sl.SceneEngine._end_outgoing_window)
    check("closing it does not join", ".join(" not in wsrc,
          "a join in a frame loop costs up to JOIN_COURTESY_S")
    sl.SceneEngine._end_outgoing_window(eng)
    check("the generation is rejected at once",
          sl.SceneEngine._stale_writer(eng, sparkle_gen))
    check("...and it was woken rather than left to time out",
          eng._outgoing_stop is not None and eng._outgoing_stop.is_set())
    eng.set_scene("off", instant=True, reason="test")

    print("un-reached segments are left to the outgoing scene, not overpainted")
    fsrc = inspect.getsource(sl.SceneEngine._fireworks_strips)
    check("the scene knows whether something is running under it",
          "outgoing_live = (" in fsrc)
    check("the frozen snapshot is only the no-handoff fallback",
          "if not outgoing_live:" in fsrc,
          "entry['prev'] is still right for a hard cut or a preview entry")
    check("the snapshot itself is still there for that case",
          "entry['prev'].get(si, (0, 0, 0))" in fsrc)
    check("a segment the head HAS passed is still painted black or lit",
          "self._set_slot(si, 0, 0, 0, on=False)" in fsrc,
          "only the not-yet-reached branch defers")
    check("the handoff ends as soon as every strip is wiped",
          "if outgoing_live and not still_wiping:" in fsrc
          and "self._end_outgoing_window()" in fsrc,
          "two live scene threads are not free on this rig")

    print("the outgoing scene backs off a segment once the comet claims it")
    ssrc = inspect.getsource(sl.SceneEngine._set_slot)
    check("strip segments are no longer exempt under a self-revealing scene",
          "self.current not in self.OWN_REVEAL_SCENES" in ssrc,
          "the set grew to cover the authored rollouts too (2026-09-21) -- "
          "OWN_REVEAL_SCENES still contains fireworks")
    check("...and the exemption still stands for every other scene",
          "if seg != 0 and not self._gate_strips_flag" in ssrc,
          "most scenes' strip animation was never meant to wait for the bulb cascade")
    check("the outgoing generation returns on a claimed slot",
          "if slot in self._reveal_claimed:" in ssrc)

    print("recipes stay out of the way for the length of the handoff")
    # Both scenes paint per frame during the wipe. That is the deliberate simple first step:
    # two recipe scenes owning different segments of one strip at once is a separate change.
    dsrc = inspect.getsource(sl.SceneEngine._desc_active)
    check("no frame is described while the crossfade window stands",
          "if time.monotonic() < self._outgoing_deadline:" in dsrc)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
