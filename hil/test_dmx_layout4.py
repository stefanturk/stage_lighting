#!/usr/bin/env python3
"""The layout-4 DMX address migration (2026-11-28): every light keeps its Map spot and saved
limits when the addresses move. Runs on a temp settings file, never the real one.

    PYTHONDONTWRITEBYTECODE=1 python3 hil/test_dmx_layout4.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-64s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def migrate(data):
    """Run the real migration on `data` in a temp file; (changed, result)."""
    real = sl.SETTINGS_PATH
    with tempfile.TemporaryDirectory() as tmp:
        sl.SETTINGS_PATH = Path(tmp) / "settings.json"
        sl.SETTINGS_PATH.write_text(json.dumps(data))
        try:
            changed = sl._migrate_dmx_layout()
            out = json.loads(sl.SETTINGS_PATH.read_text())
            again = sl._migrate_dmx_layout()
        finally:
            sl.SETTINGS_PATH = real
    return changed, again, out


def main():
    lights = {"head_spots": {"audience": {"10": [1.0, 2.0], "70": [3.0, 4.0]}},
              "spot_lights": {"disco": ["dmx:260", "10.0.0.5"]},
              "head_disco_off": [30]}
    s3 = {"dmx": {"layout": 3, "count": 2, "heads": {"count": 4}, "hex": {"count": 2},
                  "scorp": {"count": 2}, "amki": {"on": True}},
          "light_map": ["dmx:100", "10.0.0.5", "dmx:10", "dmx:85", "dmx:260", "dmx:400", "dmx:410",
                        "dmx:110", "dmx:70", "dmx:340"],
          "scorp_limits": {"400": [10, 20, 30], "410": [1, 2, 3]},
          "rooms": {"R": {"lights": json.loads(json.dumps(lights)),
                          "lasers": {"scorp_limits": {"410": [4, 5, 6]}}}},
          **json.loads(json.dumps(lights))}
    changed, again, out = migrate(s3)
    check("migrates once, then does nothing", changed and not again)
    check("layout is 4", out["dmx"]["layout"] == 4)
    # old 100,110 -> pars 10,20 | IP stays | head 10 -> 260 | amki 85 -> 420 | hex 260 -> 200
    # scorp 400,410 -> 380,390 | head 70 -> 320 | 7th hex slot (340) untouched
    check("light_map follows every light",
          out["light_map"] == ["dmx:10", "10.0.0.5", "dmx:260", "dmx:420", "dmx:200", "dmx:380",
                               "dmx:390", "dmx:20", "dmx:320", "dmx:340"], out["light_map"])
    check("swivel spots re-keyed", out["head_spots"] == {"audience": {"260": [1.0, 2.0],
                                                                    "320": [3.0, 4.0]}},
          out["head_spots"])
    check("Stationary ticks re-keyed (IPs untouched)",
          out["spot_lights"] == {"disco": ["dmx:200", "10.0.0.5"]}, out["spot_lights"])
    check("Disco-off ticks re-keyed", out["head_disco_off"] == [280], out["head_disco_off"])
    check("laser limits follow their laser (no swap)",
          out["scorp_limits"] == {"380": [10, 20, 30], "390": [1, 2, 3]}, out["scorp_limits"])
    r = out["rooms"]["R"]
    check("a saved Room is re-keyed too",
          r["lights"]["head_spots"]["audience"] == {"260": [1.0, 2.0], "320": [3.0, 4.0]}
          and r["lasers"]["scorp_limits"] == {"390": [4, 5, 6]}
          and r["lights"]["head_disco_off"] == [280], r)

    # an explicit old start is honoured as the OLD position, then dropped
    s = {"dmx": {"layout": 3, "start": 120, "heads": {"start": 10, "spacing": 20, "count": 1}},
         "light_map": ["dmx:120", "dmx:130"]}
    _, _, out = migrate(s)
    check("explicit par start moves, then is dropped",
          out["light_map"] == ["dmx:10", "dmx:20"] and "start" not in out["dmx"], out)

    # layout 1 and 2 go straight to 4
    _, _, out = migrate({"dmx": {"count": 2}, "light_map": ["dmx:10", "dmx:20", "dmx:300", "dmx:320"]})
    check("layout 1 (pars 10.., heads 300..) -> 4",
          out["light_map"] == ["dmx:10", "dmx:20", "dmx:260", "dmx:280"], out["light_map"])
    _, _, out = migrate({"dmx": {"layout": 2, "count": 2}, "light_map": ["dmx:110", "dmx:120", "dmx:10"]})
    check("layout 2 (pars 110.., heads 10..) -> 4",
          out["light_map"] == ["dmx:10", "dmx:20", "dmx:260"], out["light_map"])

    # counts clamp to layout 4's room
    _, _, out = migrate({"dmx": {"layout": 3, "hex": {"count": 8}}})
    check("6-Color count clamps to 6", out["dmx"]["hex"]["count"] == 6, out["dmx"])

    # the driver itself now sits on the new map, with no overlaps and nothing past 512
    d = sl.DmxOutput({"backend": "null", "count": 19, "heads": {"count": 4}, "hex": {"count": 6},
                      "scorp": {"count": 4}, "amki": {"on": True}})
    check("driver addresses", d.addresses()[:1] == ["dmx:10"] and d.head_starts == [260, 280, 300, 320]
          and d.hex_starts == [200, 210, 220, 230, 240, 250] and d.scorp_starts == [380, 390, 400, 410]
          and d.amki_start == 420, (d.head_starts, d.hex_starts, d.scorp_starts, d.amki_start))
    check("19 Fixed fit", d.max_count() == 19 and d.live_pars() == 19, d.max_count())
    spans = []
    for a in d.addresses():
        st = sl.dmx_start(a)
        w = (d.footprint if d.is_par(st) else d.head_footprint if d.is_head(st)
             else d.HEX_FOOTPRINT if d.is_hex(st) else d.SCORP_FOOTPRINT if d.is_scorp(st)
             else d.AMKI_FOOTPRINT)
        spans.append((st, st + w - 1))
    spans.sort()
    check("no two lights overlap", all(spans[i][1] < spans[i + 1][0] for i in range(len(spans) - 1)), spans)
    check("everything fits in 512", spans[-1][1] <= 512, spans[-1])
    print("FAILED: %s" % FAILED if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
