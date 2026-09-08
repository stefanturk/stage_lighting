#!/usr/bin/env python3
"""The spawned strip worker, end to end: shared mmap, the stdin control channel, and exit.

This is the test for the mechanism the forked design didn't need. A forked worker inherited
its shared arrays, its config queue and its stop Event from the parent for free; a SPAWNED one
inherits nothing, so all three of those became explicit — an mmap both sides open by path,
newline-delimited JSON on stdin, and EOF-means-stop. Each is a place where the two processes
can disagree silently: a layout skew paints the wrong strip, a dropped config line leaves a
worker driving strips it no longer owns, and a missed EOF is an orphan streaming at hardware
the next instance also owns.

Runs the real worker as a real subprocess against a real mapping, with device simulation on so
nothing reaches the network. No router, no hardware.

    python3 hil/test_strip_worker_ipc.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import strip_worker as sw                                          # noqa: E402

WORKER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "strip_worker.py")
IPS = ["10.99.0.1", "10.99.0.2"]
N_SEG = 15


def _spawn(bus_path, wid, n_workers):
    return subprocess.Popen(
        [sys.executable, "-u", WORKER, bus_path, str(wid), str(n_workers)],
        stdin=subprocess.PIPE)


def _send(p, msg):
    p.stdin.write((json.dumps(msg) + "\n").encode())
    p.stdin.flush()


def _wait_for(fn, timeout=5.0):
    """Poll a condition instead of sleeping a guessed interval."""
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-42s %s" % ("ok" if ok else "FAIL", name, detail))

    tmp = tempfile.mkdtemp(prefix="stripbus")
    bus_path = os.path.join(tmp, "bus")
    bus = sw.StripBus(bus_path, create=True)

    print("shared mmap layout")
    check("bus file is the computed size", os.path.getsize(bus_path) == sw.BUS_BYTES,
          "%d bytes" % sw.BUS_BYTES)
    # A second mapping of the same path is exactly what the worker does. If the layout or the
    # size disagreed between the two constructions, this is where it shows up.
    peer = sw.StripBus(bus_path)
    slot = bus.attach(IPS[0], N_SEG)
    bus.write_all(slot, (10, 20, 30), N_SEG)
    check("writes are visible through a second mapping",
          peer.read(slot, N_SEG) == [(10, 20, 30)] * N_SEG)
    bus.set_ctl(slot, slew_s=0.0, entry_until=0.0, dim_until=0.0, dim_frac=1.0)
    check("control block crosses the mapping", peer.ctl[slot * sw._STRIP_CTL_N + 3] == 1.0)
    peer.close()

    for ip in IPS:
        bus.attach(ip, N_SEG)
    for s in bus.slot_of.values():
        bus.set_ctl(s, slew_s=0.0, entry_until=0.0, dim_until=0.0, dim_frac=1.0)
        bus.write_all(s, (10, 20, 30), N_SEG)

    print("one spawned worker")
    p = _spawn(bus_path, 0, 1)
    # sim "drop" makes _sendto_safe return without touching the network while every layer above
    # it — slew, packet build, dedupe, the razer handshake — runs for real.
    _send(p, {"ips": bus.slot_of, "delay": {}, "bridge": [], "disabled": {},
              "suppress": [], "sim_wire": "drop", "sim_ips": IPS})
    ticks = lambda: bus.stats[0 * sw._STRIP_STAT_N]
    frames = lambda: bus.stats[0 * sw._STRIP_STAT_N + 1]
    check("worker ticks", _wait_for(lambda: ticks() > 10), "%d ticks" % ticks())
    check("worker sends frames for both strips", _wait_for(lambda: frames() >= 2),
          "%d frames" % frames())
    check("heartbeat is being stamped", bus.stats[0 * sw._STRIP_STAT_N + 5] > 0)

    t0, f0 = ticks(), frames()
    time.sleep(1.0)
    rate = ticks() - t0
    # 40Hz nominal; a loaded dev machine will not hit it exactly, and this is a correctness
    # test, not a benchmark — it only has to show the loop is actually pacing itself.
    check("tick rate is in the right decade", 20 <= rate <= 50, "%.0f ticks/s" % rate)
    # Unchanged colors must dedupe down to the 1Hz keepalive rather than streaming at 40Hz.
    check("unchanged frames dedupe to the keepalive", (frames() - f0) <= 8,
          "%d frames in 1s" % (frames() - f0))

    print("control channel")
    _send(p, {"suppress": IPS})
    time.sleep(0.4)
    f0 = frames()
    time.sleep(0.8)
    check("suppress stops output for those ips", frames() == f0,
          "%d frames while suppressed" % (frames() - f0))
    _send(p, {"suppress": []})
    check("un-suppress resumes output", _wait_for(lambda: frames() > f0))

    print("shutdown")
    # EOF on stdin is the stop signal, and the reason it is: it works even when the parent was
    # SIGKILLed or replaced by execv, neither of which can run cleanup code.
    p.stdin.close()
    check("worker exits on stdin EOF", _wait_for(lambda: p.poll() is not None, 5.0),
          "exit code %s" % p.poll())
    if p.poll() is None:
        p.kill()

    print("two workers shard the strips")
    for s in bus.slot_of.values():          # fresh state: both slots dirty again
        bus.write_all(s, (40, 50, 60), N_SEG)
    base = [bus.stats[w * sw._STRIP_STAT_N + 1] for w in range(2)]
    ps = [_spawn(bus_path, w, 2) for w in range(2)]
    for w, q in enumerate(ps):
        _send(q, {"ips": bus.slot_of, "delay": {}, "bridge": [], "disabled": {},
                  "suppress": [], "sim_wire": "drop", "sim_ips": IPS})
    got = _wait_for(lambda: all(bus.stats[w * sw._STRIP_STAT_N + 1] - base[w] >= 1
                                for w in range(2)), 6.0)
    check("each worker drives its own shard", got,
          "frames %s" % [bus.stats[w * sw._STRIP_STAT_N + 1] - base[w] for w in range(2)])
    for q in ps:
        q.stdin.close()
    check("both workers exit on EOF",
          _wait_for(lambda: all(q.poll() is not None for q in ps), 5.0),
          "exit codes %s" % [q.poll() for q in ps])
    for q in ps:
        if q.poll() is None:
            q.kill()

    bus.close()
    bus.unlink()
    os.rmdir(tmp)
    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
