#!/usr/bin/env python3
"""Receive the router's syslog on UDP 5514 and print each line, so systemd's journal keeps it.

The router (GL.iNet / OpenWrt) keeps its log in RAM, so a power-off loses exactly the night we
want to read the next morning. It forwards every line here (see router-config/dhcp-and-hosts.md),
and the Pi's persistent journal gives it timestamps, rotation and a size cap for free:

    journalctl -u router-syslog --since "yesterday 18:00"

Stdlib only; no rsyslog or logrotate on the Pi.

It also passes the two lines that mean "a device just joined the rig's wifi" (hostapd's
AP-STA-CONNECTED and dnsmasq's DHCPACK) to the lighting app on 127.0.0.1:5515, so a light that
comes back is picked up within seconds instead of at the next 30s health pass. Fire-and-forget:
if the app is down the datagram is simply dropped, and the journal line is written either way."""
import socket
import sys

PORT = 5514
RIG_EVENTS = ("127.0.0.1", 5515)   # SceneEngine._net_event_loop
EVENT_MARKS = ("AP-STA-CONNECTED", "DHCPACK(")

def main():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", PORT))
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    out.setblocking(False)
    while True:
        data, (ip, _) = s.recvfrom(8192)
        line = data.decode("utf-8", "replace").rstrip("\r\n\x00")
        # "<30>Sep 26 21:14:03 dnsmasq-dhcp[1234]: ..." -- drop the <PRI> tag; the journal
        # stamps its own time, and the router's stamp stays in the text for comparison.
        if line.startswith("<") and ">" in line[:5]:
            line = line.split(">", 1)[1]
        sys.stdout.write("%s %s\n" % (ip, line))
        sys.stdout.flush()
        if any(m in line for m in EVENT_MARKS):
            try:
                out.sendto(line.encode("utf-8", "replace"), RIG_EVENTS)
            except OSError:
                pass

if __name__ == "__main__":
    main()
