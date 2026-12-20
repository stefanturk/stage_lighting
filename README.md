# Stage Lighting

Runs a small stage-lighting rig from music: it listens to the sound, finds the beat, and drives
Govee bulbs, DMX pars, moving heads and lasers. It runs on a Raspberry Pi (the usual setup) or on a Mac.
You control it from a web page (phone, iPad or computer on the same network).

- **DMX out:** a wired USB-DMX cable, the wireless DMX plug (Art-Net over Wi-Fi), or both at once.
  Every output gets the same frame; unplug one and the others keep going.
- **Mac app:** `./make_app.sh` builds "Stage Lighting.app" (see `mac/README.md`). Steezy Studio can install it for you.
- **Pi:** `setup.sh` installs the service; `deploy.sh` and `scripts/pideploy.sh` push changes.
- **Tests:** `hil/run_all.sh` (hardware-free simulation tests) and `python3 -m pytest mac`.

Needs Python 3.12 or older (the server uses `audioop`). Packages for the Mac app: `requirements.txt`.

Made for one person's rig and shared as is: expect rough edges, and read the code before pointing it at your own lights.

Licensed under the MIT License (see `LICENSE`).
