#!/bin/sh
# Run once on the router after first git clone/pull.
# Installs the auto-start service so the server comes up on every boot.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cp "$DIR/init.d/stage_lighting" /etc/init.d/stage_lighting
chmod +x /etc/init.d/stage_lighting
service stage_lighting enable
service stage_lighting start
echo "Stage lighting service installed and started."
echo "It will now auto-start on every router boot."
