#!/usr/bin/env python3
"""Run every hil/test_*.py once, one at a time, each with a hard time cap, and print a summary.

    hil/run_all.sh                # everything
    hil/run_all.sh mic ui24       # only tests whose file name contains one of the words
    HIL_TIMEOUT=60 hil/run_all.sh # a shorter cap (default 180 s)

Tests listed in hil/skip_list.txt are skipped with their reason. A test that goes over the cap is killed (its whole
process group) and counted as TIMEOUT. Exit status is 0 only if nothing failed or timed out. Sim servers use fixed
ports, so tests run strictly one after another. Never run this on the Pi or against the live rig.
"""
import glob
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CAP = float(os.environ.get("HIL_TIMEOUT", "180"))


def skips():
    out = {}
    for line in open(os.path.join(HERE, "skip_list.txt")):
        line = line.strip()
        if line and not line.startswith("#"):
            name, _, why = line.partition("#")
            out[name.strip()] = why.strip()
    return out


def main(words):
    skip = skips()
    rows = []
    for path in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
        name = os.path.basename(path)[:-3]
        if words and not any(w in name for w in words):
            continue
        if name in skip:
            rows.append(("SKIP", name, 0, skip[name]))
            print("SKIP %-40s %s" % (name, skip[name]), flush=True)
            continue
        t0 = time.time()
        p = subprocess.Popen([sys.executable, path], cwd=os.path.dirname(HERE), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, start_new_session=True,
                             env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        try:
            out = p.communicate(timeout=CAP)[0].decode("utf-8", "replace")
            status = "OK" if p.returncode == 0 else "FAIL"
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            out, status = "", "TIMEOUT"
        lines = [l for l in out.strip().splitlines() if l.strip()]
        rows.append((status, name, time.time() - t0, lines[-1][:150] if lines and status != "OK" else ""))
        print("%-7s %-40s %5.0fs %s" % (status, name, time.time() - t0, rows[-1][3]), flush=True)
    bad = [r for r in rows if r[0] in ("FAIL", "TIMEOUT")]
    print("\n== %d ok, %d failed, %d timed out, %d skipped" % (
        sum(r[0] == "OK" for r in rows), sum(r[0] == "FAIL" for r in rows),
        sum(r[0] == "TIMEOUT" for r in rows), sum(r[0] == "SKIP" for r in rows)))
    for r in bad:
        print("   %s %s" % (r[0], r[1]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
