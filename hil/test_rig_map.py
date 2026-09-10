#!/usr/bin/env python3
"""/state must describe the rig's CONFIGURATION, not just count its lights.

A count cannot tell a real change from a cosmetic one: "4 strips of 15 plus 8 bulbs" and
"12 loose bulbs" are both `lights: 12`. On 2026-09-09 a 16 -> 12 change in that count sat on a
watch list for a session because nothing on the endpoint could say what had actually changed.

Also pins the two properties that make the field safe to publish at 30Hz:
  - it is cached against the map generation, so a poll that isn't the first after a remap is free
  - a remap invalidates that cache (the failure mode being a map field frozen at boot, which is
    strictly worse than no map field at all)

    python3 hil/test_rig_map.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import stage_lighting as sl                                        # noqa: E402


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %-3s %-58s %s" % ("ok" if ok else "FAIL", name, detail))

    virtual = sl.VirtualDriver(12)
    tap = sl.TapTempo()
    eng = sl.SceneEngine(virtual, None, tap)
    # The rig's real shape: four 15-segment strips then eight bulbs.
    eng.light_map = ["10.0.0.%d" % (i + 1) for i in range(12)]
    eng._seg_counts = {i: (15 if i < 4 else 1) for i in range(12)}
    eng._strip_indices = set(range(4))
    eng.row_layout = 1
    eng._build_slots()

    m = eng._rig_map()
    print("the shape of the rig is legible from the field alone")
    check("spec is in --sim syntax", m["spec"] == "4x15,8x1", repr(m["spec"]))
    check("strips counted", m["counts"]["strips"] == 4, str(m["counts"]))
    check("bulbs counted", m["counts"]["bulbs"] == 8)
    check("segments counted", m["counts"]["segments"] == 60)
    check("devices counted", m["counts"]["devices"] == 12)
    check("no empty cells on a full map", m["counts"]["empty"] == 0)
    check("slot total is the addressable grid", m["counts"]["slots"] == 68,
          "60 strip segments + 8 bulbs = %d" % m["counts"]["slots"])

    print("every mapped device is described individually")
    devs = {d["idx"]: d for d in m["devices"]}
    check("all 12 devices present", len(devs) == 12)
    check("device 0 is a 15-segment strip",
          devs[0]["kind"] == "strip" and devs[0]["segments"] == 15)
    check("device 11 is a bulb", devs[11]["kind"] == "bulb" and devs[11]["segments"] == 1)
    check("a strip carries its axis + direction",
          devs[0]["axis"] in ("h", "v") and devs[0]["direction"] in (1, -1))
    check("a strip says whether it is flipped", "flipped" in devs[0])
    check("a bulb carries no strip-only keys", "axis" not in devs[11])
    check("every device has a grid position",
          all("col" in d and "row" in d for d in m["devices"]))

    print("device IPs stay off the endpoint")
    check("no ip field anywhere in the map",
          not any("ip" in d for d in m["devices"]),
          "/state does not publish IPs today; this is not the place to start")

    print("it is cached against the map, so a 30Hz poll is free")
    first = eng._rig_map()
    check("the same object is served while the map holds", eng._rig_map() is first)
    check("...and it carries the generation it was built for", first["gen"] == eng._map_gen)

    print("a remap invalidates it")
    gen_before = eng._map_gen
    eng.light_map = ["10.0.0.%d" % (i + 1) for i in range(6)] + [None] * 6
    eng._seg_counts = {i: (15 if i < 2 else 1) for i in range(6)}
    eng._strip_indices = {0, 1}
    eng._build_slots()
    m2 = eng._rig_map()
    check("the generation moved", eng._map_gen > gen_before)
    check("a fresh object is built", m2 is not first)
    check("the new shape is reported", m2["spec"] == "2x15,4x1", repr(m2["spec"]))
    check("unmapped cells are counted as empty", m2["counts"]["empty"] == 6,
          str(m2["counts"]))

    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
