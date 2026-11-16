# Stage Lighting for Mac

A window around the same server the Pi runs. Installed by Steezy Studio (private tool) or by hand:

    ./make_app.sh            # builds "Stage Lighting.app" into /Applications

- **Real by default.** It finds Govee bulbs and drives a wired DMX box like the Pi does. Simulate on
  purpose with `"Stage Lighting.app/Contents/MacOS/Stage Lighting" --sim 4x15,1x1`.
- **Asks first if the Pi is running the lights** (host.local), because two senders fight.
- **Only this Mac, port 9100.** To let an iPad on the same wifi use it, create an empty file
  `~/Library/Application Support/Stage Lighting/lan_access` and reopen the app.
- **Data** (settings, crash log, history, `secrets.local.json` if you need it) lives in
  `~/Library/Application Support/Stage Lighting`, never in the app. Log: `~/Library/Logs/stage_lighting.log`.
- Nothing in `parts/` is Mac-specific: `mac/launcher.py` adjusts paths and port at start-up.
- Needs Python 3.12 or older (the server uses `audioop`, removed in 3.13). Packages: `requirements.txt`.
- Not tested with real bulbs/DMX/microphone yet; the first real launch will show the macOS microphone
  and local-network permission prompts.
