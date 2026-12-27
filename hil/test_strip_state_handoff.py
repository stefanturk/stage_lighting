#!/usr/bin/env python3
"""Per-strip state that lives in a driver must reach the process actually driving the strip.

This is the test for the bug class that cost a live outage on 2026-09-08, and it exists
because the obvious test did not catch it. Razer streaming mode is remembered per StripDriver,
and with workers running there are two of them per strip — the engine's and the owning
worker's — while the strip itself has only ONE real state. A remap took strips out of
streaming mode; only the main process knew; the worker went on streaming razer frames at
hardware that had stopped listening. Perfect mapping, black strips, nothing logged anywhere.
hil/test_strip_slew_parity.py passed all day while that was happening, because the arithmetic
was never wrong.

So: the arithmetic has its own test, and this one covers the HANDOFFS. Every piece of per-strip
state the main process owns but the worker acts on gets a case here —

    razer armed   ·   which slots a worker owns   ·   mapping suppress
    per-device delay   ·   disabled segments   ·   the bridge ip set   ·   sim wire mode

— plus the two mechanical ways a handoff silently fails: a control message that could not be
written, and a worker replaced by the watchdog with an empty driver and no idea what it owns.

Both sides are the real code. The parent's messages go through the real _worker_send over a
real pipe, and are folded in by the worker's own strip_worker.apply_msgs. No router, no
hardware, no subprocesses.

    python3 hil/test_strip_state_handoff.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
import strip_worker as sw                                          # noqa: E402

IPS = ["10.99.0.1", "10.99.0.2", "10.99.0.3"]
NSEG = 15


class _PipeProc(object):
    """Stands in for a worker's subprocess.Popen: a real non-blocking pipe, nothing more.

    Real, because the thing under test is partly os.write's behaviour on a full pipe — a fake
    that always accepts would prove the opposite of what this file is for."""

    def __init__(self):
        r, w = os.pipe()
        os.set_blocking(w, False)
        self._r, self._w = r, w
        self.stdin = os.fdopen(w, "wb", 0)
        self.returncode = None

    def poll(self):
        return self.returncode

    def messages(self):
        """Everything written since the last call, decoded the way the worker decodes it."""
        os.set_blocking(self._r, False)
        data = b""
        while True:
            try:
                chunk = os.read(self._r, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            data += chunk
        out = []
        for line in data.split(b"\n"):
            if line.strip():
                out.append(json.loads(line.decode()))
        return out

    def close(self):
        for fd in (self._r,):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            self.stdin.close()
        except OSError:
            pass


def _engine(tmp, n_workers=2):
    """A SceneEngine with only the strip-output attributes populated.

    Deliberately not a constructed engine: the real __init__ starts discovery, a dozen threads
    and the HTTP server, none of which this is about. The methods under test are called
    unbound, so they are the same code the running server executes."""
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng._strip_bus = sl.StripBus(os.path.join(tmp, "bus"), create=True)
    eng._strip_worker_procs = [_PipeProc() for _ in range(n_workers)]
    eng._strip_worker_n = n_workers
    eng._strip_worker_born = [0.0] * n_workers
    eng._strip_worker_deaths = [[] for _ in range(n_workers)]
    eng._strip_cfg_dirty = True
    eng._strip_cfg_next_check = 0.0
    eng._strip_cfg_last = None
    eng._strip_n = {ip: NSEG for ip in IPS}
    eng._strip_delay = {}
    eng._seg_disabled = {}
    eng._bridge_strip_ips = set()
    eng.strip_flush_hz = 40.0
    eng._strip_mapping_suppress = set()
    eng._disabled_row_ips = set()
    eng._disabled_sku_ips = set()
    eng.strips = sw.StripDriver()
    for ip in IPS:
        eng._strip_bus.attach(ip, NSEG)
    return eng


def _worker_view(eng, wid=0):
    """Fold everything the parent has sent worker `wid` through the worker's own parser."""
    cfg = {"ips": {}, "delay": {}, "bridge": set(), "disabled": {}, "suppress": set()}
    rearm, forget = sw.apply_msgs(cfg, eng._strip_worker_procs[wid].messages())
    return cfg, rearm, forget


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-46s %s" % ("ok" if ok else "FAIL", name, detail))

    tmp = tempfile.mkdtemp(prefix="handoff")
    eng = _engine(tmp)

    print("the config a worker is given")
    eng._strip_delay = {IPS[0]: 0.12}
    eng._seg_disabled = {IPS[1]: [3, 7]}
    eng._bridge_strip_ips = {IPS[2]}
    sw.sim_set("drop", IPS)
    sl.SceneEngine._strip_worker_cfg_push(eng, force=True)
    cfg, _, _ = _worker_view(eng)

    check("every mapped strip reaches the worker", set(cfg["ips"]) == set(IPS),
          "%d slots" % len(cfg["ips"]))
    check("slots agree with the parent's map", cfg["ips"] == eng._strip_bus.slot_of)
    check("per-device delay crosses", cfg["delay"].get(IPS[0]) == 0.12)
    check("disabled segments cross", cfg["disabled"].get(IPS[1]) == [3, 7])
    eng._seg_partial = {IPS[1]: frozenset((7, 8)), IPS[2]: frozenset((0, 1))}
    sl.SceneEngine._strip_worker_cfg_push(eng, force=True)
    part = _worker_view(eng)[0]["disabled"]
    check("Partial's dark pieces cross too", (part.get(IPS[1]), part.get(IPS[2])) == ([3, 7, 8], [0, 1]), part)
    eng._seg_partial = {}
    # bridge/suppress are sets in the engine and lists on the wire — this is where a JSON
    # round trip could quietly turn a membership test into a no-op.
    check("bridge set survives the JSON round trip", cfg["bridge"] == {IPS[2]},
          "worker sees %r" % (cfg["bridge"],))
    check("sim wire mode crosses", sw._SIM_WIRE == "drop")

    print("mapping suppress")
    eng._strip_mapping_suppress = {IPS[0]}
    eng._strip_cfg_dirty = True
    sl.SceneEngine._strip_worker_cfg_push(eng, force=True)
    cfg, _, _ = _worker_view(eng)
    check("a suppressed strip is suppressed in the worker", cfg["suppress"] == {IPS[0]},
          "worker sees %r" % (cfg["suppress"],))
    eng._strip_mapping_suppress = set()

    print("razer state — the 2026-09-08 outage")
    # The engine taking a strip out of streaming mode invalidates the WORKER's belief that it
    # is armed. Nothing about the engine's own driver tells the worker that.
    sl.SceneEngine._strips_razer_exit(eng, IPS[0])
    seen = [_worker_view(eng, w)[1] for w in range(eng._strip_worker_n)]
    check("razer_exit re-arms that strip on EVERY worker",
          all(IPS[0] in r for r in seen), "rearms per worker: %r" % seen)
    # ...and the engine's own _razer_t must not be what decides whether to forward it. With
    # workers driving, the engine's driver may never have armed the strip at all.
    eng.strips._razer_t.clear()
    sl.SceneEngine._strips_razer_exit(eng, IPS[1])
    check("forwarded even when the engine never armed it",
          IPS[1] in _worker_view(eng)[1])

    print("a worker replaced by the watchdog")
    old = eng._strip_worker_procs[0]
    eng._strip_worker_procs[0] = _PipeProc()
    # The real relaunch path, with the actual subprocess launch stubbed out — what is being
    # tested is what the engine SAYS to a fresh worker, not that Popen works (test_strip_-
    # worker_ipc.py covers that).
    real_launch = sl._strip_worker_launch
    sl._strip_worker_launch = lambda *a: eng._strip_worker_procs[0]
    try:
        sl.SceneEngine._strip_worker_spawn(eng, 0)
    finally:
        sl._strip_worker_launch = real_launch
    _cfg, rearm, _ = _worker_view(eng, 0)
    check("a relaunched worker is told to re-arm every strip",
          set(rearm) == set(IPS), "%d of %d" % (len(set(rearm)), len(IPS)))
    check("...and its config is marked for re-push", eng._strip_cfg_dirty)
    old.close()

    print("a handoff that could not be delivered")
    # A wedged worker stops reading; the pipe fills; os.write refuses. The parent must treat
    # that as undelivered and try again — a config recorded as sent but never received is the
    # black-strip failure with extra steps.
    eng._strip_cfg_last = None
    eng._strip_cfg_dirty = True
    stuck = eng._strip_worker_procs[1]
    filler = b"x" * 4096
    while True:                       # fill the pipe buffer without draining it
        try:
            if os.write(stuck.stdin.fileno(), filler) < len(filler):
                break
        except BlockingIOError:
            break
    sl.SceneEngine._strip_worker_cfg_push(eng, force=True)
    check("an undelivered config is not recorded as sent", eng._strip_cfg_last is None)
    check("...and stays dirty so the next tick retries", eng._strip_cfg_dirty)

    print("the bus contract")
    # Both sides compute their offsets from the same constants, in one file. If that ever
    # stops being true, this is the cheapest place to find out.
    check("bus size matches the declared layout",
          os.path.getsize(eng._strip_bus.path) == sw.BUS_BYTES, "%d bytes" % sw.BUS_BYTES)
    check("stats block holds every possible worker",
          len(eng._strip_bus.stats) >= sl.STRIP_MAX_WORKERS * sl._STRIP_STAT_N)
    slot = eng._strip_bus.slot_of[IPS[0]]
    eng._strip_bus.write_all(slot, (7, 8, 9), NSEG)
    check("a frame written by the parent reads back per segment",
          eng._strip_bus.read(slot, NSEG) == [(7, 8, 9)] * NSEG)

    for p in eng._strip_worker_procs:
        p.close()
    eng._strip_bus.close()
    eng._strip_bus.unlink()
    os.rmdir(tmp)
    sw.sim_set(None, ())
    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
