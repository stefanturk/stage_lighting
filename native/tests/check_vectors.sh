#!/bin/bash
# Is the C++ in ../shared still in step with the Python scenes in parts/?
#
# Each golden-vector file records a hash of the Python it was made from. This hashes the same files today and says, per
# scene, OK or stale. It changes nothing.
#
#   native/tests/check_vectors.sh      exit 0 = nothing stale, 1 = something is stale, 2 = cannot check
#
# "Stale" means the Python changed since the vectors were made. Run `native/tests/run_tests.sh regen`; if a C++ test then
# fails, the two have drifted and the C++ needs fixing. "Not hashed" means the scene also depends on a Python file whose
# hash is not recorded, so a change there would NOT show up here. See native/SCENE_SOURCES.md.
HERE="$(cd "$(dirname "$0")" && pwd)"
SCENES="$HERE"
SL="$(cd "$HERE/../.." && pwd)"
[ -d "$SL/parts" ] || { echo "cannot find $SL/parts"; exit 2; }
[ -f "$SCENES/vectors.txt" ] || { echo "cannot find $SCENES/vectors.txt"; exit 2; }

python3 -I - "$SL" "$SCENES" <<'PY'
import hashlib, os, subprocess, sys
SL, SC = sys.argv[1], sys.argv[2]
P = lambda f: os.path.join(SL, "parts", f)
def raw(f):  return open(P(f), "rb").read()
def text(f): return open(P(f)).read()

# --- what each vectors file recorded -------------------------------------------------------------
def head(name):
    return [l.rstrip("\n") for l in open(os.path.join(SC, name)) if l.startswith("#")]

recorded = {}   # (vectorfile, key) -> (recorded hash, hash today); key is a file name or a combined label
for l in head("vectors.txt"):
    p = l.split()
    if len(p) == 4 and p[1] == "sha1":                    # "# sha1 <file> <12 hex>"
        recorded[("vectors.txt", p[2])] = (p[3], hashlib.sha1(raw(p[2])).hexdigest()[:12])
for l in head("map_vectors.txt") if os.path.exists(os.path.join(SC, "map_vectors.txt")) else []:
    p = l.split()
    if len(p) == 4 and p[1] == "sha1":
        recorded[("map_vectors.txt", p[2])] = (p[3], hashlib.sha1(raw(p[2])).hexdigest()[:12])
for vf, l in [(v, l) for v in ("beat_vectors.txt", "look_vectors.txt", "tap_vectors.txt", "real_vectors.txt", "strip_vectors.txt", "head_vectors.txt", "fog_vectors.txt", "scorp_vectors.txt", "govee_vectors.txt", "hollywood_vectors.txt", "mood_vectors.txt") for l in head(v)]:
    p = l.split()
    if len(p) == 4 and p[1] == "sha1":
        q = P(p[2]) if os.path.exists(P(p[2])) else os.path.join(SL, p[2])      # strip_worker.py sits next to parts/
        recorded[(vf, p[2])] = (p[3], hashlib.sha1(open(q, "rb").read()).hexdigest()[:12])
for l in head("fade_vectors.txt"):
    if "src sha1" in l:                                   # whole text of 21_scene_engine.py
        recorded[("fade_vectors.txt", "21_scene_engine.py")] = (l.split()[-1], hashlib.sha1(text("21_scene_engine.py").encode()).hexdigest())
WASH = ["16_engine_set_scene.py", "14_engine_strips_field.py", "21_scene_engine.py"]
for l in head("wash_vectors.txt"):
    if "src sha1" in l:                                   # the three files joined, in this order
        recorded[("wash_vectors.txt", "+".join(WASH))] = (l.split()[-1], hashlib.sha1("".join(text(f) for f in WASH).encode()).hexdigest())

# --- scene -> vectors file -> Stage Lighting files it is made from (native/SCENE_SOURCES.md) -----------
O, S16, S17, S18, S19, S21, S14 = ("12_ocean_and_segments.py", "16_engine_set_scene.py", "17_engine_brightness_crossfade.py",
    "18_engine_hb_pulse.py", "19_engine_core_siren.py", "21_scene_engine.py", "14_engine_strips_field.py")
SCENES = [
    ("Ocean",        "vectors.txt",      [O, S16]),
    ("Dim",          "vectors.txt",      [S17]),
    ("Checkers",     "vectors.txt",      [S17, S14]),
    ("Disco",        "vectors.txt",      [S19, O, S21]),
    ("Strobe",       "vectors.txt",      [S19, O]),
    ("Layers",       "vectors.txt",      [S18, S19, O]),
    ("Core",         "vectors.txt",      [S19, O]),
    ("Heartbeat",    "vectors.txt",      [S18, S17]),
    ("Split",        "vectors.txt",      [S17]),
    ("All",          "wash_vectors.txt", ["+".join(WASH)]),
    ("Everywhere",   "wash_vectors.txt", ["+".join(WASH)]),
    ("Colour ease",  "wash_vectors.txt", ["+".join(WASH)]),
    ("Scene fade",   "fade_vectors.txt", [S21]),
    ("Beat Light",   "beat_vectors.txt", ["15_engine_color_pulse.py", S14, "strip_worker.py"]),
    ("Brightness",   "look_vectors.txt", [S16, S17]),
    ("Tap tempo",    "tap_vectors.txt",  ["01_tap_tempo.py"]),
    ("Map (all)",    "map_vectors.txt",  ["13_engine_glide_intro.py", S14, S17, S18, S19, S21]),
    ("Real loops",   "real_vectors.txt", [O, "13_engine_glide_intro.py", S14, S17, S18, S19, S21]),   # 23 scenes, nothing transcribed
    ("With strips",  "strip_vectors.txt", [O, "13_engine_glide_intro.py", S14, S16, S17, S18, S19, S21]),   # all 25, with LED strips in the rig
    ("Scorpions",    "scorp_vectors.txt", ["04_dmx_driver.py", "05_head_motion.py"]),
    ("Govee",        "govee_vectors.txt", ["06_govee.py", "strip_worker.py", O]),
    ("Hollywood",    "hollywood_vectors.txt", [S16, S17, S19]),   # with no swivels: whose turn it is; and the favorite presets
    ("Mood",         "mood_vectors.txt", ["21f_mood_vibe.py"]),
    ("Fog",          "fog_vectors.txt",  ["04_dmx_driver.py", "21g_fog.py"]),
    ("Swivels",      "head_vectors.txt", ["04_dmx_driver.py", "05_head_motion.py", S17, S19, S21]),
]

def dirty(f):
    try:
        out = subprocess.run(["git", "-C", SL, "status", "--porcelain", "--", "parts/" + f],
                             capture_output=True, text=True).stdout.strip()
        return bool(out)
    except Exception:
        return False

bad = 0
print("%-12s %-17s %s" % ("Scene", "Vectors", "Status"))
for name, vf, files in SCENES:
    stale, unhashed, ok = [], [], 0
    for f in files:
        rec = recorded.get((vf, f))
        if rec is None:
            unhashed.append(f)
        elif rec[0] != rec[1]:
            stale.append(f)
        else:
            ok += 1
    if stale:
        bad += 1
        note = "stale: " + ", ".join(stale) + " changed since the vectors were made"
        if any(dirty(x) for x in "+".join(stale).split("+")):
            note += " (uncommitted edits in Stage Lighting)"
    elif unhashed:
        note = "OK for the hashed file(s); NOT HASHED: " + ", ".join(unhashed) + " (a change there is invisible here)"
    else:
        note = "OK"
    print("%-12s %-17s %s" % (name, vf, note))
print()
print("stale scenes: %d. Gamma table: no Stage Lighting source (plug's own), not checked." % bad)
sys.exit(1 if bad else 0)
PY
