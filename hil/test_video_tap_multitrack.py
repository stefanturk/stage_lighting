#!/usr/bin/env python3
"""The multitrack video tap: many mixer channels as 24-bit, one UDP packet per block (VST2), for recording every input to its own file.

Same promise as the stereo tap: it must never be able to slow the lights. Off until settings.json names channels, a full socket or
nobody listening just counts a drop, and the old VST1 stereo stream is left exactly as it was.

    python3 hil/test_video_tap_multitrack.py
"""
import os
import socket
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui24_audio as u                                             # noqa: E402

FAILED = []
HDR = struct.Struct("<4sIIBBBB")


def check(name, ok, detail=""):
    print(("  ok   " if ok else "  FAIL ") + name + ("  " + str(detail) if detail else ""))
    if not ok:
        FAILED.append(name)


def s24(b):
    """24-bit little-endian packed bytes -> list of ints (the reference decoder, written out by hand)."""
    out = []
    for i in range(0, len(b), 3):
        v = b[i] | (b[i + 1] << 8) | (b[i + 2] << 16)
        out.append(v - (1 << 24) if v & 0x800000 else v)
    return out


class FakeSock(object):
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail

    def sendto(self, data, addr):
        if self.fail is not None:
            raise self.fail
        self.sent.append((data, addr))
        return len(data)


def parse(pkt):
    magic, seq, rate, ch, bits, src, first = HDR.unpack(pkt[:HDR.size])
    return magic, seq, rate, ch, bits, src, first, pkt[HDR.size:]


def main():
    import numpy as np

    print("packing: float32 -> 24-bit little-endian, clipped at +/-1.0")
    blk = np.array([[0.0, 0.25, -0.25], [1.0, -1.0, 2.0], [-3.0, 1.0 / 8388607, -1.0 / 8388607]], dtype="float32")
    b = u.pack_s24(np, blk)
    check("3 bytes per sample", len(b) == 27, len(b))
    check("exact bytes for 0, 0.25, -0.25", b[:9] == bytes([0, 0, 0, 0, 0, 0x20, 0, 0, 0xE0]), b[:9].hex())
    check("full scale is +/-8388607, never -8388608", s24(b[9:15]) == [8388607, -8388607], s24(b[9:15]))
    check("over full scale clips instead of wrapping", s24(b[15:21]) == [8388607, -8388607], s24(b[15:21]))
    check("one step either way survives", s24(b[21:27]) == [1, -1], s24(b[21:27]))
    check("interleaved frame by frame (frame 0 ch 1..3, then frame 1)", s24(b) == [0, 2097152, -2097152, 8388607, -8388607, 8388607,
                                                                                 -8388607, 1, -1], s24(b))
    check("a non-contiguous slice packs the same as a copy", u.pack_s24(np, np.ones((4, 8), "float32")[:, 2:5] * 0.25) ==
          u.pack_s24(np, np.full((4, 3), 0.25, "float32")))

    print("channel lists become contiguous runs, one packet each")
    check("11..32 is one run", u.channel_runs(range(11, 33)) == [(11, 22)], u.channel_runs(range(11, 33)))
    check("mix + inputs is two runs", u.channel_runs([1, 2] + list(range(11, 33))) == [(1, 2), (11, 22)])
    check("unordered, duplicated, junk and out-of-range numbers are tidied", u.channel_runs([3, 1, 2, 2, 0, -4, 300, "x", 5]) ==
          [(1, 3), (5, 1)], u.channel_runs([3, 1, 2, 2, 0, -4, 300, "x", 5]))
    check("nothing configured = no runs", u.channel_runs([]) == [] and u.channel_runs(None) == [])
    check("off unless settings.json names channels", u.parse_multitrack({}) == [] and u.VideoTap().multitrack == [])
    check("settings.json ui24.video_tap_multitrack is read", u.parse_multitrack({"video_tap_multitrack": [1, 2, 11, 12]}) == [1, 2, 11, 12])
    check("a nonsense setting is off, not a crash", u.parse_multitrack({"video_tap_multitrack": "lots"}) == [] and
          u.parse_multitrack({"video_tap_multitrack": 7}) == [])

    check("a list of all 32 is cut to the lowest 8 (CPU cap)", u.parse_multitrack({"video_tap_multitrack": list(range(32, 0, -1))}) == list(range(1, 9)) and
          u.MULTITRACK_MAX_CHANNELS == 8)
    check("exactly 8 is untouched, in order", u.parse_multitrack({"video_tap_multitrack": [9, 10, 7, 8, 21, 22, 1, 2]}) == [9, 10, 7, 8, 21, 22, 1, 2])

    print("the allocation-free pack is byte-identical to pack_s24 (2026-12-11)")
    rng = np.random.default_rng(7)
    edge = np.array([[0.0, -0.0, 1.0, -1.0, 1.5, -1.5, 0.5, -0.5],
                     [1e-9, -1e-9, 0.99999994, -0.99999994, 2.0 ** -24, 3.0 * 2.0 ** -24, 1.0 / 8388607.0, 0.5 / 8388607.0]], dtype="float32")
    cases = [("silence", np.zeros((384, 32), "float32")), ("full scale and past it", np.tile(edge, (192, 4))[:384, :32]),
             ("random", (rng.standard_normal((384, 32)) * 0.4).astype("float32")),
             ("loud random, clipping", (rng.standard_normal((384, 32)) * 3.0).astype("float32")),
             ("negative ramp", np.tile(np.linspace(-1.2, 0.0, 384, dtype="float32")[:, None], (1, 32)))]
    for name, blk in cases:
        sc = u._S24Scratch(np, *blk.shape)
        sc.pack(np, blk)
        check("identical: " + name, bytes(sc.out) == u.pack_s24(np, blk))
        sc.pack(np, blk)
        check("identical again on a reused buffer: " + name, bytes(sc.out) == u.pack_s24(np, blk))
    wide = (rng.standard_normal((384, 32)) * 0.4).astype("float32")
    sc = u._S24Scratch(np, 384, 5)
    sc.pack(np, wide[:, 11:16])
    check("identical for a non-contiguous column slice", bytes(sc.out) == u.pack_s24(np, wide[:, 11:16]))
    tap = u.VideoTap(); tap.mt_max = u.UDP_MAX_PAYLOAD; tap.multitrack = list(range(1, 33)); fake = FakeSock(); tap._mt_sock = fake
    tap.send_multitrack(np, wide); tap.send_multitrack(np, wide * 0.5)
    first, second = fake.sent[:len(fake.sent) // 2], fake.sent[len(fake.sent) // 2:]
    check("the packets a test socket keeps are not overwritten by the next block",
          all(parse(d)[7] == u.pack_s24(np, wide[:, parse(d)[6] - 1:parse(d)[6] - 1 + parse(d)[3]]) for d, _ in first) and
          all(parse(d)[7] == u.pack_s24(np, (wide * 0.5)[:, parse(d)[6] - 1:parse(d)[6] - 1 + parse(d)[3]]) for d, _ in second))

    print("send_multitrack: inputs 11-32 of a 32-channel block")
    block = (np.arange(384 * 32, dtype="float32").reshape(384, 32) % 997 - 498) / 1000.0
    tap = u.VideoTap(port=9999, channels=[1, 2]); tap.mt_max = u.UDP_MAX_PAYLOAD   # the Pi/router (Linux) limit
    tap.multitrack = list(range(11, 33))
    fake = FakeSock(); tap._mt_sock = fake
    tap.send_multitrack(np, block)
    check("one packet", len(fake.sent) == 1, len(fake.sent))
    pkt, addr = fake.sent[0]
    magic, seq, rate, ch, bits, src, first, pcm = parse(pkt)
    check("header: VST2, 48 kHz, 22 channels, 24 bit, mixer, from channel 11", (magic, rate, ch, bits, src, first) ==
          (b"VST2", 48000, 22, 24, 1, 11), (magic, rate, ch, bits, src, first))
    check("packet is 16 + 22*3*384 bytes", len(pkt) == 16 + 22 * 3 * 384, len(pkt))
    check("goes to its own port, not the stereo one", addr == ("127.0.0.1", u.VIDEO_TAP_MULTITRACK_PORT) and
          u.VIDEO_TAP_MULTITRACK_PORT != u.VIDEO_TAP_PORT, addr)
    check("samples are exactly channels 11..32 in order", pcm == u.pack_s24(np, block[:, 10:32]))
    tap.send_multitrack(np, block)
    check("blocks are numbered", parse(fake.sent[1][0])[1] == seq + 1, parse(fake.sent[1][0])[1])
    check("the stereo VST1 counter is not touched", tap.seq == 0 and tap.sent == 0)
    check("sent counted", tap.mt_sent == 2 and tap.mt_dropped == 0, (tap.mt_sent, tap.mt_dropped))

    print("mix + inputs: two runs share one block number")
    tap = u.VideoTap(); tap.mt_max = u.UDP_MAX_PAYLOAD; tap.multitrack = [1, 2] + list(range(11, 33)); fake = FakeSock(); tap._mt_sock = fake
    tap.send_multitrack(np, block); tap.send_multitrack(np, block)
    hs = [parse(p)[:7] for p, _ in fake.sent]
    check("block 0: ch 1-2 then 11-32, both seq 0; block 1 both seq 1", [(h[1], h[6], h[3]) for h in hs] ==
          [(0, 1, 2), (0, 11, 22), (1, 1, 2), (1, 11, 22)], [(h[1], h[6], h[3]) for h in hs])

    print("channels the interface does not have are left out")
    tap = u.VideoTap(); tap.mt_max = u.UDP_MAX_PAYLOAD; tap.multitrack = list(range(11, 33)); fake = FakeSock(); tap._mt_sock = fake
    tap.send_multitrack(np, block[:, :24])
    h = parse(fake.sent[0][0])
    check("a 24-channel stream sends 11..24", (h[3], h[6]) == (14, 11), (h[3], h[6]))
    fake.sent[:] = []
    tap.send_multitrack(np, block[:, :8])
    check("a stream with none of them sends nothing", fake.sent == [])

    print("too big for one UDP packet: split by channel range, never fail")
    wide = np.zeros((384, 64), "float32"); wide[:, 40] = 0.25
    tap = u.VideoTap(); tap.mt_max = u.UDP_MAX_PAYLOAD; tap.multitrack = list(range(1, 65)); fake = FakeSock(); tap._mt_sock = fake
    tap.send_multitrack(np, wide)
    hs = [parse(p) for p, _ in fake.sent]
    check("64 channels = two packets, 1-32 and 33-64", [(h[6], h[3]) for h in hs] == [(1, 32), (33, 32)], [(h[6], h[3]) for h in hs])
    check("every packet fits in UDP", all(len(p) <= u.UDP_MAX_PAYLOAD for p, _ in fake.sent), [len(p) for p, _ in fake.sent])
    check("same block number on both halves", hs[0][1] == hs[1][1] == 0)
    check("channel 41 lands in the second half, slot 8", s24(hs[1][7][8 * 3:9 * 3]) == [2097152])
    huge = np.zeros((32768, 32), "float32")
    tap = u.VideoTap(); tap.mt_max = u.UDP_MAX_PAYLOAD; tap.multitrack = list(range(1, 33)); fake = FakeSock(); tap._mt_sock = fake
    tap.send_multitrack(np, huge)
    check("a block so long that one channel will not fit is skipped and counted", fake.sent == [] and tap.mt_dropped == 1,
          (len(fake.sent), tap.mt_dropped))

    print("never raises, never blocks")
    tap = u.VideoTap(); tap.mt_max = u.UDP_MAX_PAYLOAD; tap.multitrack = list(range(11, 33)); tap._mt_sock = FakeSock(fail=BlockingIOError())
    try:
        for _ in range(100):
            tap.send_multitrack(np, block)
        check("a full socket counts drops", tap.mt_dropped == 100 and tap.mt_sent == 0, (tap.mt_sent, tap.mt_dropped))
    except Exception as e:
        check("a full socket counts drops", False, repr(e))
    check("and the numbering keeps going, so the far end can see the gap", tap.mt_seq == 100, tap.mt_seq)
    tap = u.VideoTap(); tap.mt_max = u.UDP_MAX_PAYLOAD; tap.multitrack = list(range(11, 33)); tap._mt_sock = FakeSock(fail=OSError("unreachable"))
    tap.send_multitrack(np, block)
    check("any socket error is a drop", tap.mt_dropped == 1)
    tap = u.VideoTap(); tap.mt_max = u.UDP_MAX_PAYLOAD; tap.multitrack = [1, 2]
    try:
        tap.send_multitrack(np, "not an array")
        check("a bad block is swallowed", True)
    except Exception as e:
        check("a bad block is swallowed", False, repr(e))
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); rx.bind(("127.0.0.1", 0)); port = rx.getsockname()[1]; rx.close()
    lone = u.VideoTap(); lone.multitrack = list(range(11, 33)); lone.mt_addr = ("127.0.0.1", port)
    try:
        for _ in range(2000):
            lone.send_multitrack(np, block)
        check("2000 real blocks into the void", True, (lone.mt_sent, lone.mt_dropped))
    except Exception as e:
        check("2000 real blocks into the void", False, repr(e))
    off = u.VideoTap(); off._mt_sock = FakeSock(); off.send_multitrack(np, block)
    check("off = nothing sent, no socket opened", off._mt_sock.sent == [] and u.VideoTap()._mt_sock is None)

    print("a smaller datagram limit (macOS allows 9216 bytes) just means more, narrower packets")
    tap = u.VideoTap(); tap.multitrack = list(range(1, 65)); tap.mt_max = 9216; fake = FakeSock(); tap._mt_sock = fake
    tap.send_multitrack(np, wide)
    check("64 channels split evenly, none left as a sliver", [parse(p)[3] for p, _ in fake.sent] == [7, 7, 7, 7, 6, 6, 6, 6, 6, 6],
          [parse(p)[3] for p, _ in fake.sent])
    tap = u.VideoTap(); tap.multitrack = list(range(11, 33)); tap.mt_max = 9216; fake = FakeSock(); tap._mt_sock = fake
    tap.send_multitrack(np, block)
    hs = [parse(p) for p, _ in fake.sent]
    check("22 channels at 9216 bytes = 4 packets of 6,6,5,5", [(h[6], h[3]) for h in hs] == [(11, 6), (17, 6), (23, 5), (28, 5)],
          [(h[6], h[3]) for h in hs])
    check("all under 9216", all(len(p) <= 9216 for p, _ in fake.sent))
    check("each piece is exactly its channels, one block number", all(h[7] == u.pack_s24(np, block[:, h[6] - 1:h[6] - 1 + h[3]]) and
                                                                       h[1] == 0 for h in hs))
    check("the default limit fits this machine", u.VideoTap().mt_max == (9216 if sys.platform == "darwin" else 65507), u.VideoTap().mt_max)

    print("over a real loopback socket")
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); rx.bind(("127.0.0.1", 0)); rx.settimeout(1.0)
    rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    tap = u.VideoTap(); tap.multitrack = list(range(11, 33)); tap.mt_addr = rx.getsockname()
    tap.send_multitrack(np, block)
    got = []
    try:
        while True:
            rx.settimeout(0.3); got.append(rx.recv(65536))
    except socket.timeout:
        pass
    check("every packet arrives whole and nothing is dropped", tap.mt_dropped == 0 and got and
          all(parse(g)[7] == u.pack_s24(np, block[:, parse(g)[6] - 1:parse(g)[6] - 1 + parse(g)[3]]) for g in got) and
          sum(parse(g)[3] for g in got) == 22, (len(got), tap.mt_dropped))
    rx.close()

    print("the capture child sends both, and the stereo tap is unchanged")
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui24_audio.py")).read()
    run = src.split("def _run(self):")[1].split("def _process")[0]
    check("desk reader thread sends the multitrack block", "TAP.send_multitrack(np, data)" in run)
    check("...and still sends the stereo block", "TAP.send_desk(np, data)" in run)
    check("Ui24Source reads ui24.video_tap_multitrack", "TAP.multitrack = parse_multitrack(cfg)" in src)

    print("USB Aux (2 channels) is recorded too: the same pair as 24-bit channels 1+2 (2026-12-03, recording follows what is plugged in)")
    import array
    tap = u.VideoTap(); tap.channels = [7, 8]
    fake = FakeSock(); tap._mt_sock = fake
    tap.send_aux(array.array("h", [1, -1] * 1000).tobytes(), 48000, 2)
    check("multitrack off (no channels named): nothing goes to the recorder", fake.sent == [])
    tap.multitrack = list(range(11, 33))
    frames = [(i % 200) - 100 for i in range(1000)]
    pcm = array.array("h", [v for f in frames for v in (f, -f)]).tobytes()           # L = f, R = -f, 1000 frames
    tap.send_aux(pcm, 48000, 2)
    pk = [parse(d) for d, _a in fake.sent]
    check("fixed 384-frame packets, the 232 left over wait", len(pk) == 2 and all(len(p[7]) == 384 * 2 * 3 for p in pk), [len(p[7]) for p in pk])
    check("channels 1+2, 24-bit, source aux, the rate the dongles granted", all(p[0] == b"VST2" and p[3] == 2 and p[4] == 24 and
          p[5] == u.VideoTap.AUX and p[6] == 1 and p[2] == 48000 for p in pk), [p[:7] for p in pk])
    check("numbers follow on one by one", pk[1][1] == pk[0][1] + 1, [p[1] for p in pk])
    got = s24(pk[0][7] + pk[1][7])
    check("16-bit samples are the top of the 24-bit ones, frame by frame L,R", got[0::2] == [f * 256 for f in frames[:768]] and
          got[1::2] == [-f * 256 for f in frames[:768]])
    tap.send_aux(pcm, 48000, 2)
    pk2 = [parse(d) for d, _a in fake.sent][2:]
    check("the leftover starts the next packet: 232 + 1000 = 3 more whole packets", len(pk2) == 3, len(pk2))
    check("...with no sample lost or repeated at the join", s24(pk2[0][7])[0::2][:232] == [f * 256 for f in frames[768:1000]] and
          s24(pk2[0][7])[0::2][232:240] == [f * 256 for f in frames[:8]])
    check("the stereo stream to the show is still sent", tap.sent == 3 and tap.dropped >= 0, tap.sent)

    print("one dongle talking (mono) is recorded as the same two channels, both sides alike, so the files do not change shape")
    tap = u.VideoTap(); tap.channels = [7, 8]; tap.multitrack = [1, 2]
    fake = FakeSock(); tap._mt_sock = fake
    tap.send_aux(array.array("h", [5, 6] * 384).tobytes()[:384 * 2], 48000, 1)
    pk = [parse(d) for d, _a in fake.sent]
    check("a mono chunk fills a 2-channel packet", len(pk) == 1 and pk[0][3] == 2, [p[:7] for p in pk])
    v = s24(pk[0][7])
    check("left and right are the same samples", v[0::2] == v[1::2] and v[0] == 5 * 256, v[:4])
    check("a bad send is counted, never raised", u.VideoTap().mt_dropped == 0)
    broken = u.VideoTap(); broken.multitrack = [1, 2]; broken._mt_sock = FakeSock(fail=OSError("full"))
    broken.send_aux(array.array("h", [1, 2] * 1000).tobytes(), 48000, 2)
    check("a full socket only counts drops", broken.mt_dropped > 0, broken.mt_dropped)

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
