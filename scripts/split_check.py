#!/usr/bin/env python3
"""Prove a module split moved code without changing it.

Fingerprints every top-level function, class (header + class-level statements), method,
and module-level assignment in an ORIGINAL source (a git ref's stage_lighting.py or a file)
and in a PACKAGE (a directory of .py files), then compares them as multisets.

  scripts/split_check.py --orig HEAD:stage_lighting.py --pkg stage_lighting/ \
      [--alias StripsMixin=SceneEngine ...] [--allow allow.txt]

Exit 0 only if nothing is missing, extra, or changed (apart from --allow'd keys).
Imports are ignored (they legitimately change when code moves). A class that was split
into mixins is compared by method name via --alias MixinName=OriginalClass.
"""
import argparse
import ast
import hashlib
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


def _h(node):
    return hashlib.sha1(ast.dump(node, include_attributes=False).encode()).hexdigest()[:12]


def _import_only_try(node):
    return isinstance(node, ast.Try) and all(
        isinstance(s, (ast.Import, ast.ImportFrom, ast.Assign)) for s in node.body)


def _targets(node):
    ts = node.targets if isinstance(node, ast.Assign) else [node.target]
    out = []
    for t in ts:
        for n in ast.walk(t):
            if isinstance(n, ast.Name):
                out.append(n.id)
    return out


def fingerprint(src, aliases):
    """-> {key: [hash, ...]} for one source text."""
    fp = defaultdict(list)
    tree = ast.parse(src)

    def cls_name(n):
        return aliases.get(n, n)

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant):
            continue  # module docstring / bare string
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fp["def " + node.name].append(_h(node))
        elif isinstance(node, ast.ClassDef):
            cname = cls_name(node.name)
            head = ast.ClassDef(name=cname, bases=node.bases, keywords=node.keywords,
                                body=[], decorator_list=node.decorator_list)
            # Mixins legitimately change base lists; only hash the header of non-aliased classes.
            if node.name == cname:
                fp["class " + cname].append(_h(head))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fp["def %s.%s" % (cname, sub.name)].append(_h(sub))
                elif isinstance(sub, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    names = ",".join(_targets(sub))
                    fp["cattr %s.%s" % (cname, names)].append(_h(sub))
                elif isinstance(sub, ast.ClassDef):
                    fp["class %s.%s" % (cname, sub.name)].append(_h(sub))
                elif isinstance(sub, ast.Expr) and isinstance(getattr(sub, "value", None), ast.Constant):
                    continue  # class docstring
                else:
                    fp["cstmt %s %s" % (cname, _h(sub))].append(_h(sub))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            fp["assign " + ",".join(_targets(node))].append(_h(node))
        elif _import_only_try(node):
            continue
        else:
            fp["stmt " + _h(node)].append(_h(node))
    return fp


def load_orig(spec):
    if ":" in spec and not Path(spec).exists():
        return subprocess.check_output(["git", "show", spec], text=True)
    return Path(spec).read_text()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--orig", required=True)
    ap.add_argument("--pkg", required=True, help="directory of .py files (searched recursively)")
    ap.add_argument("--alias", action="append", default=[], help="Mixin=OriginalClass")
    ap.add_argument("--allow", help="file of keys (one per line) allowed to differ")
    a = ap.parse_args()
    aliases = dict(x.split("=", 1) for x in a.alias)

    want = fingerprint(load_orig(a.orig), {})
    got = defaultdict(list)
    for p in sorted(Path(a.pkg).rglob("*.py")):
        for k, v in fingerprint(p.read_text(), aliases).items():
            got[k].extend(v)

    allow = set()
    if a.allow:
        allow = {l.strip() for l in Path(a.allow).read_text().splitlines() if l.strip() and not l.startswith("#")}

    bad = []
    for k in sorted(set(want) | set(got)):
        if k in allow:
            continue
        w, g = sorted(want.get(k, [])), sorted(got.get(k, []))
        if w == g:
            continue
        if not g:
            bad.append("MISSING  " + k)
        elif not w:
            bad.append("EXTRA    " + k)
        else:
            bad.append("CHANGED  " + k)
    n = sum(len(v) for v in want.values())
    if bad:
        print("\n".join(bad))
        print("\n%d problem(s) over %d fingerprinted items" % (len(bad), n))
        return 1
    print("OK: %d items identical (%d keys)" % (n, len(want)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
