#!/usr/bin/env python3
"""Build the C++ parts of Stage Lighting for THIS machine (needs a C++ compiler). Without it everything runs in Python, as before.
  python3 native/build.py          build into native/build/
  python3 native/build.py --sync   first copy shared/ from the DMX plug's repo next door (~/Desktop/Python/dmx_wifi)
  python3 native/build.py --check  is shared/ the same as the plug's? Changes nothing. Exit 0 = yes, or that repo is not here
Switch it off with STAGE_NATIVE=0, or by deleting native/build."""
import os, platform, shutil, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))
SHARED = ("scenes.h", "beatlight.h", "beatlight.cpp", "govee.h", "govee.cpp", "govee_skus.h")
PLUG = os.path.join(os.path.dirname(os.path.dirname(HERE)), "dmx_wifi", "firmware_eval", "scenes")

def lib_path():
    return os.path.join(HERE, "build", "strips-%s-%s.so" % (sys.platform, platform.machine()))

def differs():
    return [f for f in SHARED if open(os.path.join(PLUG, f)).read() != open(os.path.join(HERE, "shared", f)).read()]

def main():
    if "--check" in sys.argv:
        bad = differs() if os.path.isdir(PLUG) else []
        print("shared/ differs from the plug: " + ", ".join(bad) if bad else "shared/ is the same as the plug's")
        return 1 if bad else 0
    if "--sync" in sys.argv:
        os.makedirs(os.path.join(HERE, "shared"), exist_ok=True)
        for f in SHARED: shutil.copyfile(os.path.join(PLUG, f), os.path.join(HERE, "shared", f))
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
