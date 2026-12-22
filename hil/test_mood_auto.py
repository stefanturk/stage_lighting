#!/usr/bin/env python3
"""Auto Scene's "Mood" length wired into the engine (_mood_tick): bare SceneEngine, fake audio and clock.

    PYTHONDONTWRITEBYTECODE=1 python3 hil/test_mood_auto.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

SE = sl.SceneEngine
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class Tap:
    beat_seconds = 0.5


class Audio:
    level_raw = 0.0
    kick_env = 0.0
    sound_floor = 500.0


class Clock:
    t = 1000.0

    def monotonic(self):
        return self.t


def rig(length="mood", inp="auto"):
    e = object.__new__(SE)
    e.auto_length, e.mood_input = length, inp
    e.mood_hears, e._mood_sense = "drums", None
    e._mood, e._mood_applied, e._mood_pending = None, None, None
    e._mood_last_bar, e._mood_t, e._mood_resync = -1, 0.0, True
    e._mood_seen, e._mood_since = None, 0
    e.tap, e.audio_tempo = Tap(), Audio()
    e._auto_current_group, e._auto_first_decision = None, True
    e.picks = []
    e._auto_pick_scene = lambda g: e.picks.append((g, e.bi))
    e._auto_pick_color = lambda: None
    e.bi = 0
    return e


def play(e, clk, plan, parked=False, held=False):
    """plan = [(seconds, level_raw, kick_env)]; 20 ticks a second, beat index = time / 0.5 s."""
    t0 = clk.t
    for secs, lvl, ke in plan:
        for _ in range(int(secs * 20)):
            clk.t += 0.05
            e.audio_tempo.level_raw, e.audio_tempo.kick_env = lvl, ke
            e.bi = int((clk.t - 1000.0) / 0.5)
            e._mood_tick(e.bi, parked, held)
    return clk.t - t0


def main():
    clk = Clock()
    sl.time = type("T", (), {"monotonic": staticmethod(clk.monotonic), "sleep": staticmethod(lambda s: None),
                             "time": staticmethod(clk.monotonic)})
    e = rig()
    # Verse (loud), then a break (quieter, bass way down but still above the floor), then back loud.
    play(e, clk, [(40, 16000, 14000), (25, 7000, 1200), (25, 20000, 18000)])
    groups = [g for g, _ in e.picks]
    check("drop goes to DARK", "DARK" in groups, str(groups))
    check("coming back goes to CRAZY", "CRAZY" in groups[groups.index("DARK"):] if "DARK" in groups else False,
          str(groups))
    check("every change lands on a bar line", all(bi % 4 == 0 for _, bi in e.picks), str(e.picks))
    check("holds between changes (no timed rotation)", len(e.picks) <= 4, "%d picks" % len(e.picks))
    check("a hit goes straight to CRAZY, not through a passing STANDARD", groups == ["DARK", "CRAZY"], str(groups))
    check("a group is picked once per change, never repeated back to back",
          all(a != b for a, b in zip(groups, groups[1:])), str(groups))

    # Auto input: a dense feed (steady level) is read as a full mix, and Mood still behaves.
    check("auto starts out treating the feed as kick/snare", rig().mood_hears == "drums")
    e6 = rig()
    play(e6, clk, [(60, 16000, 14000)])
    check("auto reads a dense feed as a full mix", e6.mood_hears == "mix", e6.mood_hears)
    e7 = rig(inp="drums")
    play(e7, clk, [(60, 16000, 14000)])
    check("a manual choice is not overridden", e7.mood_hears == "drums", e7.mood_hears)

    # Steady song: warm-up adopts the band silently, then nothing changes.
    e2 = rig()
    play(e2, clk, [(90, 16000, 14000)])
    check("steady song: no picks at all", not e2.picks, str(e2.picks))

    # Parked by Auto Dim (or a manual hold): the measure sleeps and picks nothing.
    e3 = rig()
    play(e3, clk, [(40, 16000, 14000)])
    play(e3, clk, [(20, 7000, 1200)], parked=True)
    check("nothing is picked while parked", not e3.picks, str(e3.picks))
    check("after the park it adopts the band without a pick of its own", e3._mood_resync is True)

    # Other lengths are untouched: the Mood tick does nothing and drops its state.
    e4 = rig(length="2")
    play(e4, clk, [(40, 16000, 14000), (25, 7000, 1200)])
    check("other lengths: Mood never picks", not e4.picks and e4._mood is None)

    # The setters and the window.
    e5 = rig()
    check("Mood is a length", "mood" in SE.AUTO_LENGTHS and SE.AUTO_LENGTHS["mood"] == 0)
    e5.tap = Tap()
    e5._beat_index = lambda s: 0
    e5._auto_window_next_beat = 0
    check("Mood has no timed window", e5._auto_window_beats() == SE.AUTO_SONG_WINDOW_BEATS)
    check("set_mood_input takes drums and mix, refuses others",
          e5.set_mood_input("mix") and e5.mood_input == "mix" and e5.set_mood_input("drums")
          and e5.set_mood_input("auto") and e5.mood_input == "auto"
          and not e5.set_mood_input("bass") and e5.mood_input == "auto")
    check("silence leaves the band alone",
          (lambda e: (play(e, clk, [(40, 16000, 14000), (15, 0, 0)]), not e.picks)[1])(rig()))

    print("FAILED: %s" % FAILED if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
