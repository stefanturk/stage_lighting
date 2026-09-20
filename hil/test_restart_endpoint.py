#!/usr/bin/env python3
"""The Health panel's Restart button: POST /restart.

Added 2026-09-19. Before it, restarting the rig needed a laptop -- SSH, or a /deploy push that
also rewrites code. From the iPad there was nothing. This is the only path that exists now, and
its whole failure mode is silence: a button that does nothing, mid-show, with a stage that stays
up and a person who assumes the rig is wedged.

Drives the REAL handler over a real socket, per [[drive-the-real-server-not-just-the-methods]].
The one thing stubbed is _restart_for_supervisor itself, for the obvious reason that the shipping
version calls os._exit(0) and would take this test process with it. Everything on the routing,
auth and response path is the shipping code.

What is pinned, and why each one is a real risk:
  - the route exists at all (the handler is a long if/elif chain; a misplaced branch is silent)
  - it does NOT require X-Auth-Token. This is deliberate and easy to "fix" by mistake: the iPad
    UI holds no token and never will, so gating it would turn the button into a 403 nobody sees.
  - it answers BEFORE restarting. The process is about to vanish; replying afterwards means
    replying never, and the button would read as a rig that failed to hear you.
  - it fires exactly once per press.
  - /deploy still goes through the same helper, so the two cannot drift into two different
    shutdown sequences -- the deploy one is the sequence that was debugged into working.

    python3 hil/test_restart_endpoint.py
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def _engine():
    return sl.SceneEngine.__new__(sl.SceneEngine)


def _serve(eng):
    handler = sl.make_handler(eng, None, None)
    srv = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def _post(base, path, headers=None):
    """(status, body). An HTTP error is a RESULT here, not an exception: "the route is missing"
    and "the route is gated" are two of the things this file exists to catch, and a traceback
    reports them as a crashed test rather than as the named check that caught them."""
    req = urllib.request.Request(base + path, data=b"", method="POST",
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except ValueError:
            return e.code, {}


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    calls = []
    real = sl._restart_for_supervisor
    sl._restart_for_supervisor = lambda reason, **kw: calls.append((reason, kw))
    try:
        print("POST /restart")
        srv, base = _serve(_engine())
        try:
            status, body = _post(base, "/restart")
            check("the endpoint exists and answers 200", status == 200, "status %s" % (status,))
            check("...with an ok body, so the button can tell it landed",
                  body.get("ok") is True, "%r" % (body,))
            check("...firing the supervisor restart exactly once", len(calls) == 1,
                  "%r" % (calls,))
            check("...tagged so crash.log says who asked for it",
                  bool(calls) and "manual" in calls[0][0],
                  "%r" % (calls[0][0] if calls else None,))
        finally:
            srv.shutdown()

        print("it must NOT be gated behind the deploy token")
        # The UI is a plain browser page served to an iPad on the venue wifi. It has no token and
        # deliberately never receives one, so a token check here is a button that always fails.
        del calls[:]
        srv, base = _serve(_engine())
        try:
            status, body = _post(base, "/restart")
            check("no X-Auth-Token header, still accepted", status == 200 and body.get("ok") is True,
                  "status %s body %r" % (status, body))
            check("...and it really did restart, not just answer politely", len(calls) == 1,
                  "%r" % (calls,))
        finally:
            srv.shutdown()

        print("a code deploy uses the SAME shutdown sequence")
        # Source check, not a live deploy: the sequence in _restart_for_supervisor (kill the audio
        # child and the strip workers, wait for the kernel to reclaim, log MemAvailable, exit for
        # the supervisor) was arrived at by debugging deploys that left NOTHING running. Two
        # copies of it would mean the Restart button quietly running the version that predates
        # that fix.
        import inspect
        src = inspect.getsource(sl.make_handler)
        # Ordering, checked at the source rather than over the wire: with the real helper the
        # process is gone ~1.5s later, so a handler that restarts first answers never -- but the
        # stub above cannot show that, since a stubbed restart returns and the reply goes out
        # either way. The text order is the only honest evidence available here.
        branch = src[src.index('self.path == "/restart"'):]
        branch = branch[:branch.index("elif self.path", 1)]
        check("the reply is written before the restart is fired",
              branch.index("self._json(") < branch.index("_restart_for_supervisor("),
              "reply at %d, restart at %d" % (branch.index("self._json("),
                                              branch.index("_restart_for_supervisor(")))
        check("/deploy calls the same helper, not its own copy",
              src.count("_restart_for_supervisor(") == 2 and "def _restart()" not in src,
              "%d call sites in make_handler" % src.count("_restart_for_supervisor("))
        helper = inspect.getsource(real)
        for what, needle in (("kills its own children first", "_terminate_own_children"),
                             ("logs the memory it exits on", "_crash_log"),
                             ("exits for the supervisor rather than execv'ing", "os._exit(0)")):
            check("...and that helper still %s" % what, needle in helper)
    finally:
        sl._restart_for_supervisor = real

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
