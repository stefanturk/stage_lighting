#!/usr/bin/env python3
"""Receive the router's syslog on UDP 5514 and print each line, so systemd's journal keeps it.

The router (GL.iNet / OpenWrt) keeps its log in RAM, so a power-off loses exactly the night we
want to read the next morning. It forwards every line here (see router-config/dhcp-and-hosts.md),
and the Pi's persistent journal gives it timestamps, rotation and a size cap for free:

    journalctl -u router-syslog --since "yesterday 18:00"

Stdlib only; no rsyslog or logrotate on the Pi."""
import socket
import sys

PORT = 5514

def main():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", PORT))
    while True:
        data, (ip, _) = s.recvfrom(8192)
        line = data.decode("utf-8", "replace").rstrip("\r\n\x00")
        # "<30>Sep 26 21:14:03 dnsmasq-dhcp[1234]: ..." -- drop the <PRI> tag; the journal
        # stamps its own time, and the router's stamp stays in the text for comparison.
        if line.startswith("<") and ">" in line[:5]:
            line = line.split(">", 1)[1]
        sys.stdout.write("%s %s\n" % (ip, line))
        sys.stdout.flush()

if __name__ == "__main__":
    main()
