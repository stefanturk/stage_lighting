class _EngineBrightnessCrossfadeMixin:
    def _bri_apply(self, r, g, b, on, strip=False, white=False, window=False):
        """Remap a frame pixel's brightness (value) into the live global window
        [bri_min, bri_max] — the final transform before the real driver, so the window
        caps/floors EVERY scene without touching their render loops.

        strip=True uses the off-stage strip rule: strip scenes AUTHOR 0..1 directly (their dim
        end is a real 0), so there is NO BRI_REF_MIN crush — the authored value maps straight into
        [eff_min, eff_max]. A lit strip pixel floors at STRIP_REF_MIN (1%) instead of the bulbs'
        5%, and the min thumb lifts that floor only gently (STRIP_MIN_GAIN). Strips therefore
        read brighter than bulbs at the same low level; full brightness still reaches 100% at
        max thumb 1 (eff_max = bri_max, decoupled from the floor). Genuine gaps stay black below.

        The explicit off SCENE bypasses this and stays truly dark (a deliberate
        go-dark command), and any cell a scene turns OFF (on=False) stays truly dark too —
        the floor only lifts dim *lit* pixels, never gaps. The two thumbs (0..1) are remapped
        into the [BRI_REF_MIN..1] band first, so the WHOLE controllable window lives in
        5%–100%: the min thumb at 0 gives a 5% floor (never black), 10% gives ~14%, and
        the lows can't be driven below 5% no matter where the slider sits. That's exactly
        "every scene except strobe/off keeps a 5% floor" with no per-scene code — strobe's
        off-beats and Off go dark via on=False above. At the default window (min=0, max=1)
        this is the identity [0.05→1.0] — today's look is unchanged until the knob moves.

        Returns (r, g, b, on, resting) — `resting` is True exactly when this pixel is the
        DARK_REST_SCENES substitution below AND the scene is one of PULSE_HERO_SCENES. Callers
        thread it down to _strip_write_seg/_set_light so the per-beat flash transform can skip
        exactly this pixel without needing to know anything about scenes itself."""
        if self.current == 'off':
            return r, g, b, on, False
        # Hollywood is the heads' white searchlights and nothing else: true white (not the scene
        # colour greys borrow below) at full, past the window -- "VERY BRIGHT" was the ask.
        # (window=True: its background with no swivels, which is Dim's colour and keeps to the window)
        if self.current == 'hollywood' and not window:
            return r, g, b, on, False
        # The table carries the CEILING and the FLOOR alongside it — needed for the normal remap
        # below and ALSO for DARK_REST_SCENES' "don't go fully black" substitution, so both paths
        # get them from one lookup instead of recomputing per slot.
        _tbl, eff_max_ceiling, eff_min = self._bri_new_v_table(strip)
        # A cell the scene explicitly turned OFF is normally truly dark — this is what lets
        # strobe off-beats go fully black no matter where the min thumb sits. (Location scenes
        # light their off-zone via _set_raw at the window floor, so it never reaches here.)
        # EXCEPT in Pulse/Sparkle/Fireworks/Chase (user request 2026-09): those scenes
        # deliberately leave most segments unlit at any instant, and total black there reads as
        # dead rather than deliberate, so a completely-dark cell rests at the min floor instead.
        if not on:
            if self.current in self.DARK_REST_SCENES:
                br, bg, bb = self._rest_rgb(eff_max_ceiling, eff_min, strip)
                return br, bg, bb, bool(br or bg or bb), self.current in self.PULSE_HERO_SCENES
            return 0, 0, 0, False, False
        # Strips author 0..1 directly (no BRI_REF_MIN crush, floor at STRIP_REF_MIN lifted
        # gently by the min thumb); bulbs remap both thumbs into the [BRI_REF_MIN..1] band first
        # so the lows can never be driven below 5%. Both curves now live in _bri_new_v_table.
        m = max(r, g, b)
        new_v = _tbl[m]
        if new_v < 0.0:
            if self.current in self.DARK_REST_SCENES:
                br, bg, bb = self._rest_rgb(eff_max_ceiling, eff_min, strip)
                return br, bg, bb, bool(br or bg or bb), self.current in self.PULSE_HERO_SCENES
            return 0, 0, 0, False, False        # min pulled to 0 → genuine off stays off
        chroma = m - min(r, g, b)
        # white=True: the grey IS the colour (Front White). Without it the borrow below turned
        # Front White's white back into the scene colour on the wire while the UI mirror,
        # written before this, showed white (user, 2026-10-18: "the actual bulb is not forced
        # white").
        if (m <= 0 or chroma <= 2) and not white:   # off, or greyscale (no hue) — borrow the scene color
            r, g, b = self.live_color
            m = max(r, g, b)
            if m <= 0:
                r = g = b = 255
                m = 255
        scale = (new_v * 255.0) / m
        return int(r * scale), int(g * scale), int(b * scale), True, False

    def _rest_rgb(self, eff_max_ceiling, eff_min, strip):
        """What an unlit pixel shows in DARK_REST_SCENES: _dark_rest_rgb, except on a strip in
        STRIP_BLACK_GAP_SCENES, where it is true black at Min 0 and the Min thumb lifts it from
        there (its share of eff_min above STRIP_REF_MIN), with no DARK_REST_MIN clamp."""
        if strip is True and self.current in self.STRIP_BLACK_GAP_SCENES:
            return self._dark_rest_rgb(eff_max_ceiling, eff_min - self.STRIP_REF_MIN, clamp=False)
        return self._dark_rest_rgb(eff_max_ceiling, eff_min)

    def _dark_rest_rgb(self, eff_max_ceiling, eff_min, clamp=True):
        """The dim ambient level a completely-dark segment shows instead of true black, in
        DARK_REST_SCENES (see _bri_apply). Static — it does NOT animate. Uses live_color's hue
        so the glow matches whatever the stage is actually showing.

        The level is the min thumb's own floor for this device type (`eff_min`, straight out of
        _bri_new_v_table), clamped up to DARK_REST_MIN of the ceiling and down to the ceiling
        itself. So the Min slider is what sets it: at 0 these segments sit as dark as the rig
        allows, and raising Min lifts them together with every other dim pixel. See
        DARK_REST_MIN for why the clamp is load-bearing rather than cosmetic (Beat Light).

        Replaced a 4-second cosine breathe on 2026-09-10 — it scaled off the CEILING only, so
        the Min thumb did nothing while Max worked, and its unison pulse across every dark
        segment was the "background lighting that seems to pulse" the user asked to remove from
        Sparkle."""
        # Memoised on a 20ms bucket. This is a function of the window and live_color ONLY —
        # nothing about it varies from slot to slot — yet it runs once per dark slot per frame
        # and the breathe it replaces cost 16% of the scene loop in the 2026-09-09 router
        # profile, most of it the live_color property call (which itself does a generation
        # check). Now that the level is static the bucket is purely a live_color cache; keep it
        # short anyway so a colour change still lands within a frame.
        bucket = int(time.time() * 50.0)
        hit = self._breathe_cache
        ck = (eff_max_ceiling, eff_min, clamp)
        if hit is not None and hit[0] == bucket and hit[1] == ck:
            return hit[2]
        floor = eff_max_ceiling * self.DARK_REST_MIN if clamp else 0.0
        level = min(eff_max_ceiling, max(eff_min, floor))
        if level <= 0.001:
            self._breathe_cache = (bucket, ck, (0, 0, 0))
            return 0, 0, 0
        r, g, b = self.live_color
        m = max(r, g, b)
        if m <= 0:
            r = g = b = 255
            m = 255
        scale = (level * 255.0) / m
        out = (int(r * scale), int(g * scale), int(b * scale))
        self._breathe_cache = (bucket, ck, out)
        return out

    def set_brightness(self, bmin, bmax, kind="strip"):
        """Set one device type's brightness-window targets (kind: 'strip' or 'bulb') and ease
        its live scalars toward them over BRI_EASE_S. Clamps to [0,1] and keeps the thumbs
        ≥0.20 apart (server-side defense — the UI enforces it too). Split into independent
        strip/bulb pairs 2026-09 (was one shared pair, one set_brightness call) — a single
        easing loop still drives both pairs together (see _brightness_ease_loop) so setting
        one kind doesn't need its own thread; the other pair just eases toward its unchanged
        target, a no-op."""
        bmin = max(0.0, min(1.0, float(bmin)))
        bmax = max(0.0, min(1.0, float(bmax)))
        if bmax - bmin < 0.20:
            bmax = min(1.0, bmin + 0.20)
            if bmax - bmin < 0.20:       # bmin too high to fit the gap below 1.0
                bmin = max(0.0, bmax - 0.20)
        if kind == "bulb":
            self.bri_min_bulb_target = bmin
            self.bri_max_bulb_target = bmax
        elif kind == "dmx":
            self.bri_min_dmx_target = bmin
            self.bri_max_dmx_target = bmax
        elif kind == "head":
            self.bri_min_head_target = bmin
            self.bri_max_head_target = bmax
        elif kind == "hex":
            self.bri_min_hex_target = bmin
            self.bri_max_hex_target = bmax
        elif kind == "wheel":
            self.bri_min_wheel_target = bmin
            self.bri_max_wheel_target = bmax
        else:
            self.bri_min_strip_target = bmin
            self.bri_max_strip_target = bmax
        self._start_brightness_ease()

    def _identify_white(self, level):
        """The white the MAPPING chase identifies a light with, at `level` (0-255) brightness.

        Follows the white-warmth knob like every other white in the rig — one slider, one white.
        It used to be a fixed neutral (200,200,200) / (255,255,255): at warmth 1 this is exactly
        that, so the default look is unchanged, and turning the knob warm now warms the identify
        flash too instead of leaving it as the one white that ignores the setting."""
        wr, wg, wb = self._warm_white()
        m = max(wr, wg, wb) or 255.0
        k = level / float(m)
        return int(round(wr * k)), int(round(wg * k)), int(round(wb * k))

    def _warm_white(self):
        """The live white_warmth-blended RGB — every "white" in the rig (palette swatch, bulb
        hold-to-highlight, mapping/remap identify flash) reads this instead of a fixed literal,
        so dragging the warmth slider repaints all of them live."""
        t = self.white_warmth
        wr, wg, wb = self.HIGHLIGHT_BULB_WARM_WHITE
        cr, cg, cb = self.COOL_WHITE_RGB
        return (round(wr + (cr - wr) * t), round(wg + (cg - wg) * t), round(wb + (cb - wb) * t))

    # ── Stationary lights dedicated to a spot (Pointing > Stationary, 2026-11-19) ──
    # spot_lights[spot] = addresses of single lights dedicated to that spot. When the spot is
    # CALLED the light is bright warm white. A Disco Ball light is otherwise completely dark;
    # a light dedicated to Audience / Stage / Background is otherwise an ordinary light that
    # follows the scene.
    SPOT_LIGHT_SPOTS = ("disco", "audience", "stage")

    def _spot_called(self, spot):
        """Is this spot called right now? Disco Ball: the switch or the scene, the same rule the
        swivels use (so a Disco Ball light and a swivel always come on together). The others:
        their own Hold scene."""
        if spot == "disco":
            try:
                return bool(self.heads._disco_wanted(self.current))
            except Exception:
                return False
        return self.current == spot

    def _full_warm_white(self):
        """The configured white warmth at FULL brightness (top channel 255)."""
        wr, wg, wb = self._warm_white()
        m = max(wr, wg, wb) or 255
        k = 255.0 / m
        return int(round(wr * k)), int(round(wg * k)), int(round(wb * k))

    # The Disco Ball scene cycles colour (2026-12-05, "make the Disco Ball scene cycle colors, with
    # all the ball lights the same color at once"): one hue for every Disco Ball light and every
    # swivel, a full turn every DISCO_BALL_CYCLE_S, in DISCO_BALL_STEPS steps so a repaint is only
    # sent when the colour really changed. Guesses to tune by eye.
    # 2026-12-06 (team board item 12): the scene's speed buttons set the cycle (seconds per full turn,
    # Slow..Ultra; Med is the old 24 s guess) and a white colour pick gives plain bright white.
    DISCO_BALL_CYCLE_S_BY_SPEED = [48.0, 24.0, 12.0, 6.0]
    DISCO_BALL_CYCLE_S = 24.0                 # (the Med value, kept for older callers)
    DISCO_BALL_STEPS = 96

    def disco_ball_rgb(self):
        """(r, g, b) every Disco Ball light and swivel shows now, or None when they should just be
        bright white: outside the Disco Ball scene (the DISCO switch over another scene stays warm
        white) and while the white swatch is the picked colour. The hue advances with the scene's
        speed setting without jumping when the speed changes (a running phase, not the clock)."""
        if self.current != "discoball" or self._live_color_is_white:
            self._disco_ball_t = None
            return None
        now = time.monotonic()
        last = getattr(self, "_disco_ball_t", None)
        speed = max(0, min(3, int(self.scene_speeds.get("discoball", 1))))
        # Colour drift at its minimum is a stable colour (2026-12-11): the phase stops where it is
        # and the ball keeps that hue. Any drift above 0 runs the cycle at the scene's speed.
        if last is not None and self.drift_amount > 0:
            self._disco_ball_phase = (getattr(self, "_disco_ball_phase", 0.0)
                                      + min(1.0, now - last) / self.DISCO_BALL_CYCLE_S_BY_SPEED[speed]) % 1.0
        self._disco_ball_t = now
        n = self.DISCO_BALL_STEPS
        k = int(getattr(self, "_disco_ball_phase", 0.0) * n) % n
        return self._hue_rgb(k / float(n))

    def disco_configured(self):
        """Is there a disco ball set up? Yes once any swivel has a saved Disco Ball spot or any
        single light is ticked for it (Admin > Pointing). Until then the Disco Ball scene and the
        main-menu switch are not allowed (2026-12-11); "There is no disco ball" undoes it."""
        try:
            if self.heads.spots.get("disco"):
                return True
        except Exception:
            pass
        return bool(self.spot_lights.get("disco"))

    def no_disco_ball(self):
        """"There is no disco ball": forget every Disco Ball spot and light, put every swivel's
        Disco Ball tick back to its default, switch the DISCO switch off, and leave the scene
        if it is the one showing."""
        hm = self.heads
        hm.disco = False
        hm.spots.pop("disco", None)
        hm._spots_save_at = time.monotonic() + hm.SPOT_SAVE_S
        hm.disco_off.clear()
        save_settings_keys(head_disco_off=[])
        self.spot_lights.pop("disco", None)
        save_settings_keys(spot_lights={k: sorted(v) for k, v in self.spot_lights.items() if v})
        self.refresh_spot_lights()
        if self.current == "discoball":
            self.request_scene("dim", instant=True, reason="no-disco-ball")

    def _spot_light_addrs(self):
        out = set()
        for v in self.spot_lights.values():
            out |= v
        return out

    def _pointing_white(self):
        """Addresses forced bright white now: the lights ticked for the spot being calibrated
        while Pointing > Stationary is open, plus any just ticked/unticked (a ~1 s flash)."""
        out = set()
        hm = self.heads
        try:
            if hm._pointing() and hm.point_stat:
                out |= self.spot_lights.get(hm.point_preview, set())
        except Exception:
            pass
        now = time.monotonic()
        for a, t in list(self._spot_flash.items()):
            if now < t:
                out.add(a)
            else:
                self._spot_flash.pop(a, None)
        return out

    def _disco_light_override(self, index, r, g, b, on):
        """(r, g, b, on) for a light that may be dedicated to a spot; others pass untouched."""
        if not self.spot_lights or not (self.light_map and index < len(self.light_map)):
            return r, g, b, on
        addr = self.light_map[index]
        if addr is None:
            return r, g, b, on
        if addr in self._pointing_white():
            wr, wg, wb = self._full_warm_white()
            return wr, wg, wb, True
        if any(addr in v and self._spot_called(k) for k, v in self.spot_lights.items()):
            ball = self.disco_ball_rgb() if addr in self.spot_lights.get("disco", ()) else None
            if ball is not None:
                return ball[0], ball[1], ball[2], True
            wr, wg, wb = self._full_warm_white()
            return wr, wg, wb, True
        if addr in self.spot_lights.get("disco", ()):
            return 0, 0, 0, False                 # a Disco Ball light: off until called
        return r, g, b, on

    def refresh_spot_lights(self):
        """Repaint the dedicated lights (a switch was flipped, a set changed, Pointing moved):
        through _set_light from what the scene last painted, so ordinary lights keep their scene
        colour and brightness window."""
        keep = self._spot_light_addrs() | self._spot_prev
        for i, a in enumerate(self.light_map or []):
            if a is None or a not in keep:
                continue
            try:
                d = self.virtual._lights[i]
                self._set_light(i, d["r"], d["g"], d["b"], d["on"], force=True)
            except Exception:
                pass
        self._spot_prev = self._spot_light_addrs()

    def spot_light_state(self):
        """For /state: the single lights that could be dedicated, and who is dedicated where."""
        cands = []
        for i, a in enumerate(self.light_map or []):
            if a is not None and self._front_white_single(i):
                # The number printed on the light's dot in the Map (its position + 1).
                cands.append({"addr": a, "label": str(i + 1)})
        return {"cands": cands,
                "by_spot": {k: sorted(v) for k, v in self.spot_lights.items() if v}}

    def set_spot_light(self, spot, addr, on):
        if spot not in self.SPOT_LIGHT_SPOTS:
            return
        s = self.spot_lights.setdefault(spot, set())
        (s.add if on else s.discard)(addr)
        save_settings_keys(spot_lights={k: sorted(v) for k, v in self.spot_lights.items() if v})
        self._spot_flash[addr] = time.monotonic() + 1.0        # show which light that is
        self.refresh_spot_lights()
        threading.Timer(1.1, self.refresh_spot_lights).start()

    FRONT_WHITE_REFRESH_S = 1.0         # how stale the Stage Front set may be (map edits)

    def _front_white_live(self):
        return self.front_white_on and self.current in self.FRONT_WHITE_SCENES

    def _front_white_single(self, i):
        """A single light Front White may take over: a bulb or a DMX par, not a strip, a bulb
        string, a swivel or the DMX Laser."""
        if i in self._strip_indices or i in self._bulb_string_indices:
            return False
        addr = self.light_map[i] if self.light_map and i < len(self.light_map) else None
        if addr is None:
            return False
        if is_dmx(addr):
            st, out = dmx_start(addr), dmx_output()
            return not (out.is_head(st) or st == out.amki_start or out.is_scorp(st))
        return True

    def _front_white_targets(self):
        """Device indices Front White paints: the single lights in the row the map calls
        "front". With 3-4 rows that is Stage Front, with 2 the front one, and a single row is
        called front too, so then it is every light (2026-12-30). Refreshed at
        most once a FRONT_WHITE_REFRESH_S: it is asked per light per frame."""
        now = time.monotonic()
        c = self._front_white_cache
        if now - c[0] < self.FRONT_WHITE_REFRESH_S:
            return c[1]
        try:
            cells = (self._slot_zone(SLOT_STAGE_FRONT) if self._multi_row()
                     else self._live(self._front()))
        except Exception:
            cells = []
        devs = frozenset(c_ for c_ in cells if c_ not in self._per_seg_cell_slot
                         and self._front_white_single(c_))
        self._front_white_cache = (now, devs)
        return devs

    def set_white_warmth(self, warmth):
        """Set the warmth knob's target and ease toward it (reuses _brightness_ease_loop — see
        there). Clamps to [0,1]."""
        self.white_warmth_target = max(0.0, min(1.0, float(warmth)))
        self._start_brightness_ease()

    def _start_brightness_ease(self):
        if self._bri_thread and self._bri_thread.is_alive():
            self._bri_stop.set()
            self._bri_thread.join(timeout=1)
        self._bri_stop = threading.Event()
        self._bri_gen += 1
        gen = self._bri_gen
        self._bri_thread = threading.Thread(
            target=lambda: self._brightness_ease_loop(gen), daemon=True)
        self._bri_thread.start()

    def _brightness_ease_loop(self, gen):
        # Ramp all four scalars (strip min/max, bulb min/max) to their targets over BRI_EASE_S
        # together — whichever pair didn't just change simply eases toward its own unchanged
        # target (a no-op), so one thread/loop covers both sliders. Scenes read bri_min_strip/
        # bri_max_strip/bri_min_bulb/bri_max_bulb live each frame via _bri_apply, so they pick
        # the change up on their own re-push; _apply_drift_to_scene re-pushes the slow-repaint
        # scenes (location / all) each tick so they ease smoothly instead of stepping a beat at
        # a time. Own thread + generation guard so it never fights the drift/glide thread (which
        # owns _drift_thread).
        start = (self.bri_min_strip, self.bri_max_strip, self.bri_min_bulb, self.bri_max_bulb,
                 self.white_warmth, self.bri_min_dmx, self.bri_max_dmx,
                 self.bri_min_head, self.bri_max_head, self.bri_min_hex, self.bri_max_hex,
                 self.bri_min_wheel, self.bri_max_wheel)
        t0 = time.monotonic()
        while not self._bri_stop.is_set() and self._bri_gen == gen:
            frac = (time.monotonic() - t0) / self.BRI_EASE_S
            if frac >= 1.0:
                break
            self.bri_min_strip = start[0] + (self.bri_min_strip_target - start[0]) * frac
            self.bri_max_strip = start[1] + (self.bri_max_strip_target - start[1]) * frac
            self.bri_min_bulb  = start[2] + (self.bri_min_bulb_target  - start[2]) * frac
            self.bri_max_bulb  = start[3] + (self.bri_max_bulb_target  - start[3]) * frac
            self.white_warmth  = start[4] + (self.white_warmth_target  - start[4]) * frac
            self.bri_min_dmx   = start[5] + (self.bri_min_dmx_target   - start[5]) * frac
            self.bri_max_dmx   = start[6] + (self.bri_max_dmx_target   - start[6]) * frac
            self.bri_min_head  = start[7] + (self.bri_min_head_target  - start[7]) * frac
            self.bri_max_head  = start[8] + (self.bri_max_head_target  - start[8]) * frac
            self.bri_min_hex   = start[9] + (self.bri_min_hex_target   - start[9]) * frac
            self.bri_max_hex   = start[10] + (self.bri_max_hex_target  - start[10]) * frac
            self.bri_min_wheel = start[11] + (self.bri_min_wheel_target - start[11]) * frac
            self.bri_max_wheel = start[12] + (self.bri_max_wheel_target - start[12]) * frac
            if self._live_color_is_white:
                self.staged_color = self.live_color = self._warm_white()
            self._apply_drift_to_scene(from_color_change=False)
            self._bri_stop.wait(self.DRIFT_TICK_S)
        if self._bri_gen == gen and not self._bri_stop.is_set():
            self.bri_min_strip, self.bri_max_strip = self.bri_min_strip_target, self.bri_max_strip_target
            self.bri_min_bulb, self.bri_max_bulb = self.bri_min_bulb_target, self.bri_max_bulb_target
            self.bri_min_dmx, self.bri_max_dmx = self.bri_min_dmx_target, self.bri_max_dmx_target
            self.bri_min_head, self.bri_max_head = self.bri_min_head_target, self.bri_max_head_target
            self.bri_min_hex, self.bri_max_hex = self.bri_min_hex_target, self.bri_max_hex_target
            self.bri_min_wheel, self.bri_max_wheel = self.bri_min_wheel_target, self.bri_max_wheel_target
            self.white_warmth = self.white_warmth_target
            if self._live_color_is_white:
                self.staged_color = self.live_color = self._warm_white()
            self._apply_drift_to_scene(from_color_change=False)

    def _tm_track_hold(self, held, now):
        """Collapse a hold gesture into ONE timeline interval.

        The browser dedupes /highlight on the union key and re-POSTs every 1.5s while any
        finger is down (see _updateHeartbeat in the UI), so a 20-second hold arrives as ~14
        requests and five fingers cost exactly as many requests as one. Recorded per-request,
        one gesture would scatter a dozen marks across the timeline and bury the audio drop it
        caused. So: start an interval when the held set goes empty -> non-empty, keep the peak
        size and a change count while it lives, and stamp its duration when it empties.

        This lives in the engine rather than the HTTP handler because the engine is what knows
        a rollout is genuinely live — /highlight also arrives from _tapchase_step, not just
        from a finger."""
        try:
            if held and self._tm_hold is None:
                self._tm_hold = _tm_event("HOLD", "hold %d" % len(held), sev=0, gap=0)
                self._tm_hold[6] = 1          # open — the UI draws it as a running bar
                self._tm_hold_peak = len(held)
                self._tm_hold_changes = 0
            elif held and self._tm_hold is not None:
                self._tm_hold_changes += 1
                self._tm_hold_peak = max(self._tm_hold_peak, len(held))
            elif not held and self._tm_hold is not None:
                self._tm_hold[3] = ("hold %d cell%s · %d changes · %s"
                                    % (self._tm_hold_peak,
                                       "" if self._tm_hold_peak == 1 else "s",
                                       self._tm_hold_changes, self.current))
                _tm_close(self._tm_hold, now)
                self._tm_hold = None
        except Exception:
            pass

    def set_highlight(self, indices, roll_step=None, mic_devs=()):
        """Set which grid cells are being held. Three kinds of hold, resolved per incoming cell:
          • a continuous ("Strip" checked) strip → fire / release its brightness ROLLOUT;
          • a per-segment ("Strip" unchecked) segment circle → boost just that segment;
          • a bulb / single-light device → the classic full-brightness spotlight.
        Pushes changed lights immediately so hold/release feels instant even on a static scene.
        `roll_step` overrides HL_ROLL_STEP_S for a freshly-started rollout (e.g. the Off tap chase
        scaling how fast its comet actually travels, not just how often one launches); a manual
        touch hold omits it and gets the normal constant rate.

        `mic_devs` are the cells whose add/release came from a MIC rather than a finger; they get
        MIC_ATTACK_S / MIC_FADE_S instead of HIGHLIGHT_FADE_S. Everything else about the hold is
        identical, which is the point — a mic light and a finger hold must look the same."""
        now = time.monotonic()
        # Partition incoming cells. A per-segment cell resolves to (dev, seg) and is checked FIRST
        # so tapping segment 1's own cell boosts just that segment (not the whole device).
        seg_new, dev_new = set(), set()
        for raw_i in indices:
            try:
                i = int(raw_i)
            except (TypeError, ValueError):
                continue
            ds = self._cell_to_dev_seg(i)
            if ds is not None:
                seg_new.add(ds)
            elif 0 <= i < len(self.light_map):
                dev_new.add(i)

        # ── Per-segment ("Strip" unchecked) holds ──────────────────────────────────
        seg_added = seg_new - self._highlight_segs
        seg_removed = self._highlight_segs - seg_new
        self._highlight_segs = seg_new
        for (dev, seg) in seg_added:
            self._push_seg_hold(dev, seg, boost=True)
        for (dev, seg) in seg_removed:
            self._push_seg_hold(dev, seg, boost=False)

        # ── Device holds: bulbs, single-light devices, and continuous-strip rollouts ─
        new = dev_new
        added = new - self._highlight
        removed = self._highlight - new
        # Continuous strips: press starts (or a mid-release re-press restarts) the rollout; release
        # stamps the reverse wave. The rollout is governed by _strip_roll, not _highlight, so it keeps
        # animating after the finger lifts — hence we skip the fade/restore machinery for these below.
        # Each press is its OWN comet (2026-09-23): a quick second tap used to reset the one
        # already travelling back to the start, so short taps (fingers or a vox mic) wiped each
        # other out. Now a press adds a comet alongside the ones still running, up to
        # MAX_STRIP_COMETS (the oldest goes first), and a release stamps the newest one.
        for i in added:
            if self._dev_is_mode_a_strip(i):
                comets = self._strip_roll.setdefault(i, [])
                comets.append({'t0': now, 'rel': None,
                               'n': len(self._dev_slot_list(i)),
                               'step': roll_step if roll_step is not None else self.HL_ROLL_STEP_S})
                del comets[:-self.MAX_STRIP_COMETS]
        for i in removed:
            for entry in reversed(self._strip_roll.get(i, ())):
                if entry['rel'] is None:
                    entry['rel'] = now
                    break
        # Fade seeding + immediate push for the non-rollout devices only.
        for i in added:
            if i in self._strip_roll:
                continue
            self._highlight_fade[i] = {'mode': 'in', 't0': now,
                                       'dur': (self.MIC_ATTACK_S if i in mic_devs
                                               else self.HIGHLIGHT_FADE_S)}
        for i in removed:
            if i in self._strip_roll:
                continue
            # warm= must match how _set_light actually RENDERED this device while it was held
            # (`warm=self._warm_hold(index)`), because that is the colour genuinely on
            # stage and therefore the colour the release has to fade down FROM. Without it a
            # bulb recorded the scene colour maxed out instead of its warm white — so the white
            # vanished in a single frame and the 0.5s fade ran scene-colour-to-scene-colour,
            # which reads as a hard snap out of white rather than a fade. Measured on the live
            # rig 2026-09-13: the held bulb showed (255,196,137), the fade started from
            # (255,0,110). Wrong since 2026-07-09; mic lights just made releases frequent
            # enough to notice.
            hr, hg, hb, _ = self._highlight_color(*self.live_color,
                                                  warm=self._warm_hold(i))
            _is_mic = i in mic_devs
            self._highlight_fade[i] = {'mode': 'out', 't0': now, 'from': (hr, hg, hb),
                                       'dur': (self.MIC_FADE_S if _is_mic
                                               else self.HIGHLIGHT_FADE_S),
                                       # Flagged rather than inferred from `dur`: the Mic Light
                                       # switch goes green while a mic light is ON STAGE, and the
                                       # fade tail is still on stage. Reading it back off the
                                       # duration would break the moment the two values happened
                                       # to match.
                                       'mic': _is_mic}
        self._highlight = new
        self._tm_track_hold(new | {d for d, _ in seg_new}, now)
        if new or seg_new:
            self._highlight_ts = now   # keepalive: see _highlight_check
        # Force the push: in a static scene no frame follows, so a rate-capped drop here would
        # leave a released bulb stuck bright (or a grabbed one un-lit). Rollout strips are driven
        # by the roll pump instead, so exclude them.
        bulb_added = {i for i in added if i not in self._strip_roll}
        bulb_removed = {i for i in removed if i not in self._strip_roll}
        for i in bulb_added:
            self._set_light(i, *self.live_color, force=True)
        # Released: restore the scene's resting state. On a static dark scene that means OFF — so
        # letting go of a bulb in 'off' turns it back off, not on.
        if self.current == 'off':
            for i in bulb_removed:
                self._set_light_reliable(i, 0, 0, 0, on=False)
        else:
            for i in bulb_removed:
                self._set_light(i, *self.live_color, force=True)
        # Pump extra frames through the fade window so a STATIC scene (no natural per-tick repaint)
        # still eases in/out. Time-based blend → re-pushing is idempotent for a given instant.
        if bulb_added or bulb_removed:
            off_scene = self.current == 'off'
            # Pump for the LONGEST duration actually seeded above, not the constant. A mic
            # release asks for MIC_FADE_S (0.5s) while HIGHLIGHT_FADE_S is 0.4s, so a fixed
            # constant stopped pushing a fifth of the way from the end and the last stretch
            # snapped — on a static scene, where this thread is the only thing repainting.
            _pump_s = max([self.HIGHLIGHT_FADE_S]
                          + [self._highlight_fade[i].get('dur', self.HIGHLIGHT_FADE_S)
                             for i in (bulb_added | bulb_removed)
                             if i in self._highlight_fade])

            def _pump(added=bulb_added, removed=bulb_removed, off_scene=off_scene,
                      pump_s=_pump_s):
                t_end = time.monotonic() + pump_s
                while time.monotonic() < t_end:
                    time.sleep(0.03)
                    for i in added:
                        self._set_light(i, *self.live_color, force=True)
                    for i in removed:
                        if off_scene:
                            self._set_light_reliable(i, 0, 0, 0, on=False)
                        else:
                            self._set_light(i, *self.live_color, force=True)

            threading.Thread(target=_pump, daemon=True).start()

    def _cell_to_dev_seg(self, cell):
        """If `cell` is a grid cell owned by a per-segment ("Strip" unchecked) device's segment,
        return (device_idx, seg 1-based); else None. Lets a hold on one segment circle boost just
        that segment. Segment 1's own cell is included, so every segment is handled the same way."""
        if not self._seg_placements:
            return None
        for dev, ip in enumerate(self.light_map):
            if ip is None or self._seg_counts.get(dev, 1) <= 1:
                continue
            placement = self._seg_placements.get(ip)
            if not placement or _last_scan_devices.get(ip, "") not in self._per_segment_skus:
                continue
            try:
                k = placement.index(cell)
            except ValueError:
                continue
            return (dev, k + 1)
        return None

    def _dev_is_mode_a_strip(self, dev):
        """A continuous grid-extension strip ("Strip" checked, multi-segment) — the only device kind
        eligible for the hold rollout. Excludes per-segment ("Strip" unchecked) devices and bulbs."""
        if dev not in self._strip_indices:
            return False
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        if ip is None:
            return False
        if ip in self._seg_placements and _last_scan_devices.get(ip, "") in self._per_segment_skus:
            return False   # per-segment (mode B)
        return True

    def _push_seg_hold(self, dev, seg, boost):
        """Force-write one held/released per-segment segment now (static scenes don't repaint). The
        boost/restore decision lives in _set_slot via self._highlight_segs (already updated by the
        caller); here we just push a frame. Off restores → dark, else the scene color."""
        slot = self._dev_seg_slot(dev, seg)
        if slot is None:
            return
        if not boost and self.current == 'off':
            raw = (0, 0, 0, False)
        else:
            raw = self._strip_raw_buf.get(slot)
            if raw is None:
                raw = (self.live_color[0], self.live_color[1], self.live_color[2], True)
        self._set_slot(slot, raw[0], raw[1], raw[2], raw[3], force=True)

    def _roll_seg_boosted(self, entry, k, now):
        """True if segment k (0-based) is in a hold rollout's bright band right now. The forward
        (bright) wave from t0 lights every k<=front and holds them; after release a dark wave from
        rel un-lights k<=back, so the lit band is back < k <= front — its width stays fixed at the
        number of segments lit when the finger lifted, and it shoots down the strip and off the end.
        `entry` may be a strip's whole comet list (_strip_roll[dev]): lit if any comet lights k."""
        if isinstance(entry, list):
            return any(self._roll_seg_boosted(e, k, now) for e in entry)
        step = entry.get('step', self.HL_ROLL_STEP_S)
        front = (now - entry['t0']) / step
        if k > front:
            return False
        if entry['rel'] is None:
            return True
        back = (now - entry['rel']) / step
        return k > back

    def _roll_pump_loop(self):
        """Persistent daemon: while any strip is mid-rollout, drive a frame every ~30 ms so the
        bright/dark waves advance even on a static scene; idle-polls cheaply the rest of the time."""
        while True:
            _loop_cpu("roll")
            if self._strip_roll:
                try:
                    self._roll_tick()
                except Exception as e:
                    # Rate-limited: this loop runs at ~33Hz, so an exception that persists (a
                    # bug in _set_slot, say) wrote 33 identical lines a second and buried every
                    # other entry in crash.log — 34 copies of one UnboundLocalError is exactly
                    # how the 2026-09-13 mic-light freeze presented. Log the first immediately,
                    # then at most one every ROLL_ERR_QUIET_S, so a real fault is still loud but
                    # a stuck one cannot erase the log around it.
                    _now = time.monotonic()
                    if _now - self._roll_err_t >= self.ROLL_ERR_QUIET_S:
                        self._roll_err_t = _now
                        _crash_log(f"roll_tick error (continuing): {e!r}"
                                   + (f" [{self._roll_err_n} more since last]"
                                      if self._roll_err_n else ""))
                        self._roll_err_n = 0
                    else:
                        self._roll_err_n += 1
                time.sleep(0.03)
            else:
                time.sleep(0.1)

    def _roll_tick(self):
        """One rollout frame: retire finished strips, then repaint each rolling strip's segments via
        _set_slot (its per-segment boost decision paints the band; the rest show the scene color)."""
        now = time.monotonic()
        for dev in list(self._strip_roll.keys()):
            comets = self._strip_roll.get(dev)
            if comets is None:
                continue
            # Retire each comet whose dark wave has passed the last segment; the strip only goes
            # back to the scene once the last of them has.
            comets[:] = [e for e in comets if e['rel'] is None
                         or (now - e['rel']) / e.get('step', self.HL_ROLL_STEP_S) < e['n'] - 1]
            if not comets:
                self._strip_roll.pop(dev, None)
                self._roll_restore(dev)
                continue
            for slot in self._dev_slot_list(dev):
                raw = self._strip_raw_buf.get(slot)
                if raw is None:
                    raw = (self.live_color[0], self.live_color[1], self.live_color[2], True)
                self._set_slot(slot, raw[0], raw[1], raw[2], raw[3], force=True)

    def _roll_restore(self, dev):
        """Repaint a strip once with the scene's resting colors after its rollout finishes (the
        _strip_roll entry is already gone, so _set_slot renders normally). Off → dark."""
        off = self.current == 'off'
        for slot in self._dev_slot_list(dev):
            if off:
                raw = (0, 0, 0, False)
            else:
                raw = self._strip_raw_buf.get(slot)
                if raw is None:
                    raw = (self.live_color[0], self.live_color[1], self.live_color[2], True)
            self._set_slot(slot, raw[0], raw[1], raw[2], raw[3], force=True)

    def _highlight_check(self):
        """Expire a stranded hold: if something is held but the UI keepalive has gone silent for
        HIGHLIGHT_TTL_S (dropped release POST / crashed client), release everything so it doesn't
        sit stuck at full brightness. set_highlight([]) restores bulbs/segments and stamps the
        reverse wave on any rolling strip. Called from the signal-monitor loop with _stall_check."""
        if (self._highlight or self._highlight_segs) and \
                time.monotonic() - self._highlight_ts > self.HIGHLIGHT_TTL_S:
            self.set_highlight([])

    def _set_light_reliable(self, index, r, g, b, on=True):
        """Double-write one light, bypassing dirty-tracking — for on/off transitions
        where a single dropped UDP packet leaves a bulb out of sync (cf. _set_all_reliable)."""
        self._set_light(index, r, g, b, on, force=True)
        self._set_light(index, r, g, b, on, force=True)

    def _set_all(self, r, g, b, on=True, force=False):
        self.virtual.set_all(r, g, b, on)
        for i, ip in enumerate(self.light_map):
            if ip is None:
                self.virtual.set_light(i, 0, 0, 0, False)
        # Held/fading bulbs show full-bright in the UI mirror too (parity with _set_light).
        # Device keys only — _highlight_fade's (dev, seg) tuple keys (per-segment tap-chase)
        # belong to _set_slot; an int comparison against one would TypeError (see _set_indices).
        held_or_fading = set(self._highlight) | {k for k in self._highlight_fade
                                                 if not isinstance(k, tuple)}
        if held_or_fading:
            for i in held_or_fading:
                if i < len(self.light_map) and self.light_map[i] is not None:
                    hr, hg, hb, hon = self._highlight_blend(i, r, g, b, on, warm=self._warm_hold(i))
                    self.virtual.set_light(i, hr, hg, hb, hon)
        if self.real:
            self._last_frame_t = time.monotonic()
            dmx_idx = {i for i, ip in enumerate(self.light_map) if is_dmx(ip)}
            head_idx = {i for i in dmx_idx if dmx_output().is_head(dmx_start(self.light_map[i]))}
            hex_idx = {i for i in dmx_idx if dmx_output().is_hex(dmx_start(self.light_map[i]))}
            if held_or_fading or self._strip_indices or dmx_idx:
                # A held bulb needs the full-bright boost and a strip needs a whole-device fill;
                # set_all can't override per index, so fan out by index whenever either is present
                # (held = rare/only during a touch; strips = whenever the rig has one). Two
                # pre-windowed flavors so a strip floors at its own STRIP_REF_MIN instead of
                # silently inheriting the bulb floor (see _bri_apply / _set_indices' same fix).
                rr, rg, rb, ron, _ = self._bri_apply(r, g, b, on)
                sr, sg, sb, son, _ = self._bri_apply(r, g, b, on, strip=True)
                if dmx_idx:
                    dr, dg, db, don, _ = self._bri_apply(r, g, b, on, strip="dmx")
                if head_idx:
                    hr, hg, hb, hon, _ = self._bri_apply(r, g, b, on, strip="head")
                    vr, vg, vb, von, _ = self._bri_apply(r, g, b, on, strip="wheel")
                if hex_idx:
                    xr, xg, xb, xon, _ = self._bri_apply(r, g, b, on, strip="hex")
                for i, ip in enumerate(self.light_map):
                    if ip is None:
                        continue
                    held = i in held_or_fading
                    if held:
                        cr, cg, cb, con = self._highlight_blend(i, r, g, b, on,   # bypass cap
                                                                 warm=self._warm_hold(i))
                    elif i in self._strip_indices and i not in self._bulb_string_indices and i not in dmx_idx:
                        cr, cg, cb, con = sr, sg, sb, son
                    elif i in head_idx:
                        cr, cg, cb, con = ((vr, vg, vb, von) if dmx_output().is_wheel(dmx_start(ip))
                                           else (hr, hg, hb, hon))
                    elif i in hex_idx:
                        cr, cg, cb, con = xr, xg, xb, xon
                    elif i in dmx_idx:
                        cr, cg, cb, con = dr, dg, db, don
                    else:
                        cr, cg, cb, con = rr, rg, rb, ron
                    if i in self._strip_indices:
                        self._note_fill_raw(i, r, g, b, on)
                        if held or i in self._strip_roll:
                            self._strip_highlight_write(i, cr, cg, cb, con)
                        else:
                            self._strip_fill(ip, cr, cg, cb, con)
                    else:
                        self._dispatch_real(i, cr, cg, cb, con, force=force)
            else:
                rr, rg, rb, ron, _ = self._bri_apply(r, g, b, on)
                # Spread a forced full-stage burst (zone change, on/off, reliable resend) across a
                # short window on big rigs so we don't slam the AP with N simultaneous packets.
                spread = 0.12 if (force and len(self.light_map) > 40) else 0.0
                self.real.set_all(rr, rg, rb, ron, force=force, spread_s=spread)

    RESEND_GAP_S = 0.015

    def _set_all_reliable(self, r, g, b, on=True, blocking=True):
        """Send twice with a short gap — for commands where a missed packet is visible.
        force=True bypasses dirty-tracking so the redundant resend actually goes out.

        The gap matters (two packets back to back can be lost to the same collision), but WAITING
        for it does not. `blocking=False` schedules the resend instead of sleeping through it, for
        the callers that hold self._scene_lock: profiled across 40 switches in the simulator, this
        one sleep was 0.101s of the 0.147s total — 69% of all scene-switch build time, spent doing
        nothing, with the lock held and the stage mid-change.

        Strobe keeps the blocking form: it runs on its own scene thread, where the gap is part of
        its timing rather than a stall, and at speed it would otherwise spawn timers continuously.

        The scheduled resend is dropped if another scene switch has happened in the meantime —
        otherwise a fast double-switch could let the first scene's Off land 15ms into the second."""
        self._set_all(r, g, b, on, force=True)
        if blocking:
            time.sleep(self.RESEND_GAP_S)
            self._set_all(r, g, b, on, force=True)
            return
        gen = self._gen

        def _resend():
            if self._gen == gen:
                self._set_all(r, g, b, on, force=True)
        t = threading.Timer(self.RESEND_GAP_S, _resend)
        t.daemon = True
        t.start()

    JOIN_COURTESY_S = 0.01
    """How long a scene switch will wait for the thread it is replacing. Short on purpose: a
    thread parked at its stop-event wait exits well inside this, and one mid-frame is not worth
    waiting for now that _stale_writer() makes its remaining writes no-ops."""

    def _kill(self):
        t = self._thread
        if t and t.is_alive():
            self._stop.set()
            t0 = time.monotonic()
            # Short, and no longer load-bearing: _stale_writer() silences this thread's writes
            # the instant _start() bumps the generation, so nothing it does after this point can
            # reach the stage. The brief join is now only a courtesy to a thread already sitting
            # at its wait boundary (it exits in microseconds, and joining it keeps the common
            # case tidy); one busy rendering a frame is simply left to finish into the void
            # instead of holding the switch — and the whole stage — for 80-160ms.
            t.join(timeout=self.JOIN_COURTESY_S)
            dt = time.monotonic() - t0
            # 100ms was too coarse to see the thing it was measuring: on the rig every join came
            # in UNDER it while switches still cost 32-166ms, so the line never printed and the
            # join's real share stayed unknown. Ring-only and switches are rare, so log any join
            # worth a millisecond.
            if dt > 0.001:
                _diag_record("SCENE-T", f"kill join {dt*1000:.0f}ms", to_disk=False)
        # Do not clear/reuse self._stop — _start swaps in a fresh event and bumps the
        # generation, so even a loop that didn't exit in time is now superseded and
        # cannot resurrect when a new loop starts.
        self._thread = None
        # A handoff _set_scene_locked just set up for the generation _start() (our caller) is
        # about to create must NOT be retired here — that killed the crossfade's own outgoing
        # thread within milliseconds of its creation, defeating the entire soft-handoff
        # mechanism (found 2026-08-26: this is why Mirror's not-yet-revealed slots went dark
        # instead of continuing to animate during the converge cascade — every SCENE_ENTRY-gated
        # scene's handoff was silently broken this way, just most visible on Mirror because its
        # "converge" reveal exposes nearly the whole stage at once, compounded by the strip
        # entry-dim). self._handoff_gen == self._gen + 1 iff _set_scene_locked just computed it
        # for the very switch this _kill() call belongs to (checked before _start() below bumps
        # self._gen) — _set_scene_locked's own explicit _retire_outgoing() call already retired
        # any OLDER outgoing generation before setting this one up, so skipping here just once
        # is safe; a later hard switch's _kill() will retire this one normally once the guard no
        # longer matches.
        if self._handoff_gen == self._gen + 1:
            return
        self._retire_outgoing()

    def _retire_outgoing(self):
        """Force-stop any lingering soft-handoff outgoing thread (see _set_scene_locked /
        live crossfade rollout). Called by _kill() (hard switches must leave no lingering
        thread) and before starting a new soft handoff (only one outgoing generation is
        ever kept alive at a time)."""
        t = self._outgoing_thread
        if t and t.is_alive():
            self._outgoing_deadline = 0.0   # _is_current() now rejects that generation
            # Wake it up NOW instead of waiting for it to notice on its own. Previously this
            # relied on the thread reaching its own next loop-top check, but that check only
            # happens once its CURRENT self._stop.wait(...) call returns — and every scene loop
            # body reads `self._stop` live, which _start() had already reassigned to the
            # INCOMING scene's fresh Event by the time we get here. So the outgoing thread was
            # actually blocked waiting on the WRONG Event (one nothing here ever sets) and could
            # only exit once ITS OWN wait() timed out on its own — hundreds of ms for a
            # beat-quantized wait. Live-measured 2026-08-25: this made the join below hit its
            # ceiling on essentially every crossfade, with nothing rendering in the meantime —
            # that dead window was misread as GIL scheduling pressure (see the file history of
            # this timeout shrinking from 0.5s to 0.15s) rather than fixed at the source. Now
            # each thread captures its own stop Event once at start time (self._tls.stop, see
            # _start) and _set_scene_locked captures it again as self._outgoing_stop right
            # before handing off — so THIS call reaches the exact Event the thread is actually
            # sleeping on.
            if self._outgoing_stop is not None:
                self._outgoing_stop.set()
            t0 = time.monotonic()
            # Same courtesy join as _kill's — see JOIN_COURTESY_S. Its writes are already
            # silenced by _stale_writer() (the deadline above put this generation out of the
            # crossfade window), so there is nothing left to wait for.
            t.join(timeout=self.JOIN_COURTESY_S)
            dt = time.monotonic() - t0
            if dt > 0.1:
                where = ""
                if t.is_alive():
                    frm = sys._current_frames().get(t.ident)
                    stack = []
                    while frm is not None and len(stack) < 6:
                        stack.append(f"{frm.f_code.co_name}:{frm.f_lineno}")
                        frm = frm.f_back
                    where = " stuck at " + " < ".join(stack)
                _diag_record("SCENE-T", f"retire join {dt*1000:.0f}ms{where}", to_disk=False)
        self._outgoing_thread = None
        self._outgoing_stop = None

    def _rollout_end(self, name, instant):
        """Monotonic time until which colour drift is paused for `name`'s entry rollout.

        Gate scenes: the gate's own end. Authored and location entries pick their track inside
        the scene thread, so they get the AUTHORED_HANDOFF_BEATS ceiling and cut it short via
        _end_outgoing_window() when they finish. Everything else fades in over about 2 beats
        (min 2s). An instant switch has no rollout."""
        if instant or name == "off":
            return 0.0
        now = time.monotonic()
        beat_s = max(0.05, self.tap.beat_seconds)
        if self._entry_gate is not None:
            return self._entry_gate["until"]
        if name in self.AUTHORED_REVEAL_SCENES:
            return now + self.AUTHORED_HANDOFF_BEATS * beat_s
        if name in self.SELF_REVEAL_SCENES:
            return now + self.SELF_REVEAL_HANDOFF_MULT * beat_s * self.SPEED_EXPLODE[
                self.scene_speeds.get(name, 1)]
        return now + max(2.0, 2.0 * beat_s)

    def _end_outgoing_window(self):
        """Close the soft-handoff window NOW, without joining. Safe to call from a render loop.

        _retire_outgoing() joins for up to JOIN_COURTESY_S, which is fine at a scene switch and
        not fine inside a scene's own frame loop. Dropping the deadline is enough on its own:
        _is_current() / _stale_writer() reject that generation immediately, and setting its stop
        Event wakes it out of its wait rather than leaving it to time out. The thread object is
        tidied by the next _retire_outgoing()."""
        if getattr(self._tls, 'gen', -1) == self._gen:
            # The entry is done: drift may move again (see _rollout_end). Only the CURRENT
            # scene's entry may say so — an old one finishing late must not cut the new one short.
            self._rollout_until = 0.0
        if self._outgoing_thread is not None:
            self._outgoing_deadline = 0.0
            if self._outgoing_stop is not None:
                self._outgoing_stop.set()

    def _stale_writer(self, gen=None):
        """True when the CALLING thread is an abandoned scene generation — neither the current
        scene nor a crossfade's live outgoing one — and so must not paint the stage.

        This is what lets a scene switch stop WAITING for the old thread. A switch used to join
        the outgoing thread, and the join was load-bearing: nothing rejected a dead generation's
        writes, so the only thing stopping the old scene's last frame from landing on top of the
        new one was blocking until that thread finished. But a scene thread can only notice it
        has been superseded at its next loop-top check, so the join's real cost is however long
        the outgoing scene's CURRENT frame takes — measured on the rig at 80-160ms, with a
        stack dump catching one thread mid-render at `_split_loop:12508`. That is most of a
        switch: switches over 150ms all had a join over 100ms, while the cheap ones had none.

        Dropping the write instead of waiting for it is the same outcome — that frame belongs to
        a scene that no longer exists either way — reached without stalling the switch.

        Threads that never captured a generation (gen -1: mapping, holds, Beat Light, the idle
        reassert, HTTP handlers) are NOT scene generations and always pass. Only a thread that
        once WAS a scene, and has since been superseded, is silenced."""
        if gen is None:
            gen = getattr(self._tls, 'gen', -1)
        if gen < 0 or gen == self._gen:
            return False
        return not (gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline)

    def _is_current(self):
        """A scene loop is current while its captured generation matches _gen, OR it's the
        outgoing generation of a live crossfade rollout (soft handoff) still inside its
        grace window. Lets an abandoned loop exit even if its join timed out, so at most
        two generations ever drive the bulbs at once (incoming + one outgoing)."""
        gen = getattr(self._tls, 'gen', -1)
        if gen == self._gen:
            return True
        return gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline

    def _outgoing_active(self):
        """True for the calling thread while it's the outgoing generation of a live
        crossfade rollout still inside its grace window — see _set_scene_locked."""
        gen = getattr(self._tls, 'gen', -1)
        return gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline

    @property
    def live_color(self):
        """The color a scene loop should render ITSELF in. Generation-aware: many scene
        loops (disco, fireworks, ocean, sparkle) read this every frame so a live color
        tweak updates mid-scene — but that means the OUTGOING thread of a soft handoff
        would instantly start rendering the INCOMING scene's color the moment
        _set_scene_locked writes it below, defeating the point of keeping it alive to show
        the old scene still animating. The outgoing thread gets its own frozen snapshot
        instead (see _outgoing_live_color)."""
        if self._outgoing_active():
            return self._outgoing_live_color
        return self._live_color_val

    @live_color.setter
    def live_color(self, value):
        self._live_color_val = value

    @property
    def drift_amount(self):
        """Same generation-aware treatment as live_color, and for the same reason — several
        of the same scene loops read this every frame too."""
        if self._outgoing_active():
            return self._outgoing_drift_amount
        return self._drift_amount_val

    @drift_amount.setter
    def drift_amount(self, value):
        self._drift_amount_val = value

    def _start(self, fn):
        self._kill()
        self._stop = threading.Event()
        stop_event = self._stop   # captured now, not re-read inside _runner — see _tls.stop below
        self._gen += 1
        gen = self._gen
        def _runner():
            self._tls.gen = gen
            # This thread's OWN stop Event, captured once — never re-read from self._stop, which
            # a LATER _start() call will reassign out from under a thread that's still running as
            # an outgoing crossfade generation (see _outgoing_stop/_retire_outgoing for why that
            # used to silently break early-wakeup). Every self._stop.wait()/.is_set() in scene
            # loop bodies now goes through self._tls.stop instead, so each thread keeps listening
            # to the Event it actually started with, for its whole life.
            self._tls.stop = stop_event
            self._last_frame_t = time.monotonic()
            try:
                fn()
            except BaseException as e:
                # A scene thread that dies takes the whole stage with it: every light holds its
                # last frame forever while Beat Light, the roll pump and the idle-reassert loop
                # all keep running, so from the operator's side "the scene froze" and only a
                # manual scene change brings it back.
                #
                # This used to read "a crash here is logged by threading.excepthook; the stall
                # watchdog then auto-restarts the scene within STALL_S". The first half was true.
                # The second was not: _stall_check fires on _last_frame_t going stale, and
                # _last_frame_t is stamped by EVERY write path — including the two loops above,
                # which are still alive. The age never grows, so the watchdog never fires. Live
                # 2026-09-13, an UnboundLocalError in _set_slot froze the stage indefinitely on
                # every mic light that touched a strip (see that fix).
                #
                # So recover from the place that actually knows the thread died. Gen-guarded: a
                # superseded generation (a retired crossfade outgoing thread) must NOT respawn —
                # someone else already owns the stage.
                _crash_log("SCENE-THREAD-DIED scene=%s gen=%d — %r\n%s"
                           % (self.current, gen, e, traceback.format_exc()))
                name, t_crash = self.current, time.monotonic()
                label = name[:1].upper() + name[1:]   # "disco" -> "Disco", as on its button
                if self._gen == gen and name != "off":
                    def _restart():
                        self.set_scene(name, reason="thread-crash-restart")
                        # The Health line goes out AFTER the restart, fenced, so it can say how
                        # long the stage was frozen and can never cost the restart itself (see
                        # telemetry-must-not-gate-recovery). The error is in crash.log.
                        try:
                            out_s = time.monotonic() - t_crash
                            _tm_event("SCENE-CRASH", "%s scene crashed — back after %s"
                                      % (label, "%.1fs" % out_s if out_s < 10 else _fmt_dur(out_s)),
                                      sev=3, gap=0)
                        except Exception:
                            pass
                    threading.Thread(target=_restart, daemon=True).start()
                else:
                    _tm_event("SCENE-CRASH", "%s scene crashed%s"
                              % (label, "" if name == "off" else " (already replaced)"),
                              sev=3, gap=0)
        self._thread = threading.Thread(target=_runner, daemon=True)
        self._thread.start()

    def _rainbow_loop(self, r, g, b):
        # ONE continuous field across every render SLOT — floods AND strip segments. A flood is one
        # slot at its cell; a strip is N slots marching outward (via the slot table), so the rainbow
        # flows off the floods straight into the strip with no special path. With NO strip the slot
        # array is 1:1 with the devices and _set_slot delegates to _set_light, so this is byte-for-
        # byte the original flat/multi rainbow — the proven-rig safety contract.
        n = self._n_slots()
        start_h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        # Strip segments are ordinary render slots with real (x, y) coords (_cell_slot / _strip_coords),
        # so they flow through light_rgb() below exactly like a flood — no separate strip path needed.
        # Razer streaming made per-segment repaint free, so the old 4-block hack (see git history) is gone.
        # The SPEED buttons (slow→fast) drive BOTH the hue-change rate (SPEED_RAINBOW) AND how fast
        # the BRIGHT WAVE roams across the stage (WAVE_ROAM_S, indexed by the same speed). So one
        # "speed" control makes the whole rainbow move faster — the drift slider stays plain color
        # drift and no longer touches the roam.
        # Beats per roam sweep per SPEED button (slow → fast); doubled from the old wall-clock
        # seconds so a ~120bpm beat reproduces the prior feel, now scales with tempo.
        WAVE_ROAM_S = [48.0, 28.0, 16.0, 8.0]
        wave_pos = 0.0   # initialized before rollout so entry matches main loop
        wave_dir = 1.0

        # Hue spreads LINEARLY along the lights — the pre-strips bulb rainbow, restored exactly:
        # the whole stage is ONE ordered rainbow (start_h → start_h+SPREAD) marching with time,
        # adjacent cells a small ordered hue step apart. (The drift-gated ±sin() fold that briefly
        # replaced this made hue non-monotonic across the stage — neighbors landed on opposite
        # slopes of the sine and the "rainbow" read as low-light disco. See git history.)
        # On a 3–4-row stage the hue spreads along the DIAGONAL (col + row) so the rainbow travels
        # diagonally across the yard; on 1–2 rows it's the original flat-index spread.
        multi = self._multi_row()
        C = self._cols() if multi else max(n, 1)
        # How much of the hue wheel the stage spans at one instant. >1.0 means MORE than a full
        # 360°, so the stage always shows a complete rainbow with the ends wrapping past each
        # other — e.g. blue at the left, orange in the middle, blue again at the right. Raised
        # 2026-09-07 (was 0.22 flat / 0.85 multi): 0.22 is only ~79° of the wheel, so a 1-2 row
        # rig showed a single red->green ramp rather than a rainbow. This is purely the SPATIAL
        # span — the roam wave, the hue-change rate and the drift slider are all untouched.
        SPREAD = 1.15
        # Normalize the diagonal by the FULL slot field (bulbs + strip segments), so the total
        # span is always exactly SPREAD — one rainbow across everything, never a second wrap
        # where a strip extends the grid. Bulbs-only rigs: identical to the old stage-extents
        # normalization (d_min 0, d_range (C-1)+(Rn-1)).
        if multi:
            dvals = [self._cell_slot(s)[0] + self._cell_slot(s)[1] for s in range(n)]
            d_min = min(dvals) if dvals else 0.0
            d_range = max((max(dvals) - d_min) if dvals else 1.0, 1e-6)
        # NOTE: 1–2 rows intentionally keeps the RAW slot-array index for position (not each
        # segment's real stage cell) — tried mapping a per-segment strip's segments to their true
        # placed cell (matching the chase/checkers fix below), but rainbow's hue is a CONTINUOUS
        # cyclic value along the physical wire, not a discrete per-zone color: real-cell mapping
        # put a big color SEAM exactly where the strip wraps from the back row to the front row
        # (physically adjacent segments, but far apart in flat cell-index terms), which read as
        # "destroyed" on hardware. Segment-order keeps the strip's own gradient smooth (just
        # possibly a narrower slice of the overall spread), which looks right for a continuous LED
        # run even though it isn't literally "this segment's real (x,y)".

        # Strip segments flow through the SAME field as the floods (seam EXTEND): one continuous
        # rainbow rolls off the bulbs straight into the strip via each segment's real (x,y) —
        # a side strip shows just its SLICE of the stage gradient (e.g. mostly blue/purple),
        # scrolling continuously with the field. Same brightness band as the bulbs too: authored
        # 0.30→1.0, which _bri_apply(strip=True) maps to ~33%→100% — the strip rides the roaming
        # wave with the bulbs instead of crushing near-black at the trough.

        def light_rgb(i, phase, wp):
            if multi:
                col, row = self._cell_slot(i)
                light_phase = (phase + ((col + row - d_min) / d_range) * SPREAD) % 1.0
                x = col / max(C - 1, 1)
            else:
                light_phase = (phase + i / max(n, 1) * SPREAD) % 1.0
                x = i / max(n - 1, 1)
            hue = hue_add(start_h, light_phase)
            rv, gv, bv = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
            dist = abs(x - wp)
            wb = max(0.0, math.cos(math.pi * min(dist, 0.5) * 2))
            value = 0.30 + 0.70 * wb   # fixed wave depth (30%→100%), bulbs and strips alike
            return (int(rv * 255 * value), int(gv * 255 * value), int(bv * 255 * value))

        def frame_color(slot, phase, wp):
            return light_rgb(slot, phase, wp)

        # Entry: the centre-out bloom reveal gate (SCENE_ROLLOUT), like Ocean. This used to be
        # a whole-stage ~2-beat fade from each light's prior colour, all together. The rainbow
        # itself (hue cycle + roaming brightness wave) starts moving at t=0 underneath the gate.
        self._stop_drift()
        if self.drift_amount > 0:
            self._restart_drift()

        phase = 0.0
        prev_t = time.time()
        glide = None   # (from_h, signed delta, t0) while a colour press glides the anchor
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            cw = self._color_wash
            if cw is not None and cw.get("remap"):
                # The generic wash (_wash_remap) turns each not-yet-reached light back from the
                # NEW anchor, so the anchor must be the new colour from the very first frame of
                # it -- waiting for _color_dirty left one frame turned back twice.
                start_h, glide = colorsys.rgb_to_hsv(*(c / 255 for c in self.live_color))[0], None
            if self._color_dirty:
                # A color change was otherwise invisible here: start_h was captured once at
                # scene entry and never re-read, so a swatch press while Rainbow was running had
                # no effect until the scene was re-entered. Re-anchor the traveling hue cycle to
                # the newly picked color — GLIDING the anchor round the short way over
                # COLOR_FADE_S (2026-09-23: it used to jump instantly, the one scene that
                # snapped while the other FADE scenes melt over ~2s).
                h_to, _, _ = colorsys.rgb_to_hsv(*(c / 255 for c in self.live_color))
                glide = (start_h, ((h_to - start_h + 0.5) % 1.0) - 0.5, time.monotonic())
                if self._color_wash is not None and self._color_wash.get("remap"):
                    # The generic wash (_wash_remap) carries the press light by light from the
                    # old anchor; gliding as well would turn the hue twice.
                    start_h, glide = h_to, None
                self._color_dirty = False
            if glide is not None:
                g_from, g_delta, g_t0 = glide
                ge = min(1.0, (time.monotonic() - g_t0) / self.COLOR_FADE_S)
                start_h = (g_from + g_delta * ge * ge * (3 - 2 * ge)) % 1.0
                if ge >= 1.0:
                    glide = None
            speed = self.scene_speeds.get('rainbow', 1)
            cycle_s = self.tap.beat_seconds * self.SPEED_RAINBOW[speed]
            now = time.time()
            dt = now - prev_t
            phase = (phase + dt / cycle_s) % 1.0
            prev_t = now

            # Roam speed from the SPEED button: slow button → slow roam, fast button → fast roam.
            # Tempo-scaled like the hue cycle above, so the whole rainbow moves with the music.
            sweep_s = self.tap.beat_seconds * WAVE_ROAM_S[speed]
            wave_pos += wave_dir * dt / sweep_s
            if wave_pos >= 1.0:
                wave_pos = 1.0; wave_dir = -1.0
            elif wave_pos <= 0.0:
                wave_pos = 0.0; wave_dir = 1.0

            for i in range(n):
                paint[i] = frame_color(i, phase, wave_pos)

            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider) — was hardcoded RAINBOW_STEP (~8 FPS)

    def _faded_complement(self, base, value=0.40):
        """The secondary (background) tint for split & checkers: the complement of `base`
        (opposite hue on the color wheel) faded hard toward a dim white, so it reads as a soft
        tint of the opposite color rather than a saturated clash. Greyscale input → dim white.
        The soft tint is then rescaled to `value` (default 40%) so the secondary reads dimmer
        than the full-bright primary — more contrast, and it scales with the min thumb like the
        rest of the band."""
        r, g, b = base
        h, s, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        cr, cg, cb = colorsys.hsv_to_rgb(hue_add(h, 0.5), s, 1.0)   # complement at full value
        FADE = 0.50             # pull 50% toward dim white (was 0.75 — read too close to plain
                                 # white/off-white; still softened, but the complement hue reads
                                 # clearly now) — shared by Split and Checkers
        DIM_WHITE = 175        # dim-white target the complement fades into
        mixed = [c * 255 * (1 - FADE) + DIM_WHITE * FADE for c in (cr, cg, cb)]
        m = max(mixed) or 1.0
        scale = (value * 255.0) / m   # rescale the soft tint down to the target value, hue preserved
        return tuple(int(c * scale) for c in mixed)

    def _checkers_schedule(self, ordered_devs):
        """[(seconds from now, slot)] for sweeping Checkers across the stage: bulbs one device
        turn at a time in `ordered_devs` order, every strip wiping its own segments from t=0 over
        AUTHORED_STRIP_WIPE_BEATS. Shared by the entry and by a colour wash."""
        base_step_beats = self._rollout_step_beats()
        bulb_devs = [d for d in ordered_devs if len(self._cell_slots(d)) <= 1]
        strip_devs = [d for d in ordered_devs if len(self._cell_slots(d)) > 1]
        sched, _ = self._flyby_slots(bulb_devs, base_step_beats)
        beat_s = self.tap.beat_seconds
        for dev in strip_devs:
            # Inner end first, so every strip wipes outward from the middle of the stage
            # (2026-10-07: both strips wiped the same way, left-to-right or right-to-left).
            # _cell_slots is in left-to-right build order; _slot_seg_pos counts from the inner end.
            slots = sorted(self._cell_slots(dev), key=lambda s_: self._slot_seg_pos.get(s_, 0))
            strip_t = self._entry_strip_wipe_s(beat_s)
            for j, slot in enumerate(slots):
                sched.append((strip_t * j / len(slots), slot))
        sched.sort(key=lambda e: e[0])
        return sched

    def _checkers_wash(self, ordered_devs, old_rgb):
        """Start a colour wash across Checkers in its entry order, in a fresh random direction
        like the entry itself. Called on the flip after a colour press."""
        order = list(ordered_devs)
        if random.random() < 0.5:
            order.reverse()
        sched = self._checkers_schedule(order)
        now = time.monotonic()
        reveal = {slot: now + off for off, slot in sched}
        self._start_color_wash(reveal, now + (sched[-1][0] if sched else 0.0), old_rgb)

    def _checkers_entry(self, ordered_devs, slot_parity, r, g, b, sec):
        """Entry for Checkers: reveal the board as a beat-synced device sweep. A STRIP starts its
        own reveal at t=0 (all strips together), segments fanning out down its own line, instead
        of waiting on its device-index turn in the bulb sweep — matching _location_entry /
        _repaint_or_sweep. Each slot lands directly on its final alternating color (primary or
        faded complement), so no cell is painted twice. Honors hold/preview (_instant skips the
        waits). Returns the beat index the sweep ended on, or None if interrupted.

        The board FLIPS WITH THE BEAT while it rolls out (2026-09-21: "Checkers seems to do a
        quick flip right after the rollout is complete ... why doesnt it just flip the checkers
        while it rolls out if needed, and why does it do a flip at the very end, even on slow").
        It used to paint one FIXED parity for the whole sweep while the beat grid ran on
        underneath, so the pattern it left behind was stale by however long the rollout took —
        and the main loop's first frame snapped to the grid's current parity. That snap was the
        flip. Two things caused it and both are fixed here: each slot now takes its parity from
        the beat index AT THE MOMENT IT IS REVEALED, and a complement cell lands on its live
        decay envelope rather than on a flat colour the loop would immediately re-flash.

        The returned beat index is what stops the handover counting as a swap of its own: the
        caller seeds `phase` with it, so the next swap happens at the next real beat boundary."""
        sched = self._checkers_schedule(ordered_devs)
        # The scene's OWN swap period, which is what the parity below alternates on — not
        # `beat_s` above, which paces the reveal itself and is a plain beat.
        swap_s = self.tap.beat_seconds * self.SPEED_BEATS[self.scene_speeds.get('checkers', 1)]
        t0 = time.monotonic()
        bi = self._beat_index(swap_s)
        revealed = []
        i = 0
        # A frame loop, not a walk down the schedule. Painting each slot ONCE as it lands is
        # what left the earlier half of the board on a stale parity: a swap in the middle of a
        # rollout has to flip the cells that are ALREADY on stage, not just change what the
        # remaining ones land on. Measured on a Slow rollout with a swap landing halfway: 23 of
        # 58 slots still flipped at the handover with a paint-once entry. So every revealed
        # slot is repainted every frame here, exactly as the main loop does — for the second or
        # two an entry lasts, that is the same cost the scene pays anyway.
        while True:
            if self._tls.stop.is_set():
                return None
            elapsed = time.monotonic() - t0
            while i < len(sched) and (self._instant or sched[i][0] <= elapsed):
                revealed.append(sched[i][1])
                i += 1
            bi = self._beat_index(swap_s)
            # Same grid-anchored swap time the loop uses, so a cell revealed mid-beat shows its
            # decay part-way down instead of at the top of a fresh one.
            swap_t = (self.phase_origin - self.beat_latency) + bi * swap_s
            frac = self._saw_frac(swap_t, swap_s, time.time())
            for slot in revealed:
                if slot_parity.get(slot, 0) == (bi % 2):
                    self._set_slot(slot, r, g, b)
                else:
                    self._set_slot_env(slot, sec[0], sec[1], sec[2], frac, peak=0.70)
            if i >= len(sched):
                # The board is fully on stage: let the outgoing scene go now rather than at
                # AUTHORED_HANDOFF_BEATS. Safe from inside a render loop -- it drops the
                # deadline and wakes the old thread, it never joins.
                self._end_outgoing_window()
                return bi
            # Wake for the next reveal, or for the next frame, whichever comes first — the
            # frame cap is what keeps the envelope moving between two distant reveals.
            nxt = sched[i][0] - (time.monotonic() - t0)
            # Floored at 1ms so the loop always moves forward. Without it a next-reveal that is
            # a float hair away rounds the wait to ~0 and this spins, which a real clock hides
            # (it advances on its own) and a test clock does not.
            self._tls.stop.wait(max(0.001, min(nxt, self._frame_wait_dt(swap_s))))

    # Chunky segments (2026-09-16). The ropes turned out to carry 42 addressable zones, not the
    # 15 the cloud API reports (see the segment-count note), which left the two DISCRETE scenes
    # far too fine-grained: Checkers alternated 42 times down a single rope and Disco scattered
    # 42 independent hues along it, so both read as noise rather than as a pattern. Those two
    # scenes now paint BLOCKS of adjacent segments as one visual cell. Every other scene either
    # flows continuously (Rainbow, Aurora, Shift) or already derives its geometry from the strip
    # length, so none of them needed this.
    #
    # The counts are baked in per scene (user request 2026-09-16: "14 seems good for checkers,
    # and 7 for Disco"), but each is a TARGET, not a literal — see _block_size.
    CHECKERS_BLOCKS = 14
    DISCO_BLOCKS = 7

    @staticmethod
    def _block_size(n, want):
        """Segments per visual block: the divisor of `n` whose block count sits nearest `want`.

        Equal-width blocks are the entire point, so the COUNT is snapped to a divisor rather
        than the width being rounded off. A strip whose last block came out a different width
        from the rest would show a seam at exactly the place the pattern is meant to be most
        regular. 42 lands on 14 and 7 exactly; a 15-segment guest strip snaps to 15 and 5, which
        is what these scenes already looked like there, so nothing regresses for other hardware.
        Ties break toward the larger count, i.e. the finer and more conservative look."""
        if n <= 1:
            return 1
        best = min((d for d in range(1, n + 1) if n % d == 0),
                   key=lambda d: (abs(d - want), -d))
        return n // best

    def _seg_blocks(self, want):
        """Group every continuous strip's segments into equal blocks of about `want` per strip.

        Returns (lead, members, bindex): `lead` maps each strip segment slot to the slot LEADING
        its block, `members` maps a leading slot to every slot in its block, and `bindex` gives a
        slot's block number within its own device (0-based). Slots that are not on a continuous
        strip appear in none of the three — a caller treats those as a block of one, which is
        exactly what a bulb already is. A strip whose block size works out to 1 is skipped too,
        so a device that was already coarse enough behaves precisely as it did before."""
        lead, members, bindex = {}, {}, {}
        for dev in self._comet_strip_indices:
            segs = self._dev_slot_list(dev)
            bs = self._block_size(len(segs), want)
            if bs <= 1:
                continue
            for k, s in enumerate(segs):
                bi = k // bs
                head = segs[bi * bs]
                lead[s] = head
                bindex[s] = bi
                members.setdefault(head, []).append(s)
        return lead, members, bindex

    def _checker_groups(self, rows, block=1):
        """Split render slots into the two alternating checkerboard groups.

        Parity comes from each slot's REAL (x, y) on the stage, never from its index within its
        row. Those stop being the same thing the moment a strip is involved: _rows_slots buckets
        slots by y, so a VERTICAL strip puts its 15 segments into 15 DIFFERENT rows, and a slot's
        index within a row is merely its rank among whatever else happens to share that y. A row
        that also contains a bulb shifts every later index by one, so the alternation broke at
        that boundary — this rig showed two adjacent segments the same color on all four strips
        ("the 15th segment is the same as the 14th", 2026-09-08).

        Stage coordinates are immune to row membership: a strip's segments are one whole step
        apart along its row (_strip_coords), so it alternates cleanly along its whole length no
        matter what shares its row.

        `block` above 1 chunks each strip (see _seg_blocks), and a chunked strip takes its parity
        from the BLOCK INDEX instead of from coordinates. It cannot use the block leader's own
        (x, y): leaders sit `bs` cells apart, so any EVEN block size gives every leader on a
        strip the same coordinate parity and paints the whole rope a single colour. Counting
        blocks alternates correctly for every block size. Segment 0's cell still seeds the
        parity, which is what keeps neighbouring strips in counter-phase as before."""
        override = {}
        if block > 1:
            _lead, _members, bindex = self._seg_blocks(block)
            for dev in self._comet_strip_indices:
                segs = self._dev_slot_list(dev)
                if not segs or segs[0] not in bindex:
                    continue
                x0, y0 = self._cell_slot(segs[0])
                base = (int(round(x0)) + int(round(y0))) % 2
                for s in segs:
                    override[s] = (base + bindex[s]) % 2
        group_a, group_b = [], []
        for slot in (s for row in rows for s in row):
            p = override.get(slot)
            if p is None:
                x, y = self._cell_slot(slot)
                p = (int(round(x)) + int(round(y))) % 2
            (group_a if p == 0 else group_b).append(slot)
        return group_a, group_b

    def _checkers_loop(self, r, g, b):
        if self._multi_row():
            # True checkerboard: primary / faded-complement by (row + col) parity, swapping each
            # 2-beat cycle. Uses slot rows so strip segments alternate within the strip.
            rows = self._rows_slots()
            C = self._cols()
            group_a, group_b = self._checker_groups(rows, self.CHECKERS_BLOCKS)
            r, g, b = self.staged_color
            sec = self._faded_complement((r, g, b))
            # Entry: sweep device-columns, revealing each slot's final alternating color as it lands.
            dev_rows = self._rows()
            slot_parity = {}
            for slot in group_a: slot_parity[slot] = 0
            for slot in group_b: slot_parity[slot] = 1
            cols = list(range(C))[::random.choice([1, -1])]
            # Column sweep order in DEVICE space — _checkers_entry expands each device to its
            # slots itself, sweeping a strip's segments within the device's single step.
            ordered_devs = [drow[ci] for ci in cols for drow in dev_rows if ci < len(drow)]
            entry_bi = self._checkers_entry(ordered_devs, slot_parity, r, g, b, sec)
            if entry_bi is None:
                return
            # Hand over ON the beat the rollout ended on, not as a swap of its own: the board
            # already shows that beat's parity and envelope (see _checkers_entry).
            phase = entry_bi
            wash_old = (r, g, b)      # the colour a colour wash leaves (see _checkers_wash)
            swap_t = ((self.phase_origin - self.beat_latency)
                      + entry_bi * self.tap.beat_seconds
                      * self.SPEED_BEATS[self.scene_speeds.get('checkers', 1)])
            desc_key = None          # what the live recipes encode; see the Lever B block below
            desc_slots = frozenset()  # slots the workers cover; rebuilt on each restate
            while not self._tls.stop.is_set() and self._is_current():
                speed = self.scene_speeds.get('checkers', 1)
                beat_s = self.tap.beat_seconds * self.SPEED_BEATS[speed]
                bi = self._beat_index(beat_s)
                if bi != phase:                 # new beat → swap groups (refresh color each 2 beats)
                    phase = bi
                    self._beat_edge(beat_s)
                    # The GRID's boundary for this beat, not the wall clock of the frame that
                    # happened to notice it. _saw_frac decays from swap_t, so anchoring it to
                    # detection time started the white group's ramp as late as the frame was --
                    # and a scene loop can be a whole frame period late (10.3Hz measured on the
                    # rig under Strobe). This is the same reference _beat_index itself uses, so
                    # the ramp is correct even on a frame the loop genuinely missed.
                    swap_t = (self.phase_origin - self.beat_latency) + bi * beat_s
                    if self._color_dirty:
                        # A colour press lands on this flip (its next natural step) and washes
                        # across the board in the entry's order, not on the next even swap.
                        self._color_dirty = False
                        wash_old = (r, g, b)
                        r, g, b = self.live_color
                        self._checkers_wash(ordered_devs, wash_old)
                    elif phase % 2 == 0:
                        r, g, b = self.live_color
                sec = self._faded_complement((r, g, b))
                washing = self._color_wash is not None
                if washing:
                    sec_old = self._faded_complement(wash_old)
                # Colored group holds a constant brightness; the complement (white) group flashes on
                # the swap and decays to the floor over the beat — accentuating each beat. The flash
                # peaks at 70%, not full: near-white drives all three RGB channels, so at 100% it
                # visibly outshone the colored cells.
                prim, comp = (group_a, group_b) if phase % 2 == 0 else (group_b, group_a)

                # Lever B for Checkers. Everything on a strip here is constant BETWEEN swaps --
                # the primary group is a flat colour and the complement group is a pure
                # sawtooth from swap_t -- so with recipes on, both are stated once per swap and
                # the workers draw every frame in between on their own 40Hz ticks. Checkers was
                # the worst scene on the rig for this: 60 slots repainted every frame put the
                # frame BODY at 131ms against a 25ms budget, which made it body-bound
                # (frame_late_scene 6.6 == scene_hz 6.6, i.e. every frame already late) and
                # therefore immune to the beat-edge snap that fixed Strobe. Cutting the body is
                # the only lever that moves it.
                #
                # Bulbs in either group are NOT describable and keep being painted every frame,
                # or their envelope would freeze mid-decay -- hence _desc_target rather than
                # "did _desc_write succeed", since the steady state writes nothing at all.
                # Recipes carry ONE colour per group; a wash needs one per slot, so the frame
                # array paints everything until it is over (restated from scratch after).
                desc = self._desc_active() and not washing
                # What the live recipes encode. swap_t and beat_s ARE the recipe's t0 and tau,
                # so they belong here -- a tempo change moves tau and an _align_to_audio_beat
                # re-align moves t0, neither of which advances `phase`, and the workers would
                # otherwise keep decaying on the old grid.
                #
                # But they are compared with a TOLERANCE, not for equality, and that is the
                # whole difference between this working and not. Under real music the tracked
                # tempo is continuously fine-tuned every ODF window, so an exact (or even
                # 1ms-rounded) comparison changed on almost every frame and forced a full
                # 60-slot restate each time -- which put Checkers straight back to body-bound.
                # Measured with a 118.8 BPM file playing: 11.8ms late in a silent room, 113.9ms
                # under music, entirely because of this. A recipe whose tau is 1% stale or whose
                # t0 is 10ms stale is visually indistinguishable; a scene that repaints every
                # frame is not.
                key = (phase, (r, g, b), swap_t, beat_s)
                if desc:
                    self._desc_publish_bri()
                    restate = (not self._desc_live) or desc_key is None
                    if not restate:
                        restate = (desc_key[0] != phase or desc_key[1] != key[1]
                                   or abs(desc_key[2] - swap_t) > max(self.DESC_T0_TOL_MIN_S,
                                                                      beat_s * self.DESC_T0_TOL)
                                   or abs(desc_key[3] - beat_s) > beat_s * self.DESC_TAU_TOL)
                    if restate:
                        self._desc_restates += 1
                    if restate:
                        self._desc_live, desc_key = True, key
                        # Which slots the workers cover, resolved ONCE per swap rather than per
                        # slot per frame. _desc_target is only a few dict/list lookups, but the
                        # steady state runs it for all 60 slots at 20Hz to answer a question
                        # whose answer is fixed by the rig's geometry — and after the body came
                        # down to 35ms that was a visible share of what remained.
                        desc_slots = frozenset(
                            sl for sl in (group_a + group_b)
                            if self._desc_target(sl) is not None)
                else:
                    if self._desc_live:
                        self._desc_clear_all()   # hand every segment back before repainting
                    desc_key = None
                    restate = True

                frac = self._saw_frac(swap_t, beat_s, time.time())
                if desc and not restate:
                    # The whole of the win: strip segments are already being drawn by the
                    # workers (complement) or standing in the frame array (primary), so they
                    # are not touched at all. Only the bulbs cost anything.
                    for slot in prim:
                        if slot not in desc_slots:
                            self._set_slot(slot, r, g, b)
                    for slot in comp:
                        if slot not in desc_slots:
                            self._set_slot_env(slot, sec[0], sec[1], sec[2], frac, peak=0.70)
                elif washing:
                    for slot in prim:
                        self._set_slot(slot, *self._wash_rgb(slot, wash_old, (r, g, b)))
                    for slot in comp:
                        cs = self._wash_rgb(slot, sec_old, sec)
                        self._set_slot_env(slot, cs[0], cs[1], cs[2], frac, peak=0.70)
                else:
                    for slot in prim:
                        # The groups TRADE roles every swap, so a slot that was running the
                        # complement's envelope is now a flat cell: drop its recipe or the
                        # worker keeps decaying it underneath the colour written here.
                        if desc:
                            self._desc_clear(slot)
                        self._set_slot(slot, r, g, b)
                    for slot in comp:
                        if desc and self._desc_write(slot, sec[0], sec[1], sec[2],
                                                     swap_t, beat_s, peak=0.70):
                            continue
                        self._set_slot_env(slot, sec[0], sec[1], sec[2], frac, peak=0.70)
                self._tls.stop.wait(self._frame_wait_dt(beat_s))
            return

        # 1–2 row: even/odd slot positions alternate, strip segments counted individually.
        # _cell_slots (not _dev_slot_list): a per-segment strip's placed cell contributes its OWN
        # one segment slot at that cell's stage position, instead of the whole device dumping all
        # its segments, in segment order, at wherever the anchor cell falls in front/back.
        front = self._front(); back = self._back()
        all_slots = [s for dev in (back + front) for s in self._cell_slots(dev)]
        # Alternate per BLOCK, not per segment (see _seg_blocks): walk one entry per block —
        # its leader — and expand each back out to its members afterwards, so a whole block
        # lands in the same group. Anything that isn't a chunked strip segment leads a block
        # of one and so is picked up unchanged by the same walk.
        _lead, _members, _bi = self._seg_blocks(self.CHECKERS_BLOCKS)
        heads = [s for s in all_slots if _lead.get(s, s) == s]
        even_slots = [m for s in heads[0::2] for m in _members.get(s, (s,))]
        odd_slots  = [m for s in heads[1::2] for m in _members.get(s, (s,))]
        r, g, b = self.staged_color
        sec = self._faded_complement((r, g, b))
        # Entry: sweep device-columns, each slot reveals its final alternating color.
        slot_parity = {}
        for slot in even_slots: slot_parity[slot] = 0
        for slot in odd_slots:  slot_parity[slot] = 1
        if back:
            col_devs = [[back[i], front[i]] for i in range(min(len(back), len(front)))]
        else:
            col_devs = [[i] for i in front]
        col_devs = col_devs[::random.choice([1, -1])]
        ordered_devs = [dev for col in col_devs for dev in col]
        entry_bi = self._checkers_entry(ordered_devs, slot_parity, r, g, b, sec)
        if entry_bi is None:
            return
        phase = entry_bi                      # see the multi-row branch
        wash_old = (r, g, b)
        swap_t = ((self.phase_origin - self.beat_latency)
                  + entry_bi * self.tap.beat_seconds
                  * self.SPEED_BEATS[self.scene_speeds.get('checkers', 1)])
        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('checkers', 1)
            beat_s = self.tap.beat_seconds * self.SPEED_BEATS[speed]
            bi = self._beat_index(beat_s)
            if bi != phase:                     # new beat → swap groups (refresh color each 2 beats)
                phase = bi
                self._beat_edge(beat_s)
                swap_t = (self.phase_origin - self.beat_latency) + bi * beat_s   # see multi-row
                if self._color_dirty:     # see multi-row: the press washes in from this flip
                    self._color_dirty = False
                    wash_old = (r, g, b)
                    r, g, b = self.live_color
                    self._checkers_wash(ordered_devs, wash_old)
                elif phase % 2 == 0:
                    r, g, b = self.live_color
            sec = self._faded_complement((r, g, b))
            washing = self._color_wash is not None
            sec_old = self._faded_complement(wash_old) if washing else sec
            prim, comp = (even_slots, odd_slots) if phase % 2 == 0 else (odd_slots, even_slots)
            for slot in prim:
                if washing:
                    self._set_slot(slot, *self._wash_rgb(slot, wash_old, (r, g, b)))
                else:
                    self._set_slot(slot, r, g, b)
            frac = self._saw_frac(swap_t, beat_s, time.time())
            for slot in comp:
                cs = self._wash_rgb(slot, sec_old, sec) if washing else sec
                self._set_slot_env(slot, cs[0], cs[1], cs[2], frac, peak=0.70)   # white caps at 70% (see multi-row note)
            self._tls.stop.wait(self._frame_wait_dt(beat_s))

    def _split_corner_track(self, prev=None):
        """A boustrophedon ("U-turn") track over the stage starting from a random corner.
        Two rows → snake one row then the other in the opposite direction (e.g. front L→R,
        back R→L), one of the 4 corner orientations; one row → either end. The color fills
        along this track and recedes back along it, so a 2×4 reads e.g. 5-8,4-1 then 1-4,8-5.
        `prev` (the last track) is excluded so two consecutive cycles never start at the same
        corner.

        Returns SLOT indices, not device indices. Every strip is expanded into the track BEFORE
        any reversal — that ordering is the whole point. This used to hand back a DEVICE track
        which _split_loop expanded afterwards, so a right-to-left leg visited the devices 4,3,2,1
        but still walked each strip's own segments near-end-first. On a row of ropes that means
        the wipe reaches the far end of a strip and then jumps back to its near end to start the
        next one: the color crosses one boundary smoothly and the next one backwards, which is
        the 2026-09-07 report ("spreads the color from one rope to another the correct way
        sometimes, but not when the color is going the other way"). Reversing the already-flat
        slot list instead makes a leg run backwards THROUGH each strip as well as between them,
        so the color travels the row continuously in both directions."""
        def exp(devs):
            if not self._strip_indices:
                return list(devs)
            return [s for dev in devs for s in self._cell_slots(dev)]

        if self._multi_row():
            # One continuous boustrophedon snake over ALL rows. The primary fills along it and
            # recedes back (the ping-pong in _split_loop is unchanged); the faded complement fills
            # behind. Four corner orientations so consecutive cycles start at different corners.
            rows = [exp(row) for row in self._rows()]

            def snake(rows_order, flip_first):
                out = []
                for ri, row in enumerate(rows_order):
                    out += row if ((ri % 2 == 0) != flip_first) else row[::-1]
                return out

            rev = list(reversed(rows))
            tracks = [snake(rows, False), snake(rows, True), snake(rev, False), snake(rev, True)]
            tracks = [t for t in tracks if t]
            if prev and tracks:
                tracks = [t for t in tracks if t[0] != prev[0]] or tracks
            return random.choice(tracks) if tracks else []

        front = exp(self._front())
        back  = exp(self._back())
        if back:
            tracks = [
                front + back[::-1],     # front-left  start (e.g. 5-8, 4-1)
                front[::-1] + back,     # front-right start (e.g. 8-5, 1-4)
                back + front[::-1],     # back-left   start (e.g. 1-4, 8-5)
                back[::-1] + front,     # back-right  start (e.g. 4-1, 5-8)
            ]
        else:
            # One row only: use it directly (don't duplicate indices — they'd overwrite each
            # other each frame). Either end so it can start from either corner.
            tracks = [front, front[::-1]]
        if prev:
            tracks = [t for t in tracks if t[0] != prev[0]] or tracks   # never repeat the start corner
        return random.choice(tracks)

    def _split_loop(self, r, g, b):
        """Boustrophedon color wipe. The steady-state ping-pong is the ORIGINAL, unchanged
        per-light model (a strip's segments are individual positions in the wave). The ENTRY is
        the shared centre-out bloom reveal gate, with the stage held all-primary until it
        finishes (2026-10-07; it was a device-paced wipe of Split's own, see git history)."""
        def _devs_of(slot_track):
            """The devices the track visits, in first-appearance order — the entry rollout below
            still paces by DEVICE turn (a strip flies by in one step). Derived from the slot track
            rather than kept alongside it, so there is exactly one source of truth for direction."""
            out, seen = [], set()
            for s in slot_track:
                d = self._slots[s][0] if s < len(self._slots) else s
                if d not in seen:
                    seen.add(d)
                    out.append(d)
            return out

        # How many wipe-steps a BULB costs (2026-09-21: "Split's animation goes over bulbs as
        # fast as the segments ... I'd like bulbs to go 10x slower than they currently do. Keep
        # strips as is"). The wipe's position is measured in WEIGHTED steps from here down: a
        # strip segment still costs exactly 1, so the pace along a strip is bit-for-bit what it
        # was, and the front simply crawls while it is crossing a bulb. A full ping-pong
        # therefore takes much longer on a bulb-heavy rig — WT ~= n_segments + 10 * n_bulbs —
        # which is the requested behaviour, not drift. Expect a visible change of pace at each
        # bulb/strip boundary for the same reason.
        SPLIT_BULB_STEP_MULT = 10.0

        def _weights(track):
            """(w, W, WT): each slot's step cost, the cumulative cost BEFORE it, and the total.
            W is non-decreasing, which is what lets bisect find the front's slot each frame."""
            w, W, tot = [], [], 0.0
            for s in track:
                d = self._slots[s][0] if s < len(self._slots) else s
                wi = SPLIT_BULB_STEP_MULT if len(self._cell_slots(d)) <= 1 else 1.0
                W.append(tot)
                w.append(wi)
                tot += wi
            return w, W, tot

        all_lights = self._split_corner_track()
        dev_track = _devs_of(all_lights)
        n = len(all_lights)
        if n == 0:
            return
        w_step, w_cum, w_total = _weights(all_lights)
        period = 2 * w_total
        rv, gv, bv = self.live_color

        # Per-slot secondary color (the faded complement). A slot's secondary only updates when the
        # primary wave overwrites it — so when the primary color changes, slots currently showing
        # secondary keep their OLD complement until the new primary actually sweeps over them.
        bulb_sec = {idx: self._faded_complement((rv, gv, bv)) for idx in all_lights}
        # Secondary brightness aging (2026-09 request): a segment's faded-complement background
        # starts DIM right when the wipe front passes it (reverting it from primary) and brightens
        # gradually over SPLIT_SEC_RAMP_BEATS the longer it then sits untouched, instead of a flat
        # value — reads as a subtle "coming alive" glow rather than a static backdrop. Only
        # recomputed _faded_complement while a slot is actively ramping (bulb_dim_since holds an
        # entry); once the ramp finishes the entry is dropped and the slot falls back to the
        # cheap cached bulb_sec lookup exactly as before this feature, same cost as today at
        # steady state.
        bulb_sec_base = dict.fromkeys(all_lights, (rv, gv, bv))  # base color each secondary fades from
        bulb_dim_since = {}                        # idx -> time.time() a slot last became secondary
        was_secondary = dict.fromkeys(all_lights, False)   # this slot's classification last frame
        SPLIT_SEC_VALUE = 0.40      # steady-state ceiling — same flat value _faded_complement used
        SPLIT_SEC_FLOOR = 0.15      # fresh-secondary floor, right as the front passes
        SPLIT_SEC_RAMP_BEATS = 4.0  # beats to climb from floor to ceiling

        # Entry: the centre-out bloom reveal gate (SCENE_ROLLOUT) reveals the stage while the
        # loop below paints it all primary, white sparkles running. The split line holds at the
        # far end (pos_f == w_total, every slot primary) until the gate's last reveal, then
        # starts back across the stage. Replaced a device-paced wipe of its own (2026-10-07).
        strip_devs = [d for d in dev_track if len(self._cell_slots(d)) > 1]
        gate = getattr(self, "_entry_gate", None)   # absent on a test's bare engine
        hold_until = gate["until"] if gate and not self._instant else 0.0

        pos_f = w_total    # continuous WEIGHTED position, starts at full-color (== old step=n)
        prev_cyc = pos_f % period
        prim_of = {}   # slot -> the primary colour the wipe front laid on it (see the colour pickup)
        prev_t = time.time()
        # Lever B state. desc_prim holds the slots the workers are currently decaying for us;
        # desc_beat_s is the step time their tau was derived from, since tau scales with it.
        desc_prim = set()
        desc_beat_s = None
        # What each SETTLED secondary slot was last painted. Once its revert ramp finishes,
        # bulb_sec[idx] is final and constant (the code below deletes bulb_dim_since to say so),
        # yet the old loop kept re-sending that same colour every frame for every dim slot --
        # and for most of a cycle most slots are dim. Nothing else writes them, so remembering
        # what was sent is enough to stop repainting it.
        sec_written = {}

        # Sparkles on the pale side (2026-09-15 user request: "Split could be more interesting on
        # the white side ... like sparkle"; chose opposite-colour sparkles). ~30% of the slots
        # currently showing the secondary twinkle in the FULL-saturation complement of the primary
        # (the faded complement's own hue, before the fade toward white), each re-rolling a small
        # Drift-scaled hue offset per light-up exactly like Sparkle. Eligibility changes every frame
        # as the wipe moves, so this is its own small pool rather than Sparkle's fixed-slot one:
        # a slot the front reaches simply stops sparkling.
        # STRIP SEGMENTS ONLY (2026-09-21 user report: "Split also sparkles the bulbs and I
        # dont want it to do this"). A sparkle on a bulb paints over the one thing the wipe is
        # supposed to leave behind there -- the slow comet decay on the primary side and the
        # SPLIT_SEC_FLOOR->SPLIT_SEC_VALUE revert ramp on the pale side -- so the bulb reads as
        # twinkling instead of fading. Both pools intersect their eligibility with this set, so
        # SPLIT_SPARK_FRAC is now a fraction of the STRIP SEGMENT slots, not of the whole stage.
        spark_slots = {s for d in strip_devs for s in self._cell_slots(d)}
        # Slower, and softer (2026-09-21: "the sparkles in split (both white side and color
        # side) need to be slowed down (and fading on and off, not as harsh too) to look like a
        # slightly different effect than just sparkle"). A sparkle now lives SPLIT_SPARK_ON_MULT
        # times as long as Sparkle's own on-span and rides a triangle envelope instead of
        # snapping on and off, blended over whatever the slot would otherwise be showing rather
        # than replacing it. The density comes DOWN by the same factor the life goes up: what
        # the eye reads is steady-state occupancy, which is density x life, so leaving the
        # density alone would simply have left the strip permanently half-lit.
        SPLIT_SPARK_FRAC = 0.18
        SPLIT_SPARK_ON_MULT = 3.0    # x Sparkle's SPARKLE_ON_BEATS for this speed
        SPLIT_SPARK_ATTACK = 0.25    # fraction of the span spent fading IN; the rest fades out
        SPLIT_SPARK_HUE_BASE, SPLIT_SPARK_HUE_MAX = 0.03, 0.30   # Sparkle's variance range
        # 2026-10-07: "Splits colored sparkles are too bright, we need to fade them down to the
        # base color a bit, and also 'spread' the colors across nearby segments". A coloured
        # sparkle now peaks only SPLIT_SPARK_PEAK of the way from the pale secondary to the full
        # complement, and BOTH sides' sparkles light the segment either side of them at
        # SPLIT_SPARK_SPREAD of their own strength (the white ones on request too).
        SPLIT_SPARK_PEAK = 0.5
        SPLIT_SPARK_SPREAD = 0.4
        spark_nbrs = self._strip_halo(spark_slots, SPLIT_SPARK_SPREAD)
        spark_lit = {}                 # slot -> (lit_at, off_at, hue_unit)
        spark_bag = [[], 0]            # [shuffled slots, next position]
        # ...and the mirror on the COLOURED side (2026-09-16: "Split still needs sparkles of white
        # on its colored side ... should be the same as the other side"). Same density, same
        # on-span and jitter, painted pure white. SPLIT_SPARK_FRAC is shared on purpose so the two
        # sides stay symmetric by construction rather than by two numbers that can drift apart.
        wspark_lit = {}                # slot -> (lit_at, off_at, unused)
        wspark_bag = [[], 0]

        def _spark_env(entry, now):
            """Triangle envelope over one sparkle's own span: 0 at both ends, 1 at the peak
            SPLIT_SPARK_ATTACK of the way in. 0 outside the span, so a just-expired entry can
            never leave a slot stranded part-lit."""
            t_on, t_off = entry[0], entry[1]
            span = t_off - t_on
            if span <= 0:
                return 0.0
            x = (now - t_on) / span
            if x <= 0.0 or x >= 1.0:
                return 0.0
            return x / SPLIT_SPARK_ATTACK if x < SPLIT_SPARK_ATTACK \
                else (1.0 - x) / (1.0 - SPLIT_SPARK_ATTACK)

        def _mix(base, spark, env):
            """`base` (what the wipe would paint) toward `spark` by `env`."""
            return tuple(int(base[i] + (spark[i] - base[i]) * env) for i in range(3))

        def _env_col(r, g, b, frac):
            """_set_slot_env's value authoring, returned instead of painted — the comet trail
            under a white sparkle has to be MIXED with it, which means having it in hand."""
            m = max(r, g, b)
            if m <= 0:
                return (r, g, b)
            f = 0.0 if frac < 0.0 else (1.0 if frac > 1.0 else frac)
            target_v = self.BRI_REF_MIN + (1.0 - self.BRI_REF_MIN) * f
            scale = (target_v * 255.0) / m
            return (int(r * scale), int(g * scale), int(b * scale))

        def _spark_pool(lit, bag, eligible, now, on_s):
            # Expire, drop anything the wipe front has carried to the other side, then top the
            # pool back up to SPLIT_SPARK_FRAC of the eligible slots from a shuffle bag, so every
            # slot gets its turn before any repeats.
            for li in [li for li, e in lit.items()
                       if e[1] <= now or li not in eligible]:
                del lit[li]
            target = round(len(eligible) * SPLIT_SPARK_FRAC)
            tries = 0
            while len(lit) < target and tries < len(all_lights):
                if bag[1] >= len(bag[0]):
                    bag[0] = list(all_lights)
                    random.shuffle(bag[0])
                    bag[1] = 0
                li = bag[0][bag[1]]
                bag[1] += 1
                tries += 1
                if li in eligible and li not in lit:
                    lit[li] = (now, now + random.uniform(0.7, 1.3) * on_s,
                               random.uniform(-1.0, 1.0))

        def _spark_glow(lit, eligible, now):
            """{slot: (strength, entry)} -- each lit sparkle at full envelope plus its strip
            neighbours' glow (_strip_halo, scaled to the strip's size), never across the wipe
            front (`eligible`). Where two glows meet, the stronger one paints the slot."""
            glow = {}
            for li, e in lit.items():
                env = _spark_env(e, now)
                for s, w in ((li, 1.0),) + spark_nbrs.get(li, ()):
                    if s in eligible and (s not in glow or glow[s][0] < env * w):
                        glow[s] = (env * w, e)
            return glow

        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('split', 1)
            # Size-aware: the wave still advances one slot/step, but the step ticks at a faster beat
            # fraction on big rigs (power-of-2 tier) so a full ping-pong stays ~the same duration at
            # 8 or 100 slots. Floor keeps it from outrunning the send cap. ≤15 slots → unchanged.
            # _speed_tier still takes the SLOT count, not the weighted total: it exists to stop
            # a big rig taking forever, and w_total already grows with the bulb count on its own.
            beat_s = max(0.03, self.tap.beat_seconds * self.SPEED_SPLIT[speed] / self._speed_tier(n))

            now = time.time()
            dt = now - prev_t
            prev_t = now
            if time.monotonic() < hold_until:
                dt = 0.0           # the entry reveal is still running: the line waits
            pos_f += dt / beat_s   # continuous "steps" per beat_s seconds — same wall-clock rate as before

            cyc = pos_f % period
            # At each full-cycle boundary (all dim): pick up the new color AND re-pick the
            # starting corner, so every cycle the U-turn can begin at a different corner.
            if cyc < prev_cyc:
                # The target, not _live_color_eased: this is sampled once for a whole cycle, so
                # a sample inside the 0.35s melt locked in a half-way colour for all of it.
                rv, gv, bv = self.live_color
                prim_of.clear()        # every slot is on its secondary at the wrap
                all_lights = self._split_corner_track(prev=all_lights)
                dev_track = _devs_of(all_lights)
                spark_slots = {s for d in dev_track
                               for s in self._cell_slots(d) if len(self._cell_slots(d)) > 1}
                spark_nbrs = self._strip_halo(spark_slots, SPLIT_SPARK_SPREAD)
                n = len(all_lights)
                w_step, w_cum, w_total = _weights(all_lights)
                period = 2 * w_total
                # Do NOT reset bulb_sec here: every slot is currently showing the OLD secondary
                # (a full rollout+rollback just completed), and it must keep showing it until the
                # NEW primary's own rollout physically sweeps that slot (line below, j < b_int) —
                # not the instant this new cycle starts. setdefault only seeds slots with no entry
                # yet; bulb_sec is keyed by physical light index, which _split_corner_track just
                # reorders, so existing entries stay valid across the re-pick.
                sec_written.clear()   # new primary colour → every cached secondary is stale
                for idx in all_lights:
                    bulb_sec.setdefault(idx, self._faded_complement((rv, gv, bv)))
                    bulb_sec_base.setdefault(idx, (rv, gv, bv))
                cyc = pos_f % period
            prev_cyc = cyc
            if self._color_dirty:
                # A colour press is picked up now, mid-cycle, not at the next wrap (a whole
                # ping-pong away). It rides the moving front: a slot the front already covered
                # keeps the colour it was given (prim_of) until the front comes back for it.
                self._color_dirty = False
                rv, gv, bv = self.live_color

            boundary = cyc if cyc <= w_total else period - cyc
            sec = self._faded_complement((rv, gv, bv))   # complement of the CURRENT primary
            # The front's position is weighted; which SLOT that is takes a lookup now rather
            # than a truncation. One bisect per frame, not per slot.
            b_int = min(max(bisect.bisect_right(w_cum, boundary) - 1, 0), n - 1)
            b_frac = (boundary - w_cum[b_int]) / w_step[b_int]
            if b_frac < 0.0:
                b_frac = 0.0
            elif b_frac > 1.0:
                b_frac = 1.0
            # Where the front is across the stage, for the moving heads to lean toward
            # (HeadMotion "follow"): this slot's x, slid toward the next one's as it crosses.
            try:
                fx0 = self._slot_xy[all_lights[b_int]][0]
                fx1 = self._slot_xy[all_lights[min(b_int + 1, n - 1)]][0]
                self._split_front_x = fx0 + (fx1 - fx0) * b_frac
            except IndexError:
                pass

            ramp_s = SPLIT_SEC_RAMP_BEATS * max(0.05, self.tap.beat_seconds)

            # Sparkle pool over the secondary side (strictly past the anti-aliased edge slot).
            # No sec_written invalidation needed here: the spark branch below clears a slot's
            # entry on every frame it sparkles, so an ended spark always repaints its pale colour.
            sec_set = {li for j, li in enumerate(all_lights)
                       if j > b_int and li in spark_slots}
            spark_on_s = (max(0.05, self.tap.beat_seconds)
                          * self.SPARKLE_ON_BEATS[speed] * SPLIT_SPARK_ON_MULT)
            _spark_pool(spark_lit, spark_bag, sec_set, now, spark_on_s)
            spark_glow = _spark_glow(spark_lit, sec_set, now)
            # White sparkles over the primary side (strictly before the edge slot, mirroring the
            # pale side's strictly-after). An ended white spark needs no bookkeeping either: the
            # next frame either restates the slot's recipe or repaints its trail.
            prim_set = {li for j, li in enumerate(all_lights)
                        if j < b_int and li in spark_slots}
            _spark_pool(wspark_lit, wspark_bag, prim_set, now, spark_on_s)
            wspark_glow = _spark_glow(wspark_lit, prim_set, now)
            if spark_lit:
                ph, ps, _ = colorsys.rgb_to_hsv(rv / 255.0, gv / 255.0, bv / 255.0)
                spark_hue = hue_add(ph, 0.5)
                spark_var = SPLIT_SPARK_HUE_BASE + self.drift_amount * (
                    SPLIT_SPARK_HUE_MAX - SPLIT_SPARK_HUE_BASE)

            # Lever B for Split. The comet trail behind the wipe front is ALREADY a sawtooth,
            # exactly the shape a recipe describes -- it just never looked like one because it
            # is written in terms of wipe position rather than time:
            #
            #     frac = 1 - (cyc - j) / (2*(n - j))          and cyc advances 1 per beat_s
            #
            # so with tau = 2*(n - j)*beat_s and t0 = now - (cyc - j)*beat_s, _saw_frac reduces
            # to the identical expression. No per-slot bookkeeping of "when did the front pass
            # this slot" is needed: t0 is recoverable from the CURRENT cyc, which is what makes
            # this tractable at all given the cycle re-pick reshuffles the track underneath.
            #
            # Split measured 5.2Hz / 186ms of frame body (scratchpad/survey.py, 2026-09-10),
            # comfortably body-bound. Everything behind the front is now stated once as the
            # front passes it; only the single edge slot is repainted per frame.
            desc = self._desc_active()
            if desc:
                self._desc_publish_bri()
                # tau is proportional to beat_s, so a material tempo move invalidates every live
                # recipe at once. Same relative tolerance as Checkers, and for the same reason:
                # an absolute one is far tighter than the tracker's own wobble.
                if desc_beat_s is None or abs(desc_beat_s - beat_s) > beat_s * self.DESC_TAU_TOL:
                    for _li in desc_prim:
                        self._desc_clear(_li)
                    desc_prim.clear()
                    desc_beat_s = beat_s
                    self._desc_restates += 1
                self._desc_live = True
            elif self._desc_live:
                self._desc_clear_all()      # hand every segment back before repainting it
                desc_prim.clear()
                desc_beat_s = None

            for j, light_idx in enumerate(all_lights):
                is_secondary_now = j > b_int
                if is_secondary_now and not was_secondary.get(light_idx, False):
                    bulb_dim_since[light_idx] = now   # just reverted — start the aging clock fresh
                    # The retreating front leaves the pale partner of the CURRENT colour, so a
                    # colour press shows on the way back as well as on the way out.
                    bulb_sec_base[light_idx] = (rv, gv, bv)
                was_secondary[light_idx] = is_secondary_now

                if j < b_int:
                    # This slot's primary: whatever colour the front carried when it got here.
                    pr_, pg_, pb_ = prim_of.setdefault(light_idx, (rv, gv, bv))
                    remaining = w_total - w_cum[j]    # weighted steps until the front returns
                    if remaining > 0:
                        # Freshness = time since the wipe front passed this slot (cyc==j) over how long
                        # it stays primary before the returning front reverts it (cyc==2n-j): a comet
                        # trail brightest just behind the front, decaying to the floor by revert.
                        if light_idx in wspark_glow:
                            # A white sparkle. This slot may be under a Lever B recipe, and a
                            # segment with a standing recipe is drawn by the strip worker and
                            # never read from the frame array -- so a sparkle painted without
                            # releasing it first would show on bulbs and NOT on strips. Once the
                            # sparkle ends, the branch below restates the recipe, and its t0 is
                            # recomputed from the current cyc, so nothing is lost in the gap.
                            if light_idx in desc_prim:
                                self._desc_clear(light_idx)
                                desc_prim.discard(light_idx)
                            env = wspark_glow[light_idx][0]
                            base = _env_col(pr_, pg_, pb_,
                                            1.0 - (cyc - w_cum[j]) / (2.0 * remaining))
                            self._set_slot(light_idx, *_mix(base, (255, 255, 255), env))
                        elif light_idx in desc_prim:
                            pass                      # the worker is drawing this one
                        elif desc and self._desc_write(light_idx, pr_, pg_, pb_,
                                                       now - (cyc - w_cum[j]) * beat_s,
                                                       2.0 * remaining * beat_s):
                            desc_prim.add(light_idx)  # stated once, as the front passes
                        else:
                            frac = 1.0 - (cyc - w_cum[j]) / (2.0 * remaining)
                            self._set_slot_env(light_idx, pr_, pg_, pb_, frac)
                    else:
                        self._set_slot(light_idx, pr_, pg_, pb_)
                    # overwritten by primary → adopt ITS complement
                    bulb_sec[light_idx] = self._faded_complement((pr_, pg_, pb_))
                    bulb_sec_base[light_idx] = (pr_, pg_, pb_)
                    sec_written.pop(light_idx, None)   # it will need repainting when it reverts
                    continue
                if light_idx in desc_prim:
                    # The returning front has reverted this slot, or the cycle wrapped. Release
                    # the recipe before painting the secondary over it, or the worker keeps
                    # decaying the old primary underneath.
                    self._desc_clear(light_idx)
                    desc_prim.discard(light_idx)
                if j == b_int:
                    # Anti-alias the wipe edge: blend primary/secondary by the fractional position
                    # instead of a hard per-segment snap — this is what makes the wipe glide.
                    # Going out, the front carries the CURRENT colour onto this slot; coming
                    # back, the slot keeps the colour it was given.
                    if cyc <= w_total:
                        prim_of[light_idx] = (rv, gv, bv)
                    er, eg, eb = prim_of.get(light_idx, (rv, gv, bv))
                    s_r, s_g, s_b = bulb_sec.get(light_idx, sec)
                    self._set_slot(light_idx,
                        int(s_r + (er - s_r) * b_frac),
                        int(s_g + (eg - s_g) * b_frac),
                        int(s_b + (eb - s_b) * b_frac))
                else:
                    since = bulb_dim_since.get(light_idx)
                    if since is not None:
                        age = now - since
                        if age < ramp_s:
                            value = SPLIT_SEC_FLOOR + (SPLIT_SEC_VALUE - SPLIT_SEC_FLOOR) * (age / ramp_s)
                            base = bulb_sec_base.get(light_idx, (rv, gv, bv))
                            bulb_sec[light_idx] = self._faded_complement(base, value=value)
                        else:
                            del bulb_dim_since[light_idx]   # ramp done — cached bulb_sec is final
                    glow = spark_glow.get(light_idx)
                    if glow is not None:
                        env, spark = glow
                        sr, sg, sb = colorsys.hsv_to_rgb(hue_add(spark_hue, spark[2] * spark_var),
                                                         ps, 1.0)
                        env *= SPLIT_SPARK_PEAK
                        self._set_slot(light_idx, *_mix(bulb_sec.get(light_idx, sec),
                                                        (int(sr * 255), int(sg * 255),
                                                         int(sb * 255)), env))
                        sec_written.pop(light_idx, None)
                        continue
                    col = bulb_sec.get(light_idx, sec)
                    # Mid-ramp the colour genuinely changes every frame, so it is always sent.
                    # Settled, it cannot change until this slot goes primary again (which clears
                    # the entry above) or the cycle re-picks the colour (which clears them all).
                    if light_idx in bulb_dim_since or sec_written.get(light_idx) != col:
                        self._set_slot(light_idx, *col)
                        sec_written[light_idx] = col

            self._tls.stop.wait(self._frame_wait_dt())

    # Dim (id "dim") holds ONE constant, dark level instead of breathing (2026-12-24: "keep it
    # constant and dim"). The level is the old breathing floor; it was bumped from 0.10 on
    # 2026-09-02 because bulbs read as "seemingly zero" below it. Our eyes are far less sensitive
    # to red and deep blue than to green, so at the same drive they look darker: DIM_GAIN lifts
    # such hues (only ever up, never below the level) so the stage reads evenly dim whatever colour
    # is picked. Tune DIM_LUM_REF (higher = more boost) and DIM_GAIN_MAX (cap) by eye.
    DIM_V        = 0.15
    DIM_LUM_REF  = 0.60   # relative luminance of a hue that needs no boost (pure green is 0.72)
    DIM_GAIN_EXP = 0.60   # partial correction: 1.0 would equalise exactly, 0 none
    DIM_GAIN_MAX = 2.5    # red ~1.9x, deep blue capped here; green, yellow, white 1.0x

    @classmethod
    def _dim_gain(cls, r, g, b):
        """Brightness multiplier that makes the constant Dim level look equally dim across hues.
        Uses the hue only (the colour value-maxed), so a darker swatch is not boosted twice."""
        m = max(r, g, b)
        if m <= 0:
            return 1.0
        lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / m   # Rec.709 relative luminance, 0..1
        if lum <= 0:
            return cls.DIM_GAIN_MAX
        return max(1.0, min(cls.DIM_GAIN_MAX, (cls.DIM_LUM_REF / lum) ** cls.DIM_GAIN_EXP))

    @classmethod
    def _dim_rgb(cls, r, g, b):
        """The one steady colour Dim shows for a live colour."""
        k = cls.DIM_V * cls._dim_gain(r, g, b)
        return (max(1, min(255, int(r * k))), max(1, min(255, int(g * k))),
                max(1, min(255, int(b * k))))

    def _dim_loop(self, r, g, b):
        # Constant dim: DIM_V (15% — deliberately dimmer than every other scene) with a hue boost
        # for red / deep blue, see _dim_gain. At the default window _bri_apply's bulb path is an
        # identity map (BRI_REF_MIN=0.05, thumbs at 0/1), so the authored v IS the displayed
        # percentage.
        n = self._n()
        # Mid-scene color change: every light fades together from whatever is ACTUALLY on screen
        # (self._prev_live — mid-drift, mid-fade) to the new colour via _live_color_eased; Pulse
        # breathes in sync and has no spatial story to tell, so there is no per-light stagger.
        # Anchoring on self._prev_staged (the old AUTHORED primary) instead visibly snapped back
        # to it for an instant — two earlier attempts did that.
        # Cinematic entry: melt the prior stage into Dim's steady frame over ~2 beats,
        # like Ocean/Rainbow, instead of snapping the new color on. Honors hold/preview (_instant snaps).
        # _crossfade_in is bulb-only and BLOCKS for the full ~2 beats — a strip would otherwise sit
        # completely frozen on its prior color for that whole window, then jump instantly the moment
        # the block returns. Run a short-lived companion thread that fades the strips' own prior color
        # toward the same target over the same window, concurrently with the blocking bulb fade.
        rv0, gv0, bv0 = self.live_color
        target = [self._dim_rgb(rv0, gv0, bv0)] * n
        # Flat wall-clock fade-in duration (not tempo-scaled beats like the rest of the scene's
        # steady-state timing). History: 2 beats -> 4s (dominant-color-hold tried & reverted) ->
        # settled back to 2s once the real strip-flattening bug was fixed (2026-08-26).
        PULSE_ENTRY_FADE_S = 2.0
        entry_dur = 0.0 if self._instant else PULSE_ENTRY_FADE_S
        entry_beats = entry_dur / max(0.05, self.tap.beat_seconds)
        if entry_dur > 0 and self._strip_indices:
            # PER-SEGMENT hold, not per-device: the previous version keyed strip_prev by DEVICE
            # and read only ONE representative "anchor" slot's color (_dev_anchor, picked for the
            # UI square) per whole strip, then FLOODED the entire physical strip with that single
            # color via _set_light — so a strip showing, say, Checkers' alternating red/white
            # pattern collapsed to one flat color (whichever the anchor segment happened to be)
            # on the very first frame, before any fade had even progressed. That flattening is
            # what looked like "everything snaps to white instantly, then fades to red" (user
            # report 2026-08-26). Now every segment keeps and fades its OWN true prior color via
            # _set_slot, exactly like the bulb crossfade above.
            strip_prev = {slot: self._strip_raw_buf.get(slot, (0, 0, 0, False))[:3]
                          for dev in self._strip_indices for slot in self._dev_slot_list(dev)}
            tr, tg, tb = target[0]
            fade_t0 = time.time()
            my_stop = self._tls.stop   # this spawns its own raw thread below, which never runs
                                  # through _start()'s _runner — thread-locals don't inherit
                                  # across threads, so self._tls.stop would be unset there; close
                                  # over this generation's Event explicitly instead.

            def _strip_entry_fade():
                while not my_stop.is_set() and time.time() - fade_t0 < entry_dur:
                    e = min(1.0, (time.time() - fade_t0) / entry_dur)
                    e = e * e * (3 - 2 * e)
                    for slot, (pr, pg, pb) in strip_prev.items():
                        self._set_slot(slot, int(pr + (tr - pr) * e), int(pg + (tg - pg) * e),
                                        int(pb + (tb - pb) * e))
                    time.sleep(0.03)

            threading.Thread(target=_strip_entry_fade, daemon=True).start()
        # _crossfade_in BLOCKS for the whole window, so this is also how long the pulse thread
        # takes to reach its steady loop — it bails on _stop / scene supersession, so an impatient
        # scene change still cuts straight through.
        self._crossfade_in(target, beats=entry_beats)
        if self._tls.stop.is_set():
            return
        while not self._tls.stop.is_set() and self._is_current():
            # A colour press melts in through _live_color_eased over COLOR_FADE_S — the same
            # wall-clock fade as the other FADE scenes. It used to run its own fade lasting
            # max(0.25, beat_s), but a press in Auto Dim once crept in over 16-40s when Dim still breathed.
            rv, gv, bv = self._live_color_eased()
            # Steady level: the entry fade above lands on exactly this colour, so it is continuous.
            dr, dg, db = self._dim_rgb(rv, gv, bv)
            for i in range(n):
                self._set_light(i, dr, dg, db)
            self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider); driver has its own hardcoded rate cap

    @staticmethod
    def _disperse(dots, L):
        """Bounce dots apart: on a length-L loop, if two neighbours close to within min_gap, reverse
        whichever is heading toward the other. Keeps Chase dots naturally spread instead of clumping,
        and re-spaces them at the lap seam (the old random reverse). No-op for a single dot.
        `dots` is a list of [position, direction] pairs, mutated in place."""
        D = len(dots)
        if D < 2 or L <= 0:
            return
        min_gap = max(1, L // (2 * D))
        order = sorted(range(D), key=lambda k: dots[k][0])
        for ai in range(D):
            a = dots[order[ai]]
            b = dots[order[(ai + 1) % D]]
            gap = (b[0] - a[0]) % L
            if gap < min_gap:
                if a[1] > 0:   # the trailing dot is closing in → send it back
                    a[1] = -1
                if b[1] < 0:   # the leading dot is backing into it → send it forward
                    b[1] = 1

    TAIL_LEN   = 5      # cells behind a dot's head that still glow (comet tail length)
    TAIL_DECAY = 0.55   # per-cell brightness falloff along the tail

    CHASE_STRIP_BLOB_LEN = 2.0   # full-bright core width (cells) — a short blob, not a one-sided tail
    CHASE_STRIP_EDGE_W   = 2.0   # soft falloff on BOTH sides (sparkle-style symmetric smoothstep edge)

    def _chase_loop(self, r, g, b):
        # BULBS: a bright DOT runs over a dim 30%-floor background with a decaying COMET TAIL behind
        # it. The dot color tracks live_color (picks up drift/color changes) and is value-maxed to
        # FULL brightness so it's always a crisp point regardless of how dim the chosen color is. The
        # head position is continuous (interpolated between beat steps via _beat_frac), so motion
        # glides instead of jumping cell-to-cell. Dot COUNT scales with the total light count (N//8 +
        # 1, no cap); dots stay spread via proximity repulsion (_disperse) as a floor, PLUS per-dot
        # random speed jitter and an occasional random direction flip, so multi-dot tracks don't settle
        # into a fixed bouncing pattern. ON ENTRY the dots START CHASING IMMEDIATELY while the non-dot
        # cells fade from their prior color down to the floor over ~2 beats.
        #
        # STRIPS run a DIFFERENT, dedicated model (see _chase_strip_blobs below): short soft-edged
        # "blobs" — like a shorter Sparkle band — that drift continuously and re-pick a random direction
        # (and speed) every ~0.4-1.6s, independent of the beat grid and independent of each other, so
        # multiple blobs on one strip don't bounce in a predictable mirrored pattern the way the bulb
        # dot model would. Strip segments still fade in from their own prior buffered color (not an
        # instant blackout), using the SAME fade_dur/entry curve as the bulbs below.
        disabled = {i for i, ip in enumerate(self.light_map) if ip is None} if self.light_map else set()

        def floor_rgb():
            """The 30%-ish background floor of the CURRENT live color at the CURRENT chase speed."""
            return self._chase_floor_rgb(self.scene_speeds.get('chase', 1), *self._live_color_eased())

        def dot_rgb():
            """The crisp full-brightness dot color (value-maxed live color)."""
            r, g, b = self._live_color_eased()
            m = max(r, g, b)
            if m <= 0:
                return r, g, b
            hs = 255.0 / m
            return int(r * hs), int(g * hs), int(b * hs)

        # Bulb tracks in SLOT space, STRIPS EXCLUDED — each strip runs as its OWN track below so it
        # chases from t=0 (concurrent with the stage), instead of only lighting when the shared snake
        # reaches it. 3–4 rows ride one boustrophedon snake; 1–2 rows use per-row/perimeter tracks.
        # A per-segment ("Strip" unchecked) strip is ALSO excluded here and gets its own single track
        # below (built in wire/segment order via _dev_slot_list, not split across the front/back
        # tracks by _cell_slots) — its 15 segments are one continuous physical LED run, and giving
        # its back-placed and front-placed segments to two INDEPENDENTLY-animated tracks put two
        # unrelated dot/tail chases driving adjacent physical LEDs, which read as a jumpy glitch
        # right where the wire crosses from back to front placement (confirmed on hardware; see
        # git history — the _cell_slots-per-track version tried first).
        def _expand_devs(devs):
            return [s for dev in devs
                    if dev not in self._comet_strip_indices and dev not in self._per_seg_dev_cells
                    for s in self._dev_slot_list(dev)]

        if self._multi_row():
            snake = []
            for ri, row in enumerate(self._rows()):
                cells = [i for i in row
                         if i not in self._comet_strip_indices and i not in self._per_seg_dev_cells]
                expanded = [s for dev in cells for s in self._dev_slot_list(dev)]
                snake += expanded if ri % 2 == 0 else expanded[::-1]
            tracks = [snake]
        elif self._two_rows():
            tracks = [_expand_devs(self._front()), _expand_devs(self._back())]
        else:
            tracks = [_expand_devs(self._front() + self._back()[::-1])]

        # Each per-segment strip rides its OWN track, in wire order, concurrent with the bulb
        # tracks above (same "chases from t=0" treatment continuous strips get via strip_blobs).
        for dev in self._per_seg_dev_cells:
            if dev in disabled:
                continue
            segs = self._dev_slot_list(dev)
            if segs:
                tracks.append(segs)

        tracks = [t for t in tracks if t]
        live_comet_strips = self._comet_strip_indices - disabled
        if not tracks and not live_comet_strips:
            return
        seen = set()
        for t in tracks:
            seen.update(t)
        n_all = len(seen)
        # Comet strips animate via strip_blobs below, not the seen/off-stage blanking loop just
        # below this — excluding them here would hard-cut them to black for one frame before their
        # own fade-in ever runs (see strip_blobs' entry-fade use of strip_prev).
        for dev in live_comet_strips:
            seen.update(self._dev_slot_list(dev))

        # Dot count scales with the TOTAL light count (N//8 + 1, no cap), distributed across the
        # tracks in proportion to their length (≥1 each). Each track (incl. every strip) gets its OWN
        # random rotation offset and each dot a RANDOM direction AND speed jitter, so no two tracks
        # (or dots) run in lockstep. [pos, dir, speed_mult] — speed_mult is re-rolled on every beat
        # step and a small per-beat chance flips direction outright, on top of _disperse's collision
        # floor, so multi-dot tracks don't settle into a fixed bouncing pattern.
        total = n_all // 8 + 1
        dots = []
        for track in tracks:
            Dt = min(len(track), max(1, round(total * len(track) / max(1, n_all))))
            off = random.randrange(len(track))
            dots.append([[((len(track) * k) // Dt + off) % len(track), random.choice([1, -1]),
                          random.uniform(1.0, 1.4)] for k in range(Dt)])
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]
        # strip_prev holds each segment's RAW (pre-window) prior target, not the windowed _strip_buf
        # value — blending raw-with-raw and letting _set_slot's single _bri_apply window the result
        # is what avoids double-windowing (and the visible rollout dip that caused).
        strip_prev = {s: self._strip_raw_buf.get(s, (0, 0, 0, False))[:3]
                      for dev in self._comet_strip_indices for s in self._dev_slot_list(dev)}
        # Per-slot hue jitter — Chase was otherwise the exact same single color (floor, tail, and
        # dot alike) everywhere, which read as flat compared to every other scene. Each slot keeps
        # a fixed random UNIT direction (picked once, so a given cell's tint doesn't change scene-
        # to-scene-frame), scaled live each frame by Color Drift like every other scene's variance
        # knob — small even at drift 0 so it's never perfectly flat. History: 0.06 -> 0.18 in
        # 2026-08 (tripled on request, to match the Sparkle of the day, which back then stacked a
        # wide per-comet hue offset on top of this same jitter). Sparkle has since been rewritten
        # without that comet offset, and 0.18 read as too much color spread on Chase specifically
        # — halved to 0.09 (both ends, so the whole drift curve scales down together) on 2026-09-07
        # request, "Chase needs half as much instantaneous color variance."
        CHASE_HUE_VARIANCE_BASE, CHASE_HUE_VARIANCE_MAX = 0.01, 0.09
        slot_hue_unit = {s: random.uniform(-1.0, 1.0) for s in range(len(self._slots))}
        for slot in range(len(self._slots)):
            if slot not in seen:
                self._set_slot(slot, 0, 0, 0, False)   # off-stage cells stay dark

        # Strip blobs: short, soft-edged (both sides), continuously-positioned, each independently
        # re-picking a random direction/speed on its own timer — see class docstring above.
        # Per-segment ("Strip" unchecked) devices are excluded — their segments already ride the
        # normal position-based dot chase above via _comet_strip_indices, like independent bulbs.
        strip_blobs = {}
        for dev in self._comet_strip_indices:
            if dev in disabled:
                continue
            slots_d = self._dev_slot_list(dev)
            if not slots_d:
                continue
            now_m = time.monotonic()
            # Blob width AND speed are in segments, tuned on a 42-segment strip; scale both by
            # this strip's size so a short strip of big segments shows the same blobs crossing it
            # at the same pace (2026-10-07, see STRIP_REF_SEGS). The count is the 42-segment
            # strip's (one per 6 segments) on every strip, for the same reason: it used to grow
            # with the segment count, which a scaled width would turn into a sparse short strip.
            scale = len(slots_d) / float(self.STRIP_REF_SEGS)
            nb = max(1, self.STRIP_REF_SEGS // 6)
            smult = self.SPEED_CHASE_STRIP[self.scene_speeds.get('chase', 1)] * scale
            blobs = [{"pos": random.uniform(0, len(slots_d)), "dir": random.choice((1, -1)),
                      "speed": random.uniform(2.5 * smult, 5.0 * smult),
                      "next_turn": now_m + random.uniform(0.4, 1.6)}
                     for _ in range(nb)]
            strip_blobs[dev] = {"slots": slots_d, "blobs": blobs, "scale": scale}

        # Per-segment strip cells ride the SAME dot/tail math as bulbs above (each cell is its own
        # track slot), but their color still lands on the strip via the razer flush loop's own
        # independent ~40Hz sample — same producer/consumer beat as Ocean had (see ocean/
        # _ocean_thread's _strip_v_ema comment): the tail's continuously-changing per-frame factor
        # beats against that independent sample rate and reads as a glitchy strobe pulse instead of
        # a smooth chase, especially over the strip's wider dynamic range. Same fix: a short EMA on
        # these slots' color before it's sent, settling to the true target in ~STRIP_BRI_TAU.
        strip_cell_slots = set(self._per_seg_cell_slot.values())
        _strip_c_ema = {}
        STRIP_BRI_TAU = 0.18

        def _set_track_slot(slot, r, g, b):
            if slot not in strip_cell_slots:
                paint[slot] = (r, g, b)
                return
            pr, pg, pb = _strip_c_ema.get(slot, (r, g, b))
            alpha = min(1.0, (dt / STRIP_BRI_TAU) * 3.0) if dt > 0 else 1.0
            nr = pr + (r - pr) * alpha
            ng = pg + (g - pg) * alpha
            nb = pb + (b - pb) * alpha
            _strip_c_ema[slot] = (nr, ng, nb)
            paint[slot] = (int(nr), int(ng), int(nb))

        # 2026-08-27: Chase's fade-in was removed outright (user request, "Chase had the same
        # problem that sparkle had. Just remove the rollout I guess"), pinning fade_dur at 0.0 so
        # every `if e < 1.0:` branch below was skipped and the dots/floor/blobs rendered live
        # from frame one.
        #
        # 2026-09-16: put back, deliberately reversing that, because the complaint underneath it
        # was never "I want no fade" — it was that the fade ran on the DOTS, so the scene itself
        # crawled in instead of appearing. Restated: "they may have appeared right away, but the
        # old scene faded behind it... I would like 2 second". The branches below already do
        # exactly that and always did: the dots are authored at full and the blend eases from the
        # PRIOR scene's colours, so what moves is the background behind them.
        #
        # The blend writes on=True (see the strip-blob branch, where `on` is only cleared once
        # the fade is over), which is what keeps it out of _bri_apply's on=False path — that path
        # substitutes the flat rest colour and discards the blend, and is why Sparkle needed the
        # same fade authored by hand rather than left to _set_slot. See _sparkle_loop's entry
        # note for the full account of both walls.
        fade_dur = 0.0 if self._instant else self.CHASE_SPARKLE_BLEND_S
        t0 = time.monotonic()
        last_beat = self._beat_index(self.tap.beat_seconds *
                                     self.SPEED_CHASE[self.scene_speeds.get('chase', 1)])
        FLIP_PROB = 0.08   # per-beat chance a dot flips direction on its own (not just on collision)
        # Soft edges (2026-10-18, "I want lights to fade instead of having harsh discontinuity"):
        # a cell lights up over the last cell of the head's approach instead of snapping on, and
        # never falls faster than FADE_S -- so a dot that turns round leaves its old tail to fade
        # rather than blinking it out. FADE_S is a GUESS.
        FADE_S = 0.15
        fac_prev = {}
        prev_t = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            now_m = time.monotonic()
            dt = now_m - prev_t
            prev_t = now_m
            e = 1.0 if fade_dur <= 0 else min(1.0, (now_m - t0) / fade_dur)
            e = e * e * (3 - 2 * e)                 # smoothstep ease for the background fade-in
            hue_variance = CHASE_HUE_VARIANCE_BASE + self.drift_amount * (CHASE_HUE_VARIANCE_MAX - CHASE_HUE_VARIANCE_BASE)
            hr, hg, hb = dot_rgb()
            fr, fg, fb = floor_rgb()
            beat_s = self.tap.beat_seconds * self.SPEED_CHASE[self.scene_speeds.get('chase', 1)]
            frac = self._beat_frac(beat_s)
            for ti, track in enumerate(tracks):
                L = len(track)
                # Continuous head position: glides from d[0] toward d[0]+d[1] over this beat, at the
                # dot's own jittered speed (clamped so a fast dot arrives early and holds, never
                # overshoots past the next beat step).
                heads = [((d[0] + d[1] * min(1.0, frac * d[2])) % L, d[1]) for d in dots[ti]]
                keep = math.exp(-dt / FADE_S)
                # Dot by dot, over only the cells it can light: a long strip has a dot every few
                # cells, and asking every cell about every dot was most of this scene's cost.
                glow, tail = [0.0] * L, min(self.TAIL_LEN, max(1, L - 1))   # (a short track's tail must not wrap)
                for head, dirn in heads:
                    near = (range(L) if 2 * tail + 4 >= L else
                            [c % L for c in range(int(head) - tail - 1, int(head) + tail + 3)])
                    for ci in near:
                        k = (dirn * (head - ci)) % L   # cells behind this dot's head along its travel
                        if k < tail:
                            glow[ci] = max(glow[ci], self.TAIL_DECAY ** k)
                        elif L > 1 and k > L - 1:      # the cell the head is about to reach
                            glow[ci] = max(glow[ci], self._smooth(k - (L - 1)))
                for ci, slot in enumerate(track):
                    dev = self._slots[slot][0] if slot < len(self._slots) else slot
                    factor = max(glow[ci], fac_prev.get(slot, 0.0) * keep)
                    fac_prev[slot] = factor
                    br = fr + (hr - fr) * factor
                    bg = fg + (hg - fg) * factor
                    bb = fb + (hb - fb) * factor
                    if e < 1.0:   # entry: ease from prior color to the floor/dot blend above, so the
                                  # dot itself glides in too instead of snapping straight to full —
                                  # same smoothstep entry rainbow uses, not just the background floor.
                        pr, pg, pb = prev[dev] if dev < len(prev) else (0, 0, 0)
                        br = pr + (br - pr) * e
                        bg = pg + (bg - pg) * e
                        bb = pb + (bb - pb) * e
                    br, bg, bb = self._hue_shift_rgb(int(br), int(bg), int(bb),
                                                      slot_hue_unit.get(slot, 0.0) * hue_variance)
                    _set_track_slot(slot, br, bg, bb)

            smult = self.SPEED_CHASE_STRIP[self.scene_speeds.get('chase', 1)]
            for dev, sb in strip_blobs.items():
                slots_d, blobs = sb["slots"], sb["blobs"]
                L = len(slots_d)
                for blob in blobs:
                    if now_m >= blob["next_turn"]:
                        blob["dir"] = random.choice((1, -1))
                        blob["speed"] = random.uniform(2.5 * smult * sb["scale"],
                                                       5.0 * smult * sb["scale"])
                        # Turn interval scaled by the live beat length (not a fixed wall-clock
                        # range) so the "organic" random re-picks stay tempo-relative instead of
                        # drifting away from the beat as BPM changes. Multiplier range chosen so a
                        # ~120bpm beat (0.5s) reproduces the old 0.4-1.6s wall-clock feel.
                        blob["next_turn"] = now_m + random.uniform(0.8, 3.2) * self.tap.beat_seconds
                    blob["pos"] = (blob["pos"] + blob["dir"] * blob["speed"] * dt) % max(L, 1)
                half = self.CHASE_STRIP_BLOB_LEN / 2.0 * sb["scale"]
                edge_w = self.CHASE_STRIP_EDGE_W * sb["scale"]
                # How lit each segment is. Blob by blob, over only the segments it reaches: asking
                # every segment about every blob was most of this scene's cost.
                lit, reach = [0.0] * L, half + edge_w
                for blob in blobs:
                    pos = blob["pos"]
                    near = (range(L) if 2.0 * reach + 2.0 >= L else
                            (c % L for c in range(int(pos - reach) - 1, int(pos + reach) + 2)))
                    for ci in near:
                        d = abs(ci - pos)
                        d = min(d, L - d)
                        if d <= half:
                            fr_ = 1.0
                        elif d <= reach:
                            e2 = 1.0 - (d - half) / edge_w
                            fr_ = e2 * e2 * (3 - 2 * e2)   # smoothstep: no corner at the edge
                        else:
                            continue
                        if fr_ > lit[ci]:
                            lit[ci] = fr_
                for ci, slot in enumerate(slots_d):
                    best = lit[ci]
                    if best <= 0.0 and e >= 1.0:
                        paint[slot] = None
                        continue
                    # Author 0..1 (gamma) against the shared full-bright color: blob core -> full,
                    # dim edge -> 5% floor via _bri_apply, and a TRUE gap (no blob) -> on=False so it
                    # goes all the way to black (bypasses the floor).
                    v = best * best
                    cr, cg, cb = hr * v, hg * v, hb * v
                    on = True
                    if e < 1.0:
                        pr, pg, pb = strip_prev.get(slot, (0, 0, 0))
                        cr = pr + (cr - pr) * e
                        cg = pg + (cg - pg) * e
                        cb = pb + (cb - pb) * e
                    elif v <= 0.001:
                        on = False   # true gap → black
                    cr, cg, cb = self._hue_shift_rgb(int(cr), int(cg), int(cb),
                                                      slot_hue_unit.get(slot, 0.0) * hue_variance)
                    paint[slot] = (cr, cg, cb) if on else None

            self._paint_field(paint)
            bi = self._beat_index(beat_s)
            if bi != last_beat:
                self._beat_edge(beat_s)
            for _ in range(min(4, max(0, bi - last_beat))):   # step on each beat boundary crossed
                for ti, track in enumerate(tracks):
                    for d in dots[ti]:
                        d[0] = (d[0] + d[1]) % len(track)
                        if random.random() < FLIP_PROB:
                            d[1] *= -1
                        # >= 1: every dot reaches its next cell by the beat (a fast one early,
                        # then holds). Below 1 a slow dot jumped the rest of the way on the beat.
                        d[2] = random.uniform(1.0, 1.4)
                    self._disperse(dots[ti], len(track))
            last_beat = bi
            self._tls.stop.wait(self._frame_wait_dt(beat_s))

    # Fireworks' bulbs rise to their peak over this instead of jumping (2026-10-18: "I want
    # lights to fade instead of having harsh discontinuity. Beat lights job is the one for harsh
    # discontinuity"). Short enough to still read as a burst; a GUESS.
    FW_ATTACK_S = 0.12

    def _fireworks_loop(self, r, g, b):
        # A blast IGNITES at the dead center of each row and a shockwave races outward to both
        # edges: the middle flashes to full FIRST, then after a short delay each ring out to the
        # rim flashes in turn — a clean center-out explosion. The whole expansion happens in the
        # first ARRIVAL_SPAN of the cycle (a snappy burst), then everything decays toward an ember
        # floor — the core lingers (long decay) while the edges flash and fade fast — until the
        # next blast re-ignites the middle. No previous-blast tail bleeds onto the edges (that used
        # to light the rim up at t=0 and read backwards, edges-first). Distances are normalized per
        # row, so the look is identical on a 2×4, 2×6, or a single row. Within one blast the hue
        # sweeps core→rim by a fixed amount (a fireball gradient even at zero drift); drift widens
        # it. Each blast's start hue rides live_color (chosen color + global drift).
        ARRIVAL_SPAN  = 0.30   # the shockwave reaches the rim by 30% of the cycle → middle-first, short delay to sides
        LINGER_CENTER = 2.0    # center decay length — core fades slowly (sustained bright core)
        LINGER_EDGE   = 0.6    # outer cells decay fast — a quick flash as the shockwave passes
        EXPLODE_FLOOR = 0.0    # 2026-09-10 (was 0.30, an always-on 30% ember): the user asked for
                               # real darkness between blasts. Authoring 0 does NOT produce true
                               # black — a bulb at m=0 lands on _bri_new_v_table's tbl[0], which IS
                               # the min thumb's floor (eff_min). So the resting level between
                               # blasts is now whatever Min is set to: ~5% at Min 0, lifting with
                               # the slider. Same floor every other dark segment gets, no second
                               # code path — see DARK_REST_SCENES/_dark_rest_rgb.
        EDGE_MAX      = 1.0    # every bulb peaks at full brightness (no center→edge taper; the center-out timing still reads as a blast)
        BACK_DELAY    = 0.0    # front & back blast together (no trailing offset)
        SWEEP_FIXED   = 0.07   # core→rim hue sweep at drift=0 — outer cells shift further off the core
        SWEEP_DRIFT   = 0.18   # extra core→rim sweep added at full drift
        BLAST_HUE_JITTER = 0.06   # each new blast wobbles off live_color's hue by up to this much

        def _next_blast_color():
            # A small per-blast hue wobble around the live/drifting color — reads as "fireworks in
            # your color" with blast-to-blast variety, not independent random colors.
            # The TARGET colour, not _live_color_eased: a blast holds its colour for its whole
            # life, so a blast launched inside the 0.35s melt after a colour press kept a
            # half-blended mix of the old and new colours until the next one (up to 16 beats).
            rv, gv, bv = self.live_color
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            h = hue_add(h, random.uniform(-BLAST_HUE_JITTER, BLAST_HUE_JITTER))
            nr, ng, nb = colorsys.hsv_to_rgb(h, s, v)
            return (int(nr * 255), int(ng * 255), int(nb * 255))

        self._fw_blast_color = self.live_color   # committed color for the in-flight blast; read by _fireworks_strips too

        disabled = {i for i, ip in enumerate(self.light_map) if ip is None} if self.light_map else set()
        slots = self._slots
        # Fade each strip's prior colors down instead of hard-cutting to black — _strip_reset() used
        # to snap every segment dark at entry, which read as a blackout before comets took over.
        strip_prev_fw = {s: self._strip_raw_buf.get(s, (0, 0, 0, False))[:3]
                         for dev in self._comet_strip_indices for s in self._dev_slot_list(dev)}
        self._fw_entry = {'t0': time.monotonic(), 'prev': strip_prev_fw}
        self._fw_comets = {}   # dev -> comet pool state for _fireworks_strips, fresh each scene entry
        # Whether the comets were described on the previous frame. The edge matters: when the
        # gate closes mid-blast (a hold, a crossfade) the live recipes must be SCRUBBED before
        # the render loop starts repainting those segments, or both processes drive them at
        # once. Reset here so a re-entry can never inherit the last visit's answer.
        self._fw_desc_live = False

        def _dev_of(idx):
            return slots[idx][0] if idx < len(slots) else idx

        if self._multi_row():
            # True 2D blast: one shockwave ignites at the grid's center cell and races outward in
            # both width AND depth (Euclidean radius), so the explosion rings expand across the
            # whole yard. Renders over the SLOT grid (_rows_slots) and measures distance from each
            # slot's real (x, y) (_cell_slot) — so a strip's segments are true cells the shockwave
            # travels through, not one fat flash. With no strip the slots are the floods (byte-for-
            # byte: _cell_slot == the old (col,row), _set_slot delegates to _set_light).
            rows = self._rows_slots()
            R = self.row_layout
            C = self._cols()
            cy = (R - 1) / 2.0
            cx = (C - 1) / 2.0
            # max_d spans ALL slots (floods + strip segments) so the shockwave can reach them.
            # Center stays in device space so a strip on one side can't shift the origin.
            max_d = max((math.hypot(y - cy, x - cx) for x, y in self._slot_xy),
                        default=math.hypot(cy, cx)) or 1.0
            committed = [[None] * len(row) for row in rows]
            stale     = [[True] * len(row) for row in rows]
            prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]

            def _fall2(x, length):
                # Smoothstep, not a straight line. Linear decay put a hard corner at every cell's
                # peak — the instant the shockwave arrives the cell goes from rising-to-1 to
                # falling-at-full-slope, which reads as a click rather than a burst. Smoothstep's
                # derivative is 0 at both ends, so the peak is rounded and the tail settles into
                # the floor instead of hitting it. Same curve _flash_decay uses (:14893).
                if x < 0:
                    return 0.0
                u = 1.0 - x / length
                return 0.0 if u <= 0.0 else u * u * (3.0 - 2.0 * u)

            phase = 0.0
            prev_t = time.time()
            while not self._tls.stop.is_set() and self._is_current():
                now = time.time()
                speed = self.scene_speeds.get('fireworks', 1)
                spread_s = self.tap.beat_seconds * self.SPEED_EXPLODE[speed]
                # Detect the wrap from the INTEGER part of the advance, not from
                # `phase < phase_prev`. The comparison is only a proxy for "we crossed 1.0" and it
                # is wrong whenever one frame is longer than a whole blast interval (easy at
                # Ultra, where spread_s is 2 beats, against a scene loop that has measured 3.7fps):
                # the phase lands PAST the old value and the blast is silently dropped — no
                # re-ignition, no comet, a visible hole in the cadence.
                raw = phase + (now - prev_t) / spread_s
                phase = raw % 1.0
                prev_t = now
                wrapped = raw >= 1.0
                self._fw_phase = phase                 # the Scorpions' burst rides this
                if wrapped:                            # new blast → re-commit from center out
                    self._fw_blast_color = _next_blast_color()
                    for ri in range(len(rows)):
                        for ci in range(len(stale[ri])):
                            if stale[ri][ci]:
                                committed[ri][ci] = self._fw_blast_color
                            stale[ri][ci] = True
                sweep = SWEEP_FIXED + self.drift_amount * SWEEP_DRIFT
                for ri, row in enumerate(rows):
                    for ci, idx in enumerate(row):
                        if _dev_of(idx) in disabled:
                            continue
                        if (idx < len(self._slots) and self._slots[idx][1] != 0
                                and _dev_of(idx) in self._comet_strip_indices):
                            continue   # real strip segment — driven as its own comet (_fireworks_strips)
                        x, y = self._cell_slot(idx)
                        d = math.hypot(y - cy, x - cx) / max_d
                        arrival = d * ARRIVAL_SPAN
                        if stale[ri][ci] and phase >= arrival:
                            committed[ri][ci] = self._fw_blast_color
                            stale[ri][ci] = False
                        cc_col = committed[ri][ci]
                        if cc_col is None:
                            pc = prev[_dev_of(idx)] if _dev_of(idx) < len(prev) else (0, 0, 0)
                            self._set_slot(idx, *pc, on=any(pc))
                            continue
                        base_h, s0, _ = colorsys.rgb_to_hsv(cc_col[0] / 255, cc_col[1] / 255, cc_col[2] / 255)
                        linger = LINGER_EDGE + (LINGER_CENTER - LINGER_EDGE) * (1.0 - d) ** 2
                        inten = _fall2(phase - arrival, linger) \
                            * self._smooth((phase - arrival) * spread_s / self.FW_ATTACK_S)
                        cap = 1.0 - (1.0 - EDGE_MAX) * d
                        inten = EXPLODE_FLOOR + (cap - EXPLODE_FLOOR) * inten
                        h = hue_add(base_h, sweep * d)
                        rr, gg, bb = colorsys.hsv_to_rgb(h, s0, inten)
                        self._set_slot(idx, int(rr * 255), int(gg * 255), int(bb * 255))
                self._fireworks_strips(phase, wrapped)
                self._tls.stop.wait(self._frame_wait_dt())
            return

        # Front/back as SLOT rows so a horizontal strip lengthens its row and the blast travels
        # through its segments; with no strip these are exactly the old _front()/_back() index lists.
        sr = self._rows_slots()
        if len(sr) >= 2:
            back, front = sr[0], sr[-1]
        else:
            front, back = (sr[0] if sr else []), []    # 1-row → single centered blast, no trailing row

        # Per-cell committed base color. A cell stays None (rendered off) until the blast
        # wavefront first reaches it → the first blast spreads onto a dark stage (build-up, no
        # instant ember floor). Each new blast (on phase wrap) re-stales every cell, so the wave
        # re-commits the current live_color from the center outward — drift, and any color change,
        # bloom out of the middle with the blast rather than the whole stage flipping at once; the
        # old color lingers in the ember floor until the front re-reaches each cell.
        committed = [[None] * len(front), [None] * len(back)]
        stale     = [[True] * len(front), [True] * len(back)]
        # Build-up: hold whatever color was already on each light until the first blast reaches it
        # (don't black the edges out before the wave arrives). Snapshot the displayed colors at entry.
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]

        def _fall(x, length):
            # Smoothstep — see _fall2 above for why the linear version clicked at each peak.
            if x < 0:
                return 0.0
            u = 1.0 - x / length
            return 0.0 if u <= 0.0 else u * u * (3.0 - 2.0 * u)

        phase = 0.0
        prev_t = time.time()
        while not self._tls.stop.is_set() and self._is_current():
            now = time.time()
            speed = self.scene_speeds.get('fireworks', 1)
            spread_s = self.tap.beat_seconds * self.SPEED_EXPLODE[speed]
            # Integer-part wrap detection — see the grid loop above for why `phase < phase_prev`
            # silently swallowed a blast on any frame longer than the interval.
            raw = phase + (now - prev_t) / spread_s
            phase = raw % 1.0
            prev_t = now
            wrapped = raw >= 1.0           # a new blast ignites at center → re-commit from center out
            if wrapped:
                self._fw_blast_color = _next_blast_color()
                for ri in (0, 1):
                    for ci in range(len(stale[ri])):
                        if stale[ri][ci]:                  # straggler (exact-edge cell) — paint it now
                            committed[ri][ci] = self._fw_blast_color
                        stale[ri][ci] = True               # new blast: re-commit everyone center→out

            sweep = SWEEP_FIXED + self.drift_amount * SWEEP_DRIFT

            for ri, (row, row_phase) in enumerate(((front, phase), (back, (phase - BACK_DELAY) % 1.0))):
                if not row:
                    continue
                # Slot-space center: midpoint of every real rendered x-position in this row (bulbs
                # AND strip segments alike), matching the space `d` below is measured in — a strip's
                # segments don't sit at one representative x (grid-extension marches outward from the
                # mapped cell; per-segment placement scatters them anywhere), so averaging just the
                # device anchors put the blast origin wherever the strip happened to be mapped instead
                # of the row's true visual center.
                row_xs = [self._cell_slot(s)[0] for s in row]
                center_x = (min(row_xs) + max(row_xs)) / 2.0
                max_d = max(abs(x - center_x) for x in row_xs) or 1.0
                for ci, idx in enumerate(row):
                    if _dev_of(idx) in disabled:
                        continue
                    if (idx < len(self._slots) and self._slots[idx][1] != 0
                            and _dev_of(idx) in self._comet_strip_indices):
                        continue   # real strip segment — driven as its own comet (_fireworks_strips)
                    d = abs(self._cell_slot(idx)[0] - center_x) / max_d
                    arrival = d * ARRIVAL_SPAN   # phase at which the shockwave reaches this cell
                    # Commit live_color the moment the shockwave reaches this cell (center→out), so a
                    # color change / drift blooms out of the middle rather than the row flipping at once.
                    if stale[ri][ci] and row_phase >= arrival:
                        committed[ri][ci] = self._fw_blast_color
                        stale[ri][ci] = False
                    cc = committed[ri][ci]
                    if cc is None:
                        # Shockwave hasn't reached it yet → hold the color it already had (build-up).
                        pc = prev[_dev_of(idx)] if _dev_of(idx) < len(prev) else (0, 0, 0)
                        self._set_slot(idx, *pc, on=any(pc))
                        continue
                    base_h, s0, _ = colorsys.rgb_to_hsv(cc[0] / 255, cc[1] / 255, cc[2] / 255)
                    # Each cell PEAKS at full just after the shockwave reaches it -- a FW_ATTACK_S
                    # smoothstep rise, not the old instant jump (_fall(0)=1.0) -- then decays — the center over a long linger (sustained core), the edges fast (a quick
                    # flash). Before the wave arrives it sits at the ember floor. No previous-blast tail,
                    # so the rim stays dark until the wave gets there → the explosion reads middle-out.
                    linger = LINGER_EDGE + (LINGER_CENTER - LINGER_EDGE) * (1.0 - d) ** 2
                    inten = _fall(row_phase - arrival, linger) \
                        * self._smooth((row_phase - arrival) * spread_s / self.FW_ATTACK_S)
                    cap = 1.0 - (1.0 - EDGE_MAX) * d        # peak tapers center→edge (1.0 … EDGE_MAX)
                    inten = EXPLODE_FLOOR + (cap - EXPLODE_FLOOR) * inten   # floor … cap (floor is the min thumb now)
                    h = hue_add(base_h, sweep * d)
                    rr, gg, bb = colorsys.hsv_to_rgb(h, s0, inten)
                    self._set_slot(idx, int(rr * 255), int(gg * 255), int(bb * 255))
            self._fireworks_strips(phase, wrapped)
            self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider); driver has its own hardcoded rate cap

    # Strip comets during Fireworks — an EXTENSION of the bulb shockwave, not an independent pool.
    # Each blast launches ONE comet from the strip's first segment, flying toward the last —
    # phase-locked to the bulbs' ignition. Every comet's head is the scene's live_color with the tail
    # hue sliding off it (span scales with drift), identical for all comets so overlaps never
    # colour-flicker. No flash on the segments: the moving comet is the ONLY light. It flies off
    # the end and the strip goes dark until the next blast — the sparse gaps the prototype locked in.
    # Comet travel speed is now DERIVED per-spawn from the strip length and the actual blast
    # interval (see the spawn site in _fireworks_strips) rather than a fixed random range — this
    # is what guarantees a real dark gap between comets instead of the next one launching before
    # the previous one has crossed the strip.
    # cells of gamma-decaying tail behind each head, by speed tier — longer at Slow (helps fill the
    # frame between the less-frequent blasts) and shorter at Ultra (keeps fast cadence crisp
    # instead of smearing into a blur). Ultra is exactly 1/4 of Slow (user request 2026-08-26: "4x
    # more of them" at Ultra than Slow).
    # Shortened 2026-09-10 from [12, 9, 6, 3] ("the strips can have shorter tails, they are pretty
    # long") — on the rig's then-15-segment strips the old Slow tail covered 80% of the strip, so
    # the comet read as a moving gradient rather than a streak. Ultra is still exactly Slow/4.
    #
    # Expressed as a FRACTION of the strip since 2026-09-16, not a cell count. The ropes turned
    # out to have 42 zones rather than 15, which silently cut every tail to a third of its
    # intended length — a fixed cell count is not a length, it only looks like one while every
    # strip on the rig happens to be the same size. A fraction renders the same streak on a
    # 42-zone rope, a 15-zone strip and whatever turns up next. The values are the 2026-09-10
    # cell counts re-measured against 42 and then tripled, per the 2026-09-16 request for a
    # "~3x longer tail": Slow now covers a bit over half the rope. Ultra is still Slow/4.
    STRIP_COMET_TAIL_FRAC = [0.57, 0.43, 0.29, 0.14]
    # Fraction of one blast interval a comet takes to cross its whole strip. Under 1.0 so the
    # strip is guaranteed dark for a moment before the next blast launches; near 1.0 so most of
    # the interval has a lit comet in it. 0.85 sits inside the old random range's middle.
    STRIP_COMET_CROSS_FRAC = 0.85
    # How many comets launch per blast. It was 1 until 2026-09-16, when the user asked for
    # comets "shot twice as often for all speeds, so that there are always 2 comets for the most
    # part (maybe 3 for an instant, or 1 for an instant)". A crossing takes
    # (1 + tail_frac) * STRIP_COMET_CROSS_FRAC of a blast interval, which at 2 launches per
    # blast is 1.9 (Ultra) to 2.7 (Slow) launch periods — exactly that. The strip no longer
    # waits for one comet to clear the far end before the next may start.
    FIREWORKS_COMETS_PER_BLAST = 2
    # FIREWORKS_STRIP_ENTRY_FADE_S (0.8s) lived here until 2026-09-16, when the strip's timed
    # entry fade was replaced by the comet's own positional wipe — see _fireworks_strips. The
    # name is worth a tombstone rather than a silent deletion: it was ORIGINALLY called
    # STRIP_ENTRY_FADE_S, shadowing the generic strip entry-fade window of that exact name
    # (:4941) and silently cutting it from 2.0s to 0.8s for every scene, which was the root cause
    # of Mirror's 3-phase entry glitch. Renamed 2026-08-26. Do not reintroduce either spelling.

    def _fireworks_strips(self, phase, wrapped):
        """Drive each mapped strip as a shockwave-triggered comet cascade (see class comment above).
        `phase` is the blast cycle position [0,1) from the bulb loop and `wrapped` is True on the frame
        a new blast ignites. Each strip launches one first-to-last comet per blast; the spawn flag
        clears on `wrapped` so the strip fires again on the next blast. Renders through
        _set_slot so brightness (_bri_apply), highlight and the UI mirror still apply. State lives in
        self._fw_comets (dev -> pool), reset fresh each scene entry by _fireworks_loop."""
        if not self.real:
            return
        strips = {}   # dev -> [(slot_idx, seg), …]
        for si, (dev, seg) in enumerate(self._slots):
            if seg == 0 or dev not in self._comet_strip_indices:
                continue   # per-segment devices are driven by the bulb loop above, not this comet
            ip = self.light_map[dev] if dev < len(self.light_map) else None
            if ip is None:
                continue
            strips.setdefault(dev, []).append((si, seg))
        if not strips:
            return
        # Comets fly OUTWARD from the strip's inner end (the side facing the middle of the stage),
        # so order each strip's cells by that distance. Slot order alone is left to right, which
        # would send a left-of-centre strip's comets in toward the middle.
        for cells_ in strips.values():
            cells_.sort(key=lambda c: self._slot_seg_pos.get(c[0], 0))
        speed_idx = self.scene_speeds.get('fireworks', 1)
        tail_frac = self.STRIP_COMET_TAIL_FRAC[speed_idx]
        spread_s = max(0.05, self.tap.beat_seconds * self.SPEED_EXPLODE[speed_idx])
        # How often a comet launches: a FRACTION of the blast interval rather than the whole of
        # it, so several are in flight at once. See the spawn site below.
        period = max(0.05, spread_s / self.FIREWORKS_COMETS_PER_BLAST)
        t = time.monotonic()
        # Is a previous scene still running underneath us? While it is, un-reached segments are
        # ITS to animate and this loop must not write them — see the v <= 0.001 branch below.
        outgoing_live = (self._outgoing_thread is not None
                         and self._outgoing_thread.is_alive()
                         and t < self._outgoing_deadline)
        still_wiping = False
        # ONE unified head colour for every comet this frame — the value-maxed blast color (same
        # per-blast hue wobble as the bulb shockwave, see _fireworks_loop), so the burst reads as a
        # single colour event and overlaps never colour-flicker.
        hr, hg, hb = getattr(self, '_fw_blast_color', self.live_color)
        m = max(hr, hg, hb) or 1
        cr0, cg0, cb0 = hr * 255.0 / m, hg * 255.0 / m, hb * 255.0 / m
        # Hue gradient across each comet's BODY: the head is always the stage primary and the hue
        # slides off it along the tail — the tail tip reaches half the wheel at FULL drift (e.g.
        # purple head, blue-then-toward-green tail), 0 at drift 0. The gradient is identical for
        # every comet, so overlaps still can't color-flicker; precompute one color per tail cell.
        h0, s0, _ = colorsys.rgb_to_hsv(cr0 / 255.0, cg0 / 255.0, cb0 / 255.0)
        span = self.drift_amount / 2.0
        # Memoised per tail length rather than computed once: the tail is a fraction of each
        # strip's own length now, so two strips of different sizes want different gradients.
        # In practice every strip on a rig is the same length and this runs exactly once.
        grad = {}

        def _tail_colors(tail_len):
            k_rgb = grad.get(tail_len)
            if k_rgb is not None:
                return k_rgb
            if span > 0.0:
                k_rgb = []
                for k in range(tail_len + 1):
                    hh = hue_add(h0, -span * k / tail_len)   # -hue: purple → blue
                    rv, gv, bv = colorsys.hsv_to_rgb(hh, s0, 1.0)
                    k_rgb.append((rv * 255.0, gv * 255.0, bv * 255.0))
            else:
                k_rgb = [(cr0, cg0, cb0)] * (tail_len + 1)
            grad[tail_len] = k_rgb
            return k_rgb

        falls = {}

        def _tail_falloff(tail_len):
            """The per-tail-cell brightness factor — the same `(1 - k/tail_len) ** 1.6` the
            render loop computes inline below, lifted out so it can be published to the workers
            as a table instead of being recomputed per segment per frame."""
            f = falls.get(tail_len)
            if f is None:
                f = [(1.0 - k / tail_len) ** 1.6 for k in range(tail_len + 1)]
                falls[tail_len] = f
            return f

        pools = self._fw_comets

        # Lever B for Fireworks' strips. A comet is a pure function of when it launched, how
        # fast it travels, and one tail table shared by every segment — so with recipes on it
        # is stated ONCE per blast and the workers draw every frame of its flight themselves.
        # Before that it was the most expensive thing on the stage: every segment of every rope
        # repainted 40 times a second for the whole blast interval, most of them dark.
        #
        # The tail table is global while tail_len is per-strip (it is a fraction of each strip's
        # own length), so strips whose tail length differs from the published one keep the old
        # per-frame path rather than being drawn against someone else's gradient. On a rig where
        # every rope is the same length — which is every rig so far — that is all of them.
        desc = self._desc_active()
        desc_tail = None
        if desc:
            self._desc_publish_bri()
            _d0 = next(iter(strips))
            _ip0 = self.light_map[_d0]
            _n0 = self._strip_n.get(_ip0, len(strips[_d0])) or 1
            desc_tail = max(1, int(round(_n0 * tail_frac)))
            self._desc_publish_comet(_tail_colors(desc_tail), _tail_falloff(desc_tail),
                                     desc_tail, period)
        elif self._fw_desc_live:
            self._desc_clear_all()          # hand every segment back before repainting it
            for p in pools.values():
                p.pop("desc_key", None)
        self._fw_desc_live = desc

        for dev, cells in strips.items():
            ip = self.light_map[dev]
            n = self._strip_n.get(ip, len(cells)) or 1
            # Tail length in cells for THIS strip. Floored at 1 so the gamma falloff below
            # (which divides by tail_len) can never divide by zero on a very short fixture.
            tail_len = max(1, int(round(n * tail_frac)))
            k_rgb = _tail_colors(tail_len)
            pool = pools.setdefault(dev, {"list": [], "anchor": None, "next_t": None,
                                          "anchor0": None})
            # Speed is derived from the strip length and the ACTUAL blast interval (not a
            # fixed random range) so the comet always fully clears the strip well before the
            # next blast launches — guarantees a real dark gap between comets. A fixed random
            # speed could still be mid-strip when the next one fired on a long strip or a fast
            # cadence, which read as "no space between comets" even once launches were on-beat
            # (user request 2026-08-26). cross_frac keeps some of the old speed variety while
            # guaranteeing the crossing uses well under the full interval.
            # CONSTANT, derived from the scene speed setting (user request 2026-09-10:
            # "the same speed every time, depending on the speed of the scene"). It used to be
            # random.uniform(0.45, 0.65) / random.uniform(0.5, 0.75), a ~2.2x spread between
            # consecutive comets — the crossing took anywhere from 0.60x to 1.30x the blast
            # interval, so one comet sauntered and the next tore across, and at the slow end it
            # had not even cleared the strip before the next blast launched (the exact overlap
            # the derived-speed change was meant to prevent). One fraction removes both:
            # spread_s already carries the speed tier via SPEED_EXPLODE, so the comet is fast at
            # Ultra and slow at Slow without any roll.
            speed = max(1.0, n / max(0.05, spread_s * self.STRIP_COMET_CROSS_FRAC))
            # Spawn: a TRAIN of comets, one every `period`, each launching from the FIRST
            # segment and flying toward the last. The blast re-anchors the train, so the
            # first comet of every blast still ignites with the bulbs; the rest of the
            # interval is filled at an even cadence rather than left dark.
            #
            # It used to be ONE comet per blast, gated on a `spawned` flag that cleared on
            # `wrapped`. Two things came out of that. The look: at every speed but Ultra a
            # crossing outlasts the blast interval, so the strip WAS waiting for the old
            # comet before starting the next. And the bug: the recipe could only describe a
            # single comet, so those overlaps fell back to the render loop while the stale
            # recipe kept drawing, which is why the comet seemed to appear part way down
            # the strip with its tail already formed, and worse the longer the tail (Slow
            # worst, Ultra clean). Both are gone: the train is evenly spaced by
            # construction and a period is all the worker needs to place every head.
            if wrapped or pool["anchor"] is None:
                pool["anchor"] = t
                pool["next_t"] = t
                # The FIRST anchor of this scene entry, stamped once and never re-stamped: it is
                # what the entry wipe below measures head arrival from. Left None on a
                # hold/preview entry (_instant), which reads downstream as "already wiped".
                if pool["anchor0"] is None and not self._instant:
                    pool["anchor0"] = t
            while pool["next_t"] <= t:
                pool["list"].append({
                    "pos": 0.0, "dir": 1,
                    "speed": speed,
                    # Launch instant, on the monotonic clock. The position below is derived
                    # from it rather than accumulated, which is what lets a worker evaluate
                    # this comet without being told where it is every frame — see
                    # _desc_write_comet / strip_worker.DESC_MODE_COMET.
                    "t0": pool["next_t"],
                })
                pool["next_t"] += period

            pad = tail_len + 1
            alive = []
            for c in pool["list"]:
                # Derived from the launch instant, not accumulated frame by frame. Two reasons,
                # and the second is the load-bearing one:
                #   - a recipe can only describe a comet whose position is a function of the
                #     clock, and this is that function;
                #   - the old `pos += speed * dt` clamped dt at 0.25s, so a stalled frame left
                #     the comet permanently BEHIND where the blast cadence says it should be,
                #     and the error accumulated for the life of the comet. Deriving it means a
                #     stall costs a dropped frame, not a lasting drift.
                c["pos"] = (t - c["t0"]) * c["speed"]
                if -pad <= c["pos"] <= (n - 1) + pad:
                    alive.append(c)
            pool["list"] = alive

            # Author 0..1 per segment: a smooth gamma tail falling to 0 behind each head, max-blended
            # (not additive) so overlaps stay unified — the winning comet's color rides along with
            # its value. Bright cells map into [5% floor, max] via _bri_apply; a segment with no
            # comet is a TRUE gap (on=False → black).
            seg_val = [0.0] * n
            seg_rgb = [(cr0, cg0, cb0)] * n
            for c in pool["list"]:
                for k in range(tail_len + 1):
                    p = c["pos"] - c["dir"] * k
                    factor = (1.0 - k / tail_len) ** 1.6   # smooth gamma falloff to 0
                    p0 = math.floor(p)
                    frac = p - p0
                    for s, w in ((int(p0), 1.0 - frac), (int(p0) + 1, frac)):
                        if 0 <= s < n:
                            val = factor * w
                            if val > seg_val[s]:
                                seg_val[s] = val
                                seg_rgb[s] = k_rgb[k]

            entry = self._fw_entry
            # The comet WIPES the old scene out as it passes, rather than the whole strip dimming
            # together on a timer (2026-09-16 user request: "Fireworks also seems to have a 'Split
            # like' rollout, which I dont want"; "Id instead like the commet to 'take out' the old
            # scene as it passes by"). Every segment dimming at once read as a transition
            # happening TO the strip; now the head's arrival IS the transition, so the wipe runs
            # at whatever speed the scene is set to instead of a fixed 0.8s.
            #
            # A segment at spatial index k is reached at anchor0 + k/speed — deliberately the same
            # expression _desc_write_comet uses for per-segment head arrival, so the wipe and the
            # comet can never disagree about where the head is.
            a0 = pool.get("anchor0")
            wiped_all = a0 is None or t >= a0 + max(0, n - 1) / speed
            if not wiped_all:
                still_wiping = True

            # Describe this strip's whole train in one go, then skip its per-frame paint
            # entirely. Two conditions, each a case the recipe genuinely cannot express: the
            # entry fade is a main-process blend over the strip's PREVIOUS colours, and a tail
            # length differing from the published one would be drawn against the wrong
            # gradient. Overlapping comets are no longer one of them — the train's period tells
            # the worker where EVERY head is, not just the newest one.
            if desc and wiped_all and tail_len == desc_tail:
                key = (pool["anchor"], speed, tail_len, period)
                if pool.get("desc_key") != key:
                    # t0 per SEGMENT is the instant the train's FIRST head reaches it:
                    # comets launch at spatial index 0 and travel at a constant rate, so that is
                    # the anchor + k/speed. Every later head arrives one period after the one
                    # before, which the worker derives for itself.
                    # Indexed by k (spatial), never by seg - 1 — see the note below for why
                    # that distinction is what makes Flip ⇄ work.
                    ok = all(self._desc_target(si) is not None for si, _seg in cells)
                    if ok:
                        for k, (si, _seg) in enumerate(cells):
                            # Back-dated by whole periods so the worker never sees a t0 in the
                            # future and blank the segment — see comet_desc_t0. Safe to do HERE
                            # specifically because this branch is gated on `wiped_all`: the entry
                            # wipe has finished and the train is genuinely running, so there is
                            # no earlier-than-the-train head for the back-date to invent.
                            if not self._desc_write_comet(
                                    si, comet_desc_t0(pool["anchor"], k, speed, period, t),
                                    speed):
                                ok = False
                                break
                    if not ok:
                        # A half-described strip is the worst of both: the segments that DID
                        # land keep being drawn by the workers while the paint below is thrown
                        # away. Hand them all back.
                        for si, _seg in cells:
                            self._desc_clear(si)
                    pool["desc_key"] = key if ok else None
                if pool.get("desc_key") == key:
                    continue                # the workers own this strip until the next blast
            elif pool.get("desc_key") is not None:
                # The recipe no longer describes what this strip is doing (recipes turned off
                # mid-scene, an entry fade started, the tail length moved). A recipe is NOT
                # overwritten by the next frame the way a colour is, so leaving it live means
                # the workers keep drawing the old train and every frame painted below goes
                # nowhere. Hand the segments back BEFORE repainting them.
                # [[a-recipe-outlives-a-stale-frame]]
                for si, _seg in cells:
                    self._desc_clear(si)
                pool["desc_key"] = None
            # `cells` is in SPATIAL order, inner end first (sorted by _slot_seg_pos where `strips`
            # is built). seg_val/seg_rgb are authored
            # in that same spatial space by the comet above — c["pos"] 0 is "the near end of the
            # strip on stage", not "physical segment 1". So index them by position k, NOT by
            # seg - 1. Indexing by seg - 1 is what made Flip ⇄ do nothing on Fireworks even after
            # the slot-ordering fix (2026-09-07): it threw the slot order away and re-derived the
            # comet's landing point from the physical segment number, so the streak always ran
            # along the wire 1→N no matter which way the operator had flipped the strip.
            for k, (si, seg) in enumerate(cells):
                v = seg_val[k] if k < n else 0.0
                if v <= 0.001:
                    if not (a0 is None or t >= a0 + k / speed):
                        # Not yet reached by the first head. Leave the segment ALONE if the
                        # outgoing scene is still alive under us (soft handoff): not writing it
                        # is what lets that scene keep animating it, so Sparkle goes on
                        # sparkling right up until the head arrives instead of freezing at the
                        # switch. _set_slot's crossfade arbitration gives the outgoing
                        # generation the slot while _outgoing_deadline stands, so a write here
                        # would either be dropped or fight it. See SELF_REVEAL_SCENES.
                        #
                        # The frozen snapshot stays as the fallback for the cases where there
                        # is no outgoing scene to defer to (a hard cut, a warm-up episode, an
                        # instant/preview entry): hold the previous colour EXACTLY, with no
                        # dimming of its own, since anything else is a second transition
                        # competing with the comet. Written lit, so _bri_apply cannot
                        # substitute the rest level for it.
                        if not outgoing_live:
                            pr, pg, pb = entry['prev'].get(si, (0, 0, 0)) if entry else (0, 0, 0)
                            self._set_slot(si, int(pr), int(pg), int(pb))
                    else:
                        self._set_slot(si, 0, 0, 0, on=False)   # true gap → black
                else:
                    cr, cg, cb = seg_rgb[k]
                    self._set_slot(si, int(cr * v), int(cg * v), int(cb * v))

        # The wipe is what the soft handoff was keeping the outgoing scene alive FOR, so retire
        # it the moment every strip has been crossed rather than sitting on the ceiling deadline
        # (up to 16s of two live scene threads at Slow, on a rig that is already CPU-tight).
        if outgoing_live and not still_wiping:
            self._end_outgoing_window()

    def _sparkle_loop(self, r, g, b):
        """Ground-up rewrite (2026-09, user request: the old scanning-band + comet-line design
        read as "too sparse," and asked for "randomly (evenly randomly to not forget some) light
        up segments... always about 1/4 or more lit"). Every live slot twinkles independently: on
        its own random-length on/off cycle, drawing its NEXT on-slot from a shuffle-bag (build a
        shuffled order, consume front-to-back, reshuffle only once the whole bag is exhausted) —
        the same evenly-random-with-no-repeats pattern Disco/Heartbeat already use (see
        _disco_loop/_heartbeat_loop) — so every segment gets a turn before any repeat, instead of
        favoring/forgetting some the way a fixed scan order could.

        BULBS and STRIPS run as two entirely separate pools (own shuffle-bag, own lit-count
        target, own timers) — same split Chase uses (see _chase_loop's tracks/strip_blobs
        separation) — so neither ever waits its turn behind the other. A combined single pool
        (the first version of this rewrite) visibly favored whichever group had more slots — a
        strip with dozens of segments dominates the shared bag, so a handful of bulbs went long
        stretches with nothing to do, reading as bulbs "pausing" (user report 2026-09).

        A dark slot is repainted every frame (never just left stale). A dark BULB rests at Chase's
        floor for the same speed (_chase_floor_rgb, on=True — 2026-09-15). A dark STRIP segment is
        true black with on=False, so it flows through _bri_apply's DARK_REST_SCENES substitution
        like every other scene's dark cells — see DARK_REST_MIN for why that also makes it flash
        with Beat Light.

        Lever B (2026-09-16). Sparkle is the scene recipes fit best and were refused longest.
        Every strip segment here is CONSTANT between twinkles — a lit one holds one colour for
        its whole on-span, a dark one holds the rest level indefinitely — so with recipes on,
        each segment is described once when it changes and the workers draw the frames in
        between. What had blocked it was not the animation but the dark cells: _desc_active
        refused every DARK_REST_SCENES scene because the published brightness table carries only
        the lit path, which excluded precisely the scene that is ~70% dark cells and therefore
        spent most of its render loop repainting black over black. strip_worker.DESC_MODE_REST
        removes that, and DESC_DARK_REST_SCENES is the allow-list that lets Sparkle through it.

        BULBS are never describable (the recipe carries the STRIP brightness curve) and keep
        being painted every frame exactly as before."""
        live = self._live_slot_list()
        if not live:
            return
        if self._slots:
            bulb_slots = [s for s in live if self._slots[s][0] not in self._strip_indices]
            strip_slots = [s for s in live if self._slots[s][0] in self._strip_indices]
        else:
            bulb_slots, strip_slots = live, []

        # Per-twinkle hue jitter. Two changes on 2026-09-07 ("Sparkle needs more instantaneous
        # color variance, it seems to have none"):
        #   1. Range widened 0.02-0.06 -> 0.03-0.14. The old ceiling was ±0.06 hue (~±21°), which
        #      on a saturated color is barely a tint.
        #   2. More importantly, the offset is now RE-ROLLED every time a slot lights up, instead
        #      of being drawn once per slot for the whole life of the scene. That fixed-per-slot
        #      version (copied from Chase, where cells are a continuous travelling surface and a
        #      stable tint is the point) is why this read as having NO variance despite the knob:
        #      each fixture always came back at the exact same tint, so the stage looked like a
        #      set of statically-tinted lamps blinking rather than a field of differently-colored
        #      sparks. Re-rolling on each light-up is what makes the variance read as
        #      "instantaneous" — the thing actually asked for.
        # MAX end raised again the same day on request: 0.14 -> 0.3, i.e. ±108° at the top of the
        # Color Drift slider, so max drift scatters genuinely different colors rather than tints
        # of one. (Tried 0.42 first — a full 3x — and settled here.) Only the MAX moves; the BASE
        # is what you get at drift 0, and that stays subtle.
        SPARKLE_HUE_VARIANCE_BASE, SPARKLE_HUE_VARIANCE_MAX = 0.03, 0.30
        slot_hue_unit = {s: random.uniform(-1.0, 1.0) for s in live}
        # Aim a bit above the requested "~1/4 or more" so ordinary random variance rarely dips
        # below 25%.
        TARGET_LIT_FRAC = 0.30
        # Strip twinkles spread onto the segment either side at SPARKLE_SPREAD of full brightness
        # (2026-10-07: spread "more like 3, in which the center one is the strongest"). Each
        # twinkle now covers ~3 segments, so the STRIP pool lights half as many centres to keep
        # about the same amount of light on the strip. Bulbs are single lights: no spread.
        STRIP_LIT_FRAC = 0.15
        SPARKLE_SPREAD = 0.35
        strip_nbrs = self._strip_halo(strip_slots, SPARKLE_SPREAD)
        # Twinkles fade in and out instead of snapping (2026-10-07: "Make sparkles lights fade in
        # and out instead of being binary"). Fractions of each twinkle's own on-span, eased with
        # a smoothstep; full brightness in between.
        SPARKLE_FADE_IN, SPARKLE_FADE_OUT = 0.3, 0.4

        def twinkle_env(pool, s, tm):
            t_on, t_off = pool["on_at"].get(s, tm), pool["off_at"].get(s, tm)
            span = t_off - t_on
            if span <= 0:
                return 1.0
            x = (tm - t_on) / span
            if x < SPARKLE_FADE_IN:
                e = max(0.0, x / SPARKLE_FADE_IN)
            elif x > 1.0 - SPARKLE_FADE_OUT:
                e = max(0.0, (1.0 - x) / SPARKLE_FADE_OUT)
            else:
                return 1.0
            return e * e * (3 - 2 * e)

        def make_pool(slots, target):
            """One independent twinkle pool: its own shuffle-bag, own lit set, own per-slot
            off-timers. See the docstring above for why bulbs and strips each get their own."""
            if not slots:
                return None
            pool = {"slots": slots, "target": max(1, target),
                    "order": list(slots), "pos": 0, "lit": set(), "off_at": {},
                    "on_at": {}}
            random.shuffle(pool["order"])
            return pool

        def draw_slot(pool):
            if pool["pos"] >= len(pool["order"]):
                random.shuffle(pool["order"])
                pool["pos"] = 0
            s = pool["order"][pool["pos"]]
            pool["pos"] += 1
            return s

        def seed_pool(pool, now0):
            # Start roughly at target, staggered, so the pool doesn't visibly "ramp up" from
            # empty over the first several seconds.
            tries = 0
            while len(pool["lit"]) < pool["target"] and tries < len(pool["order"]):
                s = draw_slot(pool)
                tries += 1
                pool["lit"].add(s)
                slot_hue_unit[s] = random.uniform(-1.0, 1.0)   # fresh tint per light-up
                pool["off_at"][s] = now0 + random.uniform(0.0, 1.0)
                pool["on_at"][s] = now0 - 1.0    # already lit: it only fades out

        def step_pool(pool, on_span, tm):
            off_at = pool["off_at"]
            lit = pool["lit"]
            for s in [s for s, t in off_at.items() if t <= tm]:
                lit.discard(s)
                del off_at[s]
                pool["on_at"].pop(s, None)
            # Backfill toward the target from this pool's OWN shuffle-bag. Pulling a fresh slot
            # (not necessarily the one that just went dark) is what keeps this evenly random
            # rather than a fixed per-slot duty cycle.
            tries = 0
            while len(lit) < pool["target"] and tries < len(pool["order"]):
                s = draw_slot(pool)
                tries += 1
                if s in lit:
                    continue
                lit.add(s)
                slot_hue_unit[s] = random.uniform(-1.0, 1.0)   # fresh tint per light-up
                off_at[s] = tm + random.uniform(0.7, 1.3) * on_span
                pool["on_at"][s] = tm

        # Each strip gets its OWN pool, sized so the same SHARE of every strip is lit as on a
        # 42-segment one (2026-10-07, see STRIP_REF_SEGS). The glow scales with the strip
        # (_strip_halo), so a short strip of big segments has little or none and needs more
        # centres to give the same light: a 12-segment strip lights 3, not the 2 its segment
        # count alone would give. light = centres x (1 + the glow's total weight).
        ref_light = STRIP_LIT_FRAC * (1.0 + 2.0 * SPARKLE_SPREAD)
        strip_by_dev = {}
        for s_ in strip_slots:
            strip_by_dev.setdefault(self._slots[s_][0], []).append(s_)

        def strip_target(sl_):
            mid = sl_[len(sl_) // 2]
            glow = 1.0 + sum(w for _nb, w in strip_nbrs.get(mid, ()))
            return round(len(sl_) * ref_light / glow)

        pools = [p for p in [make_pool(bulb_slots, round(len(bulb_slots) * TARGET_LIT_FRAC))]
                 + [make_pool(sl_, strip_target(sl_)) for sl_ in strip_by_dev.values()] if p]
        now0 = time.monotonic()
        for pool in pools:
            seed_pool(pool, now0)

        # Entry fade (2026-09-16). The twinkles appear from frame one, as asked — what fades is
        # the OUTGOING scene BEHIND them: every cell Sparkle would otherwise leave dark eases
        # from the previous scene's colour down to its rest level over CHASE_SPARKLE_BLEND_S.
        # User report: "they may have appeared right away, but the old scene faded behind it...
        # right now 0.2 second fade is too little, which is what I see. I would like 2 second".
        #
        # Authored HERE rather than in _set_slot, whose entry-blend block reads exactly like the
        # thing being asked for and cannot do it, for two independent reasons:
        #   1. it is gated on `my_gen == self._handoff_gen`, and _handoff_gen is only ever
        #      assigned in the soft-handoff branch, which requires the scene to be in
        #      SCENE_ENTRY — Sparkle deliberately is not (see :7901), so the block is dead code
        #      for this scene and every constant it names (CHASE_SPARKLE_BLEND_S included) is
        #      unreachable from here;
        #   2. even if it ran, a dark strip segment is written on=False, and _bri_apply's
        #      DARK_REST_SCENES branch returns the flat rest colour and DISCARDS the blend.
        # Ramping here and writing the result LIT clears both walls at once. This is the same
        # idiom Mirror, Pulse and Subdivide already use, and the reason those scenes fade
        # correctly today — see _mirror_loop's strip_prev/entry_e_for.
        #
        # Endpoints are authored (pre-window) values, never post-window ones: _strip_raw_buf
        # holds the PRE-window colour, so blending raw-with-raw and letting _set_slot run the
        # single _bri_apply is what avoids double-windowing (and the visible dip that caused).
        # For strips the ramp lands on authored black, which at the default Min thumb hits the
        # table's -1.0 sentinel and so resolves to exactly _dark_rest_rgb — the same cell the
        # steady state shows, with no step at the seam. Bulbs ramp to `floor` directly.
        ENTRY_FADE_S = 0.0 if self._instant else self.CHASE_SPARKLE_BLEND_S
        bulb_prev_dev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]
        bulb_prev = {}
        for s in bulb_slots:
            dev = self._slots[s][0] if self._slots and s < len(self._slots) else s
            bulb_prev[s] = bulb_prev_dev[dev] if dev < len(bulb_prev_dev) else (0, 0, 0)
        strip_prev = {s: self._strip_raw_buf.get(s, (0, 0, 0, False))[:3] for s in strip_slots}
        t_entry0 = time.monotonic()

        # Lever B bookkeeping: slot -> what the bus currently says about it, either the lit
        # colour tuple or the string "rest". A segment whose entry already matches is not
        # touched at all — no bus write, no brightness pass, nothing. The lit colour is keyed on
        # the COLOUR rather than on lit/dark, which is what makes a live colour change land
        # without any extra machinery: hi follows _live_color_eased, so an ease moves every lit
        # segment's colour and every lit segment restates on its own, for the length of the ease.
        desc_state = {}
        desc_live = False

        while not self._tls.stop.is_set() and self._is_current():
            hue_variance = SPARKLE_HUE_VARIANCE_BASE + self.drift_amount * (SPARKLE_HUE_VARIANCE_MAX - SPARKLE_HUE_VARIANCE_BASE)
            r, g, b = self._live_color_eased()
            m = max(r, g, b) or 1
            hs = 255.0 / m
            hi = (max(1, int(r * hs)), max(1, int(g * hs)), max(1, int(b * hs)))   # value-maxed, full bright

            speed = self.scene_speeds.get('sparkle', 1)
            beat_s = max(0.05, self.tap.beat_seconds)
            on_span = beat_s * self.SPARKLE_ON_BEATS[speed]
            tm = time.monotonic()

            # Dark BULBS rest at Chase's floor for the same speed (2026-09-15 user request:
            # "Sparkle's low level light on bulbs should be the same as chase, not totally zero").
            # Dark STRIP segments stay truly off, so a Min slider at zero still blacks them out.
            floor = self._chase_floor_rgb(speed, r, g, b)
            # A zero-length fade is DONE, not 0% in — guarding the division instead would render
            # one frame of pure previous-scene colour on a hold/preview entry.
            # [[a-zero-length-fade-is-done-not-zero-percent]]
            entry_e = 1.0 if ENTRY_FADE_S <= 0 else min(1.0, (tm - t_entry0) / ENTRY_FADE_S)
            entry_e = entry_e * entry_e * (3 - 2 * entry_e)      # smoothstep, as every other entry
            # No segment may be described while the fade runs: the ramp is a main-process blend
            # over colours the workers have never seen, and a recipe is not overwritten by the
            # next frame the way a colour is, so a described segment would sit out the whole
            # fade showing its finished state. [[a-recipe-outlives-a-stale-frame]]
            desc = self._desc_active() and entry_e >= 1.0
            if desc:
                self._desc_publish_bri()
                if not desc_live:
                    desc_live = True
                    desc_state.clear()      # first described frame: state everything once
            elif desc_live:
                self._desc_clear_all()      # hand every segment back before repainting it
                desc_state.clear()
                desc_live = False

            for pool in pools:
                step_pool(pool, on_span, tm)
                is_bulbs = pool["slots"] is bulb_slots
                env_of = {s: twinkle_env(pool, s, tm) for s in pool["lit"]}
                halo = {}                 # neighbour -> (strength, colour); strongest wins
                if not is_bulbs:
                    for s in pool["lit"]:
                        for nb, wn in strip_nbrs.get(s, ()):
                            w = wn * env_of[s]
                            if nb not in pool["lit"] and (nb not in halo or halo[nb][0] < w):
                                halo[nb] = (w, self._hue_shift_rgb(
                                    *hi, slot_hue_unit.get(s, 0.0) * hue_variance))
                for s in pool["slots"]:
                    if s in pool["lit"]:
                        col = self._hue_shift_rgb(*hi, slot_hue_unit.get(s, 0.0) * hue_variance)
                        env = env_of[s]
                        if env < 1.0:
                            # Fading in or out: drawn here, never described (a recipe is flat).
                            if is_bulbs:
                                self._set_slot(s, *(int(floor[i] + (col[i] - floor[i]) * env)
                                                    for i in range(3)))
                            else:
                                if s in desc_state:
                                    self._desc_clear(s)
                                    del desc_state[s]
                                # Scaled raw colour, like the entry fade below: at 0 it lands on
                                # the same rest level a dark segment shows, so there is no step.
                                self._set_slot(s, *(int(c * env) for c in col))
                            continue
                        if desc and not is_bulbs:
                            if desc_state.get(s) == col:
                                continue          # the worker is already drawing this
                            if self._desc_write(s, col[0], col[1], col[2], 0.0, 0.0):
                                desc_state[s] = col
                                continue
                        # tau=0 above means "hold at full freshness" (see _saw_frac), so the
                        # recipe is a flat colour. _set_slot_env with frac 1.0 is the SAME
                        # arithmetic the worker runs for that recipe (_env_rgb), which is why
                        # it is used here in place of a plain _set_slot: a lit segment must
                        # look identical whether or not recipes happen to be on this frame,
                        # and hue-shifting a value-maxed colour can land a channel on 254
                        # rather than 255, which the two paths would otherwise round apart.
                        # Bulbs are never described, so they are deliberately left on the plain
                        # _set_slot they have always used — there is no second path for them to
                        # agree with, and changing their arithmetic would change their look.
                        if is_bulbs:
                            self._set_slot(s, *col)
                        else:
                            self._set_slot_env(s, col[0], col[1], col[2], 1.0)
                    elif is_bulbs:
                        if entry_e < 1.0:
                            pr, pg, pb = bulb_prev.get(s, (0, 0, 0))
                            self._set_slot(s,
                                           int(pr + (floor[0] - pr) * entry_e),
                                           int(pg + (floor[1] - pg) * entry_e),
                                           int(pb + (floor[2] - pb) * entry_e))
                        else:
                            self._set_slot(s, *floor)
                    elif s in halo:
                        # A twinkle's neighbour, dimmer than it and fading with it. Not a flat
                        # recipe, so the main loop draws it: hand back any recipe it had first.
                        if s in desc_state:
                            self._desc_clear(s)
                            del desc_state[s]
                        w, col = halo[s]
                        self._set_slot(s, *(int(c * w) for c in col))
                    elif entry_e < 1.0:
                        # The outgoing colour ramped down and written LIT. on=False here is the
                        # whole bug: _bri_apply would throw the ramp away and substitute the
                        # flat rest level, which is precisely "no fade at all". See the entry
                        # note above.
                        pr, pg, pb = strip_prev.get(s, (0, 0, 0))
                        f = 1.0 - entry_e
                        self._set_slot(s, int(pr * f), int(pg * f), int(pb * f))
                    else:
                        if desc:
                            if desc_state.get(s) == "rest":
                                continue
                            if self._desc_write_rest(s):
                                desc_state[s] = "rest"
                                continue
                        self._set_slot(s, 0, 0, 0, on=False)

            self._tls.stop.wait(self._frame_wait_dt())

    @staticmethod
    def _flash_decay(elapsed, decay_s):
        """Eased 1.0→0.0 falloff, `elapsed` seconds into a decay_s-long flash release
        (smoothstep, so it eases out rather than falling linearly). Shared by Subdivide and
        Heartbeat, each of which owns its own small dict of active flashes as plain data —
        there's no global blend to fight with Beat Light, unlike _fire_pulse_flash."""
        if decay_s <= 0:
            return 0.0
        e = min(1.0, max(0.0, elapsed / decay_s))
        f = 1.0 - e
        return f * f * (3 - 2 * f)

    # Heartbeat's flash shape (2026-09-23, user: "brighter for longer", then "longer flash and
    # keep color for even longer than that"). Fractions of decay_s.
    HB_BRIGHT_HOLD = 0.50    # full brightness until here, then eases down to the floor by 1.0
    HB_COLOR_HOLD = 0.80     # the complement stays until here, then melts back to the base hue
    HB_PULSE_TRAVEL_S = 14.0  # a strip's centre-out pulse reaches its ends in this long, at Slow
    # ...and 2x/4x/8x faster at Medium/Fast/Ultra (user 2026-09-23; 0.35s everywhere was far too fast)
    # Heartbeat, Slow/Med/Fast/Ultra: beats per flash. Doubled from [4, 2, 1, 0.5] on 2026-09-10
    # (user request: "Slow down Heartbeat by 2x, all speed levels, slow-ultra"). decay_s is
    # derived from stride_s, so every fade lengthens to match automatically. A class constant
    # since 2026-10-18: the swivels' and DMX Background's turns step on it too (HeadMotion._turn).
    HEARTBEAT_STRIDE_BEATS = [8.0, 4.0, 2.0, 1.0]
    HB_PULSE_TRAVEL_BY_SPEED = [14.0, 7.0, 3.5, 1.75]   # all halved in speed again 2026-09-23

    @staticmethod
    def _hb_envelope(elapsed, decay_s):
        """(brightness, colour) mix for a Heartbeat flash `elapsed` s into its decay_s.

        Both are 1.0 at the flash and 0.0 (the floor, in the base hue) at decay_s. Brightness
        holds for HB_BRIGHT_HOLD of the decay and colour for HB_COLOR_HOLD, so a light stays
        bright well after the flash and still shows the complement after it has dimmed. The old
        single smoothstep from t=0 halved the brightness by mid-decay on both at once."""
        if decay_s <= 0:
            return 0.0, 0.0
        e = min(1.0, max(0.0, elapsed / decay_s))

        def fall(hold):
            if e <= hold:
                return 1.0
            f = 1.0 - (e - hold) / (1.0 - hold)
            return f * f * (3 - 2 * f)
        return fall(SceneEngine.HB_BRIGHT_HOLD), fall(SceneEngine.HB_COLOR_HOLD)
