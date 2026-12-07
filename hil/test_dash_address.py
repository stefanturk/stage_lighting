#!/usr/bin/env python3
"""The Admin "Play on this device" QR: which address the server offers (D1, 2026-12-06).

- Listening on this computer only (the Mac app by default): no address, so the QR is hidden.
- Listening on the LAN (the Pi, or the Mac with phone access on): the default-route IP as a plain
  IP and the server's own port, never a .lan / .local name; no address when none is found.
- The Mac launcher sets the flag from `lan_access`.

    python3 hil/test_dash_address.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._src import stage_source                                  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


real_lan = sl._lan_iface
try:
    sl.LISTEN_LOCAL_ONLY = False
    sl._lan_iface = lambda: ("192.168.8.161", "192.168.8.255", "192.168.8.")
    check("LAN listener: default-route IP and the server port",
          sl._dash_address(9000) == "http://192.168.8.161:9000/", sl._dash_address(9000))
    check("never a .lan or .local name", not re.search(r"\.(lan|local)", sl._dash_address(9100)))
    sl._lan_iface = lambda: None
    check("no LAN address found: no QR", sl._dash_address(9000) is None)
    sl._lan_iface = lambda: ("127.0.0.1", "127.255.255.255", "127.0.0.")
    check("a loopback address is never offered", sl._dash_address(9000) is None)
    sl._lan_iface = lambda: ("192.168.1.20", "192.168.1.255", "192.168.1.")
    sl.LISTEN_LOCAL_ONLY = True
    check("localhost-only listener: no QR even with a LAN address", sl._dash_address(9100) is None)
finally:
    sl._lan_iface = real_lan
    sl.LISTEN_LOCAL_ONLY = False

src = stage_source()
check("the server has a /dash_addr endpoint", '"/dash_addr"' in src)
ui = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")).read()
check("the page asks /dash_addr, not location.origin", "fetch('/dash_addr')" in ui and "location.origin + '/'" not in ui)
check("the QR link starts hidden", re.search(r'id="dash-qr"[^>]*display:none', ui) is not None)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mac"))
import types                                                       # noqa: E402
import tempfile                                                    # noqa: E402
import launcher                                                    # noqa: E402
class Base:
    def __init__(self, address, handler): pass
for lan in (False, True):
    fake = types.SimpleNamespace(ThreadingHTTPServerImpl=Base, webbrowser=object())
    launcher.apply_overrides(fake, tempfile.mkdtemp(), lan=lan)
    check("launcher lan=%s sets LISTEN_LOCAL_ONLY=%s" % (lan, not lan), fake.LISTEN_LOCAL_ONLY is (not lan))

print("\n%s" % ("ALL PASSED" if not FAILED else "FAILED: %d" % len(FAILED)))
sys.exit(1 if FAILED else 0)
