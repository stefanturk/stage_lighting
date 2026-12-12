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

Nothing here needs lights, a mixer, or the router. Node is used for the browser half if it is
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


def _strip_js_comments(src):
    """Line and block comments out. Every check in this file that greps code must run through
    here first: the comments in ui/index.html deliberately quote the wrong way of doing things,
    so a check that reads them proves the opposite of what it claims."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(re.sub(r"//.*$", "", ln) for ln in src.splitlines())


def html_css():
    html = open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)      # never match our own prose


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

    print("the light picker draws the real stage, without colliding with it")
    stage = _grab(js, "_renderMicStage")
    paint = _grab(js, "_paintMicStage")
    check("_renderMicStage() builds structure only", stage is not None)
    check("_paintMicStage() exists as a separate colour pass", paint is not None)
    if stage:
        # CODE only. The comment inside _renderMicStage explains what it must not do, naming
        # buildStageMap and the light-<pos> ids in as many words -- a check that read the prose
        # would fail on a correct implementation and pass on a wrong one with no comment.
        code = _strip_js_comments(stage)
        # buildStageMap() is hard-wired to #stage-map, writes ids light-<pos> and mutates
        # single-instance diff caches (_lastRGB, stripGridEls). A second map that reused either
        # the function or the id space would fight the real one on every frame.
        check("the picker does not call buildStageMap", "buildStageMap" not in code)
        check("...and uses its own id prefix", "micdot-" in code and "`light-" not in code)
    if paint:
        check("strips are painted from the shared _bucketStripColors helper",
              "_bucketStripColors" in paint)
        check("...and bulbs from the frame the stage is currently showing",
              "_micStageLights" in paint)
        check("cells are diffed, not rewritten every poll", "_micDotRGB" in paint)
    check("the picker repaints off the existing poll, not a timer of its own",
          "_paintMicStage()" in js and "setInterval(_paintMicStage" not in js)
    # The rings have to be outlines: the background is live colour now, so a border or a
    # box-shadow ring would be fighting whatever the light happens to be doing.
    css = html_css()
    for name, cls in (("this channel", "on"), ("another channel", "other")):
        rule = re.search(r"\.mic-dot\.%s\s*\{([^}]*)\}" % cls, css)
        check("the %s ring is drawn as an outline" % name,
              rule is not None and "outline:" in rule.group(1), rule and rule.group(1).strip())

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
%s
%s
%s
function _micSlotForChannel(ch) { return micSlots.findIndex(s => s && s.channel === ch); }
function _micNote() {}
let micDefaultThreshold = 1000;   // what /state publishes; the panel reads it from there
%s                                // the real MIC_SLOTS line, lifted from the page
function _renderMicDetail() {}
function _buildInputsPanel() {}
function applyMicSlots() {}
let beatChannels = [];            // _inputRoles labels kick/snare from this
let micSlots = [
  { channel: 11, threshold: 1500, lights: [1, 2], enabled: true },
  { channel: 12, threshold: 2600, lights: [5],    enabled: false },
  { channel: 13, threshold: 700,  lights: [7],    enabled: true },
];
let _micSel = 11;
toggleMicLight(1);            // 11 keeps light 2
toggleMicLight(2);            // 11 now drives nothing at all
const after = JSON.parse(JSON.stringify(micSlots));
const roles = _inputRoles();
// The slot 11 just gave up must be REUSED, not added to. This is the whole request: with 8
// slots on the rig, a channel driving nothing cannot be allowed to hold one.
_micSel = 20;
const reused = _ensureMicSlot();
const lenAfterReuse = micSlots.length;
const reusedThresh = micSlots[reused] && micSlots[reused].threshold;
toggleMicLight(3);            // give it a light, so it is genuinely spent now
// Fill every remaining slot -- each with a light, or it would be free and reused forever.
// This is the check that would have caught a cap raised in one place and left at 4 in another.
let ch = 30, guard = 0;
while (micSlots.length < MIC_SLOTS && guard++ < 50) {
  _micSel = ch++;
  if (_ensureMicSlot() >= 0) toggleMicLight(9);
}
const filledTo = micSlots.length;
const canEditWhenFull = (() => { _micSel = 99; return _micCanEdit(); })();
// ...and giving one back opens the door again, without the list ever changing length.
micSlots[2].lights = [];
const canEditAfterFree = (() => { _micSel = 99; return _micCanEdit(); })();
const lenAfterFree = micSlots.length;
console.log(JSON.stringify({ after, roles, reused, lenAfterReuse, reusedThresh, filledTo,
                             slots: MIC_SLOTS, canEditWhenFull, canEditAfterFree,
                             lenAfterFree, deflt: _micDefaultThreshold() }));
""" % (_grab(js, "toggleMicLight"), _grab(js, "_ensureMicSlot"),
       _grab(js, "_micCanEdit"), _grab(js, "_micDefaultThreshold"),
       _grab(js, "_micSlotFree"), _grab(js, "_micFreeSlotIndex"),
       _grab(js, "_inputRoles"),
       re.search(r"^\s*const MIC_SLOTS = \d+;", js, re.M).group(0).strip())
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

    # ── Unpicking every light gives the slot back (2026-09-15) ────────────────────
    # Reported: channel 23 still read "mic 5" after every light was deselected, and only
    # "Clear this channel" would release it. With 8 slots on the rig that is a slot lost to a
    # channel that cannot light anything.
    print("a channel that drives nothing has given its slot back")
    check("it is no longer announced as a mic light", "11" not in r["roles"],
          "%s" % (r["roles"],))
    check("...while a channel that still drives lights is", r["roles"].get("13") == "mic 3",
          "%s" % (r["roles"],))
    check("the next channel REUSES that slot rather than spending a new one",
          r["reused"] == 0 and r["lenAfterReuse"] == 3,
          "claimed slot %s, list length %s" % (r["reused"], r["lenAfterReuse"]))
    check("...starting at the default threshold, not the old tenant's",
          r["reusedThresh"] == r["deflt"], "%s" % (r["reusedThresh"],))
    check("the page and ui24_audio agree on how many slots there are",
          r["slots"] == ui24_audio.MIC_SLOTS,
          "page %s, ui24_audio %s" % (r["slots"], ui24_audio.MIC_SLOTS))
    check("...and that many can actually be filled", r["filledTo"] == ui24_audio.MIC_SLOTS,
          "%s" % r["filledTo"])
    check("one more than that is refused", r["canEditWhenFull"] is False)
    check("but unpicking one slot's lights lets a new channel in again",
          r["canEditAfterFree"] is True)
    # The point of the whole design: freeing never shortens the list, because a slot's index is
    # an address in the capture child's shared memory.
    check("...and freeing it did not renumber anything",
          r["lenAfterFree"] == ui24_audio.MIC_SLOTS, "%s" % r["lenAfterFree"])

    print("clearing a channel resets the slot in place, it never splices")
    clr = _grab(js, "clearMicSlot")
    check("clearMicSlot() exists", clr is not None)
    if clr:
        check("it does not splice the slot list", "splice" not in _strip_js_comments(clr))
        check("...it writes a fresh empty slot at the same index",
              "micSlots[slot] = {" in _strip_js_comments(clr))

    print("the threshold slider only ever produces multiples of 100")
    curve = js[js.index("const MIC_SLIDER_MAX_RAW"):js.index("function _renderMicDetail")]
    probe = curve + """
const bad = [], vals = new Set();
for (let v = 0; v <= MIC_SLIDER_POSITIONS; v++) {
  const r = _sliderToRaw(v);
  vals.add(r);
  if (v > 0 && r % MIC_THRESH_STEP !== 0) bad.push([v, r]);
}
const stable = [100, 1000, 1100, 2200, 2500, 5000, 20000]
  .every(r => _sliderToRaw(_rawToSlider(r)) === r);
console.log(JSON.stringify({ bad: bad.length, zero: _sliderToRaw(0), floor: _sliderToRaw(1),
                             stable, has1000: [...vals].includes(1000),
                             pct1000: _rawToPct(1000), pctMax: _rawToPct(20000) }));
"""
    q = json.loads(subprocess.check_output(["node", "-e", probe]).decode())
    check("every position above zero lands on a multiple of 100", q["bad"] == 0,
          "%d strays" % q["bad"])
    check("position 0 is the only way to reach raw 0", q["zero"] == 0 and q["floor"] == 100,
          "0->%s, 1->%s" % (q["zero"], q["floor"]))
    check("1000 — the default — is actually reachable by dragging", q["has1000"] is True)
    # If this drifts, re-opening the panel silently rewrites a threshold nobody touched.
    check("a saved multiple of 100 round-trips through the slider unchanged",
          q["stable"] is True)
    # The reason the curve was kept instead of going linear with step=100.
    check("the bar is still readable down where thresholds live",
          q["pct1000"] > 25.0, "raw 1000 sits at %.1f%% of the bar (linear would be 5%%)"
          % q["pct1000"])
    check("...and the top of the bar is the top of the slider", round(q["pctMax"]) == 100)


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
    # Migration ADDS one key the posted shape has not got: the band filter, defaulted. That is
    # deliberate and is what makes filtering arrive on every slot already on the rig.
    check("_migrate_mic_lights preserves all three, lights and thresholds included",
          [{k: v for k, v in m.items() if k not in ("filter", "vox_level", "band_level")} for m in migrated] == posted,
          "%s" % (migrated,))
    check("...and defaults the band filter and its two levels (None = the automatic level) it did not have",
          [m["filter"] for m in migrated] == ["vox"] * 3
          and all(m["vox_level"] is None and m["band_level"] is None for m in migrated))
    check("...including the empty light list", migrated[0]["lights"] == [])

    print("every slot the server accepts is a slot the capture child can fire")
    many = [{"channel": 10 + i, "threshold": 1000.0 + i, "lights": [i], "enabled": True}
            for i in range(ui24_audio.MIC_SLOTS)]
    eng2 = sl.SceneEngine.__new__(sl.SceneEngine)
    eng2._mic_wake = __import__("threading").Event()
    eng2.set_mic_lights(many)
    check("the server keeps all MIC_SLOTS of them",
          len(eng2._mic_lights_cfg) == ui24_audio.MIC_SLOTS,
          "%d of %d" % (len(eng2._mic_lights_cfg), ui24_audio.MIC_SLOTS))
    # This is the half that was broken: two bare [:8] literals let the server persist 8 slots
    # while _parse_mic_slots truncated to MIC_SLOTS=4, so slots 5-8 saved and never fired.
    gates = ui24_audio._parse_mic_slots({"mic_lights": many})
    check("and the capture child builds a gate for every one of them",
          len(gates) == ui24_audio.MIC_SLOTS
          and [g["channel"] for g in gates] == [s["channel"] for s in many],
          "%s" % ([g["channel"] for g in gates],))
    check("the last slot's threshold survives the trip",
          gates[-1]["threshold"] == many[-1]["threshold"], "%s" % (gates[-1],))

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
