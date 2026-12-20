"""The Pi reads each strip's signal from the router's station table (4th section of the bridge poll)."""
import sys, os
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import importlib
sl = importlib.import_module("stage_lighting")
txt = "@@@\n@@@\n@@@\n98:17:3C:5C:DB:16  -31 dBm / -70 dBm (SNR 39)  0 ms ago\n\tRX: 72.2\n\n60:74:F4:B1:78:30  -45 dBm / -70 dBm (SNR 25)  0 ms ago\n"
r = sl.parse_router_bridge(txt)
print(r["stations"])
assert r["stations"] == {"98:17:3c:5c:db:16": 39, "60:74:f4:b1:78:30": 25}
assert sl.parse_router_bridge("")["stations"] == {}
class E: pass
e = E(); e._cached_ip_to_mac = {"1.1.1.1": "98:17:3c:5c:db:16"}; e.light_map = ["1.1.1.1", None]
e.signal_ema = {"aa:aa:aa:aa:aa:aa": 9}; e.SIGNAL_EMA_ALPHA = 0.3
sl.SceneEngine._ingest_router_stations(e, {"98:17:3c:5c:db:16": 39, "60:74:f4:b1:78:30": 25})
print(e.signal_ema); assert e.signal_ema == {"98:17:3c:5c:db:16": 39}
sl.SceneEngine._ingest_router_stations(e, {"98:17:3c:5c:db:16": 29})
assert abs(e.signal_ema["98:17:3c:5c:db:16"] - 36) < 1e-6
print("PASS")
