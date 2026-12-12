#!/usr/bin/env python3
"""The Health panel's history survives a power-off, and the BPM tile draws it.

What the panel shows (its tile series, the timeline events, the TAP dots) is appended to
telemetry/<power-on>/ on the SD card and read back by GET /metrics?past=1 for the last 48h of
ON-time. The chart joins the power-ons edge to edge, with a dashed line at each join and no line
drawn across one.

Part one drives the writer and reader directly against a temp folder. Part two starts a --sim
server with STAGE_TELEMETRY_DIR pointing at two fake earlier power-ons, taps a tempo, and looks
at the BPM chart in WebKit (playwright), then stops the server and checks the flush on SIGTERM.

    python3 hil/test_metrics_history.py
"""
import array
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hermetic  # noqa: E402
_PROG = _hermetic.hermetic_copy()      # never this machine's own settings.json

sys.path.insert(0, ROOT)
import stage_lighting as sl                                        # noqa: E402

PORT = 9097
FAILED = []


def check(name, ok, detail=""):
    if not ok:
        FAILED.append(name)
    print("  %s  %-62s %s" % ("ok  " if ok else "FAIL", name, detail))


def _fake_session(root, start_ms, n, bpm, sample_s=1.0, taps=()):
    d = Path(root) / str(start_ms)
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"t0_wall": start_ms / 1000.0, "sample_s": sample_s,
                                             "series": list(sl.HIST_SERIES)}))
    # one value per series, by name, so a series added later (dmx_hz, 2026-12) cannot shift the rest
    vals = {"proc_cpu_pct": 20.0, "flush_hz": 40.0, "bridge_rtt_ms": -1.0, "bpm": bpm}
    rec = array.array('f', [vals.get(name, 0.0) for name in sl.HIST_SERIES]) * n
    (d / "samples.f32").write_bytes(rec.tobytes())
    (d / "events.jsonl").write_text(json.dumps([5.0, "BOOT", 1, "started", 0, 1, 0]) + "\n")
    (d / "taps.jsonl").write_text("".join(json.dumps(t) + "\n" for t in taps))
    return d


def _reset_hist():
    sl._HIST.update({"root": None, "dir": None, "seq": 0, "ev_last": None, "tap_last": None,
                     "err": None, "past_key": None, "past": None})


def part_writer():
    print("writing and reading back")
    tmp = Path(tempfile.mkdtemp())
    sl._TM = sl._SessionMetrics(600)
    _reset_hist()
    sl.HIST_FLUSH_S = 3600.0            # the test flushes by hand; the thread just sleeps
    sl._history_start(tmp)
    cur = sl._HIST["dir"]
    check("a folder for this power-on, with its meta", cur and (cur / "meta.json").exists())
    for i in range(30):
        sl._TM.add_sample({"bpm": 120.0 + i * 0.1, "proc_cpu_pct": 50.0})
    sl._tm_event("HIST-TEST", "one", gap=0)
    with sl._TM_LOCK:
        sl._TM_TAPS.append([12.0, 121.5])
    sl._history_flush()
    rec = 4 * len(sl.HIST_SERIES)
    check("30 samples on disk", (cur / "samples.f32").stat().st_size == 30 * rec,
          (cur / "samples.f32").stat().st_size)
    ev = (cur / "events.jsonl").read_text().splitlines()
    check("the event is on disk", any("HIST-TEST" in l for l in ev), ev[-1:] if ev else ev)
    check("the tap is on disk", (cur / "taps.jsonl").read_text().strip() == "[12.0, 121.5]")

    sl._history_flush()
    check("a flush with nothing new writes nothing",
          (cur / "samples.f32").stat().st_size == 30 * rec
          and len((cur / "events.jsonl").read_text().splitlines()) == len(ev)
          and len((cur / "taps.jsonl").read_text().splitlines()) == 1)
    for i in range(10):
        sl._TM.add_sample({"bpm": 130.0})
    sl._tm_event("HIST-TEST2", "two", gap=0)
    sl._history_flush()
    check("the next flush appends only what is new",
          (cur / "samples.f32").stat().st_size == 40 * rec
          and sum("HIST-TEST" in l for l in (cur / "events.jsonl").read_text().splitlines()) == 2)

    # A power cut mid-write: a torn record and a torn line.
    with open(cur / "samples.f32", "ab") as f:
        f.write(b"\x01\x02\x03")
    with open(cur / "events.jsonl", "a") as f:
        f.write('[99.0, "HALF')

    # The next power-on sees this one as past.
    _reset_hist()
    sl._HIST["root"] = tmp
    past = sl._history_past()
    check("read back as one past power-on", len(past) == 1, len(past))
    p = past[0] if past else {"series": {}, "events": [], "taps": [], "dur_s": 0}
    bpm = p["series"].get("bpm", [])
    check("the torn record is ignored: 40 samples", len(bpm) == 40 and p["dur_s"] == 40.0,
          (len(bpm), p["dur_s"]))
    check("bpm round-trips", bpm[:1] == [120.0] and bpm[-1] == 130.0, bpm[:2] + bpm[-1:])
    check("the torn event line is skipped, the good ones kept",
          [e[1] for e in p["events"] if e[1].startswith("HIST")] == ["HIST-TEST", "HIST-TEST2"])
    check("the tap comes back", p["taps"] == [[12.0, 121.5]], p["taps"])
    shutil.rmtree(tmp, ignore_errors=True)


def part_keep():
    print("keeping 48h of on-time")
    tmp = Path(tempfile.mkdtemp())
    h30 = 30 * 3600
    base = 1_700_000_000_000
    a = _fake_session(tmp, base, h30, 110.0)
    b = _fake_session(tmp, base + 200_000_000, h30, 120.0)
    c = _fake_session(tmp, base + 400_000_000, h30, 130.0)
    (tmp / "999").mkdir()                                  # no meta: a cut in its first instant
    sl._hist_prune(tmp)
    check("the oldest 30h power-on, beyond 48h, is deleted", not a.exists())
    check("the newest two are kept", b.exists() and c.exists())
    check("a folder with no meta is deleted", not (tmp / "999").exists())

    _reset_hist()
    sl._HIST["root"] = tmp
    past = sl._history_past(max_points=2000)
    check("both come back, oldest first",
          [round(x["t0_wall"]) for x in past] == [round(b.name and int(b.name) / 1000),
                                                  round(int(c.name) / 1000)])
    if len(past) == 2:
        kept_on = sum(x["dur_s"] - x["start_s"] for x in past)
        check("the older one is trimmed so the total is 48h less this power-on",
              past[0]["start_s"] > 0 and abs(kept_on - (sl.HIST_KEEP_S - sl._tm_rel())) < 5,
              (past[0]["start_s"], kept_on))
        pts = sum(len(x["series"]["bpm"]) for x in past)
        check("decimated together to about 2000 points", 1500 <= pts <= 2002, pts)
        check("...and each keeps its own tempo",
              set(past[0]["series"]["bpm"]) == {120.0} and set(past[1]["series"]["bpm"]) == {130.0})
    shutil.rmtree(tmp, ignore_errors=True)


def _get(path, timeout=5):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=timeout) as r:
        return json.loads(r.read())


def _post(path):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def part_server_and_chart():
    print("the real server, and the BPM chart in WebKit")
    tmp = Path(tempfile.mkdtemp())
    now_ms = int(time.time() * 1000)
    _fake_session(tmp, now_ms - 7_200_000, 600, 118.0, taps=[[100.0, 119.0]])
    _fake_session(tmp, now_ms - 3_600_000, 600, 126.0)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", STAGE_TELEMETRY_DIR=str(tmp))
    proc = subprocess.Popen(
        [sys.executable, "-u", _PROG,
         "--sim", "2x15,2x1", "--port", str(PORT), "--strip-workers", "0"],
        cwd=os.path.dirname(_PROG), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(200):
            if proc.poll() is not None:
                raise SystemExit("server exited early")
            try:
                _get("/state", timeout=1)
                break
            except Exception:
                time.sleep(0.1)
        for _ in range(6):
            _post("/tap")
            time.sleep(0.5)
        time.sleep(2.2)
        d = _get("/metrics")
        check("/metrics carries the bpm series", "bpm" in d["series"] and d["series"]["bpm"]
              and d["series"]["bpm"][-1] > 0, (d["series"].get("bpm") or [])[-3:])
        check("...and a dot per tap that set a tempo", len(d.get("taps", [])) >= 3,
              d.get("taps"))
        check("health carries the BPM tile's answer",
              d["health"].get("bpm", 0) > 0 and "tempo_source" in d["health"])
        past = _get("/metrics?past=1")["sessions"]
        check("/metrics?past=1 returns the two earlier power-ons", len(past) == 2, len(past))

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            check("playwright is installed", False, "pip install playwright && playwright install webkit")
            return
        with sync_playwright() as p:
            b = p.webkit.launch()
            pg = b.new_page(viewport={"width": 1024, "height": 768})
            pg.goto("http://127.0.0.1:%d/" % PORT)
            pg.wait_for_timeout(600)
            pg.evaluate("openHealth()")
            pg.wait_for_timeout(1500)
            names = pg.locator(".health-tile .t-name").all_inner_texts()
            # Tile order is the panel's own business and has moved since the BPM tile was added (now CPU, SOUND, BPM,
            # LIGHTS, STRIPS, [BRIDGE]); what this test needs is that the tile exists to be tapped.
            check("the BPM tile is on the panel", "BPM" in names, names)
            pg.locator('[data-tile="bpm"]').click()
            pg.wait_for_timeout(400)
            spark = pg.locator("#health-spark")
            cap = spark.locator(".health-cap").inner_text()
            check("the chart says what it is and counts the taps",
                  "tempo" in cap and "tap" in cap, cap)
            n_lines = spark.locator("polyline").count()
            check("one line per power-on, none across a join", n_lines == 3, n_lines)
            n_joins = spark.locator('line[stroke-dasharray="3 3"]').count()
            check("a dashed divider at each of the two joins", n_joins == 2, n_joins)
            n_dots = spark.locator("circle").count()
            check("tap dots: the old power-on's one plus tonight's", n_dots >= 4, n_dots)
            ticks = pg.evaluate("""() => [...document.querySelectorAll('#health-spark text')]
                                   .filter(t => t.getAttribute('x') === '30')
                                   .map(t => t.textContent)""")
            check("the axis hugs the tempo (not from 0)", "0" not in ticks, ticks)
            b.close()
    finally:
        proc.terminate()
        try:
            proc.wait(8)
        except Exception:
            proc.kill()
        cur = sorted((d for d in tmp.iterdir() if d.name.isdigit()), key=lambda d: int(d.name))[-1]
        sz = (cur / "samples.f32").stat().st_size if (cur / "samples.f32").exists() else 0
        check("a stop flushes this power-on to disk (no 60s wait)", sz > 0, sz)
        taps = (cur / "taps.jsonl").read_text().splitlines() if (cur / "taps.jsonl").exists() else []
        check("...including the taps", len(taps) >= 3, len(taps))
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    part_writer()
    part_keep()
    part_server_and_chart()
    print()
    print("FAILED: %s" % FAILED if FAILED else "all passed")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
