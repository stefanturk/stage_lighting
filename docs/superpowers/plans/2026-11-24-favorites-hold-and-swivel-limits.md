# Favorites hold-to-try and swivel limits — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Two changes.
- Holding a scene in the Favorites window plays it until release.
- Each DMX swivel can have left and right pan limits that scene moves are squeezed into.

**Architecture:**
- **Limits are stored as two new Pointing spots,** `limit_l` and `limit_r`, in `HeadMotion.spots`,
  so saving, `/state` and Undo come free.
- **The squeeze runs in `HeadMotion`'s per-head tick.**
  - It runs right after the scene pose is turned by the aim and centred on any saved spot,
    before the glide, rollout, Map hold and overrides.
  - It uses a cached per-scene, per-head pan range found by sampling `_scene_pose`.
- **The Favorites hold reuses `attachHoldBehavior`** through an options argument.

**Tech Stack:** Python. Parts are exec'd into one namespace; edit `parts/`, not the hub. Vanilla JS in `ui/index.html`. Tests are `hil/test_*.py` scripts with `check()`.

**Spec:** `docs/superpowers/specs/2026-11-24-favorites-hold-and-swivel-limits-design.md`

## Global Constraints
- Simulator only. Never POST to, deploy to, or SSH into the live rig or router.
- Edit `parts/NN_*.py`, never `stage_lighting.py`. Tests that read source use `hil/_src.py: stage_source()`.
- Hold threshold: `HOLD_THRESHOLD_MS = 200`. Minimum squeeze width: 10°. Travel: ±`MAX_PAN_DEG` (220).
- Left limit = upper pan bound, right limit = lower pan bound (`PT_PAN_SIGN = -1`). Swap if they are inverted.
- Commit only the files you changed. Sign every commit, run `git verify-commit HEAD`, and never push.
- Commit messages: user-facing part first, then technical. End with:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` and
  `Claude-Session: https://claude.ai/code/session_01HhNijYoQ6eLUvhRp1vwhgk`

## Review Focus
1. **A hold release must not also toggle the favorite.**
   - A `click` still fires after `pointerup`.
   - The Favorites buttons must stop using `onclick` for the tap.
   - Covered in Task 3's manual check, plus a source test that `favAttach` no longer sets `onclick`.
2. **A limited swivel under an override (Disco Ball, mic, Pointing) must go to its exact
   calibrated spot, unsqueezed.** Task 2 test `override_not_squeezed`.
3. **A scene that never crosses a limit must be bit-identical to today.** Task 1 test `inside_is_identity`; Task 2 test `unlimited_head_unchanged`.
4. **Measuring the range must not disturb the live move.**
   - Sampling `_scene_pose` changes `self._lap`, `self._lit_from` and `self.phase`.
   - Task 2 test `sampling_restores_state`: the pose right after sampling equals the pose
     with no sampling.
5. **Clearing a limit (No limit) and undoing a first set leave the head unlimited.** Task 2 test `clear_removes_limit`.

---

### Task 1: The squeeze math (pure functions)

**Files:**
- Modify: `parts/05_head_motion.py`, in `HeadMotion`, near `set_spot` (~line 763).
- Test: `hil/test_swivel_limits.py` (new; copy the header, `check` and `FAILED` pattern from `hil/test_disco_lights.py`).

**Interfaces:**
- Produces:
  - `HeadMotion.LIMIT_SPOTS = ("limit_l", "limit_r")`, also appended to `HeadMotion.SPOTS`.
  - `HeadMotion.LIMIT_MIN_W = 10.0`.
  - `HeadMotion._limits_of(self, start) -> tuple[float, float] | None`: (lo, hi) in degrees, or None when neither side is saved.
  - `HeadMotion._squeeze(a: float, b: float, lo: float, hi: float) -> callable(pan) -> pan`, a staticmethod. Includes the final clamp.

- [ ] **Step 1: Write failing tests** in `hil/test_swivel_limits.py`:
  - `inside_is_identity`: `_squeeze(-30, 40, -90, 90)` maps -30→-30, 0→0 and 40→40.
  - `one_side_reaches_limit`: `_squeeze(-200, 40, -90, 90)` maps -200→-90, 40→40 and -80→ -90 + 120·(130/240).
  - `both_sides`: `_squeeze(-220, 220, -60, 100)` maps -220→-60, 220→100 and 0→20.
  - `outside_uses_whole_range`: `_squeeze(120, 200, -90, 90)` maps 120→-90 and 200→90.
  - `zero_width_scene`: `_squeeze(150, 150, -90, 90)` clamps 150→90. No divide by zero.
  - `limits_of`:
    - `spots={"limit_l": {"70": [80, 45]}, "limit_r": {"70": [-50, 45]}}` gives (-50, 80).
    - Inverted values are swapped.
    - Only `limit_l` set gives (-220, 80).
    - Neither set gives None.
    - Build the object with `sl.HeadMotion.__new__(sl.HeadMotion)` and set `.spots`.
- [ ] **Step 2: Run** `python3 hil/test_swivel_limits.py`. It should fail with AttributeError.
- [ ] **Step 3: Implement** the three names above, following the spec formulas.
  - `_spot_default` for a limit spot returns `(aim + 90 for limit_l, aim − 90 for limit_r, 45.0)`.
- [ ] **Step 4: Run it again.** All checks pass.
- [ ] **Step 5: Commit** (`stage_lighting: swivel limits, the squeeze math`).

### Task 2: Apply the squeeze in the head tick, plus the endpoints

**Files:**
- Modify: `parts/05_head_motion.py`:
  - the per-head loop around lines 2190–2250;
  - `point_state` (~line 790).
- Modify: `parts/22_http_server.py`, in the `/heads` handler (~lines 1006–1050).
- Test: `hil/test_swivel_limits.py`.

**Interfaces:**
- Consumes: Task 1's `_limits_of` and `_squeeze`.
- Produces:
  - `HeadMotion._pan_range(self, start, k, n, side, d, now, beat_s, eng) -> tuple[float, float]`:
    - the scene pan range with aim and saved-spot centring included, and negative tilt folded;
    - samples 4 cycles × 200 steps, saving and restoring `phase`, `_lap` and `_lit_from`;
    - cached in `self._range_cache[(scene, start)]`, keyed with `(aim, spot value)`, and
      cleared on scene change and on any `set_spot`.
  - `HeadMotion.clear_spot(self, name, start)`: removes the saved entry and schedules the save.
  - `/heads` body `{"point_clear": {"spot", "head"}}`: calls `clear_spot`.
    `point_state()["saved"]` already reflects it.

- [ ] **Step 1: Write failing tests.** Use a simulated rig, copying `hil/test_dmx_output.py`'s
  setup so `HeadMotion` ticks against a fake `DmxOutput`. Read the written pan from `hm.pos[start]`.
  - `unlimited_head_unchanged`: a head with no limits gives the same `pos` as before the change
    in `mirror`, `rainbow` and `radar`. Record the pos sequence with limits disabled and compare.
  - `limited_spin_stays_inside`: with limits (-60, 100), every `pos` pan through 2 cycles of
    `mirror` lies in [-60, 100]. Both limits are reached to within 3°.
  - `fold_negative_tilt`: on a limited head in `rainbow`, tilt ≥ 0 throughout.
  - `override_not_squeezed`: with `disco` on and a saved `disco` spot at pan 150 outside the
    limits, the head ends at pan 150.
  - `saved_spot_scene_exempt`: in the `stage` scene with a saved `stage` spot, the pan matches
    the unlimited run.
  - `sampling_restores_state`: `_pan_range` called mid-scene doesn't change the next tick's pose.
  - `clear_removes_limit`: after `clear_spot("limit_l", start)`, `_limits_of` has no left side.
- [ ] **Step 2: Run them.** They should fail.
- [ ] **Step 3: Implement.**
  - In the loop, right after the saved-spot centring block, add the squeeze:
    if `_limits_of(start)` is set and the scene isn't an exempt saved-spot scene, fold the
    tilt, then `pan = squeeze(pan)`.
  - Apply the same mapping to the rollout target `rp` inside the rollout blend.
  - Overrides, the hand (Map) hold and `pose_try` come later in the loop and stay untouched.
  - Add `point_clear` to `/heads`.
  - `point_preview` already accepts anything in `SPOTS`.
- [ ] **Step 4: Run** `python3 hil/test_swivel_limits.py`, then `python3 hil/test_disco_lights.py` and `python3 hil/test_dmx_output.py`. All pass.
- [ ] **Step 5: Commit** (`stage_lighting: swivels squeeze their moves inside their left/right limits`).

### Task 3: The UI (Pointing targets, No limit, Favorites hold)

**Files:**
- Modify: `ui/index.html`:
  - `PT_SPOTS` (~line 7064);
  - `_renderPtRole` (~line 7193);
  - `pointUndo` (~line 7262);
  - `attachHoldBehavior` (~line 4778);
  - `buildFavoritesView` (~line 4115).
- Test: `hil/test_swivel_limits.py`, with source checks via `hil/_src.py`'s reader for the HTML.
  If it only covers Python, read `ui/index.html` directly.

**Interfaces:**
- Consumes: the `point_clear` body from Task 2.
- Produces: `attachHoldBehavior(btn, sceneName, opts = {})`, where `opts.onTap` replaces the
  tap branch, `opts.noTapChase` makes a hold on the playing scene do nothing, and `opts.board`
  (default true) limits the press highlight to the main board.

- [ ] **Step 1: Write failing source checks:**
  - `PT_SPOTS` contains `['limit_l', 'Left limit']` and `['limit_r', 'Right limit']` after `background`;
  - `buildFavoritesView`'s attach calls `attachHoldBehavior(` and doesn't set `onclick`.
- [ ] **Step 2: Run them.** They should fail.
- [ ] **Step 3: Implement.**
  - Add the two targets to `PT_SPOTS`. `PT_STAT_SPOTS` stays unchanged, so the limit targets
    get no Stationary tab.
  - In `_renderPtRole`, for a limit spot with a head picked, show a **No limit** button that
    posts `{point_clear: {spot, head}}`.
  - When recording undo for a limit spot that has no saved value, set `prev = null`.
    `pointUndo` posts `point_clear` for a null `prev`.
  - `attachHoldBehavior` gets `opts`:
    - the optimistic `.sb.active` highlight is scoped to the main board when `opts.board !== false`;
    - the tap branch calls `opts.onTap()` when it is given;
    - with `opts.noTapChase`, a hold on the playing scene skips `/tapchase`.
  - In `buildFavoritesView`, attach with
    `{ onTap: () => tapFavorite(fav, btn), noTapChase: true, board: false }`.
  - After a release, call `_updateFavoritesRings()` and `_applySceneVisibility()` so the rings
    stay right.
- [ ] **Step 4: Run** the source checks. They pass.
- [ ] **Step 5: Simulator check:**
  - Start `python3 stage_lighting.py --sim 4x15,1x1 --port 9099`, with the DMX swivels
    simulated the same way `hil/test_dmx_output.py` sets them up.
  - Open `http://127.0.0.1:9099` in the browser. Check:
    - (a) In Favorites, a tap toggles the ring.
    - (b) A hold changes `/state`'s `scene`, and releasing restores it. The rings don't change.
    - (c) In Pointing, Left limit and Right limit show and the pad moves the picked swivel.
      No limit clears it, and Undo of a first set clears it.
  - Take a screenshot of each.
- [ ] **Step 6: Commit** (`stage_lighting: hold a scene in Favorites to try it; Left/Right limit targets in Pointing`).

## Verification
- Run every `hil/test_*.py` that ran green before. Nothing new fails; report any failures as they are.
- No deploy. the owner tries the result on the rig when he chooses.
