class _EngineStripsFieldMixin:
    def _field_extents(self):
        """(min_x, min_y, max_x, max_y, max_d, span_x) over every slot cell — the normalization
        span a continuous-field scene samples across, so floods + strip segments share one field.
        With no strip this is just the flood grid's extents."""
        pts = self._slot_xy or [(0, 0)]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        max_d = max((max_x - min_x) + (max_y - min_y), 1)
        return min_x, min_y, max_x, max_y, max_d, max(max_x - min_x, 1)

    def _field_u_map(self):
        """[0..1 per slot] — each slot's position along the stage diagonal, normalized over the
        FULL slot field (floods + every strip segment). The continuous spatial coordinate a field
        scene samples, in place of rank-within-row.

        Rank-within-row (`ci`, `si / n_r` off _rows_slots) is NOT a position on this rig. Interior
        columns make a strip vertical (_strip_arrow), so _rows_slots' multi-row branch buckets each
        segment into its own y — 89 pseudo-rows of 1 to 5 slots for the live map, not 4 rows. A
        slot's rank is then only its standing among whatever else happens to share that y, and it
        shifts partway down a strip every time a shorter neighbour runs out. Anything indexed by
        rank therefore jumps mid-strip. Sampling here instead is continuous by construction:
        physically adjacent cells differ by 1/max_d.

        A list (slots are contiguous 0..n-1), built once per scene entry — a per-frame rebuild
        would put _field_extents' full scan in the render loop."""
        min_x, min_y, _mx, _my, max_d, _sx = self._field_extents()
        return [((x - min_x) + (y - min_y)) / float(max_d) for (x, y) in self._slot_xy]

    def _radial_map(self):
        """[0..1 per slot] — how far the slot sits from the MIDDLE OF THE STAGE, normalized over
        the FULL slot field (floods + every strip segment). 0 at the centre cell, 1 at the
        furthest. The continuous coordinate a ring / ripple / shockwave scene samples.

        Same expression _fireworks_loop already uses for its blast radius
        (`math.hypot(y - cy, x - cx) / max_d`), lifted here so a ring scene does not have to
        rebuild it and so the normalization comes off _field_extents() like _field_u_map's does.

        Why this exists rather than _row_edge_weight(si, row_len): that helper measures rank
        within a row out of _rows_slots(), which on this rig is 89 pseudo-rows of 1-5 slots (see
        _field_u_map). It returns 0.0 for a row of length 1 but can return 1.0 the moment anything
        else shares that y, so it FLIPS between the extremes wherever a neighbouring strip starts
        or ends. Measured on the live map 2026-09-21, driving Mirror's ring: a jump of 0.96 of the
        full 0..1 ring range between segments 12 and 13 of the 42-segment strip — exactly where
        the 12-segment strip runs out — and 0.79 between segments 1 and 2 of the rope and of the
        12-segment strip. Here the largest step between physically adjacent segments is 0.10, and
        it is smooth by construction.

        A list (slots are contiguous 0..n-1), built once per scene entry — the rig's shape cannot
        change mid-scene, and a per-frame rebuild would put _field_extents' full scan in the
        render loop."""
        min_x, min_y, max_x, max_y, _max_d, _span_x = self._field_extents()
        cx, cy = (min_x + max_x) / 2.0, (min_y + max_y) / 2.0
        d = [math.hypot(y - cy, x - cx) for (x, y) in self._slot_xy]
        far = max(d) if d else 0.0
        return [v / far for v in d] if far > 0 else [0.0 for _ in d]

    def _depth_weight_map(self):
        """[0..1 per slot] — how far FROM THE MIDDLE OF THE STAGE the slot's FIXTURE sits, by the
        row its device is mapped to. 0 = a middle row, 1 = the front-most or back-most row.

        Keyed on the DEVICE's grid row, not on the slot's row out of _rows_slots(). On a rig with
        vertical strips those are wildly different things: _rows_slots() gives 89 pseudo-rows, so
        _row_depth_weight() placed its centre INSIDE a strip's own run and one half of every strip
        came out "centre" while the other came out "edge". Subdivide used that weight for both its
        dim-phase brightness (a 4.6x swing, CENTER_DIM_FRAC 0.55 -> EDGE_DIM_FRAC 0.12) and its
        accent gate (`w > 0.5`), so on the live rig the coloured accents fell on segments 23-44 of
        the 45 and 20-41 of the 42s — a contiguous half — and the 12-segment strip never got one
        at all. Reported 2026-09-20 as "they are sometimes all on the left side of the strip and
        not on the right".

        A fixture is the right unit for "outer vs middle" and always was — the docstring this
        serves says "the two outermost ROWS". A whole strip now reads as one depth, so its packets
        are uniform along its length and the bulbs in the middle rows stay the steady centre.
        _row_depth_weight() itself is unchanged; other callers still use it."""
        R = max(1, self.row_layout)
        per_dev = {}
        for dev in range(len(self.light_map)):
            _col, row, _C, _R = self._grid_pos(dev)
            per_dev[dev] = self._row_depth_weight(row, R)
        return [per_dev.get(dev, 0.0) for (dev, _seg) in self._slots]

    def _dev_seg_slot(self, dev, seg):
        """The render slot driving PHYSICAL segment `seg` (1-based) of `dev`, or None. Position
        within _dev_slot_list is spatial order, which equals segment order only on an unflipped
        grid-extension strip — so a per-segment tap/hold must look the segment up, not index it."""
        for s in self._dev_slot_list(dev):
            if s < len(self._slots) and self._slots[s][1] == seg:
                return s
        return None

    def _dev_slot_list(self, dev):
        """Slot indices for a device in segment order. One entry for a flood; N entries (seg 1..N)
        for a strip. Fast: precomputed in _build_slots. Falls back to a direct anchor lookup."""
        lst = self._dev_slot_lists.get(dev)
        if lst is not None:
            return lst
        a = self._dev_anchor.get(dev, dev)
        return [a]

    # Effect widths are tuned on a 42-segment strip (2026-10-07: "Everything right now looks good
    # on 42, and can be scaled from there"). A strip with fewer, bigger segments gets a
    # proportionally narrower effect in segments, so it covers the same share of the light.
    STRIP_REF_SEGS = 42

    def _slot_scale(self, slot):
        """How wide an effect should be on this slot's light, relative to the 42-segment strip
        the widths were tuned on: segment count / 42 for a strip segment, 1.0 for a bulb (bulbs
        keep the tuned width, so a bulb-only rig is unchanged)."""
        if not self._slots or slot >= len(self._slots):
            return 1.0
        dev, seg = self._slots[slot]
        if seg == 0:
            return 1.0
        return len(self._dev_slot_list(dev)) / float(self.STRIP_REF_SEGS)

    def _strip_halo(self, slots, spread):
        """{slot: ((neighbour, weight), ...)} for every strip segment in `slots`: the segments
        around it on the SAME device that a one-segment effect should glow onto, and how
        strongly. Spreads a twinkle across ~3 segments, the centre strongest (2026-10-07: "more
        like 3, in which the center one is the strongest").

        Tuned on a 42-segment strip, where the reach is 1 segment and a neighbour gets `spread`.
        The reach scales with the strip (_slot_scale): a strip of fewer, bigger segments gets
        no glow, because its one segment is already as wide as the 42-segment glow; a longer
        strip reaches further, weight spread ** (distance / reach). A neighbour outside `slots`
        is left out."""
        want = set(slots)
        out = {}
        if not self._slots:
            return out
        for dev in {self._slots[s][0] for s in want if s < len(self._slots)}:
            lst = self._dev_slot_list(dev)
            if len(lst) < 2:
                continue
            reach = len(lst) / float(self.STRIP_REF_SEGS)
            k_max = int(reach + 1e-9)
            for i, s in enumerate(lst):
                if s in want:
                    out[s] = tuple((lst[j], spread ** (abs(j - i) / reach))
                                   for j in range(i - k_max, i + k_max + 1)
                                   if j != i and 0 <= j < len(lst) and lst[j] in want)
        return out

    def _live_slot_list(self):
        """Render slots that can actually light up: the device is mapped, and (for a strip
        segment) it isn't a "don't use this light" alias (_seg_disabled — the flush loop forces
        those black). The counting scenes (Disco/Sparkle) draw their update orders from THIS
        rather than every slot, so a beat-tick never lands on an empty cell or a dead segment
        and visibly changes nothing — which read as a randomly skipped beat. Pre-map (no slot
        table) falls back to device space, same as _n_slots."""
        if not self._slots:
            return list(range(self._n()))
        out = []
        for slot, (dev, seg) in enumerate(self._slots):
            ip = self.light_map[dev] if dev < len(self.light_map) else None
            if ip is None:
                continue
            if seg > 0 and (seg - 1) in self._seg_disabled.get(ip, ()):
                continue
            out.append(slot)
        return out

    def _cell_slots(self, cell):
        """Render slots that physically live at a stage CELL — the location-scene view, where a
        per-segment strip's placed cell is one independent bulb: that cell -> just its one segment
        slot (never the whole device); a device's own cell -> all its slots (a continuous strip
        still 'flies by' as one fixture); an empty cell -> nothing. Pre-map (no slot table) falls
        back to device space, where slot index == cell."""
        if not self._slots:
            return [cell]
        s = self._per_seg_cell_slot.get(cell)
        if s is not None:
            return [s]
        if self.light_map and cell < len(self.light_map) and self.light_map[cell] is not None:
            return self._dev_slot_list(cell)
        return []

    def _set_cell(self, cell, r, g, b, on=True, force=False):
        """Device-space paint that honors per-segment placement: a per-segment strip's placed cell
        routes to that one segment's render slot (so location scenes light/darken each segment by
        its own stage position, like a bulb); every other cell falls through to _set_light
        (bulbs, whole continuous strips, empty cells)."""
        s = self._per_seg_cell_slot.get(cell)
        if s is not None:
            self._set_slot(s, r, g, b, on, force=force)
            return
        self._set_light(cell, r, g, b, on, force=force)

    def _device_extents(self):
        """(min_x, min_y, max_x, max_y) from device cells only — ignores strip segment extensions.
        Used so geometry that should reflect the real stage size (explosion center, etc.) isn't
        skewed by a strip that extends far off to one side."""
        pts = [self._cell(i) for i in range(self._n_geom())
               if self.light_map and i < len(self.light_map) and self.light_map[i] is not None]
        if not pts:
            return 0, 0, 0, 0
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def _rows_slots(self):
        """The expanded grid as rows of SLOT indices for 2D scenes, split by each slot's REAL
        (x, y) — never by device order, since a per-segment strip's segments can be placed across
        both rows while sharing one device index. Multi-row → bucket by y (a horizontal strip
        lengthens its row; a vertical strip adds depth rows); 2-row → back/front by y, with a
        vertical extension folded into its nearer row so the layout stays exactly two rows;
        1-row → one row. With no strip this equals _rows() exactly (slots are 1:1 with devices),
        so the no-strip 2D look is unchanged."""
        if not self._strip_indices:
            return self._rows()
        if self._multi_row():
            buckets = {}
            for s, (x, y) in enumerate(self._slot_xy):
                buckets.setdefault(y, []).append((x, s))
            return [[s for _, s in sorted(buckets[y])] for y in sorted(buckets)]
        if self._two_rows():
            back, front = [], []
            for s, (x, y) in enumerate(self._slot_xy):
                (back if y < 0.5 else front).append((x, s))
            return [[s for _, s in sorted(back)], [s for _, s in sorted(front)]]
        return [list(range(len(self._slots)))]

    # ── Strip output buffer + flush thread ───────────────────────────────────────
    def _strip_fill(self, ip, r, g, b, on=True, resting=False):
        """Buffer a whole-device color for a strip (every segment the same) — the universal path
        for every scene that treats the strip as one coherent color. off → genuinely black: unlike
        the bulb driver's near-black-keeps-it-powered trick (there's no real power opcode either
        way — colorwc is always what's sent, see GoveeDriver._send_ip), a strip's many LEDs made
        (1,1,1) visibly glow as a line of light even though a single flood bulb at the same value
        read as off — so Off (and any other on=False write) goes to true (0,0,0) here.

        `resting` (Beat Light): this whole-device color is a DARK_REST_SCENES substitution, not
        the scene's own hero pixel, so the per-beat flash must skip it — see _bri_apply."""
        if ip is None:
            return
        if self._dim_off_ips and self._strip_dark_now(ip):
            on, resting = False, True           # (resting: Beat Light leaves it alone)
        n = self._strip_n.get(ip, 1)
        # Strip twin of _dispatch_real's crossfade arbitration: an outgoing scene's whole-strip
        # fill must leave the segments the incoming scene has already claimed alone. Measured
        # All -> Subdivide on --sim: ~240 outgoing fills over claimed segments in 2.5s.
        if (getattr(self, '_reveal_claimed', None)
                and getattr(self._tls, 'gen', -1) == self._outgoing_gen
                and time.monotonic() < self._outgoing_deadline and ip in self.light_map):
            slots = self._dev_slot_list(self.light_map.index(ip))
            if any(s in self._reveal_claimed for s in slots):
                for k, s in enumerate(slots[:n]):
                    if s not in self._reveal_claimed:
                        self._strip_write_seg(ip, k + 1, r, g, b, on, resting=resting)
                return
        col = (int(r), int(g), int(b)) if on else (0, 0, 0)
        with self._strip_lock:
            self._strip_buf[ip] = [col] * n
            self._strip_rest_buf[ip] = [resting] * n
        self._bus_write_all(ip, col, n)

    def _note_fill_raw(self, dev, r, g, b, on):
        """Mirror a whole-device write into _strip_raw_buf (PRE-window color). _set_slot keeps this
        buffer honest for per-segment scenes, but the whole-device paths (_strip_fill /
        _strip_highlight_write callers) used to skip it — so after Off or a flood, everything that
        reads it as "what the strip currently shows" (entry blends, hold rollouts, per-segment
        holds) resurrected the previous scene's pattern. Call with the same pre-window color the
        fill was derived from, right where the fill happens."""
        for slot in self._dev_slot_list(dev):
            self._strip_raw_buf[slot] = (r, g, b, on)

    def _strip_write_seg(self, ip, seg, r, g, b, on=True, resting=False):
        """Buffer one segment's color (the per-segment field path: rainbow, fireworks, …).

        Skips the write entirely when the segment is already showing this exact color AND its
        `resting` flag (Beat Light: "this is a DARK_REST_SCENES background pixel, not the
        scene's hero pixel — never boost it on a beat", see _bri_apply) is unchanged. Scenes
        repaint every slot every frame whether or not anything changed — Sparkle rewrites every
        dark segment as black on every tick by design, a static scene rewrites all of it — so
        for most scenes the majority of these calls carry no new information at all.

        Deduping against `_strip_buf`/`_strip_rest_buf` themselves rather than a side cache is
        deliberate, for the same reason: every other
        writer (_strip_fill, _strip_reset, the mapping paths) also goes through that buffer, so
        the comparison cannot go stale behind a writer that forgot to invalidate. The one place
        it could is a slot being re-attached to the bus with the buffer unchanged — hence the
        forced full repaint in _bus_attach.

        Safe with respect to the wire: a skipped write means the bus keeps the identical bytes,
        and the worker re-reads the bus every one of its own ticks regardless (bus.read in
        worker_main), so nothing downstream can tell the difference between "written again with
        the same value" and "not written".
        """
        if ip is None:
            return
        n = self._strip_n.get(ip, 1)
        if seg < 1 or seg > n:
            return
        if self._dim_off_ips and self._strip_dark_now(ip):
            on, resting = False, True
        col = (int(r), int(g), int(b)) if on else (0, 0, 0)
        _PHASE["seg_offered"] += 1
        with self._strip_lock:
            buf = self._strip_buf.get(ip)
            fresh = buf is None or len(buf) != n
            if fresh:
                buf = [(0, 0, 0)] * n
                self._strip_buf[ip] = buf
            rbuf = self._strip_rest_buf.get(ip)
            if rbuf is None or len(rbuf) != n:
                rbuf = [False] * n
                self._strip_rest_buf[ip] = rbuf
            if not fresh and buf[seg - 1] == col and rbuf[seg - 1] == resting:
                _PHASE["seg_skipped"] += 1
                return                      # unchanged — see the docstring
            buf[seg - 1] = col
            rbuf[seg - 1] = resting
        self._bus_write_seg(ip, seg, col, n)
        self._bus_write_rest(ip, seg, resting)

    def _strip_reset(self):
        """Snap every mapped strip to dark for a clean scene handoff: overwrite its buffer with black
        so the very next flush tick (≤25 ms) streams an all-dark razer frame. No colorwc, no drain —
        a razer frame replaces the previous one instantly, so there is no backlog to clear (that was
        the ptReal era). Call ONCE at a strip-driving scene's entry (not per frame)."""
        if not self.real:
            return
        reset = []
        with self._strip_lock:
            for dev in list(self._strip_indices):
                ip = self.light_map[dev] if dev < len(self.light_map) else None
                if ip is None:
                    continue
                n = self._strip_n.get(ip, 1)
                self._strip_buf[ip] = [(0, 0, 0)] * n
                self._strip_rest_buf[ip] = [False] * n
                reset.append((ip, n))
        for ip, n in reset:
            self._bus_write_all(ip, (0, 0, 0), n)

    def _slew_toward(self, ip, target, dt):
        """Ease a strip's displayed color toward `target` over ~_strip_slew_s — the soft transition for
        the abrupt all-at-once scenes (all/checkers/everywhere/location) and Update-color. Returns the
        per-segment color list to actually stream. When slew ≤ 0 (off/strobe and the self-smoothing
        animated scenes) or the segment count changed, it snaps to `target` and returns it byte-for-byte
        — exact pre-slew behavior, so identical frames still get skipped downstream. Flush-thread only
        (no lock needed); `_strip_wire` holds float precision so slow ramps don't stair-step.

        During the scene-entry window (_strip_entry_until) the entry fade wins over the scene's
        steady-state slew: _strip_wire survives scene switches, so the ease starts from the colors
        physically on the LEDs — no snapshot of the previous scene needed.

        EXCEPT for a segment still owned by a live crossfade rollout's OUTGOING generation
        (_strip_seg_outgoing) — that segment isn't "entering" anything, it's the old scene still
        mid-motion, and chasing its constantly-moving target with a ~STRIP_ENTRY_FADE_S time
        constant just makes it visibly lag behind its own animation. Those segments keep the
        scene's normal steady-state slew instead, per-segment.

        A brief STRIP_ENTRY_FROM_BLACK dim-down (_strip_dim_until/_strip_dim_target, set by
        _set_scene_locked) preempts everything else below for its short window: eases `wire`
        toward the dim target over STRIP_DIM_EASE_S instead of toward `target`, so even the
        dim-down itself is a fade, not the instant same-tick snap this used to be. Once that
        window closes, normal entry/steady-state easing (toward `target`, above) resumes exactly
        where the dim-ease left `wire` — no seam."""
        wire = self._strip_wire.get(ip)
        if wire is None or len(wire) != len(target):
            self._strip_wire[ip] = [(float(r), float(g), float(b)) for (r, g, b) in target]
            return target
        now = time.monotonic()
        dim_target = self._strip_dim_target.get(ip) if now < self._strip_dim_until else None
        if dim_target is not None and len(dim_target) == len(target):
            out = []
            alpha = min(1.0, (dt / self.STRIP_DIM_EASE_S) * 3.0)
            for i, (dr, dg, db) in enumerate(dim_target):
                cr, cg, cb = wire[i]
                cr += (dr - cr) * alpha
                cg += (dg - cg) * alpha
                cb += (db - cb) * alpha
                wire[i] = (cr, cg, cb)
                out.append((int(round(cr)), int(round(cg)), int(round(cb))))
            return out
        entry_active = now < self._strip_entry_until
        base_slew = self._strip_slew_s
        if not entry_active and base_slew <= 0:
            self._strip_wire[ip] = [(float(r), float(g), float(b)) for (r, g, b) in target]
            return target
        # Exponential ease: ~3 time-constants across `slew` ≈ a full fade in ~slew seconds, and it
        # stays smooth when the target MOVES mid-fade (the checkers 2-beat swap, a location cascade
        # revealing one segment at a time). alpha caps at 1.0 so a long dt (stall) just snaps, no overshoot.
        out = []
        for i, (tr, tg, tb) in enumerate(target):
            seg = i + 1
            if entry_active and (ip, seg) not in self._strip_seg_outgoing:
                slew = max(base_slew, self.STRIP_ENTRY_FADE_S)
            else:
                slew = base_slew
            cr, cg, cb = wire[i]
            if slew <= 0:
                cr, cg, cb = float(tr), float(tg), float(tb)
            else:
                # Plain RGB lerp, NOT the HSV shortest-arc blend used elsewhere: this runs in the
                # 40Hz flush loop for EVERY segment of every strip on EVERY tick, unconditionally
                # (not gated by scene or fade activity) — two colorsys conversions per segment here
                # measurably spiked cpu_load1 (~3 -> 18+ climbing) live on the router. RGB muddiness
                # is a much smaller visual cost than that. See [[scene-smoothness-hsv-crossfade]].
                alpha = min(1.0, (dt / slew) * 3.0)
                cr += (tr - cr) * alpha
                cg += (tg - cg) * alpha
                cb += (tb - cb) * alpha
            wire[i] = (cr, cg, cb)
            out.append((int(round(cr)), int(round(cg)), int(round(cb))))
        return out

    # ── Multi-core strip output: bus mirror + worker lifecycle ───────────────────
    # The engine keeps writing _strip_buf exactly as before — every reader (the UI's square
    # colors, mapping, the segment-state endpoints) is untouched. What changes is that each
    # write is ALSO mirrored into the shared-memory bus, which costs a byte-slice store and is
    # nothing next to the per-segment slew + packet build this moves off the main core.
    def _bus_attach(self, ip, n):
        bus = self._strip_bus
        if bus is None or is_dmx(ip):       # wired: _wired_strip_tick sends it, never a wifi worker
            return
        if bus.attach(ip, n) is None:
            # Both channels on purpose. A ceiling that is hit silently is the worst kind: the
            # strip keeps working (the in-process path never stopped existing) but at the old
            # ~20Hz, so the symptom is "some of the ropes look slower than the others" with
            # nothing in front of anyone's eyes to explain it.
            msg = ("strip bus full at %d devices — %s stays on the in-process path (slower). "
                   "Raise STRIP_MAX_DEVICES in strip_worker.py." % (STRIP_MAX_DEVICES, ip))
            _crash_log(msg)
            print("[Strips] " + msg)
            return
        if n > STRIP_MAX_SEGS:
            # StripBus.attach clamps silently, and the segments past the clamp go DARK rather
            # than wrong — see segment-count-is-not-the-cloud-number. Say so.
            msg = ("%s reports %d segments but the bus carries %d — segments %d+ will be dark. "
                   "Raise STRIP_MAX_SEGS in strip_worker.py."
                   % (ip, n, STRIP_MAX_SEGS, STRIP_MAX_SEGS + 1))
            _crash_log(msg)
            print("[Strips] " + msg)
        # Force the current buffer onto the freshly-attached slot. Slots are recycled by
        # StripBus.detach and the frame array is NOT cleared on attach, so a new tenant would
        # otherwise start life showing the previous strip's last frame — and with
        # _strip_write_seg now skipping unchanged writes, it would keep showing it until a
        # scene happened to paint that segment a different color.
        slot = bus.slot_of.get(ip)
        if slot is not None:
            with self._strip_lock:
                buf = list(self._strip_buf.get(ip) or ())
                rbuf = list(self._strip_rest_buf.get(ip) or ())
            for i, col in enumerate(buf[:min(n, STRIP_MAX_SEGS)]):
                bus.write_seg(slot, i + 1, col or (0, 0, 0))
            # Same reason as the colors above: a recycled slot would otherwise inherit the
            # previous strip's rest mask and refuse to flash segments that are now hero pixels.
            for i in range(min(n, STRIP_MAX_SEGS)):
                rest = bool(rbuf[i]) if i < len(rbuf) else False
                self._bus_rest_last[(ip, i + 1)] = rest
                bus.write_rest(slot, i + 1, rest)
        self._strip_cfg_dirty = True

    def _bus_detach(self, ip):
        bus = self._strip_bus
        if bus is None:
            return
        for key in [k for k in self._bus_outg_last if k[0] == ip]:
            del self._bus_outg_last[key]     # slot is going away; see _bus_outgoing
        for key in [k for k in self._bus_rest_last if k[0] == ip]:
            del self._bus_rest_last[key]
        slot = bus.slot_of.get(ip)
        bus.detach(ip)
        if slot is not None:
            self._worker_send_all({"forget": [slot]})
        self._strip_cfg_dirty = True

    def _worker_send(self, p, msg):
        """One control message to one worker. Returns True if it went out whole.

        Never raises into a scene thread, and never blocks one either: the pipe is non-blocking,
        so a wedged worker that has stopped reading gets its message dropped rather than
        stalling whoever is writing. Dropping is safe because everything sent here is either
        idempotent (a rearm, a forget) or re-derived and re-sent by _strip_worker_cfg_push —
        which is why that function only records a config as delivered once every worker took it.

        A partial write would corrupt the newline framing, so it counts as a failure and the
        message is re-sent whole rather than resumed."""
        if p is None or p.stdin is None:
            return False
        data = (json.dumps(msg) + "\n").encode() if msg else b"\n"
        try:
            # os.write, not p.stdin.write: the pipe is non-blocking, and Python's buffered
            # writer answers a would-block with a BlockingIOError that may have already consumed
            # part of the data. The raw syscall reports exactly how many bytes landed.
            return os.write(p.stdin.fileno(), data) == len(data)
        except (OSError, ValueError, AttributeError):
            return False

    def _worker_send_all(self, msg):
        ok = True
        for p in self._strip_worker_procs:
            ok = self._worker_send(p, msg) and ok
        return ok

    def _bus_write_all(self, ip, col, n):
        bus = self._strip_bus
        if bus is None:
            return
        slot = bus.slot_of.get(ip)
        if slot is None:
            self._bus_attach(ip, n)
            slot = bus.slot_of.get(ip)
            if slot is None:
                return
        bus.write_all(slot, col, min(n, STRIP_MAX_SEGS))

    def _bus_write_seg(self, ip, seg, col, n):
        bus = self._strip_bus
        if bus is None:
            return
        slot = bus.slot_of.get(ip)
        if slot is None:
            self._bus_attach(ip, n)
            slot = bus.slot_of.get(ip)
            if slot is None:
                return
        if 1 <= seg <= STRIP_MAX_SEGS:
            bus.write_seg(slot, seg, col)

    def _bus_write_rest(self, ip, seg, resting):
        # Mirrors _bus_outgoing's shape — written once per segment per frame, and its value
        # changes only when a DARK_REST_SCENES segment crosses in/out of "resting", so the dict
        # compare skips a ctypes store on the many frames where nothing moved.
        if self._bus_rest_last.get((ip, seg)) == resting:
            return
        self._bus_rest_last[(ip, seg)] = resting
        bus = self._strip_bus
        if bus is None:
            return
        slot = bus.slot_of.get(ip)
        if slot is not None and 1 <= seg <= STRIP_MAX_SEGS:
            bus.write_rest(slot, seg, resting)

    def _bus_outgoing(self, ip, seg, on):
        # Written once per segment per frame by _set_slot, and its value changes only when a
        # crossfade rollout starts or ends — i.e. essentially never, relative to how often it
        # is set. Cheap dict compare in place of a ctypes store.
        if self._bus_outg_last.get((ip, seg)) == on:
            return
        self._bus_outg_last[(ip, seg)] = on
        bus = self._strip_bus
        if bus is None:
            return
        slot = bus.slot_of.get(ip)
        if slot is not None and 1 <= seg <= STRIP_MAX_SEGS:
            bus.set_outgoing(slot, seg, on)

    def _strip_worker_cfg(self):
        """The slow-moving state workers need but can't derive: which ips they own, and the
        per-ip delay / bridge / disabled-segment facts that live in settings.

        Every value here has to survive json.dumps — the control channel is a pipe, not a
        pickling Queue — so the two ip SETS go over as sorted lists. Sorted, because this dict
        is also compared against the last one to decide whether a push is needed at all, and an
        unordered set would serialise differently on each rebuild and push forever."""
        bus = self._strip_bus
        suppress = (self._strip_mapping_suppress | self._disabled_row_ips
                    | self._disabled_sku_ips)
        return {
            "ips": dict(bus.slot_of),
            "delay": dict(self._strip_delay),
            "bridge": sorted(self._bridge_strip_ips),
            "disabled": {ip: sorted(self._segs_dark(ip))
                         for ip in set(self._seg_disabled) | set(self._seg_partial)},
            "suppress": sorted(suppress),
            # Simulation is a module global set by --sim or POST /sim, so a worker started
            # before (or independently of) that call would go on really transmitting to the
            # fake 10.99 addresses. Carried in the config instead of relying on launch timing.
            "sim_wire": sw._SIM_WIRE,
            "sim_ips": sorted(sw._SIM_IPS),
            # The air load test's redirect rides in the SAME message as "ips" above, so a worker
            # can never hold a fake strip's slot without also knowing where its packets go.
            "air_ips": sorted(sw._AIR_IPS),
            "air_catcher": list(sw._AIR_CATCHER) if sw._AIR_CATCHER else None,
            # The wire rate. Workers own the wire whenever they are running, so the knob has to
            # reach them or it would silently do nothing on the router (which runs 2 workers)
            # while appearing to work on a workers-off machine.
            "flush_hz": round(float(self.strip_flush_hz), 3),
        }

    def _strip_worker_cfg_push(self, force=False):
        """Push config to every worker, but only when something actually changed — this is called
        from the flush tick, so an unconditional push would be 40 serialised dicts/sec forever."""
        if self._strip_bus is None or not self._strip_worker_procs:
            return
        now = time.monotonic()
        if not (force or self._strip_cfg_dirty or now >= self._strip_cfg_next_check):
            return
        # The dirty flag catches slot changes, which we own. Everything else in here — mapping
        # suppress, per-segment disables, calibrated delays, the bridge ip set — is mutated in a
        # dozen places across mapping and settings, so rather than chase every one of them (and
        # silently miss the next one added) this also re-derives and compares a couple of times a
        # second. Cheap: these dicts have one entry per strip, and the compare is against a value
        # we already hold.
        self._strip_cfg_dirty = False
        self._strip_cfg_next_check = now + 0.5
        try:
            cfg = self._strip_worker_cfg()
        except Exception:
            # Put the flag back. Clearing it above and returning here recorded a push that was
            # never even BUILT, let alone delivered — the same "remembered as sent" failure the
            # undelivered-write path below is careful to avoid, just one step earlier. Latent
            # until 2026-09-10, when adding a field to _strip_worker_cfg made it reachable.
            self._strip_cfg_dirty = True
            return
        if not force and cfg == self._strip_cfg_last:
            return
        # Only record it as delivered if every worker actually took it. A non-blocking pipe can
        # refuse the write, and a worker left believing it owns strips it no longer owns is the
        # black-strip failure mode all over again — so a dropped push stays dirty and is retried
        # on the next tick rather than being remembered as sent.
        if self._worker_send_all(cfg):
            self._strip_cfg_last = cfg
        else:
            self._strip_cfg_dirty = True

    def _strips_razer_exit(self, ip):
        """Take a strip out of razer streaming mode AND tell the workers it happened.

        Razer state is per-StripDriver, and with workers there are two of them: the engine's
        (which sends the razer_exit) and the worker's (which is actually streaming). The strip
        itself only has one state. So a razer_exit issued here silently invalidates the worker's
        belief that the strip is armed — the worker keeps streaming razer frames at a strip that
        has stopped listening, and the strip sits BLACK with nothing logged anywhere.

        Found live 2026-09-08: strips went dark after a remap with one worker running, because
        the mapping identify loop razer_exits every strip it touches. In the single-process path
        this was self-healing — one driver, so popping _razer_t made the very next frame re-arm.
        Anything that changes a strip's physical razer state must go through here."""
        if ip is None:
            return
        self.strips.razer_exit(ip)
        self._strip_worker_rearm(ip)

    def _strip_worker_rearm(self, ip):
        self._worker_send_all({"rearm": [ip]})

    @staticmethod
    def _serial_moves(lm, want_ids, ids_at):
        """Which slots should follow their light to another address, from one probe pass.

        lm       -- the light_map snapshot (index -> ip or None)
        want_ids -- index -> the Govee serial that slot was mapped to (settings.device_id_map)
        ids_at   -- ip -> serial ("" if the reply carried none), for addresses that ANSWERED
                    this pass only

        Returns {index: new_ip or None}. None means "this address now belongs to a different
        light and the slot's own light was not heard anywhere" -- the slot is vacated so no two
        slots ever share an address, and the reconnect scan goes looking for it by serial.

        Why: a cold start loses the router's lease table and addresses shift by one or two, so
        light A can land on light B's old address. Judged by address, B's slot "answers" (it is
        A playing B's position), A's slot is missing, and A can never be found because its new
        address is already mapped. Judged by serial, both follow their own light. A slot whose
        reply carried no serial is trusted as-is -- no evidence, no move."""
        where = {}
        for ip, sid in ids_at.items():
            if sid:
                where.setdefault(sid, ip)
        moves, taken = {}, set()
        for pos, ip in enumerate(lm):
            want = want_ids.get(pos)
            if not want:
                continue
            answered = bool(ip) and ip in ids_at
            here = ids_at.get(ip) if answered else None
            if answered and (not here or here == want):
                continue                      # right light, or it answered with no serial
            new = where.get(want)
            if new and new != ip and new not in taken:
                moves[pos] = new
                taken.add(new)
            elif answered:
                moves[pos] = None             # someone else is on this address now
            # else: silent here and not heard elsewhere -- the reconnect scan's job
        # A slot that is correct where it stands keeps its address even if another wanted it,
        # and so does a slot with no saved serial: we cannot prove it wrong, and taking its
        # address would leave two slots on one light.
        keep = {lm[p] for p in range(len(lm))
                if p not in moves and lm[p]
                and (not want_ids.get(p)
                     or (lm[p] in ids_at and ids_at[lm[p]] in ("", None, want_ids.get(p))))}
        return {p: (n if n not in keep else None) for p, n in moves.items()
                if not (n is None and lm[p] is None)}

    def _move_lights(self, moves, why="serial"):
        """Point each slot in `moves` ({index: new_ip or None}) at its new address, carrying
        EVERYTHING the rig keeps per address with it. Two phases, so a swap (A takes B's address
        while B moves on) cannot hand one light's state to the other: every old address is fully
        released first, then every new one is claimed.

        Carried: driver colour/dedupe state and the strip flag, strip buffers and segment count,
        the output-bus slot, the unheard-gate, miss counters, and the settings keyed by address
        (seg_disabled / seg_placements). A strip that lands on a new address is re-armed ONCE,
        in the main process and in the workers -- the worker may still think the new address is
        armed from whoever had it before, and an unarmed strip ignores every frame."""
        with _move_lights_lock:
            if not moves:
                return
            carry = {}
            drv = self.real
            # Phase 1: release every old address.
            for pos, new_ip in moves.items():
                if pos >= len(self.light_map):
                    continue
                old = self.light_map[pos]
                c = {"old": old, "strip": False, "n": None, "buf": None, "rest": None, "drv": {}}
                if old:
                    if drv is not None:
                        with drv._lock:
                            for name in ("_last", "_last_t", "_last_true", "_resting"):
                                d = getattr(drv, name, None)
                                if d is not None and old in d:
                                    c["drv"][name] = d.pop(old)
                        c["strip"] = old in drv.strip_ips
                        if c["strip"]:
                            drv.strip_ips = frozenset(drv.strip_ips - {old})
                    if self._strip_bus is not None and old in self._strip_bus.slot_of:
                        self._bus_detach(old)
                    with self._strip_lock:
                        c["buf"] = self._strip_buf.pop(old, None)
                        c["n"] = self._strip_n.pop(old, None)
                        c["rest"] = self._strip_rest_buf.pop(old, None)
                    for d in (self._miss_counts, self._strip_probe_ok_t, self._light_heard_t):
                        d.pop(old, None)
                    c["strip"] = c["strip"] or c["n"] is not None
                carry[pos] = c
            # Phase 2: claim every new address.
            rearm = []
            for pos, c in carry.items():
                new_ip = moves[pos]
                self.light_map[pos] = new_ip
                if drv is not None and pos < len(drv._ips):
                    drv._ips[pos] = new_ip
                if not new_ip:
                    continue
                if drv is not None:
                    with drv._lock:
                        for name, v in c["drv"].items():
                            getattr(drv, name)[new_ip] = v
                    if c["strip"]:
                        drv.strip_ips = frozenset(drv.strip_ips | {new_ip})
                    if getattr(drv, "unheard_gate", False):
                        drv.heard_ips = frozenset(drv.heard_ips | {new_ip})
                with self._strip_lock:
                    if c["buf"] is not None:
                        self._strip_buf[new_ip] = c["buf"]
                    if c["n"] is not None:
                        self._strip_n[new_ip] = c["n"]
                    if c["rest"] is not None:
                        self._strip_rest_buf[new_ip] = c["rest"]
                if c["strip"]:
                    if self._strip_bus is not None and c["n"] is not None:
                        self._bus_attach(new_ip, c["n"])
                    rearm.append(new_ip)
            # Settings keyed by address, re-keyed by slot -- synchronously, because
            # _resolve_seg_counts below re-reads them from disk.
            try:
                with _settings_write_lock:
                    try:
                        data = json.loads(SETTINGS_PATH.read_text())
                    except (FileNotFoundError, json.JSONDecodeError):
                        data = {}
                    data['light_map'] = [ip for ip in self.light_map
                                         if ip is None or ip not in sw._AIR_IPS]
                    for key in ("seg_disabled", "seg_placements"):
                        m = dict(data.get(key) or {})
                        held = {c["old"]: m.pop(c["old"]) for c in carry.values()
                                if c["old"] and c["old"] in m}
                        for pos, c in carry.items():
                            if moves[pos] and c["old"] in held:
                                m[moves[pos]] = held[c["old"]]
                        data[key] = m
                    _write_settings_durably(data)
            except OSError as e:
                print(f"[settings] Save failed: {e}")
            for pos, c in carry.items():
                print(f"[Reconnect] L{pos} {c['old']} → {moves[pos]} ({why})")
                _diag_record("RECONNECT", f"L{pos} {c['old']}→{moves[pos]} ({why})")
            self._resolve_seg_counts_live()
            for ip in rearm:
                if self._auto_rearm_blocked(ip, "moved to a new address"):
                    continue
                try:
                    self.strips.rearm(ip)
                    self._strip_worker_rearm(ip)
                    self._stamp_rearm(ip)
                except Exception:
                    pass

    def _auto_rearm_blocked(self, ip, why):
        """True when the Health switch has automatic strip re-arms off. Logs the one that was
        skipped, so the panel shows how often the rig WOULD have re-armed."""
        if getattr(self, "strip_auto_rearm", True):
            return False
        _diag_record("REARM-OFF", f"{ip} {why} — skipped, auto re-arm is off")
        try:
            _tm_event("STRIP-REARM-OFF", "%s %s — not re-armed (switch off)"
                      % (self._light_label(ip), why), sev=1)
        except Exception:
            pass
        return True

    def _stamp_rearm(self, ip):
        rt = getattr(self, "_rearm_t", None)
        if rt is not None:
            rt[ip] = time.monotonic()

    def _rearmed_recently(self, ip, within=REARM_DEDUPE_S):
        t = getattr(self, "_rearm_t", {}).get(ip)
        return t is not None and time.monotonic() - t < within

    def _net_event_loop(self):
        """Listen for the router's "a device joined" lines (relayed by scripts/router_syslog.py)
        and hand each real join to _on_light_joined on its own thread. See _JoinTracker."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", NET_EVENT_PORT))
        except OSError as e:
            _diag_record("JOIN", "join listener not started — %s" % e)
            return
        print(f"[Join] listening for wifi joins on 127.0.0.1:{NET_EVENT_PORT}")
        tracker, last_err = _JoinTracker(), None
        while True:
            try:
                data, _ = sock.recvfrom(2048)
                hit = tracker.feed(data.decode("utf-8", "replace"), time.monotonic())
                if hit:
                    threading.Thread(target=self._on_light_joined, args=hit,
                                     daemon=True).start()
            except Exception as e:
                msg = "%s: %s" % (type(e).__name__, e)
                if msg != last_err:
                    last_err = msg
                    _diag_record("JOIN", "join listener error — " + msg)

    def _on_light_joined(self, ip, mac):
        """A device just joined the rig's own wifi (see _net_event_loop). If it is one of our
        lights, pick it up now instead of at the next 30s health pass: ask it who it is, then
        point its slot at it (_adopt_joined). Measured 2026-09-28 before this existed: the Stage
        Rope sat on its remembered purple for 36s after getting its address.

        Lights on a bridged wifi never get here -- their address comes from the venue's router,
        which tells us nothing -- and keep the health pass's reconnect scan."""
        t0 = time.monotonic()
        if (self.real is None or self._simulated or self._sim_devices or not self.light_map
                or ip in sw._AIR_IPS or _device_net(ip) != "local"):
            return
        with self._joining_lock:
            if ip in self._joining:
                return
            self._joining.add(ip)
        try:
            sid = None
            for wait in NET_JOIN_PROBE_WAITS:
                time.sleep(wait)
                if self._mapping_active:
                    return          # Map owns discovery and the light map
                found = discover_govee(timeout=1.0, hint_ips=[ip], broadcast=False,
                                       none_on_skip=True, rearm_on_new=False)
                if found and ip in found:
                    sid = _last_scan_ids.get(ip, "")
                    break
            took = time.monotonic() - t0
            if sid is None:
                _diag_record("JOIN", f"{ip} ({mac}) joined; no Govee answer in {took:.0f}s")
                return
            self._adopt_joined(ip, sid, "%s, answered %.1fs after its address" % (mac, took))
        finally:
            with self._joining_lock:
                self._joining.discard(ip)

    def _adopt_joined(self, ip, sid, note=""):
        """A light answered at `ip` with serial `sid` just after joining the wifi.

        Its slot is found by serial (settings.device_id_map). A slot with no saved serial that
        already holds this address is trusted, like _serial_moves does. Then:
        - slot elsewhere: move it here through _move_lights (carries its state, vacates a slot
          whose light this address used to be, re-arms a strip);
        - slot already here, i.e. it rebooted on the same address: a strip lost its streaming
          mode and is re-armed once; a bulb has its sent-colour memory dropped so the next frame
          repaints it instead of being skipped as a duplicate.
        Either way it is marked heard, so the unheard-gate never holds it dark."""
        lm = list(self.light_map)
        dev_ids = load_settings().get('device_id_map', {}) or {}
        want_ids = {int(k): v for k, v in dev_ids.items() if str(k).isdigit() and v}
        pos = next((p for p, w in sorted(want_ids.items()) if sid and w == sid), None)
        if pos is None and ip in lm and not want_ids.get(lm.index(ip)):
            pos = lm.index(ip)
        if pos is None or pos >= len(lm):
            _diag_record("JOIN", f"{ip} ({note}) is not on the stage map — left alone")
            return
        drv = self.real
        if lm[pos] != ip:
            with _move_lights_lock:
                if self._mapping_active or list(self.light_map) != lm:
                    return          # the map changed under us; the health pass will catch up
                moves = self._serial_moves(lm, want_ids, {ip: sid})
                if moves.get(pos) != ip:
                    _diag_record("JOIN", f"L{pos} at {ip} ({note}) — address is held, not moved")
                    return
                self._move_lights(moves, why="joined")
            if ip not in drv.strip_ips:
                drv.forget(ip)
            _diag_record("JOIN", f"L{pos} {lm[pos]} → {ip} ({note})")
            return
        self._miss_counts.pop(ip, None)
        if getattr(drv, "unheard_gate", False):
            drv.heard_ips = frozenset(drv.heard_ips | {ip})
        if ip in drv.strip_ips or ip in self._strip_n:
            if self._rearmed_recently(ip):
                _diag_record("JOIN", f"L{pos} {ip} ({note}) — strip already re-armed")
                return
            if self._auto_rearm_blocked(ip, "rejoined the wifi"):
                return
            self.strips.rearm(ip)
            self._strip_worker_rearm(ip)
            self._stamp_rearm(ip)
            _diag_record("JOIN", f"L{pos} {ip} ({note}) — strip re-armed")
        else:
            drv.forget(ip)
            _diag_record("JOIN", f"L{pos} {ip} ({note}) — bulb repainted")

    def resync_strips(self):
        """Force every armed strip to re-enter streaming mode. The manual recovery for a freeze.

        A strip can silently exit razer/streaming mode while staying perfectly reachable, and then
        sits frozen on one colour until something forces a fresh activation (~1-2x/week). Nothing
        can DETECT that state — see _strip_watchdog_loop's docstring and StripDriver's comment
        block — and the periodic razer-ON that used to bound it blinked the H61D3 rope every 10s,
        so it was removed 2026-09-16 in favour of this button.

        Deliberately just a loop over _strips_razer_exit: that is razer-OFF followed by a worker
        rearm, so the owning worker redoes the full first-time activation (brightness pin,
        razer-ON, settle, repaint) on its next frame. That exact sequence is what re-synced a
        stuck strip live on 2026-08-29, and _strips_razer_exit is the one path here already proven
        correct under workers — it routes through the process that owns the wire, which is the
        rule a hand-rolled sequence would break (and did, in the reverted ff18fd4).

        Costs a visible re-init on every strip, and the wake ritual holds the worker's driver lock
        through two 0.1s sleeps per strip, serially. Fine for a button pressed about once a week;
        that cost is precisely why it must not go back on a timer."""
        ips = self._armed_strip_ips()
        for ip in ips:
            self._strips_razer_exit(ip)
        if ips:
            _diag_record("RESYNC", "manual strip re-sync: %s" % (", ".join(ips),))
            _tm_event("STRIP-RESYNC", "you re-synced %d strip%s"
                      % (len(ips), "" if len(ips) == 1 else "s"), sev=1, gap=0)
        return len(ips)

    def _light_label(self, ip):
        """ "Pedalboard (Light 4)" — the model's nickname from Settings > Devices plus the number
        on the stage grid (1-based). "Light 4" when the model has no nickname (or has not
        answered a scan yet), the address if unmapped. Nicknames are per MODEL, so eight floods
        all read "Single Flood (Light n)" — the number is what tells them apart."""
        try:
            n = self.light_map.index(ip) + 1
        except ValueError:
            return ip
        name = _light_nickname(ip)
        return "%s (Light %d)" % (name, n) if name else "Light %d" % n

    def _note_light_drop(self, i, cause, now=None, silent_s=None):
        """A confirmed light drop, for the Health panel: onto the timeline and into the tally.

        Called by the health monitor beside its DROP diag line, with that line's `cause`. A
        method rather than inline in the monitor only so a test can drive the real thing — the
        monitor itself is a closure in a daemon thread."""
        now = time.monotonic() if now is None else now
        words = _DROP_CAUSE_WORDS.get(cause.split(" ", 1)[0], "not answering")
        t = self._drop_tally.setdefault(i, {"drops": 0, "down_s": 0.0, "last_t": 0.0,
                                            "cause": "", "down_since": None})
        t["drops"] += 1
        t["last_t"] = round(_tm_rel(now), 1)
        t["cause"] = words
        t["down_since"] = now
        # gap=0: two lights dropping in the same second are two drops, not one row saying x2.
        # silent_s: since the health sweep last heard it. The drop is only CONFIRMED after
        # HEALTH_MISS_CONFIRM missed sweeps, so the light went quiet well before this line.
        _tm_event("LIGHT-DROP", "%s dropped — %s%s" % (
            self._grid_label(i), words,
            (" (silent %s)" % _fmt_dur(silent_s)) if silent_s is not None else ""),
            sev=3, gap=0)

    def _note_light_back(self, i, now=None):
        """The recovery half of _note_light_drop. Adds this outage to the light's total and
        leaves the drop COUNT alone — the tally is for the whole night, not the current fault."""
        now = time.monotonic() if now is None else now
        t = self._drop_tally.get(i)
        down = None
        if t is not None and t["down_since"] is not None:
            down = max(0.0, now - t["down_since"])
            t["down_s"] += down
            t["down_since"] = None
        _tm_event("LIGHT-BACK", "%s back%s" % (
            self._grid_label(i), (" after %s" % _fmt_dur(down)) if down is not None else ""),
            sev=1, gap=0)

    # A MAC that comes BACK to an address within this window means two devices are taking
    # turns answering for it. One change is just a light that got a new lease.
    CLASH_WINDOW_S = 600.0

    def _clash_check(self, arp, now=None):
        """Warn when two devices are sharing one mapped light's address.

        2026-09-26 at Bryan's: after a cold start the router leased 192.168.8.200 to Stage Rope
        L21 while the mixer sat on the same address as a hand-set static. Each device
        answered for .200 in turn — the rope froze purple and the iPad's mixer page died — and
        nothing on the Health panel said why. On a shared address the ARP table flips back and
        forth between the two MACs, A -> B -> A; a light that merely moved shows A -> B once.

        `arp` is ip -> mac (see _arp_macs). Only LAN-side addresses: a bridged light always
        shows the router's MAC, so it could never flip. Returns the ips warned about this call,
        for a test; the I/O is the caller's."""
        now = time.monotonic() if now is None else now
        bp = self._cached_bridge_prefixes if self._cached_bridge_prefixes is not None else _bridge_prefixes()
        warned = []
        for i, ip in enumerate(list(self.light_map)):
            if ip is None or ip in sw._AIR_IPS or any(ip.startswith(p) for p in bp):
                continue
            mac = arp.get(ip)
            if not mac:
                continue
            seen = [s for s in self._arp_seen.get(ip, ()) if now - s[0] <= self.CLASH_WINDOW_S]
            if not seen or seen[-1][1] != mac:
                seen.append((now, mac))
            self._arp_seen[ip] = seen
            macs = [m for _, m in seen]
            if mac not in macs[:-1]:
                continue           # first sighting of this MAC in the window — not a flip back
            if now - self._clash_warned.get(ip, -1e9) < self.CLASH_WINDOW_S:
                continue
            self._clash_warned[ip] = now
            other = next(m for m in reversed(macs) if m != mac)
            _diag_record("CLASH", "L%d %s answered by %s AND %s within %.0fs" % (
                i, ip, mac, other, now - seen[0][0]))
            _tm_event("ADDR-CLASH", "%s is sharing %s with another device. Unplug it for 10 "
                      "seconds and plug it back in, so it asks the router for a new address."
                      % (self._grid_label(i), ip), sev=3, gap=0)
            warned.append(ip)
        return warned

    def _bridge_poll(self, router, rtts, sent, now=None):
        """Fold one bridge reading into self._bridge and the timeline. The I/O is the caller's
        (see _bridge_monitor) so a test can drive the real thing with canned router text.

        BRIDGE-DOWN fires once on the way down and BRIDGE-UP once on the way back, carrying how
        long it was out. BRIDGE-WEAK fires when a warning has held for BRIDGE_WEAK_HOLD_S, then
        not again for BRIDGE_WEAK_GAP_S."""
        now = time.monotonic() if now is None else now
        b = bridge_verdict(router, rtts, sent)
        bp = self._cached_bridge_prefixes if self._cached_bridge_prefixes is not None else _bridge_prefixes()
        idx = [i for i, ip in enumerate(self.light_map)
               if ip is not None and any(ip.startswith(p) for p in bp)]
        b["lights_total"] = len(idx)
        b["lights_up"] = sum(1 for i in idx if i not in self.offline_indices)
        name = b["ssid"] or "house wifi"
        if b["state"] == "down":
            if self._bridge_down_since is None:
                self._bridge_down_since = now
                _tm_event("BRIDGE-DOWN", "Bridge to %s down%s" % (
                    name, (" — %d bridged light%s unreachable" % (
                        len(idx), "" if len(idx) == 1 else "s")) if idx else ""), sev=3, gap=0)
        elif b["state"] in ("up", "weak") and self._bridge_down_since is not None:
            _tm_event("BRIDGE-UP", "Bridge to %s back after %s" % (
                name, _fmt_dur(now - self._bridge_down_since)), sev=1, gap=0)
            self._bridge_down_since = None
        if b["state"] == "weak":
            if self._bridge_warn_since is None:
                self._bridge_warn_since = now
            if (now - self._bridge_warn_since >= BRIDGE_WEAK_HOLD_S and
                    (self._bridge_weak_t is None or now - self._bridge_weak_t >= BRIDGE_WEAK_GAP_S)):
                self._bridge_weak_t = now
                _tm_event("BRIDGE-WEAK", "Bridge to %s: %s" % (name, ", ".join(b["warn"])),
                          sev=2, gap=0)
        else:
            self._bridge_warn_since = None
        if b["state"] == "down" and self._bridge_down_since is not None:
            b["down_s"] = round(now - self._bridge_down_since, 1)
        self._bridge = b
        return b

    def _grid_label(self, i):
        """_light_label for a grid index (0-based) rather than an address."""
        ip = self.light_map[i] if 0 <= i < len(self.light_map) else None
        return self._light_label(ip) if ip else "Light %d" % (i + 1)

    def health_summary(self):
        """The Health panel's `health` block for GET /metrics: the four tiles' answers, the
        TONIGHT counts, and PROBLEM LIGHTS. Cheap — a few dict reads; /metrics is cached 1s.

        /metrics is unauthenticated (see its handler), so addresses go out as their last octet
        only. The full address is in /diag, which is not."""
        now = time.monotonic()
        with _TM_LOCK:
            counts = dict(_TM_KIND_COUNT)
        mapped = [ip for ip in self.light_map if ip is not None]
        problems = []
        for i, t in self._drop_tally.items():
            if not t["drops"]:
                continue
            ip = self.light_map[i] if i < len(self.light_map) else None
            down_now = t["down_since"] is not None
            problems.append({
                "light": i + 1,
                "name": _light_nickname(ip),
                "ip": (dmx_label(dmx_start(ip)) if is_dmx(ip)
                       else ("…." + ip.rsplit(".", 1)[-1])) if ip else "",
                "drops": t["drops"],
                "down_s": round(t["down_s"] + ((now - t["down_since"]) if down_now else 0.0), 1),
                "last_t": t["last_t"],
                "cause": t["cause"],
                "down_now": down_now,
            })
        # Worst first: still down, then most drops, then most time down.
        problems.sort(key=lambda p: (not p["down_now"], -p["drops"], -p["down_s"]))
        at = self.audio_tempo
        return {
            "audio_source": at.source_name,
            "audio_inputs": at.source_inputs,
            "audio_card": getattr(at, "card_name", ""),
            "audio_lost": at.lost_source_name,
            "audio_no_signal": at.no_signal,
            "lights_total": len(mapped),
            "lights_down": len(self.offline_indices),
            # _LAST_EXIT counts STARTS in the last CRASH_RESTART_WINDOW_S, and one of those is
            # this process. A restart is every start after the first.
            "restarts": max(0, int(_LAST_EXIT.get("restarts", 0) or 0) - 1),
            "restart_window_h": round(CRASH_RESTART_WINDOW_S / 3600.0),
            "strips": len(self._armed_strip_ips()),
            # Load average only means something against the core count: 4.5 is a saturated Pi
            # and an idle Mac.
            "cores": os.cpu_count() or 1,
            "light_drops": counts.get("LIGHT-DROP", 0),
            "audio_losses": counts.get("AUDIO-GONE", 0) + counts.get("AUDIO-RESTART", 0),
            "strip_resyncs": counts.get("STRIP-RESYNC", 0),
            "strip_rearms": counts.get("STRIP-REARM", 0),
            "problem_lights": problems,
            # bridge_verdict + the bridged lights' count, or None before the first poll / in
            # --sim. Carries no addresses, so it is safe on this unauthenticated endpoint.
            "bridge": getattr(self, "_bridge", None),
            # The BPM tile: the tempo the lights follow, and who is setting it.
            "bpm": round(self.tap.bpm, 1),
            "tempo_source": self.tempo_source,
            "audio_lock": bool(at.locked),
            # The DMX tile: is the wired cable taking frames. None = no DMX set up, no tile.
            "dmx": dmx_output().status(),
            "dmx_mapped": sum(1 for ip in mapped if is_dmx(ip)),
        }

    def _armed_strip_ips(self):
        """The strips this rig is currently streaming — whichever process is doing the streaming.

        `StripDriver._razer_t` is populated by the driver that actually put the razer-ON on the
        wire. With strip workers running that is the WORKER's driver, in another process, so this
        process's copy is permanently EMPTY. Anything that asks `self.strips._razer_t` "which
        strips are armed?" therefore answers "none" the moment workers are enabled, and silently
        stops doing its job (found 2026-09-08: two strips were unplugged, came back, answered
        discovery so `offline` stayed clean, and sat dark forever — _strip_watchdog_loop had been
        short-circuiting on an empty armed list on every tick since STRIP_WORKERS went to 1).

        When workers own the wire the bus's attachment table is the equivalent truth: a strip is
        attached exactly when a worker is streaming it. Re-arming a strip that turns out not to
        need it costs one redundant activation, so erring toward the full attached set is safe —
        erring toward the empty set is what broke."""
        if self._strip_bus is not None:
            return sorted(self._strip_bus.slot_of)
        with self.strips._lock:
            return list(self.strips._razer_t)

    def _strip_workers_adopt(self, bundle):
        """Take ownership of workers already started by _strip_workers_spawn.

        Mirrors AudioTempoDetector's pattern (construct → start → assign, watchdog relaunch on a
        cooldown) for the same reason: this is the second process split in the program and the
        failure modes — a child OOM-killed under the router's ~118MB, a child wedged — are
        identical."""
        if not bundle:
            return
        self._strip_bus = bundle["bus"]
        self._strip_worker_n = bundle["n"]
        self._strip_worker_procs = bundle["procs"]
        self._strip_worker_born = bundle["born"]
        self._strip_worker_deaths = [[] for _ in range(self._strip_worker_n)]
        self._strip_worker_stop.clear()
        for ip, cnt in self._strip_n.items():        # adopt whatever the map already resolved
            self._bus_attach(ip, cnt)
        self._strip_worker_cfg_push(force=True)
        threading.Thread(target=self._strip_worker_watchdog, daemon=True).start()
        print("[Strips] multi-core output: %d worker process(es), %d strip(s) attached"
              % (self._strip_worker_n, len(self._strip_bus.slot_of)))

    def _strip_workers_start(self, n):
        """Spawn and adopt in one step — the normal path. They are separate calls underneath so
        the spawn can be moved earlier in startup without dragging the engine along with it."""
        self._strip_workers_adopt(_strip_workers_spawn(n))

    def _strip_worker_spawn(self, wid):
        self._strip_worker_procs[wid] = _strip_worker_launch(
            self._strip_bus.path, wid, self._strip_worker_n)
        self._strip_worker_born[wid] = time.monotonic()
        # A relaunched worker has no idea what it owns until it's told, and it starts with an
        # empty StripDriver — so its strips also need re-arming, or it streams razer frames at
        # hardware that is still in whatever mode the dead worker left it in.
        self._strip_cfg_dirty = True
        self._worker_send(self._strip_worker_procs[wid],
                          {"rearm": sorted(self._strip_bus.slot_of)})

    def _strip_workers_giveup(self, why):
        """Shut the workers down for good and hand the strips back to the in-process flush loop.

        The engine has mirrored every strip write into BOTH `_strip_buf` and the bus all along,
        so `_strip_flush_loop` — which has been idling as a config courier — picks up mid-show
        from correct state the moment the bus goes away. Strips keep running; they just go back
        to sharing the main process's core."""
        _crash_log("strip workers giving up: %s — falling back to in-process flush" % why)
        _tm_event("STRIP-WORKER", "workers disabled (%s), strips back on the main process" % why,
                  sev=4)
        print("[Strips] %s — falling back to the in-process flush loop" % why)
        self._strip_worker_stop.set()
        procs, self._strip_worker_procs = self._strip_worker_procs, []
        for p in procs:
            if p is None:
                continue
            try:
                # Closing stdin is the polite stop and the one a healthy worker acts on within a
                # tick. SIGTERM is the backstop for a wedged one; SIGKILL for a worker wedged in
                # uninterruptible state, because leaving one alive would mean two processes
                # streaming to the same strips — visibly worse than anything else here.
                if p.stdin is not None:
                    p.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                p.wait(timeout=1.0)
            except Exception:
                try:
                    p.terminate()
                    p.wait(timeout=1.0)
                except Exception:
                    try:
                        p.kill()
                    except OSError:
                        pass
        # Order matters: the flush loop resumes SENDING the instant the bus is None, so the
        # workers must already be stopped — which they now are — or two processes would stream
        # to the same strips. Only once nothing is reading the mapping is it safe to unmap it.
        bus, self._strip_bus = self._strip_bus, None
        if bus is not None:
            bus.close()
            bus.unlink()

    def _strip_worker_pressure(self):
        """Is the box going under? Returns a human-readable reason, or None if it looks fine.

        Both reads are cheap enough for a 2s cadence — /proc/meminfo is one short file and
        getloadavg is a syscall — which matters, because a guard that itself costs CPU on a
        saturated router would be part of the problem it is watching for.

        Both thresholds are calibrated against this specific 4-core, 118MB, swapless router, so
        the whole check is gated on /proc/meminfo being readable. No meminfo means a dev Mac,
        where a load average of 12 is an ordinary build rather than a rig about to stop
        answering — there the guard fails OPEN and never stands the workers down.
        """
        try:
            mem_kb = _mem_available_kb()
            if mem_kb is None:
                return None
            mem_mb = mem_kb / 1024.0
            if mem_mb < STRIP_WORKER_MEM_FLOOR_MB:
                return "MemAvailable %.1fMB below the %.1fMB floor" % (
                    mem_mb, STRIP_WORKER_MEM_FLOOR_MB)
            load1 = os.getloadavg()[0]
            if load1 > STRIP_WORKER_LOAD_CEILING:
                return "load average %.1f above the %.1f ceiling" % (
                    load1, STRIP_WORKER_LOAD_CEILING)
        except (OSError, AttributeError, ValueError):
            pass
        return None

    def _strip_worker_watchdog(self):
        """Relaunch a worker that died or wedged. A dead strip worker means a shard of the rig
        freezes on its last frame with no error anywhere — exactly the class of silent failure
        that cost several sessions on the strip-freeze bug — so it is checked explicitly rather
        than trusted to stay up.

        But relaunching *unconditionally* is worse than not relaunching at all. On this 118MB
        router a worker that gets OOM-killed is a worker whose replacement will also be
        OOM-killed, and each attempt asks the kernel for another interpreter. That turns one
        dead worker into a permanent respawn storm — measured live at load average 33 with
        `/state` taking ten seconds. So repeated deaths back off, and enough of them in a row
        means this box cannot carry this many workers: give up and let the strips run on the
        main process, which is merely slower rather than a rig that stops answering."""
        WEDGE_S = 5.0
        DEATH_WINDOW_S = 180.0    # deaths older than this aren't part of the current problem
        DEATH_LIMIT = 3           # this many inside the window = it isn't going to work
        pressure = 0              # consecutive checks the box has looked like it's going under
        while not self._strip_worker_stop.is_set():
            _loop_cpu("wkwatch")
            self._strip_worker_stop.wait(2.0)
            if self._strip_worker_stop.is_set():
                return
            now = time.monotonic()

            # Memory/load pressure is checked BEFORE the per-worker loop, because the whole
            # point is to get out while the handoff can still be done cleanly — relaunching a
            # worker into a box that is already suffocating just deepens the hole.
            why = self._strip_worker_pressure()
            if why is not None:
                pressure += 1
                if pressure >= STRIP_WORKER_PRESSURE_TICKS:
                    self._strip_workers_giveup(
                        "%s for %.0fs" % (why, 2.0 * pressure))
                    return
            else:
                pressure = 0      # a blip is not a trend; only sustained pressure counts

            for wid, p in enumerate(self._strip_worker_procs):
                try:
                    deaths = self._strip_worker_deaths[wid]
                    # Deaths age out, so a worker that recovers gets its fast cooldown back.
                    del deaths[:sum(1 for t in deaths if now - t > DEATH_WINDOW_S)]
                    # Back off before re-launching: 5s after the first death, then 10s, 20s.
                    cooldown = WEDGE_S * (2 ** len(deaths))
                    if now - self._strip_worker_born[wid] < cooldown:
                        continue          # give a fresh worker time to draw its first breath
                    beat = self._strip_bus.stats[wid * _STRIP_STAT_N + 5]
                    # poll() reaps as it checks, which is the point: an unreaped worker would
                    # sit as a zombie and still answer "alive".
                    dead = (p is None or p.poll() is not None)
                    wedged = (beat > 0.0 and now - beat > WEDGE_S)
                    if not (dead or wedged):
                        continue
                    deaths.append(now)
                    if len(deaths) >= DEATH_LIMIT:
                        self._strip_workers_giveup(
                            "worker %d died %d times in %.0fs"
                            % (wid, DEATH_LIMIT, now - deaths[0]))
                        return
                    _crash_log("strip worker %d %s — relaunching (death %d)"
                               % (wid, "died" if dead else "wedged", len(deaths)))
                    _tm_event("STRIP-WORKER", "worker %d %s, relaunched (%d)"
                              % (wid, "died" if dead else "wedged", len(deaths)), sev=3)
                    if p is not None and p.poll() is None:
                        try:
                            if p.stdin is not None:
                                p.stdin.close()   # EOF first; a wedged worker gets SIGTERM
                        except (OSError, ValueError):
                            pass
                        p.terminate()
                        try:
                            p.wait(timeout=1.0)
                        except Exception:
                            p.kill()
                    self._strip_worker_spawn(wid)
                    self._strip_worker_cfg_push(force=True)
                except Exception:
                    pass

    def _strip_worker_metrics(self):
        """Fold the workers' own counters into the same shape the in-process flush loop reports,
        so the Health panel, the metrics series and the hil/ thresholds keep working unchanged
        whichever path is driving the strips."""
        # Gated on the bus: if worker startup failed we fall back to the in-process flush loop,
        # and reporting the workers' (all-zero, never-incremented) counters instead of that
        # loop's real ones would silently blank out flush_hz and strip_fps — telemetry claiming
        # the strips had stopped while they were running fine. Read once into a local, because
        # the watchdog thread can set it to None underneath us mid-fold.
        bus = self._strip_bus
        if bus is None:
            return None
        st = bus.stats
        n = self._strip_worker_n
        out = {"ticks": 0.0, "frames": 0.0, "late": 0.0, "worst_ms": 0.0, "cpu_s": 0.0}
        for wid in range(n):
            b = wid * _STRIP_STAT_N
            out["ticks"] += st[b]
            out["frames"] += st[b + 1]
            out["late"] += st[b + 2]
            out["worst_ms"] = max(out["worst_ms"], st[b + 3])
            st[b + 3] = 0.0     # a high-water mark is only useful per-interval; the reader clears it
            out["cpu_s"] += st[b + 4]
        # Ticks are summed across workers but each worker paces its own 40Hz, so the rate a
        # human cares about ("is the flush keeping up?") is the per-worker average, not the sum.
        if n:
            out["ticks"] /= float(n)
            out["late"] /= float(n)
        return out

    def _wired_strip_tick(self, dt):
        """The fog machine's two halves: painted by the scenes like any 2-segment strip, sent down the
        DMX cable instead of over wifi. Same fade and Beat Light flash as a strip gets."""
        out = dmx_output()
        if out.fog_start is None:
            return
        ip = "dmx:%d" % out.fog_start
        with self._strip_lock:
            buf = list(self._strip_buf.get(ip) or ())
            rest = list(self._strip_rest_buf.get(ip) or ())
            if ip in self._disabled_row_ips:
                return
        if not buf:
            return
        cols = self._slew_toward(ip, [c or (0, 0, 0) for c in buf], dt)
        st = self.strips
        if st.pulse_blend != 1.0:
            cols = [c if (i < len(rest) and rest[i]) else
                    sw._pulse_flash(c[0], c[1], c[2], st.pulse_cap, st.pulse_blend, st.pulse_tint)
                    for i, c in enumerate(cols)]
        out.set_fog_lights(cols)

    def _strip_flush_loop(self):
        """Steady ~40 Hz streaming flush (razer streaming is hardware-proven at 40 FPS on the
        H618F): send each strip's latest buffered colors as ONE whole-strip razer frame. StripDriver.frame skips unchanged frames (with a KEEPALIVE_S idempotent refresh
        that heals dropped packets) and handles razer activation/re-arming itself — so this loop is
        just buffer → frame. No pacing, drain, or per-segment healing: razer frames are replace-latest
        on the device, the whole reason the ptReal lane (queue + drops) was abandoned. Always running,
        fully guarded — a strip error can never take down the show.

        Each ip may carry a calibrated output delay (self._strip_delay, from the Devices menu —
        see _resolve_device_delays); a delay-line queue holds recent frames and releases the newest
        one old enough to satisfy it, so a strip can be made to lag the bulbs on purpose instead of
        reacting faster than them. delay==0 (the common case once a device isn't a strip) skips the
        queue entirely and sends straight through, unchanged from before this existed."""
        delay_hist = {}   # ip -> deque[(monotonic_ts, colors)]
        prev_t = time.monotonic()
        # Re-read from self every tick rather than captured once: the whole point of the knob is
        # to be turned while a scene is running and judged by eye.
        period = 1.0 / max(1.0, self.strip_flush_hz)
        next_tick = prev_t + period
        while not self._strip_flush_stop.is_set():
            try:
                # Iterations/sec, so "the strips update less often" can be split into its two
                # very different causes: a flush loop running slower than its 40Hz target
                # (flush_hz falls) versus a loop keeping pace but sending nothing because
                # StripDriver.frame is deduping or throttling (flush_hz holds, strip_fps falls).
                if self._strip_bus is not None:
                    # Workers own the wire. This loop stays alive purely as the config courier
                    # (and as the intact fallback if workers are ever turned off): it must not
                    # also send, or every strip would get two competing frame streams. Its
                    # pacing counters are left alone too — with workers on, flush_hz/late come
                    # from _strip_worker_metrics instead, which is what's actually pacing.
                    self._strip_worker_cfg_push()
                    now = time.monotonic()
                    self._wired_strip_tick(now - prev_t)
                    prev_t = now
                    self._strip_flush_stop.wait(0.05 if dmx_output().fog_start is None else 0.025)
                    continue
                _PACE["flush_ticks"] += 1
                _loop_cpu("flush")
                with self._strip_lock:
                    suppress = self._strip_mapping_suppress | self._disabled_row_ips | self._disabled_sku_ips
                    snap = {ip: list(self._strip_buf[ip]) for ip in self._strip_buf
                            if ip not in suppress and not is_dmx(ip)}
                now = time.monotonic()
                dt = now - prev_t
                prev_t = now
                self._wired_strip_tick(dt)
                for ip, buf in snap.items():
                    colors = [c if c is not None else (0, 0, 0) for c in buf]
                    colors = self._slew_toward(ip, colors, dt)   # soft fade on abrupt scenes (0 = snap)
                    off_idx = self._segs_dark(ip)
                    if off_idx:
                        # "Don't use this light" on one segment of this strip — its cell in the
                        # array above is a backfilled alias of a real neighbor (kept only so this
                        # array stays the right length), so force it black here, AFTER slew, or
                        # the real, working LED at that physical segment lights up live even
                        # though the map shows nothing there.
                        for k in off_idx:
                            if 0 <= k < len(colors):
                                colors[k] = (0, 0, 0)
                    # No bridge special case: every strip gets the same keepalive and no send
                    # cap. See strip_worker.StripDriver, where the two bridge constants used to
                    # be, for what was removed and why.
                    keepalive = None         # -> StripDriver.frame's own KEEPALIVE_S default
                    min_interval = None      # -> uncapped, i.e. this loop's own 40Hz
                    delay = self._strip_delay.get(ip, 0.0)
                    if delay <= 0:
                        delay_hist.pop(ip, None)
                        self.strips.frame(ip, colors, keepalive=keepalive, min_interval=min_interval)
                        continue
                    dq = delay_hist.setdefault(ip, deque())
                    dq.append((now, colors))
                    send = None
                    while dq and dq[0][0] <= now - delay:
                        send = dq.popleft()
                    while len(dq) > 200:   # safety cap if delay is set very large
                        dq.popleft()
                    if send is not None:
                        self.strips.frame(ip, send[1], keepalive=keepalive, min_interval=min_interval)
            except Exception:
                pass
            # Deadline-based pacing, not a fixed wait(0.025): a fixed sleep lets each tick's own
            # processing time add directly to the period, so the real rate silently drifts below
            # 40Hz under load instead of holding steady — same class of fix as _frame_wait_dt()
            # (stage_lighting.py ~6282) for the per-scene render loops, applied here since this
            # loop doesn't use that thread-local mechanism (single always-on thread, not one of the
            # per-scene worker threads _frame_wait_dt is scoped to). Resets rather than tries to
            # catch up if a tick falls more than one period behind (a genuine stall), so a bad tick
            # doesn't trigger a rapid-fire burst.
            now = time.monotonic()
            # Lateness is judged against the CURRENT period, not a hardcoded 40Hz one: at a
            # lower flush rate a tick 25ms behind is not late at all, and counting it as late
            # would make frame_late_flush fire purely because the operator turned the knob.
            period = 1.0 / max(1.0, self.strip_flush_hz)
            if now - next_tick > period:
                # This tick was already late enough to give up catching up. Until now that
                # fact was discarded; record it (see _PACE) — for a held strip under Sparkle
                # this loop is the thing that actually falls behind, so this counter is the
                # direct measurement of "how behind are we".
                _PACE["flush_late"] += 1
                _PACE["late_ms"] = max(_PACE["late_ms"], (now - next_tick) * 1000.0)
                next_tick = now + period
            else:
                next_tick += period
            self._strip_flush_stop.wait(max(0.0, next_tick - time.monotonic()))

    def _strip_answering_now(self, ip):
        """True when a razer-armed strip answered the WATCHDOG's probe within the last
        STRIP_PROBE_TRUST_S. The health monitor defers to this before filing a strip as faulty.

        Why the monitor must not decide this for itself (2026-09-21). Both loops send the exact
        same unicast discovery probe to the exact same devices; the watchdog sends it every 1.5s
        and the monitor every 30s. Probe replies from the strips are lost heavily and in BURSTS --
        measured on the Pi 2026-09-20 at 12.4% mean, 75% max, bursts of 50%, with probe_ms median
        28ms against a 1.0s timeout, i.e. genuinely lost packets rather than late ones. Two
        consecutive monitor misses is therefore an ordinary event, and it was being reported as a
        confirmed hardware fault with a named cause: seven times in seventeen minutes, across all
        three strips, "on Wi-Fi but LAN Control is off -- see Govee app settings", while the
        scenes were visibly running on those very strips the whole time.

        EVERY one of those faults cleared after exactly 32.0 seconds -- one monitor tick -- which
        is the signature of a sampling threshold, not of a device. It is also the opposite of what
        the fault it named means: see _icmp_alive, a light whose LAN Control is off "answers no
        Govee probe ever again until it is re-enabled in the Govee app". A strip the watchdog
        heard from seconds ago, that we are streaming razer frames to, cannot be that.

        This does not paper over the loss -- the watchdog still re-arms on it, and the loss itself
        is a real network problem worth fixing. It stops the monitor drawing a conclusion the
        better-sampled loop directly contradicts."""
        t = self._strip_probe_ok_t.get(ip)
        return t is not None and (time.monotonic() - t) <= self.STRIP_PROBE_TRUST_S

    def _worker_driven(self, ip):
        """True when this address's frames leave a strip WORKER process rather than this one.
        Only used to keep a diag line honest — see _diag_bulb_trend's tx/s."""
        bus = self._strip_bus
        return bool(bus is not None and ip in getattr(bus, "slot_of", {}))

    def _strip_watchdog_loop(self):
        """Event-driven razer re-arm: every STRIP_WATCH_S, unicast the same harmless discovery
        probe the health monitor uses to each razer-armed strip (proven not to disturb the light
        path — unlike a blind periodic razer-ON, which visibly re-inits streaming on some SKUs:
        the H61D3 rope blinked once per re-send, forever). A strip that misses its miss-threshold
        probes in a row and then answers again has power-cycled or dropped Wi-Fi — its razer state
        died with it while ours lived on — so rearm() it: the very next flush tick redoes the full
        first-activation and it rejoins the stream, roughly as fast as the old blind 3s re-arm did.
        Skipped while mapping (mapping owns discovery and the strips). A false positive (probe UDP
        lost that many times in a row) costs one redundant activation blink — rare and
        self-limiting.

        A strip whose ip falls under settings.bridge_prefixes uses STRIP_WATCH_MISSES_BRIDGE (1)
        instead of STRIP_WATCH_MISSES (2) — see that constant's comment. 2026-08-28: the the home network
        strip sat frozen, mid-show, for the length of a whole contention episode on the router's
        wifi, while this exact probe kept answering the whole time (proven live via /diag: `lan=Y`
        never flipped) — so on its own this loop would never have called rearm() at all, since a
        probe that never registers a miss never crosses ANY threshold. The root cause there was
        the router's AP and its the home network bridge uplink sharing one radio (now split), which this
        loop can't detect or fix by itself — no Govee LAN command round-trips the exact channel
        colorwc/razer frames use, so a probe reply can never fully prove frames are landing. A
        tighter threshold for exactly the one population that crosses a second wifi hop is the
        honest version of "detect this faster next time": it shortens the window before any GENUINE
        reachability blip on that link gets treated as trouble, without guessing at delivery this
        loop has no way to actually confirm.

        2026-08-29: even the tightened bridge threshold above only catches a strip that goes
        UNreachable and comes back — it does nothing for a strip that silently exits streaming
        mode while staying fully reachable the whole time (proven live: `lan=Y` never flipped,
        ping had 0% loss, yet the strip was frozen). No probe can distinguish "still obeying
        razer frames" from "still on the LAN". That gap is REAL and still open; this loop cannot
        close it.

        2026-09-16: from 2026-08-29 until now, bridge strips also got an unconditional razer-ON
        every BRIDGE_RAZER_REARM_S to bound that silent exit. It has been removed — it was
        blinking the rope it was pointed at, once per resend, forever. A redundant razer-ON
        visibly re-inits streaming on the H61D3, and the H61D3 is what is on the bridge now; the
        A/B that cleared this as safe measured an H618F at the same address, months ago. Recovery
        from a silent streaming-mode exit is now MANUAL: POST /strips/resync (the "Re-sync Strips"
        button in the Health panel). Do not put a timer back without solving the blink first —
        see StripDriver's comment block for the full history and the constraint."""
        misses = {}
        heard_once = set()      # strips that have answered this loop at least once this run
        boot_checked = set()    # unheard strips we have already pinged once
        boot_absent = set()     # ...and found not even on the network: re-arm on first answer
        loop_t0 = time.monotonic()
        boot_ladder = {}        # ip -> due times of its remaining power-up re-arms (BOOT_REARM_AT_S)
        while not self._strip_watch_stop.is_set():
            _loop_cpu("stripwatch")
            self._strip_watch_stop.wait(self.STRIP_WATCH_S)
            try:
                bridge_prefixes = _bridge_prefixes()
                # Refresh _strip_flush_loop's bridge-ip cache here (this loop already pays the
                # load_settings() disk read every STRIP_WATCH_S) so the 40Hz flush loop never
                # touches disk to pick a strip's keepalive. Covers every mapped strip, not just
                # currently-armed ones.
                self._bridge_strip_ips = {ip for ip in self._strip_delay
                                           if any(ip.startswith(p) for p in bridge_prefixes)}
                # _sim_devices: the probe is a real unicast that a simulated strip can't answer,
                # so every one would look permanently unarmed and get re-armed forever.
                if self._simulated or self._mapping_active or self._sim_devices:
                    misses.clear()
                    continue
                armed = self._armed_strip_ips()   # worker-aware — see _armed_strip_ips
                # The air test's fakes cannot answer a probe; asking would re-arm them forever.
                armed = [ip for ip in armed if ip not in sw._AIR_IPS]
                if not armed:
                    misses.clear()
                    continue
                found = discover_govee(timeout=1.0, hint_ips=armed, broadcast=False,
                                       none_on_skip=True)
                if found is None:
                    # The lock was held elsewhere for the whole 5s and no probe ever left the
                    # box. That says nothing about any strip, so the miss counters are left
                    # exactly as they were — scoring it as a miss is what re-armed (and
                    # blinked) the bridged rope roughly once a minute. See none_on_skip.
                    continue
                found = set(found)
                for ip in armed:
                    threshold = (self.STRIP_WATCH_MISSES_BRIDGE
                                 if any(ip.startswith(p) for p in bridge_prefixes)
                                 else self.STRIP_WATCH_MISSES)
                    # A strip never heard in this run was armed (its one razer-ON sent) while
                    # it may still have been booting -- after a whole-rig power-on the strips,
                    # the AP and the Pi all come back together. If it was not even on the
                    # network then (no ping), one miss is enough: it is re-armed the moment it
                    # first answers, instead of sitting dark until someone presses Re-sync.
                    # A lost reply from a strip that pings is not that, and gets no re-arm.
                    if ip in boot_absent:
                        threshold = 1
                    if ip in found:
                        first = ip not in heard_once
                        heard_once.add(ip)
                        boot_absent.discard(ip)     # threshold above already used it
                        # Stamped for the health monitor, which asks the same question of the
                        # same device with the same packet every 30s instead of every 1.5s and
                        # would otherwise out-vote this loop on worse evidence. See
                        # _strip_answering_now.
                        now_ok = time.monotonic()
                        last_ok = self._strip_probe_ok_t.get(ip)
                        self._strip_probe_ok_t[ip] = now_ok
                        # _on_light_joined may already have re-armed it on its way back onto
                        # the wifi; a second re-arm would be a second blink.
                        if first and not self._rearmed_recently(ip):
                            # First answer this run (2026-10-18): after a whole-rig power-on the
                            # strip's one razer-ON at attach often lands while it is still
                            # booting, and a strip that then answers straight away (or misses
                            # fewer than `threshold` probes) was never re-armed -- it sat dark
                            # until Re-sync. Arm it once now. This is first contact, not a guess
                            # re-arm, so the Auto Re-arm switch does not block it; worst case it
                            # is one extra blink per strip per run.
                            print(f"[Strips] {ip} answered for the first time — razer armed")
                            _diag_record("FIRST-ARM", f"{ip} first answer this run — armed")
                            self.strips.rearm(ip)
                            self._strip_worker_rearm(ip)
                            self._stamp_rearm(ip)
                        elif misses.get(ip, 0) >= threshold and self._rearmed_recently(ip):
                            _diag_record("REARM", f"{ip} back after {misses[ip]} missed probes"
                                                  " — already re-armed on joining")
                        elif (misses.get(ip, 0) >= threshold
                              and self._auto_rearm_blocked(ip, f"back after {misses[ip]} missed probes")):
                            pass
                        elif misses.get(ip, 0) >= threshold:
                            print(f"[Strips] {ip} back after {misses[ip]} missed probes — razer re-armed")
                            _diag_record("REARM", f"{ip} back after {misses[ip]} missed probes")
                            self.strips.rearm(ip)
                            self._strip_worker_rearm(ip)
                            self._stamp_rearm(ip)
                            # After the re-arm, and fenced off from it: this loop is the only
                            # thing that re-arms a strip, and a line for the Health panel must
                            # never be the reason one did not happen.
                            try:
                                _tm_event("STRIP-REARM", "%s went quiet%s — re-armed" % (
                                    self._light_label(ip),
                                    (" for %s" % _fmt_dur(now_ok - last_ok))
                                    if last_ok is not None else ""), sev=2)
                            except Exception:
                                pass
                        # Power-up ladder (2026-11-15: "they come on one at a time slowly and some
                        # dont ever connect till I hit resync"). A strip that answers discovery is
                        # not necessarily ready for razer-ON yet, so the one FIRST-ARM can be lost.
                        # A strip FIRST heard inside the boot window gets a few more arms,
                        # BOOT_REARM_AT_S after that answer; never later in the night (a redundant
                        # arm blinks the H61D3), and never for a strip heard right at start-up
                        # of a rig that was already running (outside the window).
                        if first and now_ok - loop_t0 < self.BOOT_WINDOW_S:
                            boot_ladder[ip] = [now_ok + d for d in self.BOOT_REARM_AT_S]
                        due = boot_ladder.get(ip)
                        if due and now_ok >= due[0]:
                            due.pop(0)
                            if not due:
                                boot_ladder.pop(ip, None)
                            _diag_record("BOOT-REARM", f"{ip} power-up re-arm ({len(due)} left)")
                            self.strips.rearm(ip)
                            self._strip_worker_rearm(ip)
                            self._stamp_rearm(ip)
                        misses[ip] = 0
                    else:
                        misses[ip] = misses.get(ip, 0) + 1
                        if (ip not in heard_once and ip not in boot_checked):
                            boot_checked.add(ip)
                            if not _icmp_alive(ip, timeout_s=1.0):
                                boot_absent.add(ip)
                        # A bridged strip that has missed enough probes to count as "was down"
                        # is pinged once. If it still answers ping it never went anywhere -- the
                        # venue's wifi lost our probe replies (Bryan's, 2026-09-26: 27-45% reply
                        # rate, 1,305 re-arms in 75 minutes, each a visible blink on an H61D3).
                        # A strip that really power-cycled is off the wifi for ~10s and fails
                        # the ping, so it still gets its re-arm when it comes back.
                        # 2026-12-19: this used to be bridged strips only. The Pi's own
                        # network lost probe replies just the same (two strips re-armed every
                        # 2-4 min all day, both pinging fine from the Pi), so it covers every strip.
                        if misses[ip] == threshold and _icmp_alive(ip, timeout_s=2.0):
                            misses[ip] = 0
            except Exception as e:
                # Was a bare `pass`. This loop is the only thing that re-arms a strip, so an
                # exception in it does not degrade gracefully -- it silently stops recovery for
                # the rest of the run, looking exactly like "the strips just never came back".
                # Found 2026-09-21 the hard way: adding one line that touched an attribute a test
                # stub lacked turned the whole loop into a no-op, and the only symptom anywhere
                # was two tests reporting an empty re-arm list. Deduped by message so a permanent
                # fault costs one line, not one every STRIP_WATCH_S.
                msg = "%s: %s" % (type(e).__name__, e)
                if msg != self._strip_watch_last_err:
                    self._strip_watch_last_err = msg
                    _diag_record("STRIPWATCH", "loop error, re-arm is not running — " + msg)

    def _dispatch_real(self, index, r, g, b, on, force=False, resting=False):
        """Write to the real driver, honoring this device's fixed output delay (resolved per-SKU
        into self._dev_delay — see _resolve_device_delays). delay==0 — the default for every
        device except a multi-segment strip — writes straight through with no added latency.

        A row flagged disabled (see _resolve_disabled_rows) or a device whose SKU is excluded
        in the Devices panel (see _resolve_disabled_skus) is frozen at whatever it was last
        showing — every further write is dropped here, the single common sink every bulb write
        (_set_light, _set_indices, _set_all) funnels through. Mapping's own direct UDP sends
        bypass this entirely (by design — a disabled row still has to be usable for calibration).

        `resting` (Beat Light): this is a DARK_REST_SCENES background-rest color, not the
        scene's own hero pixel — never boost it on a beat, see GoveeDriver._resting."""
        if index in self._disabled_row_indices or index in self._disabled_sku_indices:
            return
        if self.spot_lights:
            r, g, b, on = self._disco_light_override(index, r, g, b, on)   # dedicated lights
        if self._stale_writer():
            return          # a superseded scene's frame — see _stale_writer
        # Crossfade arbitration for the BULK paths. _set_slot already makes the outgoing scene
        # back off a slot the incoming scene has claimed, but _set_all / _set_indices / _set_raw
        # reach here without passing through it. So an outgoing location scene (All, Front, ...)
        # kept repainting every bulb while the incoming scene painted the ones it had revealed,
        # and the two alternated at the 50ms send cap for the whole crossfade window. Measured
        # 2026-09-15 on --sim, All -> Subdivide: 800 outgoing _set_all writes vs 376 incoming in
        # 2.5s, 108 colour blips — the "flashes a few lights a weird colour, then suddenly lights
        # up" roll-out. Same rule as _set_slot, applied at the one sink every bulb write shares.
        if (not force and getattr(self, '_reveal_claimed', None)
                and getattr(self._tls, 'gen', -1) == self._outgoing_gen
                and time.monotonic() < self._outgoing_deadline):
            slots = self._dev_slot_list(index)
            if slots and slots[0] in self._reveal_claimed:
                return
        delay = self._dev_delay.get(index, 0.0)
        if delay <= 0:
            self.real.set_light(index, r, g, b, on, force=force, resting=resting)
            return
        dq = self._bulb_delay_buf.setdefault(index, deque())
        dq.append((time.monotonic(), r, g, b, on, force, resting))
        while len(dq) > 400:
            dq.popleft()

    def _bulb_delay_flush_loop(self):
        """Companion to _dispatch_real: releases queued bulb writes once they're old enough to
        satisfy their device's delay. Nothing queues here at all unless a device's delay has been
        explicitly calibrated above 0 in the Devices menu."""
        while not self._delay_flush_stop.is_set():
            _loop_cpu("bulbdelay")
            try:
                now = time.monotonic()
                for dev, dq in list(self._bulb_delay_buf.items()):
                    delay = self._dev_delay.get(dev, 0.0)
                    send = None
                    while dq and dq[0][0] <= now - delay:
                        send = dq.popleft()
                    if send is not None:
                        _, r, g, b, on, force, resting = send
                        self.real.set_light(dev, r, g, b, on, force=force, resting=resting)
            except Exception:
                pass
            self._delay_flush_stop.wait(0.03)

    IDLE_REASSERT_S = 4.0   # every bulb hears its true color at least this often, whatever the scene

    def _idle_reassert_loop(self):
        """Guarantee that every bulb hears its true color at least every IDLE_REASSERT_S.

        Every bulb an animating scene paints heals a dropped packet for free, because another
        frame is always coming. The bulbs with no retry behind them are the ones nothing is
        writing: the whole stage under a STATIC scene (Off, All, a held solid — one write per
        bulb and then silence, which dirty-tracking guarantees stays silence), and the untouched
        bulbs of a scene that only writes the slots it changes. Both look identical from the
        bulb's side, and both are exactly when a bulb that was briefly off the air — Govee bulbs
        drop and rejoin on their own, and someone unplugs one now and then — misses its write and
        keeps the old color until the operator happens to change scenes.

        So the trigger is per-bulb silence, not stage-wide idleness (which was the 2026-09-08
        first cut and missed the second case entirely). A bulb the scene is painting is never
        stale and never gets an extra packet; worst case is one packet per unpainted bulb per
        interval. That also means a wedged scene thread — frames stopped, scene still "current" —
        gets the stage repainted rather than frozen, without this loop having to reason about
        _last_frame_t at all.

        Suppressed while Map is open, for the same reason the strip re-arm probe is (see
        _strip_rearm_loop): mapping drives bulbs with its own direct UDP sends that deliberately
        bypass the normal write path, so re-pushing the scene's color underneath an identify
        blink would fight the operator for control of the very bulb they are trying to find.

        A transient exception must never kill it — same pattern as _tapchase_loop."""
        while not self._idle_reassert_stop.is_set():
            _loop_cpu("idlereassert")
            try:
                if self.real and not self._mapping_active:
                    strip_ips = {self.light_map[i] for i in self._strip_indices
                                 if i < len(self.light_map) and self.light_map[i] is not None}
                    self.real.reassert_stale(self.IDLE_REASSERT_S, skip_ips=strip_ips)
            except Exception as e:
                _crash_log(f"idle_reassert tick error (continuing): {e!r}")
            self._idle_reassert_stop.wait(self.IDLE_REASSERT_S)

    def _set_slot(self, slot, r, g, b, on=True, force=False, raw=False):
        """Paint ONE render slot (slot space). A flood slot delegates to _set_light (byte-for-byte —
        with no strip the slot index IS the device index). A strip segment mirrors segment 1 to the
        UI square and buffers its windowed color for the flush thread. raw=True writes the segment
        color EXACTLY (bypasses the brightness window) — the location rest floor is authored raw,
        same as _set_raw does for bulbs; only strip segments honor it (floods go through _set_raw)."""
        my_gen = getattr(self._tls, 'gen', -1)
        dev, seg = self._slots[slot] if slot < len(self._slots) else (slot, 0)
        # The ordinary case first: the current scene painting a strip segment with no hold, rollout,
        # wash, entry gate or handoff about. Every check below is then a no-op, see _paint_seg_plain.
        if (seg != 0 and self.PAINT_FAST and my_gen == self._gen and my_gen != self._outgoing_gen
                and not force and not raw and self.real
                and self._entry_gate is None and self._color_wash is None
                and not (self._highlight or self._highlight_fade or self._highlight_segs
                         or self._strip_roll or self._dim_off_ips)):
            t0 = self._reveal_claimed_at.get(slot) if my_gen == self._handoff_gen else 0.0
            now = time.monotonic()
            if t0 is not None and (t0 == 0.0 or now - t0 >= self._blend_s()):
                self._paint_seg_plain(slot, dev, seg, r, g, b, on, now)
                return
        if self._stale_writer(my_gen):
            return          # a superseded scene's frame — see _stale_writer
        # Strip-segment gate exemption (see SCENE_ROLLOUT's gate_strips / _gateable_slots): most
        # scenes' strip animation is independent/continuous by design and was never meant to wait
        # for the bulb-side reveal cascade to reach it — gating it anyway produced the 2026-08-26
        # "strip doesn't sparkle until stage order gets there" bug. A strip segment whose scene
        # doesn't opt into combined gating skips BOTH the crossfade-generation arbitration and the
        # reveal-gate check below entirely and always paints — it is never "not yet revealed."
        # Bulb slots (seg == 0), and every slot when gate_strips is on, keep the exact checks below.
        # An OWN_REVEAL scene is the exception to the exemption: Fireworks' comet IS a reveal
        # running along the strip, and Checkers/Split/the location entries reveal strip segments
        # one at a time too, so their segments DO need generation arbitration. Without it
        # both generations paint every already-wiped segment every frame and the last write of
        # each frame wins, which reads as the comet flickering against the old scene. With it,
        # the outgoing scene backs off a segment the moment the comet claims it and keeps
        # animating only the ones ahead of the head. There is no entry gate to hold the incoming
        # scene up, so the `else` branch below is a no-op for it.
        if seg != 0 and not self._gate_strips_flag and self.current not in self.OWN_REVEAL_SCENES:
            pass
        # Live crossfade rollout arbitration (see _set_scene_locked / _is_current): while a
        # soft handoff is in progress, the OUTGOING generation and the INCOMING generation
        # can both be calling _set_slot concurrently. The reveal gate below is the INCOMING
        # scene's own rollout pacing — it must NOT also gate the outgoing writer, or the
        # outgoing scene never gets to paint the not-yet-revealed slots it's being kept
        # alive for in the first place (the whole point of the crossfade). So generation
        # arbitration runs FIRST: the outgoing generation bypasses the gate entirely and
        # backs off only once the incoming scene has actually claimed a slot; the incoming
        # generation is the one the gate still applies to, exactly as before.
        elif my_gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline:
            if slot in self._reveal_claimed:
                return
        else:
            # Scene-entry reveal gate: before this slot's reveal time, drop the write — the
            # previous displayed state persists until the entry (dissolve/bloom/converge)
            # reaches it. Forced writes (holds, releases, off-restores) always pass.
            gate = self._entry_gate
            if gate is not None:
                g_now = time.monotonic()
                if g_now >= gate["until"]:
                    if self._entry_gate is gate:   # don't clobber a newer gate a scene switch just built
                        self._entry_gate = None
                elif not force and g_now < gate["reveal"].get(slot, 0.0):
                    return
        if (self._color_wash is not None and on and not raw and my_gen == self._gen
                and self._color_wash.get("remap")):
            r, g, b = self._wash_remap(slot, r, g, b)
        if my_gen == self._gen and my_gen == self._handoff_gen and not force:
            t0 = self._reveal_claimed_at.get(slot)
            if t0 is None:
                # First write for this slot since the new scene claimed it — blend FROM the
                # outgoing scene's current color starting now (elapsed 0), not just from the
                # second write onward, so there's no one-frame pop to the raw target first.
                t0 = time.monotonic()
                self._reveal_claimed.add(slot)
                self._reveal_claimed_at[slot] = t0
                # Newest claim, tracked here rather than max()'d out of the dict per frame —
                # Lever B's _desc_active needs it every frame and the dict is one entry per
                # slot (1500 at the 100x15 target).
                self._reveal_last_claim = t0
            elapsed = time.monotonic() - t0
            blend_s = self._blend_s()
            if elapsed < blend_s:
                pr, pg, pb = self._slot_last_color(slot)
                e = elapsed / blend_s
                e = e * e * (3 - 2 * e)   # smoothstep, same ease as _rainbow_loop's entry fade
                r = int(pr + (r - pr) * e)
                g = int(pg + (g - pg) * e)
                b = int(pb + (b - pb) * e)
        if seg == 0:
            self._set_light(dev, r, g, b, on, force=force)
            return
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        if ip is None:
            return
        # Track whether THIS write belongs to the live crossfade rollout's outgoing generation,
        # so the flush loop's entry-fade slew (_slew_toward) can exempt it — see _strip_seg_outgoing.
        if my_gen == self._outgoing_gen and time.monotonic() < self._outgoing_deadline:
            self._strip_seg_outgoing.add((ip, seg))
            self._bus_outgoing(ip, seg, True)
        else:
            self._strip_seg_outgoing.discard((ip, seg))
            self._bus_outgoing(ip, seg, False)
        # Cache the RAW (pre-boost, pre-window) scene color FIRST — the roll pump, per-segment holds,
        # and entry blends (Chase/Sparkle) all read this as "what the scene wants this segment to
        # show". Kept pre-boost so a segment drops back to the scene color (not the spotlight) the
        # moment a hold/rollout lets go of it; kept pre-window so an entry blend windows the *result*
        # once (not an already-windowed value, which would double-apply the strip curve).
        pre = (r, g, b, on)
        # Hold spotlight — three cases, in priority order:
        #   • continuous strip mid-rollout → the bright/dark wave decides this segment (full snap);
        #   • per-segment ("Strip" unchecked) hold → boost just the tapped segment;
        #   • per-segment tap-chase flash → eased in/out via _highlight_blend, keyed (dev, seg)
        #     instead of a bare dev so it only touches THIS segment (see _seg_tap_flash);
        #   • legacy fallback → only segment 1 boosts, eased in/out via _highlight_blend.
        roll = self._strip_roll.get(dev)
        held = False
        if roll is not None:
            # Spatial index, not seg - 1: on a flipped strip the two run opposite ways, and the
            # rollout's bright/dark wave should sweep across the STAGE, not backwards along the wire.
            if self._roll_seg_boosted(roll, self._slot_seg_pos.get(slot, seg - 1), time.monotonic()):
                r, g, b, on = self._highlight_color(r, g, b)
                held = True
        elif (dev, seg) in self._highlight_segs:
            r, g, b, on = self._highlight_color(r, g, b)
            held = True
        elif (dev, seg) in self._highlight_fade:
            r, g, b, on = self._highlight_blend((dev, seg), r, g, b, on)
            held = True
        elif ((dev in self._highlight or dev in self._highlight_fade)
              and self._slot_seg_pos.get(slot, seg - 1) == 0):
            r, g, b, on = self._highlight_blend(dev, r, g, b, on)
            held = True
        if seg == 1:
            self.virtual.set_light(dev, r, g, b, on)   # UI square = segment 1's color
        if self.real:
            self._last_frame_t = time.monotonic()
            self._strip_raw_buf[slot] = pre   # pre-boost scene color (see note above)
            if held:
                rr, rg, rb, ron = r, g, b, on   # spotlight bypasses the brightness cap → full 100%
                # Never a Beat Light rest pixel: a held / mic-lit segment is precisely the thing
                # being singled out, so the beat flash must keep hitting it. Binding it is also
                # load-bearing — _strip_write_seg below takes `resting` unconditionally, and both
                # of these branches used to leave it unbound, so a mic light (or a finger) on ANY
                # strip segment raised UnboundLocalError and killed the scene thread outright.
                # That is the whole of the 2026-09-13 "mic light freezes the scene" report. Exact
                # twin of the bulb-side fix in _set_light — same bug, same day, one path missed;
                # keep the two edited together.
                rrest = False
            elif raw:
                rr, rg, rb, ron = r, g, b, on   # location rest floor: exact authored level
                rrest = False                   # authored level, not the beat-rest floor
            else:
                # A bulb-string device (discrete fixtures, e.g. eave/pathway lights) uses the
                # bulb brightness floor/curve instead of the strip one — see _bulb_string_indices.
                rr, rg, rb, ron, rrest = self._bri_apply(
                    r, g, b, on, strip="dmx" if is_dmx(ip) else dev not in self._bulb_string_indices)
            self._strip_write_seg(ip, seg, rr, rg, rb, ron, resting=rrest)

    def _paint_field(self, frame):
        """Paint many slots at once: {slot: (r, g, b)}, None for a cell the scene turns off. The
        same result as _set_slot for each, which is what happens whenever anything but the scene
        has a say (a hold, rollout, wash, gate, handoff). Otherwise those checks are made once for
        the frame and each strip's segments are windowed and written in one go, in C++ when
        native/ is built. hil/test_paint_field_parity.py compares it with _set_slot."""
        gen = getattr(self._tls, 'gen', -1)
        # (a test listening in on _set_slot, or replacing it, must still see every light)
        plain = (self.PAINT_FAST and getattr(self._set_slot, '__func__', None) is SceneEngine._set_slot
                 and self._strip_indices and gen == self._gen and gen != self._outgoing_gen
                 and self.real and self._entry_gate is None and self._color_wash is None
                 and self.current != 'off' and self.current != 'hollywood'
                 and not (self._highlight or self._highlight_fade or self._highlight_segs
                          or self._strip_roll or self._dim_off_ips or self._strip_seg_outgoing))
        if plain and gen == self._handoff_gen:
            plain = (all(s in self._reveal_claimed_at for s in frame)
                     and time.monotonic() - self._reveal_last_claim >= self._blend_s())
        done = ()
        if plain:
            done = set()
            for dev, order in self._strip_orders():
                if self._paint_strip(frame, dev, order):
                    done.update(order)
        for slot, c in frame.items():
            if slot not in done:
                if c is None:
                    self._set_slot(slot, 0, 0, 0, on=False)
                else:
                    self._set_slot(slot, c[0], c[1], c[2])

    def _strip_orders(self):
        """[(device, its slots in SEGMENT order)] for every device with segments 1..n. A flipped
        strip's slots run the other way round, so slot order is not segment order."""
        slots = self._slots
        hit = self._strip_orders_hit
        if hit is None or hit[0] is not slots or hit[1] != len(slots):
            devs = {}
            for slot, (dev, seg) in enumerate(slots):
                if seg:
                    devs.setdefault(dev, {})[seg] = slot
            hit = self._strip_orders_hit = (slots, len(slots), [
                (dev, [m[k] for k in sorted(m)]) for dev, m in devs.items() if sorted(m) == list(range(1, len(m) + 1))])
        return hit[2]

    def _paint_strip(self, frame, dev, order):
        """_paint_field for one strip. False = not a plain case, nothing was touched."""
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        n, bus = len(order), self._strip_bus
        if (ip is None or is_dmx(ip) or dev in self._bulb_string_indices or self._strip_n.get(ip, 1) != n
                or bus is None or n > STRIP_MAX_SEGS):
            return False
        at, buf, rbuf = bus.slot_of.get(ip), self._strip_buf.get(ip), self._strip_rest_buf.get(ip)
        if at is None or buf is None or rbuf is None or len(buf) != n or len(rbuf) != n:
            return False
        keys = self._strip_keys.get(ip)
        if keys is None or len(keys) != n:
            keys = self._strip_keys[ip] = [(ip, s + 1) for s in range(n)]
        if True in map(self._bus_outg_last.get, keys) or None in map(self._bus_outg_last.get, keys):
            return False
        try:
            cols = [frame[s] for s in order]
        except KeyError:
            return False                            # the scene paints only part of this strip
        gaps = None in cols
        full = [c or (0, 0, 0) for c in cols] if gaps else cols
        try:
            raw = bytes(itertools.chain.from_iterable(full))
        except (ValueError, TypeError):
            return False                            # not whole numbers in 0..255: _set_slot's business
        if len(raw) != n * 3:
            return False
        tbl = self._bri_new_v_table(True)[0]
        if self._native_window is None:
            self._native_window = sw.native_window() or False
        if self._native_window:
            out, dark = self._native_window(raw, n, tbl, self.live_color)
        else:
            out, dark = self._window_py(full, tbl)
        new, rest = list(zip(out[0::3], out[1::3], out[2::3])), [False] * n
        if gaps or dark:
            cr, cg, cb, on, resting = self._bri_apply(0, 0, 0, False, strip=True)
            gap = (int(cr), int(cg), int(cb)) if on else (0, 0, 0)
            for i in range(n):
                if cols[i] is None or (dark and dark[i]):
                    new[i], rest[i] = gap, resting
            out = bytes(itertools.chain.from_iterable(new))
        c = cols[0]
        self.virtual.set_light(dev, *((0, 0, 0, False) if c is None else (c[0], c[1], c[2], True)))
        self._last_frame_t = time.monotonic()
        self._strip_raw_buf.update(zip(order, [(0, 0, 0, False) if c is None else (c[0], c[1], c[2], True)
                                               for c in cols]))
        with self._strip_lock:
            buf, rbuf = self._strip_buf.get(ip), self._strip_rest_buf.get(ip)
            if buf is None or rbuf is None or len(buf) != n or len(rbuf) != n:
                return False                        # resized since the look above
            same = sum(map(operator.eq, buf, new)) if rbuf == rest else \
                sum(1 for i in range(n) if buf[i] == new[i] and rbuf[i] == rest[i])
            buf[:] = new
            rbuf[:] = rest
        _PHASE["seg_offered"] += n
        _PHASE["seg_skipped"] += same
        if same != n:
            o = at * STRIP_MAX_SEGS * 3
            bus.frame[o:o + n * 3] = out
            if list(map(self._bus_rest_last.get, keys)) != rest:
                for i in range(n):
                    self._bus_write_rest(ip, i + 1, rest[i])
        return True

    def _window_py(self, cols, tbl):
        """NativeWindow in Python: _bri_apply's lit case for a strip, over a list of colours."""
        out, dark = [], None
        for i, (r, g, b) in enumerate(cols):
            m = max(r, g, b)
            v = tbl[m]
            if v < 0.0:
                dark = dark or bytearray(len(cols))
                dark[i] = 1
                out += (0, 0, 0)
                continue
            if m - min(r, g, b) <= 2:
                r, g, b = self.live_color
                m = max(r, g, b)
                if m <= 0:
                    r = g = b = m = 255
            k = (v * 255.0) / m
            out += (int(r * k), int(g * k), int(b * k))
        return bytes(out), dark

    _strip_orders_hit = None
    _native_window = None   # strip_worker.NativeWindow, or False when native/ is not built
    PAINT_FAST = True       # False = every segment takes _set_slot's full path (same result, slower)

    def _paint_seg_plain(self, slot, dev, seg, r, g, b, on, now):
        """_set_slot for a strip segment when nothing but the scene has a say in it: the tail of
        that function with its no-op steps left out and _bri_apply's lit case written in line.
        On long strips this runs hundreds of times a frame and is most of a scene's cost.

        It must leave EVERYTHING as the full path would: hil/test_paint_fast_parity.py runs both
        side by side. A change to _set_slot, _bri_apply or _strip_write_seg belongs here too."""
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        if ip is None:
            return
        key = (ip, seg)
        if self._strip_seg_outgoing:
            self._strip_seg_outgoing.discard(key)
        if self._bus_outg_last.get(key) is not False:
            self._bus_outgoing(ip, seg, False)
        if seg == 1:
            self.virtual.set_light(dev, r, g, b, on)
        self._last_frame_t = now
        self._strip_raw_buf[slot] = (r, g, b, on)
        rest, scene = False, self.current
        plain = not is_dmx(ip) and dev not in self._bulb_string_indices
        v = -1.0
        if on and plain and scene != 'off' and scene != 'hollywood':
            hit = self._bri_tbl.get(True)
            if hit is not None and hit[0] == (self.bri_min_strip, self.bri_max_strip):
                hi = r if r >= g else g
                lo = g if r >= g else r
                if b > hi:
                    hi = b
                elif b < lo:
                    lo = b
                if hi - lo > 2:
                    v = hit[1][hi]
        if v >= 0.0:
            k = (v * 255.0) / hi
            r, g, b = int(r * k), int(g * k), int(b * k)
        elif not on and scene not in self.DARK_REST_SCENES and scene != 'off' and scene != 'hollywood':
            r = g = b = 0           # a gap stays black
        else:                       # a resting or grey one, a wired light, or the table needs building
            r, g, b, on, rest = self._bri_apply(r, g, b, on, strip="dmx" if is_dmx(ip) else plain)
        # _strip_write_seg, in line. Reading without the lock is fine for "already showing exactly
        # this": nothing is written then. A write takes the lock and looks the buffers up again.
        n = self._strip_n.get(ip, 1)
        if seg > n:
            return
        col, i = (r, g, b) if on else (0, 0, 0), seg - 1
        _PHASE["seg_offered"] += 1
        buf, rbuf = self._strip_buf.get(ip), self._strip_rest_buf.get(ip)
        if buf is None or rbuf is None or len(buf) != n or len(rbuf) != n:
            _PHASE["seg_offered"] -= 1
            self._strip_write_seg(ip, seg, r, g, b, on, resting=rest)       # it builds them
            return
        if buf[i] == col and rbuf[i] == rest:
            _PHASE["seg_skipped"] += 1
            return
        with self._strip_lock:
            buf, rbuf = self._strip_buf.get(ip), self._strip_rest_buf.get(ip)
            same = buf is not None and rbuf is not None and len(buf) == n and len(rbuf) == n
            if same:
                buf[i] = col
                rbuf[i] = rest
        if not same:                # resized or swapped since the look above: start over on the full path
            _PHASE["seg_offered"] -= 1
            self._strip_write_seg(ip, seg, r, g, b, on, resting=rest)
            return
        bus = self._strip_bus
        at = bus.slot_of.get(ip) if bus is not None else None
        if at is not None and seg <= STRIP_MAX_SEGS:
            o = (at * STRIP_MAX_SEGS + i) * 3
            bus.frame[o:o + 3] = col
        else:
            self._bus_write_seg(ip, seg, col, n)
        if self._bus_rest_last.get(key) != rest:
            self._bus_write_rest(ip, seg, rest)

    def _slot_last_color(self, slot):
        """What this slot is showing RIGHT NOW, for the crossfade rollout's blend source —
        the strip raw buffer for a strip segment (kept live by the still-animating outgoing
        thread), or the virtual/UI state for a flood. Not the gate's frozen concept; this is
        read fresh at blend time so the fade genuinely starts from the outgoing scene's
        current frame, not a snapshot taken at switch time."""
        dev, seg = self._slots[slot] if slot < len(self._slots) else (slot, 0)
        if seg != 0:
            pre = self._strip_raw_buf.get(slot)
            if pre is not None:
                r, g, b, on = pre
                return (r, g, b) if on else (0, 0, 0)
        st = self.virtual.state()
        if dev < len(st):
            d = st[dev]
            return (d["r"], d["g"], d["b"]) if d.get("on", True) else (0, 0, 0)
        return (0, 0, 0)

    @staticmethod
    def _saw_frac(t0, tau, now):
        """Sawtooth freshness for the brightness envelope: 1.0 the instant a light changed (at t0),
        falling linearly to 0.0 at t0+tau (its next due change), clamped. Instant attack + linear
        release = the sawtooth. tau<=0 → always full (no decay)."""
        if tau <= 0:
            return 1.0
        x = (now - t0) / tau
        if x <= 0.0:
            return 1.0
        return 0.0 if x >= 1.0 else (1.0 - x)

    def _set_slot_env(self, slot, r, g, b, frac, on=True, peak=1.0):
        """Paint a slot at sawtooth-freshness `frac` (1.0 = just-changed flash, 0.0 = fully decayed).
        Authors the color's VALUE into [BRI_REF_MIN..peak] (hue preserved) BEFORE _set_slot, so the
        global window then maps the flash to the max thumb and the floor to the min thumb — the two
        brightness thumbs double as the envelope's ceiling/floor, no extra depth control needed.
        `peak` lowers the flash ceiling for colors that read too hot (near-white drives all three
        RGB channels, so checkers caps its complement group below full)."""
        m = max(r, g, b)
        if m > 0:
            f = 0.0 if frac < 0.0 else (1.0 if frac > 1.0 else frac)
            target_v = self.BRI_REF_MIN + (peak - self.BRI_REF_MIN) * f
            scale = (target_v * 255.0) / m
            r = int(r * scale); g = int(g * scale); b = int(b * scale)
        self._set_slot(slot, r, g, b, on)

    # ── Lever B: segment recipes ────────────────────────────────────────────
    def _blend_s(self):
        """How long _set_slot eases a newly claimed slot from the outgoing scene's colour.

        Two callers, and they MUST agree: _set_slot, which runs the blend, and _desc_active,
        which has to refuse to describe a segment while one is running. See the note there for
        what happens when they disagree."""
        return (self.CHASE_SPARKLE_BLEND_S if self.current in self.LONG_BLEND_SCENES
                else self.BLEND_S)

    def _desc_active(self):
        """Whether the workers may own envelope evaluation on THIS frame.

        Deliberately conservative, and it says no to a whole frame rather than reasoning per
        segment. Everything listed below is machinery that lives in the main process and
        overrides a segment's plain colour inside _set_slot — holds, the rollout wave,
        crossfade blends, the scene-entry reveal gate. A described segment is one nothing else
        is touching; the moment anything is, we simply pay the old per-frame cost, which is
        what the rig did until now anyway and is by definition affordable.

        The two scene-level exclusions are not conservatism but correctness: 'off' bypasses the
        brightness window entirely, and DARK_REST_SCENES substitute a min-thumb rest floor for
        cells the scene turned off, which is not expressible as a table ENTRY (the worker's
        published table only carries the LIT path) — see hil/test_envelope_parity.py.

        DESC_DARK_REST_SCENES is the exemption to that second rule: the rest level is published
        alongside the table as a colour, so a scene in that set may describe its dark cells with
        DESC_MODE_REST instead of being refused. It is an allow-list, not a blanket lift — a
        DARK_REST scene that animates its dark cells some other way would still be wrong."""
        if not self.strip_recipes_enabled:
            self._desc_veto = "off"
            return False
        if self._strip_bus is None:
            self._desc_veto = "no-bus"
            return False
        if self.current == 'off' or (self.current in self.DARK_REST_SCENES
                                     and self.current not in self.DESC_DARK_REST_SCENES):
            self._desc_veto = "scene"
            return False
        if self._highlight or self._highlight_fade or self._highlight_segs or self._strip_roll:
            self._desc_veto = "hold" if not self._strip_roll else "roll"
            return False                    # a hold or rollout owns some segment
        if self._entry_gate is not None:
            self._desc_veto = "entry-gate"
            return False                    # scene-entry reveal is still pacing writes
        w = self._color_wash
        if w is not None and time.monotonic() < w["until"] + w.get("blend", self.BLEND_S):
            # A colour press is washing across: strips paint through _set_slot (and its remap)
            # until it has passed, as they do during an entry.
            self._desc_veto = "wash"
            return False
        if time.monotonic() < self._outgoing_deadline:
            self._desc_veto = "crossfade"
            return False                    # a crossfade has two writers
        # A slot claimed within the scene's blend length is still being eased FROM the
        # outgoing scene's colour by _set_slot itself. That blend is per-slot state in the main
        # process and cannot be expressed as a recipe, so no frame is described until the newest
        # claim has landed.
        #
        # It has to be the SAME length _set_slot uses, which is why both go through _blend_s()
        # rather than naming a constant here. Chase and Sparkle ease over CHASE_SPARKLE_BLEND_S
        # (2.0s), not the generic BLEND_S (0.2s), so with BLEND_S here the workers took their
        # segments over one tenth of the way into the fade and painted the finished colour: the
        # strips popped straight to full while the bulbs kept easing. That is both scenes losing
        # their roll-out the moment they moved onto recipes, reported 2026-09-16.
        if (time.monotonic() - self._reveal_last_claim) < self._blend_s():
            self._desc_veto = "blend"
            return False
        self._desc_veto = ""
        return True

    def _desc_clear_all(self):
        """Hand every segment back to the frame array. Idempotent and cheap."""
        was_live = self._desc_live
        self._desc_live = False
        # Nothing evaluates the gate outside a recipe scene's own loop, so leaving the last
        # verdict standing pairs desc_segs 0 with desc_veto "" — "allowed, and yet none" —
        # which reads like a bug in the engine rather than "not asked". Say so instead; the
        # next described frame overwrites this within one tick.
        self._desc_veto = "n/a"
        self._desc_state.clear()
        bus = self._strip_bus
        if bus is not None:
            bus.clear_desc_all()
        if was_live:
            # While the workers owned these segments, _strip_buf stopped tracking what they
            # were actually showing — it still holds whatever main last wrote, which may be
            # many seconds and many frames stale. _strip_write_seg dedupes against exactly that
            # buffer, so without this the first repaint of a segment whose colour happens to
            # match the stale entry is SKIPPED, and it sticks on the worker's last frame
            # forever. That is [[stuck-light-dirty-tracking-2026-09-08]] again, from the other
            # direction: a buffer that records what was SENT is only true while sends continue.
            with self._strip_lock:
                self._strip_buf.clear()

    def _desc_ui_color(self, ip, seg, now=None):
        """What a described segment is showing RIGHT NOW, evaluated for the UI.

        The workers own these segments' frames, so nothing in this process paints them and
        _strip_buf goes stale the moment a recipe goes live — /state would show a frozen strip
        while the real one animated perfectly. Rather than have the workers write their output
        back across the bus at 40Hz purely so a display can read it, main re-evaluates the
        recipe it wrote, at /state's own few-Hz rate.

        Same arithmetic the worker runs, called through strip_worker so there is one
        implementation and not a third — see hil/test_envelope_parity.py. Returns None if this
        segment is not described, and the caller falls back to _strip_buf as before."""
        rec = self._desc_state.get((ip, seg))
        if rec is None:
            return None
        tbl = self._bri_tbl.get(True)
        if tbl is None:
            return None
        if isinstance(rec, tuple) and rec and rec[0] == "comet":
            # Same arithmetic the worker runs, called through strip_worker so there is one
            # implementation — see _desc_ui_color's docstring.
            ct = self._desc_comet_tbl
            if ct is None:
                return None
            return sw._comet_rgb(rec[1], rec[2], ct, tbl[1], self.live_color,
                                 self._rest_rgb(tbl[2], tbl[3], True),
                                 time.monotonic() if now is None else now,
                                 self._desc_comet_period)
        if rec == "rest":
            # A resting segment shows the static rest colour, so there is nothing to evaluate —
            # but it must still be answered here, or the UI falls back to _strip_buf and shows
            # whatever colour the segment had before it went dark, frozen, for as long as it
            # stays dark. tbl is (key, table, ceiling, eff_min).
            return self._rest_rgb(tbl[2], tbl[3], True)
        r, g, b, t0, tau, peak = rec
        frac = sw._saw_frac(t0, tau, time.monotonic() if now is None else now)
        er, eg, eb = sw._env_rgb(r, g, b, frac, peak)
        cr, cg, cb, on = sw._bri_lut_apply(er, eg, eb, tbl[1], self.live_color)
        return (cr, cg, cb) if on else (0, 0, 0)

    def _desc_target(self, slot):
        """Resolve a render slot to the (bus_slot, seg) a recipe would address, or None.

        None means "paint this one the old way": a flood/bulb slot, an unmapped device, a
        bulb-string device (it uses the bulb brightness curve, not the strip table the worker
        holds), or a rig with no workers. Factored out of _desc_write because a scene that
        skips repainting in the steady state has to know which of its slots the workers are
        covering WITHOUT writing anything -- the bulbs in the same group still need painting
        every frame or their envelope freezes mid-decay."""
        bus = self._strip_bus
        if bus is None:
            return None
        dev, seg = self._slots[slot] if slot < len(self._slots) else (slot, 0)
        if seg == 0 or dev in self._bulb_string_indices:
            return None
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        if ip is None:
            return None
        bus_slot = bus.slot_of.get(ip)
        if bus_slot is None:
            return None
        return bus_slot, seg, ip

    def _desc_clear(self, slot):
        """Drop ONE slot's recipe, handing that segment back to the frame array.

        Checkers needs this and Disco never did: its two groups TRADE roles every beat, so a
        segment that was running the complement's decay envelope becomes a flat primary-colour
        cell on the next swap. Without a per-segment clear the worker would keep evaluating the
        old envelope underneath the new flat colour and the cell would keep pulsing -- the
        "a recipe outlives a stale frame" hazard, which is permanent precisely because nothing
        overwrites a recipe the way the next frame overwrites a colour."""
        t = self._desc_target(slot)
        if t is None:
            return
        bus_slot, seg, ip = t
        self._strip_bus.clear_desc(bus_slot, seg)
        self._desc_state.pop((ip, seg), None)

    def _desc_write_rest(self, slot):
        """Describe one slot's segment as a DARK_REST_SCENES background rest.

        The counterpart to _desc_write for a cell the scene turned OFF. Cheap on purpose: no
        colour and no clock cross the bus, because every resting segment on the stage shows the
        same published rest colour (see _desc_publish_bri). Written when the segment GOES dark,
        not every frame — which is the whole saving, since a mostly-dark scene spends most of
        its render loop repainting black over black.

        Also stamps the Beat Light rest flag, which main still owns: the workers read it every
        tick to decide which pixels the per-beat flash skips, and with recipes live nothing else
        in this process is writing that segment any more. Returns False if this slot cannot be
        described, exactly like _desc_write, and the caller then paints it the old way."""
        bus = self._strip_bus
        if bus is None:
            return False
        if self._stale_writer(getattr(self._tls, 'gen', -1)):
            return False                    # see _desc_write for why a late RECIPE is worse
        t = self._desc_target(slot)
        if t is None:
            return False
        bus_slot, seg, ip = t
        bus.write_desc_rest(bus_slot, seg)
        # A rest pixel is background, never the scene's hero pixel — same value _bri_apply
        # returns for this cell, arrived at without needing the scene's own colour.
        self._bus_write_rest(ip, seg, self.current in self.PULSE_HERO_SCENES)
        self._desc_state[(ip, seg)] = "rest"
        return True

    def _desc_publish_comet(self, grad, fall, tail_len, period=0.0):
        """Make sure the workers hold the CURRENT Fireworks tail. Safe to call per frame.

        The tail moves only when the blast colour, the drift span or the strip's tail length
        does — i.e. once per blast — so the key short-circuits every other frame. Published
        rather than re-derived for the same reason as the brightness table: the gradient is a
        hue sweep, and a worker re-deriving it would need colorsys per segment per tick, which
        is the per-frame cost this whole design exists to remove."""
        bus = self._strip_bus
        if bus is None:
            return
        key = (tail_len, grad[0], grad[-1], fall[-1] if fall else 0.0, len(grad), period)
        if key == self._desc_comet_key:
            return
        bus.set_comet_table(grad, fall, tail_len, period)
        self._desc_comet_key = key
        self._desc_comet_period = period
        # Kept FLAT, the way the bus stores it and the way _comet_rgb indexes it. Keeping the
        # per-cell triples here instead would read three channels of the wrong tail cell — and
        # only ever in the UI, which is the one place nobody would notice it was wrong.
        self._desc_comet_tbl = (tail_len, [c for px in grad for c in px], fall)

    def _desc_write_comet(self, slot, t0_mono, rate):
        """Describe one slot's segment as a point on Fireworks' comet path.

        t0 arrives on the MONOTONIC clock here, unlike _desc_write's wall clock: the comet's
        position is tracked in monotonic time by _fireworks_strips already (it is a physical
        travel time, not a musical one), so converting to wall and back would only add a chance
        to get it wrong. Returns False if this slot cannot be described."""
        bus = self._strip_bus
        if bus is None:
            return False
        if self._stale_writer(getattr(self._tls, 'gen', -1)):
            return False                    # see _desc_write for why a late RECIPE is worse
        t = self._desc_target(slot)
        if t is None:
            return False
        bus_slot, seg, ip = t
        bus.write_desc_comet(bus_slot, seg, t0_mono, rate)
        # A comet segment is the scene's hero pixel wherever it is lit, and its own dark stretch
        # between comets is background. The flash cares about the moment, not the recipe, and
        # nothing in main is painting this segment any more — so mark it resting and let
        # DARK_REST_MIN's floor carry it, exactly as an unlit cell would be.
        self._bus_write_rest(ip, seg, self.current in self.PULSE_HERO_SCENES)
        self._desc_state[(ip, seg)] = ("comet", t0_mono, rate)
        return True

    def _desc_write(self, slot, r, g, b, t0_wall, tau, peak=1.0, resting=False):
        """Describe one render slot's segment as a sawtooth envelope.

        t0 arrives on the WALL clock, because that is what the scene loops keep their
        change-times on (time.time()), and leaves on CLOCK_MONOTONIC, because that is the only
        clock shared with the worker process and the only one that cannot step. Converted here,
        once per behaviour change, rather than at either end — the scene loops should not have
        to know a second clock exists, and the worker must never see anything but monotonic.

        Returns False if this slot cannot be described (not a strip segment, unmapped, or a
        bulb-string device, which uses the bulb brightness curve and not the strip table the
        worker was given); the caller then paints it the old way."""
        bus = self._strip_bus
        if bus is None:
            return False
        # Same gate _set_slot opens with, and for a sharper reason. A superseded scene thread
        # only notices at its next loop top, so it can still be mid-frame when the switch
        # happens — and a COLOUR that lands late is overwritten by the new scene's next frame,
        # while a RECIPE that lands late keeps being evaluated by a worker forever. Measured on
        # the rig: 2 segments were still carrying disco's envelope after a switch to pulse.
        if self._stale_writer(getattr(self._tls, 'gen', -1)):
            return False
        t = self._desc_target(slot)
        if t is None:
            return False
        bus_slot, seg, ip = t
        t0_mono = time.monotonic() - (time.time() - t0_wall)
        bus.write_desc(bus_slot, seg, (r, g, b), t0_mono, tau, peak)
        # Clears a rest flag the same segment may be carrying from when it was dark — a lit
        # segment in a PULSE_HERO scene is the hero pixel, and leaving the flag set would make
        # Beat Light skip exactly the pixels it exists to flash.
        self._bus_write_rest(ip, seg, resting)
        # Kept so /state can show what this segment is doing without the workers having to
        # write their frames back across the bus — see _desc_ui_color.
        self._desc_state[(ip, seg)] = (r, g, b, t0_mono, tau, peak)
        return True

    def _desc_publish_bri(self):
        """Make sure the workers hold the CURRENT strip brightness table. Safe to call per frame.

        Two things can invalidate what they hold, and only one of them is the table: the thumb
        positions (which _bri_new_v_table already caches on) and live_color, which _bri_apply
        borrows for a greyscale pixel and which moves independently of any thumb. Both are in
        the key, so a stale window can outlive at most the frame it changed on.

        The publish itself is 256 doubles and a generation bump — rare, because the key only
        moves when a thumb is dragged (eased, so a short burst) or the scene colour changes."""
        bus = self._strip_bus
        if bus is None:
            return
        live = self.live_color
        # The scene is in the key because the strip rest colour depends on it (_rest_rgb).
        key = (self.bri_min_strip, self.bri_max_strip, live,
               self.current in self.STRIP_BLACK_GAP_SCENES)
        if key == self._desc_bri_key:
            return
        tbl, ceiling, eff_min = self._bri_new_v_table(True)
        # The DARK_REST_SCENES rest colour rides along (see strip_worker.DESC_MODE_REST). It is
        # a function of exactly the same two things as the table — the thumbs and live_color —
        # so the key above already covers it, and publishing it here rather than letting the
        # worker re-derive it keeps _dark_rest_rgb's clamp in one place.
        bus.set_bri_table(tbl, ceiling, live, self._rest_rgb(ceiling, eff_min, True))
        self._desc_bri_key = key

    def _cell(self, i):
        """Grid cell (col, row) of a flood index. Multi-row uses divmod(i, C); 2-row is the real
        back/front grid (back = [0, half) on row 0, front = [half, n) on row 1 — same model as
        _grid_pos / the UI map), so distance/center math never spans both rows on one flat axis;
        1-row is a flat single axis (col=i, row=0)."""
        if self._multi_row():
            C = self._cols()
            row, col = divmod(i, C)
            return (col, row)
        if self._two_rows():
            half = self._n_geom() // 2
            return (i, 0) if i < half else (i - half, 1)
        return (i, 0)

    def _grid_pos(self, idx):
        """User-visible (col, row, n_cols, n_rows) of a device — the grid as drawn in the UI. R≥3 is
        the true C×R grid; R==2 the historical back/front split (2 rows); R==1 a single row. Used to
        place the strip's POSITIONAL arrow (see _strip_arrow)."""
        R = max(1, self.row_layout)
        n = self._n_geom()
        if self._multi_row():
            C = self._cols()
            row, col = divmod(idx, C)
            return col, row, C, R
        if self._two_rows():
            half = n // 2                      # back = [0, half), front = [half, n)
            if idx < half:
                return idx, 0, max(half, 1), 2
            return idx - half, 1, max(n - half, 1), 2
        return idx, 0, max(n, 1), 1

    def _row_edge_weight(self, si, row_len):
        """0.0 at a row's center slot, 1.0 at its outer ends — left/right distance from
        center, in SLOT space (works identically whether the row is bulbs, strip segments,
        or a mix, and for both 1-row and multi-row rigs since it's computed per-row). Used
        by Subdivide to lerp stride/decay/brightness by position instead of a hard zone cut.

        WARNING (2026-09-21): "works identically whether the row is bulbs, strip segments, or a
        mix" is FALSE when the rows come from _rows_slots() on a rig with vertical strips. Those
        are pseudo-rows bucketed by y (89 of them, 1-5 slots each, on the live map), not stage
        rows, so this returns 0.0 for a lone segment and up to 1.0 for the same segment as soon
        as a neighbouring strip happens to share its y — a hard flip partway down a strip. That
        was Mirror's seam bug; Mirror now uses _radial_map() and this has no caller in a
        _rows_slots() context. Anything spatial wants _radial_map / _field_u_map / _grid_pos."""
        if row_len <= 1:
            return 0.0
        center = (row_len - 1) / 2.0
        return min(1.0, abs(si - center) / center)

    def _row_depth_weight(self, ri, n_rows):
        """0.0 at the middle row (by depth/index), 1.0 at the front-most/back-most row —
        same shape as _row_edge_weight but along the row axis (depth) instead of the
        within-row axis (left/right). Used by Subdivide's front/back-vs-center split."""
        if n_rows <= 1:
            return 0.0
        center = (n_rows - 1) / 2.0
        return min(1.0, abs(ri - center) / center)

    def _strip_arrow(self, idx):
        """Which way a grid-extension strip RUNS from its plug: ('h', +1) runs right (plugged at
        its left end), ('h', -1) runs left (plugged at its right end). Every strip lies flat
        along its row; there are no vertical strips any more.

        CENTRE-OUT (2026-10-01). A strip is assumed plugged in on the side facing the middle of
        the stage and to run outward: left of centre runs left, right of centre runs right. That
        is how the ropes are rigged ("plugged in in the center, exploding outward"). The old
        model gave every strip its plug on the left as far as the line scenes were concerned
        (Rainbow, Split, the left/right rollouts walk slots in build order), so the left one of
        a centre pair ran backwards and left a seam where the two plugs meet. The field scenes
        meanwhile saw interior strips as VERTICAL columns of depth that do not exist.

        A strip in the exact middle column (odd column count) runs right, unless the cell to
        its right also holds a strip: then it runs left, so a plugged-together pair meets.

        Purely positional. The Flip toggle (_strip_flipped) says "plugged at the other end"
        and is applied on top in _strip_seg_order / _strip_run_dir, never here."""
        col, row, C, R = self._grid_pos(idx)
        center = (C - 1) / 2.0
        if col < center:
            return 'h', -1
        if col > center:
            return 'h', 1
        nb = idx + 1
        if (col + 1 < C and nb in self._strip_indices
                and self._grid_pos(nb)[1] == row):
            return 'h', -1
        return 'h', 1

    def _strip_flipped(self, idx):
        """Whether the flip toggle is set: the strip is plugged in at its OUTER end, not the end
        facing the middle of the stage. Persisted in settings['strip_dir'] as a flip flag: -1 =
        flipped, +1/absent = default."""
        return self._strip_dir.get(idx, 1) < 0

    def _strip_run_dir(self, idx):
        """+1 if the strip's segment 1 is at its LEFT end (it runs right), -1 if at its right
        end. _strip_arrow's direction with the flip applied."""
        d = self._strip_arrow(idx)[1]
        return -d if self._strip_flipped(idx) else d

    def _row_x_layout(self, ext):
        """{dev: (left_x, width)} for every device cell on the stage, laid out row by row from the
        MIDDLE OF THE STAGE OUTWARD. `ext` maps each grid-extension strip to its segment count.

        A bulb (or an empty cell) is one step wide; a strip is one step per segment. Left of the
        middle, cells are laid leftward from it; right of the middle, rightward. So a row of bulbs
        keeps exactly the integer columns it always had, and a strip pushes everything beyond it
        outward instead of overlapping it. A strip in the exact middle column goes to whichever
        side _strip_arrow sends it; a bulb there straddles the middle.

        This is what lets a strip lie flat along its row at its real length (one step per
        segment, the same colour variation along it the old vertical extension gave) without
        landing on top of its neighbours."""
        n = self._n_geom()
        rows = {}
        for dev in range(n):
            col, row, C, _R = self._grid_pos(dev)
            rows.setdefault(row, (C, {}))[1][col] = dev
        out = {}
        for row, (C, by_col) in rows.items():
            w = {c: ext.get(by_col.get(c), 1) for c in range(C)}
            if C % 2 == 0:
                left, right, pl = list(range(C // 2 - 1, -1, -1)), list(range(C // 2, C)), C / 2.0 - 0.5
                pr = pl
            else:
                m = (C - 1) // 2
                dm = by_col.get(m)
                if dm in ext:
                    if self._strip_arrow(dm)[1] < 0:
                        left, right, pl = list(range(m, -1, -1)), list(range(m + 1, C)), m + 0.5
                    else:
                        left, right, pl = list(range(m - 1, -1, -1)), list(range(m, C)), m - 0.5
                    pr = pl
                else:
                    if dm is not None:
                        out[dm] = (m - 0.5, 1)
                    left, right, pl, pr = list(range(m - 1, -1, -1)), list(range(m + 1, C)), m - 0.5, m + 0.5
            x = pl
            for c in left:
                x -= w[c]
                if c in by_col:
                    out[by_col[c]] = (x, w[c])
            x = pr
            for c in right:
                if c in by_col:
                    out[by_col[c]] = (x, w[c])
                x += w[c]
        return out

    def _strip_coords(self, idx, n_seg=None):
        """The N (x, y) render points of a grid-extension strip, LEFT TO RIGHT, one step apart,
        lying flat along its row at the place _row_x_layout gave it.

        Left to right because slot BUILD ORDER is what the line scenes walk (Rainbow on 1-2 rows,
        Split's track, the left/right rollouts). Which physical segment each point drives is
        _strip_seg_order's job.

        2026-10-01: these used to march n cells outward from the mapped cell, and an interior
        column marched VERTICALLY (horizontal ones would have overlapped their neighbours). So
        on stage a front-row rope was a column of depth that does not exist, and a plugged-
        together centre pair could never meet in any field scene."""
        n = max(n_seg if n_seg is not None else self._seg_counts.get(idx, 1), 1)
        col, row = self._cell(idx)
        lay = getattr(self, '_row_x', {}).get(idx)
        x0 = lay[0] if lay is not None else col - 0.5
        # Always whole numbers (every left edge is a half-step), kept as ints: Subdivide indexes
        # by these and Checkers takes their parity.
        return [(int(round(x0 + j + 0.5)), row) for j in range(n)]

    def _strip_seg_order(self, idx, n):
        """The physical segment number (1..N) driven by each of _strip_coords' points (left to
        right). Segment 1 is the plug end: 1..N when it runs right, N..1 when it runs left.

        This is where the FLIP lives, and it is deliberately NOT a reversal of _strip_coords.
        Root cause of "Flip ⇄ doesn't change the strip's segment order" (2026-09-07): the flip
        used to reverse the COORDINATE list while _build_slots kept appending slots in physical
        segment order, so it was invisible to every scene that walks slot order. Reversing the
        segment NUMBERS keeps slot build order equal to spatial order for everyone."""
        if is_dmx(self.light_map[idx]):     # the fog machine: its left half is always on the left
            return list(range(1, n + 1))
        return list(range(1, n + 1)) if self._strip_run_dir(idx) > 0 else list(range(n, 0, -1))

    def _rows_for(self, slots):
        """Row index-lists whose named slot is in `slots`, back → front order."""
        rows = self._rows()
        names = self._row_slots()
        return [rows[r] for r in range(min(len(rows), len(names))) if names[r] in slots]

    def _stage_rows(self):
        """The Stage rows (Stage Back + Stage Front). center/mid live only here, never on the
        Audience/Background rows."""
        return self._rows_for(STAGE_SLOTS)

    def _front(self):
        if not self._multi_row():
            n = self._n_geom()
            return list(range(n)) if not self._two_rows() else list(range(n // 2, n))
        out = []
        for row in self._rows_for(FRONT_SIDE_SLOTS):
            out += row
        return out

    def _back(self):
        if not self._multi_row():
            n = self._n_geom()
            return [] if not self._two_rows() else list(range(0, n // 2))
        out = []
        for row in self._rows_for(BACK_SIDE_SLOTS):
            out += row
        return out

    def _live(self, indices):
        """Filter indices to cells with a real physical light — a mapped device, OR a cell holding
        a per-segment strip's placed segment (each segment counts as its own bulb, so a zone made
        mostly of segments isn't collapsed down to just the mapped anchors)."""
        if not self.light_map:
            return indices
        return [i for i in indices
                if i in self._per_seg_cell_slot
                or (i < len(self.light_map) and self.light_map[i] is not None)]

    @staticmethod
    def _center_slice(row, count):
        if count <= 0 or not row:
            return []
        n = len(row)
        start = (n - count) // 2
        return row[start : start + count]

    def _center_width(self):
        """Shared center-column band width used by both center and mid so they match in X (the
        center third — same proportion as the historical 1/3 reveal)."""
        C = self._cols()
        return max(1, C - 2 * (C // 3))

    def _center(self):
        if not self._multi_row():
            front = self._front()
            back  = self._back()
            bf = len(front) // 3
            cf = front[bf : len(front) - bf]
            if not back:
                return cf or front[:1]
            bb = len(back) // 3
            cb = back[bb : len(back) - bb]
            return (cf + cb) or front[:1]
        w = self._center_width()
        out = []
        for row in self._stage_rows():
            out += self._center_slice(row, w)
        return out or self._front()[:1]

    def _mid(self):
        """Center of the front row; falls back to back center if front center is all disabled.
        On a 3–4-row stage: the center band of just Stage Front, widened to match center's X
        width (it used to be only ~2 lights)."""
        if not self._multi_row():
            front_row = self._front()
            fc = 2 if len(front_row) % 2 == 0 else 1
            front_center = self._center_slice(front_row, fc) or front_row[:1]
            if not self._live(front_center):
                back_row = self._back()
                if back_row:
                    bc = 2 if len(back_row) % 2 == 0 else 1
                    return self._center_slice(back_row, bc) or back_row[:1]
            return front_center
        stage = self._stage_rows()   # [Stage Back, Stage Front], back first
        if not stage:
            return self._front()[:1]
        w = self._center_width()
        front_center = self._center_slice(stage[-1], w)   # Stage Front = last stage row
        if self._live(front_center):
            return front_center
        return self._center_slice(stage[0], w) or front_center

    def _stage_zone(self):
        """The Stage scene's lights: BOTH stage rows whole (2026-10-12, was Center Front's
        centre band of one row). On a 1-2 row map every row is a stage row, so that is the
        whole map. Sorted left to right (then back to front) so the scene's outside-in
        interleave walks columns, not one row and then the other."""
        if self._multi_row():
            zone = [i for row in self._stage_rows() for i in row]
        else:
            zone = list(range(self._n_geom()))
        zone = self._live(zone) or zone
        return sorted(zone, key=lambda i: self._cell(i))

    def _slot_zone(self, slot):
        """Every light in the rows named `slot` (both rows on a 2-audience / 2-background map),
        live-filtered, sorted like _stage_zone. Empty when the map has no such row."""
        zone = [i for row in self._rows_for({slot}) for i in row] if self._multi_row() else []
        zone = self._live(zone) or zone
        return sorted(zone, key=lambda i: self._cell(i))

    def _left(self):
        if not self._multi_row():
            front = self._front()
            back  = self._back()
            bf = len(front) // 3
            lf = front[:bf + 1]
            lb = back[:len(back) // 3 + 1] if back else []
            return lf + lb
        k = self._cols() // 3 + 1
        out = []
        for row in self._rows():
            out += row[:k]
        return out

    def _right(self):
        if not self._multi_row():
            front = self._front()
            back  = self._back()
            bf = len(front) // 3
            rf = front[len(front) - 1 - bf:]
            rb = back[len(back) - 1 - len(back) // 3:] if back else []
            return rf + rb
        k = self._cols() // 3 + 1
        out = []
        for row in self._rows():
            out += row[max(0, len(row) - k):]
        return out

    def _circle(self):
        if not self._multi_row():
            n = self._n_geom()
            front = list(range(n // 2, n))
            back = list(range(n // 2 - 1, -1, -1))
            return front + back
        front = self._front()
        back = self._back()
        return front + back[::-1]

    def _rest_dim_rgb(self, frac=1.0):
        """The dim 'rest' color for the off-zone of a location scene: live_color scaled to the flat
        LOCATION_REST_MIN floor (the min thumb no longer lifts it, 2026-10-12). `frac` ramps it
        0→floor for the entry fade.

        Keyed off the BULB brightness window: location scenes (front/back/left/right/center) are
        a bulb concept and LOCATION_REST_MIN was tuned against BRI_REF_MIN's bulb curve, from
        back when there was only one shared bri_min — simplification, not re-verified per-type."""
        if self.current in self.LOCATION_SCENES:
            # Stage / Audience / Background (2026-10-18): the lights outside the zone go fully
            # off, the same as the Off button ("Right now they seem to be at zero brightness but
            # not off"). (0, 0, 0) makes the callers write on=False: bulbs near-black, strips
            # and pars true black. Everywhere keeps the dim floor.
            return 0, 0, 0
        level = self.LOCATION_REST_MIN * frac
        r, g, b = self.live_color
        return int(r * level), int(g * level), int(b * level)

    def _set_indices(self, indices, r, g, b, on=True, force=False):
        """Set `indices` to `color` (through the brightness window); every OTHER light gets the dim
        location 'rest' floor (live_color at the window floor eff_min, written RAW so it sits at a
        flat 30%-and-up level regardless of authored value). Light-map gaps stay off. Location only."""
        on_set = set(indices)
        n = self._n()
        rr, rg, rb = self._rest_dim_rgb(1.0)
        rest_on = bool(rr or rg or rb)
        def _gap(i):
            return bool(self.light_map) and i < len(self.light_map) and self.light_map[i] is None
        # Front White's lights are painted by _set_light at the end, never by the zone.
        front_white = self._front_white_targets() if self._front_white_live() else ()
        fwr, fwg, fwb = self._warm_white() if front_white else (0, 0, 0)
        new_frame = []
        for i in range(n):
            if _gap(i):
                new_frame.append({"r": 0, "g": 0, "b": 0, "on": False})
            elif i in front_white:
                new_frame.append({"r": fwr, "g": fwg, "b": fwb, "on": True})
            elif i in on_set:
                new_frame.append({"r": r, "g": g, "b": b, "on": on})
            else:
                new_frame.append({"r": rr, "g": rg, "b": rb, "on": rest_on})
        # Held/fading bulbs show full-bright in the UI mirror too (parity with _set_light).
        # Device keys only: _highlight_fade also carries (dev, seg) TUPLE keys (per-segment
        # tap-chase flashes, see _seg_tap_flash) which _set_slot handles itself — comparing one
        # against an int index below would TypeError and kill the scene thread.
        held_or_fading = set(self._highlight) | {k for k in self._highlight_fade
                                                 if not isinstance(k, tuple)}
        if held_or_fading:
            for i in held_or_fading:
                if i < n:
                    # (r, g, b, on): _highlight_blend takes the natural colour AND its on-state.
                    # Passing only the colour raised TypeError here and killed the location scene
                    # (and the drift thread painting it) whenever a light was held or fading —
                    # a tap, a mic light, a release fade. Seen on the rig 2026-09-24 in Front.
                    base = (r, g, b, on) if i in on_set else (rr, rg, rb, rest_on)
                    hr, hg, hb, hon = self._highlight_blend(i, *base, warm=self._warm_hold(i))
                    new_frame[i] = {"r": hr, "g": hg, "b": hb, "on": hon}
        self.virtual.apply_frame(new_frame)
        if self.real:
            self._last_frame_t = time.monotonic()
            # Per-segment ("Strip" unchecked) devices: each placed segment is its own bulb — in the
            # zone if ITS cell is, at the rest floor otherwise. Never a whole-device fill keyed off
            # the anchor cell (which lit/darkened the entire strip by segment 1's position alone).
            for dev, cells in self._per_seg_dev_cells.items():
                slots_d = self._dev_slot_lists.get(dev, [])
                for k, c in enumerate(cells[:len(slots_d)]):
                    if c in on_set:
                        self._set_slot(slots_d[k], r, g, b, on)
                    else:
                        self._set_slot(slots_d[k], rr, rg, rb, rest_on, raw=True)
            for i in range(n):
                if i in self._per_seg_dev_cells:
                    continue   # per-segment anchor: its segments were painted above
                if i in front_white:
                    self._set_light(i, fwr, fwg, fwb, force=force)
                    continue
                held = i in held_or_fading
                if held:
                    base = (r, g, b, on) if i in on_set else (rr, rg, rb, rest_on)   # see above
                    cr, cg, cb, con = self._highlight_blend(i, *base, warm=self._warm_hold(i))
                elif _gap(i):
                    cr, cg, cb, con = 0, 0, 0, False
                elif i in on_set:
                    # active zone: windowed — strip= per index so a comet strip floors at its own
                    # STRIP_REF_MIN instead of silently inheriting the bulb floor (see _bri_apply).
                    # A bulb-string device is excluded — it wants the bulb floor/curve, not the
                    # strip one (see _bulb_string_indices).
                    cr, cg, cb, con, _ = self._bri_apply(r, g, b, on, strip=self._bri_kind(i))
                else:
                    cr, cg, cb, con = rr, rg, rb, rest_on                 # rest: raw, bypasses window
                if i in self._strip_indices:
                    # Raw mirror: the zone color for active indices, the rest floor otherwise —
                    # both pre-window (the rest floor is authored raw by design).
                    if i in on_set:
                        self._note_fill_raw(i, r, g, b, on)
                    else:
                        self._note_fill_raw(i, rr, rg, rb, rest_on)
                    if held or i in self._strip_roll:
                        self._strip_highlight_write(i, cr, cg, cb, con)
                    else:
                        self._strip_fill(self.light_map[i], cr, cg, cb, con)
                else:
                    self._dispatch_real(i, cr, cg, cb, con, force=force)

    def _set_raw(self, index, r, g, b, on=True, force=False):
        """Write an EXACT color to a single light, bypassing the brightness window (_bri_apply) — used
        for the location 'rest' dim floor, whose level is authored directly from the min thumb. Honors
        light-map gaps and hold-to-highlight, like _set_light. A per-segment strip's placed cell is
        one bulb here: only that segment gets the rest floor, never the whole strip."""
        s = self._per_seg_cell_slot.get(index)
        if s is not None:
            self._set_slot(s, r, g, b, on, force=force, raw=True)
            return
        if self.light_map and index < len(self.light_map) and self.light_map[index] is None:
            self.virtual.set_light(index, 0, 0, 0, False)
            return
        raw = (r, g, b, on)   # pre-boost — for the strip raw mirror below
        held = bool(self._highlight and index in self._highlight) or index in self._highlight_fade
        if held:
            # warm=True only for a genuine single bulb (not a strip/segment device) — see
            # HIGHLIGHT_BULB_WARM_WHITE/_highlight_color.
            r, g, b, on = self._highlight_blend(index, r, g, b, on, warm=self._warm_hold(index))
        # There is no separate "singer overlay" any more. A mic light IS a hold now, delivered
        # through _highlight above with its own envelope (MIC_ATTACK_S / MIC_HOLD_S /
        # MIC_FADE_S) — see _mic_light_loop. The old continuous blend-toward-white sat right
        # here instead, which meant it could not reuse the hold's warm white or a strip's comet
        # and had to reproduce both by hand; it got them wrong in both directions at once.
        self.virtual.set_light(index, r, g, b, on)
        if self.real:
            self._last_frame_t = time.monotonic()
            if index in self._strip_indices:
                self._note_fill_raw(index, *raw)
                if held or index in self._strip_roll:
                    self._strip_highlight_write(index, r, g, b, on)
                else:
                    self._strip_fill(self.light_map[index], r, g, b, on)
            else:
                self._dispatch_real(index, r, g, b, on, force=force)

    def _location_entry(self, ordered, r, g, b, base_step_beats, reverse_segments=False):
        """Entry for a location scene: reveal the active zone (`ordered`, device indices in reveal
        order) as a beat-synced cascade while SIMULTANEOUSLY fading every OTHER light from its prior
        color down to the dim rest level — so the off-zone darkens DURING the roll-out, not after it.

        Bulbs run in SLOT space via _flyby_slots, one step per device turn, unchanged. A continuous
        STRIP is pulled OUT of that device-turn order entirely: waiting for the stage sweep to
        reach a strip's turn before it started its own segment reveal read as "the strip doesn't
        roll out with everything else." Instead every strip starts revealing its own segments at
        t=0, the same instant the bulb cascade starts, paced by _strip_reveal_beats (segment-count
        bucketed). A flood = 1 slot = unchanged either way. The off-zone rest-fade stays in device
        space and times off the combined (bulb, strip) total.
        Honors hold/preview (_instant snaps). Returns False if interrupted."""
        n = self._n()
        zone_devs = set(ordered)
        rest_cells = [i for i in range(n) if i not in zone_devs]
        tr, tg, tb = self._rest_dim_rgb(1.0)
        rest_on = bool(tr or tg or tb)
        if self._instant:
            for dev in ordered:
                for s in self._cell_slots(dev):
                    self._set_slot(s, r, g, b)
            for i in rest_cells:
                self._set_raw(i, tr, tg, tb, on=rest_on)
            return True
        prev = [(d["r"], d["g"], d["b"]) for d in self.virtual.state()]

        def _prev_of(i):
            # A per-segment cell's prior color lives in the strip raw buffer, not the virtual
            # frame (whose square for that cell is a light-map gap) — fade from what it showed.
            s = self._per_seg_cell_slot.get(i)
            if s is not None and s in self._strip_raw_buf:
                return self._strip_raw_buf[s][:3]
            return prev[i] if i < len(prev) else (0, 0, 0)
        bulb_devs = [d for d in ordered if len(self._cell_slots(d)) <= 1]
        strip_devs = [d for d in ordered if len(self._cell_slots(d)) > 1]
        sched, total = self._flyby_slots(bulb_devs, base_step_beats)
        beat_s = self.tap.beat_seconds
        for dev in strip_devs:
            # _cell_slots is spatial (near the mapped cell first). When the CALLER reversed its
            # device order to sweep the other way, a strip must reveal its own segments the other
            # way too, or the rope fills left-to-right inside a right-to-left cascade — the same
            # backwards-at-the-boundary look Split had. Only the two genuinely directional callers
            # ("front", "right", which reverse to roll a fixed way) pass this; the others sweep in
            # a random or non-directional order where it doesn't read as anything.
            slots = self._cell_slots(dev)
            if reverse_segments:
                slots = slots[::-1]
            strip_t = self._entry_strip_wipe_s(beat_s)
            for j, s in enumerate(slots):
                sched.append((strip_t * j / len(slots), s))
            total = max(total, strip_t)
        sched.sort(key=lambda e: e[0])
        # Claim the OFF-zone up front. Its rest-fade below goes out through _set_raw ->
        # _dispatch_real, whose outgoing-generation back-off only triggers on a slot already in
        # _reveal_claimed -- and only _set_slot ever puts one there. Without this the outgoing
        # scene (kept alive on purpose, see OWN_REVEAL_SCENES) would keep repainting the
        # off-zone and the two would alternate at the send cap: the "flashes a few lights a
        # weird colour" fight the 2026-09-15 note in _dispatch_real describes. Zone slots are
        # deliberately NOT claimed here -- those are exactly the ones the old scene is being
        # kept alive to keep animating until the cascade reaches them.
        for i in rest_cells:
            for s_ in self._cell_slots(i):
                self._reveal_claimed.add(s_)
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            el = time.monotonic() - t0
            frac = min(1.0, el / total) if total > 0 else 1.0
            e = frac * frac * (3 - 2 * frac)         # smoothstep ease for the rest fade
            nrev = 0                                 # zone slots revealed by now
            while nrev < len(sched) and sched[nrev][0] <= el:
                nrev += 1
            for _, s in sched[:nrev]:
                self._set_slot(s, r, g, b)
            for i in rest_cells:
                pr, pg, pb = _prev_of(i)
                self._set_raw(i, int(pr + (tr - pr) * e),
                              int(pg + (tg - pg) * e), int(pb + (tb - pb) * e), on=True)
            if frac >= 1.0 and nrev >= len(sched):
                break
            self._tls.stop.wait(self._frame_wait_dt())
        if self._tls.stop.is_set() or not self._is_current():
            return False
        # Zone fully revealed and the off-zone fade is done: release the outgoing scene.
        self._end_outgoing_window()
        for _, s in sched:                           # settle exactly on the target
            self._set_slot(s, r, g, b)
        for i in rest_cells:
            self._set_raw(i, tr, tg, tb, on=rest_on)
        return True

    def _set_two_groups(self, group_a, ra, ga, ba, group_b, rb, gb, bb):
        """Set two groups of lights to different colors; turn off any light in neither group."""
        covered = set(group_a) | set(group_b)
        for i in group_a:
            self._set_light(i, ra, ga, ba)
        for i in group_b:
            self._set_light(i, rb, gb, bb)
        for i in range(self._n()):
            if i not in covered:
                self._set_light(i, 0, 0, 0, False)

    def _align_to_audio_beat(self, anchor_t, period_s, confidence):
        """Slide the engine's beat grid onto a beat the drums actually played.

        Until this existed, `_BeatPLL.phase` never left the PLL — only the TEMPO crossed into the
        engine (set_external_bpm + _rephase_on_tempo_change), and _rephase_on_tempo_change
        deliberately preserves grid continuity rather than snapping to a drum hit. So Beat Light
        ran at exactly the right BPM with an arbitrary offset that never converged: it could flash
        precisely between the beats for a whole song and nothing in the system would notice.
        Choosing WHICH beat to flash on is meaningless until this is fixed.

        Deliberately reluctant. `phase_origin` is shared by every beat-locked scene and by the
        auto-cycler, whose triggers are beat-index thresholds — so moving it moves `bi`, and a
        backward shift can re-fire a scene change while a forward shift can skip one. Hence: only
        while the lock is worth believing, never more than half a beat (always to the NEAREST
        alignment), never for a residual smaller than the room's own latency spread, at most once
        every AUDIO_ALIGN_INTERVAL_S, and the cycler's pending beat targets are moved by the same
        delta so it neither fires a burst nor skips a turn.
        """
        if not anchor_t or period_s <= 0 or confidence < AUDIO_CONF_MID:
            return
        now = time.time()
        if now - self._last_align_t < AUDIO_ALIGN_INTERVAL_S:
            return
        # period_s, not self.tap.beat_seconds: found investigating the round-3 kick<->snare flip
        # (see beat-light-phase-flip memory) that this used to read tap.beat_seconds here, which
        # is a STALE, ROUNDED shadow of the real tempo -- it only updates on a confirmed onset
        # (SceneEngine.poll's confirm_count check) and even then to round(pll_bpm, 1), a full
        # 0.1 BPM of quantization. Meanwhile the CHILD PROCESS's own pll.period (this function's
        # period_s argument, fresh every poll) is continuously fine-tuned every ODF window via the
        # hint-pull nudge (see apply_tempo_estimate's neighbor) and is what anchor_t was actually
        # scheduled against. Any gap between the two isn't noise -- it's a small, systematic rate
        # mismatch, so err computed against the stale tap.beat_seconds walks LINEARLY over time
        # rather than jittering around zero. A slow, consistent walk is exactly what the
        # consecutive-agreement vote gate added last session is bad at rejecting (it rewards
        # consistency), so it eventually crosses the half-beat wrap point and gets applied as a
        # genuine "ambiguous" correction -- which flips the grid's parity even though nothing
        # about the actual drums changed. Likely the dominant cause of the observed flip, not just
        # a real ambiguity in _SnarePattern's own slot pick (offline replay of this file, once the
        # separately-found stale ODF-interval bug in tempo_lab.py was fixed to match production,
        # shows _SnarePattern settling once and never re-switching for the rest of the song).
        beat_s = max(0.05, period_s)
        # Where the engine thinks the beat containing anchor_t started, minus where the drums say
        # it did. beat_latency is already baked into the grid's reference (see _beat_index), so
        # this must use the same reference or the correction would double-count it.
        ref = self.phase_origin - self.beat_latency
        err = (anchor_t - ref) % beat_s
        if err > beat_s / 2:
            err -= beat_s          # nearest alignment: never move more than half a beat
        if abs(err) < AUDIO_ALIGN_MIN_ERR_S:
            self._last_align_t = now
            self._align_want = None
            self._align_votes = 0
            return
        self._last_align_t = now
        # Continuous evidence bar, same shape as _BeatPLL.apply_tempo_estimate's tempo-adopt curve
        # (see its own comment) and for the identical reason: a real live test found Beat Light
        # silently flipping which physical hit it lands on (snare<->kick) with EVERY other
        # telemetry field (lock, confidence, snare_period, snare_slot, BPM) unchanged across the
        # flip -- this is the one place that can move it, and it used to apply on a SINGLE read of
        # a possibly-ambiguous anchor. A shift near beat_s/2 away is the maximally ambiguous case
        # (ANY two candidate instants a half-beat apart look equally plausible to a slot detector
        # that isn't sure) and must not move the grid on one noisy reading; a small few-ms drift
        # correction is safe to apply almost immediately, same as before this fix. So: require more
        # consecutive agreeing calls (each AUDIO_ALIGN_INTERVAL_S apart) the closer the proposed
        # shift sits to a half beat.
        pct_of_beat = abs(err) / beat_s * 100.0   # 0..50, since err is already folded to nearest
        need = min(AUDIO_ALIGN_AGREE_MAX, 1.0 + AUDIO_ALIGN_AGREE_PER_PCT * pct_of_beat)
        if self._align_want is not None and abs(err - self._align_want) < beat_s * 0.1:
            self._align_votes += 1
        else:
            self._align_votes = 1
        self._align_want = err
        if self._align_votes < need:
            return
        self._align_votes = 0
        self._align_want = None
        old_bi = self._beat_index(beat_s)
        self.phase_origin += err
        half_beat_flip = abs(abs(err) - beat_s / 2.0) < beat_s * 0.15
        _diag_record("AUDIO-ALIGN",
                     f"phase_origin shifted {err * 1000:+.1f}ms (beat_s={beat_s * 1000:.1f}ms"
                     f"{', HALF-BEAT FLIP' if half_beat_flip else ''}, conf={confidence:.2f})")
        delta = self._beat_index(beat_s) - old_bi
        if delta:
            self._auto_window_next_beat += delta

    def _rephase_on_tempo_change(self, old_beat_s, new_beat_s):
        """Re-anchor phase_origin so the beat GRID stays continuous across a tempo change —
        only the rate at which future beats accrue changes, the current beat position doesn't
        jump. Naively re-anchoring to "now" each tap (or to the tap window's oldest tap) resets
        the beat count to ~0 every time — for any scene whose swap cycle spans more than one
        raw tap-beat (i.e. almost all speed tiers), that meant the grid never accumulated a full
        cycle between taps, so it froze on whatever pattern was showing when tapping began.
        Called once per tap, with the beat_seconds in effect just before/after tap.tap()."""
        if old_beat_s <= 0 or new_beat_s <= 0:
            self.phase_origin = time.time()
            return
        now = time.time()
        elapsed_old = now - self.phase_origin + self.beat_latency
        self.phase_origin = now + self.beat_latency - new_beat_s * (elapsed_old / old_beat_s)

    def _beat_index(self, beat_s):
        """Which beat-grid slot we're in right now — same phase reference as _next_beat_wait. Lets a
        frame-rate render loop step a beat-quantized animation (it advances when this increments)."""
        if beat_s <= 0:
            return 0
        elapsed = time.time() - (self.phase_origin - self.beat_latency)
        return int(elapsed // beat_s)

    def _beat_frac(self, beat_s):
        """Fractional progress (0..1) through the current beat-grid slot — the sub-beat companion
        to _beat_index, for smoothly interpolating motion between beat-quantized steps."""
        if beat_s <= 0:
            return 0.0
        elapsed = time.time() - (self.phase_origin - self.beat_latency)
        return (elapsed / beat_s) % 1.0

    def _drain_beat_off(self):
        """Worst edge lateness since the last call, in seconds, and reset. Read once per
        metrics sample. Draining rather than reading is deliberate: a running max that is never
        reset reports the worst edge since BOOT forever, which is a series that can only move
        one way -- the defect pattern this project has now shipped three times."""
        v = self._scene_beat_off_max
        self._scene_beat_off_max = 0.0
        return v

    def _beat_edge(self, beat_s):
        """Stamp how late this frame is discovering a beat-grid edge, in seconds.

        The scene-side twin of _pulse_fire_off (_beat_pulse_loop), computed identically and
        against the same grid so the two are directly comparable -- which is the entire point.
        Beat Light already published its own lateness; the scenes it is supposed to agree with
        published nothing, so "Beat Light and Checkers disagree" could only ever be argued
        about rather than measured. Call this at the instant the edge is ACTED ON, not when it
        is computed.

        THE FIRST EDGE AFTER THE GRID MOVES IS NOT MEASURABLE, AND IS SKIPPED. Every caller is
        edge-triggered off a beat index (`if bi != cur_bi`), so in steady state the value below
        really is lateness. But the index also jumps when the scene starts, when phase_origin
        moves (any tap, any tempo change — see _rephase_on_tempo_change) or when the stride
        changes with a per-scene speed; the very next frame then fires immediately, at whatever
        arbitrary point in the cycle it happens to be standing, and records a number that is not
        lateness at all. On a multi-beat interval that number can approach the whole interval.

        This was reported as a real defect: scene_beat_off_ms read p50 0ms / p95 10ms but max
        2758ms, on the router AND on a Mac 20x faster — and a defect indifferent to a 20x CPU
        change is not a timing problem. Measured 2026-09-10 with the tempo set once and never
        touched: five scenes held 150s each produced exactly ONE reading over 100ms, at t+0s of
        a scene switch, against steady-state maxima of 8-28ms. The metric was the bug. The
        window that produced 2758ms contained ten taps and a dozen switches.

        Keyed per THREAD, in _tls, because a crossfade runs two scene threads at once against
        the same engine and a single shared slot would have them clobbering each other's idea
        of which grid they are on — which is the same class of bug as the stale-Event crossfade
        freeze (a69a6ec). A brand-new thread has no key, so a scene start suppresses its first
        edge for free."""
        key = (round(beat_s, 6), self.phase_origin, self._gen)
        if getattr(self._tls, "beat_edge_key", None) != key:
            self._tls.beat_edge_key = key
            return
        self._scene_beat_off = self._beat_frac(beat_s) * beat_s
        self._scene_beat_off_t = time.monotonic()
        if self._scene_beat_off > self._scene_beat_off_max:
            self._scene_beat_off_max = self._scene_beat_off

    def _next_beat_wait(self, beat_s):
        """Wait until the next multiple of beat_s from phase_origin.
        Exits early if the scene stops or the speed for the current scene changes."""
        # Pull the phase reference EARLIER by beat_latency so every beat-aligned frame is
        # sent that much ahead — the bulbs' physical change then lands on the beat.
        elapsed = time.time() - (self.phase_origin - self.beat_latency)
        wait = beat_s - (elapsed % beat_s)
        if wait < 0.02:
            wait += beat_s
        deadline = time.time() + wait
        initial_speed = self.scene_speeds.get(self.current, 1)
        initial_phase_origin = self.phase_origin
        while time.time() < deadline:
            if self._tls.stop.is_set():
                break
            if not self._is_current():
                # Retired mid-wait (scene switch / outgoing-handoff cutoff). Without this, a
                # thread parked here only noticed at the NEXT BEAT boundary — and since
                # _retire_outgoing/_kill block the scene switch on joining this thread, every
                # rapid button press paid up to a full beat (~0.5-0.6s measured at 100 BPM,
                # the bulk of a ~770ms press round-trip) waiting for a wait loop that had
                # nothing left to wait for.
                break
            if self.scene_speeds.get(self.current, 1) != initial_speed:
                break  # speed changed — apply on next iteration
            if self.phase_origin != initial_phase_origin:
                break  # tap tempo changed — re-align on next iteration
            self._tls.stop.wait(min(0.05, deadline - time.time()))

    # Beat Light ("Beat Light" toggle) — brightness-only flash on every beat, independent of
    # whichever scene thread is running. Composited via each driver's live .pulse_blend + a
    # pulse_reassert() call — NOT by snapshotting-and-resending our own boosted copy, which raced
    # against the scene's own concurrent writes (a scene's true-color write landing between two
    # of our timed resends looked identical to the wire as a strobe, since neither side knew about
    # the other). blend=0 is the flash PEAK (every lit pixel snapped toward full brightness via
    # _pulse_peak, capped at pulse_cap in medium/soft mode), blend=1 is back to the scene's true
    # color. Decay duration tracks the current beat interval (see _fire_pulse_decay) rather than
    # a fixed length — it fills almost the entire gap between beats, so a pixel only reaches its true
    # color right as the NEXT beat's peak hits, maximizing dynamic range at every tempo instead of
    # settling early and sitting flat until the next hit.
    #
    # SOFT-MODE STROBE, RESOLVED (2026-08-17): the glitch was never a wrong VALUE on the wire
    # (both value-semantics fixes — the 3x cap, the snapshot/200ms redesign — changed nothing);
    # it was wire OVERLOAD. The old pulse_reassert() force-sent the whole fleet on every ramp
    # step, bypassing every rate cap: measured offline, 91% of all packets landed in
    # synchronized 13-17-packet bursts 20x/sec, strips hit 55 fps (proven max 40) with
    # back-to-back sub-4ms doubles, and 96% of the scene's own bulb writes were starved out by
    # the rate cap. Govee firmware's documented answer to exactly that load is BLE-fallback
    # packet drops — bulbs render stale peaks late and skip decay steps, i.e. the on/off strobe,
    # worst on busy scenes (max combined traffic), invisible in hard mode (2 bursts/beat, not
    # 10-20). Fix: reasserts run UNFORCED mid-ramp (dirty check + rate cap in charge, no-change
    # packets never sent), strip frames aren't reasserted at all mid-ramp (the 40 Hz flush loop
    # propagates the blend itself via frame()'s post-blend wire-byte dirty check), and only a
    # ramp's final step / hard's edges force.
    PULSE_DECAY_FRACTION = 0.92   # of beat_seconds — margin avoids racing the next beat's peak
    PULSE_DECAY_MIN_S = 0.05
    # Hard bound on the LENGTH of a ramp list, nothing more — 400 steps at PULSE_STEP_MIN_S is
    # 22 seconds, past any span a real flash can have. It replaced PULSE_DECAY_STEPS = 10, which
    # was a ceiling on the step COUNT, and a count ceiling is the wrong shape of knob when there
    # is already a floor on step SPACING: together they meant a short ramp ran at the full wire
    # rate while a long one was undersampled by exactly the factor it was long. Beat Light on Two
    # Bars at 120bpm has a 2.0s Soft fall, which got the same 10 steps a 0.25s Quarter Note fall
    # did — 200ms per brightness change, reported 2026-09-13 as "soft flash style on Two bars
    # looks pretty choppy". With only the spacing floor in charge, steps stay 55ms apart at EVERY
    # flash rate, so packets-per-second never exceed what Quarter Note already produces today.
    PULSE_STEPS_MAX = 400
    # Floor on ramp-step spacing, just above GoveeDriver.MIN_SEND_S (0.05): an unforced reassert
    # step that lands inside a bulb's rate-cap window is silently dropped, so steps are spaced to
    # clear it — fast tempos get fewer, still-evenly-spaced steps instead of dropped ones.
    PULSE_STEP_MIN_S = 0.055
    # How old the snare anchor may be and still be used to choose which beat to flash on. Beyond
    # this the grid it was measured against has probably been re-based (see _pulse_phase).
    PULSE_ANCHOR_MAX_AGE_S = 4.0
    # "Hard" mode: the uncapped scale-to-255 peak, held briefly, then a quick straight slide back
    # to true colour. Until 2026-09-23 it snapped straight off after a 40ms hold; user request
    # then: "make the Hard flash last a little longer and have a slide fade off (could be half the
    # length of the medium fade off)". So the strip hold doubled and the release became a ramp
    # over half of what Med's takes (PULSE_MED_DECAY_FRACTION ~ one beat). Same day, after
    # seeing it on the rig: "make the hard flash fade over half as much time" -> a quarter beat.
    PULSE_HARD_HOLD_S = 0.08
    PULSE_HARD_FADE_FRACTION = 0.25
    PULSE_HARD_FADE_EXPONENT = 1.0   # straight line: a slide, not Med's held plateau
    # Reverse's snap-off borrowed PULSE_HARD_HOLD_S when both were 40ms. It keeps the 40ms: its
    # "virtually no tail" is the point of reverse, and was not what the Hard change asked for.
    PULSE_REVERSE_RELEASE_HOLD_S = 0.04
    # Bulbs need markedly longer than strips: a bulb only visibly reaches a value if it's HELD
    # there a while, so the strip-length hold reads weak on them. 5x, clamped per beat to
    # PULSE_HARD_HOLD_BULB_MAX_FRAC of the beat so fast tempos keep a dark gap between hits
    # instead of smearing into a constant on.
    PULSE_HARD_HOLD_BULB_S = 0.20
    PULSE_HARD_HOLD_BULB_MAX_FRAC = 0.4
    # "Med" mode (the UI's `med` button, style id "medium"): what used to be the SOFT style.
    # 2026-09-10, user request — "get rid of the current Medium level flash style algorithm. The
    # current soft algorithm should be moved to be called Med". The old medium (instant capped
    # peak, ease-out over 0.92 of the gap) is gone entirely.
    #
    # Same ramp-thread mechanics as any other decay, but it fills virtually the whole beat gap
    # and eases MUCH more gently (low exponent: a 1-(1-x)**p curve gets slower/longer-held the
    # LOWER p goes — see _fire_pulse_med), so it stays close to peak brightness almost the whole
    # gap and only gives way right at the very end — as long a tail as the gap between beats
    # allows (it's still superseded the instant the NEXT beat's pre-rise claims the token, see
    # _beat_pulse_loop).
    PULSE_MED_DECAY_FRACTION = 0.995
    PULSE_MED_DECAY_EXPONENT = 0.55
    # Med's pre-rise: starts this far ahead of the beat, easing blend from 1.0 (true color)
    # toward PULSE_MED_RISE_TARGET (not a full peak — "barely, gradual") so the flash has a
    # dulled onset instead of hard's instant snap-to-peak. Scheduled from _beat_pulse_loop (it
    # has to start before the beat lands, so it can't live inside _fire_pulse_med itself).
    PULSE_MED_RISE_S = 0.10
    # How much of the FULL flash depth the pre-rise has reached by the time the beat lands.
    # 0.25 = a quarter of the way up, so the beat itself still supplies the remaining snap.
    #
    # This replaced a PULSE_*_RISE_TARGET that meant the opposite (the blend VALUE to end on,
    # where 1.0 is true colour and therefore NO flash). Soft was given RISE_TARGET = 1.0 meaning
    # "rise all the way", which computed to a rise of exactly nothing followed by a full snap at
    # the beat — soft came out HARDER than med, which is what the user reported. Depth-fraction
    # is the same number stated so it cannot be read backwards: 0 = no rise, 1 = all the way.
    PULSE_MED_RISE_DEPTH = 0.25
    # "Soft" mode (2026-09-10, new): the gentlest of the four. Where Med snaps the last quarter
    # of the way to peak at the beat, Soft has no snap at all — it rises ALL the way to peak
    # across the tail of the previous gap and falls across the head of the next, so brightness is
    # moving continuously for the whole beat and the peak still lands exactly ON the beat, the
    # same instant as every other style. User request: "primarily be soft by having a longer
    # intro/outro fade that basically rises and falls during the whole beat... The max brightness
    # would be at the same spot in time as the others, but much longer fades."
    #
    # RISE_FRAC + DECAY_FRACTION sum to just UNDER 1.0 (0.95) so the fall's forced final restore
    # has landed before the next beat's rise claims the token — the two halves tile the beat with
    # a small margin rather than racing at the seam. Same reasoning as PULSE_DECAY_FRACTION's
    # 0.92 margin, just tighter because Soft has a rise to fit in as well.
    # RISE_TARGET 1.0 is the whole difference from Med: the rise reaches the full peak itself.
    # EXPONENT 1.0 is a straight, unhurried fall rather than Med's held-near-peak plateau.
    # Soft's rise and fall are fractions of the WHOLE GAP BETWEEN FLASHES (stride x beat), not
    # of one beat. Beat Light commonly flashes every 4th beat, and spanning a single beat there
    # left three beats of nothing either side — "ramps up from the bottom and comes back down
    # over the course of the beat(s) it's allowed to" is the ask, and the gap is what it is
    # allowed.
    #
    # 2026-09-16, HALVED (0.45/0.50 -> 0.225/0.25): filling the whole gap meant the stage never
    # really went dark, so the beat did not pop. User: "not occupy the whole period ... but
    # instead just 50% of the period. This way it will be darker for longer and the beat light
    # will be slightly more pronounced." Still fractions of the whole gap, still symmetric around
    # the beat -- the outer half of each gap now sits dark. The sum is 0.475, so the fall's forced
    # restore lands long before the next rise claims the token. Fastest case (stride 1 at 120bpm)
    # is a 0.125s fall, still above PULSE_DECAY_MIN_S, so nothing clamps.
    PULSE_SOFT_RISE_FRAC = 0.225
    PULSE_SOFT_RISE_DEPTH = 1.0      # all the way to peak BY the beat — no snap at all
    PULSE_SOFT_DECAY_FRACTION = 0.25
    PULSE_SOFT_DECAY_EXPONENT = 1.0
    # "Reverse" mode: builds UP across most of the beat gap (opposite of every other mode, which
    # decays FROM a peak) then snaps back near-instantly — reuses hard mode's snap-back mechanics
    # for that release, see _fire_pulse_reverse_build/_fire_pulse_reverse_release. FRACTION pushed
    # close to the full gap (a longer
    # build), EXPONENT brought down from a pure square so the climb is noticeable sooner instead
    # of sitting nearly flat for the first chunk of the beat (still an ease-in overall — rises
    # faster than it decays away, since there's no matching decay leg here at all).
    PULSE_REVERSE_RISE_FRACTION = 0.97
    PULSE_REVERSE_RISE_EXPONENT = 1.4
    # Shifts the whole build+release animation earlier relative to the beat by a flat amount
    # (user report 2026-08-29: reverse read as landing right on the beat when it should anticipate
    # it a bit) — applied to the build's rise_s (peak arrives this much sooner) and used as the
    # release's own early-fire window in _beat_pulse_loop (see there), so both halves shift by the
    # same fixed offset instead of scaling with the beat period.
    PULSE_REVERSE_LEAD_S = 0.1
