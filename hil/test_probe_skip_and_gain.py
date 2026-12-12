#!/usr/bin/env python3
"""A skipped probe is not a missed probe; and the mic gain reaches the hardware on the Pi.

Three live findings from the rig on 2026-09-20, all pinned here.

1. The the home network rope re-armed (a visible blackout — the H61D3 re-inits on re-arm) roughly once
   a minute. Root cause: `discover_govee` returned `[]` both when nobody answered AND when it
   could not take `_discovery_lock` within 5s and never put a probe on the wire at all. The strip
   watchdog counted the second case as every armed strip having gone silent. Proof from the Pi's
   own service.log: every "Discovery skipped — another scan in progress." line is immediately
   followed by "[Strips] 192.168.68.60 back after 1 missed probes — razer re-armed".

   What held the lock: a bulb that answers ping but no Govee probe (LAN Control switched off in
   its firmware after an abrupt power cut) is missing for ever, so the health monitor's
   auto-reconnect re-ran a full broadcast + 512-address bridge sweep every 30s, for ever.

2. Even with that fixed, STRIP_WATCH_MISSES_BRIDGE = 1 turned any single lost UDP reply into a
   blink. Measured probe round-trips to that rope: ~28ms median, 388ms worst, against a 1.0s
   timeout — so a miss is lost, never late.

3. The Pi has /dev/dsp0../dev/dsp5 but NO /dev/mixer* at all, so every openmixer() raised and
   AUDIO_MIC_GAIN has never once been applied since the move off the router. ALSA reports the
   dongles at +8.00dB where AUDIO_MIC_GAIN=8 asks for -9.00dB.

Nothing here needs lights, a mixer, or the router.

    python3 hil/test_probe_skip_and_gain.py
"""
import inspect
import os
import _src  # noqa: E402  (program text: hub + parts)
import re
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []
SRC = _src.stage_source()


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


class _Stop(Exception):
    pass


class _Ev(object):
    """A stop-Event that lets the watchdog run exactly `ticks` passes, then unwinds it."""
    def __init__(self, ticks):
        self.left = ticks

    def is_set(self):
        return False

    def wait(self, _s):
        if self.left <= 0:
            raise _Stop()
        self.left -= 1


class _Strips(object):
    def __init__(self):
        self.rearmed = []

    def rearm(self, ip):
        self.rearmed.append(ip)


class _Eng(object):
    """Enough SceneEngine to run the REAL _strip_watchdog_loop."""
    STRIP_WATCH_S = 0.0
    STRIP_WATCH_MISSES = sl.SceneEngine.STRIP_WATCH_MISSES
    STRIP_WATCH_MISSES_BRIDGE = sl.SceneEngine.STRIP_WATCH_MISSES_BRIDGE
    BOOT_WINDOW_S = sl.SceneEngine.BOOT_WINDOW_S
    BOOT_REARM_AT_S = sl.SceneEngine.BOOT_REARM_AT_S
    _strip_watchdog_loop = sl.SceneEngine._strip_watchdog_loop
    _stamp_rearm = sl.SceneEngine._stamp_rearm
    _rearmed_recently = sl.SceneEngine._rearmed_recently
    _auto_rearm_blocked = sl.SceneEngine._auto_rearm_blocked      # the miss branch asks it (Auto Re-arm switch); a missing one was swallowed silently

    def __init__(self, armed, ticks):
        self._strip_watch_stop = _Ev(ticks)
        self._simulated = False
        self._mapping_active = False
        self._sim_devices = False
        self._strip_delay = {ip: 0 for ip in armed}
        self._armed = list(armed)
        self._bridge_strip_ips = set()
        self.strips = _Strips()
        self.worker_rearmed = []
        # Stamped by the watchdog for the health monitor to read (_strip_answering_now). Missing
        # it used to make the loop raise into its own `except Exception: pass` and re-arm nothing,
        # with no message anywhere -- which is why that handler now records the fault.
        self._strip_probe_ok_t = {}
        self._strip_watch_last_err = None      # the watchdog compares its last error text to this (added with the fault message)

    def _armed_strip_ips(self):
        return self._armed

    def _strip_worker_rearm(self, ip):
        self.worker_rearmed.append(ip)


def _run_watchdog(armed, answers, prime=True, pings=False, **eng_attrs):
    """Run the real watchdog for len(answers) passes. Each entry is what discover_govee
    returns that pass: None = lock skip, or a list of ips that answered.

    Every strip answers one extra pass first: these cases are about a strip that was already
    streaming. A strip missing from the very start of a run is a different rule (it is re-armed
    on its first answer if it was not even on the network) -- see _strip_watchdog_loop."""
    if prime:
        answers = [list(armed)] + list(answers)
    eng = _Eng(armed, len(answers))
    for k, v in eng_attrs.items():
        setattr(eng, k, v)
    seq = list(answers)
    calls = []

    def _fake_discover(timeout=3.0, hint_ips=None, on_found=None, broadcast=True,
                       none_on_skip=False):
        calls.append(none_on_skip)
        out = seq.pop(0)
        # The real function only ever returns None when the caller asked for the distinction.
        return (out if out is not None else ([] if not none_on_skip else None))

    real_disc, real_load, real_ping = sl.discover_govee, sl.load_settings, sl._icmp_alive
    sl.discover_govee = _fake_discover
    sl.load_settings = lambda *a, **k: {"bridge_prefixes": ["192.168.68."]}
    # These strips really are gone when they miss. Without this the bridged-strip ping check
    # would ask the real network, and 192.168.68.60 may well be a live host on the house wifi.
    sl._icmp_alive = lambda *a, **k: pings
    try:
        try:
            eng._strip_watchdog_loop()
        except _Stop:
            pass
    finally:
        sl.discover_govee, sl.load_settings, sl._icmp_alive = real_disc, real_load, real_ping
    return eng, calls


LOCAL, ROPE = "192.168.8.99", "192.168.68.60"


def _beyond_first_arm(lst, armed):
    """The re-arms after each strip's FIRST-ARM. Since 2026-10-18 a strip's first answer in a run arms it once (so
    every case below starts with one arm per strip); these cases are about the arms that come after that."""
    rest = list(lst)
    for ip in armed:
        if ip in rest:
            rest.remove(ip)
    return rest


def main():
    print("power-up ladder: a strip first heard at boot is re-armed again, a few times only")
    eng, _ = _run_watchdog([LOCAL], [[LOCAL]] * 5, prime=False, BOOT_REARM_AT_S=(0.0, 0.0))
    check("first arm + exactly 2 ladder re-arms, then it stops", eng.strips.rearmed == [LOCAL] * 3,
          "re-armed %s" % (eng.strips.rearmed,))
    eng, _ = _run_watchdog([LOCAL], [[LOCAL]] * 5, prime=False, BOOT_REARM_AT_S=(0.0, 0.0),
                           BOOT_WINDOW_S=-1.0)
    check("a strip first heard AFTER the boot window gets the one first arm only",
          eng.strips.rearmed == [LOCAL], "re-armed %s" % (eng.strips.rearmed,))
    eng, _ = _run_watchdog([LOCAL], [[LOCAL]] * 5, prime=False)
    check("with the real delays nothing extra fires within seconds",
          eng.strips.rearmed == [LOCAL], "re-armed %s" % (eng.strips.rearmed,))

    print("a lock skip teaches us nothing about any strip")
    eng, calls = _run_watchdog([LOCAL, ROPE], [None, [LOCAL, ROPE]])
    check("the watchdog asks discover_govee to distinguish a skip", all(calls),
          "none_on_skip per call: %s" % (calls,))
    check("a skipped probe then a good one re-arms NOTHING (beyond the first arm)",
          _beyond_first_arm(eng.strips.rearmed, [LOCAL, ROPE]) == [],
          "re-armed %s" % (eng.strips.rearmed,))
    check("...and the worker is left alone too", _beyond_first_arm(eng.worker_rearmed, [LOCAL, ROPE]) == [])
    # Behaviourally, deleting this guard is almost invisible: set(None) raises, the loop's
    # blanket `except Exception: pass` eats it, and the miss counters go untouched either way --
    # which is the same OUTCOME as the guard. The difference that matters is that one is a
    # decision and the other is an accident that also skips the _bridge_strip_ips refresh and
    # would start rearming again the moment that except clause is tightened. So it is pinned at
    # the source, deliberately, rather than left looking untested.
    wd = SRC.split("def _strip_watchdog_loop", 1)[1].split("\n    def ", 1)[0]
    check("the watchdog's skip guard is an explicit early-out, not a swallowed crash",
          re.search(r"if found is None:(?:\s*\n\s*#[^\n]*)*\s*\n\s*continue", wd) is not None)
    check("...and it converts to a set only after that guard", 
          wd.index("if found is None:") < wd.index("found = set(found)"))

    # The regression, exactly as it behaved on the rig: score the skip as a miss and the bridged
    # rope re-arms on the very next answered probe.
    eng, _ = _run_watchdog([LOCAL, ROPE], [[], [LOCAL, ROPE]])
    check("a genuinely unanswered probe IS still a miss (the mechanism still works)",
          _beyond_first_arm(eng.strips.rearmed, [LOCAL, ROPE]) == [] if sl.SceneEngine.STRIP_WATCH_MISSES_BRIDGE > 1 else
          _beyond_first_arm(eng.strips.rearmed, [LOCAL, ROPE]) == [ROPE],
          "re-armed %s at threshold %d" % (eng.strips.rearmed,
                                           sl.SceneEngine.STRIP_WATCH_MISSES_BRIDGE))

    print("one lost reply no longer costs a visible re-init")
    check("the bridged threshold is above 1", sl.SceneEngine.STRIP_WATCH_MISSES_BRIDGE > 1,
          "= %d" % sl.SceneEngine.STRIP_WATCH_MISSES_BRIDGE)
    n = sl.SceneEngine.STRIP_WATCH_MISSES_BRIDGE
    eng, _ = _run_watchdog([ROPE], [[]] * (n - 1) + [[ROPE]])
    check("%d consecutive losses is NOT enough to re-arm" % (n - 1), _beyond_first_arm(eng.strips.rearmed, [ROPE]) == [],
          "re-armed %s" % (eng.strips.rearmed,))
    eng, _ = _run_watchdog([ROPE], [[]] * n + [[ROPE]])
    check("%d IS — a rope that really went away still comes back" % n,
          _beyond_first_arm(eng.strips.rearmed, [ROPE]) == [ROPE]
          and _beyond_first_arm(eng.worker_rearmed, [ROPE]) == [ROPE],
          "re-armed %s / worker %s" % (eng.strips.rearmed, eng.worker_rearmed))
    # A run of misses broken by an answer must start the count over, or a slow trickle of
    # unrelated single losses would eventually add up to a spurious re-arm.
    eng, _ = _run_watchdog([ROPE], [[], [ROPE], [], [ROPE], [], [ROPE]])
    check("isolated losses never accumulate into one", _beyond_first_arm(eng.strips.rearmed, [ROPE]) == [],
          "re-armed %s" % (eng.strips.rearmed,))

    print("a local strip tolerates a burst of lost probes too")
    # Was pinned at 2. Raised to 3 on 2026-09-20 after measuring 12.4% mean / 75% max
    # probe_miss_pct on the Pi with probe_ms median 28ms against a 1.0s timeout -- losses are
    # bursty, and two in a row is common enough that the two local strips re-armed 7 times in 10
    # minutes. A re-arm visibly re-inits an H61D3, so a spurious one is not free. It now matches
    # the bridged threshold; the pin is >= 3 so raising it further does not need a test edit,
    # while dropping back to the burst-sensitive 2 does.
    check("local strips tolerate at least 3 consecutive misses",
          sl.SceneEngine.STRIP_WATCH_MISSES >= 3,
          "= %d" % sl.SceneEngine.STRIP_WATCH_MISSES)

    print("discover_govee tells the two outcomes apart")
    got = {}

    def _hold():
        sl._discovery_lock.acquire()
        try:
            got["skip"] = sl.discover_govee(timeout=0.1, hint_ips=["10.0.0.1"],
                                            broadcast=False, none_on_skip=True)
            got["legacy"] = sl.discover_govee(timeout=0.1, hint_ips=["10.0.0.1"],
                                              broadcast=False)
        finally:
            sl._discovery_lock.release()
    # acquire() is not reentrant here only because the lock is a plain Lock; do it on this
    # thread so the 5s timeout really elapses against a held lock.
    t = threading.Thread(target=_hold)
    t.start()
    t.join(timeout=30)
    check("a held lock returns None when asked to distinguish", got.get("skip") is None,
          "%r" % (got.get("skip"),))
    check("...and still returns [] for every caller that did not ask",
          got.get("legacy") == [], "%r" % (got.get("legacy"),))

    print("a strip that was still booting when the show started")
    eng, _ = _run_watchdog([ROPE], [[], [ROPE]], prime=False, pings=False)
    check("off the network at start (no ping): re-armed the moment it first answers",
          eng.strips.rearmed == [ROPE], "re-armed %s" % (eng.strips.rearmed,))
    eng, _ = _run_watchdog([LOCAL], [[], [LOCAL]], prime=False, pings=True)
    # Since 2026-10-18 (FIRST-ARM) a strip's first answer arms it once whether or not it pings, so "nothing" became
    # "exactly the one first arm": a lost first reply from a strip that pings must not add anything on top of it.
    check("...but a lost first reply from a strip that pings gets only the one first arm",
          eng.strips.rearmed == [LOCAL], "re-armed %s" % (eng.strips.rearmed,))

    print("the health monitor makes the same distinction")
    mon = SRC.split("def start_health_monitor", 1)[1].split("\n        def _signal_monitor", 1)[0]
    check("its targeted probe asks for the skip signal", "none_on_skip=True" in mon)
    check("...and bails out instead of aging the miss counters",
          re.search(r"if found_set is None:\s*\n\s*(?:continue|return)", mon) is not None)
    # Pinned as the CONDITION, not just the presence of the bookkeeping: leaving the clock
    # updated but the gate open reads identically to a grep and throttles nothing.
    check("the full rediscovery scan is gated on the backoff clock, not run every cycle",
          re.search(r"if missing_with_id and time\.time\(\) >= self\._reconnect_next_t:", mon)
          is not None)
    check("...and the clock is pushed forward each time it does run",
          re.search(r"self\._reconnect_next_t = time\.time\(\) \+ self\._reconnect_backoff_s",
                    mon) is not None)
    check("...with the backoff growing to a cap", "min(120.0" in mon)
    check("...and the throttle resets after a reconnect actually works",
          mon.count("_reconnect_next_t = 0.0") == 1)
    # Bryan's, 2026-09-26: the reconnect scan ran on every default -- a 254-address bridged sweep
    # (a router ARP storm on the venue's wifi) and a fleet-wide strip re-arm for any light it had
    # not met -- every 120s, all night.
    check("the reconnect scan never re-arms the whole fleet",
          re.search(r"fresh = set\(discover_govee\([^)]*rearm_on_new=False", mon, re.S) is not None)
    check("...and sweeps the bridged subnet only every Nth run",
          "bridge_sweep=(self._reconnect_runs % RECONNECT_FULL_SWEEP_EVERY == 0)" in mon)
    check("...asking the missing lights' neighbours in between", "_neighbour_ips(" in mon)
    nb = sl._neighbour_ips(["192.168.68.200", "192.168.8.1", None], 2)
    check("neighbours stay on the /24 and inside 1-254",
          nb == ["192.168.68.198", "192.168.68.199", "192.168.68.200", "192.168.68.201",
                 "192.168.68.202", "192.168.8.1", "192.168.8.2", "192.168.8.3"], "%r" % (nb,))
    # The whole constructor, not a fixed-size window after a neighbouring line — that window
    # broke on 2026-09-21 the moment a comment was added above these fields, reporting a
    # regression that wasn't one.
    eng_src = inspect.getsource(sl.SceneEngine.__init__)
    check("both throttle fields are initialised on the engine",
          "self._reconnect_next_t = " in eng_src and "self._reconnect_backoff_s = " in eng_src)

    print("a bulb that pings but ignores us reads as LAN-Control-off, not gone")
    check("the split falls back to ICMP when there is no AP table",
          re.search(r"on_net = \(ip2mac\.get\(ip\) in assoc\) if assoc else _icmp_alive\(ip\)",
                    SRC) is not None)
    check("_icmp_alive exists and is honest about an unreachable address",
          sl._icmp_alive("192.0.2.1", timeout_s=1) is False)
    check("...and says yes to this machine", sl._icmp_alive("127.0.0.1", timeout_s=1) is True)
    check("the DROP diag names the ping evidence it used", "PINGS-BUT-SILENT" in SRC)

    print("the mic gain reaches the hardware even with no OSS mixer node")
    W = sl._AudioCaptureWorker
    check("/dev/dsp4 still pairs with /dev/mixer4 where OSS exists",
          W._mixer_for_dsp("/dev/dsp4") == "/dev/mixer4")
    # The PERCENT, not the raw step: AUDIO_MIC_GAIN is a 0-100 figure, and these dongles'
    # raw range is 0-35, so reading the step back would compare two different scales.
    check("the capture percent — not the raw step — is parsed out of amixer's line",
          W._AMIXER_CAPTURE_RE.search(
              "  Mono: Playback 16 [52%] [-7.00dB] [off] Capture 20 [57%] [8.00dB] [on]"
          ).group(1) == "57")
    check("a non-numeric card is refused rather than shelling out",
          W._alsa_mic_gain("/dev/dspX") is None)
    check("the Ui24 feed is never trimmed", W._alsa_mic_gain(object()) is None)

    calls = []

    def _fake_call(argv, **kw):
        calls.append(argv)
        return 0

    def _fake_out(argv, **kw):
        calls.append(argv)
        return "  Mono: Playback 2 [6%] [-21.00dB] [off] Capture 3 [9%] [-9.00dB] [on]\n"

    class _Boom(object):
        SOUND_MIXER_MIC = 0

        @staticmethod
        def openmixer(_node):
            raise OSError(2, "No such file or directory")

    real = (subprocess.call, subprocess.check_output, sl.ossaudiodev)
    subprocess.call, subprocess.check_output, sl.ossaudiodev = _fake_call, _fake_out, _Boom
    try:
        w = W.__new__(W)
        applied = w._apply_mixer_gain("/dev/dsp4")
        read = w._mixer_gain_readback("/dev/dsp4")
        node = W._gain_node("/dev/dsp4")
    finally:
        subprocess.call, subprocess.check_output, sl.ossaudiodev = real
    check("a missing /dev/mixerN falls through to ALSA instead of giving up",
          applied == 9, "got %r" % (applied,))
    check("...and it sets the gain, it does not only read it",
          any(a[:2] == ["amixer", "-q"] and "sset" in a for a in calls), "%s" % (calls,))
    check("...on the dongle's own card, from the dsp path",
          any("-c" in a and a[a.index("-c") + 1] == "4" for a in calls))
    check("...asking for AUDIO_MIC_GAIN as a percent",
          any("%d%%" % sl.AUDIO_MIC_GAIN in a for a in calls),
          "AUDIO_MIC_GAIN=%s" % sl.AUDIO_MIC_GAIN)
    check("the read-back path changes nothing", read == 9 and
          not any("sset" in a for a in calls[-1:]), "read=%r" % (read,))
    check("the log names the control actually used, not a file that isn't there",
          node == "alsa:4", "%r" % (node,))

    print("PASS" if not FAILED else "FAIL: " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
