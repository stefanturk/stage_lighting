"""Mood vibe measure (parts/21f_mood_vibe.py): pure-function checks, no audio, no engine.

Synthetic songs fed as (loudness, bass) per 50 ms frame: steady loud, steady quiet, a drop,
a hit after a drop, silence, and the same song at a different gain.
"""
import importlib.util
import math
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("mood_vibe", os.path.join(ROOT, "parts", "21f_mood_vibe.py"))
mv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mv)

DT = 0.05
FLOOR = 100.0       # 40 dB: well under the quiet songs below, well over the 20 dB gap
fails = []


def check(name, ok, extra=""):
    print(("ok   " if ok else "FAIL ") + name + (("  " + extra) if extra else ""))
    if not ok:
        fails.append(name)


def db(x):
    return 10 ** (x / 20.0)


def song(parts, gain=1.0, seed=1):
    """parts = [(seconds, loud_dB, bass_dB), ...] with a little wobble. Returns frame list."""
    rnd = random.Random(seed)
    out = []
    for secs, l, b in parts:
        for _ in range(int(secs / DT)):
            out.append((db(l + rnd.uniform(-1.5, 1.5)) * gain, db(b + rnd.uniform(-1.5, 1.5)) * gain))
    return out


def run(frames, floor=FLOOR):
    v = mv.Vibe(floor)
    states = []
    for l, b in frames:
        states.append(v.feed(l, b, DT))
    return states


def bands_over(states, t0, t1):
    return {s.band for s in states[int(t0 / DT):int(t1 / DT)] if s.warm and not s.silent}


def events(states):
    return [e for s in states for e in s.events]


# Verse (loud 80 / bass 74) -> breakdown (quiet 70, bass way down 56) -> drop back (88/80).
SHOW = [(40, 80, 74), (20, 70, 56), (20, 88, 80)]
st = run(song(SHOW))
check("loud verse before the break is not DARK", "DARK" not in bands_over(st, 20, 38))
check("breakdown reaches DARK", "DARK" in bands_over(st, 40, 60))
check("hit comes back to CRAZY", "CRAZY" in bands_over(st, 62, 80))
ev = events(st)
check("one drop event", ev.count("drop") == 1, str(ev))
check("one hit event, after the drop", ev.count("hit") == 1 and ev.index("drop") < ev.index("hit"), str(ev))

# Steady loud and steady quiet: no events; a flat song sits in STANDARD, not pinned at an end.
for name, parts in (("steady loud", [(90, 90, 82)]), ("steady quiet", [(90, 60, 50)])):
    s2 = run(song(parts))
    check(name + ": no events", not events(s2), str(events(s2)))
    check(name + ": stays STANDARD", bands_over(s2, 20, 90) == {"STANDARD"}, str(bands_over(s2, 20, 90)))

# Warm-up: nothing is judged until enough of the song has been heard.
check("warm-up: STANDARD and no events", bands_over(st, 0, 7) <= {"STANDARD"} and not [e for s in st[:int(7 / DT)] for e in s.events])

# Silence stays Auto Dim's job: a gap under the floor keeps the band and sends no event.
gap = run(song([(40, 80, 74), (10, 20, 10), (10, 80, 74)]))
check("silence flagged silent", all(s.silent for s in gap[int(42 / DT):int(49 / DT)]))
check("silence sends no events", not [e for s in gap[int(40 / DT):int(50 / DT)] for e in s.events])
check("band unchanged through silence", len({s.band for s in gap[int(41 / DT):int(49 / DT)]}) == 1)
# A quiet break that is still ABOVE the floor is a drop, not silence (the brief's definition).
quiet_ok = run(song([(40, 80, 74), (20, 66, 54)]))
check("quiet-but-audible break is not silent", not any(s.silent for s in quiet_ok))
check("quiet-but-audible break is DARK", "DARK" in bands_over(quiet_ok, 45, 60))

# Level shift: the same song 6 dB louder / quieter gives the same bands (ranges move with it).
base = [s.band for s in run(song(SHOW, 1.0))]
for g, nm in ((db(6), "+6 dB"), (db(-6), "-6 dB")):
    sh = [s.band for s in run(song(SHOW, g))]
    same = sum(a == b for a, b in zip(base, sh)) / len(base)
    check("level-shifted copy (%s) matches" % nm, same > 0.97, "%.3f" % same)

# Hysteresis: a score parked right on a line does not chatter.
edge = song([(30, 80, 74)]) + song([(60, 74.5, 68)], seed=3)
s3 = run(edge)
flips = sum(1 for a, b in zip(s3[1:], s3[:-1]) if a.band != b.band)
check("no chatter on a borderline song", flips <= 4, "flips=%d" % flips)

# Pure: same input, same output (no hidden clock or state outside the object).
a = [s.band for s in run(song(SHOW))]
b = [s.band for s in run(song(SHOW))]
check("deterministic", a == b)


# Input sense: kick/snare-only feeds are spiky, full mixes are dense.
def sense(frames, floor=FLOOR):
    m = mv.MoodInputSense(floor)
    out = None
    for l, _ in frames:
        out = m.feed(l, DT)
    return out


def spiky(secs, hit_db=85, gap_db=40):
    rnd = random.Random(5)
    f = []
    for i in range(int(secs / DT)):
        on = (i % 10) < 2                                  # a hit every half second, 100 ms long
        f.append((db((hit_db if on else gap_db) + rnd.uniform(-2, 2)), 0.0))
    return f


check("sense: kick/snare-like feed is drums", sense(spiky(60)) == "drums")
check("sense: dense full-mix-like feed is mix", sense(song([(60, 85, 78)])) == "mix")
check("sense: says drums until it has heard enough", sense(song([(12, 85, 78)])) == "drums")
check("sense: follows a change from drums to a mix", sense(spiky(40) + song([(90, 85, 78)])) == "mix")
check("sense: a quiet stretch inside a mix does not flip it",
      sense(song([(60, 85, 78), (15, 70, 60), (60, 85, 78)])) == "mix")
check("sense: silence says nothing", sense(spiky(40) + song([(40, 10, 5)])) == "drums")

print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
