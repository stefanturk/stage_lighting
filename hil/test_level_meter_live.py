#!/usr/bin/env python3
"""Main-page level meters: a blue-green "right now" bar drawn over the held peak.

User request 2026-09-23: show the instantaneous level as a blue-green bar under the green one, so
the green (the 3s peak hold) always pokes out past it unless the level right now IS the peak.

Starts a --sim server and drives the page in WebKit. The kick level is fed through the page's
real /state poll (intercepted, so the numbers are ours); the mic rows are driven through the same
update function the poll calls, since a mic row only shows once a slot is configured.

    python3 hil/test_level_meter_live.py
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _hermetic  # noqa: E402
_PROG = _hermetic.hermetic_copy()      # never this machine's own settings.json

PORT = 9099
FAILED = []
KICK = [0]          # the kick level the intercepted /state reports right now


def check(label, ok, detail=""):
    print("  %-4s %-62s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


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


def _state(route):
    resp = route.fetch()
    try:
        d = resp.json()
    except Exception:
        route.fulfill(response=resp)
        return
    d["audio_kick_level_raw"] = KICK[0]
    route.fulfill(status=200, content_type="application/json", body=json.dumps(d))


def _width_pct(pg, el_id):
    return pg.evaluate("parseFloat(document.getElementById(%r).style.width) || 0" % el_id)


def _pct(pg, raw):
    """What the page itself says a raw level is worth on its bar. The meters are on a dB scale since 2026-12-05 (the
    video app's), so 10000 is no longer "50%"; these checks are about live vs held, whatever the scale is."""
    return pg.evaluate("dbPct(%r)" % raw)


def _settle(pg, pred, timeout_ms=4000):
    t0 = time.time()
    while (time.time() - t0) * 1000 < timeout_ms:
        if pred():
            return True
        pg.wait_for_timeout(100)
    return pred()


def part_meters():
    try:
        from playwright.sync_api import sync_playwright
        from _hermetic import launch_browser
    except ImportError:
        check("playwright is installed", False, "pip install playwright && playwright install chromium")
        return
    with sync_playwright() as p:
        b = launch_browser(p)
        pg = b.new_page(viewport={"width": 1024, "height": 768})
        pg.route("**/state*", _state)
        pg.goto("http://127.0.0.1:%d/" % PORT)
        pg.wait_for_timeout(800)
        pg.evaluate("openAdmin()")           # the meters live on the Admin screen since 2026-10-01 (hidden elsewhere)
        pg.wait_for_timeout(200)

        print("every meter has a live bar")
        for pre in ("kick", "snare", "mic0", "mic7"):
            check("%s has a live bar" % pre,
                  pg.evaluate("!!document.getElementById('%s-level-live')" % pre))

        print("kick, fed through the real /state poll")
        KICK[0] = 10000                      # half scale
        ok = _settle(pg, lambda: abs(_width_pct(pg, "kick-level-live") - _pct(pg, 10000)) < 0.5)
        check("a loud hit: the live bar goes to it", ok, "%.1f%%" % _width_pct(pg, "kick-level-live"))
        check("...and the held bar is level with it (the live value IS the peak)",
              abs(_width_pct(pg, "kick-level-fill") - _pct(pg, 10000)) < 0.5,
              "%.1f%%" % _width_pct(pg, "kick-level-fill"))
        KICK[0] = 4000                       # quieter, inside the 3s hold
        ok = _settle(pg, lambda: abs(_width_pct(pg, "kick-level-live") - _pct(pg, 4000)) < 0.5)
        check("quieter: the live bar drops at once", ok, "%.1f%%" % _width_pct(pg, "kick-level-live"))
        check("...while the held peak stays up, poking out past it",
              abs(_width_pct(pg, "kick-level-fill") - _pct(pg, 10000)) < 0.5,
              "%.1f%%" % _width_pct(pg, "kick-level-fill"))
        live_box = pg.locator("#kick-level-live").bounding_box()
        fill_box = pg.locator("#kick-level-fill").bounding_box()
        check("...and the live bar is drawn ON TOP of the peak, not hidden behind it",
              pg.evaluate("""(() => {
                  const r = document.getElementById('kick-level-live').getBoundingClientRect();
                  const e = document.elementFromPoint(r.left + 2, r.top + r.height / 2);
                  return e && e.id === 'kick-level-live'; })()"""),
              "live %s fill %s" % (live_box and round(live_box["width"]),
                                   fill_box and round(fill_box["width"])))
        colour = pg.evaluate("getComputedStyle(document.getElementById('kick-level-live'))"
                             ".backgroundColor")
        check("the live bar is blue-green", colour == "rgb(43, 179, 160)", colour)

        print("mic rows: the held number and the live number are separate server values")
        # Through _updateMicMeters itself, with one slot configured -- in one evaluate, so the
        # next /state poll cannot overwrite the numbers before they are read.
        w = pg.evaluate("""(() => {
            micSlots = [{channel: 3, lights: [1], enabled: true}];
            micLevelRaw = [12000]; micLiveRaw = [2000]; micThreshold = [1000];
            _updateMicMeters();
            const pc = id => parseFloat(document.getElementById(id).style.width) || 0;
            return [pc('mic0-level-live'), pc('mic0-level-fill'),
                    document.getElementById('mic0-level-row').hidden]; })()""")
        check("the row for a configured slot is shown", w[2] is False, str(w))
        check("the live bar shows the fast number (mic_live_raw)", abs(w[0] - _pct(pg, 2000)) < 0.5,
              "%.1f%%" % w[0])
        check("the held bar shows the slow one (mic_level_raw)", abs(w[1] - _pct(pg, 12000)) < 0.5,
              "%.1f%%" % w[1])
        pg.evaluate("_levelPeak['mic1'] = undefined; _updateLevelMeterBar('mic1', 1000, 500, 3000)")
        check("the held bar is never shorter than the live one",
              _width_pct(pg, "mic1-level-fill") >= _width_pct(pg, "mic1-level-live") > 0,
              "fill %.1f%% live %.1f%%" % (_width_pct(pg, "mic1-level-fill"),
                                          _width_pct(pg, "mic1-level-live")))
        b.close()


def main():
    proc = _start_server()
    try:
        part_meters()
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
    print()
    print("FAILED: %s" % FAILED if FAILED else "all passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
