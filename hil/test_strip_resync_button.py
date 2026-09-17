#!/usr/bin/env python3
"""The manual recovery for a strip frozen out of streaming mode: POST /strips/resync.

A Govee strip can silently exit razer/streaming mode while staying perfectly reachable, and then
sits frozen on one colour until something forces a fresh activation (~1-2x/week). Nothing can
detect that state — discovery proves reachability only, devStatus times out for healthy devices
too, and razer frames are unacknowledged. From 2026-08-29 to 2026-09-16 the rig bounded it with an
unconditional razer-ON at every bridge strip every 10s. That blinked the rope it was aimed at,
once per resend, forever (a redundant razer-ON visibly re-inits the H61D3), so it was removed and
replaced by this button.

Which makes this endpoint the ONLY remaining recovery path. If it silently stops working, the
symptom is "the strip froze and the button did nothing", a week later, with no telemetry — so it
is pinned here end to end.

Drives the REAL handler over a real socket (per [[drive-the-real-server-not-just-the-methods]]):
two of the three Remap bugs were entry-condition bugs invisible to tests that called the method
directly. Nothing on the path under test is stubbed — resync_strips, _strips_razer_exit and
_armed_strip_ips are all the shipping code. The only fake is the worker pipe, which is a
subprocess in production.

    python3 hil/test_strip_resync_button.py
"""
import json
import os
import sys
import threading
import urllib.request
from http.server import HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

LOCAL = "192.168.8.102"
BRIDGE = "192.168.68.60"


class _Bus(object):
    """Just the field the engine reads: which strip is attached to which worker slot."""

    def __init__(self, ips):
        self.slot_of = {ip: i for i, ip in enumerate(ips)}


def _engine(bus):
    eng = sl.SceneEngine.__new__(sl.SceneEngine)
    eng.strips = sl.StripDriver()
    eng._strip_bus = bus
    eng.sent = []          # what the workers were told
    eng.razer = []         # (ip, pt) actually put on the engine's own socket
    eng.strips._send_razer = lambda ip, pt: eng.razer.append((ip, pt))
    eng._worker_send_all = lambda msg: (eng.sent.append(msg) or True)
    return eng


def _serve(eng):
    handler = sl.make_handler(eng, None, None)
    srv = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def _post(base, path):
    req = urllib.request.Request(base + path, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    print("the button, with workers owning the wire")
    eng = _engine(_Bus([LOCAL, BRIDGE]))
    srv, base = _serve(eng)
    try:
        body = _post(base, "/strips/resync")
        check("the endpoint exists and answers", body.get("ok") is True, "%r" % (body,))
        check("...and reports how many strips it re-synced", body.get("n") == 2,
              "%r" % (body.get("n"),))

        # razer-OFF must reach the strip, and the owning worker must be told to re-arm, or the
        # worker goes on streaming frames at a strip that stopped listening and it sits BLACK
        # with nothing logged -- the 2026-09-08 outage. Both halves, for both strips.
        off = [ip for ip, pt in eng.razer if pt == sl.StripDriver.RAZER_OFF_PT]
        check("every armed strip is taken OUT of streaming mode",
              sorted(off) == sorted([LOCAL, BRIDGE]), "%r" % (sorted(off),))
        rearmed = [ip for m in eng.sent for ip in m.get("rearm", ())]
        check("...and every one is re-armed through the worker that owns it",
              sorted(rearmed) == sorted([LOCAL, BRIDGE]), "%r" % (sorted(rearmed),))

        # THE failure this replaces. A bare razer-ON is what blinked the rope; the recovery is
        # OFF-then-rearm, so the worker's next frame redoes the full activation and repaints.
        # Sending ON from here would reach the strip but leave the worker's dedupe untouched,
        # so nothing would repaint after the firmware re-inits -- the reverted ff18fd4 bug.
        on = [ip for ip, pt in eng.razer if pt == sl.StripDriver.RAZER_ON_PT]
        check("the engine never sends a bare razer-ON itself", on == [],
              "%r -- that is the blink, and it does not repaint" % (on,))

        # Not local-vs-bridge: the user's standing rule is that every strip is driven
        # identically, and per-SKU special-casing was explicitly rejected.
        check("bridged and local strips are treated the same",
              sorted(off) == sorted([LOCAL, BRIDGE]) and sorted(rearmed) == sorted([LOCAL, BRIDGE]),
              "no bridge-only or SKU-only path")
    finally:
        srv.shutdown()

    print("with nothing armed")
    eng2 = _engine(_Bus([]))
    srv2, base2 = _serve(eng2)
    try:
        body = _post(base2, "/strips/resync")
        check("it is a no-op, not an error", body.get("ok") is True and body.get("n") == 0,
              "%r" % (body,))
        check("...and puts nothing on the wire", eng2.razer == [] and eng2.sent == [],
              "%r %r" % (eng2.razer, eng2.sent))
    finally:
        srv2.shutdown()

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
