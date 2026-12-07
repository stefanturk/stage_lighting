#!/usr/bin/env python3
"""audio_map.py: the desk's channel labels the lights share with video_streamer (2026-12-02, step 1: read only).

The full tests live in video_streamer (vsapp/tests/test_audio_map.py). This one checks the things the lights depend on, and
that this copy is the same file as video_streamer's, so the two apps can never read the map differently.
Nothing in the lights imports audio_map yet.

No hardware needed.

    python3 hil/test_audio_map.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import audio_map as am                                               # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print("  %-4s %-58s %s" % ("ok" if ok else "FAIL", label, detail))
    if not ok:
        FAILED.append(label)


def main():
    print("a mixer never seen before (the Ui24's factory USB layout)")
    m = am.defaults()
    check("the stream is the main mix, 1+2", am.stream_channels(m) == [1, 2])
    check("the beat is the main mix, 1+2", am.beat_channels(m) == [1, 2])
    check("1+2 are Main L/R, 11 is Ch 1, no drums yet", am.name_of(m, 1) == "Main L" and am.name_of(m, 11) == "Ch 1"
          and not am.is_drum(m, 25))

    print("the shared file")
    d = tempfile.mkdtemp()
    p = os.path.join(d, "audio_map.json")
    check("no file: today's map, nothing wrong", am.load(p) == (am.defaults(), []))
    with open(p, "w") as f:
        json.dump({"roles": {"beat": [25, 26]}}, f)
    got, problems = am.load(p)
    check("kick/snare on 25+26 is read", got["roles"]["beat"] == [25, 26] and not problems)
    with open(p, "w") as f:
        f.write("{broken")
    got, problems = am.load(p)
    check("a broken file never stops the lights", got == am.defaults() and len(problems) == 1)

    print("one file in both apps")
    sibling = os.path.join(os.path.dirname(ROOT), "video_streamer", "vsapp", "audio_map.py")
    if os.path.exists(sibling):
        with open(os.path.join(ROOT, "audio_map.py"), "rb") as a, open(sibling, "rb") as b:
            check("same bytes as video_streamer/vsapp/audio_map.py", a.read() == b.read(),
                  "copy the newer one over the other")
    else:
        print("  skip no video_streamer checkout beside this one")

    print("PASS" if not FAILED else "FAIL: %s" % ", ".join(FAILED))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
