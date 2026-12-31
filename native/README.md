# C++ parts

Optional. Stage Lighting runs without them, in Python, and does so by itself when they are not built.

- `strips.cpp`: the strip worker's maths (recipes, easing, Beat Light's flash, the packet). About ten times less processor time than the Python, same bytes on the wire.
- `shared/`: copied from the DMX plug's repo (`dmx_wifi/firmware_eval/scenes`), so the plug and Stage Lighting run the same code. Do not edit here: change it there, then `python3 native/build.py --sync`.

The main program uses it too: `sl_window` does the brightness maths of a whole strip for `_paint_field` (`hil/test_paint_field_parity.py`).

Build for the machine you are on: `python3 native/build.py` (needs a C++ compiler). Check: `python3 hil/test_native_strips.py`.
Off: `STAGE_NATIVE=0`, or delete `native/build`.

`deploy.sh` does not send this folder, so a rig keeps running the Python until the folder is copied there and built there.
