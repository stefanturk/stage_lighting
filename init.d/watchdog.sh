#!/bin/sh
# Restart the show server if nothing is listening on 9000 AND nobody else is already on it.
#
# WHY THIS EXISTS: a /deploy restart occasionally left NOTHING running -- file written, workers
# logged "giving up", no STARTED line ever followed. Three occurrences on 2026-09-09. This is the
# backstop that has caught every one of them unattended.
#
# Checks the PORT, not the process, on purpose: an orphaned audio-capture child carries a
# byte-identical cmdline and still matches a process grep long after the parent is gone, so a
# process check reports healthy while the stage is dark. The port is what the show depends on.
#
# =========================== READ THIS BEFORE CHANGING ANYTHING ===========================
# procd DOES respawn this service (re-measured 2026-09-10, correcting the note that used to sit
# here). Stand this script down with wd.off, SIGKILL the pid procd itself reports -- NOT the
# first process-grep match, that is the audio child and killing it proves nothing -- and a new
# pid is serving ~33s later. The instance reports {threshold 3600, timeout 5, retry 100}.
#
# So there are now TWO restarters, and on 2026-09-10 they raced and made things WORSE than the
# failure they exist to fix: a SIGKILL put the rig into a three-minute restart loop, two live
# instances, port never bound. Starting this program costs ~46MB (it compiles 1.16MB of source),
# so two overlapping starts starve each other, neither binds inside the old 45s confirm window,
# and the watchdog then started a third.
#
# The rule this script now follows: PROCD GOES FIRST. If any main process is alive, this script
# does nothing at all -- a cold start legitimately takes 20-35s and longer under memory pressure,
# and adding a second start is the one thing guaranteed to make it never finish. This only ever
# acts when NOTHING is running, which is exactly the case procd cannot help with (it will not
# respawn a service that was deliberately stopped, and it gave up entirely before today).
#
# The escape hatch is WEDGE_S: a process that has been alive but not listening for that long is
# not starting, it is stuck. Then it gets killed and procd is left to respawn it -- still not two
# starts at once.
# =========================================================================================
#
# touch /root/stage_lighting/wd.off to stand it down for maintenance.
DIR=/root/stage_lighting
LOCK=/tmp/stage_lighting_wd.lock
DOWN=/tmp/stage_lighting_wd.down     # epoch when the port was first seen down, for WEDGE_S
CONFIRM=22                            # x5s = ~110s. Longer than the old 45s because a cold start
                                      # plus procd's 5s respawn can exceed it; the lock below is
                                      # what stops overlapping cron ticks now, not the runtime.
WEDGE_S=420                           # alive but not listening this long = stuck, not starting

[ -f "$DIR/wd.off" ] && exit 0

# One watchdog at a time. The old script relied on finishing inside the 1-minute cron period;
# this one can run ~110s, so overlap has to be prevented explicitly. Stale-safe: a lock whose
# pid is gone is ignored.
if [ -f "$LOCK" ]; then
    lp=$(cat "$LOCK" 2>/dev/null)
    [ -n "$lp" ] && [ -d "/proc/$lp" ] && exit 0
fi
echo $$ > "$LOCK"
trap 'rm -f "$LOCK"' EXIT INT TERM

listening() { netstat -ltn 2>/dev/null | grep -q ':9000 '; }

# The MAIN pid as procd sees it, falling back to "python3 running our directory, parented by
# init" -- never the first grep match, for the audio-child reason above.
main_pid() {
    p=$(ubus call service list '{"name":"stage_lighting"}' 2>/dev/null |
        sed -n 's/.*"pid": \([0-9]*\).*/\1/p' | head -1)
    if [ -n "$p" ] && [ -d "/proc/$p" ]; then echo "$p"; return; fi
    for c in $(ps w 2>/dev/null | grep "[s]tage_lighting/" | grep -v strip_worker |
               grep -v watchdog | awk '{print $1}'); do
        [ -r "/proc/$c/stat" ] || continue
        [ "$(awk '{print $4}' "/proc/$c/stat")" = "1" ] && { echo "$c"; return; }
    done
}

listening && { rm -f "$DOWN"; exit 0; }

[ -f "$DOWN" ] || date +%s > "$DOWN"

i=0
while [ $i -lt $CONFIRM ]; do
    sleep 5
    listening && { rm -f "$DOWN"; exit 0; }
    i=$((i+1))
done

PID=$(main_pid)
if [ -n "$PID" ]; then
    since=$(cat "$DOWN" 2>/dev/null || date +%s)
    downfor=$(( $(date +%s) - since ))
    if [ "$downfor" -lt "$WEDGE_S" ]; then
        # Someone is already coming up. Standing down is the whole point of this branch.
        logger -t stage_lighting_wd "port down ${downfor}s but pid $PID is alive - leaving it to procd"
        exit 0
    fi
    logger -t stage_lighting_wd "pid $PID alive but not listening for ${downfor}s - wedged, killing it for procd"
    date "+%Y-%m-%d %H:%M:%S WATCHDOG: pid $PID wedged (${downfor}s not listening) - killed, procd to respawn" >> "$DIR/crash.log"
    kill -9 "$PID" 2>/dev/null
    rm -f "$DOWN"
    exit 0
fi

# Nothing is running at all. This is the case procd does not cover -- and the only case where
# starting a second instance is impossible by construction. Clear any orphaned strip workers
# first: they outlive their parent and would stream to strips the new instance also owns.
for w in $(ps w 2>/dev/null | grep "[s]trip_worker.py" | awk '{print $1}'); do
    kill -9 "$w" 2>/dev/null
done
logger -t stage_lighting_wd 'port 9000 not listening and nothing running - starting service'
date '+%Y-%m-%d %H:%M:%S WATCHDOG restart: port 9000 was not listening' >> "$DIR/crash.log"
rm -f "$DOWN"
/etc/init.d/stage_lighting start
