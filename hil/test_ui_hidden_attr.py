#!/usr/bin/env python3
"""The `hidden` attribute actually hides things in the UI.

2026-09-13: the four mic meter rows were on screen permanently. `_updateLevelMeters()` sets
`row.hidden = true` for every unconfigured slot and always had, but `.level-meter-row` sets
`display: flex`, and ANY author rule beats the browser's own `[hidden] { display: none }` UA rule
regardless of specificity. So a rig with one mic slot configured showed three empty "mic 2 / mic 3
/ mic 4" bars, eating vertical space for nothing. The fix is the standard normalize.css reset.

This is a static check on the shipping HTML — no browser, no lights, no network. It cannot prove
the rendered result (that was measured in a headless browser when the fix landed: hidden rows went
from offsetHeight 14 to 0). What it CAN do is stop the reset being deleted, and catch the next
element that grows the same bug — any class driven by the `hidden` attribute that also sets its own
`display`, which is the exact shape of the original defect.

    python3 hil/test_ui_hidden_attr.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    html = open(os.path.join(ROOT, "ui", "index.html"), encoding="utf-8").read()
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
    # Strip CSS comments before matching anything. The first draft of this test passed/failed on
    # the prose in the comment right above the fix, which mentions the very rule it was looking
    # for — a test that greps its own documentation proves nothing.
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)

    print("the reset that makes the hidden attribute work at all")
    reset = re.search(r"\[hidden\]\s*\{[^}]*display:\s*none[^}]*\}", css)
    check("[hidden] { display: none } is present", reset is not None)
    # Without !important a later author rule setting display on the element's own class wins on
    # source order — which is precisely how this broke the first time.
    check("and it is !important, so an element's own display rule can't beat it",
          reset is not None and "!important" in reset.group(0),
          "" if reset is None else reset.group(0).strip())

    print("no element driven by the hidden ATTRIBUTE sets its own display")
    # Classes/ids that JS toggles via the attribute (`el.hidden = ...`), not the `hidden` CLASS.
    attr_driven = set()
    for var in re.findall(r"(?m)(\w+)\.hidden\s*=", html):
        attr_driven.add(var)
    # Resolve those variables back to the selectors they were queried with, best-effort: any
    # querySelector/getElementById literal assigned to that variable name.
    selectors = set()
    for var in attr_driven:
        for sel in re.findall(r"%s\s*=\s*document\.(?:getElementById\(['\"]([^'\"]+)|querySelector\(['\"]([^'\"]+))" % re.escape(var), html):
            s = sel[0] or sel[1]
            selectors.add("#" + s if sel[0] else s)
    # The mic rows are reached by index off a NodeList rather than a named variable, so name the
    # one class this file knows is attribute-driven explicitly.
    selectors.add(".level-meter-row")
    offenders = []
    for sel in sorted(selectors):
        for rule in re.findall(r"(?m)^\s*" + re.escape(sel) + r"\s*\{[^}]*\}", css):
            if re.search(r"display:\s*(?!none)", rule):
                offenders.append(sel)
                break
    # .level-meter-row IS one of these — that is the whole point — so the guarantee is not "none
    # of them do", it is "the !important reset above is what makes that safe". Report them so the
    # next one added is visible rather than silent.
    print("       (these set their own display and rely on the reset: %s)"
          % (", ".join(offenders) or "none"))
    check("every such element is covered by the reset", reset is not None and "!important" in reset.group(0),
          "%d element(s) depend on it" % len(offenders))

    print("the mic rows still ship hidden by default")
    rows = re.findall(r'<div class="level-meter-row mic-meter-row" id="mic\d-level-row" hidden>', html)
    check("all four mic slots start hidden", len(rows) == 4, "found %d" % len(rows))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
