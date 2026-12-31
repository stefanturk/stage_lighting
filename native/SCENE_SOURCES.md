# Where each C++ scene comes from

The scenes in `native/shared/` are C++ copies of the Python in `parts/`, used by the DMX plug (the `dmx_wifi` repo). For now the
Python is the answer key and the C++ must match it. This page says, per scene, which Python it copies and how well
the copy is guarded against drift. Moved here from the plug's repo 2026-12-31.

**To check:** `native/tests/check_vectors.sh` prints OK or stale per scene. **To fix a stale scene:**
`native/tests/run_tests.sh regen` (re-makes the vectors from Stage Lighting and runs the C++ tests). If a
test now fails, the plug drifted: change the C++ until it passes. If everything passes, the change did not touch
anything the plug copies.

## How a copy is made (three kinds)

- **EXEC'd (exact):** the generator slices the real Python function out of the Stage Lighting file and runs it. The
  vectors cannot disagree with Stage Lighting. Low risk.
- **TRANSCRIBED (drift risk):** the logic lives inside a method or closure that cannot be imported, so the generator
  has a hand-typed Python copy of it. If Stage Lighting changes, the transcription does not notice. **These are the
  drift risks.**
- **C++ only, no vectors:** nothing to compare.

## The strongest check: the real loops (2026-12-30)

`native/tests/real_scene.py` runs Stage Lighting's scene loops **untouched** on a fake clock and a made-up map.
`gen_real_vectors.py` records every light, `test_more.cpp` compares the C++ with it: 23 scenes, 7 maps each (1 to 4 rows, empty places),
no light wrong. Nothing is typed over by hand, so this has no drift risk: after a change in Stage Lighting run `run_tests.sh regen`.
Covered: Checkers, Disco, Layers, Split, Heartbeat, Core, Strobe, and all of `more.cpp` except Stage and Audience (a plain zone).
Not covered (still the older checks below): Ocean, Dim, All, Everywhere, the fades. Hollywood and Disco Ball light only the swivels, so they are checked there.

Swivels have their own: `gen_head_vectors.py` runs Stage Lighting's real `HeadMotion` and `DmxOutput`, `test_heads.cpp` compares every channel
(10 rigs, 3 of them with limits, saved spots and upside-down mounts, one with the 11-channel wheel mode, 32 scenes, the Disco Ball switch over many of them, no channel wrong) and checks that a color-wheel swivel's RESET channel is never touched.

Fog: `gen_fog_vectors.py` plays made-up evenings with the real `FogMachine` and `DmxOutput`, `test_fog.cpp` compares every answer and level.

Scorpions: `gen_scorp_vectors.py` runs the real `_tick_scorp` on 5 made-up stages, `test_scorp.cpp` compares every channel. The AMKI is part of `gen_head_vectors.py`.

Govee: `gen_govee_vectors.py` runs the real `GoveeDriver` and `StripDriver` with its packets caught before the network, `test_govee.cpp` compares every send and every silence.
`dmx_wifi/firmware_eval/test_govee.py` plays pretend bulbs on the Mac for a real plug.

## Per scene

| Plug scene (`scenes.cpp`) | Stage Lighting source | Copy kind |
|---|---|---|
| Ocean (`OceanState`) | `12_ocean_and_segments.py` module functions (`ocean_dark_centres`, `ocean_dark_mask`, `ocean_hue_at`, `ocean_ripple_span`, `OCEAN_*`); `16_engine_set_scene.py` `_wave`, `_slot_v` inside `_ocean_thread` | module functions EXEC'd; `_wave`, `_slot_v` TRANSCRIBED |
| Dim (`dim_step`) | `17_engine_brightness_crossfade.py` `DIM_*` constants, `_dim_gain`, `_dim_rgb`, `_dim_loop` (one steady dark level, red and deep blue boosted; was a pulse until Stage Lighting `10f6432`) | **EXEC'd (exact)**: the generator slices the constants and both functions out of the source; the C++ is checked against them |
| Checkers (`checkers_step`) | `17_engine_brightness_crossfade.py` `_checkers_loop`, `_faded_complement`; `14_engine_strips_field.py` | `_faded_complement` EXEC'd; loop TRANSCRIBED |
| Disco (`disco_step`) | `19_engine_core_siren.py` `_disco_loop`, `_disco_hue`, `_hue_gap`; `12_ocean_and_segments.py` `hue_add`; `21_scene_engine.py` `SPEED_DISCO`, `DENSITY_STEPS` | `_hue_gap`, `_disco_hue`, `hue_add` EXEC'd; loop and the two tables TRANSCRIBED |
| Strobe (`strobe_step`) | `19_engine_core_siren.py` `_strobe_loop`; `hue_add` | TRANSCRIBED |
| Layers (`layers_step`) | `18_engine_hb_pulse.py` `_layers_loop`, `_crossfade_rgb`; `19_engine_core_siren.py` `_hold_hue`; `hue_add` | TRANSCRIBED |
| Core (`core_step`) | `19_engine_core_siren.py` `_core_loop` (swell RISE 0.25, FALL 0.6) | TRANSCRIBED |
| Heartbeat (`heartbeat_step`) | `18_engine_hb_pulse.py` `_heartbeat_loop`; `17_engine_brightness_crossfade.py` `_hb_envelope` | TRANSCRIBED |
| Split (`split_step`) | `17_engine_brightness_crossfade.py` `_split_loop` | TRANSCRIBED |
| All (`all_color`) | `16_engine_set_scene.py` `_all_rgb` (held All lifts the brightest channel to 255) | **TRANSCRIBED, drift risk** (lives inside an engine method) |
| Everywhere (`everywhere_step`) | `16_engine_set_scene.py` everywhere-all-at-once block; `14_engine_strips_field.py` zones; constants `LOCATION_REST_MIN`, `EVERYWHERE_FLASH_S`, `SPEED_EVERYWHERE` | **TRANSCRIBED, drift risk**; the plug has no beat tracker, so its switch grid starts at scene start |
| Colour ease (`ColorEase`) | `21_scene_engine.py` `_live_color_eased` (smoothstep, 2.0 s in Dim/Heartbeat else 0.35 s) | **TRANSCRIBED, drift risk** |
| Scene fade (`SceneFade`) | `21_scene_engine.py` `_hsv_lerp_rgb`; `13_engine_glide_intro.py` `_crossfade_in`; `PULSE_ENTRY_FADE_S` in 17 | `_hsv_lerp_rgb` EXEC'd; the fade shape TRANSCRIBED |
| Drift knob (`DriftState`, `hue_shift`) | `hue_add` (12) is used by the generator; the knob's own timing is the plug's | C++ only, no vectors of its own |
| Speed tables | `21_scene_engine.py` class attributes `SPEED_*`, `DENSITY_STEPS` (`SPEED_PULSE` was removed with the Dim change) | **TRANSCRIBED numbers, drift risk** (typed into the generator and the C++) |
| Gamma (`gamma22`) | none (plug's own output table) | C++ only |

## What the check covers

`vectors.txt` records a hash of every Stage Lighting file a scene copies from (12, 14, 16, 17, 18, 19, 21);
`fade_vectors.txt` hashes 21; `wash_vectors.txt` hashes 16+14+21. Not hashed: `13_engine_glide_intro.py`
(`_crossfade_in`, the fade shape) and `strip_worker.py` (`BRI_REF_MIN`, an identity map). A change in a hashed file
makes `check_vectors.sh` say stale, but **stale does not mean the C++ is wrong**: the vectors come from the
generator, and a hand-typed (TRANSCRIBED) copy in the generator keeps agreeing with the old C++ until someone
updates it. When Dim changed (`10f6432`) the hashes went stale but every test still passed, until the generator's
Dim was switched to run the real source; only then did the C++ test fail. So after a stale report, read the
Stage Lighting diff for the scene, not just the hash.

## Worth doing

If these were standalone module-level functions, the plug's generator could EXEC them and the vectors would be
exact instead of hand-copied. Cheapest wins first:

1. `_all_rgb` (16:1284) and `_live_color_eased` (21:1749): both are small and pure (colour in, colour out).
2. The Dim loop's `MIN_V`/`MAX_V` and the Core `swell` rise/fall: named module constants instead of numbers inside
   `_pulse_loop` and `_core_loop`.
3. The speed and density tables (`SPEED_PULSE`, `SPEED_DISCO`, `SPEED_STROBE`, `SPEED_WAVE`, `SPEED_EVERYWHERE`,
   `DENSITY_STEPS`) are class attributes of the engine in `21_scene_engine.py` (lines about 134-184), so the
   generator types the numbers in by hand. Stage Lighting retunes these often (see the dated comments next to them).
   Moving them to module level would let the generator read them, and any retune would then show up as stale.
