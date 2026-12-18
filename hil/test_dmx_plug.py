#!/usr/bin/env python3
"""The wireless DMX plug backends ("artnet" and "plug"), tested without any real plug or light.

  1. An Art-Net packet is byte-exact: header, opcode, version, sequence, universe, even length, channels.
  2. A DMX USB Pro frame is byte-exact: 7E 06 len(LSB first) 00 <channels> E7.
  3. "artnet": a real DmxOutput sends 40 Hz packets of the full 512 channels to a local UDP listener, one
     per plug, and the channels carry the par colour that was set.
  4. "artnet" with no plug IPs reports the output as down instead of pretending.
  5. "plug": frames come out of a (pseudo-terminal) serial port, nothing before the boot wait is over.
  6. "auto" never picks either of them, and the simulator's head gate treats them as real outputs.

    python3 hil/test_dmx_plug.py
"""
import os
import pty
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


D = sl.DmxOutput

# 1. Art-Net bytes
pkt = D.artnet_packet(7, 0, bytes([1, 2, 3, 4]))
check("Art-Net packet is exact", pkt == b"Art-Net\x00\x00\x50\x00\x0e\x07\x00\x00\x00\x00\x04\x01\x02\x03\x04", pkt.hex())
check("Art-Net odd length is padded even", D.artnet_packet(1, 0, b"\x09")[-2:] == b"\x09\x00"
      and D.artnet_packet(1, 0, b"\x09")[16:18] == b"\x00\x02")
check("Art-Net universe is low byte first", D.artnet_packet(1, 0x0102, bytes(2))[14:16] == b"\x02\x01")
full = D.artnet_packet(1, 0, bytes(512))
check("Art-Net full frame is 530 bytes, length 0x0200", len(full) == 18 + 512 and full[16:18] == b"\x02\x00")

# 2. USB Pro bytes
f = D.plug_frame(bytes([5, 6]))
check("USB Pro frame is exact", f == b"\x7e\x06\x03\x00\x00\x05\x06\xe7", f.hex())
f = D.plug_frame(bytes(512))
check("USB Pro full frame length is 513 LSB first", f[:4] == b"\x7e\x06\x01\x02" and f[-1] == 0xE7 and len(f) == 518)


def listener():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(0.05)
    return s


def drain(s, secs):
    out, end = [], time.monotonic() + secs
    while time.monotonic() < end:
        try:
            out.append(s.recvfrom(2048)[0])
        except socket.timeout:
            pass
    return out


# 3. a live Art-Net output to two "plugs" on loopback (two listeners on two ports is not possible with one port
#    number, so the second plug is 127.0.0.2 on the same port)
la = listener()
lb = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    lb.bind(("127.0.0.2", la.getsockname()[1]))
    two = True
except OSError:
    two = False
lb.settimeout(0.05)
D.ARTNET_PORT = la.getsockname()[1]
out = D({"backend": "artnet", "count": 1, "plugs": ["127.0.0.1"] + (["127.0.0.2"] if two else [])})
out.set_rgb(out.par_start(0), 200, 100, 50)
got = drain(la, 1.0)
gotb = drain(lb, 0.2) if two else []
check("Art-Net: about 40 packets a second", 30 <= len(got) <= 48, "%d in 1 s" % len(got))
last = got[-1] if got else b""
check("Art-Net: header and universe 0", last[:12] == b"Art-Net\x00\x00\x50\x00\x0e" and last[14:16] == b"\x00\x00")
check("Art-Net: always the full 512 channels", len(last) == 18 + 512, str(len(last)))
st = out.par_start(0)
rgb = tuple(last[18 + st - 1 + k - 1] for k in (2, 3, 4)) if last else None
check("Art-Net: the par's colour is in the channels", rgb is not None and rgb[0] > rgb[1] > rgb[2] > 0, str(rgb))
seqs = [p[12] for p in got]
check("Art-Net: sequence runs 1..255 and never 0", seqs and 0 not in seqs and all(
    (b - a) % 255 == 1 for a, b in zip(seqs, seqs[1:])), str(seqs[:6]))
if two:
    check("Art-Net: the second plug gets frames too", len(gotb) > 5, str(len(gotb)))
check("Art-Net: status says ok", out.status() and out.status()["state"] == "ok" and out.status()["backend"] == "artnet",
      str(out.status()))
out.stop()

# 4. no plugs set
out = D({"backend": "artnet", "count": 1, "plugs": []})
out.set_rgb(out.par_start(0), 10, 10, 10)
time.sleep(0.6)
stt = out.status()
check("Art-Net with no IPs is reported down", stt and stt["state"] == "down" and "plug IPs" in (stt["err"] or ""), str(stt))
out.stop()

# 5. USB plug through a pseudo-terminal
master, slave = pty.openpty()
D.PLUG_BOOT_S = 0.5
out = D({"backend": "plug", "count": 1, "plug_port": os.ttyname(slave), "plug_baud": 115200})
t0 = time.monotonic()
out.set_rgb(out.par_start(0), 200, 100, 50)
os.set_blocking(master, False)
early = b""
while time.monotonic() - t0 < 0.35:
    try:
        early += os.read(master, 65536)
    except BlockingIOError:
        time.sleep(0.01)
check("plug: nothing is sent while the board boots", early == b"", "%d bytes" % len(early))
time.sleep(0.5)
buf = b""
end = time.monotonic() + 1.0
while time.monotonic() < end:
    try:
        buf += os.read(master, 65536)
    except BlockingIOError:
        time.sleep(0.01)
frames = [x for x in buf.split(b"\xe7") if x]
check("plug: frames arrive at about 40 Hz", 25 <= len(frames) <= 48, "%d in 1 s" % len(frames))
ok = all(x[:4] == b"\x7e\x06\x01\x02" for x in frames)
check("plug: every frame is label 6 with 513 data bytes", ok and len(frames) > 0)
st = out.par_start(0)
fr = frames[-1] if frames else b"\0" * 520
check("plug: the par's colour is in the frame", fr[4 + 1 + st - 1 + 1] > 0 and fr[4] == 0, "start code %d" % fr[4])
out.stop()
os.close(master)
os.close(slave)

# 6. auto never picks them; the simulator head gate counts them as real
check("auto never resolves to artnet or plug", D({"backend": "auto"}).backend in ("serial", "ola"))
src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "parts",
                        "20_engine_mapping_remap.py")).read()
check("the sim head gate lists artnet and plug", '("ola", "serial", "artnet", "plug")' in src)

print()
print("FAILED: %s" % FAILED if FAILED else "all good")
sys.exit(1 if FAILED else 0)
