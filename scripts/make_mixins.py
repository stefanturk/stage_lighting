#!/usr/bin/env python3
"""Split class SceneEngine (parts/13_scene_engine.py, ~16.5k lines) into mixin classes, one part each.

  scripts/make_mixins.py            # run from the repo root; rewrites parts/ and the hub's part list

Method text moves verbatim. Cuts land on class-body statement boundaries (decorators and directly
preceding comments stay with their def). Rules, all checked here or by split_check.py:
  * a property getter and its .setter stay in one mixin (the setter decorator names the getter);
  * the only class-level statement that uses ANOTHER class constant by bare name past the base
    (FRONT_WHITE_SCENES -> SCENE_GROUPS) is moved into the base class, which owns the constants;
  * no name is defined twice across chunks (the original's last-definition-wins would flip to
    first-wins under MRO) — except property getter/setter pairs, which share a chunk.
Result: class SceneEngine(_Mixin1, ..., _Mixin8) with the constants + __init__ + early methods.
Run split_check.py with --alias for each mixin to prove nothing moved but its place.
"""
import ast
import re
import sys
from pathlib import Path

PARTS = Path("parts")
SRC = PARTS / "13_scene_engine.py"

# (target line in the CURRENT 13_scene_engine.py, filename tail, class name)
MIXINS = [
    (1847, "engine_glide_intro", "_EngineGlideIntroMixin"),
    (3019, "engine_strips_field", "_EngineStripsFieldMixin"),
    (6204, "engine_color_pulse", "_EngineColorPulseMixin"),
    (7447, "engine_set_scene", "_EngineSetSceneMixin"),
    (9270, "engine_brightness_crossfade", "_EngineBrightnessCrossfadeMixin"),
    (12638, "engine_hb_pulse", "_EngineHbPulseMixin"),
    (13492, "engine_core_siren", "_EngineCoreSirenMixin"),
    (15073, "engine_mapping_remap", "_EngineMappingRemapMixin"),
]
MOVE_TO_BASE = {"FRONT_WHITE_SCENES"}


def main():
    text = SRC.read_text()
    lines = text.splitlines(keepends=True)
    tree = ast.parse(text)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SceneEngine")
    if any(n.lineno > cls.end_lineno for n in tree.body):
        sys.exit("code after the class — not handled")

    def start_of(n):
        s = min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])])
        while s > 1 and lines[s - 2].startswith("    #"):
            s -= 1
        return s

    body = cls.body
    starts = [start_of(n) for n in body]

    def node_index_for(target):
        i = max(k for k, s in enumerate(starts) if s <= target)
        # never begin a chunk on a setter: its getter must be in the same chunk
        while any(isinstance(d, ast.Attribute) and d.attr == "setter"
                  for d in getattr(body[i], "decorator_list", [])):
            i -= 1
        return i

    cut_idx = [node_index_for(t) for t, _, _ in MIXINS]
    if cut_idx != sorted(set(cut_idx)):
        sys.exit("cuts collapsed or out of order: %s" % cut_idx)
    bounds = cut_idx + [len(body)]

    def span(i0, i1):          # lines for body nodes [i0, i1)
        a = starts[i0]
        b = (starts[i1] - 1) if i1 < len(body) else cls.end_lineno
        return a, b

    # statements to relocate into the base
    moved = []
    for i, n in enumerate(body):
        if i >= cut_idx[0] and isinstance(n, ast.Assign):
            names = {x.id for t in n.targets for x in ast.walk(t) if isinstance(x, ast.Name)}
            if names & MOVE_TO_BASE:
                moved.append(i)
    if len(moved) != len(MOVE_TO_BASE):
        sys.exit("expected to relocate %s, found nodes %s" % (MOVE_TO_BASE, moved))

    def chunk_text(i0, i1):
        out = []
        a, b = span(i0, i1)
        skip = {}
        for m in moved:
            if i0 <= m < i1:
                skip[m] = (starts[m], (starts[m + 1] - 1) if m + 1 < len(body) else cls.end_lineno)
        ln = a
        while ln <= b:
            hit = next((v for v in skip.values() if v[0] == ln), None)
            if hit:
                ln = hit[1] + 1
                continue
            out.append(lines[ln - 1])
            ln += 1
        return "".join(out)

    preamble = "".join(lines[:cls.lineno - 1])
    base_body = chunk_text(0, cut_idx[0])
    relocated = "".join("".join(lines[starts[m] - 1:(starts[m + 1] - 1) if m + 1 < len(body)
                                       else cls.end_lineno])
                        for m in moved)
    bases = ", ".join(c for _, _, c in MIXINS)
    base = (preamble + "class SceneEngine(%s):\n" % bases + base_body.rstrip("\n") + "\n\n"
            + relocated.rstrip("\n") + "\n")
    # class docstring/body of the original begins on the line after `class SceneEngine:`
    first = lines[cls.lineno - 1]
    assert first.strip() == "class SceneEngine:", first

    # --- write new part files --------------------------------------------------------------
    old = {p.name: p for p in PARTS.glob("*.py")}
    http, main_entry = old.pop("14_http_server.py"), old.pop("15_main_entry.py")
    old.pop("13_scene_engine.py")
    http_txt, main_txt = http.read_text(), main_entry.read_text()
    for p in (http, main_entry, SRC):
        p.unlink()
    n = 13
    names = []
    for k, (t, tail, cname) in enumerate(MIXINS):
        txt = "class %s:\n" % cname + chunk_text(cut_idx[k], bounds[k + 1]).rstrip("\n") + "\n"
        compile(txt, tail, "exec")
        name = "%02d_%s" % (n, tail)
        (PARTS / (name + ".py")).write_text(txt)
        names.append(name)
        n += 1
    compile(base, "scene_engine", "exec")
    (PARTS / ("%02d_scene_engine.py" % n)).write_text(base)
    names.append("%02d_scene_engine" % n)
    n += 1
    (PARTS / ("%02d_http_server.py" % n)).write_text(http_txt)
    names.append("%02d_http_server" % n)
    n += 1
    (PARTS / ("%02d_main_entry.py" % n)).write_text(main_txt)
    names.append("%02d_main_entry" % n)

    # --- hub part list: first 12 parts unchanged, then the new ones -------------------------
    hub = Path("stage_lighting.py")
    h = hub.read_text()
    m = re.search(r"_HUB_PARTS = \(\n(.*?)\)\n", h, re.S)
    cur = re.findall(r'"([^"]+)"', m.group(1))
    keep = [c for c in cur if int(c[:2]) < 13]
    allnames = keep + names
    new_tuple = "".join('    "%s",\n' % c for c in allnames)
    hub.write_text(h[:m.start(1)] + new_tuple + h[m.end(1):])
    for c in allnames:
        assert (PARTS / (c + ".py")).exists(), c
    print("OK:", len(allnames), "parts; mixins:", [c for _, _, c in MIXINS])
    for k, (t, tail, cname) in enumerate(MIXINS):
        a, b = span(cut_idx[k], bounds[k + 1])
        print("  %-34s %-34s old lines %6d-%-6d (%d methods)" % (tail, cname, a, b,
              sum(isinstance(x, ast.FunctionDef) for x in body[cut_idx[k]:bounds[k + 1]])))


if __name__ == "__main__":
    main()
