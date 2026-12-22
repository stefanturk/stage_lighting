#!/usr/bin/env python3
"""Replay a recording through the Mood vibe measure and print a timeline to judge by ear.

    python3 scripts/mood_replay.py "<audio file>" [--start 60] [--secs 300] [--step 2]
                                   [--floor 5000] [--csv out.csv]

One row every --step seconds: time, loudness (dB), bass (dB), the song-range position of each
(0..1), the committed band and any drop / hit. Play the same stretch of the audio next to it.
Offline tool only (numpy + ffmpeg); nothing here touches the live show.
"""
import argparse
import importlib.util
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SR = 16000
FRAME = 0.05                      # 20 frames a second, the rate the live wiring will feed


def load_vibe():
    spec = importlib.util.spec_from_file_location(
        "mood_vibe", os.path.join(ROOT, "parts", "21f_mood_vibe.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def decode(path, start, secs):
    cmd = ["ffmpeg", "-v", "error", "-ss", str(start)]
    if secs:
        cmd += ["-t", str(secs)]
    cmd += ["-i", path, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, check=True, stdout=subprocess.PIPE).stdout
    return np.frombuffer(raw, dtype="<i2").astype(np.float64)


def lowpass(x, cutoff=150.0):
    """Bass band: two cascaded one-pole low-passes (about 12 dB/octave), fine for a bass level."""
    a = 1.0 - np.exp(-2.0 * np.pi * cutoff / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):
        acc += a * (v - acc)
        y[i] = acc
    z = np.empty_like(y)
    acc = 0.0
    for i, v in enumerate(y):
        acc += a * (v - acc)
        z[i] = acc
    return z


def frames(x, bass):
    n = int(SR * FRAME)
    k = len(x) // n
    xs = np.abs(x[:k * n]).reshape(k, n).max(axis=1)          # peak, like level_raw
    bs = np.abs(bass[:k * n]).reshape(k, n).max(axis=1)
    return xs, bs


def bar(v, width=10):
    n = int(round(max(0.0, min(1.0, v)) * width))
    return "#" * n + "." * (width - n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--secs", type=float, default=0.0, help="0 = to the end")
    ap.add_argument("--step", type=float, default=2.0)
    ap.add_argument("--floor", type=float, default=5000.0,
                    help="Auto Dim quiet threshold, raw int16 peak units (live default 5000)")
    ap.add_argument("--hold", type=float, default=None, help="seconds a new band must hold")
    ap.add_argument("--input", choices=("mix", "drums"), default="mix",
                    help="mix = a full mix; drums = kick/snare only (holds the loudest recent value for 1 s)")
    ap.add_argument("--csv", default=None)
    ap.add_argument("--play", action="store_true",
                    help="play the audio through the speakers and print each row as it is heard")
    a = ap.parse_args()

    mv = load_vibe()
    x = decode(a.audio, a.start, a.secs)
    if len(x) < SR:
        sys.exit("nothing decoded")
    xs, bs = frames(x, lowpass(x))
    v = mv.Vibe(a.floor, a.hold, input_hold_s=1.0 if a.input == "drums" else 0.0)
    every = max(1, int(round(a.step / FRAME)))
    share = {mv.MOOD_DARK: 0.0, mv.MOOD_STANDARD: 0.0, mv.MOOD_CRAZY: 0.0}
    rows, pend, silent_s = [], [], 0.0
    csv = open(a.csv, "w") if a.csv else None
    player = None
    if a.play:
        import tempfile
        import time
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp.close()
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", str(a.start)]
        if a.secs:
            cmd += ["-t", str(a.secs)]
        subprocess.run(cmd + ["-i", a.audio, tmp.name], check=True)
        player = subprocess.Popen(["afplay", tmp.name])
        t_start = time.time()
    if csv:
        csv.write("t,loud_db,bass_db,loud_pos,bass_pos,score,band,event\n")
    print("%-8s %-8s %-8s  %-12s %-12s %-9s %s" %
          ("time", "loud dB", "bass dB", "loudness", "bass", "band", "event"))
    for i in range(len(xs)):
        st = v.feed(xs[i], bs[i], FRAME)
        pend.extend(st.events)
        if st.silent:
            silent_s += FRAME
        elif st.warm:
            share[st.band] += FRAME
        if csv:
            csv.write("%.2f,%.1f,%.1f,%.3f,%.3f,%.3f,%s,%s\n" % (
                a.start + i * FRAME, mv.to_db(xs[i]), mv.to_db(bs[i]), st.loud_pos, st.bass_pos,
                st.score, st.band, "+".join(st.events)))
        if (i + 1) % every == 0:
            t = a.start + (i + 1) * FRAME
            if player:
                wait = t_start + (i + 1) * FRAME - time.time()
                if wait > 0:
                    time.sleep(wait)
            tag = " ".join(pend).upper()
            pend = []
            band = "silent" if st.silent else (st.band if st.warm else "warmup")
            print("%-8s %-8.1f %-8.1f  %-12s %-12s %-9s %s" % (
                "%d:%02d" % (t // 60, t % 60), mv.to_db(xs[i]), mv.to_db(bs[i]),
                bar(st.loud_pos), bar(st.bass_pos), band, tag))
    if csv:
        csv.close()
    if player:
        player.wait()
        os.unlink(tmp.name)
    tot = sum(share.values()) or 1.0
    print("\nTime in each band (after the %ds warm-up): " % mv.Vibe.WARMUP_S +
          "  ".join("%s %.0f%%" % (k, 100 * s / tot) for k, s in share.items()) +
          "   silent %.0fs" % silent_s)


if __name__ == "__main__":
    main()
