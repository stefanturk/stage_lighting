#!/bin/bash
# Build and run the tests of ../shared on this computer (no lights, no hardware). They don't depend on each other, so they all run at the same time.
# `./run_tests.sh regen` also re-makes the vector files from the Stage Lighting Python first.
cd "$(dirname "$0")" || exit 2
if [ "$1" = regen ]; then
  python3 gen_vectors.py & a=$!; python3 gen_map_vectors.py & d=$!; python3 gen_fade_vectors.py & b=$!; python3 gen_wash_vectors.py & c=$!; python3 gen_beat_vectors.py & e=$!; python3 gen_look_vectors.py & g=$!; python3 gen_tap_vectors.py & h=$!; python3 gen_real_vectors.py & k=$!; python3 gen_strip_vectors.py & w=$!; python3 gen_head_vectors.py & m=$!; python3 gen_fog_vectors.py & q=$!; python3 gen_scorp_vectors.py & u=$!; python3 gen_govee_vectors.py & v=$!; python3 gen_hollywood_vectors.py & x=$!; python3 gen_mood_vectors.py & y=$!
  bad=0; for p in $a $b $c $d $e $g $h $k $m $q $u $v $w $x $y; do wait $p || bad=1; done
  [ $bad -eq 0 ] || exit 2
fi
T=$(mktemp -d "${TMPDIR:-/tmp}/sharedtests.XXXXXX") || exit 2
S=../shared; W="-std=c++11 -Wall -Wextra -I$S"
# one <name>[:tag] <argument> <compiler flags and files>: build and run test_<name>.cpp, keep its output and exit code
one() {
  local n=$1 arg=$2 f=${1%%:*}; shift 2
  { c++ $W "$@" -o "$T/$n" "test_$f.cpp" && "$T/$n" $arg; } > "$T/$n.log" 2>&1
  echo $? > "$T/$n.rc"
}
one scenes vectors.txt -O1 -ffp-contract=off $S/scenes.cpp &
one scenes:map map_vectors.txt -O1 -ffp-contract=off $S/scenes.cpp &
one fade fade_vectors.txt -O1 -ffp-contract=off $S/scenes.cpp &
one wash wash_vectors.txt -O1 -ffp-contract=off $S/scenes.cpp &
one output gamma_vectors.txt -O1 $S/scenes.cpp &
one config "" -O1 $S/config.cpp &
one autoscene "" -O1 &
one mood mood_vectors.txt -O1 $S/mood.cpp &
one beat self -O2 $S/beat.cpp &
one autodim "" -O1 $S/autodim.cpp &
one beatlight beat_vectors.txt -O1 -ffp-contract=off $S/beatlight.cpp &
one look look_vectors.txt -O1 -ffp-contract=off $S/look.cpp $S/scenes.cpp &
one tap tap_vectors.txt -O2 $S/tap.cpp $S/beat.cpp &
one touch "" -O1 -ffp-contract=off $S/touch.cpp $S/scenes.cpp &
one more real_vectors.txt -O1 -ffp-contract=off $S/more.cpp $S/look.cpp $S/scenes.cpp &
one more:strips strip_vectors.txt -O1 -ffp-contract=off $S/more.cpp $S/look.cpp $S/scenes.cpp &
one heads head_vectors.txt -O1 -ffp-contract=off $S/heads.cpp $S/amki.cpp $S/scorp.cpp $S/scenes.cpp &
one fog fog_vectors.txt -O1 -ffp-contract=off $S/fog.cpp $S/scenes.cpp &
one scorp scorp_vectors.txt -O1 -ffp-contract=off $S/scorp.cpp $S/rig.cpp $S/config.cpp $S/scenes.cpp &
one govee govee_vectors.txt -O1 -ffp-contract=off $S/govee.cpp &
one rig "" -O1 $S/rig.cpp $S/config.cpp &
one hollywood hollywood_vectors.txt -O1 $S/hollywood.cpp $S/presets.cpp $S/rig.cpp $S/config.cpp $S/scenes.cpp &
# the plug's float next to the Mac's double (test_single.cpp): every scene is built twice, then the scenes are shared out over six runs
single() {
  local l f D p=""
  for l in dbl single; do
    D="-DLANE=$l"; [ $l = single ] && D="$D -DPLUG_SINGLE -Dscenes=scenes_single"
    for f in $S/scenes.cpp $S/more.cpp $S/look.cpp $S/play.cpp single_lane.inc; do c++ $W -O2 $D -x c++ -c $f -o "$T/$l-$(basename $f).o" & p="$p $!"; done
  done
  for f in $p; do wait $f || return 1; done
  c++ $W -O2 test_single.cpp "$T"/dbl-*.o "$T"/single-*.o -o "$T/quick" || return 1
  p=""; for f in 0 1 2 3 4 5; do "$T/quick" $f 6 > "$T/quick$f.log" & p="$p $!"; done
  l=0; for f in $p; do wait $f || l=1; done
  cat "$T"/quick?.log; return $l
}
{ single > "$T/single.log" 2>&1; echo $? > "$T/single.rc"; } &
wait
rc=0
for n in scenes scenes:map fade wash output config autoscene mood beat autodim beatlight look tap touch more more:strips heads fog scorp govee rig hollywood single; do
  cat "$T/$n.log"
  r=$(cat "$T/$n.rc" 2>/dev/null || echo 99)
  [ "$r" = 0 ] || { echo "FAILED: $n (exit $r)"; rc=1; }
done
rm -rf "$T"
exit $rc
