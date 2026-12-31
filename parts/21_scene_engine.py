# ── Scene Engine ──────────────────────────────────────────────────────────────

# Named stage rows, ordered BACK → FRONT (low light-index = backmost row, matching the
# historical n//2 front/back split). The two middle slots are the original 2-row "Stage";
# Background extends behind it and Audience in front. A row layout selects a contiguous subset:
#   1 → single row · 2 → [Stage Back, Stage Front] · 3-Background → [Background, Stage Back,
#   Stage Front] · 3-Audience → [Stage Back, Stage Front, Audience] · 4 → all four.
SLOT_BACKGROUND  = 'background'
SLOT_STAGE_BACK  = 'stage_back'
SLOT_STAGE_FRONT = 'stage_front'
SLOT_AUDIENCE    = 'audience'
FRONT_SIDE_SLOTS = frozenset({SLOT_STAGE_FRONT, SLOT_AUDIENCE})
BACK_SIDE_SLOTS  = frozenset({SLOT_STAGE_BACK, SLOT_BACKGROUND})
STAGE_SLOTS      = frozenset({SLOT_STAGE_BACK, SLOT_STAGE_FRONT})


def _hsv_lerp_rgb(c1, c2, frac):
    """Interpolate two 0-255-scale (r,g,b) colors at fraction `frac` [0,1] through HSV space, hue
    via shortest arc — same idiom as _glide_loop's drift-return fade. Straight RGB lerp dips a
    red->blue transition through a muddy/desaturated midpoint; this instead travels the hue wheel.
    Saturation/value still lerp linearly (no perceptual win there, hue is what reads as muddy).
    Returns floats (not rounded) — callers doing a running per-frame ease (_slew_toward) must keep
    accumulating in float, same reason _strip_wire holds floats: rounding every frame stair-steps
    a slow fade. Callers with a fixed start/end snapshot each frame (_crossfade_in) can round once
    at the point they hand off to _set_light."""
    h1, s1, v1 = colorsys.rgb_to_hsv(c1[0] / 255, c1[1] / 255, c1[2] / 255)
    h2, s2, v2 = colorsys.rgb_to_hsv(c2[0] / 255, c2[1] / 255, c2[2] / 255)
    dh = ((h2 - h1 + 0.5) % 1.0) - 0.5   # shortest way around the hue wheel
    h = (h1 + dh * frac) % 1.0
    s = s1 + (s2 - s1) * frac
    v = v1 + (v2 - v1) * frac
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return r * 255, g * 255, b * 255


def _mic_filter(value):
    """One place that decides what a slot's band filter is, used by all four of the code paths
    that rebuild a mic-slot dict (migration, set_mic_lights, POST /mic_lights, set_mic_slots).

    Anything unrecognised -- missing, misspelt, null, a stale value from an older UI -- becomes
    the DEFAULT, never "none". A typo must not silently switch the filtering off: that failure
    presents only as "the mic light started firing on the drums again", with nothing logged and
    nothing visibly wrong in the config."""
    if value in ui24_audio.MIC_FILTERS:
        return value
    return ui24_audio.DEFAULT_MIC_FILTER


def _mic_learned(sl):
    """A slot's two learned samples, carried through every place a slot is rebuilt.

    "vox_level" is what the channel read with someone singing, "band_level" what it read with
    the band alone; the Mic Light panel's two "learn" buttons set them, and the threshold goes
    halfway between (see learnMic in ui/index.html). Kept so pressing one later re-uses the
    other: "the band got louder" is one press, without asking the singer to sing again. None
    when never pressed. Lost by a whitelist in any of the three slot rebuilds, they would
    silently vanish the next time anything else about the slot was saved."""
    out = {}
    for k in ("vox_level", "band_level"):
        try:
            v = sl.get(k)
            out[k] = float(v) if v is not None and float(v) > 0 else None
        except (TypeError, ValueError):
            out[k] = None
    return out


def _migrate_mic_lights(ui24):
    """settings.ui24 -> the mic_lights slot list, converting an older file on the way.

    Two shapes have existed. The current one is a positional list of
    {channel, threshold, lights}. The older "Vox Lights" one was a flat
    {"vox_channels": [21, 22, ...], "vox_lights": {"21": [devices]}} pair with ONE global
    threshold for every channel at once. Converting rather than ignoring matters because the
    failure mode of ignoring is silent: the lights simply never come on again after an update,
    with nothing logged and nothing to see in the config.

    The old global gate opened at -42dB, ~260 raw. That is above what this desk's vocal channels
    actually produce (19-41 raw measured live), so a converted slot deliberately does NOT inherit
    it -- it gets DEFAULT_MIC_THRESHOLD, which is in range. Carrying the old number across would
    reproduce the exact "the light is broken" report this feature exists to end.
    """
    slots = ui24.get("mic_lights")
    if slots:
        return [{"channel": (int(sl["channel"]) if sl.get("channel") is not None else None),
                 "threshold": float(sl.get("threshold",
                                           ui24_audio.DEFAULT_MIC_THRESHOLD)),
                 "lights": [int(d) for d in (sl.get("lights") or [])],
                 # Missing means ON -- see set_mic_lights. Every file written before the
                 # per-slot switch existed is in that shape.
                 "enabled": bool(sl.get("enabled", True)),
                 # Missing means the default band filter (vox), including for the slots already
                 # tuned on the live rig. Those thresholds were measured UNFILTERED and will
                 # read lower once a band is applied, so they need one pass of re-tuning by ear
                 # -- accepted deliberately when this was chosen, because the alternative is a
                 # feature that is off everywhere nobody thought to switch it on.
                 "filter": _mic_filter(sl.get("filter")),
                 **_mic_learned(sl)}
                for sl in slots][:ui24_audio.MIC_SLOTS]
    out = []
    vox_lights = ui24.get("vox_lights") or {}
    for ch in ui24.get("vox_channels", [21, 22, 23, 24]):
        lights = [int(d) for d in (vox_lights.get(str(int(ch))) or [])]
        if not lights:
            continue                     # nobody was assigned to that channel; do not make a slot
        out.append({"channel": int(ch),
                    "threshold": ui24_audio.DEFAULT_MIC_THRESHOLD,
                    "lights": lights,
                    "enabled": True})
    return out[:ui24_audio.MIC_SLOTS]


class SceneEngine(_EngineGlideIntroMixin, _EngineStripsFieldMixin, _EngineColorPulseMixin, _EngineSetSceneMixin, _EngineBrightnessCrossfadeMixin, _EngineHbPulseMixin, _EngineCoreSirenMixin, _EngineMappingRemapMixin):
    # Generic entry-cascade pace multiplier on _rollout_step(), indexed by the scene's speed
    # slider (slow→ultra). Keeps the one-at-a-time reveal STYLE for the geometric scenes
    # (split/checkers/shift/disco) but makes ultra roll out ~6x faster than slow — the roll-out
    # used to be pure-beat and ignore the slider entirely.
    ROLLOUT_SPEED = [1.0, 0.6, 0.33, 0.15]
    # Size-aware entry cascade (8→100 bulbs). A roll-out's TOTAL time grows gently (∝√count) but is
    # capped, and every step stays on the BPM grid (½…1⁄16 beat); past the 1⁄16-beat floor we reveal
    # bulbs in groups so a big stage doesn't crawl (was linear in count → 10–40 s). See _cascade_plan.
    CASCADE_GRID = [0.5, 0.25, 0.125, 0.0625]            # musical step sizes, coarse→fine (1⁄16 floor)
    CASCADE_BUDGET_K = 0.6                                # beats; budget = K·√zone, clamped below
    CASCADE_BUDGET_MIN, CASCADE_BUDGET_MAX = 2.0, 6.0    # ≤~16-bulb zones stay UNCHANGED at the min
    # A strip's own immediate internal reveal (see _strip_reveal_beats): bucketed by segment
    # count rather than a continuous curve, so a ~50-segment strip and a 4-segment strip each get
    # a deliberately tuned pace instead of one speed "optimized for 15" stretched or squashed to
    # fit. (max_segments, total_beats) pairs, first match wins, ascending. Starting points — tune
    # live on the rig.
    STRIP_REVEAL_BUCKETS = [(7, 1.2), (15, 2.0), (32, 3.0), (64, 4.2), (float("inf"), 5.5)]
    # Steady-state density so big stages stay lively / refresh often.
    # Disco/Sparkle: how many bulbs change per beat-tick. One more each time the bulb count passes a
    # threshold, so it ramps 1→2→3→4→5→6 through every step instead of jumping. Tweak these to taste.
    DENSITY_STEPS = [16, 28, 44, 60, 84]
    # Location cascade: beat fractions per light (front/back/ocean).  Default idx=2 → 0.25 beats/light
    SPEED_LOCATION = [1.0, 0.5, 0.25, 0.08]
    SPEED_BEATS   = [16.0, 8.0, 4.0, 2.0]   # (halved speed 2026-12-06, was [8,4,2,1]); halved 2026-08-27 (was [16,8,4,2]) — user reported the
                                            # beat-flash cadence (Ocean/heartbeat/Subdivide's beat-
                                            # locked cycle length) read as too slow at every one of
                                            # the 4 speed presets; halving beats/cycle doubles the
                                            # flash/cycle rate at all four while keeping them in the
                                            # same relative ratio to each other.
    SPEED_SPLIT   = [2.0, 1.0, 0.5, 0.25]   # beats per ping-pong step (slow→ultra); halved = 2x faster
    # Ultra re-anchored to the OLD Med value (2026-07: Chase at Ultra read as too frantic vs.
    # Sparkle); Slow held fixed and Med/Fast re-spaced geometrically between them so all four
    # levels stay distinct and monotonic — was a flat halving [2.0,1.0,0.5,0.25].
    SPEED_CHASE   = [4.0, 3.174, 2.52, 2.0]    # (2x slower 2026-12-06, was [2.0, 1.587, 1.26, 1.0])
    SPEED_CHASE_MIN = [0.30, 0.20, 0.10, 0.0]   # background floor, inversely ∝ speed (slow→ultra)
    # Strip-blob drift multiplier on the base (2.5,5.0) cells/sec range. Briefly compressed the
    # same way as SPEED_CHASE above (Ultra = old Med) AND shared with Sparkle's old strip comet-
    # lines (since replaced, see SPARKLE_ON_BEATS/OFF_BEATS) — but with only 2 levels between a
    # fixed Slow and an Ultra pinned at old-Med, the whole range collapsed to 0.3->0.5 (1.67x),
    # which measured as barely-perceptible live (tcpdump: the brightest strip segment moved ~1-3
    # cells over 1.5s at BOTH Slow and Ultra). Restored to its original full range.
    # 2026-09-15: doubled (user request, "Chase's animation on the strips should be 2x faster") —
    # was [0.3, 0.5, 0.85, 1.4]. Blob drift only; the turn interval and the bulb dots are unchanged.
    SPEED_CHASE_STRIP = [0.3, 0.5, 0.85, 1.4]   # (2x slower 2026-12-06, was [0.6, 1.0, 1.7, 2.8])
    # Sparkle (2026-09 ground-up rewrite): beats a slot stays lit / dark, Slow->Ultra. Faster
    # speeds mean shorter on/off spans, so slots turn over more often — "sparklier." See
    # _sparkle_loop.
    SPARKLE_ON_BEATS  = [6.0, 4.0, 2.4, 1.2]    # (2x slower 2026-12-06, was [3.0, 2.0, 1.2, 0.6])
    SPARKLE_OFF_BEATS = [10.0, 6.4, 4.0, 2.0]   # (2x slower 2026-12-06, was [5.0, 3.2, 2.0, 1.0])
    # 2026-09-15: halved (user request, "Strobe could be 2x as fast, now that we figured out the
    # latency issues") — was [4.0, 2.0, 1.0, 0.5]. Ultra at 120 BPM is a 62ms half-period, still
    # above GoveeDriver.MIN_SEND_S (50ms); _strobe_loop's 30ms floor is unchanged.
    SPEED_STROBE     = [2.0, 1.0, 0.5, 0.25]
    # Hold-row scenes (2026-10-12). Slow/Med/Fast/Ultra.
    SPEED_LIGHTSABERS = [2.0, 1.0, 0.5, 0.25]   # (2x slower 2026-12-06, undone 2026-12-27: Hold is meant to be fast) beats each side holds before the swap
    SPEED_JELLYFISH   = [48.0, 24.0, 12.0, 6.0]   # beats for one bell to run the length of a strip (Jellyfish, new 2026-12-06)
    SPEED_RIPPLE      = [80.0, 40.0, 20.0, 10.0]  # beats for a ripple's crest to cross the stage (Ripple; was 5..0.6 until 2026-12-08, now 16x slower)
    SPEED_RIPPLE_STAGE = [5.0, 2.5, 1.25, 0.75]   # beats for the Ripple wave to cross the whole stage, 4x quicker 2026-12-08 (strips keep SPEED_RIPPLE's pace)
    SPEED_WAVE        = [8.0, 4.0, 2.0, 1.0]    # (2x slower 2026-12-06) beats for one pass across the stage (4x faster 2026-10-12)
    SPEED_SIREN       = [8.0, 4.0, 2.0, 1.0]    # (2x slower 2026-12-06, undone 2026-12-27) beats for a full left + right cycle (a burst each)
    SPEED_STARS       = [12.0, 8.0, 4.0, 2.0]   # (2x slower 2026-12-06) beats a star takes to twinkle in and out
    SIREN_ON_FRACTION = 0.5                     # share of a Siren burst each light stays lit
    SPEED_EVERYWHERE = [2, 1, 0.5, 0.25]   # (2x slower 2026-12-06, undone 2026-12-27) beats per location switch (slow→ultra); halved 2026-09-16, "twice as fast"
    # beats per pulse cycle (== spread): Slow = 2 bars, Med = 1 bar (kept — the "right ratio"
    # reference), Fast = half a bar, Ultra = every beat. Slow raised from 6->8 beats so comets
    # launch more often instead of leaving long dark gaps between them.
    # 2026-08-27: halved across the board (user request, "reduce the speed of fireworks and
    # sparkle by 2x") — this is beats-per-blast, so bigger == slower; doubled from [8,4,2,1].
    # Shared by both the bulb blast cycle and _fireworks_strips' comet spawn/tail pacing.
    SPEED_EXPLODE = [32.0, 16.0, 8.0, 4.0]   # (2x slower 2026-12-06, was [16, 8, 4, 2])
    SPEED_DISCO   = [0.25, 0.5, 1.0, 2.0]   # (2x slower 2026-12-06, was [0.5,1,2,4]) changes per beat (bigger = faster) — 2x'd across Slow-Ultra
    # Beats per full hue cycle (2026-08: was flat wall-clock seconds — doubled from the old
    # second values so a ~120bpm beat (0.5s) reproduces the prior feel, now scales with tempo).
    SPEED_RAINBOW = [120.0, 80.0, 40.0, 20.0]
    # Aurora: seconds for one full oscillator cycle at a slot's base rate (each slot jitters ±30%
    # around this) — smaller = faster wander. Same "seconds per cycle, slow→ultra shrinks"
    # convention as SPEED_RAINBOW. Deliberately left as wall-clock — Aurora's whole design is
    # independent, asynchronous per-slot drift, not something to tie to the beat grid.
    SPEED_AURORA = [50.0, 32.0, 20.0, 12.0]
    # Mirror: beats per full ripple cycle (2026-08: was flat wall-clock seconds — doubled from the
    # old second values so a ~120bpm beat (0.5s) reproduces the prior feel, now scales with tempo).
    # 2026-08-27: quartered (user request, "make Mirror 4x faster") — was
    # [100.0, 64.0, 40.0, 24.0].
    SPEED_MIRROR = [25.0, 16.0, 10.0, 6.0]
    # Subdivide: multiplier on each zone's beat-subdivision stride (bigger = slower/rarer
    # flashes everywhere at once, same "beats per step" convention as SPEED_CHASE).
    # 2026-08-27: halved (user request, "make subdivide speed 2x faster") — was
    # [32.0, 25.6, 19.2, 12.8]. 2026-08-28: halved again (user request, "make subdivides speed
    # twice as fast") — was [16.0, 12.8, 9.6, 6.4]. 2026-09-15: quartered (user request, "all
    # speeds 4x faster", alongside the continuous glide) — was [8.0, 6.4, 4.8, 3.2]. Now beats per
    # one diagonal cell of stripe travel. 2026-09-23: doubled (user request, "the moving lights
    # ... could be slowed down by a factor of 2") — was [2.0, 1.6, 1.2, 0.8].
    SPEED_SUBDIVIDE = [8.0, 6.4, 4.8, 3.2]   # (2x slower 2026-12-06, was [4.0, 3.2, 2.4, 1.6])
    # Disco's roll-out while a scene fills in stays as fast as before the 2026-12-06 slowdown:
    DISCO_FILL_CHANGES_PER_BEAT = 8.0
    # Drift color-change speed is WALL-CLOCK (independent of BPM) but DOES scale with the
    # slow→ultra speed slider: DRIFT_HUE_PER_SEC is the slow-end rate, multiplied by
    # DRIFT_SPEED_MULT[speed] (ultra = 4x slow). Drift AMOUNT sets only how FAR the hue wanders
    # (max_dev), so at max drift the hue reaches the whole spectrum — at slow a full sweep takes
    # ~100s, at ultra ~25s. (Mainly visible on the location scenes + All, whose only color motion
    # is the drift; other scenes have their own animation speed too.)
    DRIFT_HUE_PER_SEC = 0.01                  # slow-end hue units/sec (full wheel ~100s at "slow")
    DRIFT_SPEED_MULT  = [1.0, 2.0, 3.0, 4.0]  # slow→ultra multiplier on the drift rate
    DRIFT_TICK_S      = 0.25                  # drift update / push interval in seconds
    DRIFT_RETURN_S    = 3.0                   # ease back to the chosen color over this long when drift→0
    # All/Everywhere are flat color washes with nothing but drift to give them motion, so the
    # base drift rate above (tuned for the slower location scenes) reads as barely moving on
    # them — bump their drift rate specifically instead of touching the shared base rate.
    # (Was 8x/16x — dialed back down 16x from there per feedback that it was too fast, especially
    # now that Everywhere locks each side's color at flash-time instead of tracking live drift.)
    DRIFT_RATE_SCENE_MULT = {"all": 2.0, "everywhereallatonce": 8.0}
    # Everywhere's speed slider controls how often the lit location switches (SPEED_EVERYWHERE)
    # — color drift rate is pinned to Ultra always, independent of that slider.
    DRIFT_SPEED_PIN = {"everywhereallatonce": 3}
    # Global brightness window (min/max), applied as a final value-remap at the output choke
    # points so it caps/floors EVERY scene without rewriting their render loops. BRI_REF_MIN is
    # the authored baseline floor the scenes were tuned in AND the hard bottom of the live window:
    # the two thumbs (0..1) are remapped into [BRI_REF_MIN..1] before scaling, so the min thumb at
    # 0 yields a 5% floor (NOT black) and the slider physically can't author lows below 5%. min
    # thumb 1 → 100%, max thumb 1 → 100% (the ceiling). The default window (min=0, max=1) is the
    # identity [0.05→1.0] — today's look unchanged. Scenes that need true black do it via on=False
    # cells (strobe off-beats, location inactive zones, the off scene), which bypass the remap.
    # Taken from strip_worker, not defined here, for the same reason STRIP_ENTRY_FADE_S is:
    # the worker's envelope arithmetic needs it (Lever B), and two copies of a constant that
    # must agree across a process boundary is exactly the kind of skew that raises nothing and
    # paints slightly wrong colours. Pinned by hil/test_envelope_parity.py.
    BRI_REF_MIN = sw.BRI_REF_MIN
    # Strips live OFF-stage and author 0..1 directly (NO BRI_REF_MIN crush — a strip scene's dim end IS 0):
    # a lit strip pixel floors at STRIP_REF_MIN (1%, vs the bulbs' 5%) and the min-brightness knob
    # lifts that floor only gently (STRIP_MIN_GAIN). Strips read brighter than bulbs at low level by
    # design — at min thumb 0.10 the floor is 0.01+0.50*0.10 = 6% (bulbs come up to ~14%). Genuine
    # gaps (on=False) still go fully black. See _bri_apply(strip=True).
    STRIP_REF_MIN  = 0.01
    STRIP_MIN_GAIN = 0.50
    # Completely-dark segments in these scenes REST at the min-brightness floor instead of
    # sitting at true black (user request 2026-09) — Sparkle/Fireworks/Chase leave most segments
    # unlit at any given instant by design, and total black there reads as dead rather than
    # deliberate. The rest level is the CURRENT min thumb's floor for that device type (eff_min,
    # see _bri_new_v_table), so turning Min up genuinely lifts the dark segments and turning it
    # to 0 puts them as dark as the rig allows. See _bri_apply/_dark_rest_rgb.
    #
    # This replaced a 4-second cosine BREATHE (2026-09-10). The breathe scaled off the brightness
    # CEILING and never looked at the min thumb at all, which is why the Min knob appeared dead
    # while Max worked (user report) — and in Sparkle, where every segment is either full-bright
    # or dark, that meant neither thumb could do anything. The user also asked for Sparkle's dark
    # segments to sit still ("I want some segments to be completely off like chase") rather than
    # pulse in unison across the whole stage on a beat-unrelated period.
    #
    # DARK_REST_MIN (inherited from the old DARK_BREATHE_FLOOR) ISN'T just cosmetic. Beat Light's
    # flash (_pulse_peak) deliberately skips pixels whose brightest channel is <=2/255 — real
    # "off" bulbs are stored as (1,1,1), and boosting that would flash every dark bulb. The floor
    # guarantees every dark segment always sits just above that exclusion, so the EXISTING
    # per-beat pulse_blend wire transform (already correct, already active during
    # chase/sparkle/fireworks) picks it up and flashes it in sync every time, same as any other
    # lit pixel — no new beat-aware code needed. It matters most on STRIPS, whose eff_min at Min 0
    # is only STRIP_REF_MIN (1%) and would otherwise fall under the cutoff. At DARK_REST_MIN
    # fraction of a typical brightness ceiling this puts the wire channel around 7-8/255: safely
    # above the mx<=2 cutoff, still imperceptible at rest.
    DARK_REST_SCENES = frozenset({"dim", "sparkle", "fireworks", "chase"})
    # Of DARK_REST_SCENES, the ones that actually have a "hero" pixel distinct from their dark
    # background (a comet head, a spark, a chase dot) that the beat flash should keep hitting
    # while the background stays dark. Pulse/"Dim" has no such distinction — it is one breathing
    # whole-device color, with nothing to single out — so it is deliberately left out and keeps
    # today's behaviour, flashing its floor in sync like any other lit pixel.
    PULSE_HERO_SCENES = frozenset({"sparkle", "fireworks", "chase"})
    # Of DARK_REST_SCENES, the ones whose dark cells the WORKERS can now paint themselves
    # (strip_worker.DESC_MODE_REST), so the scene is no longer refused recipes outright.
    # _desc_active used to say no to every DARK_REST_SCENES scene, because the published
    # brightness table carries only the lit path — which excluded exactly the scenes that had
    # the most to gain, since a scene that is mostly dark is mostly segments doing nothing.
    # A scene qualifies only if its dark cells are the PLAIN rest (on=False -> _dark_rest_rgb)
    # and nothing else in the main process is animating them.
    # Fireworks joined 2026-09-16: its comet tail is a travelling shape, not a flat cell, but it
    # is still a pure function of (when the head reached this segment, how fast it is moving)
    # plus one published tail table — see strip_worker.DESC_MODE_COMET. Its dark cells between
    # comets are the same plain rest as Sparkle's.
    DESC_DARK_REST_SCENES = frozenset({"sparkle", "fireworks"})
    DARK_REST_MIN = 0.03
    # ...except on STRIPS in these (2026-10-07: "there is a background color (ie off segments are
    # not actually off) ... I wanted them to have some real darkness"). A strip's unlit segment
    # is true black again here; bulbs keep resting at their floor, and Pulse keeps its rest
    # glow. Beat Light is unaffected: these are all PULSE_HERO_SCENES, whose rest pixels the
    # flash skips anyway, so DARK_REST_MIN's "stay above the flash cutoff" reason doesn't apply.
    STRIP_BLACK_GAP_SCENES = frozenset({"sparkle", "chase", "fireworks"})
    # Location scenes' off-zone floor (used only by _rest_dim_rgb) — kept separate from BRI_REF_MIN
    # (which many other scenes' brightness math shares) so this can be tuned on its own.
    # 2026-10-12: 0.10 -> 0.04 and no longer raised by the min-brightness thumb. Stage,
    # Everywhere, Audience and Background are the made-to-hold "spotlight" looks and the user
    # wants the unlit lights "basically minimum or even off" for drama. Not 0: a lit-but-dim
    # bulb keeps its hue and reacts instantly, an off one has to be switched back on.
    LOCATION_REST_MIN = 0.04
    # (Razer streaming needs no pacing/drain machinery: one whole-strip frame per flush tick,
    # replace-latest semantics on the device — see StripDriver.)
    # Strip watchdog (event-driven razer re-arm — see _strip_watchdog_loop):
    STRIP_WATCH_S = 1.5            # unicast liveness-probe cadence for razer-armed strips
    # Power-up re-arm ladder (see _strip_watchdog_loop): a strip first heard in the first
    # BOOT_WINDOW_S of a run is re-armed again this many seconds after that first answer.
    BOOT_WINDOW_S = 180.0
    BOOT_REARM_AT_S = (6.0, 20.0, 45.0)
    # How long a strip's last successful watchdog probe is trusted by the HEALTH MONITOR.
    # Generous on purpose: the point is not to time anything, it is that the watchdog samples the
    # very same probe every STRIP_WATCH_S while the monitor samples it every 30s, so on any strip
    # the watchdog's answer is better evidence and should win. 10s is ~6 watchdog rounds.
    STRIP_PROBE_TRUST_S = 10.0
    # Consecutive 30s health sweeps a MAPPED LIGHT must miss before it is reported as faulty.
    # Raised 2 -> 3 on 2026-09-21, alongside the watchdog cross-check above. At 2 the warning
    # fired after ~60s of silence, and on this network 60s of silence from a busy device is not
    # rare. The fault this reports is, by its own definition, permanent until someone changes a
    # setting in the Govee app (see _icmp_alive), so a third sweep costs 30s of latency on a real
    # one and removes a whole class of false alarm. Bulbs never tripped it; the strips did.
    HEALTH_MISS_CONFIRM = 3
    # A FLOOR on how young a fault may be and still have its cause named -- no longer the
    # evidence itself. Naming a cause is a claim, and the claim we were making was wrong: on
    # 2026-09-21 the LAN-Control-off warning fired 7 times in 17 minutes on strips that were
    # visibly running scenes, every instance clearing after 32.0s. A fault that clears on its
    # own was never the fault we named.
    # The first fix for that was a 300s wait, on the reasoning that the real fault is permanent
    # (_icmp_alive: the light "answers no Govee probe ever again until it is re-enabled in the
    # Govee app") so waiting costs nothing. True, but it made the UI useless in the moment --
    # the operator is standing at the rig wanting to know whether to open the Govee app NOW.
    # _govee_probe_burst replaced the wait with a positive test that settles it in ~1.5s, so
    # this dropped 300 -> 45. What it still buys: a bulb that is mid-reboot answers ping before
    # its Govee listener is up, and would otherwise be accused of a setting nobody changed.
    # 45s on top of HEALTH_MISS_CONFIRM's three 30s sweeps means nothing is named inside ~90s.
    LAN_OFF_CERTAIN_S = 45.0
    # How long _startup_listen may keep the unheard-gate armed. A HARD ceiling, not a target:
    # the gate normally lifts in a couple of seconds, the moment every mapped bulb has answered
    # once. This exists so that a rig whose probe path is broken -- port 4002 taken, discovery
    # lock wedged, a bulb that listens fine but never answers a scan -- still lights up. A dark
    # stage is a worse failure than any packet we might send, so the gate always loses ties.
    HEARD_GATE_MAX_S = 90.0
    # Consecutive missed probes before a strip counts as "was down" and is re-armed.
    # Raised 2 -> 3 on 2026-09-20, matching STRIP_WATCH_MISSES_BRIDGE. Measured live on the Pi
    # that afternoon: probe_miss_pct averaged 12.4% with a max of 75% and bursts of 50%, while
    # probe_ms stayed at a median of 28ms against a 1.0s timeout -- so a miss is a LOST packet,
    # not a late one, and losses come in bursts that eat two probes in a row easily. At 2 the two
    # local strips (192.168.8.178 H61D3, 192.168.8.232 H618F) re-armed 7 times in 10 minutes, and
    # a re-arm visibly re-inits an H61D3. 3 costs one extra probe interval of detection latency on
    # a strip that has genuinely gone away.
    STRIP_WATCH_MISSES = 3
    # A strip reached over settings.bridge_prefixes (e.g. the the home network strip) sits on a second
    # wifi hop the local rig's strips never cross — real-world contention there proved able to
    # silently starve its razer stream for minutes while still answering this exact liveness probe
    # the whole time (2026-08-28: the router's own AP and the bridge uplink were sharing one 2.4GHz
    # radio — see the wireless config, now split across radios). That's now fixed at the network
    # layer, but a bridged strip is structurally the one link this rig has no local-radio guarantee
    # over, so it still gets a twitchier watchdog than a directly-attached strip: one missed probe
    # (not two) is enough to call it "was down" and rearm — rearm() is a cheap, safe response to a
    # probe that already proved something's wrong, not a blind periodic action.
    #
    # 2026-09-20: raised 1 -> 3. "rearm() is cheap and safe" stopped being true when the device on
    # the bridge became an H61D3, which visibly re-inits on re-arm (the same SKU fact that got
    # BRIDGE_RAZER_REARM_S deleted on 2026-09-16 — see _strip_watchdog_loop's history). Measured on
    # the rig: probe round-trips to that rope run ~28ms median / 388ms worst against a 1.0s timeout,
    # so a miss is never lateness — it is a genuinely lost UDP reply, and at ~1% loss a
    # threshold of 1 fires a visible blink roughly once a minute for no reason. EVERY re-arm ever
    # logged says "after 1 missed probes" — not one says 2 — so 3 consecutive losses (0.0001% at the
    # measured rate) removes the false positives outright. The cost is that a bridged strip that
    # really does power-cycle is noticed in 4.5s instead of 1.5s, which nobody can see; a blink
    # mid-song is.
    STRIP_WATCH_MISSES_BRIDGE = 3
    BRI_EASE_S  = 3.0              # ease the min/max scalars to new targets over this long
    # Signal (SNR margin) monitor: sample cadence, EMA smoothing, and dB thresholds.
    # 2.0s until 2026-08-29: "iwinfo is local/free" turned out to be false on this router (its
    # subprocess fork cost scales with this process's RSS, measured ~30-40ms/call) — SNR is only
    # ever displayed in the Signals modal, not part of normal operation, so halving the cadence
    # halves that tax with no loss anyone will see day-to-day.
    SIGNAL_SAMPLE_S = 4.0
    SIGNAL_EMA_ALPHA = 0.25        # smoothing — ~10 samples (~20s) to settle
    SIGNAL_WEAK_DB = 12            # below this margin = "too far / weak" warning
    SIGNAL_FAIR_DB = 20            # 12–20 = fair, ≥20 = good
    # Scene-stall watchdog: if a running (non-off) scene sends no frame to the bulbs
    # for this long, the loop is dead/wedged — auto-restart it. Must exceed the
    # slowest scene's inter-frame gap (disco-slow can be several seconds at low BPM).
    STALL_S = 10.0
    ROLL_ERR_QUIET_S = 5.0   # min gap between repeats of one roll_tick error — see _roll_pump_loop
    # Hold-to-highlight keepalive: the UI re-POSTs the held set ~every 1.5s while a finger
    # is down, so a genuine hold survives indefinitely (incl. across auto scene changes). If
    # the client drops the release POST (network blip / Safari app-switch mid-touch), no
    # refresh arrives and the highlight auto-clears after this long instead of stranding a
    # bulb at full brightness forever.
    HIGHLIGHT_TTL_S = 4.0
    HIGHLIGHT_FADE_S = 0.4   # ease-in/out for hold-to-highlight boost & release (0.3-0.5s target)
    # A MIC-driven hold gets its own envelope, deliberately not the finger one. A mic light has
    # to SNAP on — a singer's first syllable is the whole event, and a 0.4s ramp puts the light
    # behind the word. It then has to stay on across the gaps between words, and let go slowly
    # enough that the release does not read as a cut.
    MIC_ATTACK_S = 0.0       # instant, on purpose — "no ramp"
    MIC_DIM_THRESH_SCALE = 0.5   # mic thresholds are halved on the Dim scene (id "dim")
    MIC_HOLD_S = 2.0         # stays fully lit this long after the input drops back under its gate
                             # (was 0.5; user asked for ~4x longer, 2026-10-11)
    MIC_FADE_S = 0.5         # then eases out over this
    # Hold-to-highlight on a single BULB (not a strip/segment) shows this fixed warm white instead
    # of a value-maxed version of whatever color it was already showing — user request 2026-08-27:
    # identifying a bulb by touch reads better as a plain, familiar "work light" than as its own
    # (possibly hard-to-place) scene color turned all the way up. Strips/segments are unaffected —
    # see the `warm=` param on _highlight_color/_highlight_blend and its call site in _set_light.
    # 2026-09-12: this was a fixed constant; it is now the WARM end of the white_warmth knob
    # (see _warm_white()). One slider blends every "white" in the rig between this and
    # COOL_WHITE_RGB, replacing what used to be two separate fixed white choices in the palette.
    HIGHLIGHT_BULB_WARM_WHITE = (255, 196, 137)   # ~2700-3000K warm white — warmth knob's t=0 end
    COOL_WHITE_RGB = (255, 255, 255)              # warmth knob's t=1 end
    # Hold-current-scene tap chase: holding the scene button that's ALREADY playing sweeps a
    # beat-synced tap down the stage (see _tapchase_loop) instead of the plain recolor-on-hold.
    TAP_FADE_S = 0.5   # bulb on-time per tap (peak-to-off)
    TAP_STRIP_HOLD_S = 0.4   # dwell before releasing a strip's turn — wide/slow enough for the
                              # travelling band to actually read as a band (was 0.12s = ~2 segments,
                              # far too quick to see on anything longer than a couple segments)
    # Off's Speed slider didn't drive anything before — it now scales the tap-chase step rate when
    # you hold Off while Off is already playing (the "comets" sweep). The un-slidered rate everyone
    # was already used to IS "Fast" (index 2), so this multiplies OUT from there: Ultra = 2x Fast,
    # Med = Fast/2, Slow = Fast/4 — not an independent [slow..ultra] curve like the other tables.
    SPEED_OFF_TAPCHASE = [0.25, 0.5, 1.0, 2.0]
    # Hold-a-strip rollout: pressing a continuous ("Strip" checked) multi-segment strip fires a
    # full-brightness wave from segment 1 outward — each segment ignites HL_ROLL_STEP_S after the
    # one before it and holds until release, when a matching dark wave chases it back down. A short
    # tap sends a fixed-width bright band shooting down the line (band width = segments lit at
    # release). Constant velocity (fixed per-segment step, not fixed total) so the wave looks the
    # same speed on a short strip and a long one. See set_highlight / _roll_tick / _roll_seg_boosted.
    HL_ROLL_STEP_S = 0.06
    # Comets one strip can carry at once from quick repeated taps (set_highlight). A fifth tap
    # while four are still travelling drops the oldest.
    MAX_STRIP_COMETS = 4

    # Auto mode (server-side cycler). Lives on the engine — NOT per-browser — so it is
    # a single shared toggle and only ONE thing ever cycles the rig. (Previously each
    # browser ran its own auto timer, so a backgrounded/forgotten tab kept firing scene
    # changes nobody could see = "phantom" changes.) Lists mirror the UI's SCENE_GROUPS
    # and the non-noDrift swatch PRESETS — keep in sync with ui/index.html.
    # Energy-level groupings for the 16-bar confidence state machine (see _auto_choose_group /
    # _auto_loop): DARK/STANDARD/CRAZY are picked from based on how confidently the PLL has been
    # tracking a beat over the last 16 bars, not by blind rotation. AUTO_SCENES is the flat union,
    # kept for code that just needs "any auto-eligible scene" (SONG_START's STANDARD pick below is
    # the only place group matters).
    # Membership regrouped 2026-09-19 at the owner's request (rows were Chill/Solid/Crazy, grouped
    # by how busy a scene looks; they are now grouped by how DARK it leaves the stage). The
    # energy-ladder wiring below is deliberately unchanged, so the busiest-looking scenes
    # (sparkle/chase/fireworks) are now what a WEAK beat earns. Called out and chosen knowingly
    # -- if it sounds wrong on stage, swap the group names in _auto_choose_group, not here.
    # KEEP IN SYNC with the SCENES list in ui/index.html: same three row names, same members.
    # hil/test_auto_rotation.py cross-checks the two files, so drift fails a test rather than
    # rendering an empty Favorites grid on stage.
    SCENE_GROUPS = {
        # Stars moved here from Hold 2026-10-17 ("Stars doesnt need to be hold, should be dark").
        # Ghosts and Radar (2026-10-18): a 6th option each.
        "DARK": ["ocean", "chase", "ghosts", "aurora", "sparkle", "stars", "jellyfish"],
        # Layers and Shift (2026-10-17): the row scenes, a 5th option each (_row_bands).
        # Normie joined from the fixed row 2026-10-31 ("Normie is actually probably a Standard
        # scene").
        "STANDARD": ["mirror", "subdivide", "layers", "rainbow", "normie", "split", "fireworks"],
        # Core and Split traded rows 2026-12-27 ("it has like a built in beat light").
        "CRAZY": ["core", "checkers", "shift", "disco", "heartbeat", "radar", "ripple"],
    }
    AUTO_SCENES = SCENE_GROUPS["DARK"] + SCENE_GROUPS["STANDARD"] + SCENE_GROUPS["CRAZY"]
    # The Hold row (2026-10-12, replaced Location; sits below Crazy): made-to-hold scenes, in
    # board order. NEVER auto-picked -- deliberately not in SCENE_GROUPS, which
    # _auto_choose_group draws from. With no saved favorites the first FAVORITE_ROW_MAX show.
    # Strobe came here from the fixed row 2026-10-17 ("Need to move strobe to the hold
    # category"), and Stars went to Dark. KEEP IN SYNC with the Hold section of SCENES in
    # ui/index.html.
    # Wave was removed 2026-10-18 ("Wave is not a good scene, we should remove it"); its strip
    # comets live on in Layers, running the other way.
    # Hollywood left for the fixed row 2026-10-31 ("Hollywood does not deserve to be a Hold
    # scene ... like a second Dim"): see WAKE_SCENES.
    HOLD_SCENES = ["strobe", "everywhereallatonce", "siren", "discoball",
                   "lightsabers", "stage", "audience"]
    # The scenes Auto Dim treats as "already dim": sitting on one with Auto Dim on arms it in
    # place, and music wakes the stage into a scene from it. Hollywood joined Dim and Off
    # 2026-10-31 ("If Im in hollywood and the band starts playing, take it to a scene as if it
    # was on dim or Off. Basically it should be treated like off in this case").
    WAKE_SCENES = ("dim", "off", "hollywood")
    # Favorites decide what the board SHOWS (and, for SCENE_GROUPS rows, what Auto Scene may
    # pick). A row shows at most this many, so favoriting a 5th is refused.
    FAVORITE_ROW_MAX = 4

    # Scenes whose STRIPS ease (soft ~0.5s fade) instead of hard-cutting — the abrupt all-at-once
    # looks (a solid flood, the checkers 2-beat swap, a location zone, everywhere). off/strobe stay
    # sharp (the hard cut IS the effect) and the animated scenes (split/rainbow/chase/…) already
    # smooth themselves, so they snap (slew 0). See _slew_toward / _set_scene_locked.
    # Every scene name _set_scene_locked can actually paint. A name outside this set used to be
    # accepted anyway: set_scene stored it in self.current, no dispatch branch matched, nothing
    # repainted, and the stage froze on the previous scene's last frame — lit, colourful, and
    # completely unresponsive. That is what the old "blackout" alias did, and removing the aliases
    # made it reachable from any stale bookmark or shortcut still sending /scene/white, so the
    # names are now checked instead of trusted.
    #
    # KEEP IN SYNC with the dispatch chain in _set_scene_locked. scratchpad/scene_name_tests.py
    # cross-checks this set against both the dispatch source and the UI's SCENES list, so drift is
    # caught offline rather than on stage.
    SCENE_NAMES = frozenset({
        "off", "all", "strobe", "dim",
        "stage", "everywhereallatonce", "audience",
        "lightsabers", "siren", "stars", "hollywood", "discoball",
        "rainbow", "ocean", "split", "checkers",
        "sparkle", "chase", "fireworks", "disco",
        "aurora", "mirror", "subdivide", "heartbeat",
        "shift", "layers", "normie", "core", "ghosts", "radar", "jellyfish", "ripple",
    })
    # Scenes the operator has PINNED by hand. Nothing automatic may move them, flash on them, or
    # park over them: picking one of these is an explicit statement that the rig should stop
    # deciding things, so Auto Scene, Auto Colour and Beat Light all stand down until another
    # scene is picked (Auto Scene's own periodic rotation/colour picks — _auto_loop — never touch
    # a held scene). The one exception is Off + Auto Dim's silence/wake machinery: see
    # _enter_pulse_fallback/_exit_pulse_fallback — with Auto Scene AND Auto Dim both on, Off is
    # treated like the operator's own Pulse (armed for wake-on-music), which is the one way an
    # automatic process may still lift the stage off Off.
    #
    MANUAL_HOLD_SCENES = {"off", "all", "hollywood"}    # Hollywood: like Off (2026-10-31)
    # What Beat Light additionally skips — deliberately NOT the same set as MANUAL_HOLD_SCENES.
    # "All" used to be on this list too (a manual hold implied muting Beat Light), but Beat Light
    # should keep flashing on All — only Off (nothing lit to flash), Strobe, and Pulse (each has
    # its own continuous flash/breathing animation that visually conflicts with Beat Light's own
    # flash) mute it. Strobe/Pulse are here for that visual-conflict reason only and are NOT a
    # manual hold: the auto-cycler may still rotate away from either.
    PULSE_MUTE_SCENES = {"off", "strobe", "dim", "lightsabers", "siren", "stars",
                         "hollywood", "discoball"}
    SLEW_SCENES = {"all", "off", "stage", "audience", "checkers",
                   "everywhereallatonce"}
    STRIP_SLEW_S = 0.5
    # Inter-frame smoothing for the ANIMATED scenes — the ones that used to snap.
    #
    # The strip workers tick at 40Hz and always did. The scene loop that decides what those
    # ticks should show measures 4Hz on the router (see scene_body_ms: ~232ms of work against a
    # 25ms budget). With slew 0 the worker snaps to the last thing the scene wrote, so 36 of
    # every 40 frames it sends are byte-identical duplicates and the eye sees 4 discrete steps
    # per second — the "looks discrete as hell" report. A small slew makes the worker
    # INTERPOLATE between those steps, at its own 40Hz, on a core that is sitting at ~54%.
    # It costs the render loop nothing: the arithmetic runs in the other process.
    #
    # This does not raise scene_hz — the number of genuinely new decisions per second is
    # unchanged. It converts them into continuous motion instead of a staircase.
    #
    # Value: 0.2, CHOSEN BY EYE on the real rig 2026-09-09, not derived. The user walked the
    # whole range live — 0, 0.1, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 1.0, returning to 0 three times
    # as a reference — and settled on 0.2 after bracketing it against 0.1 and 0.3 back to back.
    # It is deliberately at the sharp end of the useful band: enough to turn a step into motion,
    # not enough to round off Sparkle's pops or blunt Chase's leading edge.
    #
    # For context on the mechanism: the worker's ease is alpha = min(1, (dt/s) * 3) per tick, so
    # at dt=25ms, s=0.2 gives alpha≈0.37 — most of the way to the target in 2-3 ticks, well
    # inside the ~250ms between real scene frames. Above ~0.5 it reads as lag rather than
    # smoothness; at 1.0 a colour change takes over half a second and Sparkle stops reading as
    # sparks at all. Live-tunable via POST /fps {"motion_slew_s": …}, so this constant is only
    # the default for a rig with no saved setting — judge it by eye, don't re-derive it.
    STRIP_MOTION_SLEW_S = 0.2
    # Scenes whose strips must land hard, whatever the motion slew is set to. See _scene_slew_s.
    SNAP_SCENES = {"strobe", "checkers", "lightsabers", "siren"}
    # Scene ENTRY is smoothed separately from steady state: for the first window after most scene
    # switches the flush loop eases each strip from whatever is physically on its LEDs toward the
    # new scene, then the per-scene steady-state slew above takes over (0 again for sawtooth/
    # animated scenes, so their sharpness returns). Hold/preview (_instant) and Strobe skip this
    # window and cut instantly instead (see _set_scene_locked). Off used to skip it too (a hard
    # instant cut, added 2026-08-27 alongside the STRIP_ENTRY_FADE_S removal below) but that read
    # as "too fast" once compared side-by-side with All's own small fade — Off is now in
    # SLEW_SCENES like All, so it settles over the same STRIP_SLEW_S (~0.5s) instead of snapping.
    # (Was silently shadowed 0.8s by a same-named Fireworks-local constant lower in this class,
    # cutting the real window to 0.8s everywhere and causing Mirror's 3-phase entry glitch — fixed
    # 2026-08-26 by renaming that one to FIREWORKS_STRIP_ENTRY_FADE_S; 2.0s is now the real value.)
    # Defined in strip_worker, because the worker's copy of the slew needs it and cannot
    # import this class. Aliased rather than duplicated: two numbers that must agree, kept in
    # two files, is exactly how the in-process and worker slews would drift apart.
    STRIP_ENTRY_FADE_S = sw.STRIP_ENTRY_FADE_S
    # Mirror/Subdivide paint per-slot color VARIANCE from frame one, but the generic entry ease
    # above starts every segment from whatever flat color the PREVIOUS scene left on the strip —
    # so for a while, small per-segment deltas away from that shared, already-bright starting
    # color don't register, and the whole strip reads as one flat color until the ease is most
    # of the way done. Fix is not a shorter fade (that just reads as a hard cut) but a different
    # STARTING point: these two ease in from BLACK instead of the leftover scene color (see the
    # STRIP_ENTRY_FROM_BLACK reset in _set_scene_locked), so hue variety is visible in proportion
    # from the first frame — a true multicolor bloom over the same ~2s window, not a flat wash
    # that resolves late. Aurora instead gets its own bespoke entry fade (see _aurora_loop,
    # matching Rainbow's approach) since it needed a real prior color to blend from, not black.
    # Emptied 2026-08-28: Mirror's removal (below) turned out to be the actual fix for its
    # "starts at low brightness" report — this dim-then-2s-rise was meant as a companion to a
    # reveal gate (so a not-yet-revealed strip wouldn't sit at flat black), but on Mirror it was
    # just an exposed low-brightness artifact with nothing to accompany once its gate went away.
    # User's call after confirming that: neither scene needs this dim-down at all, gate or no gate.
    # Mirror: {"kind": "converge", "gate_strips": True},   -- restored below without this pairing
    # Subdivide: {"kind": "converge", "gate_strips": True} -- kept, still doesn't use this either
    STRIP_ENTRY_FROM_BLACK = set()
    # How long the STRIP_ENTRY_FROM_BLACK dim-down itself takes to ease in, BEFORE the (much
    # longer) STRIP_ENTRY_FADE_S rise-back-up begins. Short on purpose — the dim floor is meant to
    # register almost immediately (only its previous incarnation was an literal same-tick snap,
    # visible as an instant hardware "flash to low light" the moment the button was pressed) — see
    # the dim-ease block in _set_scene_locked and _slew_toward.
    STRIP_DIM_EASE_S = sw.STRIP_DIM_EASE_S    # also strip_worker's — see STRIP_ENTRY_FADE_S
    # How EVERY scene ENTERS (its spatial rollout), independent of the previous scene — ONE
    # place naming the rollout for every scene that has one, so "how does X roll in" always has
    # a single spot to look at and tune. Two families still EXECUTE differently, though:
    #   kind in (dissolve, bloom, converge) — the REVEAL GATE (_entry_gate / _build_entry_gate):
    #     these scenes' loops paint every slot every frame, and the gate simply holds each slot
    #     at its prior displayed state until its reveal time.
    #       dissolve — slots adopt the new scene in shuffled order (random replacement)
    #       bloom    — center-out reveal (Euclidean from the grid center, like the fireworks blast)
    #       converge — from the SIDES in (left/right edges first, center last) — reverse bloom
    #   kind == "location" / "author" — the location scenes, checkers and split instead run
    #     their OWN hand-authored cascade functions (_location_entry, _checkers_entry, the
    #     boustrophedon rollout inside _split_loop); "direction" here is read by that scene's own
    #     dispatch code (see _set_scene_locked) rather than by _build_entry_gate. Unifying these
    #     onto the reveal-gate mechanism too is a separate, larger project — this table is step
    #     one (one place to name/tune every rollout), not a full merge of the execution paths.
    # "gate_strips" (default False, only set True below): should the reveal-gate cascade above
    # stagger strip segments the same way it staggers bulbs? Most scenes' strip animation is
    # already independent/continuous by design (Sparkle's comet pools, Chase's blob tracks,
    # Heartbeat's whole-strip units) — for those, gating strip segments only produces the
    # "strip doesn't light until the reveal reaches it" bug (2026-08-26), so they're exempt: a
    # strip segment ALWAYS renders live from the scene's very first frame, regardless of the
    # bulb-only reveal order it still runs alongside. Ocean/Mirror/Subdivide are a genuinely
    # different case — a single continuous spatial field painted across bulbs AND segments
    # together, where the reveal literally IS the wave/ripple physically arriving — so they keep
    # segments in the combined cascade. Disco's staggered dissolve is likewise meant to visibly
    # include strip segments joining one shuffle together with the bulbs. See _build_entry_gate /
    # _gateable_slots / _set_slot for where this flag is read.
    # Every unlisted scene enters by plain fade (bulb hardware fade + the strip entry window above).
    SCENE_ROLLOUT = {
        "disco":       {"kind": "dissolve", "gate_strips": True},
        # Fireworks is deliberately NOT here. It ran a centre-out bloom reveal gate, which the
        # user read as "a Split-like rollout" and did not want (2026-09-16): the blast is already
        # a centre-out event of its own, so gating the entry centre-out too staged it twice.
        # It now enters the way Chase and Sparkle do -- no spatial reveal, just the per-slot
        # crossfade from the outgoing scene, at LONG_BLEND_S. Removing it from here also drops
        # it out of SCENE_ENTRY below, which is what turns off the soft handoff as well.
        # "fireworks": {"kind": "bloom"},
        "ocean":       {"kind": "bloom", "gate_strips": True},
        # Sparkle: no entry here at all (falls through to "every unlisted scene enters by plain
        # fade") — the 2026-09 ground-up rewrite (_sparkle_loop) seeds its shuffle-bag twinkle
        # with staggered random start offsets instead of a hard cut, so there's no separate
        # rollout treatment to add back the way earlier band/comet-era experiments needed. See
        # sparkle-strips-dark-and-mirror-dark-rollout memory for that history (superseded).
        # Mirror and Subdivide bloom centre-out like Ocean (2026-10-07: they rolled in "out to
        # in, need to reverse"). Were "converge".
        "mirror":      {"kind": "bloom", "gate_strips": True},
        "subdivide":   {"kind": "bloom", "gate_strips": True},
        # Rainbow and Aurora too (2026-10-07: "need rollouts like Ocean too. Currently they just
        # fade in"). Both paint every slot every frame, so the gate is all they need; their own
        # whole-stage 2-beat fade from the prior colours is gone.
        "rainbow":     {"kind": "bloom", "gate_strips": True},
        "aurora":      {"kind": "bloom", "gate_strips": True},
        "heartbeat":   {"kind": "bloom"},
        # The row scenes (2026-10-17) paint every slot every frame, so the gate is all they need.
        "shift":       {"kind": "bloom", "gate_strips": True},
        "layers":      {"kind": "bloom", "gate_strips": True},
        "normie":      {"kind": "bloom", "gate_strips": True},
        "core":        {"kind": "bloom", "gate_strips": True},
        "ghosts":      {"kind": "bloom", "gate_strips": True},
        "radar":       {"kind": "bloom", "gate_strips": True},
        "jellyfish":   {"kind": "bloom", "gate_strips": True},
        "ripple":      {"kind": "bloom", "gate_strips": True},
        # Front/Back/Left/Right/Center were retired 2026-10-12 for the Hold row. Stage (was
        # Center Front) is the one location scene left.
        "stage":       {"kind": "location", "direction": "converge"},
        "audience":    {"kind": "location", "direction": "converge"},
        # Split blooms centre-out too (2026-10-07: "roll out the primary color (plus sparkles
        # animating) everywhere and then start the animation"). Its own device-paced wipe ran on
        # the beat and could be cut short; the split line now waits for this reveal to finish.
        "split":       {"kind": "bloom", "gate_strips": True},
        "checkers":    {"kind": "author", "direction": "random"},      # random column direction
    }
    # Scenes that own their OWN spatial reveal and so deserve the soft handoff even though they
    # have no SCENE_ENTRY gate. Fireworks' comet IS its entry: the head "takes out" the old scene
    # as it passes (2026-09-16 request). Handoff eligibility used to be `SCENE_ENTRY.get(name)`
    # alone, so taking Fireworks out of SCENE_ROLLOUT in fc46253 -- done to kill a bloom reveal
    # the user did not want -- silently turned the handoff off with it. The outgoing scene was
    # hard-killed at the switch and the comet wiped a FROZEN SNAPSHOT of its last frame. Reported
    # 2026-09-20: "while sparkle is still sparkling, fireworks should take over as the comet
    # passes over the sparkles ... the first scene seems to pause as soon as fireworks start".
    # A set, not a SCENE_ROLLOUT entry: putting it back there would restore the bloom gate.
    SELF_REVEAL_SCENES = {"fireworks"}
    # How long the outgoing scene may stay alive under a self-revealing scene, as a multiple of
    # that scene's own reveal window. Fireworks' wipe finishes at anchor0 + (n-1)/speed, i.e.
    # STRIP_COMET_CROSS_FRAC (0.85) of a blast interval after the first blast, and that first
    # blast lands within one interval of the switch -- 1.85 intervals worst case. The scene
    # shortens this itself the moment the wipe actually completes (see _fireworks_strips), so
    # this is only the ceiling for a strip that never gets there.
    SELF_REVEAL_HANDOFF_MULT = 2.0

    # Back-compat view for _build_entry_gate's existing "kind" lookup — derived from
    # SCENE_ROLLOUT so the gate-driven scenes' entry style still has exactly one source of truth.
    SCENE_ENTRY = {name: cfg["kind"] for name, cfg in SCENE_ROLLOUT.items()
                   if cfg["kind"] in ("dissolve", "bloom", "converge")}
    # The other half of SCENE_ROLLOUT: the hand-authored cascades (_checkers_entry, the sched
    # loop in _split_loop, _location_entry). They reveal the stage slot by slot exactly like a
    # gate scene does, they just build their own schedule instead of reading _entry_gate -- so
    # they deserve the same soft handoff. Reported 2026-09-21: "going from fireworks to checkers,
    # the comets of fireworks pause as soon as the rollout starts". Derived from SCENE_ROLLOUT so
    # a new location scene is covered automatically.
    AUTHORED_REVEAL_SCENES = frozenset(
        name for name, cfg in SCENE_ROLLOUT.items() if cfg["kind"] in ("author", "location"))
    # Every scene that reveals itself: no _entry_gate, but still a spatial rollout.
    OWN_REVEAL_SCENES = frozenset(SELF_REVEAL_SCENES) | AUTHORED_REVEAL_SCENES
    # Ceiling on how long the outgoing scene may stay alive under an authored rollout. An
    # authored schedule is built INSIDE the scene thread from a randomly chosen track, so it
    # cannot be computed at switch time. _cascade_plan caps a bulb sweep at CASCADE_BUDGET_MAX
    # (6.0) beats and _strip_reveal_beats caps a strip's own reveal at STRIP_REVEAL_BUCKETS' last
    # bucket (5.5) beats, and the two run concurrently -- so no authored rollout outlasts this.
    # Each entry calls _end_outgoing_window() the moment it finishes, which is what normally
    # closes the window; this is only the backstop for a rollout that never gets there.
    AUTHORED_HANDOFF_BEATS = 7.0
    # Live crossfade rollout (soft handoff): switching INTO a SCENE_ENTRY scene keeps the
    # outgoing scene's thread alive so it keeps animating not-yet-revealed slots instead of
    # freezing them; each slot then blends from the outgoing scene's live color to the
    # incoming scene's color over BLEND_S right as the reveal front reaches it.
    # How long the stage takes to melt into Pulse, in beats. Pulse is where Auto Dim parks when the
    # room goes quiet, so this fade is the visual for "the music stopped" — at the original 2.0
    # beats (~1.2s at 100 BPM) it read as a cut rather than a settle. Both halves of the entry read
    # this ONE constant (the blocking bulb crossfade and the companion strip fade in _pulse_loop);
    # they must stay equal or the strips arrive somewhere the bulbs have not reached yet.
    #
    # Tied to the Auto Dim timing, and cut from 6.0 when that went to ~1.5s: _crossfade_in BLOCKS,
    # so at 6 beats (~3s at 120 BPM) the fade was twice the dim it was supposed to be illustrating
    # and became the dominant delay. It also made the point of the faster dim unreachable — coming
    # down to Pulse for a break and jumping to a new scene on the way out cannot happen inside a 3s
    # melt. If this is raised again, raise AUDIO_DIM_ENTER_S with it.
    # Default MID-SCENE color-change reapply for scenes with no bespoke choreography of their
    # own (see _live_color_eased): a quick wall-clock melt, not beat-tied, so it always feels
    # immediate regardless of tempo instead of a harsh snap on the very next render frame.
    COLOR_REAPPLY_FADE_S = 0.35
    # Scenes with no beat step and no wash to carry a new colour on: a colour press fades in
    # over COLOR_FADE_S instead (2026-09-23, user's pick: "~2s fade"). Pulse is the Auto Dim
    # scene — it used to fade over one whole breath (16-40s), which read as "the first tap does
    # nothing". Chase and Sparkle keep the 0.35s melt on purpose ("good as is").
    COLOR_FADE_S = 2.0
    FADE_COLOR_SCENES = frozenset({"dim", "rainbow", "aurora", "heartbeat"})
    # WASH scenes (2026-09-23, same request): a colour press sweeps across the stage in the
    # scene's own rollout order while the scene keeps moving underneath, instead of the whole
    # stage melting at once. These three take the order from their entry gate (bloom/converge);
    # Checkers builds its from its own entry schedule at its next flip, Split carries the colour
    # on its moving front, and the location scenes/All wash via _repaint_or_sweep.
    GATE_WASH_SCENES = frozenset({"ocean", "mirror", "subdivide"})
    # Every OTHER scene washes a colour press across the stage too (2026-10-18, "Tapping a new
    # color seems to wait and then suddenly change the color everywhere. I want it to rollout as
    # the scene rolls out"): in its entry order, by turning each not-yet-reached pixel's hue back
    # to the old colour in _set_slot (_wash_remap). These carry a press themselves (a gate wash,
    # their own schedule, a moving front, their own blast colour) or paint around _set_slot
    # (Pulse writes its bulbs with _set_light and fades its strips on its own thread).
    OWN_COLOR_WASH = frozenset({"ocean", "mirror", "subdivide", "checkers", "split", "stage",
                                "audience", "all", "everywhereallatonce",
                                "fireworks", "dim", "off"})
    REMAP_FADE_BLEND_S = 0.6    # per-light blend for FADE_COLOR_SCENES (they used to melt over 2s)
    BLEND_S = 0.2           # crossfade duration per slot, like a DJ's cross-fader
    # Chase/Sparkle-only entry blend (2026-09): both scenes skip the generic ~2s
    # STRIP_ENTRY_FADE_S rollout (see _set_scene_locked) — a separate STRIP-only mechanism (never
    # applied to bulbs in the first place). The plain BLEND_S=0.2s every scene's bulbs get was too
    # short to read as a fade at all (looked like an abrupt pop to full brightness) — bumped to
    # 0.5s, then per user request reverted back to the original 2s feel, just via this shorter/
    # simpler per-slot mechanism instead of the old STRIP_ENTRY_FADE_S machinery.
    CHASE_SPARKLE_BLEND_S = 2.0
    # Which scenes get that longer per-slot crossfade instead of the generic BLEND_S. These are
    # the scenes with no spatial reveal of their own: the whole of their entry IS this fade, so
    # it has to be long enough to read as one. Fireworks joined them 2026-09-16 when its bloom
    # reveal gate was removed (see SCENE_ROLLOUT). Read through _blend_s() only -- _set_slot and
    # _desc_active must never disagree about how long a blend lasts.
    LONG_BLEND_SCENES = {"chase", "sparkle", "fireworks"}
    # Sawtooth brightness envelope: on these mostly-one-color scenes, each light/segment snaps to
    # full the instant it gets a new color, then decays linearly toward the min-thumb floor over the
    # time until it's next due to change — highlighting the active change and dimming stale lights.
    # Rides INSIDE the brightness window (authors value in [BRI_REF_MIN..1] before _set_slot, so the
    # flash hits the max thumb and the floor hits the min thumb). Always on.
    SAWTOOTH_SCENES = {"split", "checkers", "disco"}
    # The colors Auto Scene picks from. Kept byte-for-byte identical to the UI's PRESETS row
    # (ui/index.html) -- eleven hues evenly spaced around the WARM wheel (warm_hue(i/11), see
    # WARM_WHEEL), 2026-10-18: four reds/ambers, four purples/pinks, two blues, one green. If these
    # two lists drift apart, Auto lands on colors that appear nowhere on the swatch row, and the
    # UI's swatch-match (PRESETS.findIndex on exact RGB) silently highlights nothing.
    # 2026-10-18 (later): the green went from a mint 146 deg to a deep 129 deg ("make the color
    # palet green a dark green") and the sky blue beside it from 195 to 185 ("slightly greener").
    # Both stay at full value: most scenes keep only a colour's hue and saturation, so a dimmer
    # RGB here would play dim in some scenes and full in others.
    # White is deliberately NOT here: it is the warmth knob's color, not a hue Auto should roll.
    AUTO_COLORS = [(255, 0, 0), (255, 70, 0), (255, 139, 0), (255, 209, 0),
                   (0, 255, 40), (0, 234, 255), (0, 58, 255), (71, 0, 255),
                   (181, 0, 255), (255, 0, 220), (255, 0, 110)]
    # Color used to change on its OWN 32-beat cadence, independent of the 64-beat scene-switch
    # window — so a color change could land mid-scene instead of alongside a scene change. User
    # asked (2026-08-26) for color to change only when the scene does; _auto_pick_color() is now
    # called directly from the scene-switch site in _auto_loop instead of on a separate timer.
    # 16-bar confidence window: every AUTO_WINDOW_BEATS (16 bars @ 4 beats/bar), Auto Scene
    # averages the audio tempo confidence sampled over that window (PLL-unlocked ticks count as 0
    # — see _auto_loop) and picks the next scene GROUP from the average, instead of rotating
    # blindly on a timer. A prolonged loss of lock naturally drags the average down to DARK with
    # no separate "how long has it been unlocked" timer needed. See _auto_choose_group.
    AUTO_WINDOW_BEATS = 64
    # "Scene length": how many windows Auto Scene stays on one scene -- 1x = 16 bars, 2x = 32,
    # 4x = 64 (see _auto_window_beats). Restored 2026-11-28 without the old "On Change".
    AUTO_SONG_WINDOW_BEATS = 10 ** 9      # "Whole song": a window no real set reaches
    # "song" and "mood": 0 = no timed window, see _auto_window_beats. Mood changes scene when the
    # music's vibe changes instead (_mood_tick).
    AUTO_LENGTHS = {"1": 1, "2": 2, "4": 4, "song": 0, "mood": 0}
    MOOD_MIN_AGE_BEATS = 4           # a vibe band must stand this long before the stage follows it
    # 2026-09: raised from 0.30/0.60 — tracking got good enough that confidence sat above 0.60
    # almost all the time, so DARK had effectively stopped firing. Shifted the whole scheme up:
    # DARK now needs genuinely uncertain tracking (<0.70) to fire, and CRAZY only becomes
    # reachable once tracking is quite confident (>=0.85 first-decision-guaranteed; 0.70-0.85 is
    # a coin flip between STANDARD/CRAZY, giving CRAZY a real chance starting right at ~70%).
    AUTO_CONF_DARK_MAX = 0.70   # window average below this -> DARK
    AUTO_CONF_NORMAL_MAX = 0.85  # below this -> STANDARD; at/above -> CRAZY (first decision after a
                                 # song start) or random(STANDARD, CRAZY) (every decision after that)
    # How long a gap after the last tap means "that was the final tap of the sequence" (see
    # note_tap_tempo_tap). Well under TapTempo.RESET_AFTER (4.0s, which starts a whole new tap
    # window) — this only needs to outlast the operator's own tapping rhythm, not their patience.
    AUTO_TAP_SETTLE_S = 1.2

    def __init__(self, virtual: VirtualDriver, real, tap: TapTempo):
        self.virtual = virtual
        self.real = real
        self.tap = tap
        self._stop = threading.Event()
        self._scene_lock = threading.Lock()
        self._thread = None
        # Scene-loop generation guard. Each _start() bumps _gen and swaps in a fresh
        # _stop event; a loop captures its generation in thread-local _tls.gen and runs
        # only while it matches _gen. This makes an abandoned loop (one whose join timed
        # out) exit on its next check instead of resurrecting when _stop is reused —
        # the root cause of two loops "stepping on each other" over the bulbs.
        self._gen = 0
        self._tls = threading.local()
        # Live crossfade rollout: on a soft handoff into a SCENE_ENTRY scene, the outgoing
        # scene's thread is kept alive (not killed) until the incoming scene's own entry gate
        # finishes revealing every slot (gate["until"], itself bounded by _cascade_plan's beat
        # budget) so it keeps animating the not-yet-revealed slots instead of freezing them. See
        # _is_current(), _set_scene_locked, _set_slot.
        self._outgoing_thread = None
        self._outgoing_gen = -1
        self._outgoing_deadline = 0.0
        self._outgoing_stop = None       # the outgoing generation's OWN stop Event — see
                                  # _retire_outgoing/_start's _runner. self._stop is reassigned
                                  # to a fresh Event on every _start(), so the moment a new scene
                                  # starts, an outgoing crossfade thread's *live* `self._stop`
                                  # lookups would silently start reading the WRONG (incoming)
                                  # generation's Event — nothing would ever wake it early, and it
                                  # could only notice it had been retired once its current
                                  # wait() call happened to time out on its own (which, for a
                                  # beat-quantized wait, can be hundreds of ms). Measured live
                                  # 2026-08-25: every crossfade retire hit _retire_outgoing's own
                                  # 0.15s join ceiling, because of exactly this — nothing was
                                  # rendering during that whole window, which is the "one scene
                                  # just freezes" symptom. Each thread now captures its OWN stop
                                  # Event once, in thread-local storage, at start time (see
                                  # _start), and _retire_outgoing signals THIS one directly.
        self._handoff_gen = -1          # the incoming gen a soft handoff was performed for
        # Per-frame render caches. Both exist because their contents are invariant across the
        # slots of one frame but were being recomputed per slot — together 40% of the scene
        # loop in the 2026-09-09 profile. See _bri_new_v_table / _dark_rest_rgb.
        self._bri_tbl = {}              # strip(bool) -> (key, 256-entry table, ceiling, eff_min)
        self._breathe_cache = None      # (20ms bucket, (ceiling, eff_min), rgb)
        self._reveal_claimed = set()    # slots the incoming scene has claimed this switch
        self._reveal_claimed_at = {}    # slot -> monotonic time of claim, for the blend window
        self._outgoing_live_color = (180, 0, 255)   # outgoing scene's frozen live_color/drift_amount
        self._outgoing_drift_amount = 0.5           # (see the live_color/drift_amount properties)
        self._strip_seg_outgoing = set()   # (ip, seg) still owned by the outgoing generation —
                                            # exempt from the entry-fade slew, see _slew_toward
        self._drift_gen = 0
        self._last_frame_t = time.monotonic()   # monotonic time of last send to bulbs
        self._stall_count = 0                    # scene-stall auto-restarts (diagnostics)
        self._last_stall = None                  # wall-clock ts of last stall
        self._last_stall_mono = 0.0              # monotonic ts of last stall (cooldown)
        self.current = "off"
        self.staged_color = (180, 0, 255)   # purple on startup (was white)
        self.live_color = (180, 0, 255)
        # White warmth knob: 0 = HIGHLIGHT_BULB_WARM_WHITE, 1 = COOL_WHITE_RGB. Eased alongside
        # the brightness scalars by the same _brightness_ease_loop/thread (see _warm_white()).
        self.white_warmth = 1.0
        self.white_warmth_target = 1.0
        # Front White (main page switch + Admin amount): the Stage Front row mixed toward white
        # in the rotation scenes ("Need to add more white to the scenes we have, specific in the
        # first stage row ... Not bright white or at full brightness, just white at current
        # scene brightness ... applies to scenes in rotation but not special", 2026-10-17).
        self.front_white_on = False
        self._spot_prev = set()
        self._spot_flash = {}        # addr -> monotonic time its Pointing flash ends
        self.spot_lights = {}        # spot -> set of stationary-light addresses dedicated to it (settings spot_lights)
        self._front_white_cache = (0.0, frozenset())
        self._live_color_is_white = False   # staged color IS the white swatch, so it must follow
                                            # the knob live rather than being a frozen RGB
        self.scene_speeds = {}
        self.scene_drifts = {}
        # Stage-map row layout: number of rows, 1–4 (see SLOT_* and _row_slots). 1 = single row,
        # 2 = front/back (the original Stage). 3/4 add the Background and/or Audience rows. Shared
        # via /state so every device shows the same config; persisted in settings.json.
        self.row_layout = 2
        # For a 3-row stage, which outer row is present: 'audience' (front) or 'background' (back).
        # 3 is just 4 with one outer row dropped. Ignored for 1/2/4-row layouts.
        self.row_variant = 'audience'
        # Columns per row for a true R×C grid (R ≥ 3). 0 → derive from the light count (n // rows).
        # Required for column-aligned waves once there are 3–4 rows; set when the grid is mapped.
        self.grid_cols = 0
        # Bumped once per _build_slots(). The rig's SHAPE only changes when the map does, so
        # /state's rig_map is built against this and then served from cache — a description of
        # the configuration must never become a per-poll cost the way a live colour list is.
        self._map_gen = 0
        self._rig_map_cache = (-1, None)
        # Smoothness controls (live-tunable via /fps, persisted). target_fps = how fast the animation
        # loops compute frames (sim smoothness + sampling resolution; CPU-only, no bulb risk).
        # Was 24 (a conservative original default, never actually measured against real CPU
        # headroom). Live-tested 2026-08-27 on the router with the two heaviest effects (Ocean's
        # per-pixel colorsys, Fireworks' many-segment animation) running for 90s each: cpu_load1
        # stayed ~2.8-3.0 at both 24 and 40, audio_backlog_s/shed_rate unchanged — 40 costs nothing
        # measurable on this hardware, so it's now the default instead of something to manually crank.
        self.target_fps = 40.0
        self.strip_flush_hz = 40.0
        # See STRIP_MOTION_SLEW_S. 0 restores the old hard-snap behaviour exactly.
        self.strip_motion_slew_s = self.STRIP_MOTION_SLEW_S
        # Lever B master switch, ON by default (2026-09-16) and persisted. On, a strip segment
        # running a sawtooth envelope is described to the workers ONCE per behaviour change and
        # evaluated on their own 40Hz ticks, instead of being repainted by the render loop every
        # frame. Off, every strip is driven exactly as it was.
        #
        # It shipped off on 2026-09-09 because the arithmetic was proven byte-for-byte identical
        # (hil/test_envelope_parity.py) but nobody had LOOKED at the rig with it on. Both of
        # those have since been answered, so the default follows:
        #   - by eye, on the rig, Disco with desc_segs=60: "feels pretty on time and working
        #     well" (2026-09-09).
        #   - by measurement, on the Pi, a 50-rope sim (2026-09-16): recipes off renders the
        #     scene loop at 12Hz with a 61ms body against a 25ms budget; recipes on holds a flat
        #     40.0Hz with a 1.7ms body and zero late frames. Nothing else tested comes close —
        #     lowering target_fps does not help at all, because the loop is body-bound, not
        #     pacing-bound (fps20 measured SLOWER, 9Hz).
        # This is what makes a 30+ rope rig possible at all, so it is no longer opt-in. Still a
        # live switch and still persisted: "that looks wrong" is one POST, not a rollback.
        self.strip_recipes_enabled = True
        # Wake a beat-locked scene loop ON the grid boundary instead of at whatever frame happens
        # to follow it (see _frame_wait_dt's beat_s argument). ON by default — an edge that lands
        # late is a defect, not a look — but live-switchable and persisted so the rig can be A/B'd
        # against the old behaviour in one deploy, and so "that looks wrong" is one POST to undo
        # rather than a rollback. Same reasoning as strip_recipes above.
        self.beat_edge_snap = True
        # Whether recipes were live on the previous frame — the edge matters, because turning
        # them off has to SCRUB them, or the workers keep evaluating stale envelopes while the
        # render loop paints over the top and the two fight.
        self._desc_live = False
        # Last (bri_min_strip, bri_max_strip, live_color) published to the workers — see
        # _desc_publish_bri. None means nothing has been published, which read_bri() reports
        # honestly rather than defaulting to a made-up window.
        self._desc_bri_key = None
        # Fireworks' published comet tail: the key it was published under, and main's own copy
        # of (tail_len, grad, fall) so _desc_ui_color can evaluate a comet without the workers
        # writing their frames back. See _desc_publish_comet.
        self._desc_comet_key = None
        self._desc_comet_tbl = None
        # The comet train's launch interval, kept beside the tail for the same reason: the UI
        # re-evaluates a comet recipe itself (_desc_ui_color) and needs every input the worker
        # has, or /state draws a different comet from the one on the wall.
        self._desc_comet_period = 0.0
        # Monotonic time of the newest slot claim — see _set_slot / _desc_active.
        self._reveal_last_claim = 0.0
        # (ip, seg) -> the recipe currently on the bus for it. Main's own copy of what it told
        # the workers, so /state can re-evaluate it for the UI — see _desc_ui_color.
        self._desc_state = {}
        # Why the last frame was NOT described, or "" if it was. A boolean switch plus a
        # flat result is not diagnosable: "recipes are on but nothing got faster" has half a
        # dozen possible causes and they are all invisible from outside the process.
        self._desc_veto = "off"
        # Brightness windows — live (eased) values + their ease targets. See BRI_REF_MIN /
        # BRI_EASE_S and _bri_apply(). Persisted as top-level keys in settings.json.
        # Split into independent strip/bulb pairs (2026-09 request, was one shared pair) — each
        # device type now has its own slider, so bulbs no longer need the "half rate" ceiling
        # compensation the old shared control required (see _bri_apply's old comment, removed).
        self.bri_min_strip = 0.0    # 0 → STRIP_REF_MIN floor after the strip remap (see _bri_apply)
        self.bri_max_strip = 1.0
        self.bri_min_bulb = 0.0     # 0 → BRI_REF_MIN floor after the [BRI_REF_MIN..1] remap
        self.bri_max_bulb = 1.0
        self.bri_min_strip_target = 0.0
        self.bri_max_strip_target = 1.0
        self.bri_min_bulb_target = 0.0
        self.bri_max_bulb_target = 1.0
        # Wired DMX pars get their own window (2026-10-10): a par is far brighter than a bulb at
        # the same value, so sharing the bulb slider meant one could never be set for the other.
        # Same curve as a bulb (BRI_REF_MIN floor) — _bri_apply(strip="dmx").
        self.bri_min_dmx = 0.0
        self.bri_max_dmx = 1.0
        self.bri_min_dmx_target = 0.0
        self.bri_max_dmx_target = 1.0
        # Moving heads get a window of their own too (2026-10-12): a 50W beam into the ceiling is
        # a different animal from a par on the stage. Same bulb curve -- _bri_apply(strip="head").
        self.bri_min_head = 0.0
        self.bri_max_head = 1.0
        self.bri_min_head_target = 0.0
        self.bri_max_head_target = 1.0
        # The borrowed Hex Pars too (2026-11-02): six LEDs, a different brightness from the
        # Fixed pars. Same bulb curve -- _bri_apply(strip="hex").
        self.bri_min_hex = 0.0
        self.bri_max_hex = 1.0
        self.bri_min_hex_target = 0.0
        self.bri_max_hex_target = 1.0
        # The Color-Wheel swivels (2026-12-26): a brighter lamp than the RGB+Laser ones, so its own window
        self.bri_min_wheel = self.bri_min_wheel_target = 0.0
        self.bri_max_wheel = self.bri_max_wheel_target = 1.0
        self._bri_gen = 0
        self._bri_stop = threading.Event()
        self._bri_thread = None
        self.beat_sync = False
        self.phase_origin = time.time()
        self._last_align_t = 0.0   # rate limit for _align_to_audio_beat
        self._align_want = None    # last err _align_to_audio_beat is accumulating agreement toward
        self._align_votes = 0      # consecutive calls _align_want has agreed with itself
        # Output-latency compensation. The Govee bulbs physically change ~this long AFTER we
        # send a frame, so beat-aligned scenes fire each beat's frame this much EARLY so the
        # visible change lands ON the beat (not ~100ms late). Tunable via settings.json
        # "beat_latency_s" — refine on the rig. Applied as a phase shift in _next_beat_wait,
        # so tapping still feels live (a constant offset, no per-tap glitch).
        self.beat_latency = 0.10
        self.pending_scene = None
        self.pending_reason = "?"   # provenance tag carried to the beat-synced switch
        self.pending_color = None   # a colour riding that switch (see _set_scene_locked's `color`)
        self._switch_timer = None
        # An async scene-switch worker (queue + background thread) used to live here, added
        # because a switch's cost (~0.3-0.5s: thread joins, entry setup, first sends) ran INSIDE
        # the single-threaded HTTP handler and held up every other request for that long. Removed
        # 2026-08-28: the server is threaded now (ThreadingHTTPServerImpl), so a request_scene()
        # call blocking its own handler thread no longer blocks anyone else — and the worker's
        # single latest-wins slot had become a genuine race once two /scene POSTs could actually
        # run concurrently (see the HTTP handler's /scene/ comment for the "undo" bug this caused).
        # The HTTP handler now calls request_scene() directly; concurrent presses serialize through
        # self._scene_lock (in set_scene) instead of an unguarded shared dict write.
        self.drift_amount = 0.5
        self._drift_anchor_h = 0.0
        self._drift_stop = threading.Event()
        self._drift_thread = None
        self._drift_lock = threading.Lock()   # serializes _stop_drift/_restart_drift/_start_return_glide —
        # the drift slider's `input` event posts /drift on every pixel of drag with no debounce, so
        # concurrent HTTP handler threads used to race on self._drift_thread unguarded. Confirmed cause
        # of a real crash (AttributeError: 'NoneType' object has no attribute 'join' when one thread's
        # _stop_drift() nulled _drift_thread out from under another thread's in-flight check-then-join),
        # and the likely trigger for a rarer CPython 3.6.5 crash where a burst of concurrent
        # Thread.start()/join() calls hit an internal KeyError in threading._bootstrap that took down
        # the whole process (seen twice: 2026-08-30 and 2026-08-31).
        self._gliding = False          # True while a drift→0 return-glide thread is running
        self._prev_staged = None
        self._prev_live = None   # actual on-screen color (may be mid-drift) at the moment of change
        self._rollout_until = 0.0   # monotonic; colour drift paused until then (_rollout_end)
        self._color_wash = None     # a running colour wash, see _start_color_wash
        self._color_changed_at = None
        # Set on a discrete user/auto color change; a scene's maintenance loop sees it and
        # flows the new color in via the scene's own sequence (instead of an all-at-once
        # snap), then clears it. Drift ticks leave it alone — only big jumps flow in.
        self._color_dirty = False
        # Indices the active location scene owns. The scene's maintenance loop and the
        # drift/color-change push both write THIS set (flat) so they never paint
        # conflicting frames over each other. Empty = no location scene running.
        self._active_indices = []

        # Hold-to-highlight: stage indices the user is pressing. While held, _set_light
        # pins them to full brightness (hue preserved) so they spotlight whatever the
        # scene is painting, without dimming/strobing/going off with the rest.
        self._highlight = set()
        # device index -> [mic slot, ...]. Inverted from settings.ui24's mic_lights slot list at
        # load time, because the question asked on every light write is "which singers own THIS
        # device" and answering that from the settings shape would be a scan per light per frame.
        self._mic_lights = {}
        # The mapping as CONFIGURED (channel -> devices), kept beside the inverted lookup table.
        # The UI assigns by channel and the render path asks by device; publishing only the
        # inverted form would make the picker reconstruct the operator's own input, which is how
        # a UI and a server start disagreeing about what was set.
        self._mic_lights_cfg = []
        self._beat_channels = []   # mixer channels carrying kick/snare; labels the Inputs meters
        self.mic_light_enabled = True
        self._mic_held = set()     # devices currently held BY A LIVE MIC past its threshold
        # slot -> monotonic deadline. A slot whose gate has shut counts as live until its
        # deadline passes (MIC_HOLD_S), which is what keeps a light up across the gaps between
        # words. The gate itself is instantaneous by design — see ui24_audio._MicGate.
        self._mic_release_at = {}
        self._ui_highlight = set() # devices the operator is pressing, tracked separately so the
                                   # two sources can be unioned -- see _apply_highlight_union
        self._mic_stop = threading.Event()
        self._mic_wake = threading.Event()   # set when the config changes, so parking the loop
                                             # (below) never delays arming it
        self._tm_hold = None       # open HOLD timeline interval, if any (see _tm_track_hold)
        self._tm_hold_peak = 0
        self._tm_hold_changes = 0
        self._tm_tapchase = None   # open TAPCHASE timeline interval, if any
        self._highlight_ts = 0.0   # monotonic time of the last non-empty highlight refresh
        self._roll_err_t = 0.0     # last roll_tick error logged, and how many were
        self._roll_err_n = 0       # suppressed since — see _roll_pump_loop
        self._highlight_fade = {}  # dev -> {'mode': 'in'|'out', 't0': monotonic, 'from': (r,g,b)}
        # Per-segment ("Strip" unchecked) holds: (dev, seg 1-based) tuples the user is pressing on
        # individual segment circles — each boosts JUST that segment (the naive bulb-hold, applied
        # to whichever segment was tapped). No rollout; the tapped segment is the only one lit.
        self._highlight_segs = set()
        # Hold-a-strip rollout state for continuous strips: dev -> {'t0': press monotonic,
        # 'rel': release monotonic|None, 'n': segment count}. Created on press, 'rel' stamped on
        # release, retired by the roll pump once the dark wave has passed the last segment. Governs
        # the rollout INDEPENDENTLY of self._highlight so the reverse wave keeps animating after
        # the finger lifts (dev leaves self._highlight the instant the release POST lands).
        self._strip_roll = {}   # dev -> list of comets {'t0','rel','n','step'} (see set_highlight)
        # Persistent rollout pump: idles cheaply until a strip is rolling, then repaints its
        # segments at ~30 Hz so the bright/dark waves advance even on a static scene. A persistent
        # thread (vs. spawn-on-demand) avoids a start/stop race that could strand a fresh rollout.
        self._roll_pump_thread = threading.Thread(target=self._roll_pump_loop, daemon=True)
        self._roll_pump_thread.start()
        # Mic lights: polls the capture child's per-slot gates and turns "this input is live"
        # into a hold. Started here rather than at first assignment so a slot configured later
        # (or re-pointed mid-show over /mic_lights) needs nothing restarted to take effect.
        self._mic_thread = threading.Thread(target=self._mic_light_loop, daemon=True)
        self._mic_thread.start()
        # Moving heads: position, ring and laser (HeadMotion). Sleeps while no head is set up.
        self.heads = HeadMotion(self)
        self.fog = FogMachine(self)

        # Hold/preview: when a scene button is HELD (and on release back to the prior scene),
        # the UI sets the scene "instant" so it snaps straight to its steady pattern with no
        # entry roll-out. Hold (to or from) is the ONLY thing that skips roll-outs.
        self._instant = False

        # Auto mode (server-side shared cycler) — see class constants above. Targets are
        # beat INDICES (from the tap-tempo grid, see _beat_index), not wall-clock times,
        # so changes land exactly on a beat instead of drifting within a poll window.
        self.auto_on = False
        self._auto_window_next_beat = 0
        self._auto_window_conf_sum = 0.0   # 16-bar confidence-window accumulator (see _auto_loop)
        self._auto_window_conf_n = 0
        # True from a song start (SONG_START, Auto-Dim resume) or an Auto Scene enable until the
        # FIRST window-boundary decision fires; only changes which branch a high-confidence
        # average takes (CRAZY outright vs random(STANDARD, CRAZY) on every decision after). See
        # _auto_choose_group.
        self._auto_first_decision = True
        self.auto_length = "1"          # Scene length: "1" | "2" | "4" | "song" | "mood" (_auto_window_beats)
        self.mood_hears = "drums"       # what Mood is treating the feed as ("drums" | "mix"), worked out from the sound
        self._mood_sense = None
        self._mood = None               # the Vibe measure, built when Mood is first on (_mood_tick)
        self._mood_applied = None       # band the stage was last moved to; None = nothing yet
        self._mood_pending = None       # band waiting for the next bar line
        self._mood_last_bar = -1
        self._mood_seen = None          # band the measure showed last tick, and the beat it began
        self._mood_since = 0
        self._mood_t = 0.0
        self._mood_resync = True        # after a park/hold, adopt the current band without a pick
        # Last group a window boundary actually decided on ("DARK"/"STANDARD"/"CRAZY"), None before
        # the first decision. Published in /state (see _auto_state_readout) so the UI can show
        # what Auto Scene is doing, not just that it's on.
        self._auto_current_group = None
        # Whether the room is currently "silent" for Auto Scene's own purposes — set/cleared in
        # _beat_pulse_loop off the SAME quiet_since/loud_since debounce Auto Dim uses, but
        # deliberately independent of silence_fallback_enabled: Auto Scene's own readout and its
        # "any silence resets to normal" rule must work whether or not Auto Dim is switched on.
        self._auto_silent_active = False
        self._tap_settle_timer = None   # see note_tap_tempo_tap: fires once tapping goes quiet
        self._auto_scene_history = []   # last few scenes, to avoid immediate repeats
        self._auto_color_history = []   # last few color indices, to avoid immediate repeats
        # Global (no per-user/session concept in this app) set of scenes Auto Scene is allowed to
        # pick — every other AUTO_SCENES member stays manually selectable, just excluded from the
        # random rotation. Defaults to everything favorited so a fresh install behaves exactly like
        # today until the operator un-favorites something. See _set_favorite/_auto_pick_scene.
        # (Each row's first FAVORITE_ROW_MAX: rows hold 5 since 2026-10-17 and the board shows 4.)
        self.favorite_scenes = set(load_settings().get(
            "favorite_scenes", [n for names in self.SCENE_GROUPS.values()
                                for n in names[:self.FAVORITE_ROW_MAX]]))
        # Moire became Ghosts (2026-10-18, "Moire is too dark and unpronouncable"): a saved
        # Moire favorite stays a favorite under the new name.
        if "moire" in self.favorite_scenes:
            self.favorite_scenes = (self.favorite_scenes - {"moire"}) | {"ghosts"}
        # Safety net for a SCENE_GROUPS reshuffle (2026-09-19 moved every scene to a different
        # row). favorite_scenes is a flat set of scene NAMES, so it survives a regrouping intact
        # -- but a row can come out of it with zero favorites, and that row then silently never
        # plays again. set_favorite refuses to create that state; only a regroup can. _favorite_pool's
        # `or list(names)` fallback keeps it from crashing, which is exactly what would hide it.
        # Re-favorite a row we find empty rather than leaving it dead.
        for _names in self.SCENE_GROUPS.values():
            if not any(_s in self.favorite_scenes for _s in _names):
                self.favorite_scenes.update(_names[:self.FAVORITE_ROW_MAX])
        # Hold favorites live under their own key: favorite_scenes predates the Hold row, so a
        # missing key must mean "never chosen" (show the first 4), not "none".
        _hold = load_settings().get("favorite_hold")
        # Stars left the Hold row for Dark (2026-10-17) and Strobe joined it: a saved Hold pick
        # of Stars becomes Strobe, so the row keeps the same number of buttons.
        if _hold is not None and "stars" in _hold and "strobe" not in _hold:
            _hold = [("strobe" if s == "stars" else s) for s in _hold]
        # Wave is gone (2026-10-18): a saved Wave pick goes to the first Hold scene not already
        # shown, so the row keeps its count.
        if _hold is not None and "wave" in _hold:
            _spare = [s for s in self.HOLD_SCENES if s not in _hold]
            _hold = [s for s in _hold if s != "wave"] + _spare[:1]
        # Hollywood left the Hold row (2026-10-31): same as Wave, its slot goes to a spare.
        if _hold is not None and "hollywood" in _hold:
            _spare = [s for s in self.HOLD_SCENES if s not in _hold]
            _hold = [s for s in _hold if s != "hollywood"] + _spare[:1]
        self.favorite_hold = set(s for s in (_hold if _hold is not None
                                             else self.HOLD_SCENES[:self.FAVORITE_ROW_MAX])
                                 if s in self.HOLD_SCENES)
        if not self.favorite_hold:      # saved empty before the Hold row kept one (2026-10-18)
            self.favorite_hold = set(self.HOLD_SCENES[:self.FAVORITE_ROW_MAX])
        self._auto_thread = threading.Thread(target=self._auto_loop, daemon=True)
        self._auto_thread.start()

        # Hold-current-scene tap chase (see class constants above). A pure overlay on top of
        # whatever scene is already running — never kills/restarts it. Direction is chosen fresh
        # each time the hold starts and held constant for the whole press.
        self._tapchase_active = False
        # Holding the All button (from another scene, or on All itself): paint it at full
        # brightness while held. See _all_rgb; cleared by the next /scene request or tapchase_stop.
        self._all_full = False
        # The hold also strobes the scene (see _hold_strobe_tick): None = not strobing, else
        # [lit parity, last half-tick index, dark now].
        self._hold_strobe = None
        # Which hold this is (set by tapchase_start): True = the strobe (Crazy and Hold rows),
        # False = the comets (Dark, Standard, the Normal row). HeadMotion reads it too.
        self._tapchase_strobe = False
        self._tapchase_comets = True
        # Set by tapchase_start(). Lets the loop park on a long wait while no hold is engaged
        # instead of waking 50x/second to read one boolean — see _tapchase_loop.
        self._tapchase_wake = threading.Event()
        self._tapchase_dir = 1
        self._tapchase_pos = 0
        self._tapchase_last_half = None
        self._tapchase_thread = threading.Thread(target=self._tapchase_loop, daemon=True)
        self._tapchase_thread.start()

        # Strips / multi-zone devices. A strip is a spatial EXTENSION of the 2D grid: segment 1
        # sits on its mapped cell, segments 2..N march outward along an axis set by its row, so a
        # scene flows continuously off the floods into the strip. The user still sees ONE cell per
        # device (a square); the N segments + grid extension are entirely under the hood.
        self.strips = StripDriver()    # one instance drives every strip (keyed by IP)
        self._seg_counts = {}          # stage_idx -> segment count N (1 = flood; >1 = multi-zone)
        self._strip_indices = set()    # mapped indices whose device has >1 segment
        self._prev_bulb_ips = set()    # ips the last _resolve_seg_counts filed as bulbs
        self._comet_strip_indices = set()  # subset of _strip_indices NOT per-segment placed —
                                            # only these get continuous-strip comet/blob animation
        self._strip_dir = {}           # stage_idx -> +1/-1 (which end is segment 1); persisted
        # Per-segment ("Strip" unchecked) placement: a multi-segment device whose SKU is in
        # sku_per_segment isn't a single grid-extension square — each segment is an individually
        # mapped light (N circles). _seg_placements[ip] = [cell per segment] (seg 1 first); the
        # device still streams ONE ordered razer frame, only each segment's (x,y) is user-chosen.
        self._per_segment_skus = set() # retired 2026-09-10, always empty — see _resolve_seg_counts
        # A "string of discrete bulbs" SKU (permanent outdoor eave lights, pathway stake lights,
        # etc. — physically separate fixtures on one addressable line, not a continuous flexible
        # strip) still anchors/places and comets like any other strip, but its brightness should
        # floor/curve like a BULB (STRIP_REF_MIN's 1% floor reads as basically off on a single
        # discrete fixture, unlike a dense continuous strip where 1% of many adjacent LEDs still
        # glows visibly). See sku_bulb_string (settings) / _bulb_string_indices.
        self._bulb_string_skus = set()  # SKUs in sku_bulb_string (loaded in _resolve_seg_counts)
        self._bulb_string_indices = set()  # mapped stage indices whose SKU is in the set above
        self._seg_placements = {}      # ip -> [stage_idx per segment]  (loaded in _resolve_seg_counts)
        # ip -> {0-based segment indices "don't use this light" excluded}. Those indices' cell in
        # _seg_placements is a BACKFILLED alias of a real neighboring segment (kept only so the
        # per-segment color-array protocol stays the right length) — they must never actually be
        # driven, or the real, working LED at that physical segment lights up live even though the
        # map shows nothing there. Enforced in _strip_flush_loop. (loaded in _resolve_seg_counts)
        self._seg_disabled = {}
        # Slot space (see _build_slots): the expanded render array. Empty until a map resolves.
        self._slots = []               # list of (device_idx, seg)  seg=0 flood, 1..N strip segment
        self._slot_xy = []             # parallel (x, y) per slot
        self._row_x = {}               # dev -> (left_x, width) along its row (see _row_x_layout)
        self._dev_anchor = {}          # device_idx -> its representative slot (for the UI square)
        self._slot_seg_pos = {}        # strip slot_idx -> spatial index within its device
        self._dev_slot_lists = {}      # device_idx -> [slot_idx, ...] (filled by _build_slots; empty
                                       # pre-map so _dev_slot_list's device-space fallback works)
        self._per_seg_cell_slot = {}   # stage cell -> render slot, for per-segment placed segments —
                                       # device-space code routes these cells to their segment slot so
                                       # each placed segment behaves as its own bulb (see _set_cell)
        self._per_seg_dev_cells = {}   # device_idx -> [cell per segment] for per-segment devices
        # Strip output buffer: scenes write the latest per-segment colors here (never straight to the
        # wire); a steady flush thread streams each strip's buffer as ONE whole-strip razer frame per
        # tick. This decouples wire cadence from scene write cadence — killing the stale/laggy desync
        # the old per-call StripDriver.fill (1 s keepalive + rate cap) produced when a scene touched
        # the strip index only intermittently.
        self._strip_buf = {}           # ip -> [(r,g,b) | None per segment]  latest pending colors
        # Parallel to _strip_buf: True where that segment is a DARK_REST_SCENES background rest
        # rather than the scene's own hero pixel, so the beat flash can skip it (see _bri_apply).
        self._strip_rest_buf = {}
        self._strip_raw_buf = {}       # slot -> (r,g,b,on) RAW pre-_bri_apply target, for entry blends
        # Strip slew (soft transition): on the abrupt all-at-once scenes (all/checkers/everywhere/
        # location) a strip should EASE to its new colors over ~_strip_slew_s instead of hard-cutting.
        # The flush loop ramps a per-ip "wire" color toward the buffer target. 0 = snap (exact old
        # behavior — off/strobe and the self-smoothing animated scenes keep it 0). Set per scene in
        # _set_scene_locked. Bulbs are untouched (they already cascade and are command-rate-limited).
        self._strip_slew_s = 0.0       # 0 = instant; >0 = ease-to-target seconds (~full fade)
        self._strip_entry_until = 0.0  # monotonic deadline of the scene-entry fade window (see STRIP_ENTRY_FADE_S)
        self._strip_dim_until = 0.0    # monotonic deadline of the brief STRIP_ENTRY_FROM_BLACK dim-down
                                       # ease (see _set_scene_locked / STRIP_DIM_EASE_S) — 0 = inactive
        self._strip_dim_target = {}    # ip -> [(r,g,b) floats] the dim-down ease's target, while active
        self._strip_dim_frac = 0.0     # that target as a fraction of the displayed color (worker path)
        self._entry_gate = None        # active reveal gate {'reveal': {slot: t}, 'until': t} or None (see SCENE_ENTRY)
        self._gate_strips_flag = False  # does the current scene's entry gate also stagger strip
                                        # segments (True) or leave them always-live (False)? — see
                                        # SCENE_ROLLOUT's "gate_strips" key and _build_entry_gate
        self._strip_wire = {}          # ip -> [(r,g,b) floats]  currently-displayed color (flush-thread)
        # Multi-core strip output (see strip_worker.StripBus). None = the original
        # single-process path, which stays the default and the fallback; set up by
        # _strip_workers_start when --strip-workers is non-zero. Everything that writes strip
        # colors mirrors into the bus when it exists, so the two paths never diverge and the
        # switch is a restart, not a rewrite.
        self._strip_bus = None
        # A plain threading.Event, not a multiprocessing one: with spawned workers nothing
        # across a process boundary waits on this — a worker stops when its control pipe closes
        # — so its only job is to stop the watchdog thread promptly, and to be waitable so the
        # 2s cadence can be driven at test speed.
        self._strip_worker_stop = threading.Event()
        self._strip_worker_stop.set()
        self._strip_worker_n = 0
        self._strip_worker_procs = []   # one subprocess.Popen per worker; stdin is its control pipe
        self._strip_worker_born = []   # per-worker launch monotonic, for the relaunch cooldown
        self._strip_worker_deaths = []  # per-worker recent death times, for the give-up rule
        self._strip_cfg_dirty = True   # push the ip/delay/bridge/disabled config on the next tick
        self._strip_cfg_last = None    # last pushed config, so we only send real changes
        self._strip_cfg_next_check = 0.0
        self._strip_n = {}             # ip -> resolved segment count (from _build_slots)
        # A plain Lock. It was briefly a _WaitLock, to test the theory that this lock — taken
        # once per SEGMENT per frame by _strip_write_seg, while /state rebuilds hold it to copy
        # the whole buffer — was the ~90ms per frame that cpu_scene could not account for.
        # Measured on the live rig: **0 contended acquires out of 15,271**. The theory is dead,
        # and the wrapper's own per-acquire cost showed up in the sampler at a few percent of
        # the scene loop, so it comes back out. _WaitLock stays in the module (with
        # hil/test_frame_phase_instrument.py) as the instrument to swap back in if contention
        # is ever suspected again — at 100x15 this becomes 1500 acquisitions per frame and the
        # answer could change.
        self._strip_lock = threading.Lock()
        self._strip_keys = {}          # ip -> [(ip, seg), ...], see _paint_strip
        self._bus_outg_last = {}       # (ip, seg) -> last pushed outgoing flag; see _bus_outgoing
        self._bus_rest_last = {}       # (ip, seg) -> last pushed resting flag; see _bus_write_rest
        self._strip_mapping_suppress = set()  # IPs the flush loop must skip during the mapping chase
        self._strip_flush_stop = threading.Event()
        self._strip_flush_thread = threading.Thread(target=self._strip_flush_loop, daemon=True)
        self._strip_flush_thread.start()
        # Liveness watchdog for razer-armed strips (event-driven re-arm — see _strip_watchdog_loop):
        self._strip_watch_stop = threading.Event()
        self._strip_watch_thread = threading.Thread(target=self._strip_watchdog_loop, daemon=True)
        self._strip_watch_thread.start()
        # Per-device output delay (calibrated in the Devices menu, see _resolve_device_delays):
        # multi-segment strips default to DEVICE_DELAY_DEFAULT_STRIP_S since they visibly react
        # faster than the bulbs on the same rig; every other device defaults to 0 (no queue, no
        # extra latency) unless explicitly overridden per-SKU.
        self._dev_delay = {}           # device_idx -> delay seconds (bulbs + strips alike)
        self._strip_delay = {}         # ip -> delay seconds (strip flush loop keys by ip)
        # ips currently under settings.bridge_prefixes — refreshed by _strip_watchdog_loop
        # (already reloads bridge_prefixes every STRIP_WATCH_S), read by _strip_flush_loop to
        # pick each strip's keepalive without ever touching disk from the 40Hz hot loop.
        self._bridge_strip_ips = set()
        # _stage_lighting_process_count()'s own docstring called it "cheap enough to check every
        # /state poll since /proc is small on this router" — measured live 2026-08-29 as false,
        # the same category of mistake as "iwinfo is local/free": listing /proc and opening every
        # PID's cmdline costs ~180-320ms on this router (spiked to 1044ms once), the dominant cost
        # left in /state's rebuild after the strip-flush/beat-pulse fixes (see
        # [[chronic-cpu-load-strip-flush-beat-pulse]]). The double-spawn race this exists to catch
        # is already fixed (see [[audio-capture-double-spawn-race-fixed]]), so real-time
        # per-request freshness was never actually needed — _signal_monitor (runs every
        # SIGNAL_SAMPLE_S) refreshes this instead; /state just reads it.
        self._cached_proc_count = 2
        self._cached_worker_count = 0
        self._cached_zombie_count = 0
        # signal_levels() used to call _ip_to_mac() (reads DHCP leases + /proc/net/arp) fresh on
        # every /state rebuild — measured 2026-08-29 at 18-50ms per call, the new dominant cost
        # once the KEEPALIVE_S/poll/proc-scan fixes landed. Same fix shape as _cached_proc_count
        # above: _signal_monitor already calls _ip_to_mac() itself every SIGNAL_SAMPLE_S for its
        # own EMA bookkeeping, so it stashes the result here instead of /state recomputing it.
        self._cached_ip_to_mac = {}
        self._bulb_delay_buf = {}      # device_idx -> deque[(ts, r, g, b, on, force)]
        self._delay_flush_stop = threading.Event()
        self._delay_flush_thread = threading.Thread(target=self._bulb_delay_flush_loop, daemon=True)
        self._delay_flush_thread.start()
        self._idle_reassert_stop = threading.Event()
        self._idle_reassert_thread = threading.Thread(target=self._idle_reassert_loop, daemon=True)
        self._idle_reassert_thread.start()
        # Beat Light rides that same delay line on strips — see _set_pulse_blend. Blend/cap
        # changes destined for self.strips queue here and land _pulse_strip_lag seconds late,
        # so the flash hits at the same instant as the scene color it's flashing.
        self._pulse_q = deque()        # (due_monotonic, blend, cap, force)
        self._pulse_q_lock = threading.Lock()
        self._pulse_q_stop = threading.Event()
        # Signalled whenever something is queued (or the loop must re-evaluate). Without it the
        # delay loop woke at 40Hz around an empty deque forever — see _pulse_delay_loop.
        self._pulse_q_wake = threading.Event()
        self._pulse_q_thread = threading.Thread(target=self._pulse_delay_loop, daemon=True)
        self._pulse_q_thread.start()
        # In-progress mapping of a multi-zone device (only meaningful while mapping that bulb):
        self._mapping_seg = 1          # resolved segment count of the bulb being placed
        self._mapping_dir = 1          # +1/-1 direction of its traveling-light chase
        self._mapping_dirs = {}        # disc_idx -> chosen direction, carried into _finish_mapping
        self._mapping_segs = {}        # disc_idx -> chosen segment count (live override, no disk race)
        # Per-segment placement walks one device's N segments one at a time: _mapping_current_seg is
        # the 1-based segment being placed now; _mapping_seg_cells[disc_idx] accumulates its cells.
        self._mapping_current_seg = 1
        self._mapping_seg_cells = {}   # disc_idx -> [stage_idx placed per segment so far]
        self._mapping_seg_holes = {}   # disc_idx -> [stage_idx disabled via a segment-skip depopulate]
        self._mapping_seg_excluded_idx = {}   # disc_idx -> {0-based segment indices skipped}, survives
                                               # into _finish_mapping to build self._seg_disabled

        # Light mapping
        self.light_map = []            # ordered list of IPs by stage position
        self.offline_indices = set()   # stage indices confirmed not responding (debounced)
        self.lan_off = []              # derived from self.faults — state 'lan_off' (see classify)
        self.dropped = []              # derived from self.faults — state 'off_network'
        # [{index, ip, mac, state, since_s}] — every confirmed fault with the state we can
        # actually defend, newest evidence each sweep. 'not_replying' lives only here: it is
        # deliberately not in lan_off/dropped, which is what stops a young fault raising a
        # red warning that names a cause. See start_health_monitor and LAN_OFF_CERTAIN_S.
        self.faults = []
        self._fault_since = {}         # stage index -> monotonic time its CURRENT fault began;
                                       # cleared on recovery so a later fault is judged on its
                                       # own age, never on a stale one.
        # Auto-reconnect throttle — see start_health_monitor. A device that is missing for a
        # reason a rescan can never fix must not buy a full broadcast+bridge sweep every 30s.
        self._reconnect_next_t = 0.0
        self._reconnect_backoff_s = 60.0
        self._reconnect_runs = 0          # full bridged sweep every RECONNECT_FULL_SWEEP_EVERY
        self._joining = set()              # ips _on_light_joined is already handling
        self._joining_lock = threading.Lock()
        self._rearm_t = {}                 # ip -> monotonic time of its last re-arm; see REARM_DEDUPE_S
        # Automatic strip re-arming is always on. The Health panel switch that could turn it off
        # was removed 2026-12-11 (never helpful); an old saved strip_auto_rearm=false is ignored.
        # Map's own re-arms, a segment-count change and the Re-sync Strips button run regardless.
        self.strip_auto_rearm = True
        self._miss_counts = {}         # ip -> consecutive failed probe cycles (hysteresis)
        self._light_heard_t = {}       # ip -> monotonic time the health sweep last heard it; the
                                       # LIGHT-DROP line says how long it had been silent
        # stage index -> {"drops", "down_s", "last_t", "cause", "down_since"} for the Health
        # panel's PROBLEM LIGHTS. Lifetime-of-process and deliberately NOT reset on recovery,
        # unlike _fault_since and _miss_counts above: "this light dropped three times tonight
        # and is fine now" is the thing that panel exists to say. down_since is the monotonic
        # time of the CURRENT drop, None while the light is up. Memory only, like every other
        # telemetry store (see the _TM module comment).
        self._drop_tally = {}
        # Address-clash watch (see _clash_check): ip -> [(monotonic t, mac), ...] MAC changes
        # seen in the last CLASH_WINDOW_S, and ip -> monotonic time we last warned about it.
        self._arp_seen = {}
        self._clash_warned = {}
        # ip -> monotonic time a razer-armed strip last ANSWERED the watchdog's probe. Stamped by
        # _strip_watchdog_loop (every STRIP_WATCH_S) and read by the health monitor, which probes
        # the same devices with the same packet 20x less often — see _strip_answering_now.
        self._strip_probe_ok_t = {}
        self._strip_watch_last_err = None   # dedupe for the watchdog's error log
        self.requires_remap = False
        self._simulated = False        # True when running a virtual grid with no real lights
        # Distinct from _simulated on purpose. _simulated means "no driver at all", and every
        # one of its guards DISABLES work — which is exactly why it can't be used to stress
        # anything. _sim_devices means "fake devices, real drivers": everything still runs,
        # only the final sendto is diverted. See sim_devices().
        self._sim_devices = False
        # Air load test: the index where its fake strips start, i.e. the real rig's device count.
        # None whenever the test is not running. See air_test_start.
        self._air_tail_start = None
        self._air = None               # the running test's bookkeeping; see air_catch_report
        self._air_lock = threading.RLock()
        self._health_started = False   # guards start_health_monitor() (idempotent)
        self.signal_ema = {}           # mac_lower -> smoothed SNR (dB margin); see signal monitor
        self._cached_uplink = None     # read_uplink_signal(), refreshed by _signal_monitor
        # The Health panel's BRIDGE tile: bridge_verdict() plus the bridged lights' count, set
        # every BRIDGE_POLL_S by _bridge_monitor. None until the first poll, and forever in --sim.
        self._bridge = None
        self._bridge_down_since = None
        self._bridge_warn_since = None
        self._bridge_weak_t = None
        self._cached_bridge_prefixes = None   # ditto — keeps signal_levels off the disk

        # Calibration state (only valid while _mapping_active is True)
        self._mapping_active = False
        self._mapping_scorp = None     # the Scorpion Remap is placing now (its laser shows it)
        self._mapping_scanning = False
        self._mapping_error = None     # "no_lights" or None
        self._mapping_found_count = 0  # live count during scan
        self._mapping_found_bridge = 0  # how many of those came over the bridge
        # The scan runs until Done, quiet, or its cap (discover_govee_until). Cancel and Simulate
        # set the event too, and bump the gen so a scan they abandoned cannot publish its result.
        self._mapping_scan_stop = threading.Event()
        self._mapping_scan_gen = 0
        self._mapping_lan_off_entries = []  # [{"ip","mac"}] on Wi-Fi w/ LAN Control off (last scan)
        self._found_ips = []           # wireless lights the last Find lights heard
        self._mapping_ips = []         # the lights a placing session goes through
        self._mapping_current = 0      # discovery index currently being assigned (== queue head)
        # The line of lights still to place, as discovery indices; the head is the one lit now.
        # "Later" rotates the head to the back, so placement order is no longer discovery order —
        # which is also why Undo works off _mapping_history instead of "current - 1".
        self._mapping_queue = []
        self._mapping_history = []     # ("place", disc, stage) | ("later", disc) | ("drop", disc)
        self._mapping_assignments = [] # list of (disc_idx, stage_idx) tuples
        self._mapping_assigned_positions = set()
        self._mapping_old_map = []     # backup for cancel
        self._mapping_stop = threading.Event()
        self._mapping_thread = None
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()   # disc_idx marked "don't use this light" — never placed
        self._mapping_awaiting_depopulate = False   # waiting for a tap: which slot should go empty
        self._mapping_seg_depopulate = False   # the pending depopulate is for ONE segment, not the whole device
        # True once this mapping session actually left the pre-mapping state (a grid was confirmed
        # and the identify chase started, or Simulate was entered) — see cancel_mapping(). Opening
        # the overlay just to flip a Rows/Devices checkbox never sets this.
        self._mapping_touched_lights = False

        # --- Remap. "The back half of Mapping, short-circuited."
        # Phase "pick" runs with the show completely untouched: selecting a light colours a dot
        # on the iPad and sends nothing to any bulb. Phase "place" is an ORDINARY mapping session
        # whose state has been seeded by place_remap() — from that point every mapping function
        # (the identify chase, assign, Retry, Flip, Skip, Undo, _finish_mapping, the Pulse-on-red
        # ending) is the shipping one, running unmodified on 3 lights instead of 9.
        self._remap_active = False
        self._remap_phase = None        # "pick" | "place"
        self._remap_selected = set()    # stage indices pulled off the map, during "pick"
        self._remap_moves = []          # quick moves made this Remap, (from, to), for Undo
        self._remap_retained = None     # light_map w/ pulled slots None — read by _finish_mapping
        self._remap_scan_ips = []       # the full scan, kept while _mapping_ips holds the queue
        self._remap_prev_scene = None   # what the show was doing, so Cancel can put it back
        self._remap_prev_color = None

        # Row enable/disable (see _resolve_disabled_rows): a whole physical row (front/back/
        # audience) can be frozen at its last color without a remap — independent of the
        # mapping/calibration state machine entirely, so toggling it never touches light_map
        # and is unaffected by mapping cancel.
        self._disabled_rows = set()          # row indices (0-based, per _row_slots() order)
        self._disabled_row_indices = set()   # expanded stage indices, recomputed on change
        self._resolve_disabled_rows()

        # SKU-level device disable (Devices panel, sku_whitelist): same live freeze treatment
        # as row-disable — see _resolve_disabled_skus. Unlike rows, this IS sticky into a fresh
        # mapping scan (discover_govee filters by sku_whitelist directly).
        self._disabled_sku_indices = set()
        self._disabled_sku_ips = set()
        self._resolve_disabled_skus()

        # Audio-sensed tempo (optional alternative to manual tap-tempo, see AudioTempoDetector).
        # Mode only is persisted in settings.json — never the BPM itself, which always relocks
        # live from audio rather than resuming a stale value.
        self.tempo_source = "manual"   # "manual" | "audio"
        self.audio_tempo = AudioTempoDetector(tap, self)

        # Beat Light ("Beat Light" toggle): a brightness-only flash on every beat, layered on top
        # of whatever scene is currently showing — see _beat_pulse_loop/flash_boost. Orthogonal
        # to tempo_source: works with manual tap-tempo or audio tempo, whichever is driving bpm.
        self.pulse_enabled = False
        # Flash style: "soft" (gentlest — rises to the peak across the tail of the previous beat
        # gap and falls across the head of the next, so brightness moves for the whole beat and
        # the onset has no snap at all), "medium" (the UI's `med` — a long, held-near-peak tail
        # with a short partial pre-rise; this is what "soft" was before 2026-09-10, and the
        # original medium is gone), "hard" (uncapped scale-to-255 peak, held briefly, then
        # a quick straight slide off over a quarter beat), "reverse" (builds up across the beat gap instead of decaying
        # from a peak, then snaps back with virtually no tail). Every style's peak lands on the
        # same instant — the beat itself. Persisted independent of pulse_enabled so the choice
        # survives Beat Light being toggled off/on — see _fire_pulse_flash.
        self.pulse_style = "medium"
        # Rate multiplier on top of whatever stride _pulse_stride would otherwise return (the
        # fixed every-4th-beat fallback, or a detected snare pattern's own period) — 0.5 halves
        # the flash rate, 2/4 double/quadruple it, all on the SAME PLL beat grid, inheriting the
        # same confidence/lock gating. See _pulse_stride.
        self.pulse_rate = 1
        self._pulse_gen = 0   # ramp-generation token — see _fire_pulse_flash
        # The "soft"/"med" pre-rise claims _pulse_gen for the beat it's armed for, so the later
        # peak call knows to reuse that token instead of superseding it — see
        # _fire_pulse_pre_rise/_fire_pulse_flash.
        self._pulse_soft_rise_gen = 0
        self._pulse_soft_rise_bi = None
        # The gap between flashes (stride x beat) captured when a rise is armed, so the matching
        # fall spans the same interval — see _fire_pulse_soft. None until the first armed rise.
        self._pulse_flash_span_s = None
        # True from the moment a flash CYCLE begins (a pre-rise is armed, or a flash fires for a
        # style with no pre-rise) until its final trough restore lands. The rise->fall seam in
        # soft/medium sits INSIDE one open cycle, so there is no gap for a deferred change to slip
        # through. Everything that used to change the envelope mid-flight now waits on this being
        # False — see _pulse_cycle_begin, and the user report in _pulse_cycle_end.
        self._pulse_cycle_open = False
        self._pulse_cycle_t0 = 0.0    # liveness stamp, refreshed on every begin — see the watchdog
        # A style/rate change the user has asked for but that has not been allowed to take effect
        # yet, because a flash cycle is still in flight. None when nothing is pending. The LIVE
        # attributes keep their names so every read site in the fire path is untouched; these are
        # what /state reports and what _beat_pulse_loop commits at the trough. Reported 2026-09-13:
        # "start the next kind of beat light after doing a complete cycle, so it doesnt glitch".
        self._pulse_style_req = None
        self._pulse_rate_req = None
        # "reverse" style's build-up runs during the WHOLE gap leading up to the beat it's armed
        # for (so the peak lands exactly ON that beat, not after it — mirror of soft's rise, but
        # spanning virtually the whole gap instead of a short pre-rise window), claiming
        # _pulse_gen the same way — see _fire_pulse_reverse_build/_fire_pulse_reverse_release.
        self._pulse_reverse_build_gen = 0
        self._pulse_reverse_build_bi = None
        self._pulse_fallback_scene = None   # scene to restore once sound comes back — see
                                             # _enter_pulse_fallback/_exit_pulse_fallback
        # Whether the rig is CURRENTLY parked in the Auto Dim fallback. Tracked as an explicit flag
        # rather than inferred from `self.current == "dim"`, because with beat_sync on
        # request_scene defers via a threading.Timer to the next measure — so an exit could observe
        # a scene the enter hadn't applied yet and strand the rig in Pulse permanently.
        self._pulse_fallback_active = False
        self._pulse_fallback_entered_at = None   # time.time() when parked
        self._dim_wait_quiet = False             # Auto Dim switched on over Off/Dim: wait for a quiet spell before waking
        self._dim_resumed_t = 0.0           # stamped by _exit_pulse_fallback(resumed=True) — see
                                             # AUDIO_DIM_REENTER_COOLDOWN_S
        self._manual_park_at = 0.0          # stamped by request_scene on a manual (reason="user")
                                             # pick of Pulse/Off — see AUTO_MANUAL_PARK_HOLD_S
        # ...and the same for the flash floor itself (AUDIO_CONF_FLASH_MIN/_FLASH_DROP): whether
        # Beat Light is currently in its "flashing" state, so the decision to STOP needs a lower
        # confidence than the decision to START.
        self._pulse_flash_on = False
        # Whether Beat Light would flash AT ALL right now, and a monotonic count of flashes that
        # have actually happened. Both are published in /state: the UI cannot re-derive either one,
        # because the stride/phase decision lives here (see _pulse_stride, _pulse_phase) and
        # depends on lock, audibility, confidence, the snare period, the current scene and Auto
        # Dim. A browser animating its own guess of the beat grid would drift away from what the
        # lamps are really doing, which is exactly the thing worth being able to see.
        self._pulse_firing = False
        self._pulse_fire_seq = 0
        # The scene-side twin of _pulse_fire_off (see _beat_edge). Beat Light polls the beat grid
        # at a fixed 50Hz and lands ~11ms past each tick; a scene loop polls the SAME grid once
        # per rendered frame, and the render loop was MEASURED on the rig at 10.3Hz under Strobe
        # and 7.0Hz under Checkers (2026-09-09) — so a scene's edge landed ~48ms and ~71ms late
        # respectively, and by a different amount every frame. That is why Checkers and Beat
        # Light visibly disagreed while both were "on the beat". Until this field existed only
        # one half of that pair was measured, so the gap could be argued about but not seen.
        self._scene_beat_off = 0.0
        self._scene_beat_off_t = 0.0    # monotonic stamp; /state reports None once it goes stale
        self._scene_beat_off_max = 0.0  # drained per sample by the metrics loop
        # Recipe restates. A restate is a FULL repaint of every slot -- the old per-frame cost --
        # so a scene that restates every frame has silently lost the whole benefit of recipes
        # while still reporting a healthy desc_segs. That is exactly what happened to Checkers
        # under music, and nothing in the telemetry said so; scene_hz dropping was the only
        # hint, and only because there was a silent-room number to compare it against.
        self._desc_restates = 0
        # "On Silence": when the room goes genuinely quiet (nothing above the level gate for
        # AUDIO_DIM_QUIET_S/_ENTER_S), fall back to the Pulse scene until sound returns —
        # armed from boot, with no requirement that the mic has ever heard anything first (see
        # _beat_pulse_loop). Independent of Beat Light, and of the tempo source: the detector
        # listens continuously, so "the room went quiet" is one rule in both manual and Auto Tap
        # mode.
        self.silence_fallback_enabled = False
        # Beat/silence watcher runs for the server's whole lifetime (not just while Beat Light is
        # on) — it's what lets Beat Light pause flashing on an ordinary lock loss (and resume on its
        # own on relock, no re-toggle) and keeps watching for a real silence to restore/switch the
        # scene from. See _beat_pulse_loop.
        self._pulse_thread = threading.Thread(target=self._beat_pulse_loop, daemon=True)
        self._pulse_thread.start()

    def _update_staged_color(self, r, g, b, is_white=False, flow=True):
        # A return-glide (drift→0) is the only drift thread that should be cancelled by a color
        # change — normal drift (>0) re-centers on the new color below without restarting.
        if self._gliding:
            self._stop_drift()
        self._prev_staged = self.staged_color
        # What is ACTUALLY on screen right now: mid-drift, and mid-fade if the previous press is
        # still easing in. Taking live_color here (the previous TARGET) made a second tap during a
        # fade jump straight to the first pick, then fade from there — and in Pulse, whose fade
        # used to last a whole breath, it made the second tap look like the only one that worked.
        self._prev_live = self._live_color_eased()
        self._color_changed_at = time.time()
        if flow:
            self._color_dirty = True   # let the running scene flow the new color in via its sequence
        self.staged_color = (int(r), int(g), int(b))
        self._drift_anchor_h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        self.live_color = self.staged_color
        # White is the one swatch that isn't a fixed RGB — it tracks the white_warmth knob live.
        # See _brightness_ease_loop, which re-stages _warm_white() every tick while this is set.
        self._live_color_is_white = is_white
        if flow and self.current in self.GATE_WASH_SCENES and self._n_slots() > 1:
            gate = self._build_entry_gate(self.SCENE_ENTRY[self.current])
            self._start_color_wash(gate["reveal"], gate["until"], self._prev_live)
        elif (flow and self.current not in self.OWN_COLOR_WASH and self._n_slots() > 1
              and self._entry_gate is None and time.monotonic() >= self._outgoing_deadline):
            # Not while the scene is still rolling in: Auto picks a scene and then a colour, so
            # the colour often lands mid-entry, and the entry already carries it.
            gate = self._build_entry_gate(self.SCENE_ENTRY.get(self.current, "bloom"),
                                          all_slots=True)
            blend = (self.REMAP_FADE_BLEND_S if self.current in self.FADE_COLOR_SCENES
                     else self.BLEND_S)
            self._start_color_wash(gate["reveal"], gate["until"], self._prev_live,
                                   remap=True, to=self.live_color, blend=blend)

    def _color_fade_s(self):
        """How long a colour press takes to melt in for the running scene: COLOR_FADE_S (~2s)
        for the FADE_COLOR_SCENES, COLOR_REAPPLY_FADE_S (0.35s) for everything else."""
        if self.current in self.FADE_COLOR_SCENES:
            return self.COLOR_FADE_S
        return self.COLOR_REAPPLY_FADE_S

    def _start_color_wash(self, reveal, until, frm, remap=False, to=None, blend=None):
        """Begin a colour wash: `reveal` maps slot -> monotonic time it turns to the new colour
        (blending over BLEND_S); slots not in it change at once. `frm` is the colour it leaves.
        Drift holds still until it has finished (see _rollout_until)."""
        frm = tuple(int(c) for c in frm[:3])
        blend = self.BLEND_S if blend is None else float(blend)
        w = {"reveal": reveal, "until": until, "from": frm, "blend": blend,
             "from_hsv": colorsys.rgb_to_hsv(*(c / 255.0 for c in frm))}
        if remap:
            w["remap"] = True
            w["to_hsv"] = colorsys.rgb_to_hsv(*(c / 255.0 for c in to[:3]))
        self._color_wash = w
        self._rollout_until = max(self._rollout_until, until + blend)

    def _wash_frac(self, slot, now=None):
        """How far `slot` is into the running colour wash: 0 = still the old colour, 1 = the new
        one (also 1 when no wash is running)."""
        w = self._color_wash
        if w is None:
            return 1.0
        now = time.monotonic() if now is None else now
        blend = w.get("blend", self.BLEND_S)
        if now >= w["until"] + blend:
            self._color_wash = None
            return 1.0
        t = w["reveal"].get(slot)
        if t is None:
            return 1.0
        e = (now - t) / blend
        return 0.0 if e <= 0.0 else (1.0 if e >= 1.0 else e)

    def _wash_hsv(self, slot, h, s, v):
        """The base colour `slot` should render from, as HSV: the frame's (h, s, v) once the
        wash has reached it, the colour the wash left before, and a short-way blend between."""
        w = self._color_wash
        if w is None:
            return h, s, v
        f = self._wash_frac(slot)
        if f >= 1.0:
            return h, s, v
        oh, os_, ov = w["from_hsv"]
        if f <= 0.0:
            return oh, os_, ov
        dh = ((h - oh + 0.5) % 1.0) - 0.5
        return (oh + dh * f) % 1.0, os_ + (s - os_) * f, ov + (v - ov) * f

    def _wash_rgb(self, slot, old, new):
        """`old` before the running wash reaches `slot`, `new` after, blended over BLEND_S."""
        f = self._wash_frac(slot)
        if f >= 1.0:
            return new
        if f <= 0.0:
            return old
        return tuple(int(o + (n - o) * f) for o, n in zip(old[:3], new[:3]))

    def _wash_remap(self, slot, r, g, b):
        """The generic wash (OWN_COLOR_WASH): until the wash reaches `slot`, show the frame the
        scene WOULD have drawn in the old colour -- its hue turned back by (old - new), its
        saturation rescaled -- blending into the real frame over the wash's blend. Works because
        nearly every scene's colour maths only turns and scales the live colour's hue. A press to
        White has no hue to turn back from, so those pixels hold the old colour itself."""
        w = self._color_wash
        if w is None or not w.get("remap"):
            return r, g, b
        f = self._wash_frac(slot)
        if f >= 1.0 or not (r or g or b):
            return r, g, b
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        oh, os_, _ = w["from_hsv"]
        nh, ns, _ = w["to_hsv"]
        k = 1.0 - f                 # 1 = all old
        if ns > 0.05:
            # Turned in the warm wheel's own units: the scenes step hues with hue_add, i.e.
            # warm_hue(cold_u(h) + d), so turning back there lands exactly on the hue the old
            # colour would have given (a plain-wheel turn missed by up to half on Rainbow).
            du = ((cold_u(oh) - cold_u(nh) + 0.5) % 1.0) - 0.5
            hk = warm_hue(cold_u(h) + du * k)
            s0 = min(1.0, s * os_ / ns)
        else:                       # a press to White: no hue to turn back from
            dh = ((oh - h + 0.5) % 1.0) - 0.5
            hk, s0 = (h + dh * k) % 1.0, os_
        fr, fg, fb = colorsys.hsv_to_rgb(hk, s + (s0 - s) * k, v)
        return int(fr * 255), int(fg * 255), int(fb * 255)

    def _live_color_eased(self):
        """live_color, eased from the color that was showing at the moment of the last color
        change over COLOR_REAPPLY_FADE_S. Default mid-scene reapply for scenes with no bespoke
        color-change choreography of their own (checkers/shift/pulse/the location scenes/all
        each handle this themselves) — melts a swatch press in instead of snapping on the very
        next render frame. Only ever engages briefly right after an actual /color POST (drift
        ticks don't stamp _color_changed_at), and is a plain passthrough to live_color the rest
        of the time."""
        if self._prev_live is None or self._color_changed_at is None:
            return self.live_color
        if self._color_wash is not None:
            return self.live_color     # a wash moves the colour slot by slot instead (_wash_hsv)
        e = (time.time() - self._color_changed_at) / self._color_fade_s()
        if e >= 1.0:
            return self.live_color
        e = e * e * (3 - 2 * e)   # smoothstep: the ~2s FADE scenes read as a melt, not a ramp
        pr, pg, pb = self._prev_live
        r, g, b = self.live_color
        return (int(pr + (r - pr) * e), int(pg + (g - pg) * e), int(pb + (b - pb) * e))

    def set_drift(self, amount):
        self.drift_amount = max(0.0, min(1.0, float(amount)))
        if self.drift_amount == 0.0:
            # Ease back to the chosen color instead of snapping — unless we're already there.
            if self.live_color != self.staged_color:
                self._start_return_glide()
            else:
                self._stop_drift()
                self.live_color = self.staged_color
        else:
            self._restart_drift()

    def _stop_drift(self):
        with self._drift_lock:
            if self._drift_thread and self._drift_thread.is_alive():
                self._drift_stop.set()
                self._drift_thread.join(timeout=1)
            # Do not clear/reuse the event — _restart_drift swaps in a fresh one, so any
            # straggler keeps seeing its old event set and its generation superseded.
            self._drift_thread = None
            self._gliding = False

    def _restart_drift(self):
        self._stop_drift()
        # White does not drift. Until now that rule lived ONLY in the browser — the swatch
        # disables the slider and POSTs drift 0, and a UI scene change POSTs it again
        # afterwards. Nothing enforced it server-side, so every scene change the server made
        # for itself (Auto Scene rotating, Auto Dim entering/leaving) restored that scene's
        # saved drift and started drifting the white. Drift rotates hue and preserves
        # saturation, and warm white is a SATURATED colour (0.463 at warmth 0) — so it wandered
        # off to (137,255,137), a green. Only fully-cool white was ever immune, and only by
        # accident, because its saturation is zero. Back when there were two white swatches
        # that accident covered one of them and the palette flag covered the other; merging
        # them into one warmth-blended white left everything below full-cool exposed.
        if self._live_color_is_white:
            return
        with self._drift_lock:
            self._drift_stop = threading.Event()
            self._drift_gen += 1
            gen = self._drift_gen
            r, g, b = self.live_color
            h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
            self._drift_anchor_h = h
            self._drift_thread = threading.Thread(target=lambda: self._drift_loop(gen), daemon=True)
            self._drift_thread.start()

    def _drift_loop(self, gen):
        offset = 0.0
        direction = random.choice([-1.0, 1.0])
        while not self._drift_stop.is_set() and self._drift_gen == gen:
            _loop_cpu("drift")
            self._drift_stop.wait(self.DRIFT_TICK_S)
            if self._drift_stop.is_set():
                break
            # Also checked here, not just in _restart_drift: picking white does NOT restart the
            # drift thread (a normal drift re-centres on the new colour instead — see
            # _update_staged_color), so an already-running drift would happily carry on
            # rotating the hue of the white that just replaced its colour. Holding live_color
            # at staged_color keeps the stage on the exact white the knob is asking for.
            if self._live_color_is_white:
                self.live_color = self.staged_color
                continue
            max_dev = self.drift_amount * 1.0
            if max_dev < 0.001:
                continue
            # Paused while a scene rolls out or a colour washes across (_rollout_until). Only the
            # offset holds still, so the walk picks up from the same hue afterwards — no snap.
            if time.monotonic() < self._rollout_until:
                continue
            # Wall-clock hue velocity (independent of BPM) scaled by the slow→ultra speed slider
            # (ultra = 8x slow), NOT by the drift amount — the amount sets only how FAR the hue
            # wanders (max_dev), so at max drift the hue reaches the whole spectrum. Clamp the
            # per-tick step to half the range so a small drift can't overshoot and buzz.
            speed = self.DRIFT_SPEED_PIN.get(
                self.current, max(0, min(3, self.scene_speeds.get(self.current, 1))))
            rate = (self.DRIFT_HUE_PER_SEC * self.DRIFT_SPEED_MULT[speed]
                     * self.DRIFT_RATE_SCENE_MULT.get(self.current, 1.0))
            step = rate * self.DRIFT_TICK_S * random.uniform(0.8, 1.2)
            step = min(step, max_dev * 0.5)
            offset += step * direction
            # Reverse only at the bounds — a steady sweep that reliably reaches the full range
            # (so max drift can hit any hue). The 0.8-1.2 speed jitter keeps it from feeling
            # metronomic; mid-flight random flips were removed because they made the walk too
            # diffusive to reliably reach the extremes within ~30-60s.
            if abs(offset) >= max_dev:
                offset = max_dev * (1.0 if offset > 0 else -1.0)
                direction *= -1
            new_h = hue_add(self._drift_anchor_h, offset)
            # Preserve staged_color's saturation and value — only drift the hue
            _, s0, v0 = colorsys.rgb_to_hsv(
                self.staged_color[0] / 255,
                self.staged_color[1] / 255,
                self.staged_color[2] / 255,
            )
            nr, ng, nb = colorsys.hsv_to_rgb(new_h, s0, v0)
            self.live_color = (int(nr * 255), int(ng * 255), int(nb * 255))
            self._apply_drift_to_scene(from_color_change=False)

    def _start_return_glide(self):
        # Drift→0: ease live_color from its current (drifted) color back to the chosen color
        # over DRIFT_RETURN_S instead of snapping. Reuses the single drift thread slot + the
        # _drift_gen guard, so a scene change, a re-raise of drift, or a color change cancels it.
        self._stop_drift()
        self._drift_stop = threading.Event()
        self._drift_gen += 1
        gen = self._drift_gen
        start = self.live_color
        self._gliding = True
        self._drift_thread = threading.Thread(
            target=lambda: self._glide_loop(gen, start), daemon=True)
        self._drift_thread.start()

    # Front White (2026-10-17, reworked 2026-10-18): the Stage Front row's single bulbs and DMX
    # pars hold plain white at full level (the top of their own brightness window), so the band
    # is lit a steady colour while the other rows go wild ("To stabilize the color of the front
    # of the band members"). Beat Light leaves it alone since 2026-10-31 (sent as a rest pixel,
    # see _set_light); a mic light or a finger still lifts it.
    # Works on 1- and 2-row maps too since 2026-12-30 (the row labelled "front").
    # Not strips, swivels or the DMX Laser: only single lights. Every
    # scene but the fixed row (All, Hollywood, Dim, Off), which treats the front row like any
    # other. The Hold row was left out until 2026-12-27 ("Front White needs to stay just front
    # white even on Hold scenes").
    FRONT_WHITE_SCENES = frozenset(SCENE_GROUPS["DARK"] + SCENE_GROUPS["STANDARD"]
                                   + SCENE_GROUPS["CRAZY"] + HOLD_SCENES)
