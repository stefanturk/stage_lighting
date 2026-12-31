#!/usr/bin/env python3
"""Answers for govee.cpp: Stage Lighting's REAL GoveeDriver on a fake clock, its packets caught before the network. Writes govee_vectors.txt.
text <packet>   the exact words of one colour;   run <heard> <quiet>;   t <ms> <r> <g> <b> <sent? r g b | ->
strip <pieces>;   s <ms> <seed> <crc32 of each packet sent, in order | ->      its colors come from the seed, see colors()
Also writes govee_skus.h, how many pieces each model has."""
import base64, hashlib, os, sys, math, zlib
import real_scene as R
sl = R.sl
def colors(seed, n):
    out = []
    for i in range(n): v = (seed * 2654435761 + i * 40503) & 0xFFFFFFFF; out.append((v >> 24, v >> 16 & 255, v >> 8 & 255))
    return out
def main():
    sent = []; sl.time = R.Clock; sl._sendto_safe = lambda sock, pkt, ip, port, what: sent.append(pkt) or True; sl._diag_tx = lambda *a: None
    out = ["# made by gen_govee_vectors.py: Stage Lighting's own Govee sender", "# sha1 06_govee.py " + hashlib.sha1(open(os.path.join(R.SL, "parts", "06_govee.py"), "rb").read()).hexdigest()[:12]]
    r = R.Rand(5); out += ["text " + sl.GoveeDriver._pkt(*c).decode() for c in ((0, 0, 0), (255, 7, 90))]
    for k in range(12):
        R.Clock.now = 100.0; d = sl.GoveeDriver(["1.2.3.4"]); d.unheard_gate = True; heard, quiet = k != 3, k in (4, 8)
        d.heard_ips = frozenset(["1.2.3.4"]) if heard else frozenset(); d.quiet_ips = frozenset(["1.2.3.4"]) if quiet else frozenset(); out.append("run %d %d" % (heard, quiet)); c = (0, 0, 0)
        for i in range(900):
            t = R.Clock.now
            if k % 3 == 0: c = tuple(int(127 + 127 * math.sin(t * (1 + j))) for j in range(3))       # a slow fade
            elif r.random() < (.02 if k % 3 == 1 else .4): c = tuple(r.randrange(256) for _ in range(3)) if r.random() < .7 else (0, 0, 0)
            n = len(sent); d.set_light(0, *c, max(c) > 0)
            q = "-" if len(sent) == n else "%d %d %d" % tuple(sl.json.loads(sent[-1])["msg"]["data"]["color"][x] for x in "rgb")
            out.append("t %d %d %d %d %s" % (round(t * 1000), *c, q)); R.Clock.now = round(t + r.choice([.010, .025, .025, .025, .031, .4 if k % 4 == 1 else .025]), 3)
    # strips: the real StripDriver.frame, held to 20 a second by its own min_interval
    sw = sl.sw; sw.time = R.Clock; sw._sendto_safe = lambda sock, pkt, ip, port, what: sent.append(pkt) or True; frames = 0
    for f in ("strip_worker.py", "parts/12_ocean_and_segments.py"): out.append("# sha1 %s %s" % (os.path.basename(f), hashlib.sha1(open(os.path.join(R.SL, f), "rb").read()).hexdigest()[:12]))
    for n in (1, 2, 12, 15, 42, 45, 120):
        R.Clock.now = 100.0; d = sw.StripDriver(); out.append("strip %d" % n); seed = 1
        for i in range(400):
            if i == 250: d.rearm("1.2.3.4"); out.append("rearm")
            if r.random() < (.05 if i % 100 < 50 else .6): seed = r.randrange(1, 60000)
            t = round(R.Clock.now * 1000); k = len(sent); d.frame("1.2.3.4", colors(seed, n), min_interval=.05); new = sent[k:]; frames += len(new)
            out.append("s %d %d %s" % (t, seed, " ".join("%08x" % zlib.crc32(p) for p in new) or "-")); R.Clock.now = round(R.Clock.now + r.choice([.010, .025, .025, .031, .4 if i % 7 == 0 else .025]), 3)
    skus = sorted(sl.SKU_SEGMENTS.items()); here = os.path.dirname(os.path.abspath(__file__))
    open(os.path.join(here, "..", "shared", "govee_skus.h"), "w").write("// Made by gen_govee_vectors.py from Stage Lighting's SKU_SEGMENTS: how many pieces each Govee model has. 1 = one color, a bulb.\n#pragma once\n#include <stdint.h>\nstatic const struct { char sku[8]; uint8_t n; } GOVEE_SKUS[] = {\n" + "".join('  {"%s", %d},\n' % x for x in skus) + "};\n")
    print("%d strip packets, %d models" % (frames, len(skus)))
    open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "govee_vectors.txt"), "w").write("\n".join(out) + "\n")
    print("govee_vectors.txt: %d packets of the real sender" % len(sent)); sys.stdout.flush(); os._exit(0)
main()
