class _EngineSetSceneMixin:
    def set_scene(self, name, instant=False, reason="?", color=None):
        if name == "pulse":    # renamed Dim 2026-12-24; an older page or saved state may still say it
            name = "dim"
        t_req = time.monotonic()
        with self._scene_lock:
            t_lock = time.monotonic()
            self._set_scene_locked(name, instant=instant, reason=reason, color=color)
            t_done = time.monotonic()
        # Ring-only switch timing forensics: how long a button press actually spends waiting
        # for the scene lock vs inside the switch itself (joins, entry setup, first sends).
        # stop= is the half spent shutting the OLD scene down (thread join); the remainder is
        # building the new one. See _set_scene_locked's _switch_stop_ms stamp.
        _switch_ms = 1000 * (t_done - t_lock)
        _stop_ms = getattr(self, "_switch_stop_ms", 0.0)
        _diag_record("SCENE-T", f"{name} lock={1000*(t_lock-t_req):.0f}ms "
                                f"switch={_switch_ms:.0f}ms "
                                f"(stop={_stop_ms:.0f} build={_switch_ms-_stop_ms:.0f}) ({reason})",
                     to_disk=False)
        # Same numbers onto the session timeline. The series always gets the cost; only a
        # genuinely slow switch earns an event, so a normal set doesn't crowd out the drops.
        total_ms = 1000 * (t_done - t_req)
        _PACE["scene_switch_ms"] = max(_PACE["scene_switch_ms"], total_ms)
        if total_ms > 150:
            _tm_event("SCENE-SLOW", f"{name} took {total_ms:.0f}ms ({reason})", sev=1, gap=0)

    def _set_scene_locked(self, name, instant=False, reason="?", color=None):
        t_switch0 = time.monotonic()
        self._switch_stop_ms = 0.0
        # Refuse rather than freeze. Every caller funnels through here, so this catches an HTTP
        # request, a typo in AUTO_SCENES and a stale persisted name alike — and leaves the stage
        # on whatever it was already showing, which is always a better outcome than a dead scene.
        if name not in self.SCENE_NAMES:
            _diag_record("SCENE", f"refused unknown scene {name!r} ({reason})")
            return
        # Provenance: every scene change is attributable. Without this, a scene that changes on
        # its own is indistinguishable in the log from one the operator pressed — and the whole
        # class of "why did it jump?" bugs (Auto Dim, the auto-cycler, a stall restart) can only
        # be told apart by WHO called. Cheap: one line per change, and scene changes are rare.
        if name != self.current:
            # Every scene change funnels through here — the one place that can reconcile
            # _pulse_fallback_active (the armed/dimming, purple/green indicator) against
            # reality instead of trusting whoever set it earlier. If something OTHER than
            # Auto Dim's own machinery (a manual pick, Auto Scene's rotation, a stall-restart)
            # is moving the stage away from its parked target, that armed flag is now stale —
            # clear it immediately rather than leaving it lying until some later trigger
            # happens to call _exit_pulse_fallback. This was the root of the long-hunted
            # color/scene desync bug: a manual pick while parked went straight through
            # set_scene, never touching _pulse_fallback_active, so the indicator kept
            # claiming "dimming" long after the stage had moved on.
            if self._pulse_fallback_active and reason not in (
                    "dim-enter", "dim-exit-resumed", "dim-exit-restore"):
                self._pulse_fallback_active = False
                self._pulse_fallback_scene = None
                self._pulse_fallback_entered_at = None
                self._dim_wait_quiet = False
            # Auto Dim flaps used to be legible only by correlating this line's timestamp
            # against a separately-polled /state snapshot (done externally all night on
            # 2026-08-24) — attach the audio state AT THE MOMENT of the flap instead, so
            # /diag alone answers "why did it flap right then." Also counts the flap toward
            # the current warm-up episode, if one is running (see _capture_loop).
            snap = ""
            if reason in ("dim-enter", "dim-exit-resumed", "dim-exit-restore"):
                at = self.audio_tempo
                snap = (f" [silent_for={at.silent_for:.2f} level={at.level_raw:.0f} "
                        f"backlog={at.backlog_s:.2f} shed={at.shed_s:.2f}]")
                if at.warmup_active:
                    at.warmup_flaps += 1
            _diag_record("SCENE", f"{self.current} -> {name} ({reason})"
                                  + (" instant" if instant else "") + snap)
        # Live crossfade rollout: switching into a SCENE_ENTRY scene (not instant, >1 slot —
        # same eligibility as the reveal gate below) keeps the CURRENT thread alive as the
        # "outgoing" generation instead of hard-killing it, so it keeps animating whatever
        # slots the new scene hasn't revealed yet. Every other switch is an instant hard cut,
        # unchanged from before.
        #
        # Also excluded during a capture-backlog warm-up episode (Phase 2 of the CPU/backlog
        # root-cause fix, 2026-08-24): running two generations side by side (this switch's
        # thread join/spawn plus the outgoing thread's own retire-join, both GIL work) is
        # exactly the kind of extra contention the capture thread can least afford while it's
        # already behind — a warm-up episode's own SCENE-T lines showed a 151ms retire-join
        # stall the same night. A plain hard cut costs less right when it matters most; the
        # crossfade only affects how a switch LOOKS, never whether Auto Dim/Auto Scene work.
        #
        # Never out of Dim (pulse), 2026-10-07: "it only works perfectly from OFF. Same behavior
        # for dim no matter who pushes it", plus strips flickering through Checkers' rollout.
        # Pulse paints every device whole through _set_light -> _strip_fill each frame, so kept
        # alive as the outgoing generation it repaints entire strips under the rollout. Measured
        # at the wire on --sim 1x45,2x42,1x12: Pulse -> Checkers ~200 flick-backs per strip,
        # Off -> Checkers 0. A hard cut leaves the dim frame held under the reveal gate, which
        # is exactly what leaving Off does; Pulse's slow breath just pauses for the rollout.
        handoff = ((bool(self.SCENE_ENTRY.get(name)) or name in self.OWN_REVEAL_SCENES)
                   and not instant and self._n_slots() > 1
                   and self.current != "dim"
                   and self._thread is not None and self._thread.is_alive()
                   and not self.audio_tempo.warmup_active)
        if handoff:
            self._retire_outgoing()   # only one outgoing generation alive at a time
            # Freeze the color/drift the OUTGOING scene was actually using, before the
            # lines below overwrite live_color/drift_amount for the incoming scene — see
            # the live_color/drift_amount properties.
            self._outgoing_live_color = self.live_color
            self._outgoing_name = self.current
            self._outgoing_drift_amount = self.drift_amount
            self._outgoing_thread = self._thread
            self._outgoing_gen = self._gen
            self._outgoing_stop = self._stop   # this generation's OWN Event, captured before
                                  # _start() below reassigns self._stop for the incoming scene —
                                  # see its declaration in __init__ and _retire_outgoing.
            self._thread = None       # handed off — _start()'s own _kill() below is a no-op
            self._handoff_gen = self._gen + 1   # the incoming gen _start() is about to create
        else:
            self._kill()
        # Phase stamp for SCENE-T: how much of a switch is spent STOPPING the old scene (a
        # thread join, i.e. waiting to be scheduled) versus building the new one. On the rig a
        # switch costs 32-490ms while the identical code costs 0-2ms in the simulator, so the
        # cost is wall time, not work — this is the split that says which half to attack.
        self._switch_stop_ms = 1000 * (time.monotonic() - t_switch0)
        self._reveal_claimed = set()
        self._reveal_claimed_at = {}
        # Stamped with the switch, NOT left holding the outgoing scene's last claim. _desc_active
        # refuses to describe a segment while a per-slot entry blend is running, and it measures
        # that from here -- so a stale value meant the very first frame of the new scene looked
        # like "the last claim was ages ago", the workers took the strips before a single slot
        # had been claimed, and they painted the finished colour. Nothing ever entered the blend
        # window, so the entry fade did not merely end early, it never started: on Chase and
        # Sparkle (2.0s, CHASE_SPARKLE_BLEND_S) the strips snapped while the bulbs eased.
        # Reported 2026-09-16, still visible after the blend LENGTH was fixed -- the length was
        # right and the window was empty.
        self._reveal_last_claim = time.monotonic()
        self._strip_seg_outgoing = set()
        if self._strip_bus is not None:
            self._strip_bus.clear_outgoing()
            # clear_outgoing() zeroes the shared array behind _bus_outgoing's back, so its
            # dedupe cache has to be dropped with it or every segment that was flagged outgoing
            # would be remembered as still flagged and never re-pushed.
            self._bus_outg_last.clear()
            # Lever B: a new scene must never inherit the last one's envelopes. The incoming
            # scene re-describes what it owns on its first frame; anything it does not own is
            # back on the frame array immediately, which is the safe direction to fail.
            self._desc_clear_all()
        self._instant = instant   # hold/preview → scenes skip their entry roll-out
        # Leaving Strobe: drop the per-bulb rate cap so the incoming scene's first frame lands at
        # once. Strobe is the only scene that ends its every half-period with a FORCED full-fleet
        # write (_set_all_reliable, twice), so on the half where that write was the off-half every
        # bulb is sitting at near-black with a just-refreshed _last_t — and the incoming scene's
        # first frames are unforced, so the cap drops them and the stage stays black for the rest
        # of MIN_SEND_S plus however long it takes a surviving packet to get through. That is the
        # "sizable everything-off moment when the old scene comes back" from the 2026-09-07 report.
        # Only on the way OUT of strobe, so nothing else changes.
        if self.current == "strobe" and name != "strobe" and self.real is not None:
            self.real.clear_rate_cap()      # (None: a bulbs-only Simulate has no real driver)
        self.current = name
        # Mic Light is gated on the Off scene, and its loop parks at MIC_IDLE_POLL_S (0.5s) when
        # it has nothing to watch. Waking it here is what makes leaving Off re-arm instantly
        # instead of half a second later — half a second is a whole sung word.
        self._mic_wake.set()
        # A singer is quieter in a Dim moment, and the band usually is too, so every mic light
        # opens at half its threshold there (2026-10-01 request). Set here, the one place the
        # scene changes, so a manual Dim and Auto Dim's park behave the same.
        try:
            self.audio_tempo.set_mic_threshold_scale(
                self.MIC_DIM_THRESH_SCALE if name == "dim" else 1.0)
        except AttributeError:
            pass        # bare test engines without a detector
        # Off used to force pulse_enabled off (and persist that) here, on the theory that Beat
        # Light flashing on a dark stage makes no sense. Removed 2026-09 (user request): the ONLY
        # way to disable Beat Light is now the explicit toggle — picking Off no longer touches
        # pulse_enabled at all, so the operator's preference always sticks until they change it
        # themselves. This doesn't bring back flashing-on-a-dark-stage: PULSE_MUTE_SCENES (which
        # includes "off") already independently suppresses the actual flash at every real firing
        # site, regardless of pulse_enabled — so Beat Light simply stays silently armed while
        # parked on Off and resumes flashing the moment a non-muted scene is picked, with no
        # re-toggle needed. (This block used to also carry a same-session fix gating it on
        # whether this was a genuine transition into Off, to stop a redundant /scene/off from
        # re-disabling+re-saving Beat Light — moot now that the whole block is gone.)
        # for the diag/pulse_fallback logic it originally served.)
        # Strip transition softness: the abrupt all-at-once scenes ease their strips over ~0.5s
        # (the flush loop ramps toward the buffer); everything else snaps. Hold/preview also snaps
        # so the held-color preview lands instantly. Set before the scene branches so the very first
        # frames of the new scene fade in from what the strip was already showing.
        self._strip_slew_s = self._scene_slew_s(name, instant)
        # Every scene switch (hold/preview excepted) opens the ENTRY fade window: the flush loop
        # eases strips from what they physically show into the new scene, regardless of the scene's
        # steady-state slew above. This is what keeps Off→Checkers / Disco→Checkers (slew 0) and
        # scene→Off soft without smearing their steady state.
        # Strobe re-triggers every half-beat right out of the gate, so the 0.5s entry window above
        # would ease several of its earliest on/off toggles instead of snapping them — reads as a
        # "glitchy" strobe for about a second before it settles, worst at ultra speed where several
        # toggles land inside that window. Strobe wants the same instant, all-at-once cut as Off
        # (its steady-state slew is already 0 via SLEW_SCENES exclusion); just skip the entry fade too.
        # Off itself also skips the entry fade (2026-08-27 user request: Off should cut the strips
        # dark instantly, exactly like All, not spend STRIP_ENTRY_FADE_S/2s easing down to black).
        # Chase and Sparkle skip it too (2026-09 user request: both scenes' own twinkle/chase
        # machinery already eases things in on its own terms — this generic 2s window on top of
        # that just read as an unwanted slow "rollout" before the real animation kicked in).
        # Fireworks joined them 2026-09-16, for the same reason and after the same report. Its
        # comet now takes the old scene out positionally (_fireworks_strips holds each segment's
        # previous colour until its own head-arrival time), and this window fights that directly:
        # the flush loop eases EVERY segment toward its target with a 2.0s time constant, so the
        # comet's sharp prev->black edge is smeared across two seconds and the whole strip reads
        # as one slow fade instead of a wipe -- exactly the "Fireworks still seems to have some
        # kind of fade out, I dont see the commet taking out the next scene as it goes" report
        # that survived the wipe landing. Note the wipe measured CLEAN in --sim while the rig
        # looked wrong, because /state's strip_colors publishes _strip_buf, which is upstream of
        # this ease; see the entry-window check in hil/test_entry_fades.py.
        # The authored and location entries (Checkers, Split, Front/Back/...) joined them
        # 2026-09-23 for exactly the Fireworks reason: each strip WIPES into the new scene, and a
        # 2s ease smears the wipe's front into a crossfade ("they only roll out for a few seconds
        # and then blend into the scene").
        # Split stays off it after moving to the bloom gate (2026-10-07): the ease is what made
        # its strips "blend into the scene" mid-rollout (see hil/test_strip_wipe_entry.py).
        self._strip_entry_until = (0.0 if (instant or name in ("strobe", "off", "chase", "sparkle",
                                                               "fireworks", "split", "lightsabers",
                                                               "siren", "stars",
                                                               "hollywood")
                                           or name in self.AUTHORED_REVEAL_SCENES)
                                    else time.monotonic() + self.STRIP_ENTRY_FADE_S)
        # Mirror/Subdivide ease in from a DIMMED version of the leftover color, not full black —
        # see STRIP_ENTRY_FROM_BLACK's comment for why a flat leftover color needed dimming down
        # in the first place (per-segment hue variance needs to show through immediately, not
        # resolve late). Full black read as "the strip briefly goes dark before the rollout
        # kicks in" (user report 2026-08-26) even though the ripple underneath was already
        # running fine — DIM_FRAC keeps just enough residual brightness that the ease-in never
        # reads as a blackout while still leaving plenty of headroom for the variance to pop.
        # (Not deleting the entry — _slew_toward snaps instead of easing when an ip has no entry
        # at all — only this entry's STARTING value changes; steady state is untouched.)
        # Root cause found 2026-08-26: this used to write the dimmed value straight into
        # _strip_wire — the flush loop's OWN "currently displayed" state — synchronously, with no
        # easing at all; the very next ~25ms flush tick streamed it to real hardware as an instant
        # snap ("phase 1" of the reported 3-phase glitch), before anything about this scene switch
        # had actually eased. _strip_dim_until/_strip_dim_target instead record a short-lived
        # target that _slew_toward eases wire toward over STRIP_DIM_EASE_S (quick, but not an
        # instant cut) before the normal, much longer STRIP_ENTRY_FADE_S rise-back-up takes over
        # exactly where the dim-ease left off.
        if name in self.STRIP_ENTRY_FROM_BLACK and not instant:
            DIM_FRAC = 0.15
            self._strip_dim_until = time.monotonic() + self.STRIP_DIM_EASE_S
            self._strip_dim_target = {
                ip: [(wr * DIM_FRAC, wg * DIM_FRAC, wb * DIM_FRAC) for (wr, wg, wb) in wire]
                for ip, wire in self._strip_wire.items()
            }
            self._strip_dim_frac = DIM_FRAC
        else:
            self._strip_dim_until = 0.0
            self._strip_dim_frac = 0.0
        # Hand the same three transition scalars to the workers. They're engine-wide, so this is
        # one small write per attached strip at scene-switch time, not per frame. The workers
        # derive the dim ease's target from their own displayed colors (see _STRIP_CTL_N) —
        # _strip_wire above is the in-process path's copy of that same state.
        if self._strip_bus is not None:
            self._strip_bus.set_ctl_all(slew_s=self._strip_slew_s,
                                        entry_until=self._strip_entry_until,
                                        dim_until=self._strip_dim_until,
                                        dim_frac=self._strip_dim_frac)
        # Spatial reveal gate (dissolve/bloom/converge) for the SCENE_ENTRY scenes. Always cleared
        # first so a mid-entry scene change can't leave a stale gate suppressing the new scene.
        self._entry_gate = None
        gate_kind = self.SCENE_ENTRY.get(name)
        # Does this scene's reveal gate (if any) also stagger strip segments, or leave them
        # always-live? See SCENE_ROLLOUT's "gate_strips" comment / _gateable_slots.
        self._gate_strips_flag = self.SCENE_ROLLOUT.get(name, {}).get("gate_strips", False)
        if gate_kind and not instant and self._n_slots() > 1:
            self._entry_gate = self._build_entry_gate(gate_kind)
        # Colour drift holds still while the new scene rolls out (see _drift_loop). Otherwise the
        # hue wanders ~40 degrees during a 6-beat entry: an authored entry paints the colour it
        # started with, and the first step after it snapped every light to the drifted one.
        self._rollout_until = self._rollout_end(name, instant)
        if handoff and name in self.SELF_REVEAL_SCENES:
            # No entry gate to read a deadline off — the scene's own reveal is the deadline.
            # Derived from the SAME expression the scene uses for its blast interval, so the two
            # cannot disagree about how long the wipe can take. The scene cuts this short as soon
            # as the wipe is genuinely done, so the ceiling only bites if a strip never finishes.
            spread_s = max(0.05, self.tap.beat_seconds
                           * self.SPEED_EXPLODE[self.scene_speeds.get(name, 1)])
            self._outgoing_deadline = (time.monotonic()
                                       + self.SELF_REVEAL_HANDOFF_MULT * spread_s)
        elif handoff and name in self.AUTHORED_REVEAL_SCENES:
            # Also no entry gate, and no computable schedule either: an authored cascade picks
            # its track inside the scene thread. AUTHORED_HANDOFF_BEATS is a ceiling the rollout
            # cannot exceed; the entry calls _end_outgoing_window() when it actually finishes.
            self._outgoing_deadline = (time.monotonic()
                                       + self.AUTHORED_HANDOFF_BEATS * self.tap.beat_seconds)
        elif handoff:
            # Root cause found 2026-08-26: OUTGOING_MAX_S (3.0s) could cut the outgoing thread
            # off BEFORE the entry gate's own "until" deadline on a strip-heavy rig — _n_slots()
            # counts every strip segment, so _cascade_plan's budget (up to CASCADE_BUDGET_MAX=6
            # beats) routinely computes a gate["until"] past 3 real seconds (6 beats is already
            # 3.6s+ at 100bpm, more at slower tempo). Once the outgoing thread hit that artificial
            # 3s cap and stopped, but the incoming scene's reveal gate hadn't finished yet, NEITHER
            # thread wrote the not-yet-revealed slots for the rest of the gate window — a real
            # dead zone, not just a brief flicker. Comet strips land at the far end of bloom/
            # converge reveal order by construction (_strip_coords places segments marching
            # outward, i.e. away from center), so they were the slots most likely to fall in that
            # gap — explaining both "Sparkle's strips never light" and "Mirror still goes dark
            # before rollout" as the SAME bug. gate["until"] is already bounded by
            # CASCADE_BUDGET_MAX in beats, so no separate wall-clock cap is needed here.
            self._outgoing_deadline = self._entry_gate["until"]
        # phase_origin is intentionally left untouched here — it's the tap-tempo beat
        # clock, not a property of the scene. Resetting it on every switch used to
        # decouple the show from the tapped groove each time you changed scenes.
        # A colour that rode in on this scene tap (/scene/<name>?r=&g=&b=, see the handler) is
        # meant for the NEW scene only: the old one finishes its rollout in its own colour without
        # ever rendering a frame of the new one (2026-10-08: "Scene 1 with Color 1 is unaffected
        # ... until the bloom overcomes it with scene 2 with color 2"). Staged HERE, not earlier:
        # until _outgoing_deadline is set just above, the old thread is still fully current
        # (_gen has not moved yet) and _outgoing_active() is False, so it reads the shared
        # live_color -- and the stop/join between the top of this method and here is 30-500ms
        # on the Pi. Staging it at the top painted the old scene in the new colour for that long
        # (Aurora -> Mirror, and Checkers on a flip). flow=False: no flow-in or wash, which would
        # only target the old scene; the switch below resets that state anyway.
        # `color` is (r, g, b, is_white), carried by the call rather than a shared slot, so no
        # other switch in between (Auto Dim, Auto Scene) can take it or drop it.
        if color is not None:
            self._update_staged_color(*color[:3], is_white=color[3], flow=False)
        self._color_dirty = False   # don't let a pending flow-in leak into the new scene
        self._color_wash = None     # ...nor a colour wash the old scene was running
        self._active_indices = []   # cleared until a location thread publishes its zone
        r, g, b = self.staged_color

        # Restore per-scene drift
        saved_drift = self.scene_drifts.get(name, 0.5)
        self.drift_amount = saved_drift
        self.live_color = self.staged_color
        # ...and drop the mid-scene color-reapply ease along with it (2026-09-07). The reset
        # above already put live_color back on the chosen swatch, but _live_color_eased would
        # keep interpolating from _prev_live — the DRIFTED color captured at the last /color
        # POST — for up to COLOR_REAPPLY_FADE_S, so the incoming scene still opened on the
        # drifted hue and only slid to the chosen one afterwards ("the new scene is based on
        # the drifted color instead of the chosen one"). That ease exists to melt a swatch
        # press into a scene that is already running; across a scene change there is nothing
        # to melt from, so it should be a straight passthrough from the very first frame.
        # Note the outgoing scene is unaffected: a soft handoff froze its own color into
        # _outgoing_live_color further up, before any of this ran.
        self._prev_live = None
        self._color_changed_at = None
        if saved_drift > 0:
            self._restart_drift()
        else:
            self._stop_drift()

        # ── Static scenes ──────────────────────────────────────────────────
        if name == "off":
            # Every scene name MUST have a branch here. The old "blackout" alias had none, so
            # set_scene("blackout") set self.current, nothing repainted, and the stage froze on
            # the previous scene's last frame (colorful, not dark) instead of going dark. The
            # alias is gone now — one name per scene — but the hazard is structural, so a name
            # added above without a branch here fails the same silent way.
            self._set_all_reliable(0, 0, 0, on=False, blocking=False)  # holds _scene_lock
        elif name == "all":
            r, g, b = self._all_rgb((r, g, b))
            self._set_all_reliable(r, g, b, blocking=False)             # holds _scene_lock
            def _all_thread():
                while not self._tls.stop.is_set() and self._is_current():
                    self._repaint_or_sweep(list(range(self._n())),
                                           lambda: self._set_all(*self._all_rgb(self.live_color)),
                                           step_mult=0.125)
                    # Poll every source frame (target_fps), same cadence Rainbow/Ocean/etc use for
                    # their smooth color updates — not the beat grid. Beat-quantized waiting (even
                    # at 1/8 beat) still added up to tens/hundreds of ms of dead latency before a
                    # pending color change (_color_dirty) was even noticed, which swamped the wash
                    # speedup below. Frame-rate polling picks it up within ~1 frame (~25-40ms).
                    self._tls.stop.wait(self._frame_wait_dt())
            self._start(_all_thread)
        elif name in ("stage", "audience"):
            # Stage lights both stage rows; Audience / Background (2026-10-12) light just their
            # row(s) -- 1 or 2 depending on the map, and none at all (everything rests dim) on a
            # map without that row. Everything else drops to the LOCATION_REST_MIN floor.
            zone_of = {"stage": self._stage_zone,
                       "audience": lambda: self._slot_zone(SLOT_AUDIENCE)}[name]
            def _mid_thread():
                self._stop_drift()   # cascade owns the zone; drift would snap it all on at once
                mid = zone_of()
                self._active_indices = mid
                r2, g2, b2 = self.staged_color
                # Entry pace is fixed at Slow (not read from scene_speeds) — see
                # _rollout_step_beats's comment.
                spd = 0
                lo, hi = 0, len(mid) - 1
                outside_in = []
                while lo <= hi:
                    outside_in.append(mid[lo])
                    if lo != hi:
                        outside_in.append(mid[hi])
                    lo += 1; hi -= 1
                if not self._location_entry(outside_in, r2, g2, b2, self.SPEED_LOCATION[spd] * 2):
                    return
                if self.drift_amount > 0:
                    self._restart_drift()
                while not self._tls.stop.is_set() and self._is_current():
                    self._next_beat_wait(self.tap.beat_seconds)
                    if self._tls.stop.is_set():
                        return
                    self._repaint_or_sweep(mid, lambda: self._set_indices(mid, *self.live_color),
                                           order=outside_in)
            self._start(_mid_thread)
        elif name == "everywhereallatonce":
            EVERYWHERE_FLASH_S = 0.1   # halved with SPEED_EVERYWHERE: Ultra now holds 0.125s at 120bpm, so 0.2 would outlast the hold. Each switch snaps to a full-bright highlight, then eases to the live color
            def _everywhere_thread():
                if self._back():
                    CYCLE = ['left', 'right', 'front', 'back', 'center',
                             'right', 'left', 'back', 'front', 'center']
                else:
                    # Single row: front and back are the same lights — skip back.
                    CYCLE = ['left', 'right', 'front', 'center',
                             'right', 'left', 'front', 'center']

                def _dim_of(rgb):
                    # Same rest-floor scale as _rest_dim_rgb, but applied to a GIVEN color instead
                    # of the current (possibly since-drifted) live_color — used to dim a side down
                    # to the floor while freezing the hue it actually held while lit.
                    level = self.LOCATION_REST_MIN
                    r, g, b = rgb
                    return int(r * level), int(g * level), int(b * level)

                def get_indices(loc):
                    if loc == 'front':
                        return self._live(self._front()) or self._live(self._back()) or self._front()
                    if loc == 'back':
                        return self._live(self._back()) or self._live(self._front()) or self._front()
                    if loc == 'left':
                        return self._live(self._left()) or self._live(self._right()) or self._left()
                    if loc == 'right':
                        return self._live(self._right()) or self._live(self._left()) or self._right()
                    if loc == 'center':
                        return self._live(self._center()) or self._center()
                    return self._mid()

                seq_idx = 0
                cur_loc = CYCLE[seq_idx % len(CYCLE)]
                seq_idx += 1
                self._everywhere_loc = cur_loc      # the moving heads aim at the lit zone
                cur_set = set(get_indices(cur_loc))
                rv, gv, bv = self.live_color
                dr, dg, db = self._rest_dim_rgb(1.0)   # dark side sits at a dim floor, not truly off
                fr, fg, fb = self._highlight_color(rv, gv, bv)[:3]   # flash peak for the switch-on moment
                switch_t0 = time.time()
                # Double-write on/off so a dropped UDP packet can't leave a bulb
                # stuck in the wrong zone (cf. all/strobe via _set_all_reliable).
                for _ in range(2):
                    for i in cur_set:
                        self._set_cell(i, fr, fg, fb, force=True)
                    for i in range(self._n()):
                        if i not in cur_set:
                            self._set_cell(i, dr, dg, db, bool(dr or dg or db), force=True)

                # Phase-locked to the shared beat grid via _beat_index (same idiom Checkers/Disco
                # use) instead of a fresh wall-clock deadline computed each cycle — a live tempo
                # change now takes effect immediately (not just at the next switch), and switches
                # stay in sync with other on-beat scenes/taps instead of drifting from whenever
                # this scene happened to start.
                spd = self.scene_speeds.get('everywhereallatonce', 2)
                last_tick = self._beat_index(max(0.05, self.tap.beat_seconds * self.SPEED_EVERYWHERE[spd]))
                while not self._tls.stop.is_set() and self._is_current():
                    spd = self.scene_speeds.get('everywhereallatonce', 2)
                    interval = max(0.05, self.tap.beat_seconds * self.SPEED_EVERYWHERE[spd])
                    tick = self._beat_index(interval)

                    # Hold current location at the color captured when it flashed on (rv, gv, bv,
                    # set at the switch below) — locked for the whole hold, NOT re-sampled from
                    # live_color each frame, so a side reads as one deliberate color chosen at its
                    # flash instead of continuously drifting like Rainbow. The first
                    # EVERYWHERE_FLASH_S after a switch eases from the highlight flash down to
                    # that locked color (smoothstep) instead of snapping straight to it.
                    since = time.time() - switch_t0
                    if since < EVERYWHERE_FLASH_S:
                        e = since / EVERYWHERE_FLASH_S
                        e = e * e * (3 - 2 * e)
                        pr = int(fr + (rv - fr) * e)
                        pg = int(fg + (gv - fg) * e)
                        pb = int(fb + (bv - fb) * e)
                    else:
                        pr, pg, pb = rv, gv, bv
                    for i in cur_set:
                        self._set_cell(i, pr, pg, pb)

                    if tick == last_tick:
                        self._tls.stop.wait(self._frame_wait_dt(interval))
                        continue
                    last_tick = tick
                    self._beat_edge(interval)

                    # Switch: advance to next step in cycle
                    cur_loc = CYCLE[seq_idx % len(CYCLE)]
                    seq_idx += 1
                    self._everywhere_loc = cur_loc
                    next_set = set(get_indices(cur_loc))
                    off_set = cur_set - next_set
                    # The outgoing side dims down to the floor at the SAME hue it just held (not a
                    # fresh live_color sample) — only the newly-lit side actually gets recolored.
                    dr, dg, db = _dim_of((rv, gv, bv))
                    rv, gv, bv = self.live_color
                    fr, fg, fb = self._highlight_color(rv, gv, bv)[:3]
                    switch_t0 = time.time()
                    # Double-write the on/off frame so a dropped packet can't strand a
                    # bulb in the old zone (cf. all/strobe via _set_all_reliable).
                    for _ in range(2):
                        for i in next_set:
                            self._set_cell(i, fr, fg, fb, force=True)
                        for i in off_set:
                            self._set_cell(i, dr, dg, db, bool(dr or dg or db), force=True)

                    cur_set = next_set
            self._start(_everywhere_thread)

        # ── Animated scenes ────────────────────────────────────────────────
        elif name == "split":
            self._start(lambda: self._split_loop(r, g, b))
        elif name == "rainbow":
            self._start(lambda: self._rainbow_loop(r, g, b))
        elif name == "checkers":
            self._start(lambda: self._checkers_loop(r, g, b))
        elif name == "ocean":
            def _ocean_thread():
                front = self._front()
                back  = self._back() or self._front()
                # 2026-09-13: HUE_SPREAD (0.10) used to add a ±0.05 hue nudge multiplied by the
                # wave height itself. It moved colour, but locked to the brightness crest, so
                # colour and light peaked together and the scene read as one thing moving — the
                # exact coupling the colour-ripple ask rejected. ocean_hue_ripple replaces it with
                # a field on its own clock, and the constant is gone because nothing else used it.
                # Measured on the sim before removing it: colour/brightness correlation was +0.48
                # with both terms in. The per-column `spread` below is a different thing and stays.
                DIM_BASE   = 0.45   # minimum brightness fraction — the wave's trough (scales with the min thumb)
                                    # Raised 0.30 -> 0.45 on 2026-09-10 ("Ocean gets too dark"). The
                                    # ceiling stays 1.0, so the wave keeps its shape and simply sits
                                    # higher; only the swing narrows.
                MAX_V      = 1.0    # ceiling — full brightness (the max fader caps it if you want less)
                swing = MAX_V - DIM_BASE

                strip_slots = {s for dev in self._strip_indices for s in self._dev_slot_list(dev)}
                # Strip brightness (only) gets a short EMA — the wave itself is smooth in time, but
                # the ocean thread's ~24fps writes land against the strip flush loop's independent
                # 40Hz sample, and the strip's much wider dynamic range (5%..100%, vs bulbs' 30%..100%
                # band) makes any producer/consumer beat between those two rates read as an abrupt
                # brightness jump — "glitchy like a strobe" on the wide-swing strip trace, not seen on
                # bulbs. Settles to the target in ~STRIP_BRI_TAU seconds; hue/color is untouched.
                STRIP_BRI_TAU = 0.18
                # Bulbs get the same treatment now, with a shorter tau (2026-09-07). They were
                # left raw originally because the producer/consumer beat that motivated the strip
                # EMA doesn't apply to them — but "sudden and glitchy" is also just what a raw
                # multi-sine sum looks like when Speed drives it fast, and a bulb's own 20Hz send
                # cap decimates that into visible steps. Kept well under the strip's tau so the
                # wave still arrives on the bulbs promptly; this rounds the corners off the peaks
                # rather than slowing the swell down.
                BULB_BRI_TAU = 0.09
                _v_ema = {}

                # Ocean-only strip floor: the shared STRIP_REF_MIN (1%, see _bri_apply) is every
                # other strip scene's trough too, so raising it globally would brighten Chase/
                # Sparkle/Fireworks' dark ends as a side effect. Instead the wave's OWN authored
                # low end is lifted before it ever reaches _bri_apply's window — troughs on a
                # strip now bottom out around 30% instead of 1%, same as the bulb DIM_BASE floor,
                # nothing else about the strip brightness pipeline changes (2026-07-16 request).
                OCEAN_STRIP_MIN = 0.45

                def _slot_v(slot, hh, dt=0.0):
                    """Brightness fraction fed to the hsv value for one slot at wave height hh.
                    Bulbs ride the 30% floor band (DIM_BASE..MAX_V, unchanged); STRIP slots author
                    OCEAN_STRIP_MIN..1 (gentle gamma) so their troughs breathe down to ~30% instead
                    of true black — the wave still rolls through them at the same phase (extent),
                    only the per-type floor differs."""
                    w = 0.5 + 0.5 * hh
                    if slot in strip_slots:
                        # Gamma dropped 1.4 -> 1.0 on 2026-09-10, part of "Ocean gets too dark":
                        # the exponent pulled the whole MIDDLE of the wave down (a wave-neutral
                        # slot rendered at 0.56 on a strip against 0.65 on a bulb), so strips read
                        # darker than bulbs everywhere except the crests. Linear now matches them.
                        target = OCEAN_STRIP_MIN + (1.0 - OCEAN_STRIP_MIN) * w
                        tau = STRIP_BRI_TAU
                    else:
                        target = DIM_BASE + swing * w
                        tau = BULB_BRI_TAU
                    prev = _v_ema.get(slot, target)
                    alpha = min(1.0, (dt / tau) * 3.0) if dt > 0 else 1.0
                    v = prev + (target - prev) * alpha
                    _v_ema[slot] = v
                    return v

                # How much of the CHOP (the two faster components in _wave) survives, per Speed
                # button. Added 2026-09-07: "Ocean's brightness dynamics feel sudden and glitchy,
                # especially at higher speeds like fast and ultra." The whole wave field is
                # advanced by dt/beat_s, so Speed scales every component's TEMPORAL frequency
                # together — at Ultra (SPEED_BEATS 1.0) the 1.05-cycle component alone swings a
                # slot through the full 30%->100% band about 2-3 times a second, and summing three
                # sines makes those peaks steeper than any one sine's. That is genuinely sudden
                # rather than a rendering artifact: bulbs are capped at 20 packets/sec each
                # (GoveeDriver.MIN_SEND_S), so lowering the frame rate would only decimate the
                # same fast wave further, not calm it. Rolling the chop off instead keeps Ultra a
                # fast SWELL — the fundamental still travels at full speed, it just stops carrying
                # sharp ripple on top.
                WAVE_CHOP = [1.0, 1.0, 0.55, 0.30]   # slow, med, fast, ultra

                def _wave(x, t, chop=1.0):
                    # Three traveling components at different wavelength/speed/amplitude, summed —
                    # reads as real chop riding a slow swell instead of one metronomic sine pulse.
                    # Coefficients are all multiples of 0.05 so t can wrap every 20.0 with zero
                    # phase discontinuity. At chop 1.0 the amplitudes sum to 1.0, so the result is
                    # in [-1, 1] and the full 30%->100% band is used, exactly as before.
                    #
                    # `chop` scales the two faster components WITHOUT renormalizing, and that is
                    # deliberate. Renormalizing (the first attempt at this) restored the fundamental
                    # to full swing, which put the peak slope straight back where it started —
                    # measured 4.23 -> 3.96 per wave-unit, a 6% improvement for a completely
                    # rebuilt waveform. Letting the total amplitude fall is what actually calms the
                    # dynamics: the sum stays centred on 0, so the brightness band compresses
                    # symmetrically about its midpoint rather than skewing dark or bright, and the
                    # swell keeps travelling at full Speed — it just stops slamming the whole
                    # 30%->100% range 2-3 times a second.
                    h  = 0.55 * math.sin(2 * math.pi * (1.0 * x - 0.60 * t))
                    h += 0.30 * chop * math.sin(2 * math.pi * (1.8 * x - 1.05 * t) + 1.7)
                    h += 0.15 * chop * math.sin(2 * math.pi * (3.1 * x - 0.35 * t) + 4.1)
                    return h

                # Dark patches (module-level ocean_dark_*): sampled at each slot's real (x, y),
                # never its row, so a patch runs continuously down a vertical strip. The multiplier
                # lands AFTER _slot_v's floor/EMA — that floor is what keeps the swell off black,
                # and a patch has to be able to reach black. Built once: the rig can't change
                # shape mid-scene.
                dark_xy = [self._cell_slot(s_) for s_ in range(self._n_slots())]
                _fx0, _fy0, _fx1, _fy1, _d, _s = self._field_extents()
                dark_ext = (_fx0, _fy0, _fx1, _fy1)
                dark_n = max(2, int(round(len(dark_xy) / float(OCEAN_DARK_SLOTS_PER_PATCH))))

                # Each light's patch radius is scaled to its own size (_slot_scale): a 12-segment
                # strip sees a patch ~9 segments across where a 42-segment one sees ~30.
                dark_r = [OCEAN_DARK_RADIUS * self._slot_scale(s_) for s_ in range(len(dark_xy))]

                dark_margin = max(dark_r) if dark_r else OCEAN_DARK_RADIUS

                def _dark_field(dark_t):
                    cs = ocean_dark_centres(dark_t, dark_ext, dark_n, dark_margin)
                    return [ocean_dark_mask(x_, y_, cs, r_)
                            for (x_, y_), r_ in zip(dark_xy, dark_r)]

                # Strip segments are ordinary render slots with real (x, y) coords, so they flow
                # through the same wave field as bulbs — no separate strip render path. Razer
                # streaming made per-segment repaint free (the old 4-block hack is gone).
                if self._multi_row():
                    # A rolling wave along the depth axis: each row samples _wave at its own depth
                    # position, so a crest visibly travels from the back row to the front (and a strip
                    # mounted along that axis continues the same wavefront through its segments).
                    def _depth_frame_slots(rv, gv, bv, t, umap, dt=0.0, chop=1.0,
                                           hue_t=0.0, ripple=0.0, dark=None):
                        h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
                        sr = self._rows_slots()
                        out = {}
                        for ri, row in enumerate(sr):
                            x = ri / max(len(sr) - 1, 1)
                            hh = _wave(x, t, chop)
                            for slot in row:
                                # BRIGHTNESS still rides the depth axis (x = this row's depth):
                                # that is the swell, and rows are the right unit for it. COLOUR
                                # rides its own field at the slot's real stage position (umap),
                                # NOT its rank in the row — see ocean_hue_at for why rank broke
                                # the strips. The two fields stay decoupled, which was always the
                                # point; they are now decoupled in space as well as in time.
                                wh, ws, wv = self._wash_hsv(slot, h, s, v)
                                hue = ocean_hue_at(wh, umap[slot], ripple, hue_t)
                                vv = wv * _slot_v(slot, hh, dt) * (dark[slot] if dark else 1.0)
                                r2, g2, b2 = colorsys.hsv_to_rgb(hue, ws, vv)
                                out[slot] = (int(r2 * 255), int(g2 * 255), int(b2 * 255))
                        return out

                    # Entry: the generic converge reveal gate ("from the sides in", SCENE_ENTRY)
                    # replaces the old rows-outside-in tier cascade — the loop below paints every
                    # slot every frame and the gate holds each one until the reveal reaches it.
                    wave_t = 0.0
                    hue_t = 0.0
                    dark_t = 0.0
                    umap = self._field_u_map()   # once: the rig's shape can't change mid-scene
                    prev_t = time.time()
                    while not self._tls.stop.is_set() and self._is_current():
                        now = time.time()
                        dt = now - prev_t
                        speed = self.scene_speeds.get('ocean', 1)
                        beat_s = self.tap.beat_seconds * self.SPEED_BEATS[speed]
                        wave_t = (wave_t + dt / beat_s) % 20.0
                        # Second, slower clock for the colour field — see OCEAN_HUE_TIME_SCALE.
                        hue_t = (hue_t + dt / (beat_s * OCEAN_HUE_TIME_SCALE)) % 20.0
                        dark_t = (dark_t + dt / (beat_s * OCEAN_DARK_TIME_SCALE)) % 20.0
                        prev_t = now
                        rv, gv, bv = self._live_color_eased()
                        ripple = ocean_ripple_span(self.drift_amount)
                        self._paint_field(_depth_frame_slots(rv, gv, bv, wave_t, umap, dt,
                                                             WAVE_CHOP[speed], hue_t, ripple,
                                                             _dark_field(dark_t)))
                        self._tls.stop.wait(self._frame_wait_dt())
                    return

                # 1–2 rows: back and front sample the same wave field at two fixed depth positions,
                # so they still "trade" brightness as the wave passes through, but with the organic
                # multi-component shape above instead of a fixed quarter-cycle sine offset.
                X_BACK, X_FRONT = 0.15, 0.85

                def _row_colors(row, x_row, t, umap, rv, gv, bv, dt=0.0, chop=1.0,
                                hue_t=0.0, ripple=0.0, dark=None):
                    h, s, v = colorsys.rgb_to_hsv(rv / 255, gv / 255, bv / 255)
                    n_r = max(len(row) - 1, 1)
                    out = {}
                    for si, slot in enumerate(row):
                        # Small per-slot spatial jitter breaks up synchronized pulsing. Rank is
                        # fine HERE — it only dithers the brightness sample by ±0.04 of a
                        # wavelength, so a rank shift is invisible. Colour is a different matter:
                        # it reads the slot's real position (umap), see the multi-row path above.
                        stagger = (si / n_r - 0.5) * 0.08
                        hh = _wave(x_row + stagger, t, chop)
                        wh, ws, wv = self._wash_hsv(slot, h, s, v)
                        hue = ocean_hue_at(wh, umap[slot], ripple, hue_t)
                        vv = wv * _slot_v(slot, hh, dt) * (dark[slot] if dark else 1.0)
                        r2, g2, b2 = colorsys.hsv_to_rgb(hue, ws, vv)
                        out[slot] = (int(r2 * 255), int(g2 * 255), int(b2 * 255))
                    return out

                sr = self._rows_slots()
                front_slots = sr[-1] if sr else []
                # A genuine second row exists only when len(sr) >= 2 — a 1-row rig must NOT fall
                # back to re-using front_slots here: that used to sample the SAME slots twice per
                # tick (once at X_FRONT, once at X_BACK), each write clobbering the other's target
                # for that segment's per-slot EMA (_slot_v) — two out-of-phase wave samples racing
                # on the same LEDs read as fast, non-monotonic flicker instead of one coherent wave
                # (confirmed live via tcpdump: single-row strip segment brightness swinging up/down
                # by 50-160/255 counts between consecutive frames). None (not a slot-list fallback)
                # lets the loop below skip the back pass entirely for a 1-row rig.
                back_slots = sr[0] if len(sr) >= 2 else None

                # Entry: the generic converge reveal gate handles the both-ends-inward roll-out
                # (same look as the old tier cascade here, now shared via SCENE_ENTRY).
                wave_t = 0.0
                hue_t = 0.0
                dark_t = 0.0
                umap = self._field_u_map()   # once: the rig's shape can't change mid-scene
                prev_t = time.time()
                while not self._tls.stop.is_set() and self._is_current():
                    now = time.time()
                    dt = now - prev_t
                    speed = self.scene_speeds.get('ocean', 1)
                    beat_s = self.tap.beat_seconds * self.SPEED_BEATS[speed]
                    wave_t = (wave_t + dt / beat_s) % 20.0
                    # Second, slower clock for the colour field — see OCEAN_HUE_TIME_SCALE.
                    hue_t = (hue_t + dt / (beat_s * OCEAN_HUE_TIME_SCALE)) % 20.0
                    dark_t = (dark_t + dt / (beat_s * OCEAN_DARK_TIME_SCALE)) % 20.0
                    prev_t = now

                    rv, gv, bv = self._live_color_eased()
                    chop = WAVE_CHOP[speed]
                    ripple = ocean_ripple_span(self.drift_amount)
                    dark = _dark_field(dark_t)
                    paint = _row_colors(front_slots, X_FRONT, wave_t, umap, rv, gv, bv, dt, chop,
                                        hue_t, ripple, dark)
                    if back_slots is not None:
                        paint.update(_row_colors(back_slots, X_BACK, wave_t, umap, rv, gv, bv, dt, chop,
                                                 hue_t, ripple, dark))
                    self._paint_field(paint)
                    self._tls.stop.wait(self._frame_wait_dt())   # source frame rate (target_fps slider); driver has its own hardcoded rate cap
            self._start(_ocean_thread)
        elif name == "dim":
            self._start(lambda: self._dim_loop(r, g, b))
        elif name == "chase":
            self._start(lambda: self._chase_loop(r, g, b))
        elif name == "fireworks":
            self._start(lambda: self._fireworks_loop(r, g, b))
        elif name == "sparkle":
            self._start(lambda: self._sparkle_loop(r, g, b))
        elif name == "aurora":
            self._start(lambda: self._aurora_loop(r, g, b))
        elif name == "mirror":
            self._start(lambda: self._mirror_loop(r, g, b))
        elif name == "subdivide":
            self._start(lambda: self._subdivide_loop(r, g, b))
        elif name == "heartbeat":
            self._start(lambda: self._heartbeat_loop(r, g, b))
        elif name == "shift":
            self._start(lambda: self._shift_loop(r, g, b))
        elif name == "layers":
            self._start(lambda: self._layers_loop(r, g, b))
        elif name == "core":
            self._start(lambda: self._core_loop(r, g, b))
        elif name == "normie":
            self._start(lambda: self._normie_loop(r, g, b))
        elif name == "ghosts":
            self._start(lambda: self._ghosts_loop(r, g, b))
        elif name == "radar":
            self._start(lambda: self._radar_loop(r, g, b))
        elif name == "jellyfish":
            self._start(lambda: self._jellyfish_loop(r, g, b))
        elif name == "ripple":
            self._start(lambda: self._ripple_loop(r, g, b))
        elif name == "disco":
            self._start(lambda: self._disco_loop(r, g, b))
        elif name == "strobe":
            self._start(self._strobe_loop)
        elif name == "lightsabers":
            self._start(self._lightsabers_loop)
        elif name == "siren":
            self._start(self._siren_loop)
        elif name == "stars":
            self._start(self._stars_loop)
        elif name == "hollywood":
            self._start(self._hollywood_loop)
        elif name == "discoball":
            self._start(self._discoball_loop)

    def request_scene(self, name, instant=False, visual_instant=None, reason="?", color=None):
        if name == "pulse":    # see set_scene
            name = "dim"
        # ANY manual pick (not just Pulse/Off) buys a grace window against Auto Dim — holding
        # off both its own undim (see the Pulse/Off case in _exit_pulse_fallback) AND, via the
        # same timestamp, its ENTRY into Pulse in the first place (see _beat_pulse_loop's
        # entry condition). Without this, picking any other scene during a quiet room could get
        # yanked straight back to Pulse the moment quiet_since finished its ordinary debounce —
        # the operator just acted, and that is exactly as strong a signal as picking Pulse/Off
        # itself. Only a genuine manual pick counts (reason == "user"), not the dim machinery's
        # own internal request_scene("dim", ...).
        if reason == "user":
            self._manual_park_at = time.time()
        # `instant` controls ONLY whether this bypasses the beat-quantized switch-timer queue
        # below. `visual_instant` controls whether the landed scene snaps with no roll-out
        # (STRIP_ENTRY_FADE_S/PULSE_ENTRY_FADE_S/_crossfade_in/reveal gates all key off it inside
        # _set_scene_locked). They default to the same value so ordinary callers (hold/preview)
        # are unaffected, but Auto Dim's dim-enter/dim-exit calls need the queue bypass WITHOUT
        # forcing the visual snap — see _enter_pulse_fallback/_exit_pulse_fallback.
        if visual_instant is None:
            visual_instant = instant
        if instant or not self.beat_sync:
            self.set_scene(name, instant=visual_instant, reason=reason, color=color)
            return
        if self._switch_timer:
            self._switch_timer.cancel()
        self.pending_scene = name
        self.pending_reason = reason
        self.pending_color = color
        measure_s = self.tap.beat_seconds * 4
        elapsed = time.time() - self.phase_origin
        wait = measure_s - (elapsed % measure_s)
        self._switch_timer = threading.Timer(wait, self._apply_pending)
        self._switch_timer.daemon = True
        self._switch_timer.start()

    def _apply_pending(self):
        if self.pending_scene:
            self.set_scene(self.pending_scene, reason=getattr(self, "pending_reason", "?"),
                           color=self.pending_color)
            self.pending_color = None
            self.pending_scene = None

    # ── Auto mode (server-side shared cycler) ──────────────────────────────
    def set_auto(self, on):
        on = bool(on)
        if on and not self.auto_on:
            # Snap the change targets to "the next beat grid position + a full interval"
            # so the first auto change is a full interval away, landing on a beat.
            bi = self._beat_index(self.tap.beat_seconds)
            self._auto_window_next_beat = bi + self._auto_window_beats()
            self._auto_window_conf_sum = 0.0
            self._auto_window_conf_n = 0
            self._auto_first_decision = True
            self._auto_scene_history = []
            self._auto_color_history = []
            self._auto_current_group = None
        self.auto_on = on

    def note_user_activity(self):
        """Reset the auto-cycler's idle countdown whenever the user does something,
        so an auto change never lands a beat after a manual tweak. Auto effectively
        pauses while the user is active and resumes a full interval after they stop.
        A manual scene pick is this same "reset the window" case (see the auto-scene state
        machine's Manual Scene Override) — it does NOT touch the accumulated confidence's
        meaning, just starts a fresh window from now, so _auto_first_decision is untouched.
        No-op when auto is off (targets get snapped fresh in set_auto on enable)."""
        if not self.auto_on:
            return
        bi = self._beat_index(self.tap.beat_seconds)
        self._auto_window_next_beat = bi + self._auto_window_beats()
        self._auto_window_conf_sum = 0.0
        self._auto_window_conf_n = 0

    def note_tap_tempo_tap(self):
        """Called on EVERY /tap. Reschedules the "operator has stopped tapping" timer, pushing
        it back on each new tap — so it only ever fires AUTO_TAP_SETTLE_S after the operator's
        actual final tap, once the tempo grid has had a moment to steady rather than on their
        first, roughest guess. That firing is what used to happen synchronously on the first tap
        of a fresh sequence; see note_tap_tempo_start for what it does once it fires."""
        if self._tap_settle_timer:
            self._tap_settle_timer.cancel()
        t = threading.Timer(self.AUTO_TAP_SETTLE_S, self.note_tap_tempo_start)
        t.daemon = True
        self._tap_settle_timer = t
        t.start()

    def note_tap_tempo_start(self):
        """Fires AUTO_TAP_SETTLE_S after the operator's last tap (see note_tap_tempo_tap) — a
        strong operator signal that a real song is under way, now that the grid has steadied
        rather than on their very first, unreliable tap. Seeds the 16-bar confidence window at
        0.50 (the same benefit-of-the-doubt TapTempo itself gives a brand new tap window) instead
        of 0, and starts counting the window from THIS moment, per the auto-scene state
        machine's Tap Tempo Override. Sets _auto_first_decision False (this is normal mid-song
        operation, not a song start) — the CRAZY-outright branch is reserved for a real
        SONG_START. No-op when auto is off; the window is meaningless without Auto Scene
        running."""
        self._tap_settle_timer = None
        if not self.auto_on:
            return
        bi = self._beat_index(max(0.05, self.tap.beat_seconds))
        self._auto_window_next_beat = bi + self._auto_window_beats()
        self._auto_window_conf_sum = 0.5
        self._auto_window_conf_n = 1
        self._auto_first_decision = False

    def _auto_pick_color(self):
        idx, tries = 0, 0
        while True:
            idx = random.randrange(len(self.AUTO_COLORS))
            tries += 1
            if idx not in self._auto_color_history or tries >= 20:
                break
        self._auto_color_history.append(idx)
        if len(self._auto_color_history) > 3:
            self._auto_color_history.pop(0)
        r, g, b = self.AUTO_COLORS[idx]
        self._update_staged_color(r, g, b)
        self._apply_drift_to_scene(from_color_change=True)

    def set_auto_length(self, value):
        """Scene length: "1" | "2" | "4" | "song" (whole song). Restarts the window from now so the new length
        applies in full. False if not a length."""
        value = str(value)
        if value not in self.AUTO_LENGTHS:
            return False
        self.auto_length = value
        bi = self._beat_index(max(0.05, self.tap.beat_seconds))
        self._auto_window_next_beat = bi + self._auto_window_beats()
        return True

    def _mood_tick(self, bi, parked, held):
        """Scene length "Mood": change scene when the music's VIBE changes, not on a timer.

        Feeds the live levels to the Vibe measure (parts/21f_mood_vibe.py) every tick. When it
        commits a different band (DARK / STANDARD / CRAZY) the scene group follows, applied on
        the next bar line, and the stage then holds until the vibe changes again. The scene
        inside the group is picked the way Auto Scene always has (_auto_pick_scene). Nothing here
        fires while Auto Dim has the lights parked or a hold scene is pinned: the measure sleeps
        and, when that ends, adopts whatever band the music is in without a pick of its own (the
        un-dim already picked one)."""
        if self.auto_length != "mood":
            self._mood = None
            self._mood_pending = None
            self._mood_resync = True
            self._mood_seen = None
            return
        now = time.monotonic()
        dt = now - self._mood_t
        self._mood_t = now
        if parked or held:
            self._mood_pending = None
            self._mood_resync = True
            return
        at = self.audio_tempo
        floor = float(getattr(at, "sound_floor", 0) or 0)
        if self._mood is None:
            self._mood = Vibe(floor)
            self._mood_sense = MoodInputSense(floor)
            dt = 0.0
        v = self._mood
        # Kick/snare-only or a full mix? Worked out from the sound itself, no setting.
        self._mood_sense.floor = floor
        self.mood_hears = self._mood_sense.feed(float(at.level_raw), max(0.0, min(dt, 0.5)))
        v.input_hold_s = 1.0 if self.mood_hears == "drums" else 0.0
        v.floor = floor
        v.hold_s = 1.5 * max(0.05, self.tap.beat_seconds)      # "a beat or two"
        if not (0.0 < dt < 0.5):
            return                                            # first tick, or a long stall: skip it
        st = v.feed(float(at.level_raw), float(getattr(at, "kick_env", 0.0)), dt)
        self._mood_events = st.events
        if not st.warm or st.silent:
            return
        if self._mood_resync:
            self._mood_applied, self._mood_resync = st.band, False
            self._auto_current_group = st.band
            return
        if st.band != self._mood_seen:
            self._mood_seen, self._mood_since = st.band, bi
        self._mood_pending = st.band if st.band != self._mood_applied else None
        bar = bi // 4
        # A band must have stood for MOOD_MIN_AGE_BEATS before the stage follows it, so a vibe
        # passing THROUGH a middle band on its way (DARK -> STANDARD -> CRAZY on a hit) goes
        # straight to the end band instead of flashing two scenes a couple of seconds apart.
        if (self._mood_pending and bi % 4 == 0 and bar != self._mood_last_bar
                and bi - self._mood_since >= self.MOOD_MIN_AGE_BEATS):
            group = self._mood_pending
            self._mood_last_bar = bar
            self._mood_applied, self._mood_pending = group, None
            self._auto_current_group = group
            self._auto_pick_scene(group)
            self._auto_pick_color()
            self._auto_first_decision = False

    def _auto_window_beats(self):
        """Beats between Auto Scene picks: AUTO_WINDOW_BEATS x the Scene length (1/2/4).
        "Whole song" has no timed window at all: the boundary is pushed out of reach, so the only
        pick left is the one Auto Dim makes when the lights un-dim (_exit_pulse_fallback)."""
        mult = self.AUTO_LENGTHS.get(self.auto_length, 1)
        if mult == 0:
            return self.AUTO_SONG_WINDOW_BEATS
        return self.AUTO_WINDOW_BEATS * mult

    def _auto_choose_group(self):
        """Which scene GROUP the just-finished 16-bar window earns, per the auto-scene state
        machine spec: a low average confidence (PLL mostly unlocked) means DARK, a middling
        one means STANDARD, and a confidently-tracked window means CRAZY on the very first
        decision after a song start — but only a coin flip between STANDARD and CRAZY on every
        decision after that, so a confident song doesn't get stuck rotating CRAZY forever."""
        n = self._auto_window_conf_n
        avg = (self._auto_window_conf_sum / n) if n else 0.0
        if avg < self.AUTO_CONF_DARK_MAX:
            return "DARK"
        if avg < self.AUTO_CONF_NORMAL_MAX:
            return "STANDARD"
        if self._auto_first_decision:
            return "CRAZY"
        return random.choice(("STANDARD", "CRAZY"))

    def _auto_state_readout(self):
        """Compact snapshot of the 16-bar state machine for the UI's readout under Auto Tap's
        confidence %: the group the last window decision landed on (None before Auto Scene has
        ever decided), how far into the current window we are (1-indexed bar / total bars), and
        the running average confidence so far this window — the same average _auto_choose_group
        will judge against AUTO_CONF_DARK_MAX/AUTO_CONF_NORMAL_MAX at the next boundary.

        SILENCE pre-empts the normal readout while the room is silent: _auto_loop keeps rolling
        the window's beat targets forward the whole time it's silent, so the group/average below
        would otherwise just be a frozen leftover from the instant silence began, not a live
        number. Keyed on _auto_silent_active rather than _pulse_fallback_active so this still
        works with Auto Dim switched off — reported live 2026-08-25: with Auto Dim off, this kept
        showing a stale "DARK n/16" through a genuinely quiet room instead of SILENCE. There is
        deliberately no separate "NEW SONG" state here — coming back from any length of silence
        forces the group to STANDARD (see _exit_pulse_fallback and _beat_pulse_loop) exactly like a
        real STANDARD decision would, and behaves identically from here on (same scene pool, same
        _auto_first_decision-gated CRAZY-outright rule in _auto_choose_group); the only thing a
        resume does differently is already done by the time this reads _auto_current_group, so
        there's nothing distinct left to show the operator."""
        total_bars = 0 if self.auto_length in ("song", "mood") else self._auto_window_beats() // 4
        if self._auto_silent_active:
            return {
                "auto_group": "SILENCE",
                "auto_window_bar": 0,
                "auto_window_bars": total_bars,
                "auto_window_conf": 0.0,
            }
        bi = self._beat_index(max(0.05, self.tap.beat_seconds))
        start = self._auto_window_next_beat - self._auto_window_beats()
        bar = min(total_bars, max(0, int((bi - start) // 4)) + 1)
        n = self._auto_window_conf_n
        avg = (self._auto_window_conf_sum / n) if n else 0.0
        group = self._auto_current_group
        if group is None:
            # No real decision has landed yet this window (fresh boot / toggle-on / SONG_START).
            # Preview which tier the average is currently sitting in rather than showing nothing —
            # but CRAZY is a random bonus _auto_choose_group only grants at the actual boundary
            # (first-decision-outright, or a coin flip after that), so a live preview would flicker
            # between STANDARD and CRAZY every poll if it called that logic early. Collapse the top
            # tier to STANDARD here — CRAZY only ever appears once really earned at the boundary.
            # On a hand-tapped tempo there are no tiers at all — the pick is random across
            # every favourited scene — so previewing one would be a lie. Say so instead.
            group = ("RANDOM" if self.tempo_source != "audio"
                     else ("DARK" if avg < self.AUTO_CONF_DARK_MAX else "STANDARD"))
        return {
            "auto_group": group,
            "auto_window_bar": bar,
            "auto_window_bars": total_bars,
            "auto_window_conf": round(avg, 3),
        }

    def _favorite_pool(self, group):
        """SCENE_GROUPS[group] filtered down to favorited scenes. The `or` fallback is a
        defensive backstop only — _set_favorite refuses to empty a category — but random.
        randrange(0) would crash outright if that invariant were ever violated some other way.

        `group=None` means every group pooled together, which is what a hand-tapped tempo gets:
        with no audio there is no confidence to sort scenes by energy, so the pick is simply
        random across everything favorited. Pooling rather than picking a group first is
        deliberate — it weights the draw by how many scenes are favorited in each row, which is
        what "dependent on favorites" asks for."""
        names = (self.AUTO_SCENES if group is None else self.SCENE_GROUPS[group])
        # Auto Scene never picks Disco Ball while there is no disco ball set up.
        names = [s for s in names if s != "discoball" or self.disco_configured()] or list(names)
        return [s for s in names if s in self.favorite_scenes] or list(names)

    def all_favorites(self):
        """Every favorited scene, Hold row included: what /state publishes and the board shows."""
        return sorted(self.favorite_scenes | self.favorite_hold)

    # Which scenes to show for which lights ("favorite presets", 2026-12-31): four a row, picked from what each scene does
    # with bulbs, strips, swivels and big lasers. Everybody is taken to have some bulbs. KEEP IN SYNC with
    # native/shared/presets.cpp (hil/test_favorite_presets.py compares them).
    FAVORITE_PRESETS = {
        "bulbs": ("Bulbs", "ocean aurora ghosts sparkle  rainbow fireworks mirror subdivide  "
                           "disco checkers heartbeat core  strobe everywhereallatonce siren lightsabers"),
        "strips": ("Strips", "ocean jellyfish chase sparkle  rainbow fireworks layers subdivide  "
                             "ripple shift disco heartbeat  strobe everywhereallatonce siren lightsabers"),
        "swivels": ("Swivels", "ocean sparkle chase ghosts  mirror rainbow subdivide fireworks  "
                               "radar shift disco checkers  siren lightsabers everywhereallatonce discoball"),
        "lasers": ("Big lasers", "ocean aurora ghosts sparkle  fireworks rainbow mirror subdivide  "
                                 "heartbeat radar disco shift  siren lightsabers strobe everywhereallatonce"),
        "mixed": ("Mixed rig", "ocean aurora chase sparkle  rainbow mirror fireworks subdivide  "
                               "disco shift radar heartbeat  strobe everywhereallatonce siren lightsabers"),
    }

    def preset_scenes(self, preset):
        """The scenes of one preset. Disco Ball only with a ball set up; Strobe takes its place."""
        names = self.FAVORITE_PRESETS[preset][1].split()
        return [("strobe" if n == "discoball" and not self.disco_configured() else n) for n in names]

    def fitting_preset(self):
        """The preset for the lights on the Map: bulbs plus one other kind = that kind, two or more = Mixed rig."""
        dmx, kinds = dmx_output(), set()
        for i, a in enumerate(list(self.light_map)):
            if not a:
                continue
            if not is_dmx(a):
                if self._seg_counts.get(i, 1) > 1 and i not in self._bulb_string_indices:
                    kinds.add("strips")
                continue
            st = dmx_start(a)
            if dmx.is_head(st):
                if dmx.head_is_on(st):
                    kinds.add("swivels")
            elif dmx.is_scorp(st) or st == dmx.amki_start:
                kinds.add("lasers")
        return "bulbs" if not kinds else kinds.pop() if len(kinds) == 1 else "mixed"

    def presets_state(self):
        """What the Scenes window's preset list needs. suggest: the fitting preset, when the lights changed since the
        scenes were last chosen; the page only offers it, nothing switches by itself."""
        fit = self.fitting_preset()
        seen, now = load_settings().get("favorites_fit"), set(self.all_favorites())
        return {"presets": [{"id": k, "name": v[0], "scenes": self.preset_scenes(k)}
                            for k, v in self.FAVORITE_PRESETS.items()],
                "suggest": fit if fit != seen and set(self.preset_scenes(fit)) != now else None}

    def set_favorites(self, scenes):
        """Every row at once (a preset, or Undo). Each row needs 1 to 4 scenes. (ok, error)."""
        rows = dict(self.SCENE_GROUPS, HOLD=self.HOLD_SCENES)
        want = set(scenes)
        if want - {n for names in rows.values() for n in names}:
            return False, "unknown scene"
        if not all(1 <= len(want & set(names)) <= self.FAVORITE_ROW_MAX for names in rows.values()):
            return False, "each row shows 1 to %d scenes" % self.FAVORITE_ROW_MAX
        self.favorite_hold = want & set(self.HOLD_SCENES)
        self.favorite_scenes = want - self.favorite_hold
        save_settings_keys(favorite_scenes=sorted(self.favorite_scenes), favorite_hold=sorted(self.favorite_hold),
                           favorites_fit=self.fitting_preset())
        return True, None

    def first_preset(self):
        """The first map of real lights, with scenes never chosen: start on the preset that fits them."""
        s = load_settings()
        if any(k in s for k in ("favorite_scenes", "favorite_hold", "favorites_fit")):
            return
        if any(a and a != "0.0.0.0" for a in self.light_map):
            self.set_favorites(self.preset_scenes(self.fitting_preset()))

    def set_favorite(self, scene, favorite):
        """set_favorite_one, and remember which lights this choice was made for (presets_state)."""
        ok, err = self._set_favorite_one(scene, favorite)
        if ok:
            save_settings_keys(favorites_fit=self.fitting_preset())
        return ok, err

    def _set_favorite_one(self, scene, favorite):
        """Toggle whether a scene is in use: shown on the board and, for the Dark/Normal/Crazy
        rows, eligible for Auto Scene. Refused: a 5th favorite in a row (the board shows 4), and
        un-favoriting the last one in an auto row (Auto Scene needs a pick at every energy).
        Manual selection via /scene/<name> is unaffected either way."""
        if scene in self.HOLD_SCENES:
            if favorite and scene not in self.favorite_hold \
                    and len(self.favorite_hold) >= self.FAVORITE_ROW_MAX:
                return False, "a row shows at most %d scenes" % self.FAVORITE_ROW_MAX
            # The Hold row keeps at least one too (2026-10-18: "It allowed me to have 0 hold
            # scenes selected, which shouldnt be possible").
            if not favorite and self.favorite_hold <= {scene}:
                return False, "at least one favorite per category is required"
            (self.favorite_hold.add if favorite else self.favorite_hold.discard)(scene)
            mutate_settings(lambda data: data.__setitem__("favorite_hold", sorted(self.favorite_hold)))
            return True, None
        group = next((g for g, names in self.SCENE_GROUPS.items() if scene in names), None)
        if group is None:
            return False, "unknown scene"
        if favorite and scene not in self.favorite_scenes:
            if sum(s in self.favorite_scenes for s in self.SCENE_GROUPS[group]) >= self.FAVORITE_ROW_MAX:
                return False, "a row shows at most %d scenes" % self.FAVORITE_ROW_MAX
        if not favorite:
            remaining = [s for s in self.SCENE_GROUPS[group]
                         if s in self.favorite_scenes and s != scene]
            if not remaining:
                return False, "at least one favorite per category is required"
        if favorite:
            self.favorite_scenes.add(scene)
        else:
            self.favorite_scenes.discard(scene)
        mutate_settings(lambda data: data.__setitem__("favorite_scenes", sorted(self.favorite_scenes)))
        return True, None

    def _auto_pick_scene(self, group):
        pool = self._favorite_pool(group)
        name, tries = self.current, 0
        while True:
            name = pool[random.randrange(len(pool))]
            tries += 1
            if name not in self._auto_scene_history or tries >= 20:
                break
        self._auto_scene_history.append(name)
        if len(self._auto_scene_history) > 3:
            self._auto_scene_history.pop(0)
        self.request_scene(name, reason="auto")

    def _auto_loop(self):
        """Single server-side auto-cycler. Runs for the engine's whole life; gated on
        self.auto_on so it's the ONE place auto changes originate (no per-browser timers).
        Triggers are beat-INDEX thresholds (see _beat_index) rather than elapsed wall
        time, so a change always lands exactly on a beat, in sync with tap tempo and
        beat-locked scenes — not just "roughly every N beats" within a poll window.
        A transient exception must never kill it (would silently freeze auto), so the
        body is guarded and the loop keeps ticking."""
        while True:
            _loop_cpu("auto")
            try:
                if self.auto_on:
                    bi = self._beat_index(max(0.05, self.tap.beat_seconds))
                    # Auto Dim has parked the stage on 'dim' because the room went quiet.
                    # Auto Scene must not fight it: rotating here switches away from Pulse, which
                    # both undoes the dim visually AND corrupts the restore (_exit_pulse_fallback
                    # bails on `self.current != "dim"` but has already cleared the flag, so the
                    # pre-silence scene is never restored). Keep the beat targets rolling forward
                    # while parked so the rotation resumes with a FULL interval instead of firing
                    # a burst of catch-up changes the moment the music comes back. Per b8f5318
                    # (2026-08-23), every park — brief or long — counts here now: the old
                    # short/long distinction (AUDIO_DIM_SONG_START_MIN_S) was deliberately removed
                    # from _exit_pulse_fallback's resume logic in that commit (every resume is now
                    # treated as a potential change point), but this usage was missed, left
                    # referencing a deleted constant — NameError on every tick Auto Dim was
                    # parked, since 2026-08-23, silently skipping this push (caught by the loop's
                    # blanket try/except) and letting the exact "stuck on STANDARD forever" class of
                    # bug that commit fixed creep back in for the Auto-Dim-parked case specifically.
                    #
                    # A MANUAL HOLD (Off / All) stands the whole cycler down the same way, and for
                    # a stronger reason: the operator pinned the stage there by hand, so neither a
                    # scene nor a COLOUR change may fire. Rolling the targets forward rather than
                    # just skipping the checks means leaving the hold resumes with a full interval
                    # instead of a burst of catch-up changes. That one applies immediately — there's
                    # no "short manual hold" concept to protect against.
                    #
                    # A MAP or REMAP stands it down too, and this one is not cosmetic. Mapping
                    # blacks the stage out (set_scene("off", reason="map-identify")) and then
                    # drives bulbs with its own direct UDP sends that bypass the normal write
                    # path, so ANY scene running underneath is fighting the operator for the
                    # very bulb they are trying to identify. Seen live 2026-09-13 as bulbs
                    # pulsing red/white mid-Map: Auto Dim read the mapper's blackout as the
                    # operator's own Off, armed, resumed the show on the next noise, then parked
                    # back on Pulse — which then repainted the bulbs at ~10 pkt/s under the
                    # identify flash. Same gate the stall watchdog, the health monitor and the
                    # strip re-arm probe already use, and for the same reason.
                    parked = self._pulse_fallback_active
                    # Dim (pulse) is held too: only Auto Dim may lift it, and with Auto Dim off
                    # Auto Scene's rotation was waking a hand-picked Dim on the next window
                    # (2026-10-16). With Auto Dim on, Dim is always `parked` anyway.
                    held = (self.current in self.MANUAL_HOLD_SCENES or self.current == "dim"
                            or self._mapping_active or self._remap_active)
                    if parked or held:
                        self._auto_window_next_beat = bi + self._auto_window_beats()
                    self._mood_tick(bi, parked, held)
                    # 16-bar confidence window (see the auto-scene state machine spec and
                    # _auto_choose_group): sample the instantaneous tempo confidence every tick,
                    # counting an unlocked PLL as 0, so a prolonged loss of lock drags the
                    # window's average down toward DARK on its own — no separate lock-loss
                    # timer needed. Only sampled while a song is actually deemed to be playing
                    # (not parked/held), same gate the old relock logic used.
                    if self.tempo_source == "audio" and not parked and not held:
                        locked = self.audio_tempo.locked
                        sample = self.audio_tempo.confidence if locked else 0.0
                        self._auto_window_conf_sum += sample
                        self._auto_window_conf_n += 1
                    # Gated on `not parked and not held` too: the comment above says Auto
                    # Scene must not fight a park, but until this fix that was only true
                    # once a park had run long enough to count as parked_long — a SHORT
                    # park (the common case: Auto Dim just entered Pulse a beat ago) left
                    # this window-boundary pick unguarded, so it could land its own
                    # request_scene(reason="auto") in the same shared pending-switch slot
                    # Auto Dim just used, silently taking the stage off Pulse without ever
                    # going through _exit_pulse_fallback (armed flag stuck True, scene
                    # elsewhere — the color/scene desync bug). Skipping the pick outright
                    # while parked/held (window boundary just retries next tick) closes
                    # that hole; parked_long above already keeps the window from piling up
                    # a catch-up burst once the park ends.
                    #
                    # NOT nested under the tempo_source check above any more. It was, and that
                    # meant Auto Scene simply never rotated on a hand-tapped tempo — the whole
                    # pick was unreachable with Auto Tap off. Reported and confirmed live
                    # 2026-09-13 (auto=True, tempo_source=manual, nothing ever changing).
                    if bi >= self._auto_window_next_beat and not parked and not held:
                        # No audio means no confidence to judge energy from, and scoring an
                        # absent signal as 0 would have pinned the rig in DARK for ever. So a
                        # hand-tapped tempo deliberately drops the state machine and picks at
                        # random from every favourited scene across all three groups — explicit
                        # call 2026-09-13: "completely random between all 3 rows, dependent on
                        # favorites... taking the intelligence out of it".
                        if self.tempo_source == "audio":
                            group = self._auto_choose_group()
                        else:
                            group = None          # _favorite_pool: all groups pooled together
                        self._auto_current_group = group or "RANDOM"
                        self._auto_pick_scene(group)
                        # Color now changes IN LOCKSTEP with the scene, not on its own
                        # separate 32-beat timer — a color change used to land mid-scene,
                        # unrelated to the scene switch, which read as two independent
                        # things happening instead of one deliberate "new look."
                        self._auto_pick_color()
                        self._auto_first_decision = False
                        self._auto_window_next_beat = bi + self._auto_window_beats()
                        self._auto_window_conf_sum = 0.0
                        self._auto_window_conf_n = 0
            except Exception as e:
                _crash_log(f"auto_loop tick error (continuing): {e!r}")
            time.sleep(0.05)

    # ── Hold-current-scene tap chase ────────────────────────────────────────
    def tapchase_start(self):
        """Begin the sweep. A no-op if already running (a re-fired hold-timer or a stray
        double POST shouldn't restart the direction/position mid-sweep). Same bright tap sweep
        for every scene, including "All" — no inversion."""
        if self._tapchase_active:
            return
        self._all_full = self.current == "all"     # holding All on All: full brightness
        self._tapchase_dir = random.choice((1, -1))
        self._tapchase_pos = 0
        self._tapchase_last_half = None
        # Comets OR strobe ("The "strobe when holding a scene" doesnt work especially well,
        # maybe because we are doing comets too. Instead, lets make this hold on same scene do
        # comets for all the dark and standard scenes (and Normal), and do strobe only for the
        # crazy and hold scenes", 2026-10-18). Since 2026-10-25 the strobe is the Hold row only
        # ("Strobe on hold is kinda too much for a lot of scenes"), so Crazy gets comets too --
        # and Strobe itself gets both ("Keep that with commets (so it adds more than just
        # strobe)"), since strobing a strobe adds nothing on its own.
        self._tapchase_strobe = self.current in self.HOLD_SCENES
        self._tapchase_comets = not self._tapchase_strobe or self.current == "strobe"
        self._tapchase_active = True
        if self._tapchase_strobe:
            # Beat Light steps aside: the strobe owns the same wire transform. Any flash in
            # flight is abandoned (its gen goes stale), and the cycle is closed for it.
            self._pulse_gen += 1
            self._pulse_cycle_open = False
            self._hold_strobe = [None, None, False]
        self._tapchase_wake.set()          # AFTER the flag, so the loop can never see a stale False
        # An interval, not a point: holding the scene button is a gesture with a duration, and
        # the whole reason it's on the timeline is to line it up against what happened during it.
        self._tm_tapchase = _tm_event("TAPCHASE", "scene-button hold (%s)" % self.current,
                                      sev=0, gap=0)
        self._tm_tapchase[6] = 1

    def _all_rgb(self, rgb):
        """All's colour: as asked, or -- while the All button is held (_all_full) -- the same hue
        scaled so its brightest channel is 255 ("If you hold down All it should go to full
        brightness", 2026-11-15)."""
        if not self._all_full:
            return rgb
        top = max(rgb)
        if top <= 0 or top >= 255:
            return rgb
        k = 255.0 / top
        return tuple(min(255, int(round(c * k))) for c in rgb)

    def tapchase_stop(self):
        """Stop advancing. The in-flight tap (bulb fade-out / strip release wave) is left to
        finish on its own — no need to force-clear it, it's short and self-cleaning."""
        self._tapchase_active = False
        self._all_full = False
        if self._hold_strobe is not None:
            self._hold_strobe = None
            self._hold_strobe_edge(False)
        _tm_close(self._tm_tapchase)
        self._tm_tapchase = None

    # Holding a Hold-row scene strobes it at Strobe's Fast rate ("Make holding the current
    # scene also stobe that scene! ... we can just strobe at the speed the Strobe Fast does",
    # 2026-10-17); every other row gets the comets instead (2026-10-18, Crazy too since
    # 2026-10-25, see tapchase_start). Done with Beat Light's own wire transform
    # (blend 0 at cap 0 is black, see _pulse_peak), so it reaches bulbs, strips in every worker
    # and the iPad map without any scene knowing; DmxOutput.strobe_dark does the wired lights.
    HOLD_STROBE_SPEED = 2               # an index into SPEED_STROBE: Fast

    def _hold_strobe_tick(self):
        st = self._hold_strobe
        if st is None:
            return
        beat_s = max(0.05, self.tap.beat_seconds)
        half = max(0.03, beat_s * self.SPEED_STROBE[self.HOLD_STROBE_SPEED] / 2)
        tick = self._beat_index(half)
        if st[0] is None:
            st[0] = tick % 2             # open on a lit half, like Strobe itself
        if tick != st[1]:
            st[1] = tick
            st[2] = tick % 2 != st[0]
            self._hold_strobe_edge(st[2])
        elif st[2] and self.real is not None and (self.real.pulse_blend != 0.0
                                                  or self.real.pulse_cap != 0.0):
            # a Beat Light step that was already in flight wrote over the dark half: take it back
            self._set_pulse_cap(0.0, strips=False)
            self._set_pulse_blend(0.0, strips=False)
            self.real.pulse_reassert(final=True)

    def _hold_strobe_edge(self, dark):
        if dark:
            self._set_pulse_cap(0.0)
            self._set_pulse_blend(0.0, force=True)
        else:
            self._set_pulse_cap(5.0)
            self._set_pulse_blend(1.0, force=True)
        if self.real is not None:
            self.real.pulse_reassert(final=True)
        d = _DMX[0]
        if d is not None:
            d.strobe_dark = dark

    def _tapchase_order(self):
        """Stage positions to sweep, in light_map's authoritative left-to-right order (or its
        reverse), skipping empty slots. A per-segment ("Strip" unchecked) device expands into one
        entry per physical segment — (dev, seg) — so each mapped segment gets its own beat-tap,
        exactly like a bunch of separate bulbs, instead of a single (dev, None) entry that only
        ever touched segment 1 (_set_slot only honors a bare-dev _highlight_fade on seg==1)."""
        order = []
        for dev, ip in enumerate(self.light_map):
            if ip is None:
                continue
            n = self._seg_counts.get(dev, 1)
            placed = self._dev_seg_placement(dev, ip, n) if dev in self._strip_indices else None
            if placed is not None:
                order.extend((dev, seg) for seg in range(1, n + 1))
            else:
                order.append((dev, None))
        if self._tapchase_dir < 0:
            order.reverse()
        return order

    def _tapchase_step(self):
        """Tap the next stage position in the sweep. Continuous strips get the same rollout burst
        a manual tap/hold on the calibration map produces (fires via set_highlight so it's
        dispatched exactly like a real touch); bulbs and per-segment strip segments get a much
        quicker flash (see _tap_flash / _seg_tap_flash) so half-beat-apart taps read as distinct
        hits."""
        order = self._tapchase_order()
        if not order:
            return
        dev, seg = order[self._tapchase_pos % len(order)]
        self._tapchase_pos += 1
        if seg is not None:
            self._seg_tap_flash(dev, seg)
        elif self._dev_is_mode_a_strip(dev):
            # A short strip order (as few as one strip and nothing else) can cycle back to the
            # SAME device before its previous band has traveled to the end — a fresh press here
            # would reset t0 and restart the wave from segment 1, so it never completes a full
            # run. Skip re-pressing while a rollout from this device's last turn is still in
            # flight (pressed or draining); its own release/roll-pump cleanup lets it finish
            # untouched, and this device becomes eligible again next time its slot comes up.
            if dev not in self._strip_roll:
                # Scale the wave's actual travel rate (roll_step) AND the dwell before release by
                # the same factor, so the comet's band WIDTH stays put while its speed changes —
                # otherwise a faster tap rate only stacks more simultaneous comets at the same
                # crawl speed instead of actually moving them faster.
                mult = self._tapchase_off_mult()
                self.set_highlight(self._highlight | {dev}, roll_step=self.HL_ROLL_STEP_S / mult)

                def _release(dev=dev, hold_s=self.TAP_STRIP_HOLD_S / mult):
                    time.sleep(hold_s)
                    self.set_highlight(self._highlight - {dev})

                threading.Thread(target=_release, daemon=True).start()
        else:
            self._tap_flash(dev)

    def _tap_flash(self, idx):
        """Quick beat-tap flash for one bulb (or continuous strip/single-light device) slot: jump
        straight to the highlight color, then ease back toward the natural live color over
        TAP_FADE_S. Reuses _highlight_fade/_highlight_blend (via a per-entry 'dur' override) rather
        than a parallel mechanism, so it
        inherits the exact same reliable-cleanup pump pattern as a manual highlight release."""
        now = time.monotonic()
        from_color = self._highlight_color(*self.live_color)[:3]
        self._highlight_fade[idx] = {'mode': 'out', 't0': now, 'from': from_color, 'dur': self.TAP_FADE_S}
        off_scene = self.current == 'off'

        def _pump(idx=idx, off_scene=off_scene, t0=now):
            t_end = t0 + self.TAP_FADE_S
            while True:
                if off_scene:
                    self._set_light_reliable(idx, 0, 0, 0, on=False)
                else:
                    self._set_light(idx, *self.live_color, force=True)
                if time.monotonic() >= t_end:
                    break
                time.sleep(0.02)

        threading.Thread(target=_pump, daemon=True).start()

    def _seg_tap_flash(self, dev, seg):
        """Quick beat-tap flash for ONE segment of a per-segment ("Strip" unchecked) device — the
        segment-level counterpart to _tap_flash. Keyed by the (dev, seg) tuple in _highlight_fade
        (see the matching branch in _set_slot) instead of a bare dev index, so only THIS segment's
        slot eases in/out — a bare-dev key would only ever affect segment 1 (the legacy fallback
        _set_slot uses for a plain highlight/hold on the device's own cell). The pump repushes the
        segment's own current scene color (_strip_raw_buf), not self.live_color, so it fades back
        to whatever that segment is actually showing (e.g. a per-segment rainbow) rather than a
        flat whole-device color."""
        key = (dev, seg)
        now = time.monotonic()
        from_color = self._highlight_color(*self.live_color)[:3]
        self._highlight_fade[key] = {'mode': 'out', 't0': now, 'from': from_color, 'dur': self.TAP_FADE_S}
        off_scene = self.current == 'off'
        slot = self._dev_seg_slot(dev, seg)
        if slot is None:
            del self._highlight_fade[key]
            return

        def _pump(slot=slot, off_scene=off_scene, t0=now):
            t_end = t0 + self.TAP_FADE_S
            while True:
                if off_scene:
                    self._set_slot(slot, 0, 0, 0, on=False, force=True)
                else:
                    raw = self._strip_raw_buf.get(slot)
                    r, g, b, on = raw if raw is not None else (*self.live_color, True)
                    self._set_slot(slot, r, g, b, on, force=True)
                if time.monotonic() >= t_end:
                    break
                time.sleep(0.02)

        threading.Thread(target=_pump, daemon=True).start()

    def _tapchase_off_mult(self):
        """Off's Speed multiplier for the hold-comet tap chase (see SPEED_OFF_TAPCHASE), or 1.0 for
        every other scene. Shared by _tapchase_loop (how often a comet launches) and _tapchase_step
        (how fast an already-launched comet actually travels down a strip) so both scale together —
        otherwise a faster tap rate just stacks MORE simultaneous comets at the same crawl speed."""
        if self.current != 'off':
            return 1.0
        speed = max(0, min(3, self.scene_speeds.get('off', 2)))
        return self.SPEED_OFF_TAPCHASE[speed]

    def _tapchase_loop(self):
        """Persistent daemon (same pattern as _auto_loop): idles cheaply until a hold engages
        tapchase, then steps once per half-beat using the same beat-grid primitive every other
        beat-locked scene uses, so taps land in sync with tap tempo (and any live tempo change)
        rather than drifting within a poll window. A transient exception must never kill it."""
        while True:
            _loop_cpu("tapchase")
            try:
                if self._tapchase_active:
                    self._hold_strobe_tick()
                    beat_s = max(0.05, self.tap.beat_seconds)
                    step_s = (beat_s / 2.0) / self._tapchase_off_mult()
                    hi = self._beat_index(step_s)
                    if hi != self._tapchase_last_half:
                        self._tapchase_last_half = hi
                        if self._tapchase_comets:   # a strobe hold sends none, bar Strobe's
                            self._tapchase_step()
                else:
                    self._tapchase_last_half = None
            except Exception as e:
                _crash_log(f"tapchase_loop tick error (continuing): {e!r}")
            if self._tapchase_active:
                time.sleep(0.02)          # engaged: unchanged, the sweep needs this resolution
            else:
                # Parked. This loop is idle in every scene except during a button hold, and a
                # wake is not free on this hardware: measured 3.6% of a core doing nothing but
                # reacquiring the GIL 50x/second, taken straight out of the render loop's share.
                # tapchase_start() sets the event, so engaging a hold is still immediate.
                self._tapchase_wake.wait(TAPCHASE_IDLE_POLL_S)
                self._tapchase_wake.clear()

    def set_ui_highlight(self, indices):
        """What the OPERATOR is pressing. Recorded separately from what a mic is holding so the
        two can be combined — see _apply_highlight_union for why they cannot each write directly."""
        self._ui_highlight = {int(i) for i in (indices or [])
                              if isinstance(i, (int, float)) or str(i).lstrip("-").isdigit()}
        self._apply_highlight_union()

    def _apply_highlight_union(self, mic_touched=()):
        """Hold whatever the operator is touching PLUS whatever a live mic is holding.

        Both sources have to go through one call because set_highlight owns the WHOLE held set —
        if each wrote it directly, the next /highlight poll from the iPad would erase the
        mic-lit devices, and a mic's gate closing would drop a finger-held light.

        `mic_touched` is the devices this particular change turned on or let go of BECAUSE of a
        mic — passed through so they take the mic envelope instead of the finger one. A device
        the operator also has a finger on is excluded: the finger is the deliberate gesture, and
        it should feel the same whether or not a singer happens to be on that light too."""
        self.set_highlight(sorted(self._ui_highlight | self._mic_held),
                           mic_devs=set(mic_touched) - self._ui_highlight)

    def mic_desk(self):
        """Is the mixer feeding us over USB? Mic lights hear its per-channel levels and
        nothing else, so without it the switch is off and red and can't be tapped ("Make mic
        light not selectable when USB mixer is not connected", 2026-10-17). The saved
        setting is left alone, so it comes back as it was when the mixer is plugged in."""
        return getattr(self.audio_tempo, "source_name", None) == "Mixer"

    def mic_state(self):
        """(armed, lit) for the Mic Light switch, decided HERE rather than in the browser.

        `armed` is "a singer could light something right now" — the feature is on, some slot has
        a channel, at least one light and its own switch on, in any scene, Off included. Those are
        the parts of _mic_light_loop's own arming test that mean something is MISCONFIGURED, so
        the switch cannot claim to be ready while the loop is parked for a reason the operator
        should fix.

        `lit` is "there is mic-driven light on stage at this instant", and that INCLUDES the
        fade tail. A switch going dark half a second before the lights do would be contradicting
        the stage, which is the one thing an indicator must never do."""
        armed = bool(self.mic_light_enabled and self.mic_desk()
                     and any(sl.get("enabled", True) and sl.get("channel") is not None
                             and sl.get("lights")
                             for sl in (self._mic_lights_cfg or [])))
        # Judged on the fade's OWN clock, not on whether its entry is still in the dict. An
        # entry is only deleted when something re-renders that device, so on a static scene, or
        # behind frame dedupe, it can outlive the fade by any amount — and the switch then sat
        # green with the stage already dark. Caught in a headless browser, not by the unit
        # tests, which had been calling _highlight_blend by hand and so never saw it.
        now = time.monotonic()
        lit = bool(self._mic_held) or any(
            f.get('mic') and (now - f.get('t0', 0.0)) < f.get('dur', self.HIGHLIGHT_FADE_S)
            for f in list(self._highlight_fade.values()))
        return armed, lit

    def _mic_slot_live(self, slot):
        """Is this mic slot lighting its devices right now — gate open, or inside MIC_HOLD_S of
        having closed?

        The deadline is stamped while the gate is OPEN, not when it shuts, so a slot that never
        opened has no entry and a re-cross inside the window simply pushes the deadline out
        again. That is what makes the hold survive the gaps between words without ever extending
        a light that was not lit in the first place."""
        env = self.audio_tempo.mic_env
        if not 0 <= slot < len(env):
            return False
        now = time.monotonic()
        if env[slot] > 0.0:
            self._mic_release_at[slot] = now + self.MIC_HOLD_S
            return True
        until = self._mic_release_at.get(slot)
        if until is None:
            return False
        if now >= until:
            del self._mic_release_at[slot]
            return False
        return True

    def _mic_light_loop(self):
        """Turn "this input is above its own threshold" into "these lights are held".

        The mic-light effect IS the hold, deliberately: holding a bulb already gives it the warm
        white spotlight and holding a strip already fires its rollout comet, and those are
        exactly what was asked for. Reimplementing either as a colour overlay meant matching them
        by hand — and the first attempt got it wrong in both directions at once, painting bulbs
        pure white instead of HIGHLIGHT_BULB_WARM_WHITE and painting strips white instead of
        running the comet. Reusing the hold makes them identical by construction.

        The 0.5s HOLD lives here rather than in the gate. It used to be the gate's own timed
        exponential decay of mic_env, but every consumer asks "is this open" as `> 0.0`, so a
        0.45s decay kept the light FULLY on for about three seconds after the singer stopped —
        measured in the simulator 2026-09-13, and exactly the "stays on for a while without
        fading" report. Now the gate answers only "over its threshold right now" and the hold and
        the fade sit next to the thing that renders them.

        It works in every scene, Off included (2026-12-28: "Mic light should still light on Normal
        scenes like Dim, Hollywood, Off"; until then Off kept it dark). Its own switch is the way to
        keep a dark stage dark while someone talks.

        Polls fast (the brief is "like an auto-mute") but only CALLS set_highlight when the held
        set actually changes — that call pushes changed lights immediately, so running it every
        tick would be a full stage write at 100Hz."""
        while not self._mic_stop.is_set():
            armed = self.mic_light_enabled and self._mic_lights
            try:
                if armed:
                    want = {dev for dev, slots in self._mic_lights.items()
                            if any(self._mic_slot_live(sl) for sl in slots)}
                else:
                    want = set()
                    self._mic_release_at.clear()
                if want != self._mic_held:
                    # Both the newly-lit AND the just-released devices are mic-driven, so both
                    # take the mic envelope. Computed before _mic_held is overwritten — after it,
                    # the released ones are unrecoverable and would silently fall back to the
                    # finger's 0.4s.
                    touched = want | self._mic_held
                    self._mic_held = want
                    self._apply_highlight_union(mic_touched=touched)
            except Exception:
                pass
            _loop_cpu("mic")
            # Park when there is nothing to watch. A rig with no mic light configured — or with
            # the feature off, or in fade mode where the render path handles it — has no reason
            # to wake 100x/second, and an idle loop doing exactly that already cost this box
            # most of a core once (tapchase and pulsedelay, 2026-09-09). set_mic_lights and the
            # mode/enable switches set the event, so arming it is still immediate.
            self._mic_wake.wait(MIC_POLL_S if armed else MIC_IDLE_POLL_S)
            self._mic_wake.clear()

    def _clear_mic_light_picks(self):
        """A Map or Remap renumbers the lights, so every mic slot's picked lights would now
        point at the wrong ones: empty them (2026-10-16: "Every time you remap, it should clear
        mic lights selection"). Each slot keeps its channel, threshold and filter."""
        cleared = [dict(sl, lights=[]) for sl in (self._mic_lights_cfg or [])]

        def _m(data):
            u = dict(data.get("ui24") or {})
            slots = _migrate_mic_lights(u)
            if any(sl.get("lights") for sl in slots):
                u["mic_lights"] = [dict(sl, lights=[]) for sl in slots]
                data["ui24"] = u
        mutate_settings(_m)
        self.set_mic_lights(cleared)

    def set_mic_lights(self, slots_cfg):
        """Rebuild the device -> mic-slot table from a list of up to 4 {channel, threshold,
        lights, enabled} dicts (one per slot, positionally).

        A slot with nobody assigned simply owns no devices — that is the "no instrument on that
        input tonight" case, and it costs nothing and lights nothing.

        `enabled` is the same idea for a band that is one singer short: the mapping stays exactly
        as it is, but the slot owns no devices until it is switched back on, so it cannot fire.
        Switching it off DROPS it out of the table rather than filtering later — the render path
        should never have to ask "but is this one armed", and a slot that cannot reach a light is
        the only honest way to promise it will not.

        A slot with no `enabled` key at all is ON. Every settings file written before this
        existed is in that shape, and defaulting the other way would silently dark every mic
        light on the rig after an update, which is the exact failure this feature is meant to
        make deliberate."""
        table = {}
        cfg = []
        for i, sl in enumerate((slots_cfg or [])[:ui24_audio.MIC_SLOTS]):
            ch = sl.get("channel")
            thresh = float(sl.get("threshold", ui24_audio.DEFAULT_MIC_THRESHOLD))
            lights = [int(d) for d in (sl.get("lights") or [])]
            enabled = bool(sl.get("enabled", True))
            cfg.append({"channel": int(ch) if ch is not None else None,
                        "threshold": thresh, "lights": lights, "enabled": enabled,
                        "filter": _mic_filter(sl.get("filter")), **_mic_learned(sl)})
            if not enabled:
                continue
            for d in lights:
                table.setdefault(d, []).append(i)
        self._mic_lights = table
        self._mic_lights_cfg = cfg
        self._mic_wake.set()      # a loop parked at the idle rate must pick this up at once
        return table

    def _set_light(self, index, r, g, b, on=True, force=False):
        if self.light_map and index < len(self.light_map) and self.light_map[index] is None:
            self.virtual.set_light(index, 0, 0, 0, False)
            return
        fw = self._front_white_live() and index in self._front_white_targets()
        if fw:
            (r, g, b), on = self._warm_white(), True    # full white; _bri_apply caps it
        # Hold-to-highlight boost (also mirrored in _set_all / _set_indices, which
        # write the real driver directly and would otherwise bypass this).
        raw = (r, g, b, on)   # pre-boost, pre-window — for the strip raw mirror below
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
            if held:
                # A hold bypasses the brightness cap outright — that is what makes a held light
                # read as singled out against whatever window the scene is running in.
                _cr, _cg, _cb, _con, _ = self._bri_apply(r, g, b, on,
                    strip=index in self._strip_indices and index not in self._bulb_string_indices)
                rr, rg, rb, ron = r, g, b, (on or _con)
                # Never a Beat Light rest pixel: a held or mic-lit light is precisely the thing
                # being singled out, so the beat flash must keep hitting it. (Binding it here is
                # also load-bearing — the non-strip dispatch below passes rrest unconditionally,
                # and this branch used to leave it unbound, so holding any bulb raised
                # UnboundLocalError and killed the request. Caught in the sim log 2026-09-13.)
                rrest = False
            else:
                # A bulb-string device wants the bulb floor/curve, not the strip one — see
                # _bulb_string_indices.
                rr, rg, rb, ron, rrest = self._bri_apply(r, g, b, on, strip=self._bri_kind(index),
                                                         white=fw)
                # Front White holds steady: Beat Light skips it like a rest pixel ("i actually
                # DONT want it to beat flash. I want it to stay at the max allowed intensity",
                # 2026-10-31). A mic light or a finger still lifts it -- that is `held` above.
                rrest = rrest or fw
            # A strip/multi-zone device renders as one coherent whole-device color here (the
            # universal fallback for every scene except Rainbow, which paints it per-segment) —
            # UNLESS it's held/fading, in which case only its first segment takes the boost so
            # the rest of a multi-segment strip keeps showing whatever the active scene paints.
            if index in self._strip_indices:
                self._note_fill_raw(index, *raw)
                if held or index in self._strip_roll:
                    self._strip_highlight_write(index, rr, rg, rb, ron)
                else:
                    self._strip_fill(self.light_map[index], rr, rg, rb, ron, resting=rrest)
            else:
                self._dispatch_real(index, rr, rg, rb, ron, force=force, resting=rrest)

    def _warm_hold(self, dev):
        """Does a finger on this light show the warm work-light white? A single bulb or par yes;
        a strip keeps its colour, and so does a swivel: holding one is a spotlight in the
        scene's colour (HeadMotion.HAND_IN_S), not an identify flash."""
        if dev in self._strip_indices:
            return False
        key = self.light_map[dev] if dev < len(self.light_map) else None
        if isinstance(key, str) and key.startswith("dmx:"):
            d = _DMX[0]
            try:
                return not (d is not None and d.is_head(int(key[4:])))
            except ValueError:
                return True
        return True

    def _highlight_color(self, r, g, b, warm=False):
        """Full-brightness version of a frame's color: hue/saturation preserved, value
        maxed (brightest channel → 255). If the scene handed us something with no usable
        hue — black, or a near-black animation floor that's collapsed to grey (e.g. chase
        dims its background to (1,1,1), which would otherwise scale up to WHITE) — fall
        back to the live scene color so a held bulb stays on-hue at full brightness.

        `warm=True` (single bulbs only — see _set_light's call to _highlight_blend) skips all of
        that and always returns HIGHLIGHT_BULB_WARM_WHITE instead: identifying a bulb by touch
        should read as a plain warm work light, not as its own color maxed out."""
        if warm:
            wr, wg, wb = self._warm_white()
            return wr, wg, wb, True
        m = max(r, g, b)
        chroma = m - min(r, g, b)
        if m <= 0 or chroma <= 2:   # off, or greyscale (no hue to preserve)
            r, g, b = self.live_color
            m = max(r, g, b)
        if m <= 0:
            # Nothing to scale from (a held strip on a wholly black frame) — a white spotlight.
            # Follows the warmth knob like every other white in the rig; it was the last fixed
            # literal left after a4eac4d moved the mapping identify flash onto the knob.
            wr, wg, wb = self._warm_white()
            return wr, wg, wb, True
        scale = 255.0 / m
        return int(r * scale), int(g * scale), int(b * scale), True

    def _highlight_blend(self, dev, r, g, b, on, warm=False):
        """Ease a held device's boost in, and its release back down, instead of snapping —
        HIGHLIGHT_FADE_S in both directions unless the fade entry carries its own `dur` (a mic
        hold does — MIC_ATTACK_S / MIC_FADE_S — and so does _tap_flash). `dev`'s natural (unboosted) color for this tick is
        (r,g,b,on); while engaging we blend that toward the full-bright highlight color, and while
        releasing we blend the last-shown highlight color back down toward the current natural
        color (which keeps tracking the live scene, so release lands wherever the scene has moved
        to by the time the fade completes). `warm` is passed straight through to _highlight_color —
        see there."""
        now = time.monotonic()
        held = bool(self._highlight and dev in self._highlight)
        fade = self._highlight_fade.get(dev)
        if held:
            hr, hg, hb, hon = self._highlight_color(r, g, b, warm=warm)
            if fade and fade['mode'] == 'in':
                # `dur` on the way IN as well as out: only the 'out' branch used to read it,
                # so a mic light ramped up over the finger's 0.4s no matter what it asked for.
                # A duration of ZERO means already finished, not "divide by zero" and not
                # "elapsed 0 of 0 = 0% in" — the latter is what a plain division gives, and it
                # renders one un-boosted frame before snapping, which is a visible flicker at
                # the exact moment a mic light is supposed to arrive. Caught by
                # hil/test_mic_light.py, not by eye.
                _dur = fade.get('dur', self.HIGHLIGHT_FADE_S)
                e = 1.0 if _dur <= 0 else min(1.0, (now - fade['t0']) / _dur)
                if e >= 1.0:
                    del self._highlight_fade[dev]
                    return hr, hg, hb, hon
                ee = e * e * (3 - 2 * e)
                return (int(r + (hr - r) * ee), int(g + (hg - g) * ee),
                        int(b + (hb - b) * ee), True)
            return hr, hg, hb, hon
        if fade and fade['mode'] == 'out':
            dur = fade.get('dur', self.HIGHLIGHT_FADE_S)
            e = min(1.0, (now - fade['t0']) / dur)
            if e >= 1.0:
                del self._highlight_fade[dev]
                return r, g, b, on
            fr, fg, fb = fade['from']
            ee = e * e * (3 - 2 * e)
            return (int(fr + (r - fr) * ee), int(fg + (g - fg) * ee),
                    int(fb + (b - fb) * ee), True)
        return r, g, b, on

    def _strip_highlight_write(self, dev, r, g, b, on):
        """Held/rolling strip → paint per segment (whole-device scene paths: _set_light / _set_all /
        _set_raw). A continuous strip mid-rollout lights the moving bright band — each boosted
        segment gets a full-brightness spotlight derived from its OWN scene color, the rest keep the
        scene's windowed color so the pattern survives behind the wave. With no active rollout this
        falls back to the legacy segment-1-only boost. A single-segment (or unmapped) device still
        gets the old whole-device fill, since that IS its only segment.

        Note: for a rolling strip the passed (r,g,b) is ignored — the band + resting colors are
        derived per segment from _strip_raw_buf (the scene's last per-segment color, or the live
        color for a whole-device scene that never painted per segment)."""
        ip = self.light_map[dev] if dev < len(self.light_map) else None
        if dev not in self._strip_indices:
            self._strip_fill(ip, r, g, b, on)
            return
        roll = self._strip_roll.get(dev)
        if roll is None:
            self._strip_write_seg(ip, 1, r, g, b, on)
            return
        now = time.monotonic()
        for slot in self._dev_slot_list(dev):
            seg = self._slots[slot][1]
            raw = self._strip_raw_buf.get(slot)
            if raw is None:
                nr, ng, nb, non = self.live_color[0], self.live_color[1], self.live_color[2], True
            else:
                nr, ng, nb, non = raw
            # Spatial index, not seg - 1 — same reason as the _set_slot copy of this check: the
            # rollout wave travels across the stage, and on a flipped strip the wire runs the
            # other way.
            if self._roll_seg_boosted(roll, self._slot_seg_pos.get(slot, seg - 1), now):
                br, bg, bb, bon = self._highlight_color(nr, ng, nb)
                self._strip_write_seg(ip, seg, br, bg, bb, bon)
            else:
                wr, wg, wb, won, wrest = self._bri_apply(nr, ng, nb, non,
                    strip="dmx" if is_dmx(ip) else dev not in self._bulb_string_indices)
                self._strip_write_seg(ip, seg, wr, wg, wb, won, resting=wrest)

    def _bri_new_v_table(self, strip):
        """256-entry table: m (= max(r,g,b)) -> the remapped brightness `new_v`, or -1.0 for
        "this pixel goes dark". Rebuilt only when a brightness thumb actually moves.

        Returns (table, ceiling, eff_min). The ceiling and the floor both ride along because
        _bri_apply needs them for the DARK_REST_SCENES substitution (_dark_rest_rgb) and they
        are already computed here — recomputing either per slot is exactly the per-frame cost
        this table exists to remove.

        This is NOT an approximation. The old code computed v = m/255.0 from the same integer m
        and pushed it through window arithmetic that depends on nothing else, so tabulating it by
        m reproduces the identical float — see hil/test_bri_lut_parity.py, which pins every
        colour x window x scene combination byte-for-byte.

        Why it matters: _bri_apply runs once per SLOT per frame and was 24% of the scene loop
        (cumulative) in the 2026-09-09 router profile, nearly all of it recomputing eff_min /
        eff_max / span / win — four values that are constant across every slot of a frame."""
        if strip == "dmx":
            key = (self.bri_min_dmx, self.bri_max_dmx)
        elif strip == "amki":       # the DMX Background: the bulb curve, never a slider's window
            key = (0.0, 1.0)
        elif strip == "head":
            key = (self.bri_min_head, self.bri_max_head)
        elif strip == "hex":
            key = (self.bri_min_hex, self.bri_max_hex)
        elif strip == "wheel":
            key = (self.bri_min_wheel, self.bri_max_wheel)
        elif strip:
            key = (self.bri_min_strip, self.bri_max_strip)
        else:
            key = (self.bri_min_bulb, self.bri_max_bulb)
        hit = self._bri_tbl.get(strip)
        if hit is not None and hit[0] == key:
            return hit[1], hit[2], hit[3]
        if strip is True:
            ceiling = self.bri_max_strip
            eff_min = self.STRIP_REF_MIN + self.STRIP_MIN_GAIN * self.bri_min_strip
            eff_max = max(ceiling, eff_min)
            tbl = [eff_min + (eff_max - eff_min) * (m / 255.0) for m in range(256)]
        else:
            bmin, bmax = key        # the bulb pair, or the DMX pair on the same curve
            ceiling = self.BRI_REF_MIN + (1.0 - self.BRI_REF_MIN) * bmax
            span = 1.0 - self.BRI_REF_MIN
            win = 1.0 - self.BRI_REF_MIN
            eff_min = self.BRI_REF_MIN + win * bmin
            tbl = []
            for m in range(256):
                v = m / 255.0
                norm = (v - self.BRI_REF_MIN) / span if span > 0 else 0.0
                norm = 0.0 if norm < 0.0 else (1.0 if norm > 1.0 else norm)
                tbl.append(eff_min + (ceiling - eff_min) * norm)
        tbl = [(-1.0 if nv <= 0.001 else nv) for nv in tbl]
        self._bri_tbl[strip] = (key, tbl, ceiling, eff_min)
        return tbl, ceiling, eff_min

    def _bri_kind(self, i):
        """_bri_apply's `strip` argument for device i: True (strip curve), "dmx" (a wired par,
        its own window on the bulb curve), "head" / "wheel" (an RGB+Laser / Color-Wheel swivel, own windows), "amki" (the DMX
        Background, the bulb curve at full window) or False (bulb, and a bulb-string device)."""
        wired = i < len(self.light_map) and is_dmx(self.light_map[i])
        if i in self._strip_indices and i not in self._bulb_string_indices and not wired:
            return True
        if wired:       # the fog machine's two lights are a strip to the scenes, but a Fixed DMX light here
            # The DMX Background ignores the DMX Fixed window: "That thing just need to be always
            # full brightness, especially the UV!" (2026-10-18). Its UV is raw (set_amki).
            st = dmx_start(self.light_map[i])
            if st == dmx_output().amki_start:
                return "amki"
            if dmx_output().is_hex(st):
                return "hex"
            if dmx_output().is_wheel(st):
                return "wheel"
            return "head" if dmx_output().is_head(st) else "dmx"
        return False
