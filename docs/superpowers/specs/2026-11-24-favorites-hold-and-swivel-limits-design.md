# Favorites hold-to-try, and swivel left/right limits — design

Date: 2026-11-24. Size: two small changes. Tested in the simulator only (never the live rig).

## 1. Hold a scene in the Favorites window to try it

**Why:** with Favorites open, the owner wants to try a scene on the real lights without
disturbing the show much.

- A tap still adds or removes a favorite, as it does today.
- Holding a scene for 200 ms or more (`HOLD_THRESHOLD_MS`) snaps it in. Letting go puts back
  the scene and colour that were playing. This is the main board's hold-to-return,
  `attachHoldBehavior`, with the same colour memory.
- A hold never changes favorites.
- Holding the scene that's already playing does nothing, so the tap chase can't start from
  Favorites. *(my call)*
- In a paired button, each half holds its own scene, the same as on the board.
- The window stays open during a hold, and the favorite rings stay correct the whole time.
  The board's press highlight must not touch the Favorites grid: `.sb.active` means
  "favorited" there.

## 2. Swivel left/right limits

**Why:** a swivel against a wall shouldn't throw its beam onto the wall. The Disco Ball and
other spots aimed by hand point wherever they were calibrated.

**Menu.**
- Pointing → Lights gets two new targets in the target row, after Background:
  **Left limit** and **Right limit**. They work like every other target: pick the target,
  pick a swivel tab, and the pad aims that swivel live. Saving and Undo work the same way.
- Only the pan (the turn) is used. The lean only helps you see where the beam lands.
- Beside the pad, a **No limit** button removes that swivel's limit on that side. Undo of a
  first-ever set also goes back to "no limit".
- The target button shows the saved outline when any swivel has that limit, like the others.
- There is no Stationary tab on the limit targets.
- An unset limit shows the swivel at the audience direction ±90°, leaning 45°. *(my call)*

**Meaning.** A limit is a pan angle in the head's real frame, aim included: the same frame as
the saved spots.
- Moving a finger left on the pad raises pan degrees (`PT_PAN_SIGN = -1`). So the left limit
  is the top of the allowed pan range and the right limit is the bottom.
- If the two are set the wrong way round, they are swapped.
- With only one side set, the other side is the travel end (±`MAX_PAN_DEG`).
- Straight up is always allowed, because the squeeze never touches the lean.

**Squeeze (the owner's pick).**
- For each limited swivel and scene, take the pan range the scene's own move sweeps, [a, b].
- If [a, b] already sits inside the limits, the scene plays exactly as normal.
- Otherwise the move is scaled into the limits, so it still reaches the limit at its far end.
  It keeps the same timing, so it moves more slowly.
  - Target range = [max(a, R), min(b, L)].
  - If that is empty or narrower than 10° (the scene is mostly outside), the target is the
    whole range [R, L]. *(my call)*
  - pan' = lo + (pan − a)·(hi − lo)/(b − a), then clamped to [R, L] as a final guard.
- A mirrored pair stops matching when only one of the pair is limited. Accepted.
- A lean past upright on a limited swivel would face the opposite way. It is folded back
  (tilt → |tilt|), so a Rainbow-type swing bounces at upright instead of crossing toward the
  wall. *(my call)*

**What the squeeze applies to:** the scene's move and the Auto Dim wake-up X (rollout).
Glides between scenes start from where the head really is, so they stay inside the limits.

**Exempt, because they are aimed by hand:**
- the Pointing page and its targets;
- the Disco Ball switch and scene;
- mic lights;
- a finger held on the Map (the Stage spot);
- the pose audition (`pose_try`);
- the Audience, Stage and Background scenes on a swivel that has a saved spot for that scene.

## Approaches considered
- **Squeeze (picked):** keeps every move's shape and never sits still at a wall.
- **Stop at the edge:** turned down. The swivel looks stuck on big swings.
- **Go dark past the edge:** turned down. Spins blink.
- Limits as a separate "Limits" mode next to Lights/Lasers: turned down. Targets in the
  existing row keep the menu looking like the rest (the owner).

## Non-goals
- No tilt (up/down) limits for the swivels.
- No limits on the DMX Scorpion lasers; they already have Highest/Lowest.
- No deploy to the router as part of this. the owner deploys when he chooses.

## Left to the builder
- How the scene's pan range [a, b] is measured: sampling `_scene_pose` over several cycles,
  with state saved and restored, is the suggested way.
- How it is cached, and the refactor shape of `attachHoldBehavior`.
