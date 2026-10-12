#!/usr/bin/env python3
"""Puts DMX on the wire for a dumb USB-DMX cable (DSD TECH SH-RS09B, FTDI), in its own process.

    python3 dmx_wire.py <port> <gap_ms> [ioctl|long|baud]

The third argument picks how the BREAK (the "new frame starts" signal) is made -- a test knob
for scripts/pi_dmx_diag.sh. ioctl (default): break_condition, 150us low, 20us high (the same as
stage_lighting.py's in-process sender). long: break_condition held 2ms, then 1ms high. baud:
no break ioctl at all; one 0x00 byte sent at 76800 baud is 117us low then 26us high, the
trick other dumb-FTDI DMX senders use, then back to 250000 for the frame.

Why a separate process: a dumb cable is only as steady as the program feeding it. Inside
stage_lighting.py the sender thread shares one GIL with the scene thread, the HTTP server and
the strip flush, and on the Pi that process runs near a full core -- so a frame could sit
waiting for the GIL between BREAK and data, or between frames. 6 pars on the Pi flashed off
now and then, several at once and not neighbours in the chain (2026-10-11): one bad or late
frame, read differently by each fixture. This process does nothing but repeat the latest
frame, so nothing else can hold it up. It imports no part of stage_lighting.py (only pyserial,
which on the Pi is unpacked next to this file -- see scripts/pi_dmx_offline.sh).

stdin:  512-byte frames, back to back. The newest one is what goes out; it repeats until
        another arrives. EOF = stop.
stdout: one line a second, "STAT <frames> <longest gap ms>", and "ERR <why>" before exiting
        on a cable error (the parent restarts us).
"""
import os
import sys
import threading
import time

FRAME = 512


def main():
    port, gap_s = sys.argv[1], max(0.001, float(sys.argv[2]) / 1000.0)
    mode = sys.argv[3] if len(sys.argv) > 3 else "ioctl"
    latest = [bytes(FRAME)]
    done = threading.Event()

    def reader():
        inp = sys.stdin.buffer
        try:
            while True:
                buf = b""
                while len(buf) < FRAME:
                    chunk = inp.read(FRAME - len(buf))
                    if not chunk:
                        return
                    buf += chunk
                latest[0] = buf
        finally:
            done.set()

    threading.Thread(target=reader, daemon=True).start()
    try:
        import serial
        s = serial.Serial(port, baudrate=250000, bytesize=8, parity="N", stopbits=2,
                          timeout=1, write_timeout=1)
    except Exception as exc:
        print("ERR %s: %s" % (type(exc).__name__, exc), flush=True)
        return 1
    wire_s = (FRAME + 1) * 11 / 250000.0      # 11 bits a slot at 250k baud
    frames, worst, last_start = 0, 0.0, None
    mark = time.monotonic()
    try:
        while not done.is_set():
            if mode == "baud":
                s.baudrate = 76800
                s.write(b"\x00")
                s.flush()
                time.sleep(0.003)       # flush() can return before the byte left (Mac)
                s.baudrate = 250000
            elif mode == "long":
                s.break_condition = True
                time.sleep(0.002)
                s.break_condition = False
                time.sleep(0.001)
            else:
                s.break_condition = True        # BREAK: line low >= 88us
                time.sleep(0.00015)
                s.break_condition = False       # mark-after-break >= 8us
                time.sleep(0.00002)
            s.write(b"\x00" + latest[0])
            s.flush()
            now = time.monotonic()
            if last_start is not None:
                worst = max(worst, now - last_start)
            last_start = now
            frames += 1
            # flush() is no proof the frame left (Mac: returns at once), so wait out the wire
            # time plus the gap before the next BREAK can land on it.
            time.sleep(wire_s + gap_s)
            if now - mark >= 1.0:
                print("STAT %d %.0f" % (frames, worst * 1000.0), flush=True)
                frames, worst, mark = 0, 0.0, now
    except Exception as exc:
        print("ERR %s: %s" % (type(exc).__name__, exc), flush=True)
        return 1
    finally:
        try:
            s.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    # os._exit, not sys.exit: the reader thread may be blocked in stdin.read(), and a normal
    # interpreter shutdown aborts on the lock it holds ("could not acquire lock ... daemon
    # threads"), which turns every clean stop into a crash.
    os._exit(code)
