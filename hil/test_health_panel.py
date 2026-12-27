#!/usr/bin/env python3
"""The Health panel, rebuilt 2026-09-23 around "what broke tonight".

Asked for from the rig: *"Mostly I want a count of how many lights I dropped at what points (in
case I wasnt looking), loss of audio, full program restart maybe, strip re-enables"* and *"It
should show what the current audio source is (mixer for single usb or Aux for the two stereo
inputs)"*.

Before this, none of that could reach the panel:

  * a light drop was detected, timestamped and logged (DROP/RECOVER in bulb_diag.log) but never
    put on the session timeline, so the Health panel had never once shown a dropped light;
  * nothing remembered a light that dropped and came BACK — every per-light store the monitor
    keeps (_fault_since, _miss_counts, offline_indices) is deliberately cleared on recovery, which
    is exactly the case "in case I wasn't looking" is about;
  * which audio input was live was published nowhere at all.

Five parts: the events reach /metrics, the tally survives recovery, the audio source is published
and a change of it is recorded, /metrics (unauthenticated) carries only the last octet of an
address, and the panel lays out at iPad size in both orientations.

Nothing here needs lights, a mixer, or the router. The last two sections start a --sim server.

    python3 hil/test_health_panel.py
"""
import json
import os
import _src  # noqa: E402  (program text: hub + parts)
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hermetic  # noqa: E402
_PROG = _hermetic.hermetic_copy()      # never this machine's own settings.json

sys.path.insert(0, ROOT)
import stage_lighting as sl                                        # noqa: E402

PORT = 9097
FAILED = []
SRC = _src.stage_source()


def check(label, ok, detail=""):
    print("  %-4s %-60s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def _events(kind):
    with sl._TM_LOCK:
        return [list(e) for e in sl._TM_EVENTS if e[1] == kind]


class _Audio(object):
    source_name = "Aux"
    source_inputs = 2
    no_signal = False
    lost_source_name = None
    locked = True


class _Tap(object):
    bpm = 124.0


class _Eng(object):
    """Enough engine to run the REAL _note_light_drop / _note_light_back / health_summary."""
    _note_light_drop = sl.SceneEngine._note_light_drop
    _note_light_back = sl.SceneEngine._note_light_back
    health_summary = sl.SceneEngine.health_summary
    _light_label = sl.SceneEngine._light_label
    _grid_label = sl.SceneEngine._grid_label

    def __init__(self):
        self.light_map = ["192.168.68.51", "192.168.68.52", None, "192.168.68.54"]
        self._drop_tally = {}
        self.offline_indices = set()
        self.audio_tempo = _Audio()
        self.tap = _Tap()
        self.tempo_source = "audio"

    def _armed_strip_ips(self):
        return ["192.168.68.54"]


def part_events_and_tally():
    print("a light drop reaches the timeline, with the number on the stage grid")
    eng = _Eng()
    n0 = len(_events("LIGHT-DROP"))
    t = time.monotonic()
    eng._note_light_drop(3, "GONE-FROM-AP (left Wi-Fi — RF/deauth?)", now=t)
    drops = _events("LIGHT-DROP")
    check("one LIGHT-DROP event", len(drops) == n0 + 1, "%d new" % (len(drops) - n0))
    txt = drops[-1][3] if drops else ""
    check("names Light 4 (index 3, 1-based like the grid)", "Light 4 " in txt, repr(txt))
    check("says why in plain words, not the log's token", "left Wi-Fi" in txt
          and "GONE-FROM-AP" not in txt, repr(txt))
    check("is marked as the worst severity", drops and drops[-1][2] == 3, "sev %r"
          % (drops[-1][2] if drops else None))
    # Two lights in the same second are two drops. The default gap would collapse the second
    # into the first as "x2" and lose which light it was.
    eng._note_light_drop(0, "UNREACHABLE (no ping either — off, or off Wi-Fi)", now=t - 30.0)
    both = _events("LIGHT-DROP")[-2:]
    check("a second light in the same second is its own row",
          len(both) == 2 and "Light 1 " in both[-1][3] and "Light 4 " in both[0][3],
          [e[3] for e in both])

    print("recovery goes on the timeline and does NOT reset the count")
    eng._note_light_back(3, now=t + 40.0)
    back = _events("LIGHT-BACK")
    check("a LIGHT-BACK event names the light and how long",
          back and "Light 4 back" in back[-1][3] and "40s" in back[-1][3],
          repr(back[-1][3] if back else None))
    eng._note_light_drop(3, "ASSOCIATED (link up, stopped answering)", now=t + 100.0)
    eng._note_light_back(3, now=t + 120.0)
    tal = eng._drop_tally[3]
    check("dropped twice, counted twice", tal["drops"] == 2, "drops %r" % tal["drops"])
    check("time down adds up across both outages (40s + 20s)",
          abs(tal["down_s"] - 60.0) < 0.01, "down_s %r" % tal["down_s"])
    check("the latest cause wins", tal["cause"] == "on Wi-Fi but ignoring us", repr(tal["cause"]))
    check("and it is up now", tal["down_since"] is None, repr(tal["down_since"]))

    print("the health block: worst first, counts, and only the last octet of an address")
    eng.offline_indices = {0}
    h = eng.health_summary()
    pl = h["problem_lights"]
    check("both lights that dropped are listed, no others", sorted(p["light"] for p in pl) == [1, 4],
          [p["light"] for p in pl])
    check("the one still down comes first", pl and pl[0]["light"] == 1 and pl[0]["down_now"],
          [(p["light"], p["down_now"]) for p in pl])
    check("a light still down counts its time so far (~30s)",
          pl and 29.0 <= pl[0]["down_s"] <= 40.0, "down_s %r" % (pl[0]["down_s"] if pl else None))
    ips = [p["ip"] for p in pl]
    check("no full address leaves /metrics", all("192.168" not in ip for ip in ips), ips)
    check("...but the last octet does, to tell two lights apart",
          sorted(ips) == sorted(["….51", "….54"]), ips)
    check("lights_total ignores unmapped cells", h["lights_total"] == 3, h["lights_total"])
    check("lights_down is the live count", h["lights_down"] == 1, h["lights_down"])
    check("the audio source is carried through", h["audio_source"] == "Aux"
          and h["audio_inputs"] == 2, (h["audio_source"], h["audio_inputs"]))
    check("light_drops counts every drop this session", h["light_drops"] >= 3, h["light_drops"])

    print("the TONIGHT counts cannot be lost to the event ring or storm-collapsing")
    before = sl._TM_KIND_COUNT.get("HP-TEST", 0)
    for _ in range(5):
        sl._tm_event("HP-TEST", "x")            # default gap: collapses into one row
    rows = _events("HP-TEST")
    check("five events inside the gap are one row...", len(rows) == 1 and rows[0][5] == 5,
          [r[5] for r in rows])
    check("...and count as five", sl._TM_KIND_COUNT.get("HP-TEST", 0) - before == 5,
          sl._TM_KIND_COUNT.get("HP-TEST", 0) - before)

    print("restarts: the current start is not a restart")
    saved = sl._LAST_EXIT.get("restarts")
    try:
        sl._LAST_EXIT["restarts"] = 1
        check("one start in the window = 0 restarts", eng.health_summary()["restarts"] == 0)
        sl._LAST_EXIT["restarts"] = 3
        check("three starts = 2 restarts", eng.health_summary()["restarts"] == 2)
    finally:
        sl._LAST_EXIT["restarts"] = saved

    print("the shipping monitor still calls these (it is a closure; pinned by source)")
    mon = SRC.split("def start_health_monitor", 1)[1].split("threading.Thread(target=_monitor", 1)[0]
    drop_blk = mon.split("for i in confirmed - self.offline_indices:", 1)[-1].split(
        "recovered = self.offline_indices - confirmed", 1)[0]
    back_blk = mon.split("for i in recovered:", 1)[-1].split("if recovered:", 1)[0]
    check("the DROP branch calls _note_light_drop(i, cause, silent_s=…)",
          "self._note_light_drop(" in drop_blk and "i, cause," in drop_blk
          and "silent_s=" in drop_blk)
    sweep = mon.split("for i, ip in enumerate(self.light_map):", 1)[-1][:1400]
    check("...and the sweep stamps when it last heard each light",
          "self._light_heard_t[ip] = time.monotonic()" in SRC or "self._light_heard_t[ip] = now_m" in SRC)
    check("the RECOVER loop calls _note_light_back(i)", "self._note_light_back(i)" in back_blk)


def part_strips():
    print("strip re-syncs and re-arms reach the timeline")

    class _S(object):
        resync_strips = sl.SceneEngine.resync_strips
        _light_label = sl.SceneEngine._light_label
        light_map = ["192.168.68.60", "192.168.68.61"]

        def _armed_strip_ips(self):
            return list(self.light_map)

        def _strips_razer_exit(self, ip):
            pass
    n0 = len(_events("STRIP-RESYNC"))
    saved = sl._diag_record
    sl._diag_record = lambda *a, **k: None      # keep this out of bulb_diag.log
    try:
        n = _S().resync_strips()
    finally:
        sl._diag_record = saved
    rs = _events("STRIP-RESYNC")
    check("pressing Re-sync is one STRIP-RESYNC event", len(rs) == n0 + 1, "%d new" % (len(rs) - n0))
    check("...saying how many strips", rs and "2 strips" in rs[-1][3] and n == 2,
          repr(rs[-1][3] if rs else None))
    check("a strip is named by its grid number", _S()._light_label("192.168.68.61") == "Light 2")
    wd = SRC.split("def _strip_watchdog_loop", 1)[1].split("\n    def ", 1)[0]
    rearm = wd.split('_diag_record("REARM"', 1)[-1][:1200]
    check("the watchdog's REARM also emits STRIP-REARM", '_tm_event("STRIP-REARM"' in rearm)
    # Found by the full suite: with the event first, a fake engine with no _light_label made
    # the watchdog skip the re-arm itself. The strip must be re-armed whatever telemetry does.
    check("...only AFTER the strip is re-armed",
          '_tm_event("STRIP-REARM"' in rearm and "self._strip_worker_rearm(ip)" in rearm
          and rearm.index("self._strip_worker_rearm(ip)") < rearm.index('_tm_event("STRIP-REARM"'))


def part_audio_source():
    print("the audio source is published, and a change of it is recorded")
    tmp = tempfile.mkdtemp()
    snare = os.path.join(tmp, "dsp_snare")

    class _W(object):
        _publish_source = sl._AudioCaptureWorker._publish_source

        def __init__(self):
            self.shared = sl._AudioShared()
            self.snare_device = snare
    seen = []
    saved = sl._diag_record
    sl._diag_record = lambda kind, text, *a, **k: seen.append((kind, text))
    try:
        w = _W()
        w._publish_source(None)
        check("nothing at boot is not a loss", not seen, seen)
        w._publish_source(object())                 # the Ui24 consumer object
        check("the mixer reads as mixer", w.shared.source_kind == sl.AUDIO_SOURCE_DESK
              and sl.AUDIO_SOURCE_NAMES[w.shared.source_kind] == "Mixer")
        check("...and says so on the timeline",
              seen and seen[-1] == ("AUDIO-SOURCE", "listening to Mixer"), seen[-1:])
        n = len(seen)
        w._publish_source(object())
        check("reopening the same input says nothing", len(seen) == n, seen[n:])
        w._publish_source("/dev/dsp3")              # a dongle path: a string
        check("a dongle reads as Aux", w.shared.source_kind == sl.AUDIO_SOURCE_AUX)
        check("one dongle is 1 input", w.shared.source_ch == 1, w.shared.source_ch)
        open(snare, "w").close()
        w._publish_source("/dev/dsp3")
        check("both dongles are 2 inputs", w.shared.source_ch == 2, w.shared.source_ch)
        n = len(seen)
        w._publish_source(None)
        check("losing it is one AUDIO-GONE naming what was lost",
              seen[n:] == [("AUDIO-GONE", "lost the Aux input")], seen[n:])
        check("...and the source reads none", w.shared.source_kind == sl.AUDIO_SOURCE_NONE)
    finally:
        sl._diag_record = saved
    check("AUDIO-GONE and AUDIO-SOURCE cross to the timeline",
          "AUDIO-GONE" in sl._TM_AUDIO_EVENT_KINDS and "AUDIO-SOURCE" in sl._TM_AUDIO_EVENT_KINDS)
    run = SRC.split("    def _run(self):\n        gone_since = None", 1)[1][:400]
    check("_run publishes the source before the no-device branch",
          "self._publish_source(device)" in run
          and run.index("self._publish_source(device)") < run.index("if not device:"))

    class _D(object):
        source_name = sl.AudioTempoDetector.source_name
        source_inputs = sl.AudioTempoDetector.source_inputs

        def __init__(self, k):
            self.shared = sl._AudioShared()
            self.shared.source_kind = k
            self.shared.source_ch = 2
    check("the parent turns it back into a word",
          [_D(k).source_name for k in (0, 1, 2, 9)] == ["none", "Mixer", "Aux", "none"])


def part_names_and_durations():
    print("a light is named by its nickname AND its grid number")
    tmp = tempfile.mkdtemp()
    settings = os.path.join(tmp, "settings.json")
    with open(settings, "w") as f:
        json.dump({"sku_names": {"H619Z": "Pedalboard"}}, f)
    saved_path, saved_cache = sl.SETTINGS_PATH, list(sl._SKU_NAMES_CACHE)
    saved_scan = dict(sl._last_scan_devices)
    sl.SETTINGS_PATH = sl.Path(settings)       # never the live settings.json
    sl._SKU_NAMES_CACHE[:] = [None, {}]
    try:
        sl._last_scan_devices["192.168.68.54"] = "H619Z"
        sl._last_scan_devices["192.168.68.51"] = "H14A1"      # a model with no nickname
        eng = _Eng()
        check("nickname + number", eng._light_label("192.168.68.54") == "Pedalboard (Light 4)",
              repr(eng._light_label("192.168.68.54")))
        check("no nickname: just the number", eng._light_label("192.168.68.51") == "Light 1",
              repr(eng._light_label("192.168.68.51")))
        t = time.monotonic()
        eng._note_light_drop(3, "GONE-FROM-AP (left Wi-Fi)", now=t, silent_s=65.0)
        txt = _events("LIGHT-DROP")[-1][3]
        check("the drop line uses it", txt.startswith("Pedalboard (Light 4) dropped"), repr(txt))
        check("...and says how long the light had been silent", "(silent 1m 5s)" in txt, repr(txt))
        eng._note_light_back(3, now=t + 30.0)
        txt = _events("LIGHT-BACK")[-1][3]
        check("the back line uses it, with how long it was gone",
              txt == "Pedalboard (Light 4) back after 30s", repr(txt))
        eng._note_light_drop(3, "GONE-FROM-AP (left Wi-Fi)", now=t + 40.0)
        check("no silence known: no number made up",
              "silent" not in _events("LIGHT-DROP")[-1][3], _events("LIGHT-DROP")[-1][3])
        pl = eng.health_summary()["problem_lights"]
        check("PROBLEM LIGHTS carries the nickname", pl and pl[0].get("name") == "Pedalboard",
              [p.get("name") for p in pl])
        with open(settings, "w") as f:
            json.dump({"sku_names": {"H619Z": "Pedals"}}, f)
        os.utime(settings, (time.time() + 5, time.time() + 5))    # a new mtime, for certain
        check("renaming in Settings shows up without a restart",
              eng._light_label("192.168.68.54") == "Pedals (Light 4)",
              repr(eng._light_label("192.168.68.54")))
    finally:
        sl.SETTINGS_PATH = saved_path
        sl._SKU_NAMES_CACHE[:] = saved_cache
        sl._last_scan_devices.clear()
        sl._last_scan_devices.update(saved_scan)

    print("a strip re-arm says how long the strip was quiet")
    wd = SRC.split("def _strip_watchdog_loop", 1)[1].split("\n    def ", 1)[0]
    rearm = wd.split('_diag_record("REARM"', 1)[-1][:1400]
    check("the last answer is read BEFORE this answer overwrites it",
          "last_ok = self._strip_probe_ok_t.get(ip)" in wd
          and "self._strip_probe_ok_t[ip] = now_ok" in wd
          and wd.index("last_ok = self._strip_probe_ok_t.get(ip)")
          < wd.index("self._strip_probe_ok_t[ip] = now_ok"))
    check("...and the STRIP-REARM line carries now_ok - last_ok",
          "went quiet" in rearm and "now_ok - last_ok" in rearm, rearm[:300])

    print("sound falling behind says how much was skipped, all of it")
    # The kick loop's AUDIO-LAG (the snare's AUDIO-LAG-SNARE twin never reaches the panel).
    kick = SRC.split('_diag_record("AUDIO-LAG",\n', 2)[-1]
    lag = [SRC[:len(SRC) - len(kick)], kick.split('f"behind the room, dropped {', 1)[1]] \
        if 'f"behind the room, dropped {' in kick[:200] else []
    check("the line reports the sum since the last line, not the last drop",
          len(lag) == 2 and lag[1].startswith("lag_unlogged_s"), lag[1][:40] if len(lag) == 2 else "")
    body = lag[0].rsplit("lag_logged_t = time.time()", 1)[0][-600:] if len(lag) == 2 else ""
    check("...every drop adds to that sum", "lag_unlogged_s += gone_frames / capture_rate" in body)
    check("...and the sum restarts once logged",
          len(lag) == 2 and "lag_unlogged_s = 0.0" in lag[1][:400])

    print("sound input back: how long there was nothing to hear")
    seen = []
    saved = sl._diag_record
    sl._diag_record = lambda kind, text, *a, **k: seen.append((kind, text))

    class _W(object):
        _publish_source = sl._AudioCaptureWorker._publish_source

        def __init__(self):
            self.shared = sl._AudioShared()
            self.snare_device = "/nonexistent-snare"
    try:
        w = _W()
        w._publish_source(object())
        check("the first source at boot is not a comeback", seen[-1][1] == "listening to Mixer",
              seen[-1:])
        w._publish_source(None)
        w._source_gone_t -= 4.0                     # the mixer was unplugged 4 seconds ago
        w._publish_source("/dev/dsp3")
        check("coming back says how long it was gone",
              seen[-1] == ("AUDIO-SOURCE", "listening to USB Aux (1 inputs) — no sound for 4s"),
              seen[-1:])
        w._publish_source(object())
        check("a straight switch (no gap) says nothing about a gap", "no sound" not in seen[-1][1],
              seen[-1:])
    finally:
        sl._diag_record = saved

    print("a crashed sound helper says how long the sound was off")

    class _Dead(object):
        exitcode = -6

        def is_alive(self):
            return False

        def join(self, timeout=None):
            pass

    class _Up(_Dead):
        def start(self):
            pass

        def is_alive(self):
            return True
    det = sl.AudioTempoDetector.__new__(sl.AudioTempoDetector)
    det._proc = _Dead()
    det._restart_times = []
    det._shutting_down = False
    det.shared = det.cmd_q = det.diag_q = det.device = det.snare_device = None
    det._ui24_settings = lambda: {}
    now = [50000.0]
    real = (sl.time.time, sl._AUDIO_MP.Process, sl._crash_log)
    sl.time.time = lambda: now[0]
    sl._AUDIO_MP.Process = lambda *a, **k: _Up()
    sl._crash_log = lambda *a, **k: None
    try:
        det._last_restart_attempt = now[0] - 0.5    # inside the cooldown: noticed, held back
        det._watchdog()
        check("held back by the cooldown", isinstance(det._proc, _Dead))
        now[0] += 5.0
        det._watchdog()
        ev = _events("AUDIO-RESTART")
        txt = ev[-1][3] if ev else ""
        check("relaunched, saying the sound was off 5s (from when it was first seen dead)",
              isinstance(det._proc, _Up) and "restarted after 5s" in txt and "exit -6" in txt,
              repr(txt))
        det._watchdog()
        check("a healthy child clears the clock", det._dead_since is None, det._dead_since)
    finally:
        sl.time.time, sl._AUDIO_MP.Process, sl._crash_log = real
        try:
            del sl._AUDIO_MP.Process      # back to the class's own method
        except AttributeError:
            pass

    print("a program start says how long the rig was off")
    log = os.path.join(tmp, "crash.log")
    saved_log, saved_exit = sl.CRASH_LOG, dict(sl._LAST_EXIT)
    sl.CRASH_LOG = sl.Path(log)
    try:
        def _refresh(lines):
            with open(log, "w") as f:
                f.write("".join(l + "\n" for l in lines))
            sl._refresh_last_exit()
            return sl._LAST_EXIT.get("down_s")
        got = _refresh(["2026-09-23 19:00:00 STARTED pid=1",
                        "2026-09-23 20:10:00 restart button: exiting for supervisor restart (pid=1)",
                        "2026-09-23 20:10:18 STARTED pid=2"])
        check("a restart request then a start: off for the gap", got == 18.0, got)
        got = _refresh(["2026-09-23 19:00:00 STARTED pid=1",
                        "2026-09-23 19:30:00 strip worker 0 died — relaunching (death 1)",
                        "2026-09-23 20:10:18 STARTED pid=2"])
        check("a power cut (no exit record): no number made up", got is None, got)
    finally:
        sl.CRASH_LOG = saved_log
        sl._LAST_EXIT.clear()
        sl._LAST_EXIT.update(saved_exit)
    boot = SRC.split('_tm_event("BOOT",', 1)[1][:400]
    check("the BOOT line carries it", '_le["down_s"]' in boot and "off for" in boot)


def _get(path, timeout=3):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=timeout) as r:
        return json.loads(r.read())


def _start_server():
    proc = subprocess.Popen(
        [sys.executable, "-u", _PROG,
         "--sim", "4x15,8x1", "--port", str(PORT), "--strip-workers", "0"],
        cwd=os.path.dirname(_PROG), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(200):
        if proc.poll() is not None:
            raise SystemExit("server exited early:\n" + proc.stdout.read().decode("utf8", "replace"))
        try:
            _get("/state", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise SystemExit("server never answered /state on port %d" % PORT)


def part_server(proc):
    print("the real server carries the health block on /metrics")
    d = _get("/metrics")
    h = d.get("health") or {}
    want = {"audio_source", "audio_inputs", "lights_total", "lights_down", "restarts",
            "light_drops", "audio_losses", "strip_resyncs", "strip_rearms", "problem_lights",
            "strips", "cores"}
    check("every field the panel reads is there", want <= set(h), sorted(want - set(h)))
    check("...on the events-only call too", "health" in _get("/metrics?events=1"))
    check("12 simulated lights, none down", h.get("lights_total") == 12 and h.get("lights_down") == 0,
          (h.get("lights_total"), h.get("lights_down")))
    # Straight after boot no strip is streaming yet, and a re-sync of nothing rightly records
    # nothing — so press it once there is something to re-sync.
    n = 0
    for _ in range(40):
        req = urllib.request.Request("http://127.0.0.1:%d/strips/resync" % PORT, method="POST",
                                     data=b"")
        n = json.loads(urllib.request.urlopen(req, timeout=5).read()).get("n", 0)
        if n:
            break
        time.sleep(0.25)
    check("the sim has strips to re-sync", n > 0, "n=%d" % n)
    time.sleep(1.1)                                 # /metrics is cached for 1s
    d = _get("/metrics?events=1")
    check("pressing Re-sync shows up in TONIGHT", d["health"]["strip_resyncs"] == 1,
          d["health"]["strip_resyncs"])
    check("...and on the timeline", any(e[1] == "STRIP-RESYNC" for e in d["events"]))


_DOCTOR_CALLS = [0]
_DOCTOR_UPTIME = [None]    # set: pretend the server was just restarted, this many seconds ago


def _doctor(route):
    """Real /metrics, with a bad night painted onto it — the sim cannot drop a light.

    light_drops is the number of /metrics requests so far, so it rises on every 2s refresh —
    which is what proves the refresh (a delta response) carries the counts, not just the first
    load. Using the real server for that was fooled by its 5s cache of the full response."""
    r = route.fetch()
    d = r.json()
    if "now_rel" not in d:                    # /metrics?past=1 (earlier power-ons) is not a live reading: pass it through
        route.fulfill(response=r)
        return
    _DOCTOR_CALLS[0] += 1
    n = d["now_rel"] = d["now_rel"] + 1000.0
    d["health"].update({
        "audio_source": "Aux", "audio_inputs": 2, "lights_down": 1,
        "light_drops": _DOCTOR_CALLS[0],
        "problem_lights": [
            {"light": 7, "ip": "….54", "drops": 2, "down_s": 372, "last_t": n - 20,
             "cause": "left Wi-Fi", "down_now": True}]})
    d["events"] = [
        [n - 700, "LIGHT-DROP", 3, "Light 3 dropped — far away", 0, 1, 0],
        [n - 30, "LIGHT-DROP", 3, "Light 7 dropped — left Wi-Fi", 0, 1, 0],
        [n - 25, "AUDIO-GONE", 3, "lost the mixer input", 0, 1, 0],
        [n - 24, "ACT", 1, "/scene disco [x] 3ms", 0, 1, 0],
        # Logged on every capture open, i.e. every boot — calibration, not lag.
        [n - 23, "AUDIO-LAG", 3, "granule 0.016s (1 chunks, p20 of 60); dropping past 0.19s",
         0, 1, 0],
        [n - 22, "AUDIO-LAG", 3, "behind the room, dropped 0.40s since the last line "
         "(1.2s total over 3 events)", 0, 1, 0],
        [n - 21, "BOOT", 1, "started — off for 18s (prior exit: none recorded, restarts 2)",
         0, 1, 0],
    ] + [[n - 36 + k, "STRIP-REARM", 2, "Pedalboard (Light 4) went quiet for 6s — re-armed",
          0, 1, 0] for k in range(8)]
    d["events"].sort(key=lambda e: e[0])
    d["health"]["problem_lights"][0]["name"] = "Stage Ropes"
    if _DOCTOR_UPTIME[0] is not None:
        d["uptime_s"] = _DOCTOR_UPTIME[0]
    route.fulfill(status=200, content_type="application/json", body=json.dumps(d))


def part_layout():
    print("the panel at iPad size")
    try:
        from playwright.sync_api import sync_playwright
        from _hermetic import launch_browser
    except ImportError:
        check("playwright is installed", False, "pip install playwright && playwright install chromium")
        return
    with sync_playwright() as p:
        b = launch_browser(p)
        for w, hgt in ((1024, 768), (768, 1024)):
            tag = "%dx%d" % (w, hgt)
            pg = b.new_page(viewport={"width": w, "height": hgt})
            pg.goto("http://127.0.0.1:%d/" % PORT)
            pg.wait_for_timeout(600)
            pg.evaluate("openHealth()")
            pg.wait_for_timeout(1200)
            tiles = pg.locator(".health-tile")
            boxes = [tiles.nth(i).bounding_box() for i in range(tiles.count())]
            check("%s: five tiles (BPM added)" % tag, len(boxes) == 5, len(boxes))
            check("%s: all five on screen without scrolling" % tag,
                  boxes and all(bx and bx["y"] + bx["height"] <= hgt and bx["x"] + bx["width"] <= w
                                for bx in boxes), boxes)
            over = pg.evaluate("""() => {
                const i = document.querySelector('.health-inner');
                return [document.documentElement.scrollWidth - innerWidth,
                        i.scrollWidth - i.clientWidth]; }""")
            check("%s: nothing overflows sideways" % tag, over[0] <= 0 and over[1] <= 0, over)
            check("%s: PROBLEM LIGHTS absent on a good night" % tag,
                  not pg.locator("#health-problem").is_visible())
            pg.close()

        pg = b.new_page(viewport={"width": 1024, "height": 768})
        pg.route("**/metrics*", _doctor)
        pg.goto("http://127.0.0.1:%d/" % PORT)
        pg.wait_for_timeout(600)
        pg.evaluate("openHealth()")
        pg.wait_for_timeout(1200)
        check("PROBLEM LIGHTS appears when a light has dropped",
              pg.locator("#health-problem").is_visible()
              and "Light 7" in pg.inner_text("#health-problem"))
        check("...by its nickname and grid number",
              "Stage Ropes (Light 7)" in pg.inner_text("#health-problem"),
              repr(pg.inner_text("#health-problem")[:120]))
        check("no detail until you tap", not pg.locator("#health-detail").is_visible())
        before = pg.inner_text("#health-tally [data-group=lights]")
        pg.wait_for_timeout(2500)
        after = pg.inner_text("#health-tally [data-group=lights]")
        check("TONIGHT updates on the 2s refresh, not only on open", before != after,
              "%r -> %r" % (before, after))
        # Tap near the right-hand marks (n-30, n-25): ~0.3% of a 1000s-wide 'all' span.
        bx = pg.locator("#health-timeline").bounding_box()
        pg.mouse.click(bx["x"] + bx["width"] * (970.0 / 1000.0), bx["y"] + 20)
        pg.wait_for_timeout(300)
        det = pg.inner_text("#health-detail") if pg.locator("#health-detail").is_visible() else ""
        check("tapping opens a small window of detail", "Light 7 dropped" in det
              and "lost the mixer input" in det, repr(det[:120]))
        check("...only around the tap, not the whole night", "far away" not in det, repr(det[:200]))
        check("...and not the engineering events", "/scene" not in det, repr(det[:200]))
        check("real sound lag shows", det.count("Sound fell behind") == 1, repr(det[:300]))
        check("...saying how much sound was skipped", "skipped 0.4s of sound" in det,
              repr(det[:600]))
        check("every event in the window is listed, not the first six",
              det.count("went quiet for 6s") == 8 and "more in these" not in det,
              "%d re-arm rows" % det.count("went quiet for 6s"))
        check("a restart says how long the rig was off",
              "Program started — was off for 18s" in det, repr(det[:900]))
        check("...but the start-up calibration line does not", "granule" not in det
              and det.count("Sound fell behind") == 1, repr(det[:300]))
        n_all = pg.locator("#health-timeline line").count()
        pg.locator("#health-tally [data-group=audio]").click()
        pg.wait_for_timeout(200)
        n_audio = pg.locator("#health-timeline line").count()
        check("tapping a TONIGHT count narrows the timeline to it", 0 < n_audio < n_all,
              "%d marks -> %d" % (n_all, n_audio))
        pg.locator("[data-tile=sound]").click()
        pg.wait_for_timeout(200)
        check("tapping a tile opens its one chart", pg.locator("#health-spark svg").is_visible())
        ys = pg.eval_on_selector_all("#health-spark svg text", "els => els.map(e => e.textContent)")
        check("...with numbers up the side, in its unit", sum(1 for t in ys if t.endswith("s")
              and t[:-1].replace(".", "").isdigit()) >= 3, ys)
        check("...and clock times along the bottom", sum(1 for t in ys if t.count(":") >= 1) >= 3, ys)
        tl = pg.eval_on_selector_all("#health-timeline svg text", "els => els.map(e => e.textContent)")
        check("the timeline says what a mark's height means",
              {"problem", "warning", "info"} <= set(tl), tl)
        # Asked for from the rig: the buttons along the bottom like every other menu. With the
        # detail window and a chart open this panel is taller than the screen, so "at the bottom"
        # has to mean "on screen at the bottom", not "after everything, off the edge".
        cb = pg.locator(".health-actions button", has_text="Done").bounding_box()
        check("Done sits along the bottom edge", cb and 768 - 120 < cb["y"]
              and cb["y"] + cb["height"] <= 768, cb)
        # A short window, so the content is certainly taller than the panel.
        pg.set_viewport_size({"width": 1024, "height": 520})
        pg.wait_for_timeout(300)
        tall = pg.evaluate("(() => { const i = document.querySelector('.health-inner .panel-body');"
                           " return i.scrollHeight > i.clientHeight; })()")
        cb = pg.locator(".health-actions button", has_text="Done").bounding_box()
        check("...and stays on screen when the panel has to scroll",
              tall and cb and cb["y"] + cb["height"] <= 520 and cb["y"] > 520 - 120,
              "scrolls=%s done=%s" % (tall, cb))
        pg.set_viewport_size({"width": 1024, "height": 768})
        pg.wait_for_timeout(200)
        check("Restart and Re-sync live in the same bottom row",
              pg.locator(".health-actions #health-restart-btn").count() == 1
              and pg.locator(".health-actions #health-resync-btn").count() == 1)
        # Press and let go early: the fill must start moving (the hold is wired) and the
        # restart must NOT fire (the button stays enabled).
        rb = pg.locator("#health-restart-btn").bounding_box()
        pg.mouse.move(rb["x"] + 10, rb["y"] + 10)
        pg.mouse.down()
        pg.wait_for_timeout(600)
        fill = pg.evaluate("document.querySelector('#health-restart-btn .hold-fill')"
                           ".getBoundingClientRect().width")
        pg.mouse.up()
        check("the Restart hold is still wired", fill > 0, "fill %.1fpx after 0.6s" % fill)
        check("...and letting go early does not restart",
              not pg.evaluate("document.getElementById('health-restart-btn').disabled"))

        # A real restart, with the server's side faked: /restart is swallowed (it would kill
        # this test's server), and /metrics then reports a young process.
        pg.route("**/restart", lambda r: r.fulfill(status=200, body="{}"))
        label0 = pg.inner_text("#health-restart-btn .hold-label")
        pg.evaluate("restartServer()")
        pg.wait_for_timeout(2500)
        check("Restart says restarting… while the old server is still answering",
              pg.inner_text("#health-restart-btn .hold-label") == "restarting…"
              and pg.evaluate("document.getElementById('health-restart-btn').disabled"))
        _DOCTOR_UPTIME[0] = 0.5
        pg.wait_for_timeout(2500)
        check("...and goes back by itself once the new server answers",
              pg.inner_text("#health-restart-btn .hold-label") == label0
              and not pg.evaluate("document.getElementById('health-restart-btn').disabled"),
              repr(pg.inner_text("#health-restart-btn .hold-label")))
        _DOCTOR_UPTIME[0] = None
        b.close()


def main():
    part_events_and_tally()
    part_strips()
    part_audio_source()
    part_names_and_durations()
    proc = _start_server()
    try:
        part_server(proc)
        part_layout()
    finally:
        proc.kill()
        proc.wait()
    print("\n%s" % ("ALL PASS" if not FAILED else "FAILED: %d\n  %s" % (len(FAILED), "\n  ".join(FAILED))))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
