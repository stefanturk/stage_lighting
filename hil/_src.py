"""Source text of the program, for the tests that assert on the code itself.

stage_lighting.py is a small hub that execs parts/NN_name.py into one namespace, so "read
stage_lighting.py" no longer returns the program. stage_source() returns the hub followed by every
part in the hub's own order, which is the original single file's text (plus the hub's loader), so
substring and index checks keep meaning what they meant.
"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def stage_source():
    with open(os.path.join(ROOT, "stage_lighting.py"), encoding="utf-8") as f:
        hub = f.read()
    names = None
    for node in ast.parse(hub).body:
        if (isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_HUB_PARTS"
                                                  for t in node.targets)):
            names = ast.literal_eval(node.value)
    if not names:
        return hub          # still a single-file program
    out = [hub]
    for n in names:
        with open(os.path.join(ROOT, "parts", n + ".py"), encoding="utf-8") as f:
            out.append(f.read())
    return "".join(out)
