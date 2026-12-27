class _EngineGlideIntroMixin:
    def _glide_loop(self, gen, start_rgb):
        sh, ss, sv = colorsys.rgb_to_hsv(start_rgb[0] / 255, start_rgb[1] / 255, start_rgb[2] / 255)
        th, ts, tv = colorsys.rgb_to_hsv(
            self.staged_color[0] / 255, self.staged_color[1] / 255, self.staged_color[2] / 255)
        dh = ((th - sh + 0.5) % 1.0) - 0.5   # shortest way around the hue wheel
        t0 = time.monotonic()
        while not self._drift_stop.is_set() and self._drift_gen == gen:
            frac = (time.monotonic() - t0) / self.DRIFT_RETURN_S
            if frac >= 1.0:
                break
            h = (sh + dh * frac) % 1.0
            s = ss + (ts - ss) * frac
            v = sv + (tv - sv) * frac
            nr, ng, nb = colorsys.hsv_to_rgb(h, s, v)
            self.live_color = (int(nr * 255), int(ng * 255), int(nb * 255))
            self._apply_drift_to_scene(from_color_change=False)
            self._drift_stop.wait(self.DRIFT_TICK_S)
        # Settle exactly on the chosen color only if we finished (weren't cancelled).
        if self._drift_gen == gen and not self._drift_stop.is_set():
            self.live_color = self.staged_color
            self._apply_drift_to_scene(from_color_change=False)
            self._gliding = False

    def _crossfade_in(self, target, beats=2.0):
        """Freeze whatever colors are currently on stage and blend them into `target` (a list of
        (r,g,b) per global light index) over `beats` beats — a smooth cinematic entry for the wave
        scenes (rainbow/ocean) instead of a staccato one-at-a-time cascade. The musical length is
        fixed (not slider-scaled). A hold/preview entry (self._instant) snaps straight to the target
        with no fade — hold is the ONLY thing that skips roll-outs. Bails cleanly if the scene is
        stopped/superseded mid-fade; settles exactly on the target when it finishes.

        Strip devices are SKIPPED here — _set_light floods a strip device as one whole-device color
        (_strip_fill), so fading it toward target (typically dark) over `beats` would visibly dim the
        ENTIRE physical strip to black before the scene's own continuous per-segment loop ever runs.
        The strip just keeps showing its prior content through the bulb crossfade, then the caller's
        _strip_reset() + main loop take over within one flush tick (~25ms) — no lingering blackout."""
        n = self._n()
        m = min(n, len(target))
        bulb_idx = [i for i in range(m) if i not in self._strip_indices]
        if self._instant:
            for i in bulb_idx:
                self._set_light(i, *target[i])
            return
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]
        dur = max(0.2, beats * self.tap.beat_seconds)
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            frac = (time.monotonic() - t0) / dur
            if frac >= 1.0:
                break
            e = frac * frac * (3 - 2 * frac)   # smoothstep ease in/out
            for i in bulb_idx:
                start = prev[i] if i < len(prev) else (0, 0, 0)
                nr, ng, nb = _hsv_lerp_rgb(start, target[i], e)
                self._set_light(i, int(nr), int(ng), int(nb))
            self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider)
        if not self._tls.stop.is_set() and self._is_current():
            for i in bulb_idx:
                self._set_light(i, *target[i])

    LOCATION_SCENES = frozenset({'stage', 'audience'})

    def _apply_drift_to_scene(self, from_color_change=False):
        # Location scenes: push the SAME flat frame the maintenance loop paints, over the
        # exact index set the running thread owns. Single pattern from both writers = no
        # flicker. Skip while _active_indices is empty (mid-switch) so we never blank all.
        # A user color change is a one-shot push in a static scene — force it so the
        # per-bulb rate cap can't drop it and leave the wrong color showing (drift ticks
        # are periodic, so they don't need to bypass the cap).
        # A discrete user/auto color change no longer snaps location/all flat — the scene's
        # maintenance loop flows it in via its sequence (it watches self._color_dirty). And a
        # drift tick must NOT flat-push while that flow-in is pending, or it would snap the new
        # color before the sweep runs. So bail in both cases; drift ticks otherwise push flat as
        # before for smooth hue wander.
        if from_color_change or self._color_dirty:
            return
        if self.current in self.LOCATION_SCENES:
            if self._active_indices:
                self._set_indices(self._active_indices, *self.live_color)
        elif self.current == 'all':
            self._set_all(*self.live_color)
        # rainbow / ocean / other animated scenes read live_color dynamically — no push needed

    def _rollout_step(self):
        """Half-beat step time for breathing/sequence entry cascades, scaled by the current
        scene's speed slider so ultra rolls out fast (was pure-beat, ignored the slider). Min 40ms."""
        speed = max(0, min(3, self.scene_speeds.get(self.current, 1)))
        return max(0.04, 0.5 * self.tap.beat_seconds * self.ROLLOUT_SPEED[speed])

    def _rollout_step_beats(self):
        """The generic roll-out step expressed in BEATS (not seconds) — the base step for
        _cascade_plan on the geometric/disco entries. Fixed at the Slow tier for every scene
        (no longer scaled by the scene's own speed slider — most scenes read as barely
        different from each other across Slow/Med/Fast/Ultra, so the entry roll-out is now one
        deliberate, consistent pace matching Chase/Rainbow's plain-fade entries), EXCEPT Disco,
        which gets its own dedicated 2x-Ultra pace so its generic reveal gate doesn't
        bottleneck the faster fill-in _disco_loop already does on its own (see SPEED_DISCO)."""
        if self.current == "disco":
            return 0.5 * (self.ROLLOUT_SPEED[3] / 2)
        return 0.5 * self.ROLLOUT_SPEED[0]

    def _density(self, n):
        """Bulbs changed per beat-tick for Disco/Sparkle: 1, then +1 each time n passes a
        DENSITY_STEPS threshold (ramps 1→6 across the stage sizes). ≤16 bulbs → 1 (unchanged)."""
        return 1 + sum(n > t for t in self.DENSITY_STEPS)

    def _speed_tier(self, n):
        """Power-of-2 MOTION multiplier for sweep scenes (Split/Shift): 1× up to 15 bulbs, then
        doubling each time the count doubles past 8 — 16→2×, 32→4×, 64→8×, 128→16×… No cap; the
        per-step 0.03s floors at the call sites keep a giant rig from outrunning the send cap.
        Powers of 2 keep the faster step on the BPM grid (½→¼→⅛…). Small rigs are unchanged."""
        if n < 16:
            return 1
        return 2 ** int(math.floor(math.log2(n / 8.0)))

    def _entry_wait(self, step_t):
        """Pause between steps of an entry roll-out — but skip it when the scene was entered
        instantly (a hold/preview), so the scene snaps straight to its steady pattern with no
        build-up. Hold (to or from) is the ONLY thing that skips roll-outs."""
        if self._instant:
            return
        self._tls.stop.wait(step_t)

    def _cascade_plan(self, zone_len, base_step_beats):
        """Size-aware entry-cascade timing. Returns (step_beats, bulbs_per_step) for revealing
        `zone_len` bulbs whose normal per-bulb step is `base_step_beats` (in beats).

        Small zones are UNCHANGED (one bulb per step at the scene's own step). When the straight
        sweep would exceed a gently-growing time budget (∝√count, capped), we first SUBDIVIDE the
        step down the musical grid (½→1⁄16 beat) — staying locked to the BPM — and only past the
        1⁄16-beat floor do we CHUNK (reveal several bulbs per step). Total roll-out then eases from
        ~2 beats (small) to ~3 beats (100) instead of growing linearly to 25+ beats."""
        if zone_len <= 1:
            return base_step_beats, 1
        budget = min(self.CASCADE_BUDGET_MAX,
                     max(self.CASCADE_BUDGET_MIN, self.CASCADE_BUDGET_K * math.sqrt(zone_len)))
        if zone_len * base_step_beats <= budget:
            return base_step_beats, 1          # small rig → unchanged
        for g in self.CASCADE_GRID:            # coarsest grid step whose full sweep fits the budget
            if zone_len * g <= budget:
                return g, 1
        floor = self.CASCADE_GRID[-1]          # past the 1⁄16-beat floor → chunk
        k = max(1, math.ceil(zone_len * floor / budget))
        return floor, k

    def _flyby_slots(self, ordered_devs, base_step_beats):
        """Reveal schedule for a DEVICE-sequential rollout where a strip "flies by": the sweep
        spends ONE device-step on a whole strip — its segments revealed at sub-step offsets
        inside that step — instead of a full step per segment (which made a 15-seg strip stall
        the sweep ~15× longer than a bulb). Timing is planned on DEVICE count, so a strip
        doesn't inflate the cascade budget either. Returns (sched, total_s): sched is
        [(offset_s, slot), ...] sorted by offset; total_s is when the last step ends."""
        if not ordered_devs:
            return [], 0.0
        step_beats, k = self._cascade_plan(len(ordered_devs), base_step_beats)
        step_t = max(0.03, step_beats * self.tap.beat_seconds)
        sched = []
        for di, dev in enumerate(ordered_devs):
            t_dev = (di // k) * step_t
            # _cell_slots, not _dev_slot_list: a per-segment strip's placed cell is ONE bulb-like
            # step (just its segment), never the whole strip riding its anchor cell's turn.
            slots = self._cell_slots(dev)
            for j, slot in enumerate(slots):
                sched.append((t_dev + step_t * j / len(slots), slot))
        sched.sort(key=lambda e: e[0])
        total = (((len(ordered_devs) - 1) // k) + 1) * step_t
        return sched, total

    # Every strip in a Checkers / Split / location entry wipes over this many beats, whatever its
    # length (2026-09-23). They already all started together at t=0, but each took its own
    # STRIP_REVEAL_BUCKETS time (4.2 beats for 45 segments, 2.0 for 12), so a rig's strips
    # finished at different moments. One length for all makes the entry a fixed, predictable
    # thing — the same 6 beats Ocean's capped bloom takes (CASCADE_BUDGET_MAX).
    AUTHORED_STRIP_WIPE_BEATS = 6.0

    def _entry_strip_wipe_s(self, beat_s):
        """Seconds one strip's entry wipe takes, end to end: AUTHORED_STRIP_WIPE_BEATS."""
        return max(0.03, self.AUTHORED_STRIP_WIPE_BEATS * beat_s)

    def _strip_reveal_beats(self, seg_count, base_step_beats):
        """Total beats for a strip's OWN immediate internal reveal (see _location_entry /
        _repaint_or_sweep) — bucketed by segment count via STRIP_REVEAL_BUCKETS rather than
        scaled continuously, so tiers can be tuned independently on the rig. Falls back to
        base_step_beats (unbucketed) if seg_count is degenerate."""
        if seg_count <= 1:
            return base_step_beats
        for cap, beats in self.STRIP_REVEAL_BUCKETS:
            if seg_count <= cap:
                return beats
        return self.STRIP_REVEAL_BUCKETS[-1][1]

    def _gateable_slots(self):
        """Slots the entry-gate reveal cascade staggers this scene entry. When the current scene's
        gate_strips flag (SCENE_ROLLOUT) is off — the default — this is bulb (flood) slots only:
        every strip segment is exempt from the reveal gate entirely and renders live from frame
        one (see _set_slot), so a strip's own animation never waits for "stage order" to reach it.
        When the flag is on (Ocean/Mirror/Subdivide/Disco — scenes whose visual identity is a
        single field or dissolve spanning bulbs AND segments together), every slot participates,
        exactly as before this flag existed."""
        if not self._slots:
            return list(range(self._n()))
        if self._gate_strips_flag:
            return list(range(len(self._slots)))
        return [i for i, (dev, seg) in enumerate(self._slots) if seg == 0]

    def _build_entry_gate(self, kind, all_slots=False):
        """Build the reveal gate for a SCENE_ENTRY kind: every GATEABLE render slot (see
        _gateable_slots) gets a reveal time, and _set_slot silently drops writes to a slot before
        its time — so the previous displayed state (bulb color / strip wire) persists there until
        the new scene "reaches" it. Timing rides _cascade_plan, so the reveal paces exactly like
        the location cascades (beat-synced, √count-budgeted). Returns {'reveal': {slot: t_mono},
        'until': t_mono}."""
        # all_slots: a colour wash takes every slot, strips too, whether or not the scene gates
        # its strips on entry (Heartbeat's change at once otherwise).
        order = (list(range(len(self._slots))) if (all_slots and self._slots)
                 else self._gateable_slots())
        n = len(order)
        strips = {}         # dev -> its continuous-strip segment slots (bloom/converge only)
        if kind == "dissolve":
            random.shuffle(order)
        else:
            # Center over the real stage points: mapped device cells, plus every user-placed cell
            # of a per-segment ("Strip" unchecked) device — those segments ARE the stage, each one
            # a bulb in its own right. Grid-EXTENSION strip cells stay excluded so a strip marching
            # off to one side doesn't drag the center toward itself.
            dev_pts = []
            for dev, ip in enumerate(self.light_map):
                if ip is None:
                    continue
                placed = self._dev_seg_placement(dev, ip, self._seg_counts.get(dev, 1))
                dev_pts.extend(placed if placed else [self._cell(dev)])
            if not dev_pts:
                min_x, min_y, max_x, max_y, _, _ = self._field_extents()
            else:
                min_x, max_x = min(p[0] for p in dev_pts), max(p[0] for p in dev_pts)
                min_y, max_y = min(p[1] for p in dev_pts), max(p[1] for p in dev_pts)
            cx, cy = (min_x + max_x) / 2.0, (min_y + max_y) / 2.0

            def dist(s):
                x, y = self._cell_slot(s)
                return math.hypot(x - cx, y - cy)
            # Continuous strips leave the bloom and all start at t=0, each wiping down its own
            # line from the end nearer the centre -- the way Checkers enters (2026-10-08: "strips
            # should all start their animation at the same time"). Sorted into the bloom with the
            # bulbs, an outer strip's first segment waited for every inner one to light. A
            # per-segment ("Strip" unchecked) cell is a stage point of its own and stays in.
            per_seg = set(self._per_seg_cell_slot.values())
            for s in order:
                dev, seg = self._slots[s] if self._slots else (s, 0)
                if seg != 0 and s not in per_seg:
                    strips.setdefault(dev, []).append(s)
            if strips:
                strip_slots = {s for segs in strips.values() for s in segs}
                order = [s for s in order if s not in strip_slots]
                n = len(order)
            if kind == "bloom":     # center-out, Euclidean (the fireworks blast shape)
                order.sort(key=dist)
            else:                   # converge: from the SIDES in — x-distance, farthest first
                order.sort(key=lambda s: -abs(self._cell_slot(s)[0] - cx))
        t0 = time.monotonic()
        reveal, until = {}, t0
        if n:
            step_beats, k = self._cascade_plan(n, self._rollout_step_beats())
            step_t = max(0.03, step_beats * self.tap.beat_seconds)
            reveal = {slot: t0 + (i // k) * step_t for i, slot in enumerate(order)}
            until = t0 + (((n - 1) // k) + 1) * step_t
        if strips:
            wipe_s = self._entry_strip_wipe_s(self.tap.beat_seconds)
            for segs in strips.values():
                segs.sort(key=lambda s: self._slots[s][1])
                if kind == "bloom" and dist(segs[-1]) < dist(segs[0]):
                    segs.reverse()
                elif kind != "bloom" and (abs(self._cell_slot(segs[-1])[0] - cx)
                                          > abs(self._cell_slot(segs[0])[0] - cx)):
                    segs.reverse()      # converge: start at the end farther from the centre
                for j, s in enumerate(segs):
                    reveal[s] = t0 + wipe_s * j / len(segs)
            until = max(until, t0 + wipe_s)
        return {"reveal": reveal, "until": until}

    def _cascade(self, ordered, r, g, b, base_step_beats):
        """Reveal `ordered` bulbs as a beat-synced entry cascade in a single uniform color, scaled
        for big stages via _cascade_plan. Honors the hold/preview instant-skip. Returns False if
        interrupted."""
        step_beats, k = self._cascade_plan(len(ordered), base_step_beats)
        step_t = max(0.03, step_beats * self.tap.beat_seconds)
        for s in range(0, len(ordered), k):
            if self._tls.stop.is_set():
                return False
            for i in ordered[s:s + k]:
                self._set_light(i, r, g, b)
            self._entry_wait(step_t)
        return True

    def _repaint_or_sweep(self, zone, flat, step_mult=1.0, order=None, reverse_segments=False):
        """A location/all maintenance repaint. Normally just calls `flat` (a flat snap that also
        re-asserts non-zone lights off). But when a discrete color change is pending
        (self._color_dirty), wash the new color across the zone one light at a time so it flows
        in via the scene's order instead of snapping the whole stage. The flag stays set for the
        duration so drift ticks don't snap the remainder mid-sweep; it's cleared once the wash
        completes. Returns early (flag intact, reset on the next scene change) if interrupted.
        step_mult scales the reveal pace for this call only (e.g. the "all" scene runs its own
        wash 8x faster than the shared ROLLOUT_SPEED table used by front/back/left/right/etc,
        without touching that table's speed for those other callers).

        `order` / `reverse_segments` are the scene's ENTRY order (what it passes _location_entry),
        so a colour change washes across the zone the same way the scene rolled in (2026-09-23);
        None keeps a random direction, which is what All wants."""
        if not self._color_dirty:
            flat()
            return
        # Wash the new color across the zone as a device sweep for bulbs; a continuous strip is
        # pulled OUT of that device-turn order and starts its own segment reveal at t=0 instead —
        # waiting for the sweep to reach its device turn stalled a big strip's whole change behind
        # one step. A flood = 1 slot = unchanged. See _location_entry for the matching entry-time
        # fix and _strip_reveal_beats for the segment-count-aware pace.
        zone = list(order) if order is not None else zone[::random.choice([1, -1])]
        base_step_beats = self._rollout_step_beats() / 2 * step_mult
        bulb_devs = [d for d in zone if len(self._cell_slots(d)) <= 1]
        strip_devs = [d for d in zone if len(self._cell_slots(d)) > 1]
        sched, _ = self._flyby_slots(bulb_devs, base_step_beats)
        beat_s = self.tap.beat_seconds
        for dev in strip_devs:
            slots = self._cell_slots(dev)
            if reverse_segments:
                slots = slots[::-1]
            # The entry's fixed wipe, scaled like the bulbs are. It used to be the per-length
            # bucket, which ignored step_mult: All's bulbs changed 8x faster than its strips.
            strip_t = max(0.03, self._entry_strip_wipe_s(beat_s) * step_mult)
            for j, s in enumerate(slots):
                sched.append((strip_t * j / len(slots), s))
        sched.sort(key=lambda e: e[0])
        t0 = time.monotonic()
        if sched:     # drift holds still while the colour washes across (see _rollout_until)
            self._rollout_until = max(self._rollout_until, t0 + sched[-1][0] + self.BLEND_S)
        for off, slot in sched:
            if self._tls.stop.is_set() or not self._is_current():
                return
            dt = off - (time.monotonic() - t0)
            if dt > 0:
                self._tls.stop.wait(dt)
                if self._tls.stop.is_set() or not self._is_current():
                    return
            self._set_slot(slot, *self.live_color)
        self._color_dirty = False

    def _scene_intro(self, indices, r, g, b, delay=0.035):
        """Cascade lights on one-at-a-time, random L→R or R→L. Returns False if interrupted."""
        ordered = indices[::random.choice([1, -1])]
        for i in ordered:
            if self._tls.stop.is_set():
                return False
            self._set_light(i, r, g, b)
            time.sleep(delay)
        return True

    def _n(self):
        return len(self.virtual._lights)

    def _n_geom(self):
        """The device count the stage GEOMETRY is laid out from — rows, columns, the front/back
        split, the stage extents. Equal to _n() except during the air load test, whose fake strips
        are appended to the map (see air_test_start): counting them here would widen the
        grid and move every REAL light to a different cell for the length of the test. Stopping
        at the real count keeps the real stage cell-for-cell identical and parks the fakes past
        its last row, where slot-based scenes still render them."""
        t = getattr(self, "_air_tail_start", None)   # geometry can run before __init__ sets it
        return t if t is not None else self._n()

    FPS_MIN, FPS_MAX = 6.0, 40.0
    # How often each strip is handed a whole-strip razer frame. Separate from target_fps, which
    # paces the SCENE loop: the motion slew interpolates between scene frames, so the scene rate
    # and the wire rate are genuinely independent — a 6Hz scene still streams at 40Hz and still
    # looks smooth (measured 2026-09-10 on a descending target_fps ladder: scene_hz walked 40->6
    # while the per-strip rate never moved off ~35). This is the knob that actually changes what
    # the strips receive.
    #
    # Capped AT 40, not above it: one frame is one UDP packet for the whole strip, the format is
    # LedFx's `pre_dreams` header, and LedFx's own docs call 40 a default from "very limited
    # testing" rather than a measured ceiling. Govee publishes no spec. Raising it is therefore
    # an experiment against unknown hardware limits and wants its own session; lowering it is
    # safe, and lowering it is what tells us how much machine this rig actually needs.
    STRIP_FLUSH_HZ_MIN, STRIP_FLUSH_HZ_MAX = 5.0, 40.0

    def _frame_dt(self):
        """Source frame interval for the free-running animation loops. Driven by the user's
        target_fps slider (CPU/sim only — the driver's hardcoded MIN_SEND_S gates the wire).
        Clamped to [FPS_MIN, FPS_MAX]."""
        fps = min(self.FPS_MAX, max(self.FPS_MIN, float(self.target_fps or 24.0)))
        return 1.0 / fps

    DESC_T0_TOL = 0.02
    """How far a live recipe's t0 may drift before it is restated, AS A FRACTION of the interval
    it describes -- not an absolute time. The first version of this was a flat 10ms, which on
    Checkers' 4-beat interval (~2.96s at the tracked tempo) is 0.3%: far tighter than the tempo
    tracker's own frame-to-frame wobble, so it restated constantly anyway and scene_hz under
    music sat at 8.7 against 22.2 in a silent room. A tolerance on a periodic quantity has to
    scale with the period. Floored by DESC_T0_TOL_MIN_S so a fast interval keeps a sane bound."""
    DESC_T0_TOL_MIN_S = 0.010
    DESC_TAU_TOL = 0.02
    """...and how far its tau may drift, as a fraction. A real re-anchor (_align_to_audio_beat
    moves phase_origin up to half a beat) is far outside this and still restates immediately;
    what this ignores is the continuous sub-percent fine-tuning that carries no visual weight."""

    EDGE_SNAP_OVERSHOOT_S = 0.002
    """How far PAST a beat boundary an edge-snapped wake aims. Small enough to be invisible
    against Beat Light's own ~11ms, large enough that the wake cannot land on the wrong side of
    the boundary and need a second one."""

    def _frame_wait_dt(self, beat_s=None):
        """Same target rate as _frame_dt(), but tracks a running deadline (per-thread, via
        self._tls) instead of hanging every loop iteration off a fixed sleep duration. A fixed
        `wait(period)` lets each frame's own processing time add directly to the period, so under
        load the actual rate drifts below target instead of holding steady — the same class of
        issue already diagnosed and fixed for the audio clock (see
        audio-clock-envelope-and-rt-instrumentation). Drop-in replacement for every old
        `self._tls.stop.wait(self._frame_dt())` call site: same signature, just pass this instead.
        Resets its own deadline (rather than trying to catch up) if a caller falls more than one
        frame behind — e.g. a genuine stall — so a bad tick doesn't trigger a rapid-fire burst."""
        # Every scene render loop funnels through here once per frame, so this one call
        # attributes whatever scene is currently running. They are separate threads over time,
        # but only one is live at once, so a single "scene" bucket is the right granularity.
        _loop_cpu("scene")
        _PACE["scene_ticks"] += 1       # see _PACE — one increment per rendered scene frame
        # With strip recipes live the workers draw the stage on their own ticks, and a steady
        # recipe scene can legitimately send nothing for many seconds (a quiet Sparkle, Disco
        # between recolours, Fireworks between blasts). A loop still reaching this call is
        # alive, so that silence is not a freeze: stamp it here, or _stall_check restarts a
        # healthy scene every 10s. Live 2026-09-28: 37 false STALLs across sparkle, fireworks
        # and disco, each a visible re-rollout. A wedged loop never gets here, so it is still
        # caught.
        if self._desc_live or getattr(self, '_fw_desc_live', False):
            self._last_frame_t = time.monotonic()
        period = self._frame_dt()
        now = time.monotonic()
        # Frame BODY wall time: from the moment the previous call handed back a sleep duration
        # to the moment this one arrives. Two clock reads per FRAME (not per slot — see _PHASE
        # for why that distinction is the whole design), and it separates the two questions
        # scene_hz alone cannot: "is the frame too expensive" (body_ms vs the 25ms budget) from
        # "did the loop hit its rate". Kept per-thread like next_tick, so a crossfade's two
        # concurrent scene threads each measure their own body rather than each other's.
        body_t0 = getattr(self._tls, 'body_t0', None)
        if body_t0 is not None:
            # The caller's shape is `stop.wait(self._frame_wait_dt())`, so the span between our
            # return and our next entry is (pacing sleep + the frame's own work). Subtracting
            # the sleep we ourselves handed back leaves the work. Note the starved case — the
            # one that matters here — needs no correction at all: once the loop is behind,
            # _frame_wait_dt returns 0.0 and the whole span IS work.
            _PHASE["scene_body_s"] += max(0.0, (now - body_t0)
                                          - getattr(self._tls, 'body_slept', 0.0))
            _PHASE["scene_body_n"] += 1
        next_tick = getattr(self._tls, 'next_tick', None)
        if next_tick is None:
            next_tick = now + period            # first tick of a scene thread — not lateness
        elif now - next_tick > period:
            _PACE["scene_late"] += 1            # see _PACE — zero cost unless already late
            _PACE["late_ms"] = max(_PACE["late_ms"], (now - next_tick) * 1000.0)
            next_tick = now + period
        else:
            next_tick += period
        self._tls.next_tick = next_tick
        # Stamped AFTER all of this call's own work; body_slept records what the caller is
        # about to sleep for, so the next frame's body measurement can net it out.
        slept = max(0.0, next_tick - now)
        # Beat-locked callers pass the period they quantize to, and get woken ON the grid
        # boundary instead of at whatever frame happens to fall after it. Without this a scene
        # discovers its beat edge only at its next RENDERED frame, so on this router's 3-18Hz
        # render loop the edge lands 55-320ms late and by a different amount each time --
        # while Beat Light, polling the identical grid on a fixed 50Hz tick, lands ~11ms late
        # (see _pulse_fire_off). That gap is the whole of "Checkers and Beat Light are both on
        # the beat but visibly disagree", and on Strobe -- a 135ms square wave at speed 3 --
        # the varying part of it is the uneven on/off.
        #
        # Bounded on purpose: this can only ever move a wake EARLIER, and only when a boundary
        # falls inside the sleep we were about to take, so it adds at most one extra wake per
        # boundary (~7/s on Strobe, ~0.5/s on Checkers). Wake RATE is the thing that costs on
        # this CPU, so that ceiling is the point. Where the frame period is already shorter
        # than the gap to the edge, min() picks the frame period and this is inert.
        #
        # The running deadline above is untouched: sleeping short means the next entry arrives
        # before next_tick, so `next_tick += period` marches on and the loop sleeps the
        # remainder. No drift and no catch-up burst -- that was already designed for.
        if beat_s and beat_s > 0 and self.beat_edge_snap:
            elapsed = time.time() - (self.phase_origin - self.beat_latency)
            # +EDGE_SNAP_OVERSHOOT_S so we land just PAST the boundary and the very next poll
            # sees the new index. Landing just short would cost a second, tiny wake per edge.
            slept = min(slept, (beat_s - (elapsed % beat_s)) + self.EDGE_SNAP_OVERSHOOT_S)
        self._tls.body_slept = slept
        self._tls.body_t0 = time.monotonic()
        return slept

    def _scene_slew_s(self, name, instant=False):
        """How hard this scene's strips should ease toward each new target, in seconds.

        Three populations, and the middle one is the 2026-09-09 change:

          · the abrupt all-at-once scenes (SLEW_SCENES) ease over STRIP_SLEW_S, as before —
            that is a TRANSITION softness, not motion smoothing;
          · every other animated scene now gets strip_motion_slew_s instead of a hard snap.
            The workers tick at 40Hz; the scene loop that decides what to show measures 4Hz on
            the router, so a snap means the eye sees four discrete steps a second. Interpolating
            between them happens in the worker process, on a core with headroom, and costs the
            render nothing. See STRIP_MOTION_SLEW_S;
          · the ones that must land hard, which is now an explicit list rather than a side
            effect. Strobe is a square wave and any slew turns its edges into ramps. Checkers
            flashes on the beat and wants the beat sharp.

        The old rule said EVERY sawtooth scene snaps, because "a sawtooth scene authors its own
        per-frame envelope". That was right when a frame was 25ms. At 232ms per frame the
        envelope is a staircase, and smoothing it is the whole point — so split and disco come
        off that list and only checkers stays.

        Hold/preview (`instant`) snaps regardless, so a held-colour preview lands immediately.
        strip_motion_slew_s = 0 restores the previous behaviour exactly.
        """
        if instant or name in self.SNAP_SCENES:
            return 0.0
        if name in self.SLEW_SCENES:
            return self.STRIP_SLEW_S
        return self.strip_motion_slew_s

    def set_speed_controls(self, target_fps=None, motion_slew_s=None, strip_recipes=None,
                           beat_edge_snap=None, strip_flush_hz=None):
        """Live-tune the animation frame rate and the strip motion slew.

        (CPU/sim only — neither affects the bulb wire rate.) motion_slew_s is pushed to the
        workers immediately rather than at the next scene switch, because its whole point is to
        be dialled in by eye against a scene that is already running."""
        if target_fps is not None:
            self.target_fps = min(self.FPS_MAX, max(self.FPS_MIN, float(target_fps)))
        if strip_flush_hz is not None:
            # Read fresh by the flush loop (and pushed to the workers in _strip_worker_cfg), so
            # this takes effect on the very next tick — it is meant to be dialled by eye against
            # a scene that is already running, exactly like motion_slew_s below.
            self.strip_flush_hz = min(self.STRIP_FLUSH_HZ_MAX,
                                      max(self.STRIP_FLUSH_HZ_MIN, float(strip_flush_hz)))
            self._strip_cfg_dirty = True
        if motion_slew_s is not None:
            self.strip_motion_slew_s = min(2.0, max(0.0, float(motion_slew_s)))
            # Only re-aim scenes that are actually on the motion slew. A SLEW_SCENES transition
            # (0.5s) or a deliberate snap (strobe, checkers) must not be overwritten mid-scene.
            want = self._scene_slew_s(self.current, self._instant)
            if want != self._strip_slew_s:
                self._strip_slew_s = want
                if self._strip_bus is not None:
                    self._strip_bus.set_ctl_all(slew_s=want)
        if strip_recipes is not None:
            self.strip_recipes_enabled = bool(strip_recipes)
            if not self.strip_recipes_enabled:
                self._desc_clear_all()     # see _desc_live — leaving them live would fight
        if beat_edge_snap is not None:
            # No scrub needed on the way off, unlike recipes: this only changes how long a loop
            # sleeps, so the next frame simply paces the old way. The stamp is cleared so the
            # first reading after a flip is this mode's, not the previous one's.
            self.beat_edge_snap = bool(beat_edge_snap)
            self._scene_beat_off_t = 0.0
            self._scene_beat_off_max = 0.0
        return (self.target_fps, self.strip_motion_slew_s, self.strip_recipes_enabled,
                self.beat_edge_snap, self.strip_flush_hz)

    def _two_rows(self):
        """Whether the stage is exactly a 2-row (front/back) layout. Driven by the explicit,
        persisted row_layout (not a light-count guess) so a 1×8 reads as a single row — left/right/
        center run along the one row and there is no bogus front/back split. False for 3–4 rows
        (those take the _multi_row grid paths)."""
        return self.row_layout == 2 and self._n_geom() >= 2

    # ── (row, col) grid model (R ≥ 3) ───────────────────────────────────────────
    # R ≤ 2 keeps the historical n//2 front/back split untouched — the byte-for-byte safety
    # contract for the proven rigs. The helpers below add named-row, column-aligned geometry so a
    # 3–4-row stage can run real depth/diagonal/2D waves.

    def _multi_row(self):
        """3- or 4-row stage → use the generalized grid paths."""
        return self.row_layout >= 3 and self._n_geom() >= 3

    def _row_slots(self):
        """Named row slots present, ordered back → front (see SLOT_*). 3-row is 4-row with one
        outer row dropped, chosen by row_variant ('audience' keeps the front row, 'background'
        the back row). A slot name can repeat (the aud2/bg2 4-row maps): callers match rows by
        name, so both rows of a pair count."""
        R = self.row_layout
        if R <= 1:
            return [SLOT_STAGE_FRONT]
        if R == 2:
            return [SLOT_STAGE_BACK, SLOT_STAGE_FRONT]
        if R == 3:
            if self.row_variant in ('background', 'bg2'):
                return [SLOT_BACKGROUND, SLOT_STAGE_BACK, SLOT_STAGE_FRONT]
            return [SLOT_STAGE_BACK, SLOT_STAGE_FRONT, SLOT_AUDIENCE]
        # 4 rows: one of each, or two audience / two background rows (see ROW_VARIANTS).
        if self.row_variant == 'aud2':
            return [SLOT_STAGE_BACK, SLOT_STAGE_FRONT, SLOT_AUDIENCE, SLOT_AUDIENCE]
        if self.row_variant == 'bg2':
            return [SLOT_BACKGROUND, SLOT_BACKGROUND, SLOT_STAGE_BACK, SLOT_STAGE_FRONT]
        return [SLOT_BACKGROUND, SLOT_STAGE_BACK, SLOT_STAGE_FRONT, SLOT_AUDIENCE]

    def _cols(self):
        """Columns per row for the R×C grid. A stored grid_cols is honored ONLY if it's wide enough
        to hold every light (grid_cols × R ≥ n); otherwise it's stale/too-small (e.g. persisted from
        a smaller rig) and would orphan most lights into no row — so fall back to the minimum that
        fits, ceil(n / R). This keeps an intentionally-wide grid (4×25 with trailing nulls) while
        never collapsing a grown rig down to a sliver."""
        R = max(1, self.row_layout)
        need = -(-self._n_geom() // R)   # ceil(n / R) — min cols to fit all lights
        if self.grid_cols and self.grid_cols >= need:
            return self.grid_cols
        return max(1, need)

    def _rows(self):
        """Active rows as lists of global light indices, back → front, row-major by column. R ≤ 2
        reproduces the historical split exactly (back = [0, n//2), front = [n//2, n))."""
        n = self._n_geom()
        if not self._multi_row():
            if not self._two_rows():
                return [list(range(n))]
            return [list(range(0, n // 2)), list(range(n // 2, n))]
        C = self._cols()
        return [list(range(r * C, min((r + 1) * C, n))) for r in range(self.row_layout)]

    def _resolve_disabled_rows(self):
        """(Re)compute which stage indices are frozen from the persisted `disabled_rows` (a set of
        row indices into _rows()'s back→front order). Call after mapping/row-layout changes and on
        load, same pattern as _resolve_seg_counts. A stale row index (row layout shrank since the
        row was disabled) is simply ignored rather than erroring."""
        s = load_settings()
        self._disabled_rows = {int(r) for r in s.get("disabled_rows", [])}
        rows = self._rows()
        indices = set()
        for r in self._disabled_rows:
            if 0 <= r < len(rows):
                indices.update(rows[r])
        self._disabled_row_indices = indices
        self._disabled_row_ips = {self.light_map[i] for i in indices
                                   if i < len(self.light_map) and self.light_map[i] is not None}

    def _resolve_disabled_skus(self):
        """(Re)compute which currently-mapped stage indices belong to a SKU the Devices panel
        has excluded (sku_whitelist) — same live-freeze treatment as _resolve_disabled_rows, so
        unchecking a device type in Devices actually stops commands to it, not just future
        discovery. Reuses _last_scan_devices (ip->sku), already used elsewhere for light_map SKU
        lookups (e.g. per-segment resolution)."""
        whitelist = load_settings().get('sku_whitelist', [])
        indices = set()
        if whitelist:
            for i, ip in enumerate(self.light_map):
                if (ip is not None and ip not in sw._AIR_IPS and not is_dmx(ip)
                        and _last_scan_devices.get(ip, "") not in whitelist):
                    indices.add(i)
        self._disabled_sku_indices = indices
        self._disabled_sku_ips = {self.light_map[i] for i in indices}

    # ── Strips as spatial grid extensions ───────────────────────────────────────
    # The segment count (device_segments) is the single source of truth: an index whose device
    # has >1 segment is in _strip_indices and extends the grid by N render points. A strip on a
    # MIDDLE row extends HORIZONTALLY (lengthens that row); a strip on the top/bottom rows
    # (Audience/Background) extends VERTICALLY, adding a Y/depth dimension the 4-row cap can't
    # reach. Segment 1 sits on the mapped cell; 2..N march outward along that axis (direction
    # flippable + persisted). The user still sees ONE cell — the points are under the hood.

    def _resolve_seg_counts(self):
        """(Re)compute each mapped index's segment count from its SKU and refresh the strip set.
        Called after mapping and after scans. Defaults to a flood (1) for anything unrecognized.

        Every strip is always driven per-segment now (Single Light mode — forcing a strip's SKU
        to report 1 segment and be driven as one whole-device color — was removed 2026-09)."""
        s = load_settings()
        # PER-SEGMENT PLACEMENT IS RETIRED (2026-09-10, user request: "get rid of the strip
        # checkbox... make it always a strip"). It let a strip's segments be placed individually
        # instead of marching outward as one continuous fixture. There is no longer any way to
        # turn it on: the Devices panel's "Strip" checkbox is gone, /settings neither reads nor
        # writes sku_per_segment, and this is hardcoded empty so a value left in an old
        # settings.json can't silently keep a strip in the retired mode.
        #
        # The downstream plumbing (_dev_seg_placement, _seg_placements, _comet_strip_indices'
        # per-segment branch, _apply_per_segment_toggle_to_mapping) is left in place rather than
        # surgically removed — it threads through mapping, _build_slots and the map overlay, and
        # unreachable code is a smaller risk here than a wide refactor of the slot table. It is
        # dead as long as this set stays empty.
        self._per_segment_skus = set()
        self._seg_placements = {ip: list(cells)
                                for ip, cells in (s.get("seg_placements", {}) or {}).items()}
        # ip -> {0-based segment indices "don't use this light" excluded} — those cells in
        # _seg_placements are backfilled aliases of a real segment, never to be driven live.
        self._seg_disabled = {ip: set(idxs)
                              for ip, idxs in (s.get("seg_disabled", {}) or {}).items()}
        self._bulb_string_skus = set(s.get("sku_bulb_string", []))
        # A light that misses a scan is still the same device. Without this, a strip that was
        # off the air for the boot scan came up with SKU "" and was driven as a bulb (colorwc),
        # which freezes it — rope #19, 2026-09-15.
        #
        # Keyed by the Govee hardware serial, NOT by IP: an address is a DHCP lease, not an
        # identity. On a cold power-on the router's lease table (it lives in /tmp) is gone and
        # lights come back on new addresses — 3 of 14 did on 2026-09-16. An ip-keyed cache knows
        # nothing about the rope at its NEW address, so it was filed as a bulb and took colorwc
        # (the frozen-rope failure again, by a different door); and its stale entry never expired,
        # so whatever device DHCP handed that address to next inherited the rope's SKU and would
        # be driven as a 15-segment strip — the guest-light case.
        #
        # ip_skus is kept only to carry a light that was mapped before device ids were recorded.
        # Both maps are rebuilt from the live map each pass, so no entry outlives its device.
        saved_skus = dict(s.get("ip_skus", {}) or {})
        saved_id_skus = dict(s.get("id_skus", {}) or {})
        dev_ids = s.get("device_id_map", {}) or {}
        counts, strips, bulb_string_idx, known_skus, known_id_skus = \
            self._compute_seg_counts(s)
        # Forget every serial that is no longer mapped: a device that leaves the rig takes its
        # remembered type with it rather than lying in wait for a future address collision.
        live_ids = {(_last_scan_ids.get(ip) or dev_ids.get(str(idx)) or "")
                    for idx, ip in enumerate(self.light_map) if ip is not None} - {""}
        known_id_skus = {d: sk for d, sk in known_id_skus.items() if d in live_ids}
        # sw._SIM_IPS rather than _sim_devices: sim_devices() resolves BEFORE it sets that flag,
        # and a simulated rig must never write its fake 10.99.0.x map into settings.json.
        if (known_skus != saved_skus or known_id_skus != saved_id_skus) \
                and not getattr(self, "_sim_devices", False) \
                and not ((sw._SIM_IPS | sw._AIR_IPS) & set(known_skus)):
            save_settings_keys(ip_skus=known_skus, id_skus=known_id_skus)
        # Kept to spot a strip whose segment COUNT changed under it (below) — a strip that is
        # still a strip, so `promoted` will never see it.
        prev_counts = dict(getattr(self, "_seg_counts", None) or {})
        self._seg_counts = counts
        self._ip_sku = known_skus
        self._resolve_strip_looks(s)
        self._strip_indices = strips
        self._bulb_string_indices = bulb_string_idx
        strip_ips = {self.light_map[i] for i in strips}
        bulb_ips = {ip for ip in self.light_map if ip is not None} - strip_ips
        promoted = strip_ips & getattr(self, "_prev_bulb_ips", set())
        self._prev_bulb_ips = bulb_ips
        if getattr(self, "real", None) is not None:
            self.real.strip_ips = frozenset(strip_ips)
            # A bulb that turns out to be a strip may already have been sent a colorwc, which
            # knocks it out of streaming. Forget it in the bulb driver and redo the razer
            # activation so it streams again without a restart.
            for ip in {p for p in promoted if not is_dmx(p)}:
                self.real.forget(ip)
                self.strips.rearm(ip)
                self._strip_worker_rearm(ip)
                _diag_record("REARM", f"{ip} reclassified bulb->strip")
                print(f"[Strips] {ip} reclassified bulb->strip — re-arming")
            # A strip whose SEGMENT COUNT changed is armed for the wrong device. The razer
            # packet declares len(colors), and activation is sent ONCE per arming and never
            # mid-stream by design (a redundant razer-ON visibly re-inits some SKUs — see
            # StripDriver.frame). So when the count moves, the firmware keeps the cell count it
            # was woken with while we start sending frames of a different length: observed
            # 2026-09-16 as the H619Z going unresponsive the moment its count was hand-edited
            # in the Devices panel, with frames still leaving the Pi and the light pinging fine.
            #
            # This is exactly the promotion case one line up — the device we armed is not the
            # device we are now driving — and it needs the same answer. It cannot reuse
            # `promoted`, which only sees bulb->strip: a strip that stays a strip is in neither
            # set. Gated on an ACTUAL change so a routine re-resolve (every scan) can't blink
            # every strip on the rig; re-arming costs one visible re-init, which is the right
            # price exactly once, when the number in the box moves.
            for idx in strips:
                ip = self.light_map[idx]
                if ip is None or ip in promoted or is_dmx(ip):
                    continue
                was = prev_counts.get(idx)
                if was is None or was == counts[idx]:
                    continue
                self.strips.rearm(ip)
                self._strip_worker_rearm(ip)
                _diag_record("REARM", f"{ip} segments {was}->{counts[idx]}")
                print(f"[Strips] {ip} segments {was} -> {counts[idx]} — re-arming")
        # Per-segment ("Strip" unchecked) devices are still multi-slot hardware (stay in
        # _strip_indices for addressing/output purposes above), but each of their segments is
        # user-placed at its own independent stage position — so scene ANIMATION should treat
        # them like separate bulbs, not drive them as one continuous strip with an order-based
        # comet/chase running end-to-end across segment index 1..N regardless of where each
        # segment actually sits. _comet_strip_indices is the subset that should still get the
        # "one continuous fixture" comet/blob treatment; per-segment devices are excluded so
        # scenes fall through to their normal per-slot/position-based bulb logic instead.
        self._comet_strip_indices = {i for i in strips
                                      if _last_scan_devices.get(self.light_map[i], "")
                                      not in self._per_segment_skus}
        self._build_slots()
        self._resolve_device_delays()
        self._resolve_disabled_rows()   # light_map/row_layout may have just changed underneath it
        self._resolve_disabled_skus()   # ditto for SKU whitelist vs. light_map contents

    def _compute_seg_counts(self, s):
        """The segment count and strip/bulb split _resolve_seg_counts would apply, WITHOUT
        applying it -- so a thread other than the scene's can tell whether the slot table is
        about to change shape before it touches it. See _resolve_seg_counts_live.
        Returns (counts, strips, bulb_string_idx, known_skus, known_id_skus)."""
        counts, strips, bulb_string_idx = {}, set(), set()
        bulb_string_skus = set(s.get("sku_bulb_string", []))
        saved_skus = dict(s.get("ip_skus", {}) or {})
        saved_id_skus = dict(s.get("id_skus", {}) or {})
        dev_ids = s.get("device_id_map", {}) or {}
        known_skus, known_id_skus = {}, dict(saved_id_skus)
        for idx, ip in enumerate(self.light_map):
            if ip is None:
                continue
            if is_dmx(ip):
                # A DMX fixture is one colour; never a strip, never cached. Except the fog machine:
                # its two halves are a 2-segment strip to the scenes (_wired_strip_tick sends it).
                counts[idx] = 1
                if dmx_output().is_fog(dmx_start(ip)):
                    counts[idx] = len(DmxOutput.FOG_RGB)
                    strips.add(idx)
                continue
            # This session's scan is the freshest truth; the id saved at mapping time survives a
            # scan the light slept through, which is exactly when this cache has to work.
            dev_id = _last_scan_ids.get(ip) or dev_ids.get(str(idx)) or ""
            sku = _last_scan_devices.get(ip, "")
            if not sku:
                # No ip fallback once we know the serial — that is what let a retired address
                # speak for a device that no longer holds it.
                sku = known_id_skus.get(dev_id, "") if dev_id else saved_skus.get(ip, "")
            if sku:
                known_skus[ip] = sku
                if dev_id:
                    known_id_skus[dev_id] = sku
            n = device_segments(sku)
            counts[idx] = n
            if n > 1:
                strips.add(idx)
                if sku in bulb_string_skus:
                    bulb_string_idx.add(idx)
        return counts, strips, bulb_string_idx, known_skus, known_id_skus

    _dim_off_ips, _seg_partial, _outgoing_name = frozenset(), {}, None      # until resolved

    def _resolve_strip_looks(self, s=None):
        """Devices' two per-type strip settings (2026-12-27), by address:
        sku_dim_off   types that go fully dark in Dim, so the band's return is a surprise. Dim is also
                      where Auto Dim goes. -> _dim_off_ips, used by _strip_dark_now
        sku_partial   {type: {"on", "from", "to"}}: those pieces (1-based, both ends included) stay dark
                      in every scene, for filming. -> _seg_partial, used by _segs_dark"""
        s = load_settings() if s is None else s
        skus = getattr(self, "_ip_sku", None) or {}
        off = s.get("sku_dim_off")
        off = set(off) if isinstance(off, list) else set()
        part = s.get("sku_partial")
        part = part if isinstance(part, dict) else {}
        self._dim_off_ips = frozenset(ip for ip, sku in skus.items() if sku in off)
        out = {}
        for ip, sku in skus.items():
            p = part.get(sku)
            if isinstance(p, dict) and p.get("on") and p.get("from") and p.get("to"):
                out[ip] = frozenset(range(int(p["from"]) - 1, int(p["to"])))
        self._seg_partial = out
        self._strip_cfg_dirty = True            # the strip workers hold a copy

    def set_strip_looks(self, dim=None, partial=None):
        """Devices: {type: on in Dim}, {type: {"on", "from", "to"}}. Saved, and live at once."""
        def num(v):
            try:
                return max(1, min(SEG_MAX, int(v)))
            except (TypeError, ValueError):
                return None

        def merge(data):
            if isinstance(dim, dict):
                off = set(data.get("sku_dim_off") or [])
                for k, on in dim.items():
                    (off.discard if on else off.add)(str(k))
                data["sku_dim_off"] = sorted(off)
            if isinstance(partial, dict):
                all_ = dict(data.get("sku_partial") or {})
                for k, p in partial.items():
                    if isinstance(p, dict):
                        a, b = num(p.get("from")), num(p.get("to"))
                        if a and b and a > b:
                            a, b = b, a
                        all_[str(k)] = {"on": bool(p.get("on")), "from": a, "to": b}
                data["sku_partial"] = all_
        mutate_settings(merge)
        was = getattr(self, "_dim_off_ips", frozenset())
        self._resolve_strip_looks()
        if self.current == "dim" and self.real is not None:
            for ip in was ^ self._dim_off_ips:          # Dim is a still picture: nothing else repaints it
                r, g, b, on, _ = self._bri_apply(*self._dim_rgb(*self.live_color), True, strip=True)
                self._strip_fill(ip, r, g, b, on)

    def _strip_dark_now(self, ip):
        """Is this strip one that is fully dark in Dim, and is the scene writing to it Dim? (Dim's own last
        writes, while the next scene takes over, count as Dim's.) Never while lights are being placed."""
        if ip not in self._dim_off_ips or self._mapping_active or self._remap_active:
            return False
        name = self.current
        if getattr(self._tls, "gen", -1) == self._outgoing_gen and time.monotonic() < self._outgoing_deadline:
            name = self._outgoing_name
        return name == "dim"

    def _segs_dark(self, ip):
        """0-based pieces of this strip held black on the wire: cells no light sits on, and Partial's."""
        a, b = self._seg_disabled.get(ip), self._seg_partial.get(ip)
        return (set(a or ()) | b) if b else a

    def _resolve_seg_counts_live(self):
        """_resolve_seg_counts for callers that are NOT the scene's own thread (the health
        monitor, the cloud SKU lookup, an HTTP settings edit, a light moving address).

        A running scene reads the slot table it started with; rebuilding it to a different
        shape underneath indexes past the end (the 2026-09-25 IndexError class). When the
        layout would change, stop the scene first and start it again after -- the air test's
        pattern (_air_relayout). When it would not (the usual case: a routine re-resolve after a
        scan), just resolve: nothing a scene holds goes stale."""
        with self._scene_lock:
            counts = self._compute_seg_counts(load_settings())[0]
            same = (counts == (getattr(self, "_seg_counts", None) or {}))
            if same or not getattr(self, "current", None):
                self._resolve_seg_counts()
                return
            self._kill()
            self._gen += 1        # anything the stopped thread still writes is now stale
            try:
                self._resolve_seg_counts()
            finally:
                if self.current:
                    self._set_scene_locked(self.current, instant=True, reason="relayout")

    DEVICE_DELAY_DEFAULT_STRIP_S = 0.1   # multi-segment strips react faster than bulbs by default
    _pulse_strip_lag = 0.0   # class default so a pulse can never precede _resolve_device_delays

    def _resolve_device_delays(self):
        """(Re)compute each mapped device's output delay: DEVICE_DELAY_DEFAULT_STRIP_S for
        multi-segment strips (they react faster than bulbs), else 0 (no queue, no added latency)."""
        dev_delay, strip_delay = {}, {}
        for idx, ip in enumerate(self.light_map):
            if ip is None:
                continue
            delay = self.DEVICE_DELAY_DEFAULT_STRIP_S if idx in self._strip_indices else 0.0
            dev_delay[idx] = delay
            if idx in self._strip_indices:
                strip_delay[ip] = delay
        self._dev_delay = dev_delay
        self._strip_delay = strip_delay
        # Beat Light's strip lag (see _set_pulse_blend). Scalar, not per-ip: pulse_blend is one
        # attribute on the single shared StripDriver, so a per-strip lag isn't expressible —
        # every strip shares the same default delay today, so the max is exact in practice.
        self._pulse_strip_lag = max(strip_delay.values(), default=0.0)
        self._bulb_delay_buf = {k: v for k, v in self._bulb_delay_buf.items() if k in dev_delay}

    # ── Slot space: the expanded render array ────────────────────────────────────
    # The grid scenes iterate is the SLOT array: a flood is ONE slot at its cell; an N-segment
    # strip is N slots at explicit (x, y) marching outward (via _strip_coords). The browser
    # `virtual` driver and /state stay DEVICE-sized (one square per device — what the user sees);
    # the strip's segments live only in the slot array + the strip output buffer. With no strip
    # present the slot array is 1:1 with devices, so every device-space helper and the no-strip
    # render path are byte-for-byte unchanged.

    def _dev_seg_placement(self, dev, ip, n):
        """The user-placed (x,y) list for a per-segment ("Strip" unchecked) device, or None if this
        device isn't per-segment / has no valid placement. Valid = its SKU is in sku_per_segment and
        _seg_placements[ip] has exactly N cells. Segment 1 sits on the device's own light_map cell."""
        if ip is None or n <= 1:
            return None
        if _last_scan_devices.get(ip, "") not in self._per_segment_skus:
            return None
        cells = self._seg_placements.get(ip)
        if not cells or len(cells) != n:
            return None
        return [self._cell(c) for c in cells]

    def _segment_occupied_cells(self):
        """Every grid cell consumed by a per-segment device's segments (incl. segment 1's own cell).
        light_map only holds the device once (at segment 1); segments 2..N live at these extra cells,
        which mapping must treat as occupied and /state must not report as empty."""
        cells = set()
        for dev, ip in enumerate(self.light_map):
            if ip is None or self._seg_counts.get(dev, 1) <= 1:
                continue   # skip a device with only 1 segment (a bulb, or a non-strip SKU)
            placement = self._seg_placements.get(ip)
            if placement and _last_scan_devices.get(ip, "") in self._per_segment_skus:
                cells.update(placement)
        return cells

    def _segment_lights_state(self):
        """Per-cell colors for per-segment ("Strip" unchecked) devices, so the UI can draw each
        segment as its own circle showing its own live color. { cell_idx(str): {r,g,b,on} } sourced
        from the strip output buffer (_strip_buf[ip], per-segment (r,g,b))."""
        out = {}
        desc_live = self._desc_live
        with self._strip_lock:
            bufs = {ip: list(buf) for ip, buf in self._strip_buf.items()}
        for dev, ip in enumerate(self.light_map):
            if ip is None or self._seg_counts.get(dev, 1) <= 1:
                continue   # skip a device with only 1 segment (a bulb, or a non-strip SKU)
            placement = self._seg_placements.get(ip)
            if not placement or _last_scan_devices.get(ip, "") not in self._per_segment_skus:
                continue
            buf = bufs.get(ip)
            for k, cell in enumerate(placement):
                col = buf[k] if (buf and k < len(buf) and buf[k] is not None) else (0, 0, 0)
                # A described segment is drawn by a worker, so _strip_buf is not tracking it —
                # re-evaluate the recipe instead of showing a frozen colour (see _desc_ui_color).
                if desc_live:
                    live = self._desc_ui_color(ip, k + 1)
                    if live is not None:
                        col = live
                r, g, b = col
                out[str(cell)] = {"r": r, "g": g, "b": b, "on": bool(r or g or b)}
        return out

    def _strip_square_colors(self):
        """Full per-segment color list for grid-extension ("Strip" checked, single-square) devices,
        so the UI can paint the square as a blur of its N segments instead of one flat color.
        { dev_idx(str): [[r,g,b], ...] } sourced from the same _strip_buf the physical strip gets."""
        out = {}
        desc_live = self._desc_live
        with self._strip_lock:
            bufs = {ip: list(buf) for ip, buf in self._strip_buf.items()}
        # The air load test's fakes are included: the UI draws them in their own TEST STRIPS
        # block under the stage (see /state "air_strips"), not in the grid.
        for dev in self._strip_indices:
            ip = self.light_map[dev] if dev < len(self.light_map) else None
            if ip is None or self._seg_counts.get(dev, 1) <= 1:
                continue
            placement = self._seg_placements.get(ip)
            if placement and _last_scan_devices.get(ip, "") in self._per_segment_skus:
                continue   # per-segment devices already get individual circles
            buf = bufs.get(ip)
            if not buf:
                continue
            # Spatial order, not wire order: _strip_buf is indexed by PHYSICAL segment, so on a
            # flipped strip a straight dump paints the UI square's blur running the opposite way
            # to the real stage. Walk the device's slots (already spatial) and pull each one's own
            # segment out of the buffer instead.
            segs = [self._slots[s][1] for s in self._dev_slot_list(dev)]
            row = []
            for sg in segs:
                # Described segments are drawn by a worker and are not in _strip_buf; see the
                # note in _segment_lights_state.
                live = self._desc_ui_color(ip, sg) if desc_live else None
                if live is not None:
                    row.append(list(live))
                elif 0 < sg <= len(buf) and buf[sg - 1] is not None:
                    row.append(list(buf[sg - 1]))
                else:
                    row.append([0, 0, 0])
            out[str(dev)] = row
        return out

    def _rig_map(self):
        """What the rig IS — the shape of the map, not the state of the lights.

        /state has always published `lights` (a live colour per device), so the only answer it
        could give to "what is out there" was a COUNT, and a count is not a configuration:
        4 strips of 15 plus 8 bulbs and 12 loose bulbs both read as 12. That made a real
        difference (a device dropping out of the map, a strip's segment count changing) look
        identical to a cosmetic one, and it is the reason a 16 -> 12 change sat on a watch list
        instead of being read straight off the endpoint.

        `spec` is deliberately in --sim syntax ("4x15,8x1"), so the live rig's shape can be
        pasted into `python3 stage_lighting.py --sim <spec>` and simulated exactly.

        CONFIGURATION ONLY — nothing here changes between remaps, which is what lets it be
        cached against _map_gen. Live state stays where it already is: `offline` for what is
        currently unreachable, `lights`/`strip_colors` for colour, `signal` for radio health.
        Device IPs are deliberately left out; /state does not publish them today and this is
        not the place to start.
        """
        gen, cached = self._rig_map_cache
        if gen == self._map_gen and cached is not None:
            return cached

        devices, shapes = [], {}
        n_strips = n_bulbs = n_segments = n_heads = n_pars = 0
        dmx = dmx_output()
        for dev, ip in enumerate(self.light_map):
            if ip is None:
                continue
            n = self._seg_counts.get(dev, 1)
            col, row, cols, rows = self._grid_pos(dev)
            sku = _last_scan_devices.get(ip, "")
            # A DMX fixture is a moving head or a par, not a bulb (the mic picker and Map read
            # `kind` for their labels).
            kind = "strip" if n > 1 else "bulb"
            if is_dmx(ip) and n == 1:
                st_ = dmx_start(ip)
                kind = ("head" if dmx.is_head(st_) else "laser" if dmx.is_scorp(st_)
                        else "par")
            entry = {"idx": dev, "col": col, "row": row,
                     "kind": kind, "segments": n, "sku": sku}
            if n > 1:
                axis, direction = self._strip_arrow(dev)
                entry["axis"] = axis
                entry["direction"] = direction
                entry["flipped"] = self._strip_flipped(dev)
                placement = self._seg_placements.get(ip)
                if placement and sku in self._per_segment_skus:
                    # Per-segment strip: the operator placed each segment on its own cell, so
                    # the strip occupies N cells rather than extending from one.
                    entry["per_segment"] = True
                    entry["cells"] = list(placement)
                else:
                    entry["per_segment"] = False
                n_strips += 1
                n_segments += n
            elif kind == "head":
                n_heads += 1
            elif kind == "par":
                n_pars += 1
            else:
                n_bulbs += 1
            shapes[n] = shapes.get(n, 0) + 1
            devices.append(entry)

        # "4x15,8x1" — widest device first, which is how a rig is described out loud.
        spec = ",".join("%dx%d" % (cnt, seg)
                        for seg, cnt in sorted(shapes.items(), key=lambda kv: -kv[0]))
        _, _, cols, rows = self._grid_pos(0)
        out = {
            "gen": self._map_gen,
            "spec": spec,
            # cols/rows are EFFECTIVE (what the grid actually is right now);
            # cols_configured is the persisted override, 0 meaning "derive from the count".
            "grid": {"cols": cols, "rows": rows,
                     "layout": self.row_layout, "variant": self.row_variant,
                     "cols_configured": self.grid_cols},
            "counts": {"devices": len(devices), "strips": n_strips, "bulbs": n_bulbs,
                       "heads": n_heads, "pars": n_pars,
                       "segments": n_segments, "slots": len(self._slots),
                       "cells": len(self.light_map),
                       "empty": len(self.light_map) - len(devices)},
            "devices": devices,
        }
        self._rig_map_cache = (self._map_gen, out)
        return out

    def _build_slots(self):
        """Build the slot table from the current light_map + resolved segment counts. Each slot is
        (device_idx, seg) where seg=0 is a flood and seg∈[1..N] a strip segment; _slot_xy holds the
        matching (x, y). Also caches per-strip segment count (_strip_n, keyed by IP) and each
        device's anchor slot (the seg-1 slot whose color mirrors to the UI square)."""
        slots, xy, anchor, strip_n = [], [], {}, {}
        per_seg_cell_slot, per_seg_dev_cells, seg_pos = {}, {}, {}
        # Where every cell sits along its row (see _row_x_layout): grid-extension strips take one
        # step per segment, so the layout needs their counts before anything is placed.
        ext = {}
        for dev, ip in enumerate(self.light_map):
            n = self._seg_counts.get(dev, 1)
            if (dev in self._strip_indices and n > 1 and ip is not None
                    and self._dev_seg_placement(dev, ip, n) is None):
                ext[dev] = n
        self._row_x = self._row_x_layout(ext)
        for dev, ip in enumerate(self.light_map):
            n = self._seg_counts.get(dev, 1)
            if dev in self._strip_indices and n > 1 and ip is not None:
                # Per-segment ("Strip" unchecked): each segment's cell is user-chosen. Otherwise the
                # strip is a grid-extension square marching outward from its mapped cell.
                placed = self._dev_seg_placement(dev, ip, n)
                coords = placed if placed is not None else self._strip_coords(dev, n)
                # Which physical segment each spatial point drives. Per-segment placement is 1..N
                # by construction (the operator placed each segment individually, so there is
                # nothing to flip — and the UI hides Flip ⇄ for those); a grid-extension strip
                # takes the flip here. See _strip_seg_order.
                seg_nums = (list(range(1, n + 1)) if placed is not None
                            else self._strip_seg_order(dev, n))
                strip_n[ip] = n
                # The INNER end (the side facing the middle of the stage): a grid-extension strip's
                # anchor (the segment the UI square mirrors) and where its outward distance below
                # counts from. Positional, like _strip_arrow: a flip does not move it.
                inner_right = placed is None and self._strip_arrow(dev)[1] < 0
                anchor_k = n - 1 if inner_right else 0
                if placed is not None:
                    cells = self._seg_placements[ip]   # valid: _dev_seg_placement checked len == n
                    per_seg_dev_cells[dev] = list(cells)
                    for k in range(n):
                        per_seg_cell_slot[cells[k]] = len(slots) + k
                for k in range(n):
                    if k == anchor_k:
                        anchor[dev] = len(slots)
                    # Distance from the strip's INNER end (0 = the end facing the middle of the
                    # stage; k itself runs left to right). Kept separately from the segment number
                    # because a flip makes them differ, and the hold rollout and Fireworks' comets
                    # want to travel outward across the STAGE, not along the wire.
                    seg_pos[len(slots)] = (n - 1 - k) if inner_right else k
                    slots.append((dev, seg_nums[k]))
                    xy.append(coords[k])
            else:
                anchor[dev] = len(slots)
                slots.append((dev, 0))
                cx, cy = self._cell(dev)
                lay = self._row_x.get(dev)
                # The middle of its place in the row: its own column on a row with no strip.
                xy.append((int(round(lay[0] + lay[1] / 2.0)), cy) if lay is not None else (cx, cy))
        dev_lists = {}
        for s, (dev, _) in enumerate(slots):
            dev_lists.setdefault(dev, []).append(s)
        self._slots = slots
        self._slot_xy = xy
        self._dev_anchor = anchor
        self._strip_n = strip_n
        # device_idx -> [slot_idx, ...] in SPATIAL order along the strip, left to right for a
        # grid-extension strip. Equals physical segment order only when it runs right.
        self._dev_slot_lists = dev_lists
        self._slot_seg_pos = seg_pos       # strip slot_idx -> its spatial index within the device
        self._per_seg_cell_slot = per_seg_cell_slot
        self._per_seg_dev_cells = per_seg_dev_cells
        # Drop any strip that is no longer rendered per-segment (e.g. its manual sku_segments
        # override dropped to 1): the flush loop drives EVERY ip that still has a buffer, so a
        # stale buffer would keep streaming razer frames and fight the new whole-device color,
        # leaving it "stuck" in multi. Purging here + razer_exit lets the colorwc flood path take
        # over cleanly (colorwc is ignored/undefined while razer streaming is active). A device
        # coming back to strip mode re-activates and repaints fresh.
        dropped = []
        with self._strip_lock:
            for ip in [ip for ip in self._strip_buf if ip not in strip_n]:
                self._strip_buf.pop(ip, None)
                dropped.append(ip)
        # Keep the output bus's slot table in step with the map: a dropped strip must lose its
        # slot (or a worker keeps streaming its stale frame), and every current one must have a
        # slot with the right segment count before the next scene write lands.
        if self._strip_bus is not None:
            for ip in dropped:
                self._bus_detach(ip)
            for ip in list(self._strip_bus.slot_of):
                if ip not in strip_n:
                    self._bus_detach(ip)
            for ip, cnt in strip_n.items():
                self._bus_attach(ip, cnt)
        # Restart insurance: a physically multi-segment device NOT driven per-segment right now
        # (e.g. a manual sku_segments override) must not be stranded in razer mode by an earlier
        # run — the server's razer state dies with the process, the strip's doesn't. razer_exit is
        # one harmless UDP
        # packet, so sweep every such ip on each rebuild, not just the freshly-dropped ones.
        if self.real:
            for idx, ip in enumerate(self.light_map):
                if ip is None or ip in strip_n:
                    continue
                if device_segments(_last_scan_devices.get(ip, "")) > 1:
                    self._strips_razer_exit(ip)
                    if ip not in dropped:
                        continue
                    self.strips.invalidate(ip)
                    # Snap the just-dropped strip to a whole-device color right now, so it can't
                    # freeze on its last frame if the running scene doesn't repaint that cell
                    # immediately. The next flood frame (GoveeDriver colorwc) refines it.
                    r, g, b = self.live_color
                    self.strips.fill(ip, r, g, b, on=True, force=True)
        # Last, and unconditionally: everything above may have changed the rig's shape, and
        # _rig_map() serves a cached description until this moves.
        self._map_gen += 1

    def _n_slots(self):
        # Falls back to device space before the slot table is first built (e.g. the pre-map idle
        # animation on the virtual grid), so a scene always has cells to paint.
        return len(self._slots) if self._slots else self._n()

    def _cell_slot(self, slot):
        """The (x, y) grid coordinate of a render slot (slot space). Mirrors _cell for floods."""
        return self._slot_xy[slot] if slot < len(self._slot_xy) else self._cell(slot)
