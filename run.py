#!/usr/bin/env python3
"""Launcher for stage_lighting. Deliberately tiny — see below for why it exists at all.

THE POINT OF THIS FILE IS BYTECODE CACHING, AND IT IS WORTH ~40MB PER START.

CPython never caches the bytecode of the module it runs as `__main__`. So while
stage_lighting.py was launched directly, every single start — every deploy, every watchdog
restart, every reboot — re-parsed 1.16MB of source from scratch. Measured cost of that parse:

    25% of the file ( 4673 lines)  ->  +8.5 MB peak
    50% of the file ( 9347 lines)  -> +18.7 MB peak
    100%           (18696 lines)   -> +41.6 MB peak

against a router with 118MB of RAM and, at the moment it restarts, typically 20-41MB free. That
is the whole "a deploy sometimes leaves nothing running" bug: it is a coin flip on free memory,
and process age only ever mattered because an older process leaves less of it. From the execv
bracket in the crash log:

    avail 41.2 MB at execv -> survived
    avail 28.4 MB at execv -> died
    avail 19.8 MB at execv -> died

An IMPORTED module is cached. Measured end to end — the whole `import stage_lighting`, not just
the parse:

    cold (must compile)      peak +45.7 MB
    warm (cached bytecode)   peak +11.5 MB

i.e. it hands back ~34MB at every start, which is the difference between the surviving deploy and
the two that died. (The bare bytecode load is only 1.7MB; the remaining 11.5MB is the module's
own objects, which are unavoidable either way.) The router already had a
__pycache__/stage_lighting.cpython-36.pyc sitting next to the source — dated 13 days earlier than
the source it was built from, never read, never refreshed, because of exactly this rule.

Note for anyone re-measuring this on a Mac: Apple's system Python sets sys.pycache_prefix to
~/Library/Caches/com.apple.python, so no __pycache__ appears next to the source and it looks like
caching is broken. It isn't. The router has no prefix set and writes __pycache__/ in place.

So: launch this, not stage_lighting.py. `python3 run.py --strip-workers 2`.

What this does NOT fix: the first start after a deploy always finds the cache stale (new source)
and has to compile once, so that one restart still gambles. The watchdog covers it, and once that
compile lands the cache is warm for every restart after it. Fixing that case properly means
shipping precompiled bytecode, which needs a matching Python 3.6 to build it.

Keep this file SMALL. Its own compile is paid on every start, uncached, for the same reason.
"""
import os
import sys

# Launched by absolute path (procd runs `python3 /root/stage_lighting/run.py`), so sys.path[0] is
# already this directory and the import below resolves. Made explicit anyway: a future launcher
# invoked via a symlink or `python3 -` would not get it, and the failure mode would be a confusing
# ImportError at boot rather than anything pointing here.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# THE ROUTER'S PYTHON REFUSES TO WRITE BYTECODE UNLESS TOLD OTHERWISE, and without this line
# everything above is theatre: the import still compiles, the cache is never written, and every
# start pays the full ~46MB again. Measured on the rig — `sys.dont_write_bytecode` is True out of
# the box with no PYTHONDONTWRITEBYTECODE set, no sitecustomize and nothing in site.py, so it is
# patched into the OpenWrt python3 build itself. That is a sensible default for an embedded box
# (it avoids flash writes), which is why this is flipped HERE, for this process only, rather than
# anywhere system-wide.
#
# The flash cost is exactly one file. OpenWrt ships its stdlib as .pyc with the .py stripped
# (measured: 521 .pyc, 0 .py), so there is no stdlib source for this to compile or write — the
# only thing that gets cached is stage_lighting.py's own ~433KB, rewritten once per deploy
# against 69.7MB free. strip_worker.py is spawned as its own script, so it stays __main__ and is
# unaffected either way.
sys.dont_write_bytecode = False


def _cache_state():
    """Whether the bytecode cache was actually usable this start, for the log line below.

    Worth reporting rather than assuming: a read-only filesystem, a stale .pyc, or a Python
    upgrade all silently fall back to compiling, and the only visible symptom would be the
    startup slowness and memory spike this file exists to remove. Cheap — one stat."""
    import glob
    import importlib.util
    # The program is parts/*.py (stage_lighting.py is only a hub that loads them), so the cache that
    # matters is one .pyc per part. Report the worst case: any miss means this start compiles.
    srcs = sorted(glob.glob(os.path.join(_HERE, "parts", "*.py")))
    if not srcs:
        srcs = [os.path.join(_HERE, "stage_lighting.py")]     # still a single-file program
    miss = stale = 0
    for src in srcs:
        try:
            pyc = importlib.util.cache_from_source(src)
        except (NotImplementedError, ValueError):
            return "cache: path unknown"
        if not os.path.exists(pyc):
            miss += 1
            continue
        try:
            if os.path.getmtime(pyc) < os.path.getmtime(src):
                stale += 1
        except OSError:
            return "cache: unreadable"
    if miss or stale:
        return ("cache: MISS (%d of %d parts have no .pyc, %d stale — this start compiles, ~46MB peak)"
                % (miss, len(srcs), stale))
    return "cache: hit (%d parts)" % len(srcs)


def main():
    state = _cache_state()
    import stage_lighting
    # Printed AFTER the import so a cache miss is attributable to this start rather than the
    # next one. procd routes stdout to syslog, so this lands in `logread` next to STARTED.
    print("[run] %s" % state, flush=True)
    stage_lighting.main()


if __name__ == "__main__":
    main()
