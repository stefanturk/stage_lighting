#!/usr/bin/env python3
"""Checkers / Split / location entries: every strip wipes cleanly, and they all finish together.

Reported 2026-09-23: "When checkers and split roll out, they seem to only roll out for a few
seconds and then blend into the scene ... Is there a way we can just make all strips rollout at
once, that way its for a more deterministic amount of time?"

Two causes, both checked here:
  * Every strip already started its wipe at t=0, but each took its own bucketed time, so a
    12-segment strip finished long before a 45-segment one. Now all take
    AUTHORED_STRIP_WIPE_BEATS.
  * The generic 2s strip entry ease (STRIP_ENTRY_FADE_S) smeared each wipe's front into a
    crossfade. It is now off for these scenes, as it already was for Fireworks. That ease sits
    DOWNSTREAM of every published colour, so the sharpness is measured on the wire itself.

    python3 hil/test_strip_wipe_entry.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _engine():
    eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices("1x45,1x12,4x1", "drop")
    return eng


def _far(c, w, tol=60):
    return max(abs(int(c[i]) - int(w[i])) for i in range(3)) > tol


class _Null(object):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def windows(eng):
    print("the 2s strip entry ease is off for the wipe scenes, still on elsewhere")
    for name in ("checkers", "split", "stage"):
        eng.set_scene(name, instant=False, reason="test")
        time.sleep(0.2)
        check("%s: no entry ease" % name, eng._strip_entry_until == 0.0,
              "%.2f" % eng._strip_entry_until)
    eng.set_scene("mirror", instant=False, reason="test")
    time.sleep(0.2)
    check("mirror still eases in", eng._strip_entry_until > time.monotonic() + 0.5)


def schedule(eng):
    print("every strip wipes over the same time")
    wipes = {}
    orig = eng._set_slot
    first = {}

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        if slot not in first and eng._gen == gen[0] and not eng._outgoing_active():
            first[slot] = time.monotonic()
        return orig(slot, r, g, b, on=on, force=force, raw=raw)

    gen = [None]
    eng.set_scene("disco", instant=True, reason="test")
    time.sleep(1.0)
    eng._set_slot = spy
    try:
        t0 = time.monotonic()
        eng.set_scene("checkers", instant=False, reason="test")
        gen[0] = eng._gen
        time.sleep(0.1 + sl.SceneEngine.AUTHORED_STRIP_WIPE_BEATS * eng.tap.beat_seconds + 1.0)
    finally:
        eng._set_slot = orig
    for dev in sorted(eng._strip_indices):
        slots = eng._dev_slot_list(dev)
        ts = [first.get(s) for s in slots]
        if None in ts:
            wipes[len(slots)] = None
            continue
        wipes[len(slots)] = max(ts) - min(ts)
    want = sl.SceneEngine.AUTHORED_STRIP_WIPE_BEATS * eng.tap.beat_seconds
    check("both strips were wiped", None not in wipes.values(), wipes)
    if None not in wipes.values():
        a, b = wipes[45], wipes[12]
        check("the 12 and the 45 take the same time (to within a frame or two)",
              abs(a - b) < 0.2 + want / 12, "45: %.2fs, 12: %.2fs" % (a, b))
        check("...which is AUTHORED_STRIP_WIPE_BEATS", abs(a - want) < 0.35,
              "45: %.2fs vs %.2fs" % (a, want))


def sharp(eng):
    print("the wipe's front is sharp on the wire")
    eng.scene_drifts["checkers"] = 0.0
    eng.scene_drifts["all"] = 0.0
    eng._update_staged_color(0, 255, 0)          # old: green everywhere
    eng.set_scene("all", instant=True, reason="test")
    time.sleep(1.5)
    eng._update_staged_color(255, 0, 0)          # new: red / its pale complement
    ip = eng.light_map[[d for d in eng._strip_indices if len(eng._dev_slot_list(d)) == 45][0]]
    eng.set_scene("checkers", instant=False, reason="test")
    lags, frames, prev = [], 0, None
    t_end = time.monotonic() + sl.SceneEngine.AUTHORED_STRIP_WIPE_BEATS * eng.tap.beat_seconds
    time.sleep(0.4)
    while time.monotonic() < t_end - 0.3:
        # The wire against what the scene asked for (_strip_buf, upstream of the flush loop's
        # ease). Checkers' own slew is 0, so without the entry ease the two agree to within a
        # frame; the 2s ease holds most of a strip visibly short of its target throughout.
        # Checkers flips its board on the beat, and a flip can land between reading the target
        # and reading the wire. So a segment only counts as lagging if the wire matches NEITHER
        # this target nor the previous one: one flush of latency is fine, a 2s ease is not.
        with eng._strip_lock if hasattr(eng, "_strip_lock") else _Null():
            want = list(eng._strip_buf.get(ip) or [])
        cols = eng.strips._last_wire.get(ip)
        if cols and want and prev and len(cols) == len(want) == len(prev):
            frames += 1
            lag = sum(1 for c, w, pw in zip(cols, want, prev)
                      if w is not None and pw is not None and _far(c, w) and _far(c, pw))
            lags.append(lag)
        prev = want
        time.sleep(0.05)
    check("sampled the wire during the wipe", frames > 10, frames)
    # The wipe front itself trails the target by a flush or so (1-3 segments), and a board flip
    # caught mid-flush can briefly show more, so this asks about the TYPICAL frame. With the 2s
    # ease on, every frame had the whole strip (45 of 45) off target.
    lags.sort()
    med = lags[len(lags) // 2] if lags else 99
    bad = sum(1 for x in lags if x > 6)
    check("the wire keeps up with the wipe: typically only the front lags",
          med <= 3 and bad <= max(2, len(lags) // 4),   # 3-7 of ~50 across runs on a busy machine; a stuck strip is 45 of 45 every frame
          "median %d of 45 segments off target; %d of %d frames over 6" % (med, bad, len(lags)))


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        eng = _engine()
        windows(eng)
        schedule(eng)
        sharp(eng)
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
