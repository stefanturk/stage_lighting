class _EngineHbPulseMixin:
    @staticmethod
    def _hb_pulse(k, n, elapsed, travel=None):
        """0..1 height of a strip's Heartbeat pulse at segment k of n, `elapsed` s after the flash.

        Two Gaussian blobs start together on the middle segment and run out to both ends over
        HB_PULSE_TRAVEL_S (eased out: fast off the mark), carrying on past the ends so they
        leave rather than park there. Width scales with the strip, at least 3 segments."""
        if travel is None:
            travel = SceneEngine.HB_PULSE_TRAVEL_S
        if n <= 1:
            return 1.0 if elapsed < travel else 0.0
        sigma = max(3.0, n / 5.0)     # twice the first cut's max(1.5, n/10) (user 2026-09-23)
        c = (n - 1) / 2.0
        p = min(1.0, max(0.0, elapsed / travel))
        p = 1.0 - (1.0 - p) * (1.0 - p)
        reach = (c + 2.5 * sigma) * p
        d = min(abs(k - (c - reach)), abs(k - (c + reach)))
        return math.exp(-(d / sigma) ** 2)

    def _chase_floor_rgb(self, speed, r, g, b):
        """The dim background a mostly-dark scene rests its bulbs at: 30/20/10% of the colour at
        Slow/Med/Fast, and the bulb floor at Ultra. Chase's floor, shared with Sparkle's bulbs so
        the two scenes rest at the same level for the same speed."""
        bg = max(self.SPEED_CHASE_MIN[speed], self.BRI_REF_MIN)
        return int(r * bg), int(g * bg), int(b * bg)

    @staticmethod
    def _hue_shift_rgb(r, g, b, ofs):
        """Rotate an RGB triple's hue by a small `ofs` — shared tiny per-slot color-variance
        helper for Chase and Sparkle, the two scenes whose whole shape used to be one exact
        color throughout. A no-op on black/fully-desaturated input, where hue is meaningless.
        Also a no-op below a tiny |ofs| threshold (a hue nudge under ~0.36 degrees is invisible)
        — this is called per lit segment per frame in Sparkle's hot path, and `ofs` there is
        almost never exactly 0.0 (it's a sum of continuous random offsets), so the old
        exact-zero check rarely skipped the colorsys round-trip in practice."""
        if abs(ofs) < 0.001 or (r <= 0 and g <= 0 and b <= 0):
            return r, g, b
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if s <= 0.0:
            return r, g, b
        h = hue_add(h, ofs)
        rr, gg, bb = colorsys.hsv_to_rgb(h, s, v)
        return int(rr * 255), int(gg * 255), int(bb * 255)

    def _aurora_loop(self, r, g, b):
        """Each live slot lives its own color life on its own dwell/glide schedule (its
        'sticking around' time — 2-4.5s at Medium, 4x faster than the old version), plus a
        small continuous brightness wobble so it never looks static even mid-dwell. Unlike
        the old fully-independent-noise
        version, a slot's resting hue isn't picked at random — it's sampled from a single
        smooth hue field that varies with each slot's x-position on stage (a slow-moving low-
        frequency wave, shared by every slot), so neighboring slots always land close to each
        other while the whole stage's hue range still spreads as far as Color Drift allows —
        unlike Mirror's shared traveling ring, there's no beat/ripple shape here, just a slow
        ambient field."""
        live = self._live_slot_list()
        if not live:
            return
        AURORA_HUE_SPAN = 0.72     # ceiling on how far a resting hue can wander from live_color's hue
                                    # — 2x'd from 0.18: at max Color Drift this used to top out at
                                    # roughly a third of Mirror/Subdivide's spread (~0.45-0.5), so
                                    # Aurora's variance visibly flattened out well before max drift
                                    # actually looked "maxed" the way it does on those two scenes.
                                    # 2x'd again from 0.36 on 2026-10-01 (user: "Subdivide and aurora
                                    # need their color knobs cranked up"), so every knob position
                                    # now spreads twice as far round the wheel.
        AURORA_VAL_SPAN = 0.12
        GLIDE_S = (0.75, 1.5)      # time spent easing between two resting hues (4x the old pace)
        DWELL_S = (2.0, 4.5)       # time held at a resting hue before picking the next (4x the old pace)
        FIELD_CYCLES = 0.75        # how many hue-field wave cycles span the stage's x-extent.
                                    # Was 1.5: at max Color Drift (span 0.72) that put ~260 degrees
                                    # of hue change into every third of the stage, so neighbours
                                    # were far apart ("Aurora at max color drift has too many
                                    # dissimilar colors next to each other", 2026-10-18). At 0.75
                                    # the whole range is one slow sweep across the stage.
        FIELD_RATE = 0.03          # field phase advance per second at Medium speed (scales with time_k)
        FIELD_JITTER = 0.03        # per-slot jitter: 15% of the span, capped at this share of the
                                    # wheel (~11 degrees). Uncapped it grew to +-40 degrees at max
                                    # drift (2026-10-18); neighbours are still never identical.
        # Dark spots (2026-10-07, user: "Aurora at low color drift is basically a solid color. Need
        # to do dark spots like we do for subdivide with low color drift"). At Drift 0 the hue span
        # is 0.02 and the wobble +/-6%, so the shape has to come from darkness instead of colour,
        # the way Subdivide's dim runs carry it there. A second slow field over x that drifts
        # continuously. NOT picked per slot on the hue's dwell/glide schedule: that was tried, and
        # because every slot picks at its own random moment, neighbours sat at different stages of
        # their glides and a strip read as speckle (measured 228/255 between adjacent segments).
        # Evaluated live, two neighbours differ only by their distance apart, so a spot is a patch.
        # Its STRENGTH is read live from the knob too: full at Drift 0, gone by DARK_GONE_AT.
        DARK_CYCLES = 2.3          # dark-field wave cycles across the stage (not a multiple of the
                                    # hue field's 1.5, so the two never line up)
        DARK_RATE = 0.02           # its phase advance per second at Medium speed (a slow drift)
        DARK_START, DARK_FULL = -0.3, -0.8   # field level where a slot starts to darken / is darkest
        DARK_FLOOR = 0.12          # darkest a spot goes, as a fraction of the colour's value — the
                                    # same 12% Subdivide's dim runs rest at (SUBDIVIDE_DIM_FLOOR)
        DARK_GONE_AT = 0.5         # Color Drift at which the spots have faded out completely

        xs = [self._cell_slot(slot)[0] for slot in live]
        x_min, x_max = min(xs), max(xs)
        x_span = max(1e-6, x_max - x_min)
        x_norm = {slot: (self._cell_slot(slot)[0] - x_min) / x_span for slot in live}

        def field_span():
            return 0.02 + self.drift_amount * (AURORA_HUE_SPAN - 0.02)

        def pick_ofs(slot, t, time_k):
            span = field_span()
            field = math.sin(2 * math.pi * (x_norm[slot] * FIELD_CYCLES + t * FIELD_RATE * time_k))
            j = min(FIELD_JITTER, 0.15 * span)     # low drift unchanged: 15% of the span
            return field * 0.5 * span + random.uniform(-j, j)

        def dark_at(slot, phase):
            """0 = untouched, 1 = darkest."""
            f = math.sin(2 * math.pi * (x_norm[slot] * DARK_CYCLES + phase))
            e = max(0.0, min(1.0, (DARK_START - f) / (DARK_START - DARK_FULL)))
            return e * e * (3 - 2 * e)

        now0 = time.time()
        state = {}
        for slot in live:
            ofs = pick_ofs(slot, now0, 1.0)
            state[slot] = {"from": ofs, "to": ofs, "glide_start": now0, "glide_dur": 1.0,
                            "next_pick_at": now0 + random.uniform(*DWELL_S),
                            "val_phase": random.uniform(0, 2 * math.pi),
                            "val_rate": random.uniform(0.12, 0.22)}

        # Entry: the centre-out bloom reveal gate (SCENE_ROLLOUT), like Ocean. Was a
        # whole-stage ~2-beat fade from each slot's prior colour, all together.

        # Accumulated, not now * rate: a Speed change must not jump the patches (Mirror's idiom).
        dark_phase = random.random()
        prev_t = now0
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            speed = self.scene_speeds.get('aurora', 1)
            time_k = self.SPEED_AURORA[1] / max(1.0, self.SPEED_AURORA[speed])
            now = time.time()
            dark_phase = (dark_phase + min(0.25, now - prev_t) * DARK_RATE * time_k) % 1.0
            prev_t = now
            rv, gv, bv = self._live_color_eased()   # a colour press melts in over COLOR_FADE_S
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            dark_k = max(0.0, 1.0 - self.drift_amount / DARK_GONE_AT)
            for slot in live:
                st = state[slot]
                if now >= st["next_pick_at"]:
                    st["from"] = st["to"]   # prior glide has always finished by next_pick_at
                    st["to"] = pick_ofs(slot, now, time_k)
                    st["glide_start"] = now
                    st["glide_dur"] = random.uniform(*GLIDE_S) / time_k
                    st["next_pick_at"] = now + st["glide_dur"] + random.uniform(*DWELL_S) / time_k
                gl_e = min(1.0, (now - st["glide_start"]) / st["glide_dur"])
                gl_e = gl_e * gl_e * (3 - 2 * gl_e)
                hue_ofs = st["from"] + (st["to"] - st["from"]) * gl_e
                hh = hue_add(h, hue_ofs)
                wobble = math.sin(now * st["val_rate"] * time_k * 2 * math.pi + st["val_phase"])
                vv = max(0.05, min(1.0, v * (1.0 - AURORA_VAL_SPAN * 0.5 + AURORA_VAL_SPAN * 0.5 * wobble)))
                if dark_k > 0.0:
                    vv *= 1.0 - dark_k * (1.0 - DARK_FLOOR) * dark_at(slot, dark_phase)
                rr, gg, bb = colorsys.hsv_to_rgb(hh, s, vv)
                paint[slot] = (int(rr * 255), int(gg * 255), int(bb * 255))
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    def _mirror_loop(self, r, g, b):
        """Rings of brightness/color travel outward from the MIDDLE OF THE STAGE toward its
        edges — a ripple, not a fixed shape. A slot's value is a pure function of how far it
        physically sits from the stage centre (_radial_map), so the pattern is symmetric about
        that centre in every direction at every instant, and continuous everywhere: two
        physically adjacent strip segments always get near-identical values. Distinct from
        Aurora, whose whole point is independent per-slot noise with no shared shape at all.
        Travel speed scales with the live tap tempo (2026-08) — continuous phase, not
        beat-index-quantized, since the ripple is inherently a smooth traveling wave rather
        than a series of discrete steps.

        2026-09-21: was rank-within-row (_row_edge_weight over _rows_slots) plus a per-row phase
        offset (ri / n_rows). Both are rank, not position, and on the live rig _rows_slots gives
        89 pseudo-rows of 1-5 slots — so BOTH terms flipped partway down a strip, wherever a
        shorter neighbour ran out. Reported as "discontinuities on the last segment and such",
        the same fault Ocean had. Measured worst jump in `ring` between physically adjacent
        segments: 0.96 of the full 0..1 range (segments 12|13 of the 42, where the 12-segment
        strip ends), 0.79 on the rope and on the 12 at segments 1|2. Now 0.10, smooth by
        construction — see hil/test_mirror_continuity.py.

        The per-row phase offset is GONE rather than re-keyed to the device's grid row: a radial
        field staggers fixtures by geometry already (two strips a grid column apart sit at
        genuinely different radii and so ride different parts of the ripple), which is what the
        old offset was faking. Adding a second stagger on top would only break the symmetry the
        scene is named for."""
        live = self._live_slot_list()
        radial = self._radial_map()
        cells = [(slot, radial[slot]) for slot in live if slot < len(radial)]
        if not cells:
            return
        RING_VAL_SPAN  = 0.35    # +/- value swing — rings read as brightness pulses more than hue
        RING_SPAN_D    = 1.4     # how many rings fit across [0,1] distance at once (visual density)
        ANCHOR_HUE_RATE = 0.045  # hue units the BASE color rotates per full ripple cycle — successive
                                  # ripples carry a visibly different color, a full wheel every ~22 cycles
        # Segment-aware entry fade for strip segments, same fix Sparkle/Fireworks already applied
        # for themselves (2026-08-26): Mirror keeps strip segments in the combined reveal-gate
        # cascade (gate_strips=True — the ripple genuinely needs to visibly "arrive" at each
        # segment together with the bulbs), but painting every slot every frame straight into
        # _set_slot relied entirely on the GENERIC strip entry-fade window
        # (_strip_entry_until/STRIP_ENTRY_FADE_S), whose fixed duration can be shorter than this
        # scene's own reveal-gate cascade on a strip-heavy rig/slow tempo — once the generic
        # window closed, a still-not-yet-revealed segment would SNAP straight to live the instant
        # its own reveal time passed, instead of easing (the reported "second faster rollout").
        # Blending here, keyed to each segment's OWN gate_reveal time, removes that mismatch
        # regardless of rig size or tempo.
        strip_prev = {s: self._strip_raw_buf.get(s, (0, 0, 0, False))[:3]
                      for dev in self._strip_indices for s in self._dev_slot_list(dev)}
        ENTRY_FADE_S = max(1.0, 2.0 * self.tap.beat_seconds)
        t_entry0 = time.monotonic()
        entry_gate = self._entry_gate
        gate_reveal = entry_gate["reveal"] if entry_gate else None

        def entry_e_for(slot):
            if self._instant:
                return 1.0
            seg_t0 = gate_reveal.get(slot, t_entry0) if gate_reveal is not None else t_entry0
            # Floored at 0: a segment whose reveal is still AHEAD gives a negative fraction, and
            # blending with it extrapolates past the previous colour (live: -135, and >255 on the
            # next scene), which _set_slot stores in _strip_raw_buf and _bri_apply then indexes its
            # 256-entry table with — IndexError, scene thread dead, and every later scene that
            # blends from the poisoned buffer dies the same way (Fireworks, hundreds a minute).
            return max(0.0, min(1.0, (time.monotonic() - seg_t0) / ENTRY_FADE_S))

        phase = 0.0
        prev_t = time.time()
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            speed = self.scene_speeds.get('mirror', 1)
            cycle_s = self.tap.beat_seconds * self.SPEED_MIRROR[speed]
            now = time.time()
            dt = now - prev_t
            prev_t = now
            # Accumulate phase (not a raw elapsed/cycle_s ratio) so tempo changes mid-ripple don't
            # cause a phase jump — same continuous-phase idiom Fireworks/Ocean use. cos() below is
            # periodic in t with period 1, so wrapping to [0,1) is safe.
            phase = (phase + dt / cycle_s) % 1.0
            t = phase
            rv, gv, bv = self._live_color_eased()
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            h_anchor = hue_add(h, t * ANCHOR_HUE_RATE)
            # Ring tint spread scales with Color Drift: near-invisible at drift 0 (whole stage
            # reads as one color), up to a full 0.5 (exact complementary hue) at drift 1.0.
            ring_hue_span = 0.02 + self.drift_amount * 0.48
            washing = self._color_wash is not None
            for slot, d in cells:
                ring = 0.5 + 0.5 * math.cos(2 * math.pi * (t - d * RING_SPAN_D))
                if washing:             # a colour press sweeping across (see _wash_hsv)
                    wh, ws, wv = self._wash_hsv(slot, h, s, v)
                    wa = hue_add(wh, t * ANCHOR_HUE_RATE)
                else:
                    ws, wv, wa = s, v, h_anchor
                hh = hue_add(wa, ring_hue_span * (ring - 0.5))
                vv = max(0.05, min(1.0, wv * (1.0 - RING_VAL_SPAN * 0.5 + RING_VAL_SPAN * ring)))
                rr, gg, bb = colorsys.hsv_to_rgb(hh, ws, vv)
                R, G, B = int(rr * 255), int(gg * 255), int(bb * 255)
                prev = strip_prev.get(slot)
                if prev is not None:
                    e = entry_e_for(slot)
                    if e < 1.0:
                        pr, pg, pb = prev
                        R = int(pr + (R - pr) * e)
                        G = int(pg + (G - pg) * e)
                        B = int(pb + (B - pb) * e)
                paint[slot] = (R, G, B)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    def _subdivide_loop(self, r, g, b):
        """A combo of the old per-row beat-subdivision idea with `shift`'s diagonal sliding
        stripe (the engine-only scene with no button — see coordinated-scenes-rework): the
        whole grid rides `shift`'s proven diagonal bright/dim band, but instead of a strict
        1:1 checker alternation the diagonal is partitioned into runs of 1-4 cells, sizes mixed
        together all over rather than a single fixed run length, so the bands come out uneven —
        some read several cells wider than others — rather than a mechanically even stripe. Each
        run boundary also gets a small spatial blend toward the neighboring run's color, so the
        edge between a bright and dim run softens instead of stepping hard. Instead of snapping
        between phases each beat (harsh, like Checkers), every cell CROSSFADES continuously from
        its current phase to its next one across the full beat-step interval — so the "sliding"
        band reads as a smooth wave, not a flicker. Speed controls how fast
        that crossfade runs, since the crossfade's own duration IS the beat-step interval
        (same SPEED_SUBDIVIDE/_speed_tier scaling as before). Depth (front/back) position
        modulates the band's BRIGHTNESS and, rarely, its color: center rows' dim phase stays
        fairly bright (the steady baseline), the two outermost rows' dim phase goes much
        darker, and their bright phase occasionally (paced by Speed) pops to a sharply
        different accent hue instead of the base color."""
        live = set(self._live_slot_list())
        rows = self._rows_slots()
        C = max((len(row) for row in rows), default=0)
        if not rows or C == 0:
            return
        # Per-SLOT, built once at entry. Both used to be read off the slot's pseudo-row index,
        # which is not a stage position on a strip rig — see _depth_weight_map / _field_u_map.
        slot_weight = self._depth_weight_map()
        min_x, min_y, _mx, _my, _md, _sx = self._field_extents()
        # The diagonal a cell sits on, in real grid cells from the back-left of the whole field.
        # Was `ci + ri` — rank-within-row plus pseudo-row — which STALLED or jumped backwards
        # wherever a row changed length: measured on the live map as steps of 0 and -3 along
        # strips that are physically one cell apart end to end, replaying part of the pattern.
        slot_diag = [(x - min_x) + (y - min_y) for (x, y) in self._slot_xy]
        # The pattern is read at diag / scale (2026-10-07, see STRIP_REF_SEGS): runs, blends and
        # glide speed are tuned in segments of a 42-segment strip, so a strip of fewer, bigger
        # segments shows the same runs over the same share of the light. Bulbs: scale 1.
        slot_sc = [self._slot_scale(s_) or 1.0 for s_ in range(len(slot_diag))]

        CENTER_DIM_FRAC, EDGE_DIM_FRAC = 0.55, 0.12    # dim-phase brightness by depth weight
        EDGE_HUE_OFS_MAX = 0.45                        # outside rows' occasional accent hue
        # Outside accent cadence (steps), by speed. 2026-09-23: doubled, was {0:6,1:4,2:3,3:2}
        # (user: the different-colour pulse "happens twice as often as I would like ... maybe
        # even by a factor of 4"). Counted in stripe steps, and SPEED_SUBDIVIDE doubled the step
        # the same day, so in seconds the pulse is 4x rarer — and each one lasts twice as long.
        EDGE_EVERY_NTH = {0: 12, 1: 8, 2: 6, 3: 4}
        DIM_HUE_OFS_MAX = 0.5                          # dim phase's own slow drift ceiling — halfway
                                                         # around the wheel (opposite hue) at max drift
        DIM_HUE_RATE = 0.15                             # rad/s of the dim phase's drift oscillation

        # The bright/dim runs along the diagonal: an endless, never-repeating sequence of mixed
        # sizes (SubdivideRuns / SUBDIVIDE_RUN_WEIGHTS), alternating bright and dim, slid along by
        # the beat-step cadence. History of the sizes: 1-4 over a 24-cell tile, then 2-7 over 32,
        # 3-10 on 2026-08-27, 3-5 over 48 on 2026-09-20 ("double the AMOUNT of splotches"), and
        # 3-8 weighted small, with no tile at all, on 2026-10-07 ("a bit more randomness").
        #
        # Cells each side of a run boundary that blend toward the neighbour: 50% at the boundary
        # cell, falling evenly to 0 past SUBDIVIDE_EDGE_W cells. 1 -> 2 on 2026-10-07 ("Make
        # Subdivides 'blend' be larger than 1 segment"), so a 3- or 4-cell run is now blended
        # all the way through and only runs of 5+ keep a pure middle.
        SUBDIVIDE_EDGE_W = 2
        live_d = [slot_diag[sl] / slot_sc[sl] for sl in live if sl < len(slot_diag)]
        runs = SubdivideRuns(int(math.floor(min(live_d, default=0.0))) - 1)
        d_lo_seen = None    # smallest index read last frame — runs below it can be forgotten

        # Dim stripes never drop below this fraction of the colour's value (2026-09-15 user
        # request: dim stripes keep some colour). Reverses the 2026-08 "fade all the way off at
        # drift min" behaviour, which read as the scene stalling on a mostly-black stage. An
        # absolute floor rather than a floor on the Drift multiplier: the outer rows' dim phase is
        # already only EDGE_DIM_FRAC (12%) at Drift 1, so a multiplier floor landed them under the
        # bulb brightness floor and changed nothing visible. 0.12 = that outer-row Drift-1 level,
        # so every Drift-1 look is unchanged.
        SUBDIVIDE_DIM_FLOOR = EDGE_DIM_FRAC

        # Segment-aware entry fade for strip segments — same fix as Mirror above (gate_strips=True
        # keeps Subdivide's strip segments in the combined reveal cascade, but the generic strip
        # entry-fade window's fixed duration can be shorter than the actual cascade on a
        # strip-heavy rig, producing the same "second faster rollout" snap Mirror had).
        strip_prev = {sl: self._strip_raw_buf.get(sl, (0, 0, 0, False))[:3]
                      for dev in self._strip_indices for sl in self._dev_slot_list(dev)}
        ENTRY_FADE_S = max(1.0, 2.0 * self.tap.beat_seconds)
        t_entry0 = time.monotonic()
        entry_gate = self._entry_gate
        gate_reveal = entry_gate["reveal"] if entry_gate else None

        def entry_e_for(sl):
            if self._instant:
                return 1.0
            seg_t0 = gate_reveal.get(sl, t_entry0) if gate_reveal is not None else t_entry0
            # Floored at 0: a segment whose reveal is still AHEAD gives a negative fraction, and
            # blending with it extrapolates past the previous colour (live: -135, and >255 on the
            # next scene), which _set_slot stores in _strip_raw_buf and _bri_apply then indexes its
            # 256-entry table with — IndexError, scene thread dead, and every later scene that
            # blends from the poisoned buffer dies the same way (Fireworks, hundreds a minute).
            return max(0.0, min(1.0, (time.monotonic() - seg_t0) / ENTRY_FADE_S))

        # Continuous stripe position in diagonal cells (Mirror's accumulate-dt idiom). The old
        # version smoothstepped between beat-grid steps, which is flat at both ends of every step,
        # so the stripes visibly parked for a moment each step (user report 2026-09-15: "doesn't
        # seem to be always moving"). Accumulating also means a tempo or speed change never
        # jumps the pattern.
        pos = 0.0
        prev_t = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            speed = self.scene_speeds.get('subdivide', 1)
            beat_mult = self.SPEED_SUBDIVIDE[speed]
            edge_every_nth = EDGE_EVERY_NTH.get(speed, 3)
            beat_s = max(0.05, self.tap.beat_seconds)
            period = max(0.03, beat_s * beat_mult / self._speed_tier(C))

            rv, gv, bv = self._live_color_eased()
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            base_h, base_s, base_v = h, s, v
            washing = self._color_wash is not None
            # The colour side of the knob runs at double strength (2026-10-01, user: "Subdivide
            # and aurora need their color knobs cranked up"): the halfway knob now gives what the
            # top of the knob used to. Brightness below still reads the plain knob.
            hue_drift = min(1.0, 2.0 * self.drift_amount)
            edge_hue_ofs = 0.05 + hue_drift * (EDGE_HUE_OFS_MAX - 0.05)
            # The dim phase drifts its own hue slowly back and forth, scaled by Color Drift —
            # 0 at drift 0 (dim segments stay in the base hue), up to a full 0.5 swing (the
            # exact opposite hue) at full strength. The swing bottoms out at half its reach
            # rather than at the base hue, so the dim runs never spend a stretch looking plain.
            dim_hue_ofs = (hue_drift * DIM_HUE_OFS_MAX
                           * (0.75 + 0.25 * math.sin(time.time() * DIM_HUE_RATE)))

            now_t = time.monotonic()
            pos += min(0.25, now_t - prev_t) / period   # cap: a stalled frame must not leap
            prev_t = now_t
            step_i = int(pos)   # the glide's fraction is per slot below (its pattern is scaled)

            memo = {}       # this frame's answers: hundreds of slots ask for the same few dozen

            def cell_rgb(bright, w, si):
                if washing:                 # h, s, v differ slot by slot
                    return cell_rgb_now(bright, w, si)
                hit = memo.get((bright, w, si))
                if hit is None:
                    hit = memo[(bright, w, si)] = cell_rgb_now(bright, w, si)
                return hit

            def cell_rgb_now(bright, w, si):
                if bright:
                    accent = w > 0.5 and si % edge_every_nth == 0
                    hh = hue_add(h, edge_hue_ofs) if accent else h % 1.0
                    vv = v
                else:
                    dim_frac = CENTER_DIM_FRAC + (EDGE_DIM_FRAC - CENTER_DIM_FRAC) * w
                    hh = hue_add(h, dim_hue_ofs)
                    # The dim phase used to divide by brightness alone, at a fixed level regardless
                    # of Color Drift. Now brightness division rides Drift too, same as the hue
                    # division above: at Drift=1 this is unchanged (dim_frac as tuned); at Drift=0
                    # the dim runs fade all the way to black (no color divide AND no brightness
                    # divide left = no divide at all); at Drift=0.5 they're half as dim as the
                    # Drift=1 case. User request: "if color drift is at min... dim the subdivided
                    # ones all the way off briefly... halfway, 50% off instead of all the way off."
                    # 2026-09-15: floored at SUBDIVIDE_DIM_FLOOR so Drift 0 no longer means black.
                    vv = v * max(dim_frac * self.drift_amount, SUBDIVIDE_DIM_FLOOR)
                return colorsys.hsv_to_rgb(hh, s, vv)

            def group_blend(d, w, si):
                if washing:
                    return group_blend_now(d, w, si)
                hit = memo.get((d, w, si, 0))
                if hit is None:
                    hit = memo[(d, w, si, 0)] = group_blend_now(d, w, si)
                return hit

            def group_blend_now(d, w, si):
                nonlocal d_lo
                if d < d_lo:
                    d_lo = d
                bright, dist = runs.run_at(d)
                col = cell_rgb(bright, w, si)
                if dist <= SUBDIVIDE_EDGE_W:
                    nb_col = cell_rgb(not bright, w, si)
                    edge = 0.5 * (1.0 - (dist - 1) / float(SUBDIVIDE_EDGE_W))
                    col = (col[0] + (nb_col[0] - col[0]) * edge,
                           col[1] + (nb_col[1] - col[1]) * edge,
                           col[2] + (nb_col[2] - col[2]) * edge)
                return col

            if d_lo_seen is not None:
                runs.trim(d_lo_seen - 1)
            d_lo = 1 << 30
            for ci in range(C):
                for ri, row in enumerate(rows):
                    if ci >= len(row):
                        continue
                    slot = row[ci]
                    if slot not in live:
                        continue
                    # (slots can outnumber the weights for a moment while strips attach at startup)
                    w = slot_weight[slot] if slot < len(slot_weight) else 0.5
                    if washing:
                        # cell_rgb reads h, s, v from this scope when it is called, so setting
                        # them per slot is what gives each slot its place in a colour wash.
                        h, s, v = self._wash_hsv(slot, base_h, base_s, base_v)
                    # Mixed 3-8 cell runs along the diagonal (see SubdivideRuns above), each
                    # with a soft spatial fade at its boundary toward the neighboring run's color.
                    # The diagonal is the slot's REAL position, so it advances by exactly one cell
                    # per segment along a strip instead of stalling wherever a row changes length.
                    t_pat = slot_diag[slot] / slot_sc[slot] + pos
                    d_now = int(math.floor(t_pat))
                    mix = t_pat - d_now
                    r0, g0, b0 = group_blend(d_now, w, step_i)
                    r1, g1, b1 = group_blend(d_now + 1, w, step_i + 1)
                    rr = r0 + (r1 - r0) * mix
                    gg = g0 + (g1 - g0) * mix
                    bb = b0 + (b1 - b0) * mix
                    R, G, B = int(rr * 255), int(gg * 255), int(bb * 255)
                    prev = strip_prev.get(slot)
                    if prev is not None:
                        e = entry_e_for(slot)
                        if e < 1.0:
                            pr, pg, pb = prev
                            R = int(pr + (R - pr) * e)
                            G = int(pg + (G - pg) * e)
                            B = int(pb + (B - pb) * e)
                    paint[slot] = (R, G, B)
            if d_lo < (1 << 30):
                d_lo_seen = d_lo

            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt(period))

    def _heartbeat_loop(self, r, g, b):
        """Each beat-tick, ~1/4 of all LIGHT UNITS flash together — a unit is one whole bulb OR
        one whole strip (every one of its live segments), weighted equally regardless of segment
        count, so a pick is always "this whole light" or "this whole strip," never a partial
        strip. Units are drawn from a shuffled bag (no repeats until every unit has flashed once,
        then reshuffled) and scattered anywhere on the line — no contiguous-cluster/travel shape
        (2026-08-26 user request: replaced the old traveling contiguous-cluster design). Since
        2026-10-18 the bag holds mirror PAIRS (see mirror_pairs), so the flashes are symmetric. Flash is
        in the exact complementary hue of the resting floor color, so it always reads as "the
        opposite of what's currently showing," not a randomly rolled accent. The fade back to
        floor scales with the flash cadence (HEARTBEAT_DECAY_FRACTION of the interval between
        flashes), so it never overlaps the next flash regardless of Speed. Everything not
        currently flashing sits at a floor color that itself breathes — a single shared slow
        brightness oscillation, not a static wash — so the resting stage still reads as alive.
        A flash holds its brightness, and its colour longer still (_hb_envelope); on a strip it
        also fires two pulses from the middle segment out to both ends (_hb_pulse)."""
        if not self._slots:
            units = [[s] for s in range(self._n())]
        else:
            dev_slots = {}
            for slot, (dev, seg) in enumerate(self._slots):
                ip = self.light_map[dev] if dev < len(self.light_map) else None
                if ip is None:
                    continue
                if seg > 0 and (seg - 1) in self._seg_disabled.get(ip, ()):
                    continue
                dev_slots.setdefault(dev, []).append(slot)
            units = list(dev_slots.values())
        if not units:
            return

        # A third of the bulbs and a third of the strips flash each beat, so a full sweep is
        # ALWAYS exactly HEARTBEAT_STAGES ticks, whatever the rig size — deal the units into
        # stages per sweep instead of rounding a per-tick count.
        # Rounding was the bug (2026-09-07 report, "1/4 selected means sometimes two are
        # selected to light"): round(5 * 0.25) is 1 on every tick, so a 5-light rig flashed one
        # unit four times and then a lone fifth on a stubby remainder tick — visibly lopsided,
        # and never the 1.25 average the fraction asks for. Dealing gives 5 -> [2,1,1,1] and
        # 13 -> [4,3,3,3], shuffled so the fuller stage lands in a different place each sweep.
        HEARTBEAT_STAGES = 3   # a third of the lights per beat (was a quarter until 2026-09-23)

        def stage_sizes(n):
            base, rem = divmod(n, HEARTBEAT_STAGES)
            # Empty stages are kept: every deck's sweep is exactly HEARTBEAT_STAGES ticks, so a
            # rig with 1-2 bulbs doesn't flash them every beat, and bulbs and strips stay in step.
            sizes = [base + 1] * rem + [base] * (HEARTBEAT_STAGES - rem)
            random.shuffle(sizes)
            return sizes
        FLOOR_FRAC_MIN, FLOOR_FRAC_MAX = 0.15, 0.35
        FLOOR_BREATHE_S = 4.0       # shared floor brightness cycle, independent of beat/speed
        # Per-UNIT hue variance (2026-09-10). Until now this loop never read drift_amount at all:
        # every light got the identical floor colour and every flash the identical complementary
        # accent, so the only drift visible was the global hue walk moving live_color — which
        # moves the WHOLE stage together and reads as "pretty tame" no matter where the knob sits
        # (user report). Same shape and same range as Sparkle's SPARKLE_HUE_VARIANCE_*, which the
        # user has already approved by eye: +-108 degrees at full drift, a subtle tint at zero.
        # The offset is applied to a unit's floor AND its accent, so the complementary
        # relationship between the two — the thing that makes a flash read as "the opposite of
        # what's showing" — survives the spread instead of being scrambled by it.
        HEARTBEAT_HUE_VARIANCE_BASE, HEARTBEAT_HUE_VARIANCE_MAX = 0.03, 0.30
        HEARTBEAT_DECAY_FRACTION = 0.92   # of the flash interval — same margin as medium Beat Light pulse
        HEARTBEAT_STRIDE_BEATS = self.HEARTBEAT_STRIDE_BEATS
        active = {}   # slot -> fire_time
        cur_bi = -1
        cur_cluster = []
        # Per-unit hue offsets, re-rolled when THAT unit flashes (not per frame, and not per
        # sweep): a unit's colour only ever changes on its own beat. Unlike Sparkle — where
        # re-rolling on every light-up is what makes the variance read as "instantaneous" —
        # Heartbeat's flashes are long and its floor is always visible, so a stable tint is what
        # reads as colourful rather than noisy.
        unit_hue_unit = [random.uniform(-1.0, 1.0) for _ in units]
        # Each unit's colour (hue, sat, val), latched at its last flash and held until the next
        # one, so drift and the per-sweep reshuffle no longer recolour lights that are resting
        # (user 2026-09-23: "maintain color until beats"). None = latch on the next frame. A
        # colour press is the exception: everyone follows its ~2s fade (see follow_tap below).
        unit_hsv = [None] * len(units)
        def deal(deck):
            """The next stage of one deck's sweep. A full pass through `order` hits every unit
            exactly once before any repeat (user request 2026-08-26: "goes through all possible
            lights before restarting"); reshuffling happens strictly BETWEEN sweeps."""
            if deck["stage"] >= len(deck["sizes"]):
                order = deck["order"]
                random.shuffle(order)
                deck["pos"], deck["stage"] = 0, 0
                deck["sizes"] = stage_sizes(len(order))
                # Nothing used to stop the LAST stage of one sweep and the FIRST stage of the
                # next from sharing units, so a light could flash on two consecutive ticks across
                # the boundary (user request 2026-09-10: "make sure heartbeat cant beat on the
                # same 1/4 two times in a row, even after the quad gets reshuffled"). Push any
                # offender out of the opening stage by swapping it with a clean unit further
                # back; prev and the opening stage are each at most a third, so one exists
                # unless the deck is tiny (then accept it).
                prev = deck["prev"]
                head = deck["sizes"][0]
                swap_from = head
                for i in range(min(head, len(order))):
                    if order[i] not in prev:
                        continue
                    while swap_from < len(order) and order[swap_from] in prev:
                        swap_from += 1
                    if swap_from >= len(order):
                        break
                    order[i], order[swap_from] = order[swap_from], order[i]
                    swap_from += 1
            take = deck["sizes"][deck["stage"]]
            deck["stage"] += 1
            got = deck["order"][deck["pos"]:deck["pos"] + take]
            deck["pos"] += take
            deck["prev"] = set(got)
            return got

        # Mirror pairs (2026-10-18: "Make heartbeat happen syemmetrically so that heartbeats
        # happen in symmetry rather than just totally random"): within each map row, the
        # outermost two lights are a pair, then the next two in, and so on; a lone middle light
        # is a pair of its own. The decks deal PAIRS, so a light always flashes with its mirror
        # image. Positions are the map squares (_hold_units), not the slot field.
        where = {min(sl): (x, row) for sl, x, row in self._hold_units()}

        def mirror_pairs(grp):
            rows = {}
            for u in grp:
                x, row = where.get(min(units[u]), (0.5, 0))
                rows.setdefault(row, []).append((x, u))
            pairs = []
            for row in rows.values():
                row.sort()
                lo, hi = 0, len(row) - 1
                while lo < hi:
                    pairs.append((row[lo][1], row[hi][1]))
                    lo, hi = lo + 1, hi - 1
                if lo == hi:
                    pairs.append((row[lo][1],))
            return pairs

        decks = []
        for grp in ([u for u in range(len(units)) if len(units[u]) == 1],
                    [u for u in range(len(units)) if len(units[u]) > 1]):
            if grp:
                grp = mirror_pairs(grp)
                random.shuffle(grp)
                decks.append({"order": grp, "pos": 0, "stage": 0,
                              "sizes": stage_sizes(len(grp)), "prev": set()})
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            speed = self.scene_speeds.get('heartbeat', 1)
            beat_s = max(0.05, self.tap.beat_seconds)
            stride_s = beat_s * HEARTBEAT_STRIDE_BEATS[speed]
            decay_s = max(0.05, stride_s * HEARTBEAT_DECAY_FRACTION)
            bi = self._beat_index(stride_s)
            now = time.monotonic()
            if bi != cur_bi:
                cur_bi = bi
                self._beat_edge(stride_s)
                # Bulbs and strips are dealt SEPARATELY (user 2026-09-23: "if there are like 3
                # bulbs and 30 strips, each time 1 bulb and 10 strips beat"), so each beat takes a
                # third of the bulbs AND a third of the strips instead of a third of the lump.
                picked_units = []
                for deck in decks:
                    for pair in deal(deck):
                        picked_units.extend(pair)
                picked = []
                for u in picked_units:
                    picked.extend(units[u])
                # One tint per beat, shared by everything that flashes on it (user 2026-09-23:
                # "each beat gives all bulbs/strips the same color"); beats still differ.
                beat_ofs = random.uniform(-1.0, 1.0)
                for u in picked_units:
                    unit_hue_unit[u] = beat_ofs
                    unit_hsv[u] = None
                cur_cluster = picked
                for slot in cur_cluster:
                    active[slot] = now

            rv, gv, bv = self._live_color_eased()
            h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
            breathe = 0.5 + 0.5 * math.sin(2 * math.pi * (now - t0) / FLOOR_BREATHE_S)
            floor_frac = FLOOR_FRAC_MIN + (FLOOR_FRAC_MAX - FLOOR_FRAC_MIN) * breathe
            hue_variance = (HEARTBEAT_HUE_VARIANCE_BASE + self.drift_amount
                            * (HEARTBEAT_HUE_VARIANCE_MAX - HEARTBEAT_HUE_VARIANCE_BASE))

            # The floor/accent pair is now computed per UNIT rather than once for the whole stage,
            # so each light sits at its own tint of the live colour and flashes to the complement
            # OF THAT TINT. Cost is two hsv_to_rgb per unit per frame — units are whole bulbs and
            # whole strips, so on this rig that is ~10, not one per segment. Everything below
            # is a scale of those two full-value colours (HSV value is linear in RGB).
            cluster_set = set(cur_cluster)
            follow_tap = time.time() < ((self._color_changed_at or 0.0)
                                        + self._color_fade_s() + 0.25)
            for ui, unit in enumerate(units):
                if unit_hsv[ui] is None or follow_tap:
                    unit_hsv[ui] = (hue_add(h, unit_hue_unit[ui] * hue_variance), s, v)
                uh, us, uv = unit_hsv[ui]
                bc = colorsys.hsv_to_rgb(uh, us, uv)
                ac = colorsys.hsv_to_rgb(hue_add(uh, 0.5), us, uv)
                n_u = len(unit)
                el = now - active.get(unit[0], now)
                travel = self.HB_PULSE_TRAVEL_BY_SPEED[speed]
                if n_u > 1 and unit[0] in active and el < travel:
                    # A strip is ONLY its centre-out pulse, and the pulse outlives the strip's
                    # turn in the cluster: it runs to the ends even after the flash has moved on.
                    # (A whole-strip glow under it used to light and recolour every segment the
                    # instant the flash landed, which read as "no motion" once the pulse slowed.)
                    for k, slot in enumerate(unit):
                        p = self._hb_pulse(k, n_u, el, travel)
                        x = floor_frac + (1.0 - floor_frac) * p
                        paint[slot] = (int((bc[0] + (ac[0] - bc[0]) * p) * 255 * x),
                                       int((bc[1] + (ac[1] - bc[1]) * p) * 255 * x),
                                       int((bc[2] + (ac[2] - bc[2]) * p) * 255 * x))
                    continue
                if unit[0] not in cluster_set:
                    fr, fg, fb = bc[0] * 255 * floor_frac, bc[1] * 255 * floor_frac, bc[2] * 255 * floor_frac
                    for slot in unit:
                        paint[slot] = (int(fr), int(fg), int(fb))
                    continue
                v_mix, c_mix = self._hb_envelope(el, decay_s)
                # The colour: the unit's tint melting from the complement back to itself.
                cr = (bc[0] + (ac[0] - bc[0]) * c_mix) * 255
                cg = (bc[1] + (ac[1] - bc[1]) * c_mix) * 255
                cb = (bc[2] + (ac[2] - bc[2]) * c_mix) * 255
                for slot in unit:
                    x = floor_frac + (1.0 - floor_frac) * v_mix
                    paint[slot] = (int(cr * x), int(cg * x), int(cb * x))
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt(stride_s))

    # ── Row scenes (2026-10-17): Shift, Layers, Normie ────────────────────────
    # "We need a new scene with more row to row discrepancies, for example front row is one color
    # and every other row is opposite". They paint whole lights (_hold_units) by map ROW, back to
    # front, every frame, and enter through the bloom gate (SCENE_ROLLOUT) like Ocean.

    def _row_bands(self, units):
        """[(unit indices, is the Stage Front row)] for every map row, back to front. On a map
        without named rows the front-most row stands in for Stage Front (2+ rows), or none."""
        try:
            front = set(self._slot_zone(SLOT_STAGE_FRONT)) if self._multi_row() else set()
        except Exception:
            front = set()
        rows = {}
        for i, (_sl, _x, row) in enumerate(units):
            rows.setdefault(row, []).append(i)

        def dev(i):
            s0 = units[i][0][0]
            return self._slots[s0][0] if self._slots else s0
        out = [(rows[r], any(dev(i) in front for i in rows[r])) for r in sorted(rows)]
        if len(out) > 1 and not any(f for _m, f in out):
            out[-1] = (out[-1][0], True)
        return out

    def _paint_unit(self, units, i, rgb):
        for s_ in units[i][0]:
            self._set_slot(s_, *rgb)

    def _shift_loop(self, r, g, b):
        """Shift, revamped for the Crazy row 2026-10-17 (was diagonal bright/dim stripes, with no
        button since August): the rows take turns -- the colour, its opposite, nearly dark --
        and the pattern steps back one row every step, front to back, so bands of colour march
        away from the audience. One row on the map: the lights along it take the turns instead.
        Reworked 2026-10-18 ("Shift's effect needs to be more gradual as a fading rather than a
        hard change"; "less fast by 1/2"): each light fades into its next turn over the back
        FADE of the step instead of snapping full and sagging, steps are twice as long, and on a
        strip the change runs along it from the inner end out (SEG_LAG of a step), so the bands
        visibly march. Speed = beats per step (Slow 4 .. Ultra 1/2); drift walks the colour.
        FADE and SEG_LAG are GUESSES. 2026-10-18: SEG_LAG 0.35 -> 1.4 ("slow down the rope
        animation speed of shift by 4x"), so a turn now takes 1.4 steps to travel a strip and a
        long rope shows more than one band at once."""
        PATTERN = (0, 1, None)       # colour, opposite, dark -- one row each
        DARK_LV = 0.06
        FADE, SEG_LAG = 0.6, 1.4     # of a step
        units = self._hold_units()
        bands = self._row_bands(units)
        place = {}                   # unit -> its place counted from the front
        if len(bands) > 1:
            for q, (members, _f) in enumerate(reversed(bands)):
                for i in members:
                    place[i] = q
        else:
            for i, (rk, _n) in self._row_ranks(units).items():
                place[i] = rk
        us = {i: self._seg_u(len(sl)) for i, (sl, _x, _row) in enumerate(units)}
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            speed = self.scene_speeds.get('shift', 1)
            step_s = max(0.1, self.tap.beat_seconds * self.SPEED_BEATS[speed] / 2.0)
            k, f = self._beat_index(step_s), self._beat_frac(step_s)
            h, sat = self._hold_hue(t0, cycle_s=32.0)
            full = (self._hue_rgb(h, sat, 1.0), self._hue_rgb(hue_add(h, 0.5), sat, 1.0))
            for i, (sl, _x, _row) in enumerate(units):
                pl = place.get(i, 0)
                for s_, u in zip(sl, us[i]):
                    ph = k + f - u * SEG_LAG
                    kk = math.floor(ph)
                    e = self._smooth((ph - kk - (1.0 - FADE)) / FADE)
                    a, b_ = PATTERN[(pl - kk) % 3], PATTERN[(pl - kk - 1) % 3]
                    ca, la = (full[0], DARK_LV) if a is None else (full[a], 1.0)
                    cb, lb = (full[0], DARK_LV) if b_ is None else (full[b_], 1.0)
                    paint[s_] = self._crossfade_rgb(ca, cb, e, la + (lb - la) * e)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    @staticmethod
    def _seg_u(n):
        """0..1 along a light of n slots, from its inner end (k = 0) to its outer end; a single
        light is [0.0]. The row scenes use it so a strip moves along its length instead of
        changing as one block (2026-10-18: "I want strips to always have a more complex
        animation than just changing color as a whole")."""
        return [k / float(n - 1) for k in range(n)] if n > 1 else [0.0]

    @staticmethod
    def _smooth(x):
        x = 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)
        return x * x * (3.0 - 2.0 * x)

    def _crossfade_rgb(self, a, b, e, lv):
        """a -> b at fraction e, straight through RGB (so opposite hues pass through a pale
        middle rather than round every hue between), held near level lv the whole way: the
        middle sags only to LAYERS_MID_LV of it, never through dark."""
        c = [a[j] + (b[j] - a[j]) * e for j in range(3)]
        m = max(c) or 1.0
        want = 255.0 * lv * (1.0 - (1.0 - self.LAYERS_MID_LV) * math.sin(math.pi * e))
        return tuple(int(min(255.0, x * want / m)) for x in c)

    LAYERS_MID_LV = 0.8

    def _layers_loop(self, r, g, b):
        """Layers (Standard row, 2026-10-17; reworked 2026-10-18): the Stage Front row in the
        colour, and the rows either side of it (behind it, and the audience rows in front)
        alternate opposite / colour going outward. Each row carries its own slow brightness
        wave along its length, neighbouring rows travelling opposite ways, and on a strip the
        wave runs along the strip too. Every LAYERS_SWAP_BEATS the two colours trade places,
        rolling outward from Stage Front one row ROLL_STEP beats after the last. The trade is a
        long fade over ROLL_BEATS -- it used to dip each row through dark, which read as a beat
        flash ("much longer fade time between one color and another. Also need to remove the
        beat lighting that is going on. keep color changes"). On a strip the new colour arrives
        as a comet from the outer end inward, a bright head with the old colour still ahead of
        it ("a comet that goes the outside in that is the new color every time it rolls out");
        Wave's strip comets, which left with Wave, running the other way. Speed = how fast the
        waves travel; drift walks the colour. The beat counts are GUESSES."""
        LAYERS_SWAP_BEATS = 16.0     # 4 bars between trades
        ROLL_STEP, ROLL_BEATS = 1.0, 6.0
        FLOOR = 0.45                 # the wave's trough, of full
        EDGE, TAIL = 0.15, 0.3       # comet: soft head edge, bright tail behind it (of the strip)
        units = self._hold_units()
        bands = self._row_bands(units)
        fi = next((q for q, (_m, f) in enumerate(bands) if f), len(bands) - 1)
        dist = {i: abs(q - fi) for q, (members, _f) in enumerate(bands) for i in members}
        xs = {i: x for i, (_sl, x, _row) in enumerate(units)}
        us = {i: self._seg_u(len(sl)) for i, (sl, _x, _row) in enumerate(units)}
        t0 = time.monotonic()
        wave_ph, last = 0.0, t0
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            now = time.monotonic()
            beat_s = max(0.1, self.tap.beat_seconds)
            speed = self.scene_speeds.get('layers', 1)
            wave_ph += (now - last) / (beat_s * self.SPEED_WAVE[speed] * 2.0)
            last = now
            beats = self._beat_index(beat_s) + self._beat_frac(beat_s)
            h, sat = self._hold_hue(t0, cycle_s=32.0)
            cols = (self._hue_rgb(h, sat, 1.0), self._hue_rgb(hue_add(h, 0.5), sat, 1.0))
            for i, (sl, _x, _row) in enumerate(units):
                d = dist.get(i, 0)
                local = beats - d * ROLL_STEP
                swaps = math.floor(local / LAYERS_SWAP_BEATS)
                into = (local - swaps * LAYERS_SWAP_BEATS) / ROLL_BEATS
                new, old = cols[(d + swaps) % 2], cols[(d + swaps + 1) % 2]
                way = 1 if d % 2 == 0 else -1
                if len(sl) == 1:
                    w = 0.5 + 0.5 * math.sin(2 * math.pi * (xs[i] * 1.2 - way * wave_ph))
                    lv = FLOOR + (1.0 - FLOOR) * w
                    paint[sl[0]] = self._crossfade_rgb(old, new, self._smooth(into), lv)
                    continue
                # the comet's head, from just past the outer end (1 + EDGE) to just past the
                # inner end (-EDGE) across the fade; done (and gone) once into >= 1
                head = (1.0 + EDGE) - min(1.0, into) * (1.0 + 2.0 * EDGE)
                for s_, u in zip(sl, us[i]):
                    w = 0.5 + 0.5 * math.sin(2 * math.pi * (xs[i] * 1.2 + u * 0.6 - way * wave_ph))
                    lv = FLOOR + (1.0 - FLOOR) * w
                    if into >= 1.0:
                        paint[s_] = self._crossfade_rgb(old, new, 1.0, lv)
                        continue
                    e = self._smooth((u - head) / (2.0 * EDGE) + 0.5)   # 1 behind the head
                    behind = u - head
                    if behind >= -EDGE:
                        lv = lv + (1.0 - lv) * math.exp(-max(0.0, behind) / TAIL) \
                            * self._smooth((behind + EDGE) / EDGE)
                    paint[s_] = self._crossfade_rgb(old, new, e, lv)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())
