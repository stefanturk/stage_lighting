#!/bin/bash
# Score the beat brain on Stage Lighting's test tracks (read only; the BPM is in each file name), clean and through a fake bad room.
cd "$(dirname "$0")" || exit 2
SL="${1:-$(cd ../.. && pwd)}"; T=$(mktemp -d) || exit 2; trap 'rm -rf "$T"' EXIT
c++ -std=c++11 -O2 -I../shared -o "$T/tb" test_beat.cpp ../shared/beat.cpp || exit 2
for f in "$SL"/*Test*at*.wav; do
  b=$(basename "$f" | sed -E 's/.* at ([0-9]+\.[0-9]+).*/\1/'); echo "$(basename "$f")"
  afconvert -f WAVE -d LEI16@16000 -c 1 "$f" "$T/a.wav" && tail -c +4097 "$T/a.wav" > "$T/a.raw" || exit 2
  "$T/tb" "$T/a.raw" "$b" clean; "$T/tb" "$T/a.raw" "$b" room
done
