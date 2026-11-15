#!/usr/bin/env python3
"""Cut stage_lighting.py into part files that the hub execs into ONE shared namespace.

  scripts/make_parts.py --src stage_lighting.py --out OUTDIR

Writes OUTDIR/stage_lighting.py (the hub) and OUTDIR/parts/NN_name.py. Nothing is retyped:
parts are verbatim line ranges. Cuts are validated, and the run FAILS unless

  hub head + parts (in order) + hub tail  ==  the source file, byte for byte.

Why exec into one namespace and not real modules: the program rebinds module globals at
runtime (`global _last_scan_devices`, `_TM`, the audio child's `_diag_record`), and ~90 tests read
and patch `sl.X`. Separate modules would leave stale copies behind silently. See the plan notes in
the commit message that added this script.
"""
import argparse
import ast
import sys
from pathlib import Path

# (first line of the part in the CURRENT stage_lighting.py, part name). A cut is snapped up over
# any comment lines directly above it, so a comment stays with the code it describes.
CUTS = [
    (72, "tap_tempo"),
    (1179, "audio_dsp"),
    (2174, "audio_capture"),
    (4886, "dmx_driver"),
    (6038, "head_motion"),
    (8314, "govee"),
    (8629, "strip_workers"),
    (8852, "bulb_forensics"),
    (9027, "metrics_and_sampler"),
    (10087, "history_and_bridge"),
    (11493, "supervision_and_settings"),
    (12095, "ocean_and_segments"),
    (12614, "scene_engine"),
    (29202, "http_server"),
    (31134, "main_entry"),
]
HEAD_END = 71            # lines 1..71 (imports) stay in the hub, verbatim
GUARD = 'if __name__ == "__main__":'

LOADER = '''
# ── Part files ─────────────────────────────────────────────────────────────────
# The program lives in parts/NN_name.py, run in order INTO THIS MODULE'S NAMESPACE (not imported as
# separate modules). That is deliberate: the code rebinds module globals at runtime
# (`global _last_scan_devices`, `_TM`, the audio child's `_diag_record`) and tests read and patch
# `stage_lighting.X`; real modules would leave stale copies of those names in every importer.
# Order matters exactly as it did in the single file: a part may only use, at import time, names
# defined above it. To read a function: grep the parts/ directory.
_HUB_PARTS = (
%(names)s)
_hub_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "parts")
for _hub_part in _HUB_PARTS:
    _hub_path = os.path.join(_hub_dir, _hub_part + ".py")
    with open(_hub_path, "rb") as _hub_f:
        exec(compile(_hub_f.read(), _hub_path, "exec"), globals())
del _hub_dir, _hub_part, _hub_path, _hub_f

'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="stage_lighting.py")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    text = Path(a.src).read_text()
    lines = text.splitlines(keepends=True)
    tree = ast.parse(text)

    # Top-level spans (decorators included) — a cut may not fall strictly inside one.
    spans = []
    for n in tree.body:
        start = min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])])
        spans.append((start, n.end_lineno))

    def snap(cut):
        while cut > 1 and lines[cut - 2].startswith("#"):
            cut -= 1
        return cut

    cuts = [(snap(c), name) for c, name in CUTS]
    tail_start = next(i + 1 for i in range(len(lines) - 1, -1, -1) if lines[i].startswith(GUARD))
    bounds = [c for c, _ in cuts] + [tail_start]
    problems = []
    for b in bounds:
        for s, e in spans:
            if s < b <= e:
                problems.append("cut at line %d falls inside a top-level statement (%d-%d)" % (b, s, e))
    if sorted(bounds) != bounds or len(set(bounds)) != len(bounds):
        problems.append("cuts not strictly increasing")
    if bounds[0] != HEAD_END + 1:
        problems.append("first cut %d != HEAD_END+1 (%d); comment above first cut was snapped"
                        % (bounds[0], HEAD_END + 1))
    if problems:
        print("\n".join(problems))
        return 1

    out = Path(a.out)
    (out / "parts").mkdir(parents=True, exist_ok=True)
    head = "".join(lines[:HEAD_END])
    tail = "".join(lines[tail_start - 1:])
    parts = []
    names = []
    for i, (cut, name) in enumerate(cuts):
        end = bounds[i + 1] - 1
        body = "".join(lines[cut - 1:end])
        pname = "%02d_%s" % (i + 1, name)
        (out / "parts" / (pname + ".py")).write_text(body)
        parts.append(body)
        names.append('    "%s",\n' % pname)
        compile(body, pname + ".py", "exec")      # each part must parse on its own
    hub = head + LOADER % {"names": "".join(names)} + "\n" + tail
    (out / "stage_lighting.py").write_text(hub)

    # THE GATE: head + parts + tail must be the source, byte for byte.
    rebuilt = head + "".join(parts) + tail
    if rebuilt != text:
        print("GATE FAILED: joined parts differ from the source")
        return 1
    print("OK: %d parts, joined == source (%d bytes); hub is %d lines"
          % (len(parts), len(text.encode()), hub.count("\n")))
    for i, (cut, name) in enumerate(cuts):
        print("  %02d_%-26s lines %6d-%-6d" % (i + 1, name, cut, bounds[i + 1] - 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
