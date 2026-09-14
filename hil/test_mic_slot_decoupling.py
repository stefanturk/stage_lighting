#!/usr/bin/env python3
"""A mic slot's threshold does not depend on which lights it drives.

Reported 2026-09-13: *"Decouple the threshold from the number of lights selected. Right now,
deselecting lights or clearing also resets the threshold"* and *"If no lights are selected
threshold cant be moved."*

Both lived in the browser, not the server. `toggleMicLight()` created the slot on the first
LIGHT tap and spliced it back out the moment its last light was removed:

    if (!micSlots[slot].lights.length) micSlots.splice(slot, 1);

so emptying the list threw away `threshold` and `enabled` with it, and every guard of the form
`if (slot < 0) return;` then made the slider and the enable button dead until a light was picked
again. Re-picking one pushed a fresh slot at the DEFAULT threshold.

There is a third consequence nobody reported, and it is the one worth a regression test: the slot
list is POSITIONAL, and a slot's index is its index into the `mic_env` shared-memory array
(`stage_lighting.py`'s `_mic_slot_live`). Splicing slot 1 therefore renumbered slots 2 and 3 —
their meters and their gates silently moved to a different singer.

The server was always fine with an empty-lights slot; this pins both halves anyway, because the
UI is free to start posting them now and a later server "tidy-up" that dropped them would put the
bug straight back.

Nothing here needs lights, a desk, or the router. Node is used for the browser half if it is
installed; those checks are skipped (not failed) without it.

    python3 hil/test_mic_slot_decoupling.py
"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                          # noqa: E402
import ui24_audio                                                    # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []
SKIPPED = []


def check(label, ok, detail=""):
    print("  %-4s %-64s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _ui_js():
    html = open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    return "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))


def _grab(js, name):
    """Pull one top-level `function name(...) { ... }` out by brace matching."""
    m = re.search(r"(?:async\s+)?function\s+%s\s*\(" % re.escape(name), js)
    if not m:
        return None
    i = js.index("{", m.end() - 1)
    depth, j = 0, i
    while j < len(js):
        if js[j] == "{":
            depth += 1
        elif js[j] == "}":
            depth -= 1
            if depth == 0:
                return js[m.start():j + 1]
        j += 1
    return None


# ─────────────────────────────────────────────────────────────── the browser half ──
def browser_checks():
    js = _ui_js()
    print("the splice that discarded the threshold is gone")
    body = _grab(js, "toggleMicLight")
    check("toggleMicLight() exists", body is not None)
    if body:
        check("it no longer splices a slot out when its light list empties",
              "splice" not in body, body.strip().splitlines()[-4:] and "")
        check("and it no longer pushes a fresh slot with a hardcoded threshold",
              "threshold: 50" not in body and "micSlots.push" not in body)

    print("the slot is created by touching the channel, not by picking a light")
    ens = _grab(js, "_ensureMicSlot")
    check("_ensureMicSlot() exists", ens is not None)
    for fn in ("onMicThreshInput", "toggleMicSlotEnabled", "toggleMicLight"):
        b = _grab(js, fn)
        check("%s() materialises the slot via _ensureMicSlot" % fn,
              bool(b) and "_ensureMicSlot()" in b)

    print("nothing is disabled merely because no light is picked yet")
    det = _grab(js, "_renderMicDetail")
    check("_renderMicDetail() exists", det is not None)
    if det:
        # The old gate was `slot < 0`; the new one is "all slots taken and none is mine".
        check("the threshold slider is not disabled on `slot < 0`",
              "'mic-thresh-slider').disabled = slot < 0" not in det.replace('"', "'"))
        check("...it is disabled only when no slot can be had (_micCanEdit)",
              "disabled = !_micCanEdit()" in det)
        check("the same is true of the enable button", det.count("!_micCanEdit()") >= 2)

    node = subprocess.call(["which", "node"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL) == 0
    if not node:
        SKIPPED.append("node not installed — the live behaviour checks did not run")
        return

    print("running the real functions: a threshold survives losing every light")
    harness = """
%s
%s
%s
%s
function _micSlotForChannel(ch) { return micSlots.findIndex(s => s && s.channel === ch); }
function _micNote() {}
function _renderMicDetail() {}
function _buildInputsPanel() {}
function applyMicSlots() {}
let micSlots = [
  { channel: 11, threshold: 1500, lights: [1, 2], enabled: true },
  { channel: 12, threshold: 2600, lights: [5],    enabled: false },
  { channel: 13, threshold: 700,  lights: [7],    enabled: true },
];
let _micSel = 11;
toggleMicLight(1);            // 11 keeps light 2
toggleMicLight(2);            // 11 now drives nothing at all
const after = JSON.parse(JSON.stringify(micSlots));
_micSel = 20;                 // a channel with no slot yet
const madeSlot = _ensureMicSlot();
const canEditWhenFull = (() => { _micSel = 99; return _micCanEdit(); })();
console.log(JSON.stringify({ after, madeSlot, made: micSlots[3] || null,
                             canEditWhenFull, deflt: _micDefaultThreshold() }));
""" % (_grab(js, "toggleMicLight"), _grab(js, "_ensureMicSlot"),
       _grab(js, "_micCanEdit"), _grab(js, "_micDefaultThreshold"))
    out = subprocess.check_output(["node", "-e", harness]).decode()
    r = json.loads(out)
    after = r["after"]
    check("the slot is still there after its last light is removed", len(after) == 3,
          "%d slots" % len(after))
    check("...with its threshold untouched", after[0]["threshold"] == 1500,
          "threshold %s" % after[0]["threshold"])
    check("...and no lights", after[0]["lights"] == [], "%s" % (after[0]["lights"],))
    # The renumbering half. Slot index IS the mic_env index.
    check("slot 1 is still channel 12, disabled, at 2600 — not renumbered",
          after[1] == {"channel": 12, "threshold": 2600, "lights": [5], "enabled": False},
          "%s" % (after[1],))
    check("slot 2 is still channel 13", after[2]["channel"] == 13)
    check("a channel with no slot gets one on first edit, at the default",
          r["madeSlot"] == 3 and r["made"]["threshold"] == r["deflt"]
          and r["made"]["lights"] == [], "%s" % (r["made"],))
    check("a 5th channel is refused once every slot is spoken for",
          r["canEditWhenFull"] is False)


# ──────────────────────────────────────────────────────────────── the server half ──
def server_checks():
    print("the server keeps an empty-lights slot, at its own index")
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng._mic_wake = __import__("threading").Event()
    posted = [{"channel": 11, "threshold": 1500.0, "lights": [], "enabled": True},
              {"channel": 12, "threshold": 2600.0, "lights": [5], "enabled": False},
              {"channel": 13, "threshold": 700.0, "lights": [7], "enabled": True}]
    table = eng.set_mic_lights(posted)
    cfg = eng._mic_lights_cfg
    check("all three slots survive", len(cfg) == 3, "%d" % len(cfg))
    check("the empty one keeps its threshold", cfg[0]["threshold"] == 1500.0)
    check("it owns no devices, which is the whole point", 11 not in [c for c in table])
    check("slot 2 (channel 13) still owns device 7 at index 2", table.get(7) == [2],
          "%s" % (table.get(7),))
    check("a disabled slot owns nothing but is still listed", 5 not in table
          and cfg[1]["enabled"] is False)

    print("it round-trips through the settings file shape unchanged")
    migrated = sl._migrate_mic_lights({"mic_lights": posted})
    check("_migrate_mic_lights preserves all three, lights and thresholds included",
          migrated == posted, "%s" % (migrated,))
    check("...including the empty light list", migrated[0]["lights"] == [])

    print("the capture child tolerates a slot with no lights")
    parsed = ui24_audio._parse_mic_slots({"mic_lights": posted})
    check("it returns one entry per slot", len(parsed) == ui24_audio.MIC_SLOTS,
          "%d (MIC_SLOTS=%d)" % (len(parsed), ui24_audio.MIC_SLOTS))
    check("the empty slot's channel and threshold came through",
          parsed[0]["channel"] == 11 and parsed[0]["threshold"] == 1500.0, "%s" % (parsed[0],))


def main():
    browser_checks()
    server_checks()
    for s in SKIPPED:
        print("  SKIP %s" % s)
    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
