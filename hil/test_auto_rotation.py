#!/usr/bin/env python3
"""Auto Scene rotates on a hand-tapped tempo, not only on Auto Tap.

The bug, reported and confirmed live 2026-09-13: the entire window-boundary pick sat nested
inside `if self.tempo_source == "audio":`, so with Auto Tap off the rotation was simply never
reached. The rig was sitting on `auto=True, tempo_source=manual` with nothing ever changing.

With no audio there is no confidence to judge energy from, and the existing formula scores an
absent signal as 0.0 — which is DARK, for ever. So a hand-tapped tempo deliberately drops the
16-bar state machine and picks at random across every favorited scene in all three groups.
the owner's call, verbatim: *"completely random between all 3 rows, dependent on favorites. So
basically its taking the intelligence out of it, making it fully random based on the scenes
available."*

What must NOT change: the park/hold guards. Auto Dim parking the stage on Pulse, and a manual
hold on Off/All, both still stand the cycler down — that behaviour was reviewed and confirmed
correct in the same conversation.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_auto_rotation.py
"""
import os
import _src  # noqa: E402  (program text: hub + parts)
import re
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
    """Enough SceneEngine to run the REAL _auto_loop body for one tick."""
    MANUAL_HOLD_SCENES = sl.SceneEngine.MANUAL_HOLD_SCENES
    AUTO_WINDOW_BEATS = sl.SceneEngine.AUTO_WINDOW_BEATS
    AUTO_LENGTHS = sl.SceneEngine.AUTO_LENGTHS
    auto_length = "1"
    _auto_window_beats = sl.SceneEngine._auto_window_beats
    SCENE_GROUPS = sl.SceneEngine.SCENE_GROUPS
    AUTO_SCENES = sl.SceneEngine.AUTO_SCENES
    AUTO_CONF_DARK_MAX = sl.SceneEngine.AUTO_CONF_DARK_MAX
    AUTO_CONF_NORMAL_MAX = sl.SceneEngine.AUTO_CONF_NORMAL_MAX
    _beat_index = sl.SceneEngine._beat_index
    _auto_choose_group = sl.SceneEngine._auto_choose_group
    _favorite_pool = sl.SceneEngine._favorite_pool
    _auto_pick_scene = sl.SceneEngine._auto_pick_scene
    _auto_state_readout = sl.SceneEngine._auto_state_readout
    _mood_tick = sl.SceneEngine._mood_tick      # the loop calls it every tick; a no-op unless length is "mood"
    _mood = None
    _mood_pending = None
    _mood_resync = True
    _mood_seen = None
    _mood_sense = None
    mood_hears = "drums"

    def __init__(self, tempo_source="manual", scene="disco"):
        self.auto_on = True
        self.current = scene
        self.tap = _Tap()
        self.tempo_source = tempo_source
        self.phase_origin = 0.0
        self.beat_latency = 0.1
        self._pulse_fallback_active = False
        self._mapping_active = False
        self._remap_active = False
        self._auto_window_next_beat = -1
        self._auto_window_conf_sum = 0.0
        self._auto_window_conf_n = 0
        self._auto_first_decision = True
        self._auto_current_group = None
        self._auto_silent_active = False
        self._auto_scene_history = []
        self.favorite_scenes = set(sl.SceneEngine.AUTO_SCENES)
        self.audio_tempo = self
        self.locked = True
        self.confidence = 0.9
        self.requested = []
        self.colors_picked = 0

    def request_scene(self, name, **kw):
        self.requested.append(name)

    def _auto_pick_color(self):
        self.colors_picked += 1


def _one_tick(eng):
    import time as _t

    class _Stop(Exception):
        pass

    real_sleep = _t.sleep

    def _s(_x):
        raise _Stop()

    _t.sleep = _s
    try:
        try:
            sl.SceneEngine._auto_loop(eng)
        except _Stop:
            pass
    finally:
        _t.sleep = real_sleep


def main():
    print("the rotation is reached on BOTH tempo sources")
    e = _Eng(tempo_source="manual")
    _one_tick(e)
    check("hand-tapped tempo picks a scene at the window boundary", len(e.requested) == 1,
          "requested %s" % (e.requested,))
    check("...and changes colour in lockstep with it", e.colors_picked == 1)
    check("...and rearms the window", e._auto_window_next_beat > 0)

    e = _Eng(tempo_source="audio")
    _one_tick(e)
    check("Auto Tap still picks a scene, exactly as before", len(e.requested) == 1,
          "requested %s" % (e.requested,))

    print("a hand-tapped tempo draws from ALL three rows, not just DARK")
    e = _Eng(tempo_source="manual")
    pool = e._favorite_pool(None)
    check("the pool is the union of every group", sorted(pool) == sorted(sl.SceneEngine.AUTO_SCENES),
          "%d scenes" % len(pool))
    for g in ("DARK", "STANDARD", "CRAZY"):
        check("...it includes the %s row" % g,
              all(s in pool for s in sl.SceneEngine.SCENE_GROUPS[g]))
    # The old behaviour, pinned as the thing that must NOT come back: an absent signal scores
    # 0.0, which _auto_choose_group calls DARK, so a manual tempo would have been stuck there.
    check("and it is NOT the DARK-only pool the old formula would have given",
          sorted(pool) != sorted(e._favorite_pool("DARK")),
          "_auto_choose_group scores an absent signal as %s -> %s"
          % (0.0, sl.SceneEngine._auto_choose_group(_Eng())))

    print("favorites still decide what is eligible")
    e = _Eng(tempo_source="manual")
    # Deliberately one scene from two DIFFERENT rows -- the point of the draw below is that a
    # manual tempo reaches across rows, which a same-row pair could not prove. Re-picked
    # 2026-09-19 when the rows were regrouped and the old pair (chase/ocean) landed in one row.
    e.favorite_scenes = {"chase", "disco"}      # chase = DARK, disco = CRAZY
    check("only favorited scenes are in the pool", sorted(e._favorite_pool(None)) == ["chase", "disco"],
          "%s" % (e._favorite_pool(None),))
    picks = set()
    for _ in range(60):
        e2 = _Eng(tempo_source="manual")
        e2.favorite_scenes = {"chase", "disco"}
        _one_tick(e2)
        picks.update(e2.requested)
    check("and over many draws it really does reach both rows", picks == {"chase", "disco"},
          "%s" % (sorted(picks),))

    print("the guards that were confirmed correct still hold")
    for label, setup in (("Auto Dim parked", lambda x: setattr(x, "_pulse_fallback_active", True)),
                         ("manual hold on Off", lambda x: setattr(x, "current", "off")),
                         ("Map open", lambda x: setattr(x, "_mapping_active", True))):
        e = _Eng(tempo_source="manual")
        setup(e)
        _one_tick(e)
        check("%s still stands the cycler down" % label, e.requested == [],
              "requested %s" % (e.requested,))

    # The three checks above pass even with `not parked` deleted from the pick condition,
    # because the `if parked or held:` branch a few lines earlier has ALREADY rolled the window
    # target forward on this same tick, so the boundary cannot be due. That redundancy is
    # deliberate defence-in-depth (it survives someone reordering the two blocks), so it is
    # pinned at the source rather than left looking like an untested line.
    src = _src.stage_source()
    check("the pick keeps its own parked/held guard, belt and braces",
          "if bi >= self._auto_window_next_beat and not parked and not held:" in src,
          "redundant with the roll-forward above, and meant to be")

    print("the readout tells the truth about which mode it is in")
    e = _Eng(tempo_source="manual")
    check("before any decision, a manual tempo reads RANDOM",
          e._auto_state_readout()["auto_group"] == "RANDOM",
          "%s" % e._auto_state_readout())
    _one_tick(e)
    check("after a decision it still reads RANDOM, not a made-up tier",
          e._auto_state_readout()["auto_group"] == "RANDOM",
          "%s" % e._auto_state_readout())
    e = _Eng(tempo_source="audio")
    check("Auto Tap still previews a real tier",
          e._auto_state_readout()["auto_group"] in ("DARK", "STANDARD"),
          "%s" % e._auto_state_readout())

    print("no confidence is sampled when there is no audio to sample")
    e = _Eng(tempo_source="manual")
    _one_tick(e)
    check("the confidence window stays empty on a manual tempo", e._auto_window_conf_n == 0)

    print("the rows in the browser are the rows on the server")
    # The row names and their membership are written out TWICE: SceneEngine.SCENE_GROUPS here,
    # and the SCENES list in ui/index.html (which also decides what the Favorites grid draws, via
    # a hardcoded list of the three section names). They were regrouped 2026-09-19 and will be
    # again. Drift between the two files is silent and nasty: a renamed section leaves the
    # Favorites grid EMPTY, and a scene in a different row on each side means the row you
    # favorite is not the row Auto Scene draws from.
    ui = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "ui", "index.html")
    with open(ui, encoding="utf-8") as fh:
        html = fh.read()
    ui_groups, cur = {}, None
    for line in html.splitlines():
        line = line.strip()
        m = re.match(r"\{ section: '([A-Za-z]+)' \},", line)
        if m:
            cur = m.group(1).upper()
            ui_groups[cur] = []
            continue
        m = re.match(r"\{ id: '([a-z]+)',", line)
        if m and cur:
            ui_groups[cur].append(m.group(1))
    server = sl.SceneEngine.SCENE_GROUPS
    check("the UI names the same three rows, in the same order",
          [g for g in ui_groups if g in server] == list(server),
          "ui %s vs server %s" % (list(ui_groups), list(server)))
    for g, names in server.items():
        check("...and the %s row holds the same scenes" % g,
              sorted(ui_groups.get(g, [])) == sorted(names),
              "ui %s vs server %s" % (sorted(ui_groups.get(g, [])), sorted(names)))
    # The Hold row is a pool of its own, never auto. Same ids in the same order: with no saved
    # favorites both sides show the first 4.
    hold = sl.SceneEngine.HOLD_SCENES
    check("the UI's Hold row is the server's Hold pool, in order",
          ui_groups.get("HOLD", []) == list(hold),
          "ui %s vs server %s" % (ui_groups.get("HOLD"), hold))
    check("no Hold scene is ever auto-picked", not set(hold) & set(sl.SceneEngine.AUTO_SCENES))
    check("every Hold scene is one the engine can actually paint",
          all(n in sl.SceneEngine.SCENE_NAMES for n in hold))
    # A name here that _set_scene_locked cannot paint freezes the stage on the previous frame,
    # lit and unresponsive -- see the SCENE_NAMES comment.
    check("every grouped scene is one the engine can actually paint",
          all(n in sl.SceneEngine.SCENE_NAMES for names in server.values() for n in names))
    # The Favorites view draws only sections named in this hardcoded list. Rename a row and
    # forget this and the grid comes up blank with nothing in any log.
    fav = re.search(r"const FAV_SECTIONS = \[([^\]]+)\];", html)
    fav_names = sorted(x.strip().strip("'").upper() for x in fav.group(1).split(",")) if fav else []
    check("the Favorites grid filters on those same row names, plus Hold",
          fav_names == sorted(list(server) + ["HOLD"]),
          "%s vs %s" % (fav_names, sorted(list(server) + ["HOLD"])))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
