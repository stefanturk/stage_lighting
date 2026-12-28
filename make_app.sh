#!/bin/bash
# Build "Stage Lighting.app" - the double-clickable Mac app for the lighting server.
#
#   ./make_app.sh              -> builds into /Applications (or ~/Applications if that isn't writable)
#   ./make_app.sh /some/dir    -> builds somewhere else
#
# Mac only. The Pi keeps running the same code and never uses this. Steezy Studio runs this
# with PYTHON set to its own engine Python (which has numpy, sounddevice, pyserial, pywebview
# from requirements.txt).
#
# Like the other Studio apps, the bundle carries a COPY of the code and runs from inside itself:
# macOS blocks apps from reading ~/Desktop, ~/Documents and ~/Downloads, which is where this repo
# lives. Re-run this after changing any code. Settings, logs and history are written to
# ~/Library/Application Support/Stage Lighting (see mac/launcher.py), never into the bundle.
# secrets.local.json is NEVER copied in; if you need it, put it in that Application Support folder.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Shared build helpers (where apps go, icon making, sweeping old copies) live in Steezy Studio.
. "${STEEZY_BUILD:-$REPO/../steezy_studio/build}/lib.sh" 2>/dev/null || true
if declare -F steezy_dest >/dev/null; then DEST="$(steezy_dest "${1:-}")"
elif [ -n "${1:-}" ]; then DEST="$1"
elif [ -w /Applications ]; then DEST="/Applications"
else DEST="$HOME/Applications"; fi
APP="$DEST/Stage Lighting.app"
FINAL_APP="$APP"
APP="$DEST/.$(basename "$FINAL_APP").building"      # built beside, swapped in at the end
PYTHON="${PYTHON:-$(command -v python3)}"
ARCH="$("$PYTHON" -c 'import platform; print(platform.machine())')"

case "$DEST" in
    "$HOME"/Desktop/*|"$HOME"/Documents/*|"$HOME"/Downloads/*)
        echo "Refusing to build into $DEST - macOS blocks apps from reading" >&2
        echo "Desktop, Documents and Downloads, so the app couldn't start." >&2
        exit 1
        ;;
esac

mkdir -p "$DEST"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
RES="$APP/Contents/Resources"

# audio_map.py: the sound-card picker and the labels shared with Video Streamer (without it the Mac app never picks a card).
cp "$REPO/stage_lighting.py" "$REPO/strip_worker.py" "$REPO/ui24_audio.py" "$REPO/audio_map.py" "$RES/"
cp -R "$REPO/parts" "$RES/parts"
cp -R "$REPO/ui" "$RES/ui"
cp "$REPO/mac/launcher.py" "$RES/launcher.py"
cp "$REPO/mac/pi_watch.py" "$RES/pi_watch.py"
# The shared "your Pi or this Mac" start page, the same one Video Streamer opens with.
SHARED="${STEEZY_BUILD:-$REPO/../steezy_studio/build}/pi_or_mac.py"
[ -f "$SHARED" ] || { echo "Missing $SHARED (Steezy Studio's start page); the app can't open without it." >&2; exit 1; }
cp "$SHARED" "$RES/pi_or_mac.py"
find "$RES" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
# Belt and braces: never ship the secrets file or this machine's settings.
rm -f "$RES/secrets.local.json" "$RES/settings.json"

# The Dock icon from mac/logo.svg.
if declare -F steezy_icns >/dev/null; then
    steezy_icns "$REPO/mac/logo.svg" "$RES/Stage Lighting.icns" "$PYTHON" || true
else
    echo "Warning: Steezy Studio's build helpers weren't found next to this folder; no icon." >&2
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>Stage Lighting</string>
    <key>CFBundleDisplayName</key>
    <string>Stage Lighting</string>
    <key>CFBundleIdentifier</key>
    <string>com.stefan.stagelighting</string>
    <key>CFBundleVersion</key>
    <string>1.0</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>Stage Lighting</string>
    <key>CFBundleIconFile</key>
    <string>Stage Lighting</string>
    <key>LSUIElement</key>
    <false/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSMicrophoneUsageDescription</key>
    <string>Stage Lighting listens to the music (or your mixer) so the lights can follow the beat.</string>
    <key>NSAudioCaptureUsageDescription</key>
    <string>Stage Lighting listens to what this Mac is playing so the lights follow the music.</string>
    <key>NSLocalNetworkUsageDescription</key>
    <string>Stage Lighting talks to your lights on the local network.</string>
</dict>
</plist>
PLIST

# The app carries its own copy of the Python binary so macOS gives the microphone permission
# (and WebKit its audio) to this bundle rather than to a bare python. Same trick as Beat Thief.
LAUNCH_PY="$PYTHON"
PYHOME_LINE=""
BASE="$("$PYTHON" -c 'import sys; print(sys.base_prefix)' 2>/dev/null || true)"
if [ -n "$BASE" ]; then
    cp "$(/usr/bin/python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$PYTHON")" "$APP/Contents/MacOS/python" 2>/dev/null || true
    if PYTHONHOME="$BASE" "$APP/Contents/MacOS/python" -c 'import encodings, ssl, numpy' >/dev/null 2>&1; then
        LAUNCH_PY="\$HERE/python"
        PYHOME_LINE="export PYTHONHOME=\"$BASE\""
    else
        rm -f "$APP/Contents/MacOS/python"
    fi
fi

cat > "$APP/Contents/MacOS/Stage Lighting" <<LAUNCHER
#!/bin/bash
# Generated by make_app.sh - edit that, not this.
# Everything is logged, and any failure to start raises a dialog: silence is never an outcome.

LOG="\$HOME/Library/Logs/stage_lighting.log"
mkdir -p "\$(dirname "\$LOG")"
echo "--- \$(date) ---" >> "\$LOG"
START=\$(wc -c < "\$LOG" | tr -d ' ')    # only what THIS run printed may be shown in the dialog

export PATH="/opt/homebrew/bin:/usr/local/bin:\$PATH"
$PYHOME_LINE
HERE="\$(cd "\$(dirname "\$0")" && pwd)"
cd "\$HERE/../Resources" || exit 1
/usr/bin/arch -$ARCH "$LAUNCH_PY" -u launcher.py "\$@" >> "\$LOG" 2>&1
status=\$?

if [ \$status -ne 0 ]; then
    detail="\$(tail -c +\$((START + 1)) "\$LOG" | grep -v -i "leaked semaphore\|resource_tracker" | tail -n 3 | tr '"' "'")"
    [ -z "\$detail" ] && detail="It stopped at once (exit code \$status) without saying why."
    osascript -e "display dialog \"Stage Lighting could not start.

\$detail

Full log: \$LOG\" with title \"Stage Lighting\" buttons {\"OK\"} default button 1 with icon caution" >/dev/null 2>&1
fi

exit \$status
LAUNCHER

chmod +x "$APP/Contents/MacOS/Stage Lighting"
# "Computer output": the small helper that captures what this Mac plays (needs macOS 14.2+ and swiftc; skipped quietly without).
# Built BEFORE signing so the signature covers it. Info.plist above carries NSAudioCaptureUsageDescription for its permission prompt.
if declare -F steezy_build_tap >/dev/null; then steezy_build_tap "$APP"; fi
# Its own identity for the Local Network permission, not Steezy Studio's Python's (see mac/own_uuid.py). Before signing.
if [ -f "$APP/Contents/MacOS/python" ]; then
    /usr/bin/python3 "$REPO/mac/own_uuid.py" "$APP/Contents/MacOS/python" \
        "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist")" \
        || echo "Warning: the app shares a network identity with another Python; macOS may block it from your Pi." >&2
fi
# The Steezy Studio certificate when there is one, so macOS asks for the mic once, not after every rebuild.
if declare -F steezy_sign >/dev/null; then steezy_sign "$APP"; else codesign --force --deep --sign - "$APP" 2>/dev/null || true; fi

# Swap the finished app in with no gap (a Dock pin that looks while it's half-built shows a ?),
# then move any old copy's Dock pin across and remove it.
if declare -F steezy_install_app >/dev/null; then steezy_install_app "$APP" "$FINAL_APP"
else rm -rf "$FINAL_APP"; mv "$APP" "$FINAL_APP"; fi
APP="$FINAL_APP"
declare -F steezy_sweep_old_copy >/dev/null && steezy_sweep_old_copy "$DEST" "Stage Lighting"
echo "Built $APP"
echo "Double-click it, or drag it to your Dock. It starts for real; to try it with no lights, run"
echo "  \"$APP/Contents/MacOS/Stage Lighting\" --sim 4x15,1x1"
