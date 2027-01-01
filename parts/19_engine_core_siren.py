class _EngineCoreSirenMixin:
    def _core_loop(self, r, g, b):
        """Core (Standard row, 2026-10-18): the stage rows in the colour, the rows outside them
        (background behind, audience in front) in its opposite, and on every wave the outer
        rows swell softly over to the stage colour and ease back ("middle rows having one color
        and outer lights having another color, and everything turns same color (middle color)
        on beats or in waves, even when beat light is not on"). On the beat grid, so it runs
        whether Beat Light is on or not. The left-most and right-most lights count as outside
        too ("Core should include the side-most lights as part of the outside"). On a map
        without background/audience rows the middle half of the stage left to right is the
        core and the two ends are the outside.
        Reworked the same day: the take-over is a soft swell -- a smooth rise, a long cosine
        fall -- not a hit and decay ("a much longer fade in and out like a soft flash style,
        still with the changing colors"), over twice as many beats; and on a strip the swell
        pours along it from the inner end out. Speed = beats per wave (Slow 8 .. Ultra 1);
        drift walks the colour. CORE_STEP, the swell shape and SEG_LAG are GUESSES."""
        CORE_STEP = 0.15             # of a wave, per row outward
        RISE, FALL = 0.25, 0.6       # of a wave: the swell's smooth rise, then its cosine fall
        SEG_LAG = 0.15               # of a wave, inner end to outer end of a strip
        OUTER_LV = 0.8
        units = self._hold_units()
        bands = self._row_bands(units)
        try:
            stage = set(self._slot_zone(SLOT_STAGE_BACK)) | set(self._slot_zone(SLOT_STAGE_FRONT)) \
                if self._multi_row() else set()
        except Exception:
            stage = set()

        def dev(i):
            s0 = units[i][0][0]
            return self._slots[s0][0] if self._slots else s0
        mid_q = [q for q, (members, _f) in enumerate(bands) if any(dev(i) in stage for i in members)]
        out = {}                     # unit -> how many rows outside the core (0 = core)
        if mid_q and len(mid_q) < len(bands):
            for q, (members, _f) in enumerate(bands):
                dq = min(abs(q - m) for m in mid_q)
                for i in members:
                    out[i] = dq
            # the side columns are outside too (a 3+ column map, so a middle is left)
            xs_ = sorted(set(round(x, 6) for _sl, x, _row in units))
            if len(xs_) >= 3:
                for i, (_sl, x, _row) in enumerate(units):
                    if out[i] == 0 and round(x, 6) in (xs_[0], xs_[-1]):
                        out[i] = 1
        else:
            for i, (_sl, x, _row) in enumerate(units):
                e = abs(x - 0.5)
                out[i] = 0 if e < 0.25 else (1 if e < 0.375 else 2)
        us = {i: self._seg_u(len(sl)) for i, (sl, _x, _row) in enumerate(units)}

        def swell(since):
            since %= 1.0
            if since < RISE:
                return self._smooth(since / RISE)
            if since < RISE + FALL:
                return 0.5 + 0.5 * math.cos(math.pi * (since - RISE) / FALL)
            return 0.0
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            beat_s = max(0.1, self.tap.beat_seconds)
            speed = self.scene_speeds.get('core', 1)
            wave_b = self.SPEED_BEATS[speed]
            beats = self._beat_index(beat_s) + self._beat_frac(beat_s)
            f = (beats / wave_b) % 1.0
            h, sat = self._hold_hue(t0, cycle_s=32.0)
            core = self._hue_rgb(h, sat, 1.0)
            outer = self._hue_rgb(hue_add(h, 0.5), sat, 1.0)
            for i, (sl, _x, _row) in enumerate(units):
                d = out.get(i, 0)
                for s_, u in zip(sl, us[i]):
                    if d == 0:              # the core breathes gently with each wave
                        lv = 0.9 + 0.1 * swell(f - u * SEG_LAG)
                        paint[s_] = self._hue_rgb(h, sat, lv)
                        continue
                    w = swell(f - CORE_STEP * (d - 1) - u * SEG_LAG)
                    # straight RGB through a pale middle: an exact opposite has no shorter way
                    # round the wheel, so a hue lerp could flip direction frame to frame
                    paint[s_] = self._crossfade_rgb(outer, core, w, OUTER_LV + (1.0 - OUTER_LV) * w)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    def _ghosts_loop(self, r, g, b):
        """Ghosts (Dark row, 2026-10-18, "Moire" until later that day; "do algorithms we havent
        before"): wave interference. Two waves of slightly different lengths run across the
        stage in opposite directions, and light gathers where their crests meet -- soft bright
        knots that drift, split and merge over a low glow. On a strip the waves run along the
        rope (a shorter ruler, so a long rope carries its own knots) and travel GHOST_ROPE_FAST
        times faster; every bulb samples the same field at its place on the map, with wider
        knots, so groups of bulbs brighten as the waves drift across. Nothing goes black ("Make
        sure its got a low level on all lights, the way aurora does on bulbs"). The colour leans
        a little toward its neighbour hue on one wave's side of a knot and the other way on the
        other's. Speed = how fast the waves travel. All sizes are GUESSES."""
        K1, K2 = 1.5, 1.8            # wave counts per stage width: close, so the knots are few
        V = [0.02, 0.04, 0.08, 0.16]  # wave 1, cycles per beat; wave 2 runs 0.8x the other way
        ROW_K, ROPE_K = 0.35, 1.2    # stage widths per row front to back, and along a rope
        FLOOR, HUE_LEAN = 0.15, 0.06
        GHOST_ROPE_FAST = 4.0        # "Make the movement of strips on this one 4x faster"
        units = self._hold_units()
        bands = self._row_bands(units)
        nb = max(1, len(bands) - 1)
        rowq = {i: q / float(nb) for q, (members, _f) in enumerate(bands) for i in members}
        us = {i: self._seg_u(len(sl)) for i, (sl, _x, _row) in enumerate(units)}
        pos = {}                     # slot -> (place in the field, on a strip?)
        for i, (sl, x, _row) in enumerate(units):
            rope = len(sl) > 1
            for s_, u in zip(sl, us[i]):
                pos[s_] = (x + ROW_K * rowq.get(i, 0.0) + (ROPE_K * u if rope else 0.0), rope)
        t0 = last = time.monotonic()
        p1 = p2 = 0.0
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            now = time.monotonic()
            beat_s = max(0.1, self.tap.beat_seconds)
            v = V[max(0, min(3, self.scene_speeds.get('ghosts', 1)))]
            p1 += (now - last) / beat_s * v
            p2 += (now - last) / beat_s * v * 0.8
            last = now
            h, sat = self._hold_hue(t0, cycle_s=64.0)
            for s_, (p, rope) in pos.items():
                m = GHOST_ROPE_FAST if rope else 1.0
                a = 0.5 + 0.5 * math.cos(2 * math.pi * (K1 * p - p1 * m))
                c = 0.5 + 0.5 * math.cos(2 * math.pi * (K2 * p + p2 * m))
                k = (a * c) ** 2 if rope else a * c      # bulbs: wider, softer knots
                lv = FLOOR + (1.0 - FLOOR) * k
                paint[s_] = self._hue_rgb(hue_add(h, HUE_LEAN * (a - c)), sat, lv)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    def _radar_loop(self, r, g, b):
        """Radar (Crazy row, 2026-10-18; "Radar plus kick bursts"): a bright wedge sweeps round
        the middle of the stage, snapping on fast and dying away softly behind it as it spreads
        ("a little subtle on the comedown ... but quick to appear"). Each pass paints the next
        hue and leaves it behind at a steady glow. Only lights the wedge has just passed jump up a
        little on each hit and sink back (2026-10-18, "The pulsing is too much. Only pulse on the
        strips or bulbs that have recently got the radar"); the rest of the stage holds still.
        The hits are the beat grid, which Beat Light's lock keeps on the kicks. On a strip the wedge pours along it from the inner end out (ropes run centre-out).
        One row on the map: the wedge sweeps left to right instead of round.
        Speed = beats per turn (Slow 16 .. Ultra 2). All sizes are GUESSES."""
        ATT, FALL = 0.025, 0.5       # of a turn: the wedge's snap on, then its cosine fall
        SPREAD = 0.08                # of a turn, inner end to outer end of a strip
        STEP = 0.22                  # hue per turn (~80 degrees)
        BG, KICK, KICK_DECAY = 0.3, 0.4, 3.0   # the glow; a hit's lift and how fast it sinks
        FRESH = 0.3                  # of a turn: how long after the wedge a light still lifts
        WHITEN = 0.4
        units = self._hold_units()
        bands = self._row_bands(units)
        nb = len(bands)
        rowq = {i: (q / float(nb - 1) if nb > 1 else 0.5)
                for q, (members, _f) in enumerate(bands) for i in members}
        ang = {}
        for i, (_sl, x, _row) in enumerate(units):
            if nb > 1:
                ang[i] = (math.atan2(rowq[i] - 0.5, x - 0.5) / (2 * math.pi)) % 1.0
            else:
                ang[i] = x * 0.9
        us = {i: self._seg_u(len(sl)) for i, (sl, _x, _row) in enumerate(units)}
        t0 = last = time.monotonic()
        rv = 0.0                     # turns so far, integrated so a tempo change can't jump it
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            now = time.monotonic()
            beat_s = max(0.1, self.tap.beat_seconds)
            speed = max(0, min(3, self.scene_speeds.get('radar', 1)))
            rv += (now - last) / (beat_s * self.SPEED_BEATS[speed] * 2.0)
            last = now
            kick = KICK * math.exp(-KICK_DECAY * self._beat_frac(beat_s))
            h, sat = self._hold_hue(t0, cycle_s=64.0)
            for i, (sl, _x, _row) in enumerate(units):
                for s_, u in zip(sl, us[i]):
                    since = rv - ang[i] - (u * SPREAD if len(sl) > 1 else 0.0)
                    k = math.floor(since)
                    fr = since - k
                    if fr < ATT:
                        w = self._smooth(fr / ATT)
                    elif fr < ATT + FALL:
                        w = 0.5 + 0.5 * math.cos(math.pi * (fr - ATT) / FALL)
                    else:
                        w = 0.0
                    lv = max(BG + kick * math.exp(-fr / FRESH), w)
                    paint[s_] = self._hue_rgb(hue_add(h, k * STEP), sat * (1.0 - WHITEN * w), lv)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    def _jellyfish_loop(self, r, g, b):
        """Jellyfish (Dark row, 2026-12-06; reworked 2026-12-08 -- "very uniform in colour and
        brightness ... closer to white than full colour ... roll darkness by with the jellyfish"):
        every strip carries slow comets, like a very slow shooting star. The head is solid
        colour, the tail fades toward white and then to black, and between one comet and the next
        there is TRUE black (no floor), so every strip always has a dark stretch rolling along
        with the colour. How white the tail goes differs light to light and drifts over time --
        some lights stay full colour, some go pale. Bulbs take the same comets across the stage
        (left to right, a little later row by row), so some are bright, some pale, some dark.
        Speed = beats for a comet to run the length of a strip (Slow 48 .. Ultra 6). All sizes
        are GUESSES."""
        COMET = 0.8                  # of a pass the lit comet takes; the rest is true black (0.5 until 2026-12-28:
        #                              "extremely dark"; now about 3/4 of the stage glows at any moment)
        GLOW = 0.75                  # how fast the tail dies along the comet (lower = glows for longer; was 1.2)
        OUT = 0.05                   # fainter than this is off, so a beat flash can't light it
        ATTACK = 0.12                # of a pass: the head's rise (soft, so strips show a line)
        LEN = 0.8                    # of a pass a comet takes to run a strip's length (> 1 - COMET)
        X_LAG, ROW_LAG = 0.35, 0.2   # of a pass, bulbs: per stage width, and per row back to front
        LEAN = 0.04                  # hue lean either side of the scene colour
        units = self._hold_units()
        bands = self._row_bands(units)
        nb = len(bands)
        rowq = {i: (q / float(nb - 1) if nb > 1 else 0.0)
                for q, (members, _f) in enumerate(bands) for i in members}
        us = {i: self._seg_u(len(sl)) for i, (sl, _x, _row) in enumerate(units)}
        phase = {i: (i * 0.618034) % 1.0 for i in range(len(units))}    # each light its own place
        def _is_head(sl):
            d = self._slots[sl[0]][0] if self._slots else sl[0]
            ip = self.light_map[d] if d < len(self.light_map) else None
            return isinstance(ip, str) and ip.startswith("dmx:")
        is_head = {i: _is_head(sl) for i, (sl, _x, _row) in enumerate(units)}    # swivels keep their old direction
        t0 = last = time.monotonic()
        rv = 0.0                     # passes so far, integrated so a tempo change can't jump it
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            now = time.monotonic()
            beat_s = max(0.1, self.tap.beat_seconds)
            speed = max(0, min(3, self.scene_speeds.get('jellyfish', 1)))
            rv += (now - last) / (beat_s * self.SPEED_JELLYFISH[speed])
            last = now
            h, sat = self._hold_hue(t0, cycle_s=96.0)
            # fade the whole scene in over its first 8 beats, so it never opens as a few stray lights
            fade_in = self._smooth((now - t0) / (8.0 * beat_s))
            for i, (sl, x, _row) in enumerate(units):
                rope = len(sl) > 1
                # how white this light's tail goes: 0 (stays colour) in places, up to pale
                wv = 0.5 + 0.5 * math.sin(2 * math.pi * (rv * 0.12 + phase[i] * 3.0))
                wv = max(0.0, (wv - 0.25) / 0.75)
                for s_, u in zip(sl, us[i]):
                    if rope:
                        lag = (1.0 - u) * LEN
                    elif is_head[i]:
                        lag = X_LAG * x + ROW_LAG * rowq.get(i, 0.0)
                    else:                                  # bulbs sweep the opposite way too (2026-12-08)
                        lag = X_LAG * (1.0 - x) + ROW_LAG * (1.0 - rowq.get(i, 0.0))
                    f = (rv + phase[i] - lag) % 1.0       # 0 = the head, up to 1 = long gone
                    if f >= COMET:
                        # The dark between comets: OFF, not a black that is on. That one rests at the bulbs' 5%
                        # floor, and Beat Light threw it to full while the lit ones barely changed (2026-12-28).
                        paint[s_] = None
                        continue
                    q = f / COMET
                    lv = self._smooth(f / ATTACK) * (1.0 - q) ** GLOW * fade_in
                    if lv < OUT:
                        paint[s_] = None
                        continue
                    white = wv * self._smooth(q * 1.4)
                    hue = hue_add(h, LEAN * math.sin(2 * math.pi * (rv * 0.5 - lag)))
                    paint[s_] = self._hue_rgb(hue, sat * (1.0 - white), lv)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    def _ripple_loop(self, r, g, b):
        """Ripple (Crazy row, 2026-12-06; "contiguous strip waves, obvious and rhythmic, ...
        like a low bass ripple"; 2026-12-08 "slow everything down by like 16x ... left to right
        then right to left, front to back and back to front"): ripples are launched one after
        another from alternating sides of the stage -- left, right, front, back, round again --
        and each takes a long time to cross it. Only one or two are on the stage at a time, and each
        runs straight along one axis, never diagonal: four ripples left / right, then four front /
        back, and round again. Each is a bright crest followed by a few dying
        rings with black between them, and every ripple has its own hue. A strip is laid along
        the wave's path, so a strip is one continuous moving shape. 
        Two clocks (2026-12-08, "the strips are right but the whole-stage ripple needs to happen
        faster"): SPEED_RIPPLE is how long a light takes over its own animation (Slow 80 .. Ultra 10
        beats, the slowed pace the strips keep); SPEED_RIPPLE_STAGE is how long the wave takes to
        get from one side of the stage to the other (Slow 20 .. Ultra 3 beats, about 10 s .. 1.5 s
        at 130 BPM). All sizes are GUESSES."""
        SPREAD = 0.12                # of the stage width a strip's length adds to the wave's path
        LAMBDA = 0.6                 # of a light's own ripple between rings (was 0.42: spread out)
        DECAY = 0.6                  # for a ring to fade to 1/e
        ATTACK = 0.06                # stage widths a crest takes to rise in front of itself
        DIM = 0.3                    # how bright the dim part between crests is (was 0)
        DARK_BY = 2.5                # rings until the dim part has faded to black
        HEAD_HOLD = 1.6              # swivels' ripple lasts this much longer than the others'
        HUE_STEP = 0.381966          # per ripple: golden-ratio steps, so no two live ripples share a colour
        SWEEP_BEATS = 12.0           # beats a swivel takes over its one sweep (4x slower, 2026-12-08)
        LIFE_W = (SPREAD + 3.2 * DECAY) * 1.6   # stage widths one light takes to play out its own ripple
        # of a ripple's whole life between launches, per speed: more ripples at once on Slow (7)
        # than on Ultra (2-3), 2026-12-08 ("launch more when on slow than on ultra")
        LAUNCHES = (0.55 / 12.0, 0.55 / 9.0, 0.55 / 6.0, 0.55 / 4.5)   # 3x denser, 2026-12-08 ("stagewide ripple too rare")
        DONE = 3.5 * DECAY * HEAD_HOLD           # a swivel's ripple is over (faded to ~3%) after this
        OLD = 1e-9 - DECAY * math.log(0.02)      # any ripple older than this is below 0.02, i.e. off
        lock = {}                    # swivel unit -> the ripple that reached it first, till it's done
        units = self._hold_units()
        bands = self._row_bands(units)
        nb = len(bands)
        rowq = {i: (q / float(nb - 1) if nb > 1 else 0.0)
                for q, (members, _f) in enumerate(bands) for i in members}
        us = {i: self._seg_u(len(sl)) for i, (sl, _x, _row) in enumerate(units)}
        def _is_head(sl):
            d = self._slots[sl[0]][0] if self._slots else sl[0]
            ip = self.light_map[d] if d < len(self.light_map) else None
            return isinstance(ip, str) and ip.startswith("dmx:")
        is_head = {i: _is_head(sl) for i, (sl, _x, _row) in enumerate(units)}
        head_start = {}
        for i, (sl, _x, _row) in enumerate(units):
            if is_head[i]:
                d = self._slots[sl[0]][0] if self._slots else sl[0]
                try:
                    head_start[i] = int(self.light_map[d][4:])
                except (ValueError, TypeError):
                    pass
        self._ripple_head = {}       # head start -> (progress, way, lit) for the swivels' sweep
        vertical = nb > 1            # one row on the map: only left / right to go on
        RUN = 4                      # ripples in a row on one axis, then the other axis
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            beat_s = max(0.1, self.tap.beat_seconds)
            speed = max(0, min(3, self.scene_speeds.get('ripple', 1)))
            cross = self.SPEED_RIPPLE[speed]         # beats a light takes over its own animation
            stage = self.SPEED_RIPPLE_STAGE[speed]   # beats for the wave to reach the far side
            LAUNCH = LAUNCHES[speed]
            NLIVE = min(16, int(math.ceil(1.0 / LAUNCH)))
            period = (stage + LIFE_W * cross) * LAUNCH
            beats = self._beat_index(beat_s) + self._beat_frac(beat_s)
            k = int(math.floor(beats / period))
            h, sat = self._hold_hue(t0, cycle_s=48.0)
            for i, (sl, x, _row) in enumerate(units):
                rope = len(sl) > 1
                q = rowq.get(i, 0.0)
                hold = HEAD_HOLD if is_head[i] else 1.0
                head = is_head[i]
                arrivals = []           # (ripple, how long ago it reached this light, in its own ripples)
                if not head:
                    for kk in range(k, k - NLIVE, -1):
                        way = (kk // RUN) % 2 * 2 + kk % 2 if vertical else kk % 2
                        base = (x, 1.0 - x, 1.0 - q, q)[way]
                        arrivals.append((kk, (beats - kk * period - base * stage) / cross))
                for s_, u in zip(sl, us[i]):
                    def eval_kk(kk):
                        """(level, s, way) of ripple kk at this light, or None before it arrives."""
                        way = (kk // RUN) % 2 * 2 + kk % 2 if vertical else kk % 2
                        base = (x, 1.0 - x, 1.0 - q, q)[way]    # L->R, R->L, front->back, back->front
                        # The wave reaches each light on the fast stage clock; once it has, the
                        # light plays its own ripple on the slow clock, so lights overlap (one
                        # fading while the next lights) and the wave isn't held up by the strips.
                        sg = (beats - kk * period - base * stage) / cross - (SPREAD * u if rope else 0.0)
                        if sg < -ATTACK:
                            return None
                        if sg < 0.0:
                            return self._smooth(1.0 + sg / ATTACK), sg, way
                        sh = sg / hold                  # a swivel's ripple plays out more slowly
                        ring = 0.5 + 0.5 * math.cos(2 * math.pi * sh / LAMBDA)
                        # the dim part between crests gets darker the older the ripple is, all
                        # segments together, until it reaches true black at the end
                        dim = DIM * max(0.0, 1.0 - sh / (DARK_BY * LAMBDA))
                        return (dim + (1.0 - dim) * ring) * math.exp(-sh / DECAY), sg, way
                    best, bhue, bprog, bway = 0.0, h, 0.0, 0
                    if head:
                        # a swivel finishes the ripple that reached it first (2026-12-08), then
                        # takes the oldest one still running
                        kk = lock.get(i)
                        got = eval_kk(kk) if kk is not None and kk > k - NLIVE else None
                        if got is None or got[1] > DONE:
                            kk, got = None, None
                            for cand in range(k - NLIVE + 1, k + 1):
                                g_ = eval_kk(cand)
                                if g_ is not None and g_[1] <= DONE:
                                    kk, got = cand, g_
                                    break
                        lock[i] = kk
                        if got is not None:
                            best, bway = got[0], got[2]
                            bhue = hue_add(h, HUE_STEP * kk + 0.04 * max(0.0, got[1]))
                            bprog = (got[1] + ATTACK) * cross / SWEEP_BEATS
                    else:
                        # eval_kk written out, for the ripples that can still win: a ripple is never
                        # brighter than exp(-age), so one older than `old` cannot beat `best`
                        # (or the 0.02 below which the light is off anyway). Runs per strip segment.
                        off, old, win = (SPREAD * u if rope else 0.0), OLD, None
                        for kk, arr in arrivals:
                            sg = arr - off
                            if sg < -ATTACK or sg > old:
                                continue
                            if sg < 0.0:
                                lv = self._smooth(1.0 + sg / ATTACK)
                            else:
                                dim = DIM * max(0.0, 1.0 - sg / (DARK_BY * LAMBDA))
                                lv = (dim + (1.0 - dim) * (0.5 + 0.5 * math.cos(2 * math.pi * sg / LAMBDA))) \
                                    * math.exp(-sg / DECAY)
                            if lv > best:
                                best, win = lv, (kk, sg)
                                if best > 0.02:
                                    old = 1e-9 - DECAY * math.log(best)
                        if win is not None and best > 0.02:
                            bhue = hue_add(h, HUE_STEP * win[0] + 0.04 * max(0.0, win[1]))
                    # (all but gone = off, so a beat flash can't light it: see Jellyfish)
                    paint[s_] = self._hue_rgb(bhue, sat, best) if best > 0.02 else None
                if i in head_start:
                    self._ripple_head[head_start[i]] = (max(0.0, min(1.0, bprog)), bway, best > 0.02)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    def _normie_loop(self, r, g, b):
        """Normie (the fixed Normal row, 2026-10-17; reworked 2026-10-18): every row the scene
        colour, each a little further round the wheel than the row behind it, and the whole
        gradient creeping forward -- back rows through the stage rows and on through the audience
        rows ("we have to accomodate two rows behind and in front of stage rows"). Nothing ever
        jumps: each row fades continuously into the shade the row behind it just had ("fade the
        adjacent rows colors between the two, not a straight change like checkers. Make it
        change very slow"). A soft brightness swell rides along with each step. The Stage Front
        row is no longer baked white -- the Front White switch does that for any scene.
        Speed = beats per step (Slow 32 .. Ultra 4); each step shifts the hue NORMIE_STEP, more
        with drift. NORMIE_ROW_LAG is how many steps apart neighbouring rows sit (a GUESS)."""
        NORMIE_STEP = 1.0 / 18.0         # 20 deg a step at no drift, 30 at half
        NORMIE_ROW_LAG = 1.0
        SEG_LAG = 0.5                    # steps, inner end to outer end of a strip (a GUESS)
        REST = 0.75
        # Halfway to white on every light (2026-10-18, "there is generally less color on the
        # stage"): each pixel is mixed this far toward the warmth-knob white, scaled to its own
        # brightness so the swell still reads.
        NORMIE_WHITE = 0.5
        units = self._hold_units()
        bands = self._row_bands(units)
        row_of = {i: q for q, (members, _f) in enumerate(bands) for i in members}
        us = {i: self._seg_u(len(sl)) for i, (sl, _x, _row) in enumerate(units)}
        t0 = last = time.monotonic()
        ph = 0.0                         # steps so far, integrated so a tempo change can't jump it

        def _whiten(rgb, ww):
            pm = max(rgb)
            k = pm / float(max(ww[0], ww[1], ww[2], 1))
            return tuple(int(round(c + (w * k - c) * NORMIE_WHITE)) for c, w in zip(rgb, ww))
        while not self._tls.stop.is_set() and self._is_current():
            paint = {}                      # slot -> colour, all painted at once below
            now = time.monotonic()
            beat_s = max(0.1, self.tap.beat_seconds)
            speed = self.scene_speeds.get('normie', 1)
            ph += (now - last) / (beat_s * self.SPEED_BEATS[speed] * 4.0)
            last = now
            h, sat = self._hold_hue(t0, cycle_s=128.0)
            step = NORMIE_STEP * (1.0 + self.drift_amount)
            ww = self._warm_white()
            for i, (sl, _x, _row) in enumerate(units):
                # along a strip the shade and the swell trail from the inner end out
                # (2026-10-18: strips must move, not change as one block)
                for s_, u in zip(sl, us[i]):
                    local = ph - row_of.get(i, 0) * NORMIE_ROW_LAG - u * SEG_LAG
                    swell = 0.5 - 0.5 * math.cos(2 * math.pi * local)
                    lv = REST + (1.0 - REST) * swell
                    paint[s_] = _whiten(self._hue_rgb(hue_add(h, local * step), sat, lv), ww)
            self._paint_field(paint)
            self._tls.stop.wait(self._frame_wait_dt())

    @staticmethod
    def _hue_gap(hue, avoid):
        """Smallest circular distance from `hue` to any hue in `avoid` (1.0 if none)."""
        if not avoid:
            return 1.0
        return min(min(abs(hue - a), 1.0 - abs(hue - a)) for a in avoid)

    def _disco_hue(self, base_h, variation, avoid, spread=False):
        """One disco hue drawn from base_h ± variation — the SAME drift-limited palette for bulbs and
        strips, so turning drift down narrows both. `avoid` is hues to stay away from: a slot's own
        previous hue, plus (for strip segments) its neighbours' current hues. Bulbs (spread=False) take
        the first candidate ≥1/4 of the wheel (~90°) from `avoid`, else the farthest tried. Strip
        segments (spread=True) always take the candidate FARTHEST from `avoid`, so adjacent segments
        don't cluster and a dense strip reads as varied as scattered bulbs — WITHOUT widening its
        palette past what drift allows."""
        best, best_gap = base_h, -1.0
        for _ in range(24):
            hue = hue_add(base_h, random.uniform(-variation, variation))
            gap = self._hue_gap(hue, avoid)
            if not spread and gap > 0.25:
                return hue
            if gap > best_gap:
                best, best_gap = hue, gap
        return best

    def _disco_loop(self, r, g, b):
        n = self._n_slots()
        light_hues = [None] * n
        # Strip segments draw from the same drift palette as bulbs but are pushed apart from their
        # neighbours (see _disco_hue), so a strip looks as random as the scattered bulbs instead
        # of a clustered gradient — while still only using the colours drift allows.
        #
        # A strip is chunked into DISCO_BLOCKS blocks first (see _seg_blocks), and everything
        # below — the shuffle order, the hue-avoidance, the pacing — works in BLOCK space: only
        # a block's leader is scheduled, and its hue is then stamped onto every segment in the
        # block by _paint. On a 42-zone rope that is 7 fat colour patches rather than 42 specks.
        lead, members, _bi = self._seg_blocks(self.DISCO_BLOCKS)
        strip_slots = set()
        strip_neighbors = {}
        for dev in self._comet_strip_indices:
            segs = self._dev_slot_list(dev)
            heads = [s for s in segs if lead.get(s, s) == s]
            for k, s in enumerate(heads):
                strip_slots.add(s)
                nb = []
                if k > 0:
                    nb.append(heads[k - 1])
                if k < len(heads) - 1:
                    nb.append(heads[k + 1])
                strip_neighbors[s] = nb

        def _hue_for(slot, base):
            if slot in strip_slots:
                avoid = [light_hues[slot]] + [light_hues[nb] for nb in strip_neighbors[slot]]
                return self._disco_hue(base, variation, [a for a in avoid if a is not None], spread=True)
            prev = light_hues[slot]
            return self._disco_hue(base, variation, [prev] if prev is not None else [])

        # Update order: a shuffled permutation of the LIVE slots only (mapped device, drivable
        # segment — see _live_slot_list) so slots change in a quasi-random order, NOT a 1→N sweep.
        # Empty cells / excluded segments used to be in this order too, so a beat-tick landing on
        # one recolored nothing visible — a randomly skipped beat ("sometimes 1, sometimes none").
        # Reshuffled each time every live slot has been hit once.
        # Block leaders only — a block is one unit of change, so the whole strip is not
        # recoloured 42 times per pass. n_live therefore counts BLOCKS, which is what keeps
        # _density's per-tick count and the decay time tau paced by what the eye actually sees.
        live = [s for s in (self._live_slot_list() or list(range(n)))
                if lead.get(s, s) == s]
        n_live = len(live)
        # Strips do NOT take part in the shuffle (user request 2026-10-07): their blocks bloom
        # outward from the stage centre, skipping every other one and coming back for it —
        # inner block 1 on every strip at once, then 3, 5, 7, then 2, 4, 6 — "so it doesn't
        # look like as steady of an animation, still almost feels barely random". Blocks are
        # ranked by their innermost segment (_slot_seg_pos is 0 at a rope's stage-centre end),
        # so the two ropes facing out from the middle change as mirror pairs. Each rank is one
        # GROUP that _paint lands on the same tick; the groups are spread evenly through each
        # pass between the shuffled bulbs, so the bloom keeps a steady pace.
        live_set = set(live)
        ranked = {}
        for dev in self._comet_strip_indices:
            heads = [s for s in self._dev_slot_list(dev) if lead.get(s, s) == s and s in live_set]
            heads.sort(key=lambda h_: min(self._slot_seg_pos.get(m, 0)
                                          for m in members.get(h_, (h_,))))
            for k, h_ in enumerate(heads):
                ranked.setdefault(k, []).append(h_)
        ranks = sorted(ranked)
        strip_groups = [ranked[k] for k in ranks[0::2] + ranks[1::2]]
        in_strip = set(s for grp in strip_groups for s in grp)
        loose = [s for s in live if s not in in_strip]

        def _new_order():
            random.shuffle(loose)
            out = [[s] for s in loose]
            total = len(out) + len(strip_groups)
            for gi, grp in enumerate(strip_groups):
                out.insert(int(gi * total / len(strip_groups)), grp)
            return out

        order = _new_order()
        h0, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        variation = 0.1 + self.drift_amount * 0.4
        now = time.time()
        slot_t0 = [now] * n          # when each slot last got a new hue (sawtooth reset point)
        recolored = []               # slots given a new hue on THIS beat tick — with recipes on
                                     # (see _desc_active) these are the only ones that need
                                     # re-describing, because nothing else about the envelope
                                     # changes between ticks except the clock the worker reads.
        desc_tau = None              # the tau the live recipes were written with
        described = set()            # slots whose recipe currently stands on the bus

        def _paint(slot, hue, when):
            """Stamp one block's new hue and envelope start onto every segment in it. Each
            member keeps its OWN light_hues/slot_t0 entry holding the identical value, so the
            render loop below, _desc_write and the crossfade all stay plain per-slot code —
            a block is a scheduling idea here, never a new kind of thing to draw."""
            for s in members.get(slot, (slot,)):
                light_hues[s] = hue
                slot_t0[s] = when
                recolored.append(s)

        # Entry: NO separate blocking cascade phase — slots are revealed by the exact same shuffled
        # per-tick recolor that drives ongoing motion below (light_hues starts all-None, dark, and
        # fills in at the steady-state pace). That's what makes this a genuinely SLOW, graceful
        # rollout instead of a fast batch-reveal, and there's no seam/flash where a faster cascade
        # hands off to a differently-paced main loop (the old two-phase design's "10 bulbs then all
        # at once a beat later" bug — the hand-off reset every slot's fade-envelope clock to the
        # same instant, flashing the whole stage to full brightness together). Hold/preview
        # (_instant) still snaps the whole stage on at once, no rollout.
        pos = 0
        if self._instant:
            for grp in order:
                for i in grp:
                    _paint(i, _hue_for(i, h0), now)
            pos = len(order)

        # Density: change several slots per beat-quantized tick on a big stage — sized on the
        # LIVE slot count, so empty cells don't inflate how many changes a tick claims to make.
        per_tick = self._density(n_live)
        # Beat-grid tick (same primitive Checkers/Tapchase use via _beat_index) instead of a
        # wall-clock "next_change" deadline: the deadline scheme drifted whenever a tick's own
        # work (per_tick network dispatches below) ate into its own interval, so the NEXT check
        # could land past two or more deadlines at once — collapsing multiple beat-ticks into a
        # single per_tick recolor, then catching up with a burst of back-to-back ticks right
        # after. That read as "sometimes 1, sometimes 3" bulbs changing instead of a steady one-
        # per-beat-subdivision pace. _beat_index is anchored to the shared phase_origin, so it
        # can only ever be a beat-tick behind, not several — and it lines up with the actual tap
        # tempo instead of this loop's own possibly-late wall-clock reads.
        last_tick = -1
        # The initial fill-in (every slot's first hue, pos 0..n_live-1) always runs at 2x ultra
        # (SPEED_DISCO[3] * 2) regardless of disco's own speed slider — the "roll out fast"
        # entry, matching the pace _rollout_step_beats() now also uses for this scene's generic
        # reveal gate — then the very first reshuffle/wrap (the whole stage has now been hit
        # once) hands off to the actual selected speed for ongoing motion.
        filling = not self._instant and pos < len(order)
        while not self._tls.stop.is_set() and self._is_current():
            r, g, b = self.live_color
            h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
            changes_per_beat = self.DISCO_FILL_CHANGES_PER_BEAT if filling else self.SPEED_DISCO[self.scene_speeds.get('disco', 1)]
            interval = self.tap.beat_seconds / changes_per_beat
            variation = 0.1 + self.drift_amount * 0.4
            now = time.time()
            tick = self._beat_index(interval)
            if tick != last_tick:        # scatter the next batch of new hues on the beat-tick
                last_tick = tick
                self._beat_edge(interval)
                # If this is the OUTGOING generation of a live crossfade rollout, some of `order`
                # has been claimed by the incoming scene (see _set_slot) — those _set_slot calls
                # are silent no-ops now, so counting them against per_tick would quietly starve
                # disco's own pace as more of the stage gets claimed (it would look like disco
                # was slowing down as the new scene rolled in, when really it was just wasting
                # more and more of its per-tick budget on slots it no longer owns). Skip claimed
                # slots without spending the budget on them instead.
                outgoing = (self._tls.gen == self._outgoing_gen
                            and time.monotonic() < self._outgoing_deadline)
                changed = 0
                scanned = 0
                while changed < per_tick and scanned < len(order):
                    if pos >= len(order):    # whole stage hit once → reshuffle and start over
                        order = _new_order()
                        pos = 0
                        filling = False
                    grp = order[pos]
                    pos += 1
                    scanned += 1
                    # A strip group is several blocks landing together; each counts against
                    # per_tick so the pass still takes n_live changes, as before.
                    for target in grp:
                        if outgoing and target in self._reveal_claimed:
                            continue
                        _paint(target, _hue_for(target, h), now)
                        changed += 1
            # Each slot decays from its last recolor toward the floor over the time it takes the
            # shuffle to come back around to it (~n/per_tick ticks) — "fade until replaced". 2x'd
            # so a slot lingers well past its next scheduled recolor instead of hitting true black
            # right before the shuffle reaches it again.
            tau = 2.0 * max(interval, (n_live / max(1, per_tick)) * interval)
            # Lever B. Disco's envelope is a pure function of (hue, t0, tau) — nothing about it
            # varies from frame to frame except the clock — so with recipes on, the workers are
            # told what each segment is DOING and evaluate it on their own 40Hz ticks. The loop
            # below then runs only for the handful of slots recoloured on a beat tick (or for
            # all of them when tau moves), instead of every slot every frame. Bulb slots and
            # anything a hold or crossfade owns still go through _set_slot_env exactly as
            # before — see _desc_active, which says no to the whole frame rather than guessing
            # per segment.
            desc = self._desc_active()
            if desc:
                self._desc_publish_bri()
                if not self._desc_live or tau != desc_tau:
                    # First described frame, or the decay time moved: every recipe is restated.
                    skip = ()
                    self._desc_live, desc_tau = True, tau
                    described.clear()
                else:
                    # Steady state, and this is the whole of Lever B: a segment whose recipe
                    # still stands is not touched at all. No hue conversion, no _set_slot, no
                    # brightness pass, no bus write — the worker is already drawing its frames.
                    skip = described.difference(recolored)
            else:
                if self._desc_live:
                    self._desc_clear_all()   # hand every segment back before repainting it
                    described.clear()
                    desc_tau = None
                skip = ()
            for slot in range(n):
                hue = light_hues[slot]
                if hue is None:
                    continue
                if slot in skip:
                    continue
                dr, dg, db = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
                cr, cg, cb = int(dr * 255), int(dg * 255), int(db * 255)
                # Bulbs are never describable (the recipe carries the STRIP brightness curve,
                # and a flood slot has no segment), so they keep being painted every frame
                # exactly as before — skipping them would freeze their envelope mid-decay.
                if desc and self._desc_write(slot, cr, cg, cb, slot_t0[slot], tau):
                    described.add(slot)
                    continue
                described.discard(slot)
                self._set_slot_env(slot, cr, cg, cb, self._saw_frac(slot_t0[slot], tau, now))
            del recolored[:]
            self._tls.stop.wait(self._frame_wait_dt(interval))

    def _strobe_loop(self):
        # Phase-locked to the shared beat grid via _beat_index (same idiom Checkers/Disco use)
        # instead of a free-running self-timed toggle, so flashes land exactly on-beat and stay
        # in sync with other on-beat scenes/taps instead of drifting from whenever this scene
        # happened to start.
        last_tick = None
        # Which parity of the half-period grid is the LIT half. Anchored on the first tick this
        # loop sees so strobe always opens on a full-length flash — root cause of the 2026-09-07
        # report "it takes almost 0.5-1s for the strobing to actually start, and the speed feels
        # off until it settles". The parity used to be hardcoded to `tick % 2 == 0`, i.e. tied to
        # the beat grid's own origin, so entering strobe on an odd tick meant the scene's very
        # first act was to black the whole stage out and hold it there for a full half-period
        # before the first flash — 0.5s at the default speed, a full 1.0s at Slow. Landing
        # mid-tick made that opening dark stretch a random partial length too, which is the
        # "speed varies then settles" part. Anchoring the parity instead costs at most a half-beat
        # of phase offset against the other on-beat scenes, which is invisible on a scene that is
        # itself a symmetric on/off square wave, and buys an instant response on press.
        lit_parity = None
        # Color Drift on Strobe: each flash steps the hue on from the last, so at full drift the
        # stage walks the whole wheel in STROBE_HUE_CYCLE_S. The global drift thread already wanders
        # live_color, but at DRIFT_HUE_PER_SEC * max DRIFT_SPEED_MULT = 0.04 hue/s that is a full
        # wheel every 25s — which on a scene made of instantaneous flashes reads as "the knob does
        # nothing" (2026-09-07 user report). This rides ON TOP of live_color, so the chosen swatch
        # is still where the walk starts and the ordinary drift still moves the base underneath.
        # At drift 0 it contributes exactly nothing and Strobe is bit-for-bit what it was.
        STROBE_HUE_CYCLE_S = 4.0
        hue_t0 = time.monotonic()
        # Every light on every flash. (2026-10-12 tried random half-rig clusters; the user read
        # them as lights being skipped and asked for all of them back, 2026-10-14.)
        n_slots = self._n_slots()
        while not self._tls.stop.is_set() and self._is_current():
            r, g, b = self.live_color
            speed = self.scene_speeds.get('strobe', 1)
            half = max(0.03, self.tap.beat_seconds * self.SPEED_STROBE[speed] / 2)
            tick = self._beat_index(half)
            if lit_parity is None:
                lit_parity = tick % 2
            if tick != last_tick:
                last_tick = tick
                self._beat_edge(half)
                if tick % 2 == lit_parity:
                    d = self.drift_amount
                    if d > 0:
                        # Sampled once per flash and held for it, rather than re-pushed every
                        # frame: a flash is a single instantaneous look. So the wheel is walked
                        # in flash-sized steps, which is what the eye reads on a strobe anyway.
                        h, s_, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
                        h = hue_add(h, (time.monotonic() - hue_t0) * d / STROBE_HUE_CYCLE_S)
                        fr, fg, fb = colorsys.hsv_to_rgb(h, s_, v)
                        r, g, b = int(fr * 255), int(fg * 255), int(fb * 255)
                    self._paint_reliable([(r, g, b)] * n_slots)
                else:
                    # Per slot, like the flash: a whole-rig set_all here bypassed _set_slot,
                    # so the next cluster's _set_slot saw "already that colour" and the sim's
                    # map never saw the dark half at all.
                    self._paint_reliable([None] * n_slots)
            self._tls.stop.wait(self._frame_wait_dt(half))

    # ── Hold-row scenes (2026-10-12) ──────────────────────────────────────────
    # Lightsabers, Wave, Siren and Stars: made to be HELD for a moment, never auto-picked
    # (HOLD_SCENES). They work on whole lights ("units": a bulb, or every live segment of a
    # strip) placed left to right, so "every other light" and "the left half" mean what they
    # look like on stage.

    def _hold_units(self):
        """[(slots, x, row)] for every whole light, sorted left to right. x is 0..1 across the
        map's COLUMNS (the light's own map square, _cell), so a strip counts as one light at its
        square like a bulb does. The slot field (_slot_xy) is the wrong ruler here: strips are
        laid flat at their full length, so a few long ropes stretch it and every bulb ends up
        bunched in one narrow stretch of x -- a wave lit them all at once and "the left half"
        was mostly rope."""
        if not self._slots:
            groups = {i: [i] for i in range(self._n())
                      if not self.light_map or (i < len(self.light_map)
                                                and self.light_map[i] is not None)}
        else:
            groups = {}
            for slot, (dev, seg) in enumerate(self._slots):
                ip = self.light_map[dev] if dev < len(self.light_map) else None
                if ip is None:
                    continue
                if seg > 0 and (seg - 1) in self._seg_disabled.get(ip, ()):
                    continue
                groups.setdefault(dev, []).append(slot)
        cells = {dev: self._cell(dev) for dev, sl in groups.items() if sl}
        if not cells:
            return []
        lo = min(c[0] for c in cells.values())
        span = max(c[0] for c in cells.values()) - lo
        units = [(sorted(groups[dev], key=lambda s_: self._slot_seg_pos.get(s_, 0)),
                  (c[0] - lo) / float(span) if span else 0.5, c[1])
                 for dev, c in cells.items()]
        units.sort(key=lambda u: (u[1], u[2]))
        return units

    def _paint_reliable(self, colors):
        """One whole-stage look, sent twice like _set_all_reliable: colors[slot] is (r, g, b) or
        None for off. For the hard-cut hold scenes, where a dropped packet is a visibly wrong
        light for a whole beat."""
        for _pass in range(2):
            for slot, c in enumerate(colors):
                if c is None:
                    self._set_slot(slot, 0, 0, 0, on=False, force=True)
                else:
                    self._set_slot(slot, c[0], c[1], c[2], force=True)
            if _pass == 0:
                if self._tls.stop.wait(self.RESEND_GAP_S):
                    return

    def _hold_hue(self, t0, cycle_s=8.0):
        """The base hue for a hold scene: live_color's hue, walked round the wheel at a rate set
        by Color Drift (a full wheel every cycle_s at full drift; still at drift 0). Same idea as
        Strobe's flash-stepped walk -- the global drift alone is far too slow to read."""
        r, g, b = self._live_color_eased()
        h, s_, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        h = hue_add(h, (time.monotonic() - t0) * self.drift_amount / cycle_s)
        return h, (s_ if (r or g or b) else 1.0)

    @staticmethod
    def _hue_rgb(h, s=1.0, v=1.0):
        fr, fg, fb = colorsys.hsv_to_rgb(h % 1.0, s, v)
        return int(fr * 255), int(fg * 255), int(fb * 255)

    def _lightsabers_loop(self):
        """Every other light is group A, the rest group B. On the beat A flashes the colour while
        B is dark, then A goes dark and B flashes the OPPOSITE hue -- two light-saber teams
        trading blows. Speed = beats per swap; drift walks both colours round the wheel.

        "Every other" is counted along each map row and offset by the row, a checkerboard:
        alternating along one left-to-right list instead put whole rows on one team whenever
        two rows line up column for column."""
        units = self._hold_units()
        n_slots = self._n_slots()
        team, rank_in_row = {}, {}
        for sl, _x, row in units:                 # already left to right
            k = rank_in_row.get(row, 0)
            rank_in_row[row] = k + 1
            for s_ in sl:
                team[s_] = (k + row) % 2
        t0 = time.monotonic()
        last_tick, lit_parity = None, None
        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('lightsabers', 1)
            per = max(0.06, self.tap.beat_seconds * self.SPEED_LIGHTSABERS[speed])
            tick = self._beat_index(per)
            if lit_parity is None:
                lit_parity = tick % 2   # open on team A, whatever the grid's phase
            if tick != last_tick:
                last_tick = tick
                self._beat_edge(per)
                h, sat = self._hold_hue(t0)
                side = 0 if tick % 2 == lit_parity else 1
                col = self._hue_rgb(h if side == 0 else hue_add(h, 0.5), sat)
                self._paint_reliable([col if team.get(s_) == side else None
                                      for s_ in range(n_slots)])
            self._tls.stop.wait(self._frame_wait_dt(per))

    def _row_ranks(self, units):
        """{unit index: (rank, n)} -- each light's place left to right within its own map row,
        and how many lights that row has. Wave and Siren step light by light at 1/n of their
        time per light, so a row of 4 and a row of 12 both cross in the same time and the gaps
        between lights don't speed anything up or slow it down."""
        rows = {}
        for i, (_sl, x, row) in enumerate(units):
            rows.setdefault(row, []).append(i)
        out = {}
        for members in rows.values():
            members.sort(key=lambda i: units[i][1])
            for r, i in enumerate(members):
                out[i] = (r, len(members))
        return out


    def _siren_loop(self):
        """Each half of every map row bursts outward from the middle, light by light: the left
        half in the colour, the right half in its opposite. A burst steps one light every 1/n of
        the burst (n = lights in that half), so it reaches the far end just as the next one
        leaves the middle. The right half fires halfway through the left's burst, and each keeps
        spreading while the other starts -- so there are always lights on, pushing outward.
        Every light stays lit SIREN_ON_FRACTION of a burst and fades out over the end of it.
        Beat-locked: a burst starts on the grid. Speed = beats per full left + right cycle (one
        burst a side); drift walks both colours round the wheel. Reworked 2026-10-12 from
        alternating double flashes of each whole half."""
        FADE_FROM = 0.6              # of the lit time: full until here, then fades to dark
        units = self._hold_units()
        ranks = self._row_ranks(units)
        legs = {}                    # unit -> [(side, k from the middle, lights in that half)]
        for i, (r, n) in ranks.items():
            half = n // 2
            if n % 2:                # an odd middle light starts BOTH bursts
                legs[i] = ([(0, half - r, half + 1)] if r <= half else []) + \
                          ([(1, r - half, half + 1)] if r >= half else [])
            else:
                legs[i] = [(0, half - 1 - r, half)] if r < half else [(1, r - half, half)]
        t0 = time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            speed = self.scene_speeds.get('siren', 1)
            burst = max(0.1, self.tap.beat_seconds * self.SPEED_SIREN[speed] / 2.0)
            u = self._beat_index(burst) + self._beat_frac(burst)    # bursts since the grid's origin
            h, sat = self._hold_hue(t0)
            self._siren_hs = (h, sat)        # the swivels flash this hue and its opposite
            for i, (sl, _x, _row) in enumerate(units):
                best, col = 0.0, None
                for side, k, n in legs.get(i, ()):
                    f = (u - 0.5 * side - k / float(n)) % 1.0     # how far into this light's turn
                    if f >= self.SIREN_ON_FRACTION:
                        continue
                    g = f / self.SIREN_ON_FRACTION
                    level = 1.0 if g < FADE_FROM else 1.0 - (g - FADE_FROM) / (1.0 - FADE_FROM)
                    if level > best:
                        best, col = level, self._hue_rgb(h if side == 0 else hue_add(h, 0.5), sat, level)
                for s_ in sl:
                    if col is None:
                        self._set_slot(s_, 0, 0, 0, on=False)
                    else:
                        self._set_slot(s_, *col)
            self._tls.stop.wait(self._frame_wait_dt(burst))

    def _stars_loop(self):
        """A slow starfield: well over half the lights are twinkling at any moment, each fading
        softly up to a glow and back down at its own time, in the colour. Made for a breakdown. (The moving heads' green
        star effect will join this scene when they are wired in.) Speed = how long one star's
        twinkle lasts; drift spreads the stars' hues."""
        STAR_FRACTION = 0.75         # roughly this share of the lights glowing at once
        STAR_PEAK = 0.6
        units = self._hold_units()
        # Strips don't twinkle: they play the collide show (_stars_strips, 2026-10-16).
        ropes = [u for u in units if len(u[0]) >= self.STARS_ROPE_MIN]
        units = [u for u in units if len(u[0]) < self.STARS_ROPE_MIN]
        n_slots = self._n_slots()
        for s_ in range(n_slots):
            self._set_slot(s_, 0, 0, 0)
        stars = {}                   # unit -> (t_start, dur, hue offset)
        t0 = last = time.monotonic()
        rope_ph = 0.0                # strip rounds so far, integrated (see _stars_strips)
        while not self._tls.stop.is_set() and self._is_current():
            now = time.monotonic()
            speed = self.scene_speeds.get('stars', 1)
            dur = max(0.4, self.tap.beat_seconds * self.SPEED_STARS[speed])
            want = max(1, int(round(len(units) * STAR_FRACTION))) if units else 0
            idle = [u for u in range(len(units)) if u not in stars]
            first = not stars
            while len(stars) < want and idle:
                u = idle.pop(random.randrange(len(idle)))
                d_ = dur * random.uniform(0.7, 1.4)
                # The opening field starts mid-twinkle at random points, or the whole sky would
                # breathe in and out together.
                stars[u] = (now - (random.uniform(0, d_) if first else 0.0), d_,
                            random.uniform(-1.0, 1.0))
            h, sat = self._hold_hue(t0, cycle_s=30.0)
            spread = 0.04 + 0.25 * self.drift_amount
            for u, (ts, d, ofs) in list(stars.items()):
                f = (now - ts) / d
                sl = units[u][0]
                if f >= 1.0:
                    del stars[u]
                    for s_ in sl:
                        self._set_slot(s_, 0, 0, 0)
                    continue
                col = self._hue_rgb(hue_add(h, ofs * spread), sat, STAR_PEAK * math.sin(math.pi * f))
                for s_ in sl:
                    self._set_slot(s_, *col)
            round_s = max(1.2, self.tap.beat_seconds * self.SPEED_STARS[speed] * 1.5)
            rope_ph += (now - last) / round_s
            last = now
            if ropes:
                self._stars_strips(ropes, rope_ph, h, sat)
            self._tls.stop.wait(self._frame_wait_dt())

    # Stars' strips (2026-10-16: "like fireworks but different somehow, maybe going from both
    # sides inward and exploding again or other weird combos"): each round, sparks race in from
    # both ends of every strip, meet, and burst outward in the opposite colour. The round picks
    # one of STARS_ROPE_PLAYS, the same on every strip:
    #   middle   meet in the middle
    #   off      meet off centre (the sparks run at different speeds to arrive together)
    #   through  pass through each other and burst at the far ends
    #   pairs    two collisions at once, a quarter in from each end
    STARS_ROPE_MIN = 4               # a light with this many segments is a strip
    STARS_ROPE_PLAYS = ("middle", "off", "through", "pairs")
    STARS_FLIGHT = 0.45              # of a round: the sparks fly
    STARS_BURST = 0.45               # ...then the burst spreads and fades; the rest is dark
    STARS_TAIL = 0.12                # a spark's tail, in strip lengths
    STARS_SHELL = 0.06               # the burst's bright rim, in strip lengths

    STARS_TURN = 0.3                 # of the burst: the spark colour fades into the opposite

    def _stars_strips(self, ropes, ph, h, sat):
        # ph counts rounds, integrated by the caller: k and u used to come from wall time over
        # the CURRENT round length, so any tempo or speed change jumped every strip into another
        # round mid-show (2026-10-18 audit: "lights fade instead of having harsh discontinuity").
        k = int(ph)
        u = ph - k
        rng = random.Random("stars-rope|%d" % k)
        play = rng.choice(self.STARS_ROPE_PLAYS)
        m = rng.uniform(0.25, 0.4) * rng.choice((-1, 1)) + 0.5 if play == "off" else 0.5
        # (spark start, meeting point) pairs, and where the bursts happen
        if play == "pairs":
            sparks = [(0.0, 0.25), (0.5, 0.25), (0.5, 0.75), (1.0, 0.75)]
            bursts = [0.25, 0.75]
        elif play == "through":
            sparks = [(0.0, 1.0), (1.0, 0.0)]
            bursts = [0.0, 1.0]
        else:
            sparks = [(0.0, m), (1.0, m)]
            bursts = [m]
        for slots, _x, _row in ropes:
            n = len(slots)
            for i, s_ in enumerate(slots):
                x = i / float(n - 1)
                lvl, turn = 0.0, 0.0
                if u < self.STARS_FLIGHT:
                    f = self._ease_io(u / self.STARS_FLIGHT)
                    for a, b in sparks:
                        head = a + (b - a) * f
                        behind = (x - head) * (1.0 if a < b else -1.0) * -1.0   # >0 behind it
                        lead = max(1.5 / n, 0.1)      # a soft nose, not a hard front
                        if -lead <= behind <= self.STARS_TAIL and min(a, b) - 1e-9 <= x <= max(a, b) + 1e-9:
                            lvl = max(lvl, (1.0 - max(0.0, behind) / self.STARS_TAIL)
                                      * self._smooth(1.0 + behind / lead)
                                      * self._smooth(u / (0.15 * self.STARS_FLIGHT)))  # lit up, not popped on
                elif u < self.STARS_FLIGHT + self.STARS_BURST:
                    g = (u - self.STARS_FLIGHT) / self.STARS_BURST
                    r = 0.35 * (1.0 - (1.0 - g) ** 2)           # fast out, slowing
                    fade = (1.0 - g) ** 1.5
                    for c in bursts:
                        d = abs(abs(x - c) - r)
                        rim = math.exp(-(d / self.STARS_SHELL) ** 2)
                        glow = 0.35 * max(0.0, 1.0 - abs(x - c) / max(r, 1e-3)) if abs(x - c) <= r else 0.0
                        lvl = max(lvl, fade * max(rim, glow))
                    # the burst's opposite colour fades in rather than flipping at full
                    turn = self._smooth(g / self.STARS_TURN)
                if lvl < 0.03:
                    self._set_slot(s_, 0, 0, 0, on=False)   # truly dark, not "on at black"
                elif turn <= 0.0:
                    self._set_slot(s_, *self._hue_rgb(h, sat, min(1.0, lvl)))
                else:
                    self._set_slot(s_, *self._crossfade_rgb(self._hue_rgb(h, sat),
                                                            self._hue_rgb(hue_add(h, 0.5), sat),
                                                            turn, min(1.0, lvl)))

    @staticmethod
    def _ease_io(u):
        u = max(0.0, min(1.0, u))
        return u * u * (3.0 - 2.0 * u)

    # Hollywood with no swivels (2026-12-31): everything at Dim's level in the stage colour while one light at a time turns
    # bright white, going round the map like the searchlights. Seconds a light by the speed knob, then how long each
    # one takes to come up and to sink back (the next one is already coming up).
    HOLLYWOOD_STEP_S = (1.5, 1.0, 0.75, 0.5)
    HOLLYWOOD_IN_S, HOLLYWOOD_OUT_S = 0.12, 0.3

    @staticmethod
    def _hollywood_tour(spots):
        """The order the white goes in, as places in `spots` [(col, row, cols, rows)]: round the middle of the map,
        clockwise as drawn from the top left; on a single row, left to right and back."""
        def at(k):
            c, r, nc, nr = spots[k]
            return (2.0 * c / (nc - 1) - 1.0 if nc > 1 else 0.0), (2.0 * r / (nr - 1) - 1.0 if nr > 1 else 0.0)
        ks = list(range(len(spots)))
        if len({s[1] for s in spots}) <= 1:
            ks.sort(key=lambda k: spots[k][0])
            return ks + ks[-2:0:-1]
        start = math.atan2(-1.0, -1.0)
        return sorted(ks, key=lambda k: (round((math.atan2(at(k)[1], at(k)[0]) - start) % (2.0 * math.pi), 6)
                                         % round(2.0 * math.pi, 6), -math.hypot(*at(k)), k))

    def _hollywood_loop(self):
        """Hollywood: the whole stage dark except the moving heads, white LED, sweeping the sky
        slowly (HeadMotion's "hollywood" row does the moving). Colour, speed and drift don't
        change the light; speed only sets how low the heads dip. Repainted every half second so nothing
        else (a stray flash, a late write) can leave a light on. With no swivel switched on: _hollywood_tour."""
        turn, since = 0, time.monotonic()
        while not self._tls.stop.is_set() and self._is_current():
            dmx = _DMX[0]
            heads, devs = set(), []
            for i, a in enumerate(self.light_map):
                if not a:
                    continue
                st = dmx_start(a) if is_dmx(a) and dmx is not None else None
                if st is not None and dmx.is_head(st):
                    if dmx.head_is_on(st):
                        heads.update(self._dev_slot_list(i))
                elif st is None or not (dmx.is_scorp(st) or dmx.is_fog(st)):    # (those are no spotlight)
                    devs.append(i)
            if heads or not devs:
                # The heads show the white LED alone (HeadMotion.WHITE_LED, user 2026-10-13).
                for s_ in range(self._n_slots()):
                    v = 255 if s_ in heads else 0
                    self._set_slot(s_, v, v, v)
                self._tls.stop.wait(0.5)
                continue
            # A strip that is not "Lit when Dim" (Devices) stays dark and gets no turn (2026-12-31). With nothing else on
            # the map they all take turns, or the stage would be black.
            turns = [k for k, i in enumerate(devs) if self.light_map[i] not in self._dim_off_ips] or list(range(len(devs)))
            tour = [turns[t] for t in self._hollywood_tour([self._grid_pos(devs[k]) for k in turns])]
            step = self.HOLLYWOOD_STEP_S[max(0, min(3, int(self.scene_speeds.get("hollywood", 1))))]
            now = time.monotonic()
            if now - since > 5.0 * step:        # (a long stall: carry on, don't race through the lights)
                since = now
            while now - since >= step:
                turn, since = turn + 1, since + step
            up = HeadMotion._ease((now - since) / self.HOLLYWOOD_IN_S)
            down = 1.0 - HeadMotion._ease((now - since) / self.HOLLYWOOD_OUT_S)
            lit = {tour[turn % len(tour)]: up}
            if turn:
                last = tour[(turn - 1) % len(tour)]
                lit[last] = max(down, lit.get(last, 0.0))
            base = self._dim_rgb(*self._live_color_eased())
            for k, i in enumerate(devs):
                a = self.light_map[i]
                dark = a in self._dim_off_ips       # Devices: this kind of strip is not "Lit when Dim"
                bg = (0, 0, 0) if dark else self._bri_apply(*base, True, window=True, strip=self._bri_kind(i))[:3]
                w = lit.get(k, 0.0)
                c = tuple(int(round(v + (255 - v) * w)) for v in bg)
                for s_ in self._dev_slot_list(i):
                    self._set_slot(s_, *c)
            self._tls.stop.wait(self._frame_wait_dt())

    def _discoball_loop(self):
        """Disco Ball (Hold): everything dark except what throws light on the ball -- every swivel
        (white; HeadMotion sends them all to the ball, whatever Pointing ticks) and every Disco
        Ball light. The Front White row stays white if that switch is on (see _set_light);
        with it off, even that row is dark. Repainted twice a second so nothing else can leave a
        light on."""
        dmx = _DMX[0]
        heads = set()
        for i, a in enumerate(self.light_map):
            if a and is_dmx(a) and dmx is not None and dmx.is_head(dmx_start(a)):
                heads.update(self._dev_slot_list(i))
        last = None
        while not self._tls.stop.is_set() and self._is_current():
            for s_ in range(self._n_slots()):
                if s_ in heads:
                    self._set_slot(s_, 255, 255, 255)
                else:
                    self._set_slot(s_, 0, 0, 0, on=False)
            # the Disco Ball lights cycle colour together: repaint them (through _set_light, where
            # the override lives) only when the shared colour stepped
            rgb = self.disco_ball_rgb()
            if rgb != last:
                last = rgb
                self.refresh_spot_lights()
            self._tls.stop.wait(0.25)

    # ── Calibration Mapping ───────────────────────────────────────────────────

    def open_map(self):
        """The Map button: straight to the stage. A rig with nothing on its stage starts at the squares."""
        if any(self.light_map):
            self.start_remap()
        else:
            self.start_mapping()

    def start_over(self):
        """The stage screen's Start over: every light is placed again, from the squares. The old map stays
        until lights are placed (cancel_mapping, done_mapping)."""
        if self._mapping_active:
            return
        self._identify_end()
        self._clear_remap()
        self.start_mapping()

    def start_mapping(self):
        """Set up a full placing session and wait for the squares (/mapping/grid). No search (2026-12-27:
        finding lights is Devices' job): it places what is on the map now, what the last search found, and
        the wired lights."""
        if self._mapping_active:
            return  # already in progress: ignore a double tap
        if getattr(self, "_air", None) is not None:
            self.air_test_stop("Map opened")   # a Map must never see, place or save a fake strip
        # Fresh off disk, so a segment count changed in an earlier session sizes this one's grid.
        self._resolve_seg_counts()
        self._mapping_old_map = list(self.light_map)
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_touched_lights = False
        self._mapping_current = 0
        self._mapping_assignments = []
        self._mapping_queue = []
        self._mapping_history = []
        self._mapping_assigned_positions = set()
        self._mapping_dirs = {}
        self._mapping_segs = {}
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current_seg = 1
        # A mapped light that isn't answering can't be placed by blinking; Done leaves it where it was.
        here = [ip for i, ip in enumerate(self.light_map) if ip and i not in self.offline_indices]
        self._mapping_ips = self._with_dmx([ip for ip in dict.fromkeys(here + self._found_ips) if not is_dmx(ip)])
        self._mapping_found_count = len(self._mapping_ips)
        self._mapping_found_bridge = _count_bridged(self._mapping_ips)
        # _mapping_active stays False until /mapping/grid is called
        self._mapping_error = None if self._mapping_ips else "no_lights"
        print(f"[Map] Placing {len(self._mapping_ips)} light(s) — waiting for grid config")

    def _stop_mapping_loop(self):
        self._mapping_stop.set()
        if self._mapping_thread and self._mapping_thread.is_alive():
            self._mapping_thread.join(timeout=2)
        self._mapping_stop.clear()
        self._mapping_thread = None
        with self._strip_lock:
            touched = list(self._strip_mapping_suppress)
            self._strip_mapping_suppress.clear()
        # A mapping session leaves every strip it touched out of razer mode (razer_exit above,
        # plus its own raw colorwc sends). The engine's own driver knows that — it did it — but
        # the workers do not, and a worker that still thinks a strip is armed streams frames it
        # will never act on: the strip stays BLACK after a remap that mapped perfectly. Re-arm
        # them all, which just makes each worker redo the activation handshake on its next frame.
        for ip in touched:
            self._strip_worker_rearm(ip)

    def _light_mapping_bulb(self, disc_idx):
        """Continuous loop: active light = bright white, all others = near-black. If the active
        device is a strip/multi-zone device (segment count > 1), it shows segment 1 GREEN and
        segment N RED, with the old white comet still running green -> red between them over a
        faint floor. The ends answer both questions at a glance: which physical end is segment 1
        (Flip to match) and whether the count is right (bump until red sits on the last LED; one
        too many and the strip stops answering, so step back). The comet shows the direction of
        travel and that every segment in between is alive. 2026-10-07: ends added on request,
        then the comet put back ("Need to make the green and red AND the comet")."""
        self._stop_mapping_loop()
        ips = list(self._mapping_ips)
        if disc_idx >= len(ips):
            return

        # Resolve this device's segment count + direction for the chase from the live per-bulb
        # override stores (set by flip/segments before they restart the chase) — NOT re-read from
        # disk, which would race the async settings write and re-clobber a just-made flip. First
        # visit seeds the count from the SKU and the direction to the +1 default.
        sku = _last_scan_devices.get(ips[disc_idx], "")
        self._mapping_seg = self._mapping_segs.get(disc_idx, device_segments(sku))
        self._mapping_dir = self._mapping_dirs.get(disc_idx, 1)
        is_strip = self._mapping_seg > 1
        # Per-segment ("Strip" unchecked): place each segment individually. Instead of a chase, light
        # ONLY the segment currently being placed (self._mapping_current_seg) so the operator can see
        # which physical segment/bulb to map to a cell. Still razer-driven, so is_strip stays True.
        per_seg = is_strip and sku in self._per_segment_skus

        n = len(ips)
        self.virtual.resize(n)
        for i in range(n):
            if i == disc_idx:
                self.virtual.set_light(i, *self._identify_white(200))
            else:
                self.virtual.set_light(i, 0, 0, 0, on=False)

        DIM = json.dumps({"msg": {"cmd": "colorwc", "data": {
            "color": {"r": 1, "g": 1, "b": 1}, "colorTemInKelvin": 0,
        }}}).encode()
        # Built once per chase rather than per frame — it is a raw packet blasted at every other
        # device on a timer. Dragging the warmth knob mid-chase therefore takes effect on the next
        # light (or on Retry), not instantly; that is a fair trade for not rebuilding a JSON
        # payload in the send loop.
        _bw = self._identify_white(200)
        BRIGHT = json.dumps({"msg": {"cmd": "colorwc", "data": {
            "color": {"r": _bw[0], "g": _bw[1], "b": _bw[2]}, "colorTemInKelvin": 0,
        }}}).encode()
        active_ip = ips[disc_idx]

        # Every OTHER device is about to be hammered with raw colorwc (DIM/BRIGHT) below. Two
        # things must be true for that to be safe on a strip:
        #  1. It must not still be armed in razer streaming mode from the last scene — colorwc
        #     while razer is active is undefined (see StripDriver docstring) — observed to silently
        #     knock the physical strip out of streaming while the server's _razer_t bookkeeping
        #     still believes it's armed, so the flush loop keeps sending razer frames the hardware
        #     now ignores (dark strip during mapping AND after, until a manual restart).
        #  2. Its _strip_buf entry must be gone too — set_scene("off") (called right before this
        #     loop starts, see /mapping/grid) writes a near-black buffer for EVERY strip, not just
        #     the active one, and the flush loop keeps re-streaming that buffer as a razer frame
        #     every KEEPALIVE_S forever (nothing else ever clears it) — fighting this loop's raw
        #     colorwc DIM sends to the same ip the whole time this identify session runs, not just
        #     once. Previously only active_ip got popped/suppressed, leaving every OTHER strip in
        #     this exact fight — confirmed live via tcpdump (near-black razer frames landing on a
        #     strip that was never even the active device yet, dark instead of dim).
        # Both done once here (not per-tick) so this identify loop can't re-trigger the razer_exit
        # blink repeatedly; _strip_mapping_suppress is cleared wholesale by _stop_mapping_loop, so
        # marking every strip now is safe for the rest of this mapping session.
        armed_strips = set(self._armed_strip_ips())   # resolved before taking _strip_lock
        with self._strip_lock:
            for i, ip in enumerate(ips):
                if device_segments(_last_scan_devices.get(ip, "")) <= 1:
                    continue
                self._strip_buf.pop(ip, None)
                self._strip_mapping_suppress.add(ip)
                # A strip left in razer mode ignores the identify loop's raw colorwc sends, so
                # every OTHER strip has to be taken out of streaming first. Which strips those
                # are has to come from _armed_strip_ips, not this process's own _razer_t — see
                # that method for why the local copy is empty whenever workers are driving.
                if i != disc_idx and ip in armed_strips:
                    self._strips_razer_exit(ip)

        def _loop():
            pos = 0
            last_hit = []   # per-segment monotonic time the head last lit it (None = never)
            while not self._mapping_stop.is_set():
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    for i, ip in enumerate(ips):
                        # The strip drives itself below (chase); every OTHER device stays dim.
                        if i == disc_idx and is_strip:
                            continue
                        if is_dmx(ip):
                            # Wired: the one being placed is white, the rest fully dark (a DMX
                            # fixture has no radio to keep awake, so no need for the dim floor).
                            # A Scorpion has no LEDs: its laser shows instead (_tick_scorp reads
                            # _mapping_scorp while Remap runs).
                            if dmx_output().is_scorp(dmx_start(ip)):
                                if i == disc_idx:
                                    self._mapping_scorp = dmx_start(ip)
                                elif self._mapping_scorp == dmx_start(ip):
                                    self._mapping_scorp = None
                                continue
                            dmx_output().set_rgb(dmx_start(ip), *(_bw if i == disc_idx else (0, 0, 0)))
                            continue
                        _sendto_safe(s, BRIGHT if i == disc_idx else DIM, ip, GoveeDriver.PORT, "mapping")
                finally:
                    s.close()
                if per_seg:
                    # Static: only the segment being placed glows; the rest sit at the (2,2,2) floor.
                    seg = max(1, self._mapping_seg)
                    k = min(max(1, self._mapping_current_seg), seg) - 1
                    cols = [(2, 2, 2)] * seg
                    cols[k] = self._identify_white(255)
                    self.strips.frame(active_ip, cols, force=True)
                elif is_strip:
                    # Green start, red end, and the white comet running start -> end between
                    # them (see the docstring). Flip (_mapping_dir<0) swaps which physical end is
                    # green and reverses the comet with it. The middle is faint rather than black
                    # so a strip that is still listening is visibly on end to end, and a count
                    # that is too high reads as the whole strip going dark, not just the red dot.
                    # The on-screen arrow follows the saved flip (_strip_run_dir), not this preview.
                    cols = self._strip_ends(self._mapping_seg, self._mapping_dir, pos, last_hit)
                    self.strips.frame(active_ip, cols, force=True)
                    pos += 1
                self._mapping_stop.wait(0.167 if is_strip else 0.6)

        self._mapping_thread = threading.Thread(target=_loop, daemon=True)
        self._mapping_thread.start()

    STRIP_TRAIL_S = 0.45    # each segment stays fully on this long after the comet head passes (LEDs need ~0.5s to ramp)

    def _strip_ends(self, seg, direction, pos, last_hit):
        """One frame of a strip showing which way it runs: green start, red end, and at step `pos` the white
        comet between them. `last_hit` is the caller's list, kept from frame to frame."""
        seg = max(2, seg)
        if len(last_hit) != seg:
            last_hit[:] = [None] * seg
        order = list(range(seg)) if direction > 0 else list(range(seg - 1, -1, -1))
        now = time.monotonic()
        last_hit[order[pos % seg]] = now
        white = self._identify_white(255)
        cols = [(white if (t is not None and now - t < self.STRIP_TRAIL_S) else MAP_SEG_MID) for t in last_hit]
        cols[order[0]], cols[order[-1]] = MAP_SEG_START, MAP_SEG_END   # ends always win
        return cols

    def _with_dmx(self, discovered):
        """The discovered Govee lights plus every configured DMX fixture (settings "dmx" count).
        A wired fixture cannot be discovered — it never answers — so Map adds them by address."""
        have = set(discovered)
        return list(discovered) + [a for a in dmx_output().addresses() if a not in have]

    def _mapping_seed_queue(self):
        """Start the line of lights to place: every discovered light the operator hasn't already
        ruled out. Wired DMX fixtures come first (2026-10-07, "make DMX lights be first in the
        mapping, before even the local wireless ones"), then lights on the rig's own network, then
        bridged lights, each group in discovery order — the operator asked to place all the local
        ones before any bridge ones. Called where placement begins (grid confirmed, or Remap's
        Place).

        Only the line is reordered, never _mapping_ips: place_remap keys _mapping_dirs by index
        into it."""
        bridged = _bridged_set(self._mapping_ips)
        pending = [i for i in range(len(self._mapping_ips)) if i not in self._mapping_excluded_disc]
        self._mapping_queue = sorted(pending, key=lambda i: (not is_dmx(self._mapping_ips[i]),
                                                              self._mapping_ips[i] in bridged))
        self._mapping_history = []
        self._mapping_current = self._mapping_queue[0] if self._mapping_queue else len(self._mapping_ips)
        self._mapping_current_seg = 1

    def _mapping_next(self, rotate=False):
        """The head of the line has been dealt with: drop it (placed / left out), or with `rotate`
        send it to the back ("Later"). Then light the new head, or finish when the line is empty.
        Lights excluded meanwhile (the Devices whitelist) fall out of the line here."""
        q = self._mapping_queue
        if q:
            head = q.pop(0)
            if rotate:
                q.append(head)
        q[:] = [d for d in q if d not in self._mapping_excluded_disc]
        self._mapping_current_seg = 1
        if not q:
            # len(ips) keeps the older "current >= total means done" reading true for anything
            # (UI included) that still looks at it that way.
            self._mapping_current = len(self._mapping_ips)
            self._finish_mapping()
            return
        self._mapping_current = q[0]
        self._light_mapping_bulb(q[0])

    def later_current_light(self):
        """"Later": send the light being shown to the back of the line and show the next one. Lets
        the operator flick through lights until the one for a particular spot lights up. Nothing is
        decided about the light; Undo brings it straight back. With one light left there is nothing
        to flick to, so it is just re-shown."""
        if not self._mapping_active or self._mapping_awaiting_depopulate or not self._mapping_queue:
            return
        if self._mapping_seg_cells.get(self._mapping_current):
            return      # half-placed per-segment device: finish or undo it first
        if len(self._mapping_queue) == 1:
            self._light_mapping_bulb(self._mapping_queue[0])
            return
        self._mapping_history.append(("later", self._mapping_queue[0]))
        self._mapping_next(rotate=True)

    def assign_mapping_position(self, stage_idx):
        if not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        if stage_idx in self._mapping_assigned_positions:
            return
        disc_idx = self._mapping_current
        sku = _last_scan_devices.get(self._mapping_ips[disc_idx], "")
        per_seg = self._mapping_seg > 1 and sku in self._per_segment_skus
        if per_seg:
            # Placing one segment of a per-segment device. Record the cell, mark it occupied, and
            # stay on this device until all N segments are placed/skipped. Entries are appended in
            # physical-segment order, one per segment; a skipped segment (dont_use_current_segment)
            # appends None instead of a stage_idx at the same position — see _finish_per_seg_device.
            cells = self._mapping_seg_cells.setdefault(disc_idx, [])
            cells.append(stage_idx)
            self._mapping_assigned_positions.add(stage_idx)
            if len(cells) < self._mapping_seg:
                self._mapping_current_seg = len(cells) + 1
                self._light_mapping_bulb(disc_idx)   # light the next segment, same device
                return
            self._finish_per_seg_device(disc_idx)
            return
        else:
            self._mapping_assignments.append((disc_idx, stage_idx))
            self._mapping_assigned_positions.add(stage_idx)
            self._mapping_dirs[disc_idx] = self._mapping_dir   # remember this strip's chase direction
            self._mapping_history.append(("place", disc_idx, stage_idx))
            self._mapping_next()

    def _apply_sku_whitelist_to_mapping(self):
        """SKU whitelist changed (Devices panel) while a mapping session already scanned.
        Exclude now-forbidden devices the same way "don't use this light" does
        (_mapping_excluded_disc) instead of leaving them assignable until the next full rescan
        — that's what let a disabled device keep showing up mid-session until the owner cancelled
        and re-held Map. Already-assigned devices are left alone."""
        whitelist = load_settings().get('sku_whitelist', [])
        if not whitelist:
            return
        self._found_ips = [ip for ip in self._found_ips if _last_scan_devices.get(ip, "") in whitelist]
        if not self._mapping_ips:
            return
        assigned_disc = {d for d, _ in self._mapping_assignments}
        newly_excluded = False
        for i, ip in enumerate(self._mapping_ips):
            if i in assigned_disc or i in self._mapping_excluded_disc:
                continue
            if _last_scan_devices.get(ip, "") not in whitelist:
                self._mapping_excluded_disc.add(i)
                newly_excluded = True
        # If the device currently being chased just got excluded, skip past it — no depopulate
        # tap needed, it was never tied to a claimed position yet.
        if (newly_excluded and self._mapping_active and not self._mapping_awaiting_depopulate
                and self._mapping_current < len(self._mapping_ips)
                and self._mapping_current in self._mapping_excluded_disc):
            self._stop_mapping_loop()
            self._mapping_next()

    def _apply_per_segment_toggle_to_mapping(self):
        """RETIRED 2026-09-10 and no longer called from anywhere — the "Strip" checkbox that drove
        it is gone and _per_segment_skus is hardcoded empty (see _resolve_seg_counts for why the
        plumbing was left in place rather than cut out). Kept for the record; the description
        below is of the behaviour as it was.

        The Devices panel's per-SKU "Strip" toggle (sku_per_segment) changed — that panel is
        reachable via a button in the mapping overlay's own footer specifically so it can be
        adjusted mid-session. is_strip/per_seg/segment-count are all resolved LIVE from
        _per_segment_skus/device_segments on every _light_mapping_bulb call — nothing about them
        is cached — so the only things that can be stale after a toggle are: (1) the CURRENTLY
        blinking device's chase, which computed its per_seg-ness when it started and won't notice
        a toggle until restarted, and (2) an ALREADY-CONFIRMED grid, sized before the toggle, that
        may not have enough free cells left for a device that just became per-segment (one cell
        per segment) — without this, a strip discovered and mapped for the very first time (Strip
        checked by default, needing just 1 cell) stayed stuck showing only 1 tappable position for
        the rest of that session even after switching it to per-segment mid-flow, requiring a
        cancel + full remap to actually get 15 individual circles."""
        if not self._mapping_ips or not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        if self._mapping_current >= len(self._mapping_ips):
            return
        disc_idx = self._mapping_current
        sku = _last_scan_devices.get(self._mapping_ips[disc_idx], "")
        if not sku:
            return
        seg = self._mapping_segs.get(disc_idx, device_segments(sku))
        per_seg = seg > 1 and sku in self._per_segment_skus
        needed = (seg if per_seg else 1) - len(self._mapping_seg_cells.get(disc_idx, []))
        if needed > 0 and self._mapping_grid_size > 0:
            free = sum(1 for i in range(self._mapping_grid_size)
                       if i not in self._mapping_assigned_positions
                       and i not in self._mapping_disabled_positions)
            if free < needed:
                self._mapping_grid_size += (needed - free)
        self._light_mapping_bulb(disc_idx)

    def _finish_per_seg_device(self, disc_idx):
        """All N physical segments of a per-segment device have each been either placed (a tap) or
        excluded (a None placeholder — the operator picked a real grid cell to hold that segment's
        hole via the depopulate flow, same as dont_use_current_light does for a whole device;
        see depopulate_position). Backfill the None entries with a neighboring placed cell so the
        per-segment color array stays well-formed for the hardware protocol (an excluded segment
        doesn't light up, so what color it's sent is unseen) — the actual grid hole those segments
        left behind already lives in _mapping_disabled_positions from the depopulate tap, this is
        purely about keeping the color-array length correct. Then hand off to the same "device
        complete" path assign_mapping_position used before this was split out."""
        entries = self._mapping_seg_cells.get(disc_idx, [])
        if all(c is None for c in entries):
            # Every segment on this device was individually excluded (each already got its own
            # grid hole via its own depopulate tap) — the device itself never claims a "home" cell,
            # so mark it excluded from the leftover-fill pass in _finish_mapping instead of trying
            # to place it.
            self._mapping_seg_cells.pop(disc_idx, None)
            self._mapping_excluded_disc.add(disc_idx)
            self._mapping_history.append(("drop", disc_idx))
        else:
            last = next(c for c in entries if c is not None)
            final = []
            for c in entries:
                if c is not None:
                    last = c
                final.append(last)
            self._mapping_seg_cells[disc_idx] = final
            self._mapping_assignments.append((disc_idx, final[0]))
            self._mapping_dirs[disc_idx] = self._mapping_dir
            self._mapping_history.append(("place", disc_idx, final[0]))
        self._mapping_next()

    def skip_current_light(self):
        """"Leave it out" (was "Skip this light"; the retry popup). Mid-strip on a per-segment device this
        excludes just the CURRENT segment (see dont_use_current_segment) — otherwise (whole
        device, or a device with only 1 segment) the device being placed is left off the map
        entirely: never re-offered, and never quietly filled into a leftover slot either (the
        backfill pass in _finish_mapping is gone, see there).

        This was "Don't use this light" until 2026-09-13, and it used to STOP the chase and
        demand a /mapping/depopulate tap naming which grid cell should become the resulting
        hole, on the reasoning that grid sizing had already reserved a cell for this device.
        That question turns out to be unnecessary: the operator places every REMAINING light by
        tapping, so whichever cells they never tap ARE the holes — they choose them by omission,
        and one fewer modal stands between them and the next light. It also actively breaks
        Remap, where every untapped cell is either a slot to fill or a light to protect and
        there is no spare cell to donate."""
        if not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        disc_idx = self._mapping_current
        sku = _last_scan_devices.get(self._mapping_ips[disc_idx], "")
        per_seg = self._mapping_seg > 1 and sku in self._per_segment_skus
        if per_seg:
            self.dont_use_current_segment()
            return
        self._stop_mapping_loop()
        # Defensive: if this device had already had some segments individually placed (real taps)
        # before landing here as a whole-device exclude — e.g. per_seg above evaluates differently
        # than it did on an earlier segment of the SAME device, such as a mid-strip segment-count
        # change — those cells must not stay stranded in
        # _mapping_assigned_positions forever (permanently "used" on the grid for a device that no
        # longer occupies any cell), which would silently eat extra grid slots beyond the one cell
        # the operator explicitly picks as the resulting hole.
        prev_cells = self._mapping_seg_cells.pop(self._mapping_current, None)
        if prev_cells:
            self._mapping_assigned_positions.difference_update(
                c for c in prev_cells if c is not None)
        prev_holes = self._mapping_seg_holes.pop(self._mapping_current, None)
        if prev_holes:
            self._mapping_disabled_positions.difference_update(prev_holes)
        self._mapping_seg_excluded_idx.pop(self._mapping_current, None)
        self._mapping_seg_depopulate = False
        self._mapping_excluded_disc.add(self._mapping_current)
        self._mapping_history.append(("drop", self._mapping_current))
        # Advance immediately — no depopulate tap. See the docstring.
        self._mapping_next()

    def dont_use_current_segment(self):
        """Exclude just the segment currently blinking on a per-segment device (not the whole
        strip). Like dont_use_current_light, the grid reserved one cell per segment
        (_mapping_cells_needed), so the operator still needs to say which cell becomes THIS
        segment's hole — stop the chase and wait for a /mapping/depopulate tap.
        _mapping_seg_depopulate tells depopulate_position() to append the None placeholder and
        stay on this device/advance the segment, instead of treating it as a whole-device
        exclude."""
        if not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        self._stop_mapping_loop()
        self._mapping_seg_depopulate = True
        self._mapping_awaiting_depopulate = True

    def depopulate_position(self, stage_idx):
        """Completes dont_use_current_light() / dont_use_current_segment(): the tapped cell
        becomes the hole left by the excluded device/segment, reusing the exact same
        _mapping_disabled_positions set grid-config uses for pre-declared empty slots — so
        _finish_mapping needs no special-casing for this path. For a segment exclude
        (_mapping_seg_depopulate), stay on the same device and record the None placeholder in
        _mapping_seg_cells (mirrors a normal segment tap) instead of advancing to the next
        device."""
        if not self._mapping_active or not self._mapping_awaiting_depopulate:
            return
        if stage_idx in self._mapping_assigned_positions:
            return
        self._mapping_disabled_positions.add(stage_idx)
        self._mapping_awaiting_depopulate = False
        if self._mapping_seg_depopulate:
            self._mapping_seg_depopulate = False
            disc_idx = self._mapping_current
            cells = self._mapping_seg_cells.setdefault(disc_idx, [])
            cells.append(None)
            # Remember which real stage cell this segment's hole is, in the SAME order as the
            # None entries in `cells`, so undo (mid-strip or of a completed device) can find and
            # release the exact position instead of leaving it disabled forever.
            self._mapping_seg_holes.setdefault(disc_idx, []).append(stage_idx)
            # Remember the 0-based PHYSICAL segment index too (matches the eventual _seg_placements
            # ordering) so _finish_mapping can carry it into self._seg_disabled — the backfilled
            # cell this segment gets below is only there to keep the color array the right length,
            # it must never actually be driven live.
            self._mapping_seg_excluded_idx.setdefault(disc_idx, set()).add(len(cells) - 1)
            if len(cells) < self._mapping_seg:
                self._mapping_current_seg = len(cells) + 1
                self._light_mapping_bulb(disc_idx)
                return
            self._finish_per_seg_device(disc_idx)
            return
        self._mapping_history.append(("drop", self._mapping_current))
        self._mapping_next()

    def retry_mapping_bulb(self):
        if not self._mapping_active or self._mapping_awaiting_depopulate:
            return
        self._light_mapping_bulb(self._mapping_current)

    def flip_mapping_strip(self):
        """Toggle which physical end is segment 1 (the traveling-light origin) WITHOUT moving the
        positional arrow, and restart the chase so the operator can match it to the real strip.
        Records the flip in the per-bulb store FIRST so the chase restart reads it back (not the old
        default) — otherwise the flip is immediately clobbered."""
        if not self._mapping_active:
            return
        new_dir = -self._mapping_dir
        self._mapping_dirs[self._mapping_current] = new_dir
        # Logged because the 2026-09-07 "Flip does nothing" report came with a settings.json whose
        # strip_dir was +1 for every strip, which could mean either "the operator didn't flip" or
        # "the flip isn't being recorded" — and there was no way to tell the two apart after the
        # fact. Pairs with the [Map] line _finish_mapping prints for the committed result.
        print(f"[Map] Flip: device {self._mapping_current} dir {self._mapping_dir} -> {new_dir}")
        self._light_mapping_bulb(self._mapping_current)

    def _mapping_current_sku(self):
        """SKU of the device currently being placed (empty when not mapping / out of range)."""
        if not self._mapping_active or self._mapping_current >= len(self._mapping_ips):
            return ""
        ip = self._mapping_ips[self._mapping_current]
        if is_dmx(ip):
            return "%s at %s" % (_light_nickname(ip), dmx_label(dmx_start(ip)))
        return _last_scan_devices.get(ip, "")

    def _mapping_excluded_ips(self):
        """IPs of devices marked "don't use this light" this session (_mapping_excluded_disc
        holds discovery indices) — used to keep every scan-derived count/warning (found_count,
        cells_needed, lan_off) in sync with what the operator actually decided to use."""
        return {self._mapping_ips[i] for i in self._mapping_excluded_disc
                if i < len(self._mapping_ips)}

    def _mapping_cells_needed(self):
        """Grid CELLS the discovered devices actually need — a per-segment strip ("Strip"
        unchecked) occupies one cell per segment, everything else one. The grid panel must size
        and auto-disable from this, not the device count, or the segments have nowhere to land
        (any segment on a disabled cell makes _finish_mapping drop the whole placement).
        Excludes "don't use this light" devices — they'll never occupy a cell."""
        total = 0
        for i, ip in enumerate(self._mapping_ips):
            if i in self._mapping_excluded_disc:
                continue
            sku = _last_scan_devices.get(ip, "")
            seg = self._mapping_segs.get(i, device_segments(sku))
            total += seg if (seg > 1 and sku in self._per_segment_skus) else 1
        return total

    def set_mapping_segments(self, delta=None, value=None):
        """Adjust the in-progress strip's segment count live (the operator bumps it until the
        traveling dot reaches the strip's real end). Records it in the per-bulb store so the chase
        restart reflects it immediately (no disk race), AND persists it for this SKU so every device
        of that type is recognized from now on. Clamped to [SEG_MIN, SEG_MAX]; 1 = a plain flood."""
        if not self._mapping_active or self._mapping_current >= len(self._mapping_ips):
            return
        if is_dmx(self._mapping_ips[self._mapping_current]):
            return      # a DMX fixture is one colour; there is nothing to count
        if value is not None:
            seg = int(value)
        else:
            seg = self._mapping_seg + int(delta or 0)
        seg = max(SEG_MIN, min(SEG_MAX, seg))
        changed = seg != self._mapping_seg
        self._mapping_segs[self._mapping_current] = seg
        ip = self._mapping_ips[self._mapping_current]
        if changed and ip:
            # The razer activation fixes the strip's cell count, and a frame of a different length
            # can leave it frozen on the old picture — the same reason _resolve_seg_counts re-arms
            # on a count change. Without this, overshooting by one froze the strip and stepping
            # back down could not wake it. Costs one blink per bump. The identify loop drives
            # through self.strips in-process (workers skip it via _strip_mapping_suppress), so
            # that is the one to re-arm; _stop_mapping_loop re-arms the workers afterwards.
            self.strips.rearm(ip)
        sku = _last_scan_devices.get(ip, "")
        if sku:
            merged = dict(load_settings().get("sku_segments", {}))
            merged[sku] = seg
            save_settings_keys(sku_segments=merged)
        self._light_mapping_bulb(self._mapping_current)

    def undo_mapping(self):
        if not self._mapping_active:
            return
        if self._mapping_awaiting_depopulate:
            # "Don't use this light" was tapped (whole-device or a single segment) and never
            # resolved with a depopulate tap — undo the pending exclusion itself and re-light the
            # same device/segment, instead of leaving the flag stuck (which would silently route
            # every future stage tap to depopulate instead of assign) or falling through to pop an
            # unrelated earlier device.
            self._mapping_awaiting_depopulate = False
            if self._mapping_seg_depopulate:
                self._mapping_seg_depopulate = False
            else:
                self._mapping_excluded_disc.discard(self._mapping_current)
            self._light_mapping_bulb(self._mapping_current)
            return
        # Mid-way through a per-segment device: undo just the last segment decision (a placed cell
        # or a dont_use_current_segment None placeholder — both live in the same ordered list), stay
        # on this device.
        partial = self._mapping_seg_cells.get(self._mapping_current)
        if partial:
            last = partial.pop()
            if last is not None:
                self._mapping_assigned_positions.discard(last)
            else:
                holes = self._mapping_seg_holes.get(self._mapping_current)
                if holes:
                    self._mapping_disabled_positions.discard(holes.pop())
                    if not holes:
                        self._mapping_seg_holes.pop(self._mapping_current, None)
                excl = self._mapping_seg_excluded_idx.get(self._mapping_current)
                if excl:
                    excl.discard(len(partial))
                    if not excl:
                        self._mapping_seg_excluded_idx.pop(self._mapping_current, None)
            if not partial:
                self._mapping_seg_cells.pop(self._mapping_current, None)
            self._mapping_current_seg = len(partial) + 1
            self._light_mapping_bulb(self._mapping_current)
            return
        # Every finished decision (place, Later, leave out) is on _mapping_history, newest last.
        # Placement order is not discovery order once Later exists, so "the last decision was about
        # _mapping_current - 1" (what this used to assume) no longer holds.
        if not self._mapping_history:
            # During a remap there is no grid-config step to fall back to — the screen behind this
            # one is the pick grid, and the selection is KEPT (unlike Cancel) so the operator can
            # add or drop a light and place again.
            if self._remap_active:
                self._remap_back_to_pick(keep_selection=True)
                return
            # No decisions left — go back to grid config instead of full cancel
            # Keep _mapping_grid_size and _mapping_disabled_positions so UI restores them
            self._stop_mapping_loop()
            self._mapping_active = False
            self._mapping_grid_configured = False
            self._mapping_current = 0
            self._mapping_queue = []
            self._mapping_assigned_positions = set()
            # Restore real driver; keep _mapping_ips/_mapping_found_count for inGridConfig
            self.light_map = list(self._mapping_old_map)
            if self.light_map:
                self.real = GoveeDriver(self.light_map)
                self.virtual.resize(len(self.light_map))
            self._resolve_seg_counts()
            self.set_scene("off", reason="map-undo")
            return
        self._stop_mapping_loop()
        entry = self._mapping_history.pop()
        kind, disc_idx = entry[0], entry[1]
        q = self._mapping_queue
        if disc_idx in q:
            q.remove(disc_idx)       # a Later'd light sits at the back; bring it to the front
        q.insert(0, disc_idx)
        if kind == "drop":
            # Un-leave-out. (A device auto-excluded by the SKU whitelist rather than by the
            # operator is never on the history, so it stays out.)
            self._mapping_excluded_disc.discard(disc_idx)
        elif kind == "place":
            stage_idx = entry[2]
            if (disc_idx, stage_idx) in self._mapping_assignments:
                self._mapping_assignments.remove((disc_idx, stage_idx))
            # If the undone device was placed per-segment, clear ALL its segment cells and re-place
            # it from segment 1 (undo of a completed per-segment device = redo the whole device).
            prev_cells = self._mapping_seg_cells.pop(disc_idx, None)
            if prev_cells:
                self._mapping_assigned_positions.difference_update(prev_cells)
            else:
                self._mapping_assigned_positions.discard(stage_idx)
            prev_holes = self._mapping_seg_holes.pop(disc_idx, None)
            if prev_holes:
                self._mapping_disabled_positions.difference_update(prev_holes)
            self._mapping_seg_excluded_idx.pop(disc_idx, None)
        self._mapping_current = disc_idx
        self._mapping_current_seg = 1
        self._light_mapping_bulb(disc_idx)

    def done_mapping(self):
        """The Map screen's Done (2026-12-27, it was a Cancel that threw everything away): lights placed so
        far keep their new spots, the ones not reached yet go back to their old ones. Nothing placed: just leave."""
        if self._mapping_active and self._mapping_assignments:
            self._finish_mapping(keep_rest=True)
        else:
            self.cancel_mapping()

    def cancel_mapping(self):
        """Cancel out of the mapping overlay. If nothing ever actually left the pre-mapping state
        (see _mapping_touched_lights — scanning, grid-config, Rows/Devices toggles never drive the
        real lights, only a confirmed grid or Simulate do), there's nothing to restore: skip the
        light_map/real rebuild AND the forced set_scene("off") entirely, so a Rows-only or
        Devices-only visit to the mapping menu never disturbs the running show, even on Cancel."""
        # Cancel during a remap's PLACE phase is not "leave mapping", it is "back up one screen"
        # — to the pick grid, with the show running again. See _remap_back_to_pick.
        if self._remap_active and self._remap_phase == "place":
            self._remap_back_to_pick(keep_selection=False)
            return
        was_remapping = self._remap_active
        self._clear_remap()
        touched = self._mapping_touched_lights or was_remapping
        self._abandon_mapping_scan()
        self._stop_mapping_loop()
        self._mapping_active = False
        self._mapping_scanning = False
        self._mapping_error = None
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_found_count = 0
        self._mapping_found_bridge = 0
        self._mapping_ips = []
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current_seg = 1
        self._mapping_touched_lights = False
        if not touched:
            return
        self.light_map = list(self._mapping_old_map)
        if self.light_map:
            self.real = GoveeDriver(self.light_map)
            self.virtual.resize(len(self.light_map))
        self._resolve_seg_counts()
        self.requires_remap = False
        self._end_virtual_stage()
        self.set_scene("off", reason="map-reset")

    # ------------------------------------------------------------------ Remap
    def _remap_new_ips(self):
        """Discovered devices that are not on the current map — a bulb that was just added, or one
        that came back on a different DHCP address. They are auto-queued for placement whether or
        not anything was pulled, which is the whole "I added a light, where does it go" case.

        The wireless ones come from Devices' last search, wired ones are whatever is on in Devices now."""
        on_map = {ip for ip in self.light_map if ip}
        found = list(self._remap_scan_ips) + self._found_ips
        if self._remap_phase == "pick":
            found += self._mapping_ips
        wired = dmx_output().addresses()
        found = [ip for ip in found if not is_dmx(ip) or ip in wired] + wired
        return [ip for ip in dict.fromkeys(found) if ip not in on_map]
