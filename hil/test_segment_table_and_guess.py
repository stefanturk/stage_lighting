#!/usr/bin/env python3
"""Segment counts without any Govee cloud or key (2026-12-07).

- Every SKU in this Mac's saved device list, plus the common strips, is in the built-in table.
- A SKU in neither the table nor the learned cache gets a guess, saved once so Devices can correct it.
- A count set in Devices wins over table and guess, and is never overwritten by a later guess.
- The program no longer reads a Govee key or calls the cloud.

    python3 hil/test_segment_table_and_guess.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402
from hil._src import stage_source                                  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-66s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


sl.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"
sl._engine_ref[0] = None

for sku, n in (("H61D3", 42), ("H618F", 45), ("H619Z", 12), ("H14A1", 1), ("H61A9", 42), ("H70A1", 20), ("H6810", 1)):
    check("table: %s = %d" % (sku, n), sl.device_segments(sku) == n, sl.device_segments(sku))

check("unknown model guesses", sl.device_segments("HZZZZ") == 1 and sl._guess_segments(["HZZZZ"]) == {"HZZZZ": sl.GUESS_SEGMENTS})
check("known models are not guessed", sl._guess_segments(["H61D3", ""]) == {})

sl._resolve_unknown_segments(["HZZZZ", "H61D3"])
for _ in range(50):
    if "HZZZZ" in sl.load_settings().get("sku_segments", {}):
        break
    time.sleep(0.05)
saved = sl.load_settings().get("sku_segments", {})
check("the guess is saved for the unknown model only", saved == {"HZZZZ": sl.GUESS_SEGMENTS}, saved)
check("device_segments now uses the saved guess", sl.device_segments("HZZZZ") == sl.GUESS_SEGMENTS)

sl.mutate_settings(lambda d: d.__setitem__("sku_segments", {**d.get("sku_segments", {}), "HZZZZ": 30}))   # what Devices does
check("a correction wins", sl.device_segments("HZZZZ") == 30)
sl._resolve_unknown_segments(["HZZZZ"])
time.sleep(0.3)
check("and a later resolve never overwrites it", sl.load_settings()["sku_segments"]["HZZZZ"] == 30)

src = stage_source()
check("no Govee key or cloud call left", not any(w in src for w in ("govee_api_key", "GOVEE_API_KEY", "openapi.api.govee", "Govee-API-Key", "_segments_from_cloud")))

print("\n%s" % ("ALL PASSED" if not FAILED else "FAILED: %d" % len(FAILED)))
sys.exit(1 if FAILED else 0)
