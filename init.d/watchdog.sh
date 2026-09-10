#!/bin/sh
# Restart the show server if nothing is listening on 9000.
#
# WHY THIS EXISTS: procd will NOT respawn this service on this router. Measured 2026-09-09 --
# SIGKILL the main pid and the instance goes {"running": false} and stays there. procd_set_param
# respawn has no effect at all: the ubus instance dump carries no respawn key, with retry 0, 100
# or literal values. It is a vendor siflower build. Do not spend another evening on the init
# script -- test any change by SIGKILLing the pid and watching whether it comes back.
#
# The symptom this fixes: a /deploy restart occasionally leaves NOTHING running. The file is
# written, workers log "giving up: deploy restart", and no STARTED line ever follows. Three
# occurrences on 2026-09-09. With no respawn, that is a dead rig until someone SSHes in.
#
# Checks the PORT, not the process, on purpose: an orphaned audio-capture child still matches
# pgrep 'stage_lighting.py' long after the parent is gone, so a process check reports healthy
# while the stage is dark. The port is what the show actually depends on.
#
# touch /root/stage_lighting/wd.off to stand it down for maintenance.
[ -f /root/stage_lighting/wd.off ] && exit 0
netstat -ltn 2>/dev/null | grep -q ':9000 ' && exit 0
# Confirm over ~45s before acting. A DEPLOY legitimately leaves the port unbound for ~20s: the
# handler sleeps 1.5s, execv's, and the fresh interpreter takes ~18-22s to parse a 1.1MB source
# file on this CPU and bind. Acting inside that window would run `start` against a process that
# is already coming up and risk two instances fighting over port 9000 and the lights -- a worse
# failure than the one being fixed. 45s clears it with margin and still stays under the 1-minute
# cron period, so two watchdogs never overlap.
i=0
while [ $i -lt 9 ]; do
    sleep 5
    netstat -ltn 2>/dev/null | grep -q ':9000 ' && exit 0
    i=$((i+1))
done
logger -t stage_lighting_wd 'port 9000 not listening - starting service'
date '+%Y-%m-%d %H:%M:%S WATCHDOG restart: port 9000 was not listening' >> /root/stage_lighting/crash.log
/etc/init.d/stage_lighting start
