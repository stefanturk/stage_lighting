#!/bin/bash
# The Pi's still-colour test (pi_dmx_diag.sh B/D/E), run from the MAC with the USB-DMX cable
# plugged into the Mac instead of the Pi. Same cable, same pars, same chain: if the pars are
# solid here and flash from the Pi, the Pi end is the problem; if they flash here too, it's
# the cable run or the fixtures. Needs no wifi. Make sure no lighting program runs on the Mac.
#
#   scripts/mac_dmx_still.sh
set -u
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"
mkdir -p ~/Desktop/pi_offline
LOG=~/Desktop/pi_offline/mac_dmx_still_$(date +%Y%m%d_%H%M%S).txt
say() { echo "$@" | tee -a "$LOG"; }
ask() { local a; read -r -p "$1 " a; echo "$1 $a" >> "$LOG"; }
if pgrep -f '(run|stage_lighting)[.]py' >/dev/null; then
  echo "A lighting program is running on this Mac and would fight over the cable. Quit it first."; exit 1
fi
PORT="$(ls /dev/cu.usbserial-* 2>/dev/null | head -1)"
[ -n "$PORT" ] || { echo "No USB-DMX cable on this Mac (/dev/cu.usbserial-*). Plug it in."; exit 1; }
say "== Mac still-colour test $(date), port $PORT"
for mode in ioctl long baud; do
  echo
  read -r -p "Test '$mode': press Enter, then count flashes for 10 seconds... " _
  say "== $mode"
  python3 -c '
import sys, time
f = bytearray(512)
for s in range(10, 70, 10):
    f[s-1:s+3] = bytes([255, 255, 180, 120])
sys.stdout.buffer.write(bytes(f)); sys.stdout.flush(); time.sleep(10)' | python3 -u dmx_wire.py "$PORT" 20 $mode 2>&1 | tee -a "$LOG"
  echo "STOP counting"
  ask "$mode: how many flashes?"
done
say "Saved: $LOG"
