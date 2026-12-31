# C++ parts

Optional. Stage Lighting runs without them, in Python, and does so by itself when they are not built.

- `strips.cpp`: the strip worker's maths (recipes, easing, Beat Light's flash, the packet). About ten times less processor time than the Python, same bytes on the wire.
- `shared/`: scenes, beat, tap tempo, Auto Dim, Auto Scene, map, swivels, fog, lasers and Govee in C++. The one and only copy. The DMX plug's firmware (the `dmx_wifi` repo) compiles these same files. Stage Lighting itself uses `beatlight` and `govee` so far; its scenes still run in Python.
- `tests/`: checks `shared/` against the real Python in `parts/`, on this computer, without any lights.
- `SCENE_SOURCES.md`: which Python each C++ scene comes from.

After a change in `shared/`, or to a scene in `parts/`:

1. `native/tests/run_tests.sh regen` (makes the answer files again from the Python, then runs every C++ test)
2. `native/tests/check_vectors.sh` (says which answer files are out of date)
3. `python3 hil/test_native_strips.py`
4. If the plug's repo is next door: `cd ../dmx_wifi/firmware_eval && .venv/bin/pio run -e ota`. It finds this folder by itself; `STAGE_LIGHTING` points it elsewhere.

What only the plug needs (its Wi-Fi, updates, mic chip, who is in charge) stays in `dmx_wifi`.

The main program uses it too: `sl_window` does the brightness maths of a whole strip for `_paint_field` (`hil/test_paint_field_parity.py`).

Build for the machine you are on: `python3 native/build.py` (needs a C++ compiler). Check: `python3 hil/test_native_strips.py`.
Off: `STAGE_NATIVE=0`, or delete `native/build`.

`deploy.sh` does not send this folder, so a rig keeps running the Python until the folder is copied there and built there.
