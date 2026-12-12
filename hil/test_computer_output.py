#!/usr/bin/env python3
"""Computer output (D2, 2026-12-06): the Mac's own sound as an input, tested with a FAKE helper script.

The real helper (steezy_studio/build/steezy_tap) needs macOS 14.2 and a permission click; here a tiny script writes the same
contract: header "STEEZYTAP rate=<hz> ch=2 fmt=f32le", raw float32 LE stereo, and the stderr lines. Checks:
- the stream hands back the right samples, resampled when the helper's rate is not 48 kHz;
- a click track through a real Ui24Source reaches the beat feed (kick pipe) and the mic lights stay off;
- a helper that only says "waiting" gives silence at pace (no crash) and a "waiting" status; one that delivers only zeros ends up "silent";
- a helper that exits with an error makes the source report it (so the capture's rebuild path runs);
- choose_card order on a Mac: preferred > Ui24 > other USB > Computer output > built-in mic, and a "not ok" Computer output is skipped;
- the entry's label says where to allow it when the status is waiting/silent, and a bad status ages out.

    python3 hil/test_computer_output.py
"""
import os
import stat
import sys
import tempfile
import textwrap
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np                                                 # noqa: E402
import stage_lighting as sl                                        # noqa: E402
import ui24_audio as ua                                            # noqa: E402

FAILED = []
TMP = tempfile.mkdtemp()
ua.TAP_STATUS_PATH = os.path.join(TMP, "status.json")


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def fake_helper(body, name="tap"):
    path = os.path.join(TMP, name)
    with open(path, "w") as f:
        f.write("#!/usr/bin/env python3\nimport sys, time, struct, math\n" + textwrap.dedent(body))
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    os.environ["STEEZY_TAP"] = path
    return path


SINE_HELPER = '''
rate = {rate}
sys.stdout.buffer.write(("STEEZYTAP rate=%d ch=2 fmt=f32le\\n" % rate).encode()); sys.stdout.buffer.flush()
sys.stderr.write("steezy-tap: capturing\\n"); sys.stderr.flush()
n = 0
while True:
    out = bytearray()
    for _ in range(rate // 50):                      # 20 ms at a time
        v = 0.5 * math.sin(2 * math.pi * 1000.0 * n / rate); n += 1
        out += struct.pack("<ff", v, v)
    sys.stdout.buffer.write(bytes(out)); sys.stdout.buffer.flush()
    time.sleep(0.012)    # a little faster than real time, so the Python helper never underruns
'''


def run_stream(seconds=1.5, block=384):
    st = ua._TapStream(np, ua.tap_helper_path())
    st.start()
    got = []
    try:
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            data, _ = st.read(block)
            got.append(data)
    finally:
        st.close()
    return np.concatenate(got) if got else np.zeros((0, 2)), st


# --- the stream: 48 kHz and 44.1 kHz --------------------------------------------------------------------------------------
for rate in (48000, 44100):
    fake_helper(SINE_HELPER.format(rate=rate), "sine%d" % rate)
    pcm, st = run_stream()
    nz = np.flatnonzero(np.abs(pcm[:, 0]) > 1e-6) if len(pcm) else []
    live = pcm[nz[0] + 100:] if len(nz) else pcm[:0]
    peak = float(np.abs(live).max()) if len(live) else 0.0
    # The tone must still be 1 kHz after resampling: count zero crossings in 0.05 s of output.
    seg = live[:2400, 0]
    zc = int(((seg[:-1] < 0) & (seg[1:] >= 0)).sum()) if len(seg) > 1 else 0
    check("%d Hz helper: samples arrive, peak ~0.5, tone still ~1 kHz" % rate,
          0.4 < peak < 0.6 and 45 <= zc <= 55, "peak=%.2f crossings/50ms=%d" % (peak, zc))
    check("%d Hz helper: status reads capturing" % rate, (ua.read_tap_status() or {}).get("state") == "capturing",
          str(ua.read_tap_status()))

# --- a real source: click track -> beat feed, mic lights off --------------------------------------------------------------
fake_helper('''
rate = 48000
sys.stdout.buffer.write(b"STEEZYTAP rate=48000 ch=2 fmt=f32le\\n"); sys.stdout.buffer.flush()
sys.stderr.write("steezy-tap: capturing\\n"); sys.stderr.flush()
n = 0
while True:
    out = bytearray()
    for _ in range(rate // 50):
        beat = (n % (rate // 2)) < 200                 # a 120 BPM click, 200 samples long
        v = 0.8 if beat else 0.0; n += 1
        out += struct.pack("<ff", v, v)
    sys.stdout.buffer.write(bytes(out)); sys.stdout.buffer.flush()
    time.sleep(0.02)
''', "click")
cfg = {"device": ua.COMPUTER_CARD, "beat_channels": [1, 2],
       "mic_lights": [{"channel": 1, "threshold": 100, "filter": "none"}]}
src, err = ua.open_source(cfg)
check("source opens on the fake helper", src is not None, str(err))
if src is not None:
    try:
        check("computer output is one mixed feed sent to kick AND snare, no boost",
              src.snare is not None and src.input_gain == 1.0 and src.kick is not None)
        fd = src.kick.fileno()
        t0, total, peak = time.monotonic(), 0, 0
        os.set_blocking(fd, False)
        while time.monotonic() - t0 < 2.5:
            try:
                b = os.read(fd, 65536)
            except BlockingIOError:
                time.sleep(0.01); continue
            if not b:
                break
            a = np.frombuffer(b[:len(b) // 2 * 2], dtype="<i2")
            total += len(a); peak = max(peak, int(np.abs(a).max()))
        check("beat feed carries the click track (16 kHz, loud)", total > 16000 and peak > 10000, "samples=%d peak=%d" % (total, peak))
        check("mic lights stay off on the Mac's own sound", max(src.mic) == 0.0 and max(src.mic_raw) == 0.0, str(src.mic))
        check("no error while it runs", src.error is None, str(src.error))
    finally:
        src.close()

# --- permission prompt up: silence at pace, status waiting -------------------------------------------------------------------
fake_helper('''
sys.stderr.write("steezy-tap: waiting for System Audio Recording permission\\n"); sys.stderr.flush()
time.sleep(60)
''', "waiting")
st = ua._TapStream(np, ua.tap_helper_path()); st.start()
t0 = time.monotonic(); data, _ = st.read(384); dt = time.monotonic() - t0
time.sleep(0.3)
check("waiting helper: read returns silence at pace instead of blocking or failing",
      data.shape == (384, 2) and float(np.abs(data).max()) == 0.0 and dt < 0.5, "dt=%.3f" % dt)
check("waiting helper: status says waiting", (ua.read_tap_status() or {}).get("state") == "waiting", str(ua.read_tap_status()))
st.close()

# --- permission refused: header but only zeros -> "silent" ------------------------------------------------------------------
ua.TAP_SILENT_AFTER_S = 1.0
fake_helper('''
sys.stdout.buffer.write(b"STEEZYTAP rate=48000 ch=2 fmt=f32le\\n"); sys.stdout.buffer.flush()
sys.stderr.write("steezy-tap: capturing\\n"); sys.stderr.flush()
z = bytes(8 * 960)
while True:
    sys.stdout.buffer.write(z); sys.stdout.buffer.flush(); time.sleep(0.02)
''', "zeros")
st = ua._TapStream(np, ua.tap_helper_path()); st.start()
t0 = time.monotonic()
while time.monotonic() - t0 < 2.5:
    st.read(384)
check("only zeros for a while: status says silent", (ua.read_tap_status() or {}).get("state") == "silent", str(ua.read_tap_status()))
st.close()
ua.TAP_SILENT_AFTER_S = 8.0

# --- helper fails: the source reports it so the capture rebuilds ----------------------------------------------------------------
fake_helper('''
sys.stderr.write("steezy-tap: tap refused\\n"); sys.exit(3)
''', "refused")
st = ua._TapStream(np, ua.tap_helper_path()); st.start()
raised = None
t0 = time.monotonic()
while time.monotonic() - t0 < 3 and raised is None:
    try:
        st.read(384)
    except RuntimeError as e:
        raised = str(e)
check("helper exits 3: read raises (rebuild path), status unavailable",
      raised is not None and "3" in raised and (ua.read_tap_status() or {}).get("state") == "unavailable", "%s / %s" % (raised, ua.read_tap_status()))
st.close()

# --- no helper: the entry is not offered, opening says why ------------------------------------------------------------------------
os.environ.pop("STEEZY_TAP", None)
real_helper = ua.tap_helper_path
ua.tap_helper_path = lambda: None
check("no helper in the app: no Computer output card", sl.computer_output_entry() is None)
src, err = ua.open_source({"device": ua.COMPUTER_CARD, "beat_channels": [1, 2]})
check("no helper: open_source says so", src is None and "14.2" in str(err), str(err))
ua.tap_helper_path = lambda: "/fake/steezy-tap"

# --- the list entry and its label ----------------------------------------------------------------------------------------------------
now = 1000.0
good = sl.computer_output_entry({"state": "capturing", "t": now}, now)
wait = sl.computer_output_entry({"state": "waiting", "t": now}, now)
old = sl.computer_output_entry({"state": "waiting", "t": now - sl.TAP_BAD_FOR_S - 1}, now)
check("healthy: ok, 2 channels, kind computer", good["ok"] and good["channels"] == 2 and good["kind"] == "computer")
check("waiting: not ok, label says where to allow it",
      not wait["ok"] and "System Settings > Privacy & Security > Screen & System Audio Recording" in wait["label"], wait["label"])
check("a bad report ages out (tries again)", old["ok"])

# --- choose_card order on a Mac ----------------------------------------------------------------------------------------------------------
mic = {"name": "MacBook Pro Microphone", "channels": 1, "kind": "builtin", "default": True}
usb = {"name": "Scarlett 2i2", "channels": 2, "kind": "usb"}
ui24 = {"name": "Ui24 USB", "channels": 22, "kind": "usb"}
comp = dict(good)
bad = dict(wait)


def pick(listed, preferred=""):
    c = sl.choose_card(listed, preferred, "", platform="darwin")
    return c["name"] if c else None


check("Ui24 beats everything", pick([mic, usb, comp, ui24]) == "Ui24 USB")
check("other USB beats Computer output", pick([mic, comp, usb]) == "Scarlett 2i2")
check("Computer output beats the built-in mic", pick([mic, comp]) == ua.COMPUTER_CARD)
check("waiting Computer output falls back to the mic", pick([mic, bad]) == "MacBook Pro Microphone")
check("a card the user picked wins, even Computer output", pick([mic, usb, bad], preferred=ua.COMPUTER_CARD) == ua.COMPUTER_CARD)
check("Pi (not darwin): Computer output is never auto-picked",
      sl.choose_card([comp], "", "", platform="linux") is None)

print("\n%s" % ("ALL PASSED" if not FAILED else "FAILED: %d" % len(FAILED)))
sys.exit(1 if FAILED else 0)
