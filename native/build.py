#!/usr/bin/env python3
"""Build the C++ parts of Stage Lighting for THIS machine (needs a C++ compiler). Without it everything runs in Python, as before.
  python3 native/build.py          build into native/build/
shared/ is also compiled into the DMX plug's firmware (the dmx_wifi repo), so test a change there too: native/README.md.
Switch it off with STAGE_NATIVE=0, or by deleting native/build."""
import os, platform, shutil, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))

def lib_path():
    return os.path.join(HERE, "build", "strips-%s-%s.so" % (sys.platform, platform.machine()))

def main():
    cxx = os.environ.get("CXX") or shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
    if not cxx:
        print("no C++ compiler here: Stage Lighting keeps running in Python"); return 1
    out = lib_path(); os.makedirs(os.path.dirname(out), exist_ok=True); tmp = out + ".tmp"
    # -ffp-contract=off: no fused multiply-adds, so every number rounds exactly as Python's does
    r = subprocess.run([cxx, "-std=c++17", "-O2", "-ffp-contract=off", "-Wall", "-Wextra", "-shared", "-fPIC", "-fvisibility=default", "-DPLUG_MAX_PIECES=128",
                        os.path.join(HERE, "strips.cpp"), os.path.join(HERE, "shared", "beatlight.cpp"), os.path.join(HERE, "shared", "govee.cpp"), "-o", tmp])
    if r.returncode: return r.returncode
    os.replace(tmp, out); print("built", os.path.relpath(out)); return 0

if __name__ == "__main__": sys.exit(main())
