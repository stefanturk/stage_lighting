class _EngineColorPulseMixin:
    def start_pulse(self):
        self.pulse_enabled = True

    def stop_pulse(self):
        """Switch Beat Light off — but never mid-flash.

        Reported 2026-09-13: "when confidence is lost on the beat, the beat light seems to
        immediately cut out, which can cause a sharp brightness change... lets make sure to only
        stop doing the pulse at the bottom of the pulse, when the brightness is the lowest. Same
        for if the user disables beat light."

        Clearing the flag is enough to stop any NEW cycle being armed (it is half of `firing` in
        _beat_pulse_loop). A cycle already in flight is left alone to run down to the trough on
        its own, and _pulse_cycle_end then calls _pulse_stop_now for us. The cost is latency: on
        Two Bars at 120bpm a press can take up to ~4s to land. That is the deliberate trade —
        "always finish the whole cycle", chosen over a quick ease-out."""
        self.pulse_enabled = False
        if self._pulse_cycle_open:
            return
        self._pulse_stop_now()

    # Beat Light's flash colour on the quieter scenes (2026-10-18: "Beat light should do color
    # change in addition to intensity change for some of the more boring scenes, even changing
    # to white on some"): "white" leans the flash to the warmth knob's white, "opposite" to
    # each pixel's own complement; the number is how far (1 = all the way). Every other scene
    # flashes its own colour brighter, as before. Which scenes and how far are GUESSES.
    # Softened 2026-10-18 ("Ocean's new opposite color beat light just looks white and its too
    # hard ... just more of the same colors but whiter"; "the color should not usually be
    # fully changed, unless its a crazy scene"): a partial lean to white keeps the pixel's own
    # hue, only paler. "opposite" stays available for Crazy scenes; none uses it yet.
    # Halved 2026-10-31 ("make the white beat light on some scenes be 'less white' and more
    # the color it already was. Needs to be more subtle").
    BEAT_TINT = {"all": ("white", 0.25), "normie": ("white", 0.25), "layers": ("white", 0.15),
                 "ocean": ("white", 0.15), "aurora": ("white", 0.15),
                 "mirror": ("white", 0.15)}

    def _beat_tint(self):
        """The flash tint for the playing scene: None or (w, r, g, b), r < 0 = complement."""
        mode = self.BEAT_TINT.get(self.current)
        if mode is None:
            return None
        if mode[0] == "white":
            return (mode[1],) + tuple(float(c) for c in self._warm_white())
        return (mode[1], -1.0, 0.0, 0.0)

    def _set_pulse_tint(self, tint):
        if self.real is not None:
            self.real.pulse_tint = tint
        self.virtual.pulse_tint = tint
        self.strips.pulse_tint = tint
        bus = self._strip_bus
        if bus is not None:
            bus.set_pulse_tint(tint)

    def _pulse_cycle_begin(self):
        """A flash cycle is starting (or continuing into its next half)."""
        self._pulse_cycle_open = True
        tint = self._beat_tint()
        if tint != self.strips.pulse_tint:
            self._set_pulse_tint(tint)
        # Refreshed on every begin, not just the first: with flashes running back to back the
        # watchdog below must measure "time since the last sign of life", not "time since the
        # first flash of the night".
        self._pulse_cycle_t0 = time.monotonic()

    def _pulse_cycle_end(self):
        """The envelope has reached the trough. Anything that was waiting for it lands now."""
        self._pulse_cycle_open = False
        if not self.pulse_enabled:
            self._pulse_stop_now()

    def _pulse_stop_now(self):
        # Strips: drop anything still in flight on the lag queue and restore with NO lag —
        # going off should be instant everywhere, and a pending step must not re-flash after.
        self._clear_strip_pulse_queue()
        self._strip_pulse_now(blend=1.0, cap=5.0)
        self._set_pulse_blend(1.0, strips=False)   # defensive: don't leave any driver stuck mid-flash
        self._set_pulse_cap(5.0, strips=False)     # defensive: don't leave any driver stuck uncapped
        # ...and push the true colors back out now, so toggling Beat Light off mid-flash can't
        # leave a slow-writing scene's bulbs sitting boosted until their next natural write.
        if self.real is not None:
            self.real.pulse_reassert(final=True)
        self.strips.pulse_reassert(final=True)

    def _set_pulse_blend(self, blend, bulbs=True, strips=True, force=False):
        """Set the live flash blend on the drivers.

        Bulbs (and the UI's virtual driver) take it immediately; STRIPS take it
        _pulse_strip_lag seconds later. Strips run their scene colors through an output
        delay line (_strip_flush_loop, see _resolve_device_delays) so they stop out-running
        the bulbs — but the blend is applied at send time inside StripDriver.frame()/fill(),
        so before this lag existed the flash landed a full delay-line AHEAD of the scene
        change it was flashing (very visible against Checkers' beat-quantized swap).

        force=True makes the strip's delayed application an explicit forced reassert — used
        for hard mode's two edges, whose ~40ms window is too short to rely on the 40 Hz flush
        loop sampling it. Soft mode leaves it False: the flush loop's post-blend dirty check
        carries the ramp with no extra packets (see pulse_reassert's burst-overload notes).

        Known gap: a BULB with a calibrated delay above 0 would have the same misalignment,
        and unlike strips has no continuous carrier to heal a forced restore sent early. Every
        non-strip device's delay is 0 today, so this isn't built."""
        if bulbs:
            if self.real is not None:
                self.real.pulse_blend = blend
            self.virtual.pulse_blend = blend
        if strips:
            self._apply_strip_pulse(blend=blend, force=force)

    def _set_pulse_cap(self, cap, bulbs=True, strips=True):
        """Peak-multiplier cap — same immediate-bulbs / lagged-strips split as _set_pulse_blend."""
        if bulbs:
            if self.real is not None:
                self.real.pulse_cap = cap
            self.virtual.pulse_cap = cap
        if strips:
            self._apply_strip_pulse(cap=cap)

    def _apply_strip_pulse(self, blend=_PULSE_KEEP, cap=_PULSE_KEEP, force=False):
        """Queue a strip blend/cap change for _pulse_strip_lag seconds from now (applied inline
        when the lag is 0 — a rig with no strips mapped behaves exactly as it did before)."""
        if self._pulse_strip_lag <= 0:
            self._strip_pulse_now(blend, cap, force)
            return
        with self._pulse_q_lock:
            self._pulse_q.append((time.monotonic() + self._pulse_strip_lag, blend, cap, force))
        self._pulse_q_wake.set()           # outside the lock: the loop takes it on the way in

    def _strip_pulse_now(self, blend=_PULSE_KEEP, cap=_PULSE_KEEP, force=False):
        # cap before blend: the peak edge raises the cap first, so a frame sent between the two
        # is never blended against a stale cap.
        if cap is not _PULSE_KEEP:
            self.strips.pulse_cap = cap
        if blend is not _PULSE_KEEP:
            self.strips.pulse_blend = blend
        if force:
            self.strips.pulse_reassert(final=True)
        # Same two scalars to the workers. force=True is a hard-mode edge whose ~40ms window is
        # too short to wait out a 25ms tick, so it also wakes each worker immediately (bump=True
        # marks the frame forced so the driver's dirty check can't swallow the peak).
        bus = self._strip_bus
        if bus is not None:
            bus.set_pulse(self.strips.pulse_blend, self.strips.pulse_cap, bump=force)
            if force:
                # A bare newline on the control pipe is the wake — it interrupts the worker's
                # select() the same way the Event it replaced interrupted a wait().
                self._worker_send_all(None)

    def _clear_strip_pulse_queue(self):
        """Drop every pending strip blend change — Beat Light going off must not be followed by
        one last lagged flash."""
        with self._pulse_q_lock:
            self._pulse_q.clear()

    def _pulse_delay_loop(self):
        """Companion to _apply_strip_pulse: applies each queued strip blend/cap once it's old
        enough to satisfy the strips' output delay. Idle (and empty) whenever no strip is mapped."""
        while not self._pulse_q_stop.is_set():
            _loop_cpu("pulsedelay")
            try:
                now = time.monotonic()
                due = []
                with self._pulse_q_lock:
                    while self._pulse_q and self._pulse_q[0][0] <= now:
                        due.append(self._pulse_q.popleft())
                for _, blend, cap, force in due:
                    self._strip_pulse_now(blend, cap, force)
                # Sleep to the next due entry (hard mode's ~40ms strip window can't afford a
                # fixed coarse tick at both edges), but idle cheaply when nothing is queued.
                nap = 0.025
                queued = True
                with self._pulse_q_lock:
                    if self._pulse_q:
                        nap = min(nap, max(0.001, self._pulse_q[0][0] - time.monotonic()))
                    else:
                        queued = False
            except Exception:
                nap, queued = 0.025, True
            if queued:
                self._pulse_q_stop.wait(nap)
            else:
                # Nothing pending, and nothing arrives here except via _apply_strip_pulse, which
                # signals. The comment above always claimed this idled cheaply; it did not — the
                # nap stayed 0.025 when the deque was empty, so the loop woke 40x/second around
                # an empty container whenever Beat Light wasn't firing. Measured 5.2% of a core.
                self._pulse_q_wake.wait(PULSE_QUEUE_IDLE_POLL_S)
                self._pulse_q_wake.clear()
                # NB if _pulse_q_stop ever gains a caller (nothing sets it today; this is a
                # daemon thread for the server's lifetime), it must set _pulse_q_wake too, or
                # shutdown blocks here for up to PULSE_QUEUE_IDLE_POLL_S.

    def _enter_pulse_fallback(self):
        """Genuine silence (nothing above the level gate, on a mic that has heard something at some
        point): park the stage on the ambient 'pulse' scene instead of continuing to show a
        stale/frozen tempo. Independent of Beat Light. No-op if already in fallback.

        Three scenes are special:

          all — never parked over. The operator pinned the stage there.

          pulse / off — the operator may already be sitting there, in which case there is no scene
            to park over and nothing to restore. It still ARMS the fallback (on Auto Dim alone, since
            2026-10-16 -- Auto Scene used to arm Pulse too), so
            that the room coming back lifts them out of it into a real scene. Without this,
            choosing Pulse in a quiet room, or sitting on Off, was a one-way door: the enter bailed
            on "already there", so the exit never had an armed state to act on and the stage sat
            put through the whole set. Pulse is deliberately only reachable through SILENCE —
            picking it while music is playing never arms, so it stays exactly where it was put."""
        if self._pulse_fallback_active:
            return
        # Auto Dim off means NOTHING automatic (2026-10-24: "if off, it shouldnt do ANYTHING
        # auto") — including the tempo reset below, which used to fire from the manual-hold edge
        # with the switch off. Checked first so no future caller can leak past it.
        if not self.silence_fallback_enabled:
            return
        # The room genuinely went quiet by Auto Dim's own (already-tuned) judgment — reset the
        # tempo detector's confidence/lock/octave-anchor now rather than let it keep trusting
        # whatever it last had, however stale, until its own much slower timers catch up. See
        # AudioTempoDetector.reset_on_silence. Unconditional on scene, unlike the rest of this
        # method below — the audio-side reset should happen whether or not the stage visually
        # parks (a manual-hold scene or the operator's own Pulse/Off still means the room went
        # quiet).
        self.audio_tempo.reset_on_silence("dim-enter")
        if self.current == "all":
            # Never parked over, but still ARM — same reasoning as pulse/off below. Without this,
            # _pulse_fallback_active never becomes True while pinned on "all", so the guard above
            # (line 8269) never engages: every single audio-tempo tick re-enters this method and
            # re-fires the reset_on_silence() call above, for as long as the room stays quiet —
            # confirmed live 2026-08-31, ~9 minutes of continuous re-resets (one per tick, not
            # once), which starves real scene-paint calls of CPU/GIL time badly enough that
            # nothing was reaching the bulbs. No restore target (nothing was parked over), so the
            # exit path's `else` branch just clears the flag silently — matching "all" pinned
            # scenes never being auto-restored to anything.
            self._pulse_fallback_scene = None
            self._pulse_fallback_active = True
            self._pulse_fallback_entered_at = time.time()
            return
        if self.current in self.WAKE_SCENES:
            # Auto Dim alone is now enough to arm. Widened 2026-09-13 on explicit user call:
            # "if auto dim is green (armed) and music is detected, it undims" — with Auto Scene
            # off it was never green in the first place, so it could never undim, and a
            # hand-picked Pulse stayed dark for the rest of the set however loud the room got.
            #
            # Strictly a WIDENING of the 2026-08-24 gates, not a swap: Pulse armed on auto_on and
            # still does (Auto Scene on + Auto Dim off keeps working exactly as before), it just
            # also arms on Auto Dim alone. Off required auto_on AND Auto Dim and now needs only
            # Auto Dim — the auto_on half was the accidental part, since parking on Off is Auto
            # Dim's own machinery, nothing to do with Auto Scene's rotation.
            #
            # The exit side already made exactly this move on 2026-08-27 (see
            # _exit_pulse_fallback: "Auto Dim's own wake-up is NOT gated on auto_on any more").
            # Leaving the ENTRY coupled just moved the same dead end one step earlier: pick Pulse
            # by hand with Auto Scene off and nothing ever armed, so the stage stayed dim for the
            # rest of the set however loud the room got. Reported live 2026-09-13.
            #
            # auto_on still governs what Auto Scene's own machinery DOES on the way out (the
            # colour pick, and which pool the wake-up scene comes from) — see _exit_pulse_fallback.
            # It no longer governs whether a wake-up can happen at all.
            # Off arms on exactly the same terms as Pulse since 2026-10-16 (user: "treat Off in
            # the same way we treat Dim ... with regards to auto-un-dim"). And both arm on Auto
            # Dim ONLY since later that day: with Auto Scene on and Auto Dim off, a parked Dim
            # still woke on music ("The Auto Dim switch needs to control both dim and undim
            # functions"). auto_on no longer arms anything (the switch check is at the top).
            # No restore target: there was no scene here before, so the exit takes its
            # resumed path from the full rotation instead of excluding one.
            self._pulse_fallback_scene = None
            self._pulse_fallback_active = True
            self._pulse_fallback_entered_at = time.time()
            _diag_record("SCENE", f"{self.current} armed for dim-exit (operator's own {self.current})")
            return
        self._pulse_fallback_scene = self.current
        self._pulse_fallback_active = True
        self._pulse_fallback_entered_at = time.time()
        # instant=True: this switch must never sit in the shared beat-quantized
        # pending_scene/_switch_timer slot (see request_scene) where an unrelated caller —
        # most plausibly Auto Scene's own rotation firing its window boundary a beat later —
        # can silently cancel and overwrite it before it lands. That used to leave
        # _pulse_fallback_active stuck True forever with the stage never actually reaching
        # Pulse (armed/green shown, scene never changes). Landing atomically the instant the
        # room goes quiet matters more here than a beat-synced crossfade into the fallback.
        self.request_scene("pulse", reason="dim-enter", instant=True, visual_instant=False)

    def _disarm_dim(self):
        """Forget Auto Dim's armed state WITHOUT touching the stage. Switching Auto Dim off used
        to run a non-musical exit that restored the pre-dim scene — an undim the operator never
        asked for, the exact opposite of switching the feature off (2026-10-24: "as soon as i
        hit the switch off, it triggers an Auto undim"). Off now leaves the stage where it is."""
        self._pulse_fallback_scene = None
        self._pulse_fallback_entered_at = None
        self._pulse_fallback_active = False
        self._dim_wait_quiet = False

    def _exit_pulse_fallback(self, resumed=True):
        """Leave the Auto Dim fallback because the music came back: switch to a DIFFERENT scene
        than the one showing before the silence, so a relock feels like something happened (or,
        with Auto Scene off, restore exactly that scene). There used to be a non-musical
        resumed=False exit for the switch going off; it restored a scene on its own, so the
        switch now just disarms instead (see _disarm_dim). `resumed` is kept for callers.

        Only if the user hasn't since picked something else — self.current would no
        longer match what it was armed on in that case, so leave their choice alone. `restore` is
        None when the fallback was armed directly on Pulse or Off themselves (see
        _enter_pulse_fallback) rather than by parking over some other scene — in that case the
        "user picked something else" check is current != the scene it was armed on (Pulse or Off),
        not just != 'pulse': an operator who was parked-over from some other scene (restore is
        set) and then manually presses Off mid-silence must NOT be lifted back out by this
        method — Off is a manual hold — even though self.current now happens to read 'off'.

        The resumed path does not need a restore target — it picks from the whole rotation. The
        resumed=False branches below have no caller left in the server; they keep their old
        meaning (restore, or stay armed when there is nothing to restore) for the test stubs."""
        if not self._pulse_fallback_active:
            return
        restore = self._pulse_fallback_scene
        entered_at = self._pulse_fallback_entered_at
        if self.current == "pulse":
            pass
        elif self.current in self.WAKE_SCENES and restore is None:     # Off, Hollywood
            pass
        else:
            # The user has since manually picked something else — the armed state is stale
            # and irrelevant now, so clear it (nothing left to exit into).
            self._pulse_fallback_scene = None
            self._pulse_fallback_entered_at = None
            self._pulse_fallback_active = False
            return
        if not restore and not resumed:
            # The operator's own Pulse/Off (see _enter_pulse_fallback), and this was a non-
            # musical exit (Auto Dim itself switched off) with nothing to restore into.
            # Crucially, do NOT clear _pulse_fallback_active here: this is "not ready to act
            # yet," not "done acting" — clearing it here used to permanently strand the rig on
            # Off/Pulse the first time the room got loud, since nothing would ever call this
            # again with the flag already wiped. Stay armed so a later tick (a real
            # resumed=True) can still act.
            #
            # Auto Dim's own wake-up is NOT gated on auto_on (Auto Scene) any more — that
            # coupling meant turning Auto Scene off silently disabled Auto Dim's ability to
            # ever leave a Pulse/Off it parked itself on, however loud the room got. Auto Dim
            # is a distinct feature from Auto Scene and must be able to wake itself up on its
            # own; below, `self.auto_on` still gates ONLY what Auto Scene's own machinery does
            # in response (the color pick, and which pool a scene is chosen from) — Auto Scene
            # controls its own wake-up behavior, it does not gate whether one happens at all.
            return
        # Committing to the exit now.
        # The previous exit is kept so the heads can tell a "fresh" un-dim from a quick re-wake
        # (HeadMotion.DIM_X_GAP_S).
        self._dim_exit_prev_mono = getattr(self, "_dim_exit_mono", -1e9)
        self._dim_exit_mono = time.monotonic()    # the heads' wake-up X (HeadMotion.DIM_WAKE_S)
        self._pulse_fallback_scene = None
        self._pulse_fallback_entered_at = None
        self._pulse_fallback_active = False
        if resumed:
            # Arms AUDIO_DIM_REENTER_COOLDOWN_S — a quiet spell reappearing right after a resume
            # (a live drummer's next natural gap) must not immediately park the stage again.
            self._dim_resumed_t = time.time()
            if not self.auto_on and restore:
                # Auto Scene is OFF and there's a real scene to go back to: the operator wants
                # manual control, so a resumed exit restores exactly what was showing before
                # Auto Dim parked it — same target as the non-musical (resumed=False) exit below
                # — instead of picking a random relock scene. User report 2026-08-27: "if auto
                # scene is off, auto dim should go back to the scene and color it was before it
                # came to pulse on an autodim. Currently it seems to randomize scene." The random-
                # pick path below still applies when auto_on is True (deliberate relock variety,
                # see this method's docstring) or when restore is None (armed directly on the
                # operator's own Pulse/Off — there's nothing to restore, so it still has to pick
                # something to wake into).
                # visual_instant=False, RESTORED 2026-09-13. It was True from 2026-09-02 to
                # stop bulbs trailing the strips (see below), and the cost was that coming out
                # of Dim snapped instead of rolling out — reported as "there doesn't seem to be
                # a rollout when auto dim undims... it definitely correctly fades BACK to dim".
                # The operator's own argument settled it: "I don't get why it's any different
                # than if I just manually clicked a color and scene." It isn't. Traced both:
                #   manual click -> request_scene(name, reason="user") -> set_scene(instant=False)
                #   undim        -> request_scene(..., instant=True, visual_instant=False)
                #                                              -> set_scene(instant=False)
                # `instant` bypasses only the beat-quantized switch queue; `visual_instant`
                # alone decides the roll-out. With it False these are the SAME call, so an
                # undim now looks exactly like pressing the scene by hand.
                #
                # The 2026-09-02 symptom it reinstates: un-revealed slots keep showing the
                # outgoing scene, and bulbs are usually revealed LAST, so leaving Dim they hold
                # the dark Pulse look for a few seconds while strips already show the new one.
                # That is what a roll-out IS; it simply reads more starkly out of a dark scene.
                # If it turns out wrong again the fix is to reverse the reveal ORDER for this
                # case (bulbs first) and keep the wave — not to disable the roll-out again.
                #
                # Original 2026-09-02 note, kept for the record:
                # visual_instant=True (2026-09-02 fix): False here let the normal gate-eligible
                # reveal cascade run (disco/fireworks/ocean/mirror/subdivide/heartbeat), and bulbs
                # are frequently the LAST slots that cascade reveals — so they sat on
                # _outgoing_live_color (the frozen Dim-scene color) for several seconds while
                # strips already showed the new scene's color ("bulbs come on the wrong color"
                # user report). True skips the gate/handoff entirely so every slot renders the
                # incoming scene from frame one, matching strips immediately.
                self.request_scene(restore, reason="dim-exit-resumed-restore", instant=True, visual_instant=False)
                return
            # Every resume — a brief dip or a long pause — is a potential change point in the
            # song (a breakdown lifting, a drop landing): pick a NEW scene, and reset to the
            # middle (STANDARD) energy tier rather than staying wherever the window average left
            # off — explicit user call 2026-08-25: any length of silence defaults back to
            # normal, not just the momentum from before the gap — and restart the 16-bar
            # confidence window fresh from here.
            if self.auto_on:
                self._auto_pick_color()
            group = "STANDARD"
            pool = self._favorite_pool(group)
            candidates = [s for s in pool if s != restore] or pool
            bi = self._beat_index(max(0.05, self.tap.beat_seconds))
            self._auto_window_next_beat = bi + self._auto_window_beats()
            self._auto_window_conf_sum = 0.0
            self._auto_window_conf_n = 0
            self._auto_first_decision = True
            self._auto_current_group = group
            # instant=True, same reasoning as _enter_pulse_fallback's dim-enter call: this must
            # not sit in the shared beat-quantized pending_scene/_switch_timer slot. Un-dimming
            # used to wait for the next measure boundary under whatever tap.beat_seconds
            # happened to be AT THAT MOMENT — before a fresh lock, that's a stale/slow default
            # period, so the actual scene change could lag the loud_since debounce by several
            # seconds and only land once a real lock supplied a sane period. That made it look
            # like tempo lock was gating the un-dim, when the only things that should are the
            # level (loud_since/AUDIO_DIM_EXIT_S) and the Auto Dim switch itself (explicit user
            # direction 2026-08-24: "no lock or auto scene is necessary").
            # visual_instant=False since 2026-09-13 — see the long note on the restore branch;
            # same trade-off, same resolution, for the random-relock path.
            self.request_scene(random.choice(candidates), reason="dim-exit-resumed", instant=True, visual_instant=False)
        else:
            self.request_scene(restore, reason="dim-exit-restore", instant=True, visual_instant=False)

    def _pulse_depth(self):
        """How far toward the flash peak this beat is allowed to travel, 0-1 — the confidence
        itself, with no scaling constant in between.

        The blend axis every style already ramps along runs 0.0 (full peak, every lit pixel snapped
        toward full brightness by _pulse_peak) to 1.0 (the scene's true colour, no flash). Depth `d`
        rescales that axis: a ramp value `b` becomes `1.0 - d * (1.0 - b)`. That is a LINEAR remap
        of the axis, not a change to any curve, so medium's squared ease-out, soft's 0.55 exponent
        and reverse's ease-in all keep their exact shape — the envelope is simply compressed toward
        the true colour. `b == 1.0` maps to 1.0 under any depth, so every flash still lands back on
        the scene's true colour and nothing can be left stranded part-lit.

        Why confidence directly, rather than a floor plus a ramp: AUDIO_CONF_FLASH_MIN (0.6) is
        already the floor on flashing at all, so in practice this only ever ranges 0.6 -> 1.0, and a
        separate depth-minimum constant would be a second knob describing the same edge. Confidence
        0.6 flashes at 60% (peak blend 0.40); 0.99 flashes at 99% (peak blend 0.01).

        The point is that a shaky lock should look TENTATIVE rather than wrong: if the grid is
        slightly off, a shallow flash on the wrong beat is a far smaller mistake than a full-depth
        one. Timing is untouched — same beats, same length, same curve, less amplitude.

        Manual tap is always 1.0: a hand-tapped tempo is authoritative by definition, the same
        principle _pulse_stride applies to the stride."""
        if self.tempo_source != "audio":
            return 1.0
        return max(0.0, min(1.0, self.audio_tempo.confidence))

    def _fire_pulse_flash(self, bi=None):
        # Covers "hard"/"medium"/"soft" — "reverse" is handled entirely separately
        # (_fire_pulse_reverse_build/_fire_pulse_reverse_release, called directly from
        # _beat_pulse_loop) since its build-up has to run during the WHOLE gap before the beat
        # rather than being kicked off here at the beat itself.
        #
        # A ramp generation token: if this beat's ramp/flash is still mid-flight when the NEXT
        # beat fires, the newer one claims the token and the older one abandons its remaining
        # steps instead of the two racing to set pulse_blend out of order.
        #
        # "soft" and "med" are the exception: their pre-rise (_fire_pulse_pre_rise, scheduled
        # early from _beat_pulse_loop — see there) already claimed a token for THIS beat before
        # we got here, and bumping again here would immediately supersede the rise ramp we just
        # started. `bi` (passed only for those two styles) lets us detect that and reuse its
        # token instead.
        if (self.pulse_style in ("soft", "medium") and bi is not None
                and self._pulse_soft_rise_bi == bi):
            my_gen = self._pulse_soft_rise_gen
        else:
            self._pulse_gen += 1
            my_gen = self._pulse_gen
        # Idempotent: soft/med's pre-rise already opened this one. hard has no pre-rise, so this
        # is where its cycle starts.
        self._pulse_cycle_begin()

        if self.pulse_style == "hard":
            self._fire_pulse_hard(my_gen)
        elif self.pulse_style == "soft":
            self._fire_pulse_soft(my_gen)
        else:
            self._fire_pulse_med(my_gen)

    def _fire_pulse_hard(self, my_gen):
        # Hard mode: the uncapped scale-to-255 peak, held, then a quick slide back to true colour
        # over PULSE_HARD_FADE_FRACTION of a beat (a quarter of Med's fall).
        # Strips and bulbs release independently: the strip keeps its crisp PULSE_HARD_HOLD_S
        # hold, the bulb holds longer so it has time to physically reach full brightness. Each
        # then slides off over the same fade_s, starting from the end of its own hold.
        beat_s = max(0.05, self.tap.beat_seconds)
        bulb_hold = min(self.PULSE_HARD_HOLD_BULB_S, self.PULSE_HARD_HOLD_BULB_MAX_FRAC * beat_s)
        bulb_hold = max(self.PULSE_HARD_HOLD_S, bulb_hold)
        fade_s = max(self.PULSE_DECAY_MIN_S, beat_s * self.PULSE_HARD_FADE_FRACTION)
        # Same step rule as _fire_pulse_decay: spaced to clear the bulbs' rate cap.
        n = max(4, min(self.PULSE_STEPS_MAX, int(fade_s / self.PULSE_STEP_MIN_S) + 1))
        d = self._pulse_depth()
        # One timeline of (t, is_strip, blend, last) for both kinds, in time order. Step 0 of
        # each fade is the peak itself (already on), so the slide starts at step 1.
        steps = []
        for hold, is_strip in ((self.PULSE_HARD_HOLD_S, True), (bulb_hold, False)):
            for i in range(1, n):
                x = i / (n - 1)
                steps.append((hold + fade_s * x, is_strip,
                              1.0 - d * (1.0 - x) ** self.PULSE_HARD_FADE_EXPONENT, i == n - 1))
        steps.sort(key=lambda st: (st[0], not st[1]))

        def _flash():
            try:
                # The peak edge is `final` (forced), strips included (see _set_pulse_blend's
                # force=): a strobe edge that waits out a rate cap or a flush tick wouldn't read
                # as an instant hit.
                self._set_pulse_cap(None)
                # Confidence-scaled peak (see _pulse_depth). The cap stays None — a shallow flash
                # still travels toward the same UNCAPPED peak, it just doesn't go all the way.
                self._set_pulse_blend(1.0 - d, force=True)
                if self.real is not None:
                    self.real.pulse_reassert(final=True)
                t0 = time.time()
                for t, is_strip, blend, last in steps:
                    wait = t0 + t - time.time()
                    if wait > 0:
                        time.sleep(wait)
                    if my_gen != self._pulse_gen:
                        return   # superseded by the next beat — let it own pulse_blend/pulse_cap
                    # Only each fade's last step is forced (the true-colour restore); the steps
                    # between ride the flush loop / an unforced reassert, as Med's do.
                    if is_strip:
                        self._set_pulse_blend(blend, bulbs=False, force=last)
                        if last:
                            self._set_pulse_cap(5.0, bulbs=False)
                    else:
                        self._set_pulse_blend(blend, strips=False)
                        if last:
                            self._set_pulse_cap(5.0, strips=False)
                        if self.real is not None:
                            self.real.pulse_reassert(final=last)
            finally:
                # The trough. `finally` so an exception can never wedge _pulse_cycle_open True and
                # leave Beat Light unable to switch off — see _fire_pulse_decay for the full note.
                if my_gen == self._pulse_gen:
                    self._pulse_cycle_end()
        threading.Thread(target=_flash, daemon=True).start()

    def _pulse_rise_s(self, span_s):
        """How far ahead of the beat this style's pre-rise starts, given the gap between flashes.

        Med keeps a short fixed window — a dulled onset on an otherwise snappy flash. Soft's
        window is a FRACTION of the whole gap, because its whole point is that brightness is
        moving the entire time: a fixed 0.10s would be a snap at any tempo, and one beat's worth
        would still leave three beats dark whenever Beat Light is flashing every 4th beat.
        Returns 0 for styles with no pre-rise at all."""
        if self.pulse_style == "soft":
            return span_s * self.PULSE_SOFT_RISE_FRAC
        if self.pulse_style == "medium":
            return self.PULSE_MED_RISE_S
        return 0.0

    def _fire_pulse_pre_rise(self, bi, time_to_next):
        """Pre-rise half of the "soft" and "med" styles, scheduled from _beat_pulse_loop
        _pulse_rise_s() before beat `bi` lands (has to start before the beat, so it can't live in
        the peak call, which only runs AT the beat). Eases blend from 1.0 (true color) toward
        this style's rise target over the `time_to_next` seconds remaining. Claims _pulse_gen
        itself so the PREVIOUS beat's tail is superseded right here, not later at this beat's
        peak — i.e. the tail only ends when the next beat's rise comes on, per the request.

        Med rises to PULSE_MED_RISE_TARGET (0.75) and covers the last quarter at the beat, which
        still reads as a soft hit. Soft rises to PULSE_SOFT_RISE_TARGET (1.0), so the peak is
        reached BY the rise and the beat itself introduces no discontinuity at all — that is the
        entire difference between the two styles' onsets."""
        self._pulse_gen += 1
        my_gen = self._pulse_gen
        self._pulse_soft_rise_gen = my_gen
        self._pulse_soft_rise_bi = bi
        # The cycle starts HERE for soft/med, not at the beat: arming the rise is the commitment,
        # and _beat_pulse_loop honours it by firing the fall even if the gate has since closed.
        self._pulse_cycle_begin()

        depth = (self.PULSE_SOFT_RISE_DEPTH if self.pulse_style == "soft"
                 else self.PULSE_MED_RISE_DEPTH)
        # Step count adapts to the window's real length, same rule the decay ramps use. This used
        # to be a hardcoded n=4, which was fine for Med's 0.10s window but is visibly steppy
        # across Soft's much longer rise (~0.22s at 120bpm and up).
        n = max(4, min(self.PULSE_STEPS_MAX,
                       int(time_to_next / self.PULSE_STEP_MIN_S) + 1))
        d = self._pulse_depth()
        # blend 1.0 is true colour and (1.0 - d) is full peak, so `depth` is simply how far along
        # that span the rise travels: 1.0 arrives AT the peak exactly as the beat lands.
        ramp = [(time_to_next * i / (n - 1),
                 1.0 - d * depth * (i / (n - 1))) for i in range(n)]

        def _ramp():
            t0 = time.time()
            for delay, blend in ramp:
                wait = t0 + delay - time.time()
                if wait > 0:
                    time.sleep(wait)
                if my_gen != self._pulse_gen:
                    return   # superseded — the beat's own peak call (or a later rise) owns it now
                self._set_pulse_blend(blend)   # unforced — same dirty-check/rate-cap convention
                if self.real is not None:      # as every other mid-ramp step in the file
                    self.real.pulse_reassert(final=False)
        threading.Thread(target=_ramp, daemon=True).start()

    def _fire_pulse_soft(self, my_gen):
        # Fall half of "soft" style. The rise (_fire_pulse_pre_rise) has already carried blend
        # all the way to the peak by the time this runs, so this is a pure descent — no snap at
        # the beat. Spans the same flash GAP the rise did (not one beat), so the two halves tile
        # the whole interval between flashes. EXPONENT 1.0 makes it a straight, unhurried fall
        # rather than Med's held-near-peak plateau.
        self._fire_pulse_decay(my_gen, self.PULSE_SOFT_DECAY_FRACTION,
                               self.PULSE_SOFT_DECAY_EXPONENT,
                               span_s=self._pulse_flash_span_s)

    def _fire_pulse_med(self, my_gen):
        # Peak+decay half of "med" style (the UI's `med` button) — the pre-rise that leads into
        # this is scheduled separately (_fire_pulse_pre_rise/_beat_pulse_loop). Tuned for a long,
        # gentle tail: PULSE_MED_DECAY_FRACTION fills virtually the whole beat gap and
        # PULSE_MED_DECAY_EXPONENT (well under 1) keeps it close to peak brightness almost the
        # whole way, only dropping right at the very end.
        self._fire_pulse_decay(my_gen, self.PULSE_MED_DECAY_FRACTION,
                               self.PULSE_MED_DECAY_EXPONENT)

    def _fire_pulse_decay(self, my_gen, fraction, exponent, span_s=None):
        """The shared peak-then-ease-down ramp thread behind both "soft" and "med". `fraction`
        is how much of the beat gap the fall occupies and `exponent` shapes it: a
        1-(1-x)**p curve is held nearer the peak the LOWER p goes, so 0.55 plateaus and 1.0 is
        a straight line. Factored out when the two styles were re-pointed on 2026-09-10 — they
        had byte-identical ramp bodies differing only in these two constants."""
        # `span_s` is the gap between flashes when the caller knows it (Soft, which tiles that
        # whole gap); everything else falls over one beat as it always has.
        base_s = span_s if span_s else max(0.05, self.tap.beat_seconds)
        decay_s = max(self.PULSE_DECAY_MIN_S, base_s * fraction)
        # Step count adapts so spacing stays >= PULSE_STEP_MIN_S (clears the bulbs' rate cap) and
        # is otherwise free to grow — a longer fall gets proportionally more steps rather than the
        # same ten spread thinner. See PULSE_STEPS_MAX for why the old count ceiling was wrong.
        n = max(4, min(self.PULSE_STEPS_MAX, int(decay_s / self.PULSE_STEP_MIN_S) + 1))
        d = self._pulse_depth()
        ramp = [(decay_s * i / (n - 1),
                 1.0 - d * (1.0 - i / (n - 1)) ** exponent) for i in range(n)]

        def _ramp():
            try:
                t0 = time.time()
                for k, (delay, blend) in enumerate(ramp):
                    wait = t0 + delay - time.time()
                    if wait > 0:
                        time.sleep(wait)
                    if my_gen != self._pulse_gen:
                        return   # superseded by the next beat's ramp — let it own pulse_blend
                    final = k == n - 1   # last step: force the true-color restore onto the wire
                    # The strips' forced restore rides the lag queue (force=) rather than firing
                    # here — a direct reassert would land a full delay-line before the blend it's
                    # meant to carry.
                    self._set_pulse_blend(blend, force=final)
                    if self.real is not None:
                        self.real.pulse_reassert(final=final)
                    # VirtualDriver needs no reassert — .state() applies pulse_blend live at read.
            finally:
                # This ramp ends at the trough, so it is the cycle's natural close. `finally`
                # rather than a plain call at the end: an exception here would otherwise wedge
                # _pulse_cycle_open True forever and Beat Light could never be switched off again
                # — a worse failure than the one being fixed. Skipped when superseded, because the
                # newer ramp owns the cycle now.
                if my_gen == self._pulse_gen:
                    self._pulse_cycle_end()
        threading.Thread(target=_ramp, daemon=True).start()

    def _fire_pulse_reverse_build(self, bi, time_to_next):
        """Build half of "reverse" style, scheduled from _beat_pulse_loop as soon as the PREVIOUS
        beat lands (so it has virtually the whole `time_to_next` gap to work with) rather than
        waiting for beat `bi` itself — that's what makes the peak land ON `bi` instead of the
        build only starting there. Ease-in ramp, blend 1.0 -> 0.0 (true color -> uncapped peak,
        same as hard) via PULSE_REVERSE_RISE_EXPONENT — accelerating toward the peak, but a
        low-enough exponent that the climb is noticeable from early on rather than sitting nearly
        flat at first. PULSE_REVERSE_RISE_FRACTION leaves a small margin so the peak (and the
        forced wire write that carries it) lands slightly BEFORE `bi`, not after. Reuses medium's
        safe step-thread mechanics (only the final step forces) rather than forcing every step,
        which is the exact wire-overload mistake documented above the PULSE_DECAY_* constants.
        Claims _pulse_gen itself so _fire_pulse_reverse_release can reuse the same token instead
        of racing it — see there."""
        self._pulse_gen += 1
        my_gen = self._pulse_gen
        self._pulse_reverse_build_gen = my_gen
        self._pulse_reverse_build_bi = bi
        # Reverse's cycle spans build -> release, so it opens here and closes in the release.
        self._pulse_cycle_begin()

        rise_s = max(self.PULSE_DECAY_MIN_S, time_to_next * self.PULSE_REVERSE_RISE_FRACTION)
        # Pull the peak's landing time earlier by a flat PULSE_REVERSE_LEAD_S (see its own comment)
        # rather than baking it into RISE_FRACTION, which would scale with the beat period instead
        # of shifting by a constant amount.
        rise_s = max(self.PULSE_DECAY_MIN_S, rise_s - self.PULSE_REVERSE_LEAD_S)
        n = max(4, min(self.PULSE_STEPS_MAX, int(rise_s / self.PULSE_STEP_MIN_S) + 1))
        d = self._pulse_depth()
        ramp = [(rise_s * i / (n - 1),
                 1.0 - d * (i / (n - 1)) ** self.PULSE_REVERSE_RISE_EXPONENT) for i in range(n)]

        def _ramp():
            t0 = time.time()
            self._set_pulse_cap(None)   # uncapped peak, same as hard
            for k, (delay, blend) in enumerate(ramp):
                wait = t0 + delay - time.time()
                if wait > 0:
                    time.sleep(wait)
                if my_gen != self._pulse_gen:
                    return
                final = k == n - 1   # last step reaches the peak (blend 1.0-d) and forces it out
                self._set_pulse_blend(blend, force=final)
                if self.real is not None:
                    self.real.pulse_reassert(final=final)
        threading.Thread(target=_ramp, daemon=True).start()

    def _fire_pulse_reverse_release(self, bi):
        """Release half of "reverse" style, called AT beat `bi` from _beat_pulse_loop. If the
        build (above) reached peak in time for this exact beat, blend is already sitting at the
        build's peak (1.0 - _pulse_depth(), forced) — this just snaps it back to true color
        near-instantly, hard mode's exact
        release mechanics ("virtually no tail" is exactly what that already does). Reuses the
        build's own _pulse_gen token (rather than bumping a fresh one) so a build still finishing
        its last step or two isn't cut off out from under itself.

        If no build reached this beat (the very first "reverse" beat after switching styles, or
        a stride change meant nothing was armed in time) there's nothing to release — fall back
        to an ordinary hard flash instead, since there's no time left to build one now."""
        if self._pulse_reverse_build_bi != bi:
            self._pulse_gen += 1
            self._pulse_cycle_begin()   # no build ran, so this hard flash is the whole cycle
            self._fire_pulse_hard(self._pulse_gen)
            return
        my_gen = self._pulse_reverse_build_gen
        beat_s = max(0.05, self.tap.beat_seconds)
        bulb_hold = min(self.PULSE_HARD_HOLD_BULB_S, self.PULSE_HARD_HOLD_BULB_MAX_FRAC * beat_s)
        bulb_hold = max(self.PULSE_REVERSE_RELEASE_HOLD_S, bulb_hold)

        def _release():
            try:
                time.sleep(self.PULSE_REVERSE_RELEASE_HOLD_S)
                if my_gen != self._pulse_gen:
                    return
                self._set_pulse_cap(5.0, bulbs=False)
                self._set_pulse_blend(1.0, bulbs=False, force=True)
                time.sleep(bulb_hold - self.PULSE_REVERSE_RELEASE_HOLD_S)
                if my_gen != self._pulse_gen:
                    return
                self._set_pulse_blend(1.0, strips=False)
                self._set_pulse_cap(5.0, strips=False)
                if self.real is not None:
                    self.real.pulse_reassert(final=True)
            finally:
                # Closed UNCONDITIONALLY, unlike every other ramp's gen-guarded close. Reverse is
                # the one style whose next cycle begins before the previous one has finished: the
                # release early-fires PULSE_REVERSE_LEAD_S before its beat, and the next build is
                # armed AT that beat, so the two overlap by ~0.1s. Gen-guarding here would mean
                # the flag never came down at all while reverse was running — Beat Light could
                # not be switched off and no deferred style change could ever land. Closing anyway
                # is honest: the build that just opened is still sitting at the bottom of its ramp,
                # which is exactly the moment a change is meant to land.
                self._pulse_cycle_end()
        threading.Thread(target=_release, daemon=True).start()

    def _pulse_stride(self, audio_active):
        """How many beat-grid slots apart Beat Light flashes right now, or 0 for "don't flash".
        Every-4th beat, always (scaled by pulse_rate below) — the flash COUNT per measure is a
        fixed constant, not derived from how the drums are actually arranged, so two songs at the
        same BPM flash at the same rate regardless of snare density (2026-08-31, see _pulse_phase
        for where the actual drum pattern still gets a say — WHICH beat, not how many). Never from
        confidence either; confidence instead scales the flash's brightness alone (see
        _pulse_depth). Used both at the beat itself and a beat ahead of time (by "soft" style's
        pre-rise, see _beat_pulse_loop) to decide whether a beat is going to fire.

        Auto Tap is held to a deliberately conservative standard: flash only while the PLL HOLDS a
        lock, something is currently audible, and the reported tempo is stable enough to believe
        (AUDIO_CONF_FLASH_MIN). Flashing on a beat grid that is merely free-running is flashing
        with false confidence — and `audible` in particular is what makes the flashing stop within
        a third of a second of the music stopping, rather than riding the grid through the seconds
        a lock drop takes. Manual tap mode is unaffected: a hand-tapped tempo is authoritative by
        definition, and always flashes every 4th beat.

        The FLOOR (AUDIO_CONF_FLASH_MIN/_FLASH_DROP) gets hysteresis: at that threshold the
        alternative to flashing is not flashing, so chatter there is a light switching on and off
        rather than a cadence changing."""
        if self._hold_strobe is not None:
            return 0                     # a held scene button is strobing (see _hold_strobe_tick)
        if audio_active:
            at = self.audio_tempo
            floor = AUDIO_CONF_FLASH_DROP if self._pulse_flash_on else AUDIO_CONF_FLASH_MIN
            if (not (at.locked and at.audible and at.confidence >= floor)
                    or time.time() - self._dim_resumed_t < UNDIM_BEAT_HOLD_S):
                self._pulse_flash_on = False
                return 0
            self._pulse_flash_on = True
            # Flash COUNT per measure is fixed (every-4th-beat, i.e. once/measure, scaled by
            # pulse_rate below) and never comes from _SnarePattern's detected period. It used to:
            # a loop whose snare lands every 2 beats flashed twice a measure, one landing every 4
            # flashed once — so two songs at the SAME BPM could flash at different rates depending
            # purely on arrangement, which read as inconsistent (2026-08-31, user request). Snare
            # detection still controls WHICH beat(s) within this fixed cadence get the flash — see
            # _pulse_phase, which reads snare_period/snare_anchor_t independently of this stride.
            base = 4
            return max(1, round(base / self.pulse_rate))
        # Manual tap: always flashes, and clears the hysteresis latch on the way past. The latch
        # means "already flashing, so use the lower release threshold", which is a claim about the
        # AUDIO path only — leaving it set would let a round trip through manual mode hand Auto Tap
        # the release threshold as its start threshold.
        self._pulse_flash_on = False
        return max(1, round(4 / self.pulse_rate))

    def _pulse_phase(self, stride):
        """Which residue of the beat index Beat Light fires on.

        Aligning the grid (see _align_to_audio_beat) puts beat BOUNDARIES on the drums, which is
        alignment modulo one beat — it cannot say which of the next `stride` beats carries the
        snare. That is this: the detector reports an absolute time known to sit on the snare, and
        its beat index modulo the stride is the residue to fire on. Zero (today's behaviour) when
        there is nothing to go on, so manual tap and an unlocked detector are unchanged.
        """
        if stride <= 1 or self.tempo_source != "audio":
            return 0
        # No pattern, no slot. _SnarePattern reports period 1 for "no opinion", and in that case
        # the stride came from the confidence tiers, not from the drums — so there is no snare slot
        # to honour and the residue must be 0 (today's behaviour, flash on the plain beat).
        # Reading the anchor anyway returns a residue derived from a beat the detector never
        # claimed was a snare, and `bi % stride` then waits for a beat that need never come round.
        if self.audio_tempo.snare_period <= 1:
            return 0
        anchor = self.audio_tempo.snare_anchor_t
        if not anchor:
            return 0
        beat_s = max(0.05, self.tap.beat_seconds)
        ref = self.phase_origin - self.beat_latency
        # The residue is only meaningful if `ref` is the SAME grid the anchor was measured
        # against. phase_origin is re-based whenever the tempo moves (measured live: jumps of
        # +19.4s, +6.0s and -103.8s inside a single minute while the PLL was settling), and an
        # anchor timed against the old origin produces a residue against the new one that is
        # essentially arbitrary and different every beat. `bi % stride == phase` then has no
        # reason to ever come true — which is exactly what happened: Beat Light stopped firing
        # entirely, not rarely, from the commit that introduced this.
        #
        # So the anchor has to be RECENT relative to the grid it is being read against. Stale, and
        # we fall back to residue 0 — today's behaviour, the light on the plain beat — because a
        # Beat Light that flashes on the wrong beat is a bad night and one that never flashes at
        # all is a broken feature.
        age = time.time() - anchor
        if not (-beat_s <= age <= self.PULSE_ANCHOR_MAX_AGE_S):
            return 0
        return int(math.floor((anchor - ref) / beat_s)) % stride

    def _beat_pulse_loop(self):
        """Runs for the server's whole lifetime (started once in __init__), independent of
        pulse_enabled — it has to keep watching for a relock (to resume flashing) and for real
        silence (to enter/exit the Pulse fallback) at all times, not just while Beat Light is on."""
        last_beat = None
        # Debounce edges for the Auto Dim state machine below. Its evidence (at.silent_for against
        # AUDIO_DIM_QUIET_S/_SOUND_S) is recomputed per chunk with no hysteresis of its own, so
        # audio hovering at the level gate can toggle it — and every false edge is a scene change.
        # Note the machine deliberately does NOT consult tempo_source: the detector listens from
        # boot whether or not Auto Tap is driving the tempo, so Auto Dim works with Auto Tap off.
        quiet_since = None
        loud_since = None
        # Upcoming beat index "soft" style's pre-rise has already fired for — armed once per
        # beat so a few poll ticks landing inside the rise window don't restart it.
        soft_rise_armed_bi = None
        # Beat index "reverse" style's build-up is currently aimed at — armed once per beat, same
        # idea as soft_rise_armed_bi.
        reverse_build_armed_bi = None
        # Beat index "reverse" style's release has already early-fired for (see the
        # PULSE_REVERSE_LEAD_S check below) — armed once per beat so the once-per-beat fallback
        # further down doesn't also fire it a second time.
        reverse_release_armed_bi = None
        # This loop drives BOTH Beat Light and Auto Dim. It is a daemon thread started once for the
        # server's lifetime, so ONE unhandled exception silently ends both features for good — and
        # /state keeps reporting pulse_enabled, lock and confidence as if all were well, because
        # those are written by other threads. That is exactly how this hid: Beat Light never fired
        # a single time and Auto Dim never parked the stage, with every gate in /state healthy.
        # A crash here must be loud and must not be fatal.
        fail_logged = False
        next_tick = time.monotonic() + 0.02
        while True:
          try:
            _loop_cpu("pulse")
            beat_s = max(0.05, self.tap.beat_seconds)
            bi = self._beat_index(beat_s)
            audio_active = self.tempo_source == "audio"
            # Auto Dim, as one explicit debounced state machine.
            #
            # The question it answers is "has the room gone quiet", and nothing else. It used to
            # additionally require Auto Tap to be the tempo source AND to have locked a beat at
            # some point since — so turning Auto Tap on during a quiet moment, or playing something
            # the PLL never locked to, meant silence never dimmed anything. The detector listens
            # continuously regardless of tempo_source.
            #
            # Deliberately NOT gated on heard_sound_ever any more (was: "is this mic alive at
            # all", to stop a dead/unplugged dongle from silently parking the rig in Pulse right
            # after boot). Explicit user call 2026-08-24: silence is silence — Auto Dim should be
            # armed and ready from boot without first needing to prove the mic works, even at the
            # cost of a genuinely dead dongle also parking on Pulse (a graceful, visible fallback,
            # not a worse outcome than freezing on whatever scene booted).
            #
            # Note this is about SCENES and stays deliberately slow. Beat Light's own reaction to
            # silence is separate and fast — see audio_tempo.audible in _pulse_stride.
            now = time.time()
            at = self.audio_tempo
            # Drain the audio capture process's diag lines into /diag, and apply the confirmed-
            # bpm/beat-align events it published since the last tick — see AudioTempoDetector.poll
            # for why these live here instead of firing straight from the capture loop itself
            # (which now runs in a separate OS process, see [[router-is-4-core-multiprocessing-
            # plan]] in memory).
            at.poll()
            # Manual-park-hold (red) -> armed (green) is a DETERMINISTIC edge, not a race with
            # the quiet debounce below. User-specified behavior (2026-08-24): the moment the
            # AUTO_MANUAL_PARK_HOLD_S countdown ends, if the operator is still sitting on their
            # own Pulse/Off pick, it must go green right then — not depend on separately
            # winning the ordinary quiet_since/AUDIO_DIM_ENTER_S race afterward, which could
            # leave it looking permanently unarmed (measured live: stuck purple indefinitely,
            # even once playing resumed, because nothing was ever armed to exit). If the
            # operator has since picked a different scene, this is skipped and it correctly
            # stays unarmed for that scene — this is the ONLY new mechanism; the ordinary
            # quiet-triggered arming path below is unchanged and can still arm it early.
            #
            # A LEVEL, not that edge, since 2026-10-24. The edge fired once, when the countdown
            # ended, and was thrown away if Auto Dim was off at that moment — so pressing Dim,
            # then flipping Auto Dim on while the band was already playing, never armed (no
            # edge left, and no quiet spell to arm it the other way): the stage sat dim for the
            # rest of the song. Now sitting on Dim/Off with Auto Dim on and no hold running IS
            # the armed state, however we got here — switch-on, boot, a Map finishing. The loud
            # branch below then wakes it on sound, and a silent room keeps it dim until sound.
            manual_held = (now - self._manual_park_at) < AUTO_MANUAL_PARK_HOLD_S
            if (not manual_held and self.silence_fallback_enabled
                    and not (self._mapping_active or self._remap_active)
                    and self.current in self.WAKE_SCENES
                    and not self._pulse_fallback_active):
                self._enter_pulse_fallback()
            # Backstop for the "armed in place" branch of _enter_pulse_fallback (current is
            # already Pulse/Off, so it sets the flag directly with no request_scene call for
            # _set_scene_locked's own reconciliation to catch): if that flag is somehow True
            # while _pulse_fallback_scene is None (its signature — a parked-over target scene
            # is never None) AND self.current is not one of the scenes that legitimately arm
            # with no restore target, the premise it was armed on is stale and nothing will ever
            # un-stick it on its own. Live-confirmed 2026-08-24 (boot-time only, root cause not
            # fully pinned down): silence_active stuck True with the scene sitting on the
            # post-boot default, for the rest of a long quiet stretch, until an unrelated manual
            # pick incidentally cleared it via _set_scene_locked.
            #
            # "all" belongs in that list and was missing. This test was written 2026-08-24, when
            # a None restore target really did mean Pulse/Off; _enter_pulse_fallback grew an
            # "all" branch on 2026-08-31 that arms in place with scene=None too, and from then on
            # this line cleared a perfectly valid armed state at the TOP of every 50Hz tick while
            # the enter branch below re-armed it at the BOTTOM of the same tick. Live 2026-09-13:
            # /state read silence_active true on every sample while /diag was 200 consecutive
            # "dim-enter fired" lines spanning four seconds — that log line is guarded on the flag
            # reading False, so it was proof of the flap. Three costs, all real:
            #   · audio_tempo.reset_on_silence() ran 50x/second for the whole quiet stretch —
            #     exactly the CPU/GIL starvation the "all" branch's own comment exists to prevent;
            #   · an un-dim while on "all" was a no-op, because the exit below runs after this
            #     line already cleared the flag it checks;
            #   · the 200-entry diag ring held FOUR SECONDS of history, erasing everything else.
            if (self._pulse_fallback_active and self._pulse_fallback_scene is None
                    and self.current not in self.WAKE_SCENES + ("all",)):
                self._pulse_fallback_active = False
            # THREE states, not two. "Not quiet" is NOT the same claim as "sound came back", and
            # conflating them made the rig light itself up in a dead room every 60 seconds:
            #
            #   21:59:25  SCENE      chase -> pulse (dim-enter)          <- correct, room went quiet
            #   22:00:23  AUDIO-HEAL silent 60s, reopening /dev/dsp
            #   22:00:24  SCENE      pulse -> disco (dim-exit-resumed)   <- 1s later, still silent
            #
            # The capture self-heal (see _capture_loop's AUDIO-HEAL block) reopens the device after
            # 60s of silence, which returns through _run and resets heard_sound_ever — correct on
            # its own terms, since that flag means "cleared the gate SINCE CAPTURE STARTED" and
            # capture just restarted. But the old `loud_since = None if quiet else (loud_since or
            # now)` treated the resulting not-quiet as positive evidence of sound, so one second
            # later the resumed path fired and jumped to a random scene. That jump ignores
            # auto_on, so it looked exactly like Auto Scene running with Auto Scene switched off,
            # and it repeated every 60s for as long as the room stayed silent.
            #
            # So each timer now advances only on POSITIVE evidence of its own state, and the
            # detector-knows-nothing case (any restart: heal, dongle replug, capture error) holds
            # both timers where they are. Holding is the right answer, not a default to either
            # side: a restart is not news about the room, so whatever was true before it stays
            # true until the mic actually reports something.
            #
            # The evidence is at.silent_for, NOT at.no_signal: no_signal is deliberately slow (4-8s)
            # for its other consumers, and riding it put Auto Dim 6-10s behind the music. Reading
            # the raw number lets this pick its own pair of thresholds with a dead band between
            # them, which is also what keeps the three states above genuinely three — in the band
            # neither `quiet` nor `sound` is true and both timers hold, exactly as they must when
            # the detector has restarted and knows nothing.
            quiet = at.silent_for >= AUDIO_DIM_QUIET_S
            sound = at.silent_for < AUDIO_DIM_SOUND_S
            if quiet:
                quiet_since, loud_since = (quiet_since or now), None
            elif sound:
                quiet_since, loud_since = None, (loud_since or now)
            # Every branch that dims or undims is gated on Auto Dim itself (2026-10-16: "The
            # Auto Dim switch needs to control both dim and undim functions"). Arming the
            # operator's own Pulse/Off used to ride on Auto Scene too, so with Auto Dim off a
            # parked Dim still woke on music. With it off, the last branch just disarms (no jump).
            # A Map/Remap owns the stage outright: it blacks it out on purpose and then drives
            # bulbs with direct UDP sends that bypass the normal write path. Auto Dim must make
            # NO decision at all here — not just skip the enter. Live 2026-09-13 it read the
            # mapper's blackout as the operator's own Off, ARMED on it, and then resumed the
            # show on the next drum hit, putting a full scene back underneath the identify
            # flash (bulbs pulsing red/white while mapping). The exit/restore branches below
            # would fight the mapper exactly as hard as the enter, hence skipping the lot.
            # Auto Dim was just switched ON while the stage sat on Off/Dim/Pulse: it stays put
            # until it has actually HEARD a quiet spell, so loud music at the moment of the tap
            # does not light the show (2026-11-19: "turning on auto dim auto starts the scene").
            if (self._dim_wait_quiet and quiet_since is not None
                    and now - quiet_since >= AUDIO_DIM_ENTER_S):
                self._dim_wait_quiet = False
            if self._mapping_active or self._remap_active:
                pass
            elif (self.silence_fallback_enabled
                    and quiet_since is not None
                    and now - quiet_since >= AUDIO_DIM_ENTER_S
                    and now - self._dim_resumed_t >= AUDIO_DIM_REENTER_COOLDOWN_S
                    # Any manual pick (not just Pulse/Off — see request_scene) buys
                    # AUTO_MANUAL_PARK_HOLD_S of protection from being yanked straight back
                    # into Pulse by an already-in-progress quiet_since debounce.
                    and now - self._manual_park_at >= AUTO_MANUAL_PARK_HOLD_S):
                # _enter_pulse_fallback() itself is a no-op once already parked (see its
                # docstring), and this whole condition stays true for as long as the room stays
                # quiet — so log the edge only, not every ~20ms tick this branch is taken.
                if not self._pulse_fallback_active:
                    _diag_record("AUDIO-DIM-DECIDE",
                                 f"dim-enter fired, quiet_since age={now - quiet_since:.3f}s "
                                 f"silent_for={at.silent_for:.3f}s")
                self._enter_pulse_fallback()
            elif (self.silence_fallback_enabled and not self._dim_wait_quiet
                    and loud_since is not None and now - loud_since >= AUDIO_DIM_EXIT_S
                    and now - self._manual_park_at >= AUTO_MANUAL_PARK_HOLD_S):
                if self._pulse_fallback_active:
                    _diag_record("AUDIO-DIM-DECIDE",
                                 f"undim-exit fired, loud_since age={now - loud_since:.3f}s "
                                 f"silent_for={at.silent_for:.3f}s")
                self._exit_pulse_fallback(resumed=True)   # the music genuinely came back
            elif not self.silence_fallback_enabled:
                self._disarm_dim()    # feature switched off — forget, never move the stage
            # Auto Scene's OWN silence tracking, off the same quiet_since/loud_since debounce as
            # Auto Dim's enter/exit above but not gated on silence_fallback_enabled — so the
            # SILENCE readout and the "any length of silence resets to normal" rule below both
            # work with Auto Dim switched off (reported live 2026-08-25: with Auto Dim off, the
            # readout stayed on a stale "DARK n/16" through a genuinely silent room instead of
            # showing SILENCE, and never reset the group when sound came back).
            if not self._auto_silent_active and quiet_since is not None \
                    and now - quiet_since >= AUDIO_DIM_ENTER_S:
                self._auto_silent_active = True
            elif self._auto_silent_active and loud_since is not None \
                    and now - loud_since >= AUDIO_DIM_EXIT_S:
                self._auto_silent_active = False
                # Any length of silence -> the next pick defaults back to the middle (STANDARD)
                # energy tier rather than resuming wherever the window average left off. When
                # Auto Dim is managing this same edge, _exit_pulse_fallback(resumed=True) above
                # already did this and picked the actual scene; this just makes the same reset
                # happen unconditionally, including with Auto Dim off (where nothing else does).
                self._auto_current_group = "STANDARD"
                self._auto_window_next_beat = bi + self._auto_window_beats()
                self._auto_window_conf_sum = 0.0
                self._auto_window_conf_n = 0
                self._auto_first_decision = True
            # `silent` gates Beat Light's scene-level pausing only; the per-beat decision is
            # _pulse_stride's, which is stricter still.
            silent = self._pulse_fallback_active

            # The "soft" and "med" styles' pre-rise has to start BEFORE the beat lands (see
            # _pulse_rise_s), so it can't be scheduled from _fire_pulse_flash (which only runs AT
            # the beat) — this loop already polls at 0.02s resolution and has beat_s/bi in scope,
            # so it just checks how close the upcoming beat is (via _beat_frac, same phase
            # reference as _beat_index) and fires the rise early once it's within the window.
            # Only arms for beats that will actually fire (same stride/enabled/silent/scene gating
            # as the real fire below) so a stride-skipped beat (lower confidence tiers) doesn't
            # get a rise with no peak after it.
            #
            # Soft's window is a fraction of the beat rather than a fixed 0.10s (see
            # _pulse_rise_s), so it can be a couple of hundred ms wide — well inside this loop's
            # 0.02s polling resolution either way.
            if (self.pulse_style in ("soft", "medium") and self.pulse_enabled and not silent
                    and self.current not in self.PULSE_MUTE_SCENES):
                stride = self._pulse_stride(audio_active)
                if stride:
                    # The next beat that will ACTUALLY flash, which is not simply bi+1: at the
                    # common stride of 4 only one beat in four fires. This used to look exactly
                    # one beat ahead, which capped any pre-rise at a single beat no matter how
                    # far apart the flashes really were — fine for Med's 0.10s window, useless
                    # for Soft, whose whole shape is meant to fill the gap.
                    phase = self._pulse_phase(stride)
                    nb = bi + 1
                    while nb % stride != phase:      # bounded by stride, which is small
                        nb += 1
                    span_s = stride * beat_s          # the real gap between flashes
                    time_to_nb = ((nb - bi - 1) * beat_s
                                  + (1.0 - self._beat_frac(beat_s)) * beat_s)
                    rise_s = self._pulse_rise_s(span_s)
                    # Only arm at the LEADING EDGE of the rise window, never partway through it.
                    # In steady state the 0.02s tick always catches the edge, so this changes
                    # nothing; what it rejects is joining midway, which is what happens when Beat
                    # Light is switched on mid-gap (Soft would get a 20ms rise instead of a 2s
                    # one — a compressed half-cycle) or when the stride shifts under us. Costs one
                    # extra flash of delay before the first cycle, and buys "start at the bottom".
                    edge_tol = max(0.03, 0.25 * rise_s)
                    if (nb != soft_rise_armed_bi and time_to_nb <= rise_s
                            and rise_s - time_to_nb <= edge_tol):
                        soft_rise_armed_bi = nb
                        self._pulse_flash_span_s = span_s   # the fall reuses this, see _fire_pulse_soft
                        self._fire_pulse_pre_rise(nb, time_to_nb)

            # "reverse" style's release also has to land BEFORE the beat now (PULSE_REVERSE_LEAD_S),
            # same reasoning as the soft-rise block above: the once-per-beat block below only
            # notices once bi itself has advanced, which is too late to fire early. armed_bi's
            # target is set a beat ahead in the once-per-beat block, so this just watches how close
            # that armed beat is and fires the release once it's within the lead window.
            if (self.pulse_style == "reverse" and reverse_build_armed_bi is not None
                    and reverse_build_armed_bi != reverse_release_armed_bi):
                time_to_target = (reverse_build_armed_bi - bi - self._beat_frac(beat_s)) * beat_s
                if time_to_target <= self.PULSE_REVERSE_LEAD_S:
                    reverse_release_armed_bi = reverse_build_armed_bi
                    self._fire_pulse_reverse_release(reverse_build_armed_bi)

            # A style or rate the user picked mid-flash lands here, at the trough. Switching
            # mid-cycle used to be visible: soft's rise still climbing and then hard snapping to
            # peak over the top of it, or a rate change moving the stride so the beat the rise was
            # armed for no longer fired at all.
            if not self._pulse_cycle_open:
                if self._pulse_style_req is not None:
                    self.pulse_style = self._pulse_style_req
                    self._pulse_style_req = None
                if self._pulse_rate_req is not None:
                    self.pulse_rate = self._pulse_rate_req
                    self._pulse_rate_req = None

            # Watchdog on the cycle flag. Every ramp thread clears it in a `finally`, so this
            # only fires if a thread died between that and its trough restore, or if a fall was
            # never scheduled at all. It matters because a stuck-open flag means Beat Light can
            # never be switched off and a style change can never land — strictly worse than the
            # bug the flag exists to fix. The limit is generous: a real cycle is at most one flash
            # span long, and _pulse_cycle_begin re-stamps on every half.
            if self._pulse_cycle_open:
                _span = self._pulse_flash_span_s or (4.0 * beat_s)
                if time.monotonic() - self._pulse_cycle_t0 > 2.0 * _span + 1.0:
                    _crash_log("BEAT-LIGHT cycle stuck open — forcing the trough restore")
                    self._pulse_cycle_open = False
                    self._pulse_gen += 1        # orphan any ramp still holding the old token
                    self._pulse_stop_now()

            if bi != last_beat:
                last_beat = bi
                stride = self._pulse_stride(audio_active)
                # Split into "is Beat Light live at all" and "is THIS the beat". The first half is
                # what the toggle reports (see _pulse_firing above): the whole gate minus the
                # per-beat phase test. bi is the absolute beat-grid index, so this stays in sync
                # with the grid regardless of when Beat Light was toggled on/off or the stride
                # changed. Evaluated once per beat, so `firing` can be at most one beat stale; bi
                # keeps advancing on the free-running grid even in silence, so it always catches up
                # rather than latching. `firing` is tested FIRST so a 0 stride short-circuits
                # before `bi % stride` can divide by zero.
                #
                # Strobe's own flash already conflicts visually with Beat Light's — skip firing
                # while it's current (not a full disable: resumes instantly on any other scene).
                firing = (bool(stride) and self.pulse_enabled and not silent
                          and self.current not in self.PULSE_MUTE_SCENES)
                self._pulse_firing = firing
                should_fire = firing and bi % stride == self._pulse_phase(stride)
                if should_fire:
                    self._pulse_fire_seq += 1
                    # How late past the compensated grid tick this fire is running — the
                    # scheduling half of "is the flash on the beat" (/state: pulse_off_ms).
                    self._pulse_fire_off = self._beat_frac(beat_s) * beat_s
                # When the light ACTUALLY fires, stamped on the same clock the audio is. This is
                # the only measurement that can tell "the detector found the right snare" from
                # "the light landed on it" — the two are different claims and only the second one
                # is what the room sees. Scored offline against snare_ref.py's labels; without it
                # this feature can only be graded on how it looks, which is how this project
                # previously shipped a detector that scored 20% on its main test file.
                if should_fire:
                    _diag_record("PULSE", f"bi={bi} stride={stride} "
                                          f"phase={self._pulse_phase(stride)} "
                                          f"style={self.pulse_style} beat_s={beat_s:.3f}",
                                 data={"bi": bi, "stride": stride,
                                       "phase": self._pulse_phase(stride)},
                                 to_disk=False)
                if self.pulse_style == "reverse":
                    # Unlike every other style, "reverse"'s peak has to land almost exactly ON the
                    # beat (PULSE_REVERSE_LEAD_S early — see the per-tick early-fire check above),
                    # which means its build-up ramp needs virtually the WHOLE gap leading up to
                    # it — so building starts here, right as the gap begins, rather than at the
                    # beat that will end it (see _fire_pulse_reverse_build's docstring for why).
                    # The early-fire check above normally already released this beat before we get
                    # here — this is only a fallback for the very first reverse beat after
                    # switching styles, when nothing was armed in time to fire early.
                    if should_fire and reverse_release_armed_bi != bi:
                        self._fire_pulse_reverse_release(bi)
                    # Arm the build toward whichever beat fires NEXT (search forward past any
                    # stride-skipped beats — bounded, stride maxes out at 8) so a lower-confidence
                    # cadence still gets its peak on the right beat instead of a skipped one.
                    if self.pulse_enabled and not silent and self.current not in self.PULSE_MUTE_SCENES:
                        next_stride = self._pulse_stride(audio_active)
                        if next_stride:
                            nb = bi + 1
                            while nb % next_stride != self._pulse_phase(next_stride):
                                nb += 1
                            if nb != reverse_build_armed_bi:
                                reverse_build_armed_bi = nb
                                time_to_next = (nb - bi - self._beat_frac(beat_s)) * beat_s
                                self._fire_pulse_reverse_build(nb, time_to_next)
                # For soft and med the ARMED PRE-RISE is the commitment, and it is the only
                # thing that fires them — `should_fire` does not get a say either way:
                #
                #   * Armed but the gate has since closed (confidence lost, Auto Dim parked, a
                #     scene change into PULSE_MUTE_SCENES): fire anyway. Otherwise the rise has
                #     carried pulse_blend up to the peak and nothing ever brings it back down —
                #     soft stranded at full brightness, med a quarter of the way up — until some
                #     later flash happens to reclaim it. That stranding is what the user saw as
                #     "immediately cuts out... a sharp brightness change": the light did not come
                #     down at all, it sat bright and then jumped.
                #   * Not armed but the gate is open (Beat Light switched on mid-gap, so the rise
                #     window's leading edge was missed — see the arming block above): do NOT
                #     fire. A soft flash with no rise behind it starts AT the peak, which is the
                #     snap-on the whole style exists to avoid. Wait for the next clean window.
                #
                # hard and reverse have no pre-rise, so they are unchanged.
                elif (bi == soft_rise_armed_bi if self.pulse_style in ("soft", "medium")
                      else should_fire):
                    self._fire_pulse_flash(
                        bi if self.pulse_style in ("soft", "medium") else None)
            # Deadline-based pacing (see _strip_flush_loop's identical fix, same session, for the
            # full rationale): a fixed sleep(0.02) lets each tick's own processing time add
            # directly to the period, so the real cadence drifts under load instead of holding
            # steady — this loop drives Beat Light phase AND Auto Dim's timing, so cadence drift
            # here is exactly the kind of thing worth removing. Resets rather than catches up if a
            # tick falls more than one period behind (a genuine stall).
            now = time.monotonic()
            if now - next_tick > 0.02:
                _PACE["pulse_late"] += 1        # see _PACE — zero cost unless already late
                _PACE["late_ms"] = max(_PACE["late_ms"], (now - next_tick) * 1000.0)
                next_tick = now + 0.02
            else:
                next_tick += 0.02
            time.sleep(max(0.0, next_tick - time.monotonic()))
          except Exception as e:
            if not fail_logged:
                fail_logged = True
                _diag_record("PULSE-ERR", f"{type(e).__name__}: {e} | "
                                          + traceback.format_exc().replace(chr(10), " ~ ")[-700:])
            next_tick = time.monotonic() + 0.2
            time.sleep(0.2)
