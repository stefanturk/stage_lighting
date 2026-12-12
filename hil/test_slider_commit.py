#!/usr/bin/env python3
"""A slider must not wait for `change` to send its value — on an iPad it may never come.

Reported 2026-09-22, about the new silence threshold: "it only seems to update the threshold
slider once per ipad refresh. Weird but I was able to change it once, then not again, till
refresh."

Reproduced in WebKit (Safari's engine) under an iPad profile, against --sim. Four taps on the
slider, reading the browser's own state and the server's after each:

    tap 1 @25%: label=300    tick=1.5%   server=10500   active=BODY
    tap 2 @60%: label=4900   tick=24.5%  server=10500   active=BODY
    tap 3 @40%: label=1400   tick=7%     server=10500   active=BODY
    tap 4 @80%: label=11700  tick=58.5%  server=11700   active=BODY   <- finally posted

`active=BODY` is the cause: iOS Safari never focuses a range input, and `change` on an unfocused
range then arrives late or not at all. The number and the amber line moved every time, because
those are driven by `input` -- so the UI showed a threshold the rig was not using, which is worse
than doing nothing visible at all. After committing from `input` instead, all four taps posted.

Every OTHER slider in this file (drift, the four brightness thumbs, warmth) already listens on
`input`; the two threshold sliders were the exceptions, and BOTH were affected -- a mic light's
threshold had the identical bug and nobody had pinned it down.

So the rule, and what this file enforces: a range input that has to reach the server commits from
`input`, debounced, and never from `change`. Static -- no browser needed to run it.

    python3 hil/test_slider_commit.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-64s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    html = open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    # Comments first, always: a test that greps the prose explaining the fix proves nothing.
    # Same lesson this suite already learned in test_ui_hidden_attr.py.
    code = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)

    ranges = re.findall(r"<input[^>]*type=[\"']?range[\"']?[^>]*>", code)
    print("no range input anywhere commits on `change`")
    check("the file still has sliders to check at all", len(ranges) >= 6,
          "%d range inputs" % len(ranges))
    for tag in ranges:
        ident = (re.search(r'id="([^"]+)"', tag) or [None, "?"])[1]
        check("#%s does not rely on onchange" % ident, "onchange" not in tag,
              " ".join(tag.split())[:90])
    # Admin Undo (2026-12-06) listens for `change` on sliders, but only to RECORD the old value when a drag ends; the
    # value is still committed from `input`. So the rule is: a change listener may exist only for undo bookkeeping (the
    # shared watchForUndo / watchWindowForUndo helpers and the all-scenes drift knob's undo), the Devices window's
    # My-lights tick, and the screen-orientation lock -- never a commit path.
    allowed = ("watchForUndo", "watchWindowForUndo", "driftAllSlider", "screen.orientation", "applyMyLights")
    stray = []
    for m in re.finditer(r"addEventListener\((['\"])change\1", code):
        ctx = code[max(0, m.start() - 700):m.end() + 400]
        if not any(a in ctx for a in allowed):
            stray.append(code[max(0, m.start() - 60):m.end() + 40].replace("\n", " "))
    check("...and no change listener is attached to a slider in script either (undo bookkeeping aside)",
          not stray, str(stray[:2]))

    print("the two threshold sliders commit from input, debounced")
    for ident, handler in (("mic-thresh-slider", "onMicThreshInput"),
                           ("silence-slider", "onSoundFloorInput")):
        tag = next((t for t in ranges if 'id="%s"' % ident in t), "")
        check("#%s fires %s on input" % (ident, handler),
              'oninput="%s()"' % handler in tag, " ".join(tag.split())[:90])
        body = code[code.index("function %s" % handler):]
        body = body[:body.index("\n  }") + 4]
        check("...and %s commits through the debounce" % handler,
              "_commitSlider(" in body)

    print("the debounce sends one POST when the finger settles, not forty during the drag")
    m = re.search(r"const SLIDER_COMMIT_MS = (\d+)", code)
    check("there is a debounce interval at all", m is not None)
    if m:
        ms = int(m.group(1))
        # Long enough to collapse a drag into one request into a single-threaded server; short
        # enough that letting go feels immediate.
        check("it is between 100ms and 600ms", 100 <= ms <= 600, "%dms" % ms)
    helper = code[code.index("function _commitSlider"):]
    helper = helper[:helper.index("\n  }") + 4]
    check("a later move cancels the pending send, so a drag is one request",
          "clearTimeout" in helper and "setTimeout" in helper)
    # BOTH the cancel and the store have to be keyed. Checking for the name once was satisfied
    # by the clearTimeout line alone, and a mutation that stored every pending send in one shared
    # variable -- so dragging the silence slider would cancel a pending mic threshold -- survived.
    check("each slider debounces on its own key, so one cannot swallow the other's send",
          helper.count("_sliderCommit[key]") == 2,
          "keyed in %d of the 2 places" % helper.count("_sliderCommit[key]"))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
