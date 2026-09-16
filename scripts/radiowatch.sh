#!/bin/sh
# radiowatch.sh — what the ROUTER's radio is doing, sampled from the Mac during a set.
#
# The app's own telemetry (GET /metrics: tx_blocked_pps, probe_ms, probe_miss_pct) measures the
# air from the Pi's end — how much the show wanted to send, and how long a reply takes to come
# back. It cannot see the one number that says WHY a reply was slow: how many times the AP had
# to put the same frame on the air before anybody caught it. That counter lives in the router's
# wifi driver and nowhere else.
#
# This stays a script rather than becoming part of the service on purpose:
#   - it needs the router's SSH password, which must never live in this repo;
#   - the service runs on the Pi, which has no wifi interface at all (lo and eth0 only), so it
#     has nothing to read even if it wanted to;
#   - polling the router costs router CPU, and the router is the box whose contention we are
#     trying to measure. An instrument that loads the thing it measures is the mistake this
#     codebase has already made twice (see the _diag_record 4Hz incident in stage_lighting.py).
#
# Output is TSV, one row per station per interval, with DELTAS — the raw counters are cumulative
# since the station associated, so the absolute values say nothing about what just happened.
#
#   time  mac  signal_dbm  tx_pkts  tx_retries  tx_failed  retry_pct
#
# retry_pct is the one to watch: retries as a share of packets sent to that station in the
# interval. A quiet channel sits in the low single digits. Climbing retry_pct alongside a rising
# probe_ms in /metrics is airtime contention, and is the evidence an airtime governor would need.
# High retry_pct on ONE station with the rest quiet is that light's own link (distance, a body in
# the way, a dying radio), not the channel.
#
# Usage:
#   SSHPASS='...' scripts/radiowatch.sh                  # 10s samples, until Ctrl-C
#   SSHPASS='...' scripts/radiowatch.sh 30 > radio.tsv   # 30s samples, to a file
#   ROUTER=192.168.68.56 SSHPASS='...' scripts/radiowatch.sh
#
# Needs sshpass (brew install hudochenkov/sshpass/sshpass), or set SSH_KEY=1 to use a key and
# skip the password entirely. The router only speaks RSA, hence the two algorithm flags.
set -eu

INTERVAL=${1:-10}
ROUTER=${ROUTER:-192.168.8.1}
IFACE=${IFACE:-wlan0}          # the 2.4GHz travel router AP; the lights are all on this one

SSH_OPTS="-o HostKeyAlgorithms=+ssh-rsa -o PubkeyAcceptedAlgorithms=+ssh-rsa"
SSH_OPTS="$SSH_OPTS -o StrictHostKeyChecking=no -o ConnectTimeout=5"

if [ "${SSH_KEY:-0}" = "1" ]; then
    RSH="ssh $SSH_OPTS"
else
    : "${SSHPASS:?set SSHPASS to the router password (it must not be stored in this repo)}"
    RSH="sshpass -e ssh $SSH_OPTS"
fi

# One round trip per sample, and the parsing happens here rather than on the router: busybox awk
# on a 4-core router under load is exactly the CPU we are trying not to spend.
sample() {
    $RSH "root@$ROUTER" "iw dev $IFACE station dump" 2>/dev/null
}

printf 'time\tmac\tsignal_dbm\ttx_pkts\ttx_retries\ttx_failed\tretry_pct\n'

STATE=$(mktemp)
NEXT=$(mktemp)
trap 'rm -f "$STATE" "$NEXT"' EXIT
: > "$STATE"

while :; do
    NOW=$(date +%H:%M:%S)
    sample | awk -v now="$NOW" -v statef="$STATE" -v nextf="$NEXT" '
        BEGIN {
            while ((getline line < statef) > 0) {
                split(line, f, "\t")
                prev_pkts[f[1]] = f[2]; prev_retry[f[1]] = f[3]; prev_fail[f[1]] = f[4]
            }
            close(statef)
        }
        /^Station/            { mac = $2 }
        /signal:/ && !/avg/   { sig[mac] = $2 }
        /tx packets:/         { pkts[mac] = $3 }
        /tx retries:/         { retry[mac] = $3 }
        /tx failed:/          { fail[mac] = $3 }
        END {
            for (m in pkts) {
                # A station that just associated has no previous sample; its first row would
                # otherwise report its entire association history as one interval.
                if (m in prev_pkts) {
                    dp = pkts[m] - prev_pkts[m]
                    dr = retry[m] - prev_retry[m]
                    df = fail[m] - prev_fail[m]
                    # A counter that went backwards means the station re-associated (they reset
                    # on association). That is itself worth seeing, so report it as such rather
                    # than printing a negative delta.
                    if (dp < 0 || dr < 0 || df < 0)
                        printf "%s\t%s\t%s\tREASSOCIATED\t-\t-\t-\n", now, m, sig[m]
                    else
                        printf "%s\t%s\t%s\t%d\t%d\t%d\t%.1f\n", now, m, sig[m], dp, dr, df,
                               (dp > 0 ? 100.0 * dr / dp : 0)
                }
                print m "\t" pkts[m] "\t" retry[m] "\t" fail[m] > nextf
            }
        }
    '
    mv "$NEXT" "$STATE"
    sleep "$INTERVAL"
done
