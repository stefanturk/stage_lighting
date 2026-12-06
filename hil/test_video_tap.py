#!/usr/bin/env python3
"""The video tap: mixer channels 1+2 (or the aux dongle) handed to video_streamer over local UDP for the show's sound.

It must never be able to slow the lights: nobody listening, a full socket or a bad config all just drop the audio.

    python3 hil/test_video_tap.py
"""
import os
import socket
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u                                             # noqa: E402

FAILED = []


def check(name, ok, detail=""):
    print(("  ok   " if ok else "  FAIL ") + name + ("  " + str(detail) if detail else ""))
    if not ok:
        FAILED.append(name)


def recv(sock):
    data = sock.recv(65536)
    magic, seq, rate, ch, src = struct.unpack("<4sIIBB", data[:14])
    return magic, seq, rate, ch, src, data[14:]


def main():
    import numpy as np
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); rx.bind(("127.0.0.1", 0)); rx.settimeout(1.0)
    port = rx.getsockname()[1]

    print("desk channels 1 and 2 go out as 16-bit stereo, the rest are left out")
    tap = u.VideoTap(port=port, channels=[1, 2])
    block = np.zeros((384, 32), dtype="float32"); block[:, 0] = 0.5; block[:, 1] = -0.25; block[:, 5] = 0.9
    tap.send_desk(np, block)
    magic, seq, rate, ch, src, pcm = recv(rx)
    s = struct.unpack("<%dh" % (len(pcm) // 2), pcm)
    check("header says VST1, 48 kHz, 2 channels, from the desk", (magic, rate, ch, src) == (b"VST1", 48000, 2, 1), (magic, rate, ch, src))
    check("left is channel 1, right is channel 2", abs(s[0] - 16383) <= 1 and abs(s[1] + 8191) <= 1 and len(s) == 768, s[:4])
    tap.send_desk(np, block)
    check("packets are numbered", recv(rx)[1] == seq + 1)

    print("other channels can be picked, and one channel is sent to both sides")
    tap2 = u.VideoTap(port=port, channels=[6])
    tap2.send_desk(np, block)
    s = struct.unpack("<768h", recv(rx)[5])
    check("channel 6 on both sides", abs(s[0] - 29490) <= 1 and s[0] == s[1], s[:2])

    print("the aux dongle (mono, its own rate) goes out as it is")
    tap.send_mono(struct.pack("<4h", 100, -100, 200, -200), 44100)
    magic, seq, rate, ch, src, pcm = recv(rx)
    check("mono, 44.1 kHz, from the aux", (rate, ch, src, len(pcm)) == (44100, 1, 2, 8), (rate, ch, src, len(pcm)))

    print("nothing listening never raises and never blocks")
    rx.close()
    lone = u.VideoTap(port=port, channels=[1, 2])
    try:
        for _ in range(2000):
            lone.send_desk(np, block)
        check("2000 blocks into the void", True)
    except Exception as e:
        check("2000 blocks into the void", False, repr(e))
    off = u.VideoTap(port=port, channels=[])
    off.send_desk(np, block)
    check("no channels configured = off, quietly", off.sent == 0)

    print("the capture child really sends: the mixer reader and the aux loop both call the tap")
    from _src import stage_source
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui24_audio.py")).read()
    check("desk reader thread sends each block", "TAP.send_desk(np, data)" in src.split("def _run(self):")[1].split("def _process")[0])
    check("aux capture loops send what they read (USB Aux stereo, 2026-12-02)", stage_source().count("AUX_STEREO.push(aux_side, raw, capture_rate)") == 2)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
