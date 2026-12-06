#!/usr/bin/env python3
"""Two lights that trade addresses must both follow their own serial.

After a cold start the router's lease table is gone and lights come back one or two addresses
off (Bryan's, 2026-09-26: ten of them). Judged by address, light A landing on light B's old
address makes B's slot "answer" -- with A -- while A's slot is missing and A can never be found,
because its new address is already mapped. Judged by serial, both follow their own light.

Covers SceneEngine._serial_moves (the decision) and SceneEngine._move_lights (carrying every
per-address thing with the light, in two phases so a swap cannot hand one light's state to the
other). settings.json is redirected to a temp file: _move_lights writes it.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_address_swap.py
"""
import inspect
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import stage_lighting as sl                                        # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %s  %-66s %s" % ("ok  " if ok else "FAIL", name, detail))


A, B, C = "SER-A", "SER-B", "SER-C"
IP1, IP2, IP3 = "192.168.8.101", "192.168.8.102", "192.168.8.103"


def decisions():
    mv = sl.SceneEngine._serial_moves
    print("which slots move")
    check("everyone where they belong: nothing moves",
          mv([IP1, IP2], {0: A, 1: B}, {IP1: A, IP2: B}) == {})
    check("a reply with no serial is trusted, not moved",
          mv([IP1], {0: A}, {IP1: ""}) == {})
    check("a slot that is silent and not heard elsewhere is left for the reconnect scan",
          mv([IP1], {0: A}, {}) == {})
    got = mv([IP1, IP2], {0: A, 1: B}, {IP1: B, IP2: A})
    check("a clean swap: both slots follow their serial", got == {0: IP2, 1: IP1}, "%r" % got)
    got = mv([IP1, IP2], {0: A, 1: B}, {IP2: A})
    check("A takes B's address, B not heard: A follows, B's slot is vacated",
          got == {0: IP2, 1: None}, "%r" % got)
    got = mv([IP1, IP2, None], {0: A, 1: B, 2: C}, {IP1: A, IP2: B, IP3: C})
    check("a vacated slot whose light answers at a free address takes it",
          got == {2: IP3}, "%r" % got)
    got = mv([IP1, IP2], {0: A}, {IP1: B, IP2: A})
    check("never move onto an address held by a slot with no saved serial",
          got == {0: None}, "%r" % got)


class _Strips:
    def __init__(self):
        self.rearmed = []

    def rearm(self, ip):
        self.rearmed.append(ip)


def _engine(light_map, strip_ips=()):
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng.light_map = list(light_map)
    drv = sl.GoveeDriver.__new__(sl.GoveeDriver)
    drv._lock = threading.Lock()
    drv._ips = list(light_map)
    drv._last, drv._last_t, drv._last_true, drv._resting = {}, {}, {}, {}
    drv.strip_ips = frozenset(strip_ips)
    drv.unheard_gate, drv.heard_ips = True, frozenset()
    eng.real = drv
    eng._strip_bus = None
    eng._strip_lock = threading.Lock()
    eng._strip_buf, eng._strip_n, eng._strip_rest_buf = {}, {}, {}
    eng._miss_counts, eng._strip_probe_ok_t, eng._light_heard_t = {}, {}, {}
    eng.strips = _Strips()
    eng.worker_rearmed = []
    eng._strip_worker_rearm = eng.worker_rearmed.append
    eng._resolve_seg_counts = lambda: None
    eng._resolve_seg_counts_live = lambda: None
    return eng


def carrying():
    print("what travels with the light")
    tmp = tempfile.mkdtemp()
    real_path = sl.SETTINGS_PATH
    sl.SETTINGS_PATH = Path(tmp) / "settings.json"
    sl.SETTINGS_PATH.write_text(json.dumps({
        "light_map": [IP1, IP2],
        "seg_disabled": {IP1: [3], IP2: [7]},
    }))
    real_diag = sl._diag_record
    sl._diag_record = lambda *a, **k: None
    try:
        # Slot 0 is a strip (A), slot 1 a bulb (B). They trade addresses.
        eng = _engine([IP1, IP2], strip_ips=[IP1])
        eng._strip_buf[IP1], eng._strip_n[IP1] = ["red"] * 12, 12
        eng.real._last_true[IP1] = ("strip-colour",)
        eng.real._last_true[IP2] = ("bulb-colour",)
        eng._miss_counts[IP2] = 5
        eng._move_lights({0: IP2, 1: IP1})
        check("the map follows the swap", eng.light_map == [IP2, IP1], "%r" % eng.light_map)
        check("...and so does the driver", eng.real._ips == [IP2, IP1], "%r" % eng.real._ips)
        check("the strip flag moved with the strip, not left on its old address",
              eng.real.strip_ips == frozenset([IP2]), "%r" % (eng.real.strip_ips,))
        check("each light keeps its OWN colour state (no cross-over in a swap)",
              eng.real._last_true.get(IP2) == ("strip-colour",)
              and eng.real._last_true.get(IP1) == ("bulb-colour",),
              "%r" % eng.real._last_true)
        check("the strip's buffers and segment count travel with it",
              eng._strip_n.get(IP2) == 12 and IP1 not in eng._strip_n)
        check("stale miss counters do not follow an address to a new tenant",
              IP2 not in eng._miss_counts and IP1 not in eng._miss_counts)
        check("the moved strip is re-armed once, in main and in the workers",
              eng.strips.rearmed == [IP2] and eng.worker_rearmed == [IP2],
              "%r / %r" % (eng.strips.rearmed, eng.worker_rearmed))
        check("the unheard-gate does not silence a light at its new address",
              {IP1, IP2} <= eng.real.heard_ips)
        saved = json.loads(sl.SETTINGS_PATH.read_text())
        check("settings.json has the new map", saved["light_map"] == [IP2, IP1])
        check("'don't use this light' segments follow their strip, keyed by the new address",
              saved["seg_disabled"] == {IP2: [3], IP1: [7]}, "%r" % saved["seg_disabled"])

        eng = _engine([IP1, IP2])
        eng._move_lights({1: None})
        check("a vacated slot holds no address, so two slots never share one",
              eng.light_map == [IP1, None] and eng.real._ips == [IP1, None])
    finally:
        sl.SETTINGS_PATH = real_path
        sl._diag_record = real_diag

    src = inspect.getsource(sl.SceneEngine.start_health_monitor)
    check("the health pass checks every answering slot's serial",
          "self._serial_moves(" in src and "self._move_lights(moves" in src)
    check("...and the reconnect scan moves lights through the same helper",
          'self._move_lights({pos: new_ip}, why="auto")' in src)


def relayout():
    print("a slot table rebuilt from another thread")
    real_load = sl.load_settings
    sl.load_settings = lambda: {}
    try:
        for new_counts, want_restart in (({0: 1, 1: 12}, False), ({0: 1}, True)):
            eng = sl.SceneEngine.__new__(sl.SceneEngine)
            eng._scene_lock = threading.Lock()
            eng._seg_counts, eng.current, eng._gen = {0: 1, 1: 12}, "disco", 0
            log = []
            eng._compute_seg_counts = lambda s, c=new_counts: (c, set(), set(), {}, {})
            eng._resolve_seg_counts = lambda: log.append("resolve")
            eng._kill = lambda: log.append("kill")
            eng._set_scene_locked = lambda name, **k: log.append("start " + name)
            eng._resolve_seg_counts_live()
            want = ["kill", "resolve", "start disco"] if want_restart else ["resolve"]
            check("shape %s: %s" % ("changes" if want_restart else "unchanged",
                                    "scene stopped, rebuilt, restarted" if want_restart
                                    else "rebuilt in place, no visible restart"),
                  log == want, "%r" % log)
    finally:
        sl.load_settings = real_load
    src = inspect.getsource(sl.SceneEngine._move_lights)
    check("a light moving address rebuilds through the safe path",
          "self._resolve_seg_counts_live()" in src)


def main():
    decisions()
    carrying()
    relayout()
    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
