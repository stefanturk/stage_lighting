#!/usr/bin/env python3
"""Heartbeat: a longer flash that keeps its colour longer still, and a centre-out pulse on strips.

Asked for 2026-09-23:
  "Heartbeat needs to be better on strips. Can we have a pulse coming from the center of the
   strips outward like two comets? ... pretty fast, and be a 'gaussian' in shape"
  "make heartbeat brighter for longer" -> "Longer flash and keep color for even longer than that!"

Checked:
  1. The envelope: full brightness for the first half of the decay, the complement for the first
     80%; brightness falls before the colour does; both reach the floor at the end.
  2. The pulse: peaks on the middle segment at the flash, then two symmetric peaks run outward and
     have left the strip by HB_PULSE_TRAVEL_S.
  3. On a real simulated rig: a flashing strip is brighter in the middle than at its ends just
     after the flash, and brighter at the ends than the middle a moment later.

    python3 hil/test_heartbeat_pulse.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

E = sl.SceneEngine
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def envelope():
    print("1. the flash envelope")
    d = 2.0
    v, c = E._hb_envelope(0.0, d)
    check("flash starts at full brightness and full complement", (v, c) == (1.0, 1.0), (v, c))
    v, c = E._hb_envelope(0.45 * d, d)
    check("still full brightness 45% of the way through", v == 1.0, v)
    v, c = E._hb_envelope(0.70 * d, d)
    check("at 70% brightness is falling but the complement is still held",
          0.0 < v < 1.0 and c == 1.0, (round(v, 3), c))
    v, c = E._hb_envelope(0.90 * d, d)
    check("at 90% the colour is melting back", 0.0 < c < 1.0, round(c, 3))
    v, c = E._hb_envelope(d, d)
    check("both reach the floor at the end", (v, c) == (0.0, 0.0), (v, c))
    old_mid = E._flash_decay(0.5 * d, d)
    check("brighter for longer than the old single fade (at half way)",
          E._hb_envelope(0.5 * d, d)[0] > old_mid + 0.3, "%.2f vs old %.2f"
          % (E._hb_envelope(0.5 * d, d)[0], old_mid))


def pulse():
    print("2. the strip pulse")
    n = 45
    first = [E._hb_pulse(k, n, 0.0) for k in range(n)]
    check("peaks on the middle segment at the flash", first.index(max(first)) == 22,
          first.index(max(first)))
    mid = [E._hb_pulse(k, n, E.HB_PULSE_TRAVEL_S * 0.3) for k in range(n)]
    left = mid[:22].index(max(mid[:22]))
    right = 23 + mid[23:].index(max(mid[23:]))
    check("then two peaks run outward, symmetric about the middle",
          left < 18 and right > 26 and abs((22 - left) - (right - 22)) <= 1, (left, right))
    check("...with the middle dark between them", mid[22] < 0.2, round(mid[22], 3))
    done = [E._hb_pulse(k, n, E.HB_PULSE_TRAVEL_S) for k in range(n)]
    check("gone off both ends by HB_PULSE_TRAVEL_S", max(done) < 0.2, round(max(done), 3))
    check("a short strip still gets a pulse", max(E._hb_pulse(k, 4, 0.0) for k in range(4)) > 0.85)


def live():
    print("3. on a simulated rig")
    eng = sl.SceneEngine(sl.VirtualDriver(12), None, sl.TapTempo())
    sl._engine_ref[0] = eng
    eng.sim_devices("4x15,8x1", "drop")
    eng.scene_speeds["heartbeat"] = 3              # Ultra: a flash every beat, lots of samples
    eng.scene_drifts["heartbeat"] = 0.0
    eng._update_staged_color(255, 0, 0)
    frames = []                                     # (t, slot, brightness)
    orig = eng._set_slot

    def spy(slot, r, g, b, on=True, force=False, raw=False):
        frames.append((time.monotonic(), slot, max(r, g, b)))
        return orig(slot, r, g, b, on=on, force=force, raw=raw)

    eng._set_slot = spy
    try:
        eng.set_scene("heartbeat", instant=True, reason="test")
        time.sleep(6.0)
    finally:
        eng._set_slot = orig
    strips = [eng._dev_slot_list(d) for d in eng._strip_indices]
    centre_first = ends_later = 0
    for slots in strips:
        n = len(slots)
        mid_s, end_s = slots[n // 2], (slots[0], slots[-1])
        by_t = {}
        for t, slot, lvl in frames:
            if slot in slots:
                by_t.setdefault(round(t, 3), {})[slot] = lvl
        seq = sorted(by_t.items())
        for i, (t, fr) in enumerate(seq):
            if mid_s in fr and all(e in fr for e in end_s):
                if fr[mid_s] > 200 and max(fr[e] for e in end_s) < fr[mid_s] * 0.8:
                    centre_first += 1
                if max(fr[e] for e in end_s) > 200 and fr[mid_s] < min(fr[e] for e in end_s):
                    ends_later += 1
    check("strips show the middle lit before the ends", centre_first > 0, centre_first)
    check("...and the ends lit brighter than the middle as the pulse arrives", ends_later > 0,
          ends_later)


def main():
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
    sl.SETTINGS_PATH.write_text("{}")
    try:
        envelope()
        pulse()
        live()
    finally:
        sl.SETTINGS_PATH = real_path
    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    sys.stdout.flush()
    os._exit(0 if not FAILED else 1)          # scene/flush threads are not ours to join


if __name__ == "__main__":
    main()
