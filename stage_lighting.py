#!/usr/bin/env python3
"""
Stage Lighting Controller

Sim mode (default):  python3 stage_lighting.py
Real bulbs:          python3 stage_lighting.py --bulbs 192.168.68.62,192.168.68.x
"""

import argparse
import array
import bisect
import audioop
import colorsys
import ctypes
import errno
import glob
import hmac
import ipaddress
import itertools
import json
import math
import multiprocessing
import operator
import os
import queue
import random
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import traceback
import time

import ui24_audio   # stdlib-only at import time; numpy/sounddevice load lazily in open()
import urllib.parse
from multiprocessing import sharedctypes as mp_sharedctypes
try:
    import webbrowser
except ImportError:
    webbrowser = None
try:
    import ossaudiodev   # Linux-only stdlib OSS capture — the router's vendor package feed has
except ImportError:      # no arecord/alsa-utils build for its target, so audio capture goes
    ossaudiodev = None   # straight through /dev/dsp instead of shelling out. Absent on macOS.
import socketserver
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# The strip wire path lives in its own module so a strip worker can be a 6.6MB process instead
# of a 28MB one — see strip_worker.py's header for the measurements and why that gap decides
# the whole design. The dependency points this way (we import it, never the reverse) precisely
# so the worker never drags this file in.
#
# Immutable things are imported by name; the module is ALSO kept as `sw` because its mutable
# globals (_SIM_WIRE, _SIM_IPS, _TX_STRIP_FRAMES) must be read through it — a `from … import`
# of those would bind a snapshot that never sees a later write.
import strip_worker as sw
# _STRIP_CTL_N and _strip_worker_slew are re-exported rather than used here directly: the
# parity and handoff tests reach for them through this module alongside the rest of the set,
# and splitting the set across two import paths is how a test ends up checking one file's
# constants against the other file's code.
from strip_worker import (STRIP_MAX_DEVICES, STRIP_MAX_SEGS, STRIP_MAX_WORKERS,
                          _STRIP_CTL_N, _STRIP_STAT_N, StripBus, StripDriver,
                          _pulse_blend, _pulse_flash, _pulse_peak, _sendto_safe,
                          _strip_worker_slew)



# ── Part files ─────────────────────────────────────────────────────────────────
# The program lives in parts/NN_name.py, run in order INTO THIS MODULE'S NAMESPACE (not imported as
# separate modules). That is deliberate: the code rebinds module globals at runtime
# (`global _last_scan_devices`, `_TM`, the audio child's `_diag_record`) and tests read and patch
# `stage_lighting.X`; real modules would leave stale copies of those names in every importer.
# Order matters exactly as it did in the single file: a part may only use, at import time, names
# defined above it. To read a function: grep the parts/ directory.
_HUB_PARTS = (
    "01_tap_tempo",
    "02_audio_dsp",
    "02b_aux_stereo",
    "03_audio_capture",
    "04_dmx_driver",
    "05_head_motion",
    "06_govee",
    "07_strip_workers",
    "08_bulb_forensics",
    "09_metrics_and_sampler",
    "10_history_and_bridge",
    "11_supervision_and_settings",
    "12_ocean_and_segments",
    "13_engine_glide_intro",
    "14_engine_strips_field",
    "15_engine_color_pulse",
    "16_engine_set_scene",
    "17_engine_brightness_crossfade",
    "18_engine_hb_pulse",
    "19_engine_core_siren",
    "20_engine_mapping_remap",
    "21_scene_engine",
    "21b_rooms",
    "21c_audio_map",
    "21d_sound_cards",
    "21e_follow_calibrate",
    "21f_mood_vibe",
    "21g_fog",
    "22_http_server",
    "23_main_entry",
)
_hub_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "parts")
# SourceFileLoader.get_code() is the import system's own cached-bytecode path: it reads
# parts/__pycache__/*.pyc when the source's mtime+size still match and writes one when they don't
# (and sys.dont_write_bytecode is False, which run.py sets). A bare exec(compile(...)) would
# recompile ~1.2MB of source on every start AND every audio-child respawn.
from importlib.machinery import SourceFileLoader as _HubLoader
for _hub_part in _HUB_PARTS:
    _hub_path = os.path.join(_hub_dir, _hub_part + ".py")
    _hub_name = "stage_lighting_part_" + _hub_part
    exec(_HubLoader(_hub_name, _hub_path).get_code(_hub_name), globals())
del _hub_dir, _hub_part, _hub_path, _hub_name, _HubLoader


if __name__ == "__main__":
    main()
