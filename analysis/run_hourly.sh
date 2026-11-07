#!/bin/bash
# Hourly cron entry point: lock, then stems + features for the next undone songs. See pipeline.py.
BASE="$HOME/Music/Beat Thief Analysis"
LOCK="$BASE/.lock"
LOG="$BASE/logs/hourly.log"
mkdir -p "$BASE/logs"
if ! mkdir "$LOCK" 2>/dev/null; then
  if [ -n "$(find "$LOCK" -maxdepth 0 -mmin +90 2>/dev/null)" ]; then
    rmdir "$LOCK"; mkdir "$LOCK" || exit 0          # a lock older than 90 min is a dead run
  else
    echo "$(date '+%F %T') busy, skipped" >> "$LOG"; exit 0
  fi
fi
trap 'rmdir "$LOCK"' EXIT
export PATH="/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"
export PYTHONDONTWRITEBYTECODE=1
cd "$(dirname "$0")/.." || exit 1
echo "$(date '+%F %T') start" >> "$LOG"
caffeinate -i -s nice -n 10 /usr/bin/python3 analysis/pipeline.py --budget-min 45 >> "$LOG" 2>&1
echo "$(date '+%F %T') end" >> "$LOG"
