class _EngineMappingRemapMixin:
    def start_remap(self):
        """Enter the PICK phase. Nothing physical happens here, at all."""
        if self._remap_active:
            return
        if not any(ip for ip in self.light_map):
            return          # nothing mapped yet — that is a job for full Map, not Remap
        if self._mapping_touched_lights:
            return          # a full Map is already mid-placement; refuse rather than half-unwind it
        if getattr(self, "_air", None) is not None:
            self.air_test_stop("Remap opened")
        self._stop_mapping_loop()
        self._mapping_active = False
        self._mapping_grid_configured = False
        self._mapping_old_map = list(self.light_map)
        self._remap_active = True
        self._remap_phase = "pick"
        self._remap_selected = set()
        self._remap_moves = []
        self._remap_scan_ips = list(self._mapping_ips)

    def toggle_remap_position(self, stage_idx):
        """Pull a light off the map, or put it back. Pick phase only, and it changes a dot on the
        iPad and nothing else — the show carries on underneath, undisturbed."""
        if not self._remap_active or self._remap_phase != "pick":
            return
        if not (0 <= stage_idx < len(self.light_map)) or not self.light_map[stage_idx]:
            return          # empty slot — there is no light there to pull
        if stage_idx in self._remap_selected:
            self._remap_selected.discard(stage_idx)
        else:
            self._remap_selected.add(stage_idx)

    def place_remap(self):
        """Leave the pick phase and BECOME a normal mapping session, carrying only the pulled
        lights plus any newly-found ones. Everything after this method returns is shipping mapping
        code: set_scene("off"), the identify chase/comet, the overlay, assign/Retry/Flip/Skip/Undo,
        _finish_mapping, and the Pulse-on-red ending."""
        if not self._remap_active or self._remap_phase != "pick":
            return
        if self._mapping_scanning:
            # While the search runs this button reads "Done searching" (ui/index.html): end the
            # search, keep its lights, and let the next tap place them.
            self.finish_mapping_scan()
            return
        self._identify_end()
        pulled = sorted(self._remap_selected)
        queue = [self.light_map[i] for i in pulled] + self._remap_new_ips()
        if not queue:
            return
        # Remember the show so Cancel/Undo can put it back. A remap happens mid-set: unlike a
        # cancelled full Map this must never drop the stage to off in front of an audience.
        self._remap_prev_scene = self.current
        self._remap_prev_color = tuple(self.staged_color)
        # --- Everything below is ordinary mapping state, seeded rather than collected.
        # A remap does not depend on the scan succeeding: the lights being placed are either
        # already on the map or were found by it. But a scan that came back empty leaves
        # _mapping_error = "no_lights" behind, and the mapping overlay checks that BEFORE it draws
        # the placement grid — so the operator would reach the place phase and be told "No lights
        # found" over an empty stage, with the chase running underneath.
        self._mapping_error = None
        self._remap_scan_ips = list(dict.fromkeys(self._remap_scan_ips + self._mapping_ips))
        self._mapping_ips = queue
        self._mapping_old_map = list(self.light_map)
        # The slots you did NOT pull. _mapping_assigned_positions is already the thing that makes
        # a slot untappable (assign_mapping_position returns early on it) and grey in the overlay,
        # so seeding it IS the whole mechanism protecting the rest of the rig. No new code.
        self._mapping_assigned_positions = {i for i, ip in enumerate(self.light_map)
                                            if ip and i not in self._remap_selected}
        # Deliberately EMPTY, unlike a full Map, where it is the set of squares the operator said
        # to leave out. During a remap both the holes just made AND squares that were always empty
        # are valid targets — that is what lets a newly-found bulb land in slot 11.
        self._mapping_disabled_positions = set()
        self._mapping_grid_size = len(self.light_map)   # the grid never grows during a remap
        self._mapping_assignments = []
        self._mapping_queue = []
        self._mapping_history = []
        self._mapping_excluded_disc = set()
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current = 0
        self._mapping_current_seg = 1
        self._mapping_segs = {}
        # A pulled strip keeps the direction it already had, so putting it back the same way round
        # needs no second Flip. pulled[] is placed first, so queue index == index into pulled.
        self._mapping_dirs = {}
        for q, stage_idx in enumerate(pulled):
            d = self._strip_dir.get(stage_idx)
            if d:
                self._mapping_dirs[q] = d
        # What _finish_mapping starts from instead of a blank grid.
        self._remap_retained = [None if i in self._remap_selected else ip
                                for i, ip in enumerate(self.light_map)]
        self._remap_phase = "place"
        self._mapping_grid_configured = True
        self._mapping_active = True
        self._mapping_touched_lights = True
        self._mapping_seed_queue()

        def _start_assign():
            self.set_scene("off", reason="remap-identify")
            time.sleep(0.1)
            if self._mapping_queue:
                self._light_mapping_bulb(self._mapping_current)
        threading.Thread(target=_start_assign, daemon=True).start()

    def move_light(self, src, dst, record=True):
        """Remap's quick path (2026-12-11): move the light on stage square `src` to the EMPTY square `dst`,
        right now, with no identify chase. Pick phase only. A taken square is refused (nothing is ever
        swapped by accident). Everything a normal Map re-derives is re-derived here the same way
        (driver, strip table, slots, strip directions, saved ids), the mic-light picks are cleared as
        after any remap, and the current scene is entered again once. Returns True when it moved."""
        if not self._remap_active or self._remap_phase != "pick":
            return False
        n = len(self.light_map)
        if not (0 <= src < n and 0 <= dst < n) or src == dst:
            return False
        if not self.light_map[src] or self.light_map[dst]:
            return False
        self._move_or_add(src, dst, None, record)
        return True

    def add_light(self, addr, dst):
        """Map: put a NEW light straight onto the EMPTY square `dst`. A wired one's address says which it is;
        a wireless one blinks while it is picked (identify). True when it was added."""
        if not self._remap_active or self._remap_phase != "pick":
            return False
        if addr not in self._remap_new_ips():
            return False
        if not 0 <= dst < len(self.light_map) or self.light_map[dst]:
            return False
        self._move_or_add(None, dst, addr, True)
        return True

    def _move_or_add(self, src, dst, addr, record):
        """The map change behind move_light, add_light and their undo: square `src` moves to `dst`, or
        with src None `dst` becomes `addr` (None = taken off again)."""
        self._identify_end()
        n = len(self.light_map)
        with self._scene_lock:
            self._kill()
            self._gen += 1
            try:
                new_map = list(self.light_map)
                if src is None:
                    new_map[dst] = addr
                else:
                    new_map[dst], new_map[src] = new_map[src], None
                self.light_map = new_map
                self.real = GoveeDriver(new_map)
                self.virtual.resize(n)
                self.offline_indices = {(dst if i == src else i) for i in self.offline_indices}
                self._strip_dir = {(dst if k == src else k): v for k, v in self._strip_dir.items()}
                if src is None:
                    self._strip_dir.pop(dst, None)
                self._resolve_seg_counts()
                if src is None and dst in self._strip_indices:
                    self._strip_dir[dst] = 1
                self._build_slots()
                prev_ids = load_settings().get("device_id_map", {}) or {}
                ids = {(str(dst) if k == str(src) else k): v for k, v in prev_ids.items()}
                if src is None:         # the light's serial, so it is found again on another address
                    ids.pop(str(dst), None)
                    if addr and _last_scan_ids.get(addr):
                        ids[str(dst)] = _last_scan_ids[addr]
                save_settings(new_map)
                self._clear_mic_light_picks()
                save_settings_keys(strip_dir={str(k): v for k, v in self._strip_dir.items()},
                                   device_id_map=ids)
                self._mapping_old_map = list(new_map)
                self._remap_selected = set()
                if record:
                    self._remap_moves.append((src, dst))
            finally:
                if self.current:
                    self._set_scene_locked(self.current, instant=True, reason="remap-move")

    def undo_move_light(self):
        """Put the last quick move back (the light goes back to the square it came from)."""
        if not self._remap_moves:
            return False
        src, dst = self._remap_moves[-1]
        if src is None:                 # it was added, not moved: take it off again
            self._move_or_add(None, dst, None, False)
            self._remap_moves.pop()
            return True
        if self.move_light(dst, src, record=False):
            self._remap_moves.pop()
            return True
        return False

    def cancel_remap(self):
        """Leave Remap from the PICK phase. Nothing was touched, so there is nothing to restore."""
        if not self._remap_active or self._remap_phase != "pick":
            return
        self._identify_end()
        self._remap_active = False
        self._remap_phase = None
        self._remap_selected = set()
        self._remap_scan_ips = []
        self._remap_retained = None

    def _remap_back_to_pick(self, keep_selection):
        """Shared unwind from the place phase: Cancel, and Undo with nothing placed yet. Put the
        map back exactly as it was and RESUME THE SHOW — a remap is a mid-set operation, so the
        set_scene("off") a cancelled full Map does would be a blackout in front of an audience.

        Cancel clears the selection; Undo keeps it, so you can add or drop a light and go again.
        That is the only difference between the two."""
        self._stop_mapping_loop()
        self._mapping_active = False
        self._mapping_grid_configured = False
        self._mapping_touched_lights = False
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_assignments = []
        self._mapping_queue = []
        self._mapping_history = []
        self._mapping_assigned_positions = set()
        self._mapping_disabled_positions = set()
        self._mapping_excluded_disc = set()
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current = 0
        self._mapping_current_seg = 1
        self._mapping_ips = list(self._remap_scan_ips)   # the queue goes back to being the scan
        self._mapping_error = None
        self._remap_retained = None
        self._remap_phase = "pick"
        if not keep_selection:
            self._remap_selected = set()
        self.light_map = list(self._mapping_old_map)
        if self.light_map:
            self.real = GoveeDriver(self.light_map)
            self.virtual.resize(len(self.light_map))
        self._resolve_seg_counts()
        self._build_slots()
        self.requires_remap = False
        self._end_virtual_stage()
        if self._remap_prev_color:
            self._update_staged_color(*self._remap_prev_color)
        self.set_scene(self._remap_prev_scene or "dim", reason="remap-back")

    def _clear_remap(self):
        """Remap is over (committed by _finish_mapping, or abandoned)."""
        self._remap_active = False
        self._remap_phase = None
        self._remap_selected = set()
        self._remap_scan_ips = []
        self._remap_retained = None
        self._remap_prev_scene = None
        self._remap_prev_color = None
        self._remap_moves = []

    def _new_mapping_scan(self):
        """Start a fresh scan generation. Returns its gen for the scan thread to check."""
        self._mapping_scan_stop.set()           # any older scan: stop at its next round
        self._mapping_scan_gen += 1
        self._mapping_scan_stop = threading.Event()
        return self._mapping_scan_gen

    def _abandon_mapping_scan(self):
        """Stop a running scan AND discard what it finds (Cancel, Simulate)."""
        self._mapping_scan_stop.set()
        self._mapping_scan_gen += 1

    def finish_mapping_scan(self):
        """The Done button: stop searching and keep every light found so far."""
        self._mapping_scan_stop.set()

    def find_lights(self):
        """Devices > Find lights: search the Wi-Fi until Done or nothing new turns up. The show goes on, and
        nothing on the map changes; what it finds is offered on Map (_remap_new_ips)."""
        if self._mapping_scanning:
            return
        self._mapping_scanning = True
        self._mapping_lan_off_entries = []
        self._found_ips = []
        gen = self._new_mapping_scan()

        def _run():
            try:
                _ensure_bridge_prefixes_detected()

                def _on_found(found):
                    if gen == self._mapping_scan_gen:
                        self._found_ips = list(found)
                found = discover_govee_until(self._mapping_scan_stop,
                                             hint_ips=[ip for ip in self.light_map if ip and not is_dmx(ip)],
                                             on_found=_on_found)
                if gen == self._mapping_scan_gen:       # else abandoned: the result is nobody's
                    self._found_ips = list(found)
                    self._mapping_lan_off_entries = govee_lan_off(found)
                    print(f"[Find] {len(found)} wireless light(s) answered")
            finally:
                if gen == self._mapping_scan_gen:
                    self._mapping_scanning = False
        threading.Thread(target=_run, daemon=True).start()

    # ── "Which light is this?" on the Map screen, with the show still running ────────────────
    IDENT_MAX_S = 180.0         # a page that vanished can't leave a light blinking for longer
    _ident = None               # {"idx" (None: not on the map), "ip", "stop", "thread"}
    _ident_lock = threading.RLock()

    def identify(self, idx=None, ip=None):
        """Show which light is picked: the one on square `idx`, or new wireless light `ip`. A bulb blinks, a
        strip on the map shows its green start and red end. Neither given: stop. True when one is showing."""
        with self._ident_lock:
            self._identify_end()
            if not self._remap_active or self._remap_phase != "pick":
                return False
            if idx is not None:
                ip = self.light_map[idx] if 0 <= idx < len(self.light_map) else None
            elif ip is not None and (is_dmx(ip) or ip not in self._remap_new_ips()):
                ip = None
            if not ip:
                return False
            stop = threading.Event()
            strip = idx is not None and idx in self._strip_indices and not is_dmx(ip)
            t = threading.Thread(target=self._identify_strip if strip else self._identify_blink,
                                 args=(idx, ip, stop), daemon=True)
            self._ident = {"idx": idx, "ip": ip, "stop": stop, "thread": t}
            t.start()
            return True

    def _identify_end(self):
        with self._ident_lock:
            d, self._ident = self._ident, None
        if d:
            d["stop"].set()
            d["thread"].join(timeout=2)

    def _identify_blink(self, idx, ip, stop):
        end = time.monotonic() + self.IDENT_MAX_S
        w = self._identify_white(200)
        msg = lambda c: json.dumps({"msg": {"cmd": "colorwc", "data": {
            "color": {"r": c[0], "g": c[1], "b": c[2]}, "colorTemInKelvin": 0}}}).encode()
        bright, dim = msg(w), msg((1, 1, 1))

        def show(on):
            if idx is not None:                 # on the map: the same hold as a finger on the stage picture
                self.set_ui_highlight([idx] if on else [])
                return
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                _sendto_safe(s, bright if on else dim, ip, GoveeDriver.PORT, "mapping")
            finally:
                s.close()
        on = True
        try:
            while not stop.is_set() and time.monotonic() < end:
                show(on)
                on = not on
                stop.wait(0.6)
        finally:
            show(False)

    def _identify_strip(self, idx, ip, stop):
        end = time.monotonic() + self.IDENT_MAX_S
        with self._strip_lock:
            self._strip_mapping_suppress.add(ip)        # the scene keeps drawing it, nothing sends that
        self._strip_cfg_dirty = True        # tell the strip workers now
        pos, last_hit = 0, []
        try:
            while not stop.is_set() and time.monotonic() < end:
                self.strips.frame(ip, self._strip_ends(self._seg_counts.get(idx, 2), self._strip_dir.get(idx, 1),
                                                       pos, last_hit), force=True)
                pos += 1
                stop.wait(0.167)
        finally:
            with self._strip_lock:
                self._strip_mapping_suppress.discard(ip)
            self._strip_cfg_dirty = True
            self.strips.rearm(ip)
            self._strip_worker_rearm(ip)

    def flip_strip(self, idx):
        """Map: swap which end of the strip on square `idx` is its start. Saved, and live in the scene."""
        if idx not in self._strip_indices:
            return False
        self._strip_dir[idx] = -self._strip_dir.get(idx, 1)
        save_settings_keys(strip_dir={str(k): v for k, v in self._strip_dir.items()})
        self._air_relayout(self._build_slots, reason="strip-flip")
        return True

    def set_light_segments(self, idx, n):
        """Map: how many segments the light on square `idx` is driven as, for its whole type (as in Devices)."""
        ip = self.light_map[idx] if 0 <= idx < len(self.light_map) else None
        sku = _last_scan_devices.get(ip, "") if ip and not is_dmx(ip) else ""
        if not sku:
            return None
        n = max(SEG_MIN, min(SEG_MAX, int(n)))
        was = self._ident is not None and self._ident["idx"] == idx
        self._identify_end()
        merged = dict(load_settings().get("sku_segments", {}))
        merged[sku] = n
        save_settings_keys(sku_segments=merged)
        self.strips.rearm(ip)           # a strip only takes a new length after it is woken again
        self._resolve_seg_counts_live()
        if was:
            self.identify(idx)          # as a strip or a bulb, whichever it is now
        return n

    def map_new_lights(self):
        """The lights waiting for a square, for the Map screen."""
        return [{"addr": a, "wired": is_dmx(a), "sku": "" if is_dmx(a) else _last_scan_devices.get(a, "")}
                for a in self._remap_new_ips()]

    def map_picked(self):
        """The light being shown now, with what the Map screen needs for its Flip and length controls."""
        d = self._ident
        if not d:
            return None
        i = d["idx"]
        return {"index": i, "addr": d["ip"], "wireless": not is_dmx(d["ip"]),
                "strip": i is not None and i in self._strip_indices and not is_dmx(d["ip"]),
                "segments": (self._seg_counts.get(i) or 1) if i is not None else None}

    def _stall_check(self):
        """Auto-recover a frozen rig: if a running (non-off) scene has sent no frame
        to the bulbs for STALL_S, its loop is dead or wedged — the bulbs sit on an old
        color while the UI keeps animating client-side. Respawn the current scene so
        the operator never has to manually re-command it. Cooldown prevents thrash."""
        # 'off' is static by design — it paints once and runs no frame
        # loop, so a growing frame-age is expected, not a stall. Skip them.
        if (self.current == 'off' or self._simulated or self._mapping_active
                or not self.light_map or not self.real):
            return
        age = time.monotonic() - self._last_frame_t
        if age < self.STALL_S:
            return
        now = time.monotonic()
        if now - self._last_stall_mono < 10:
            return
        self._last_stall_mono = now
        self._stall_count += 1
        self._last_stall = time.strftime("%Y-%m-%d %H:%M:%S")
        _crash_log(f"SCENE-STALL scene={self.current} no frame for {age:.1f}s — auto-restarting")
        # Scene-wide, not one light: it is the scene's own drawing that stopped. The text says
        # which scene and how long, and the Health panel shows it as written.
        _tm_event("STALL", f"{self.current.capitalize()} stopped drawing for {age:.0f}s — "
                  f"restarted it (whole stage, not one light)", sev=3, gap=0)
        threading.Thread(target=lambda: self.set_scene(self.current, reason="stall-restart"), daemon=True).start()

    def start_health_monitor(self):
        """Background loop that keeps offline_indices and lan_off fresh during normal
        use. Idempotent — safe to call from startup AND after every calibration (so
        the offline X / LAN-Control-off notice keeps updating, not just at boot).
        Uses a light targeted unicast probe of mapped IPs only (minimal RF traffic)."""
        if self._health_started:
            return
        self._health_started = True

        # Arm the unheard-gate ONCE, here, synchronously -- before any prober thread and before
        # the first scene frame, or the flood we are trying to avoid has already gone out. This
        # method is idempotent and is called again after every calibration; the _health_started
        # guard above is what stops a re-arm darkening a working stage for HEARD_GATE_MAX_S.
        # Never in the simulator (there is nothing on the wire to hear from, so the gate would
        # simply hold the fake stage dark), and never with no map (nothing to gate).
        gated = (self.real is not None and self.light_map
                 and not (self._simulated or self._sim_devices))
        if gated:
            self.real.heard_ips = frozenset()
            self.real.unheard_gate = True
            # Learn the bridged wifi's whole subnet now, not only when Map opens: the reconnect
            # scan and every reply filter use bridge_prefixes, and a /22 venue (Bryan's, and
            # the home network itself: 192.168.68.61/22) hands out 69-71.x too. One SSH, backgrounded.
            threading.Thread(target=_ensure_bridge_prefixes_detected, daemon=True).start()

        def _startup_listen():
            """Hold the scene off every mapped bulb until that bulb has answered us once.

            Why this exists. The rig is powered from one switch, so an abrupt power-off is
            followed by every bulb, the AP and the Pi coming back at the same moment. Measured
            2026-09-21: the network path itself is clean end to end (3300 probes from the Pi and
            3300 from the AP, in the same 90s window with Disco running -- zero lost on either
            side, zero UDP errors, zero receive-buffer overflows, zero NIC drops), and the send
            rate does not bother a bulb that is up and running (0% reply loss at every scene
            including Strobe). What was never true is that we waited for the bulb: the driver
            streamed colour at every mapped ADDRESS from its first frame, whether or not anything
            was behind it yet. Four of eight H14A1 bulbs coming back with LAN Control switched
            off, all of them getting identical traffic, is what a race looks like.

            This is a hypothesis, not a proven cause -- the bulbs survive being unplugged one at
            a time with the AP already up (tested 2026-09-21, all came back). What is certain is
            that we were talking into a window where nobody was listening, and this stops it.

            Cost: rounds=1 because a SINGLE reply is proof of presence -- a burst is only needed
            to prove ABSENCE, where one lost packet is indistinguishable from a dead listener
            (see _govee_probe_burst). So this holds _discovery_lock for ~0.4s per pass against
            a 2.0s cycle, which the 1.5s strip watchdog can live with for the short time it runs.
            """
            # Which of the three exits we took. Counts alone cannot tell them apart -- a rig
            # where everybody answered on the last possible pass and one that sat out the whole
            # ceiling print the identical "12 of 12". That ambiguity cost real diagnosis time on
            # 2026-09-21, when the question was whether the gate had delayed a slow boot, so the
            # reason is now part of the line.
            reason, t0 = "unknown", time.monotonic()
            try:
                deadline = t0 + self.HEARD_GATE_MAX_S
                while time.monotonic() < deadline:
                    mapped = {ip for ip in self.light_map if ip and not is_dmx(ip)}
                    if not mapped - set(self.real.heard_ips):
                        reason = "all answered"
                        return          # everyone has checked in — lift the gate early
                    silent, asked = _govee_probe_burst(sorted(mapped), rounds=1, wait_s=0.4)
                    if asked:
                        self.real.heard_ips = frozenset(
                            self.real.heard_ips | (mapped - silent))
                    time.sleep(1.6)
                reason = "%.0fs ceiling" % self.HEARD_GATE_MAX_S
            except BaseException as exc:
                # Named, then re-raised: the traceback still goes to stderr (a silently
                # swallowed probe failure is worse than a noisy one) but the log line no longer
                # looks like an ordinary lift.
                reason = "prober failed: %s" % (exc,)
                raise
            finally:
                # Always, on every path including an exception: the gate is a precaution and
                # must never be the reason the stage stays dark. See HEARD_GATE_MAX_S.
                self.real.unheard_gate = False
                still = sorted({ip for ip in self.light_map if ip and not is_dmx(ip)}
                               - set(self.real.heard_ips))
                _diag_record("HEARDGATE",
                             "lifted after %.1fs [%s] — %d of %d mapped answered; "
                             "streaming to %r unheard"
                             % (time.monotonic() - t0, reason, len(self.real.heard_ips),
                                len([ip for ip in self.light_map if ip]), still))

        if gated:
            threading.Thread(target=_startup_listen, daemon=True).start()

        def _startup_search():
            """Map's own search, run in the background for the first BOOT_SEARCH_FOR_S after
            the rig connects, until every mapped wifi light has answered somewhere.

            2026-10-28, on request: after the rig had been off for days, lights stayed lost
            until the operator opened Map, waited ~15s and hit Cancel. That scan moves nothing
            itself, but it asks hard (every 1.5s, every known light, a full sweep of the bridged
            wifi), and with _last_scan_ids filled in the slots can follow their serials. The
            health monitor's reconnect asks gently on purpose (neighbours only, 1-2 min apart,
            full sweep ~10 min apart) so it never floods a venue mid-show; at power-on the
            user is "not worried about flooding", so do the full search here instead.

            Only reads the network and moves slots to their own serial's address (the same
            _serial_moves/_move_lights the monitor uses) -- never touches the map's layout or
            the running scene."""
            t0 = time.monotonic()
            dev_id_map = load_settings().get('device_id_map', {}) or {}
            want_ids = {int(k): v for k, v in dev_id_map.items() if str(k).isdigit() and v}
            passes = 0
            while time.monotonic() - t0 < BOOT_SEARCH_FOR_S:
                if (self._mapping_active or self._mapping_scanning or self._remap_active
                        or self._simulated or self._sim_devices
                        or getattr(self, "_air", None) is not None or self.real is None):
                    time.sleep(BOOT_SEARCH_GAP_S)
                    continue        # Map owns discovery now; or there is nothing real to fix
                lm = list(self.light_map)
                wifi = {i: ip for i, ip in enumerate(lm)
                        if (ip is not None and ip not in sw._AIR_IPS and not is_dmx(ip))
                        or (ip is None and want_ids.get(i))}
                if not wifi:
                    # A fresh rig (no wifi light ever mapped, e.g. a new Mac): take in what answers,
                    # so the lights work without opening Map first (the owner, 2026-12-06).
                    passes += 1
                    stop = threading.Event()
                    threading.Timer(BOOT_SEARCH_MAX_S, stop.set).start()
                    found = discover_govee_until(stop, hint_ips=[], quiet_s=BOOT_SEARCH_QUIET_S,
                                                 max_s=BOOT_SEARCH_MAX_S)
                    stop.set()
                    if not self._adopt_new_lights(found or []):
                        time.sleep(BOOT_SEARCH_GAP_S)
                    continue
                missing = [i for i, ip in wifi.items()
                           if ip is None or ip not in self._light_heard_t]
                if not missing:
                    _diag_record("BOOT-SEARCH", "done after %.0fs, %d pass(es) -- all %d wifi "
                                 "lights answered" % (time.monotonic() - t0, passes, len(wifi)))
                    return
                passes += 1
                _ensure_bridge_prefixes_detected()
                stop = threading.Event()
                threading.Timer(BOOT_SEARCH_MAX_S, stop.set).start()
                found = discover_govee_until(
                    stop, hint_ips=[ip for ip in lm if ip] + _neighbour_ips(
                        [lm[i] for i in missing if lm[i]], RECONNECT_NEIGHBOURS),
                    quiet_s=BOOT_SEARCH_QUIET_S, max_s=BOOT_SEARCH_MAX_S)
                stop.set()
                moves = self._serial_moves(
                    lm, want_ids, {ip: _last_scan_ids.get(ip, "") for ip in found})
                if (moves and not self._mapping_active and not self._remap_active
                        and list(self.light_map) == lm):
                    self._move_lights(moves, why="boot-search")
                lm = list(self.light_map)
                now_m = time.monotonic()
                for ip in found:
                    if ip in lm:
                        self._light_heard_t[ip] = now_m
                if self.real is not None and getattr(self.real, "unheard_gate", False):
                    self.real.heard_ips = frozenset(self.real.heard_ips | set(found))
                still = [lm[i] or "L%d" % i for i in missing
                         if i < len(lm) and (lm[i] is None or lm[i] not in found)]
                _diag_record("BOOT-SEARCH", "pass %d at %.0fs: heard %d, moved %d, still "
                             "missing %r" % (passes, now_m - t0, len(found), len(moves), still))
                time.sleep(BOOT_SEARCH_GAP_S)
            _diag_record("BOOT-SEARCH", "gave up after %.0fs, %d pass(es) -- the health "
                         "monitor's reconnect carries on" % (time.monotonic() - t0, passes))

        if not (self._simulated or self._sim_devices):
            threading.Thread(target=_startup_search, daemon=True).start()

        def _monitor():
            while True:
                _loop_cpu("monitor")
                time.sleep(30)
                # One bad pass must not end health checks and auto-reconnect for the rest of
                # the night. 2026-09-25 an IndexError on light_map killed this thread silently
                # (crash.log THREAD-DEATH) and nothing re-found a moved light after that.
                try:
                    _monitor_pass()
                except Exception as exc:
                    _crash_log(f"MONITOR-PASS {type(exc).__name__}: {exc}\n"
                               + traceback.format_exc())
                    _tm_event("MONITOR", f"health pass failed: {type(exc).__name__}", sev=2)

        def _monitor_pass():
            # _sim_devices: probing 10.99.0.x would just mark every simulated light offline.
            if (not self.light_map or self._simulated or self._mapping_active
                    or self._sim_devices):
                return
            # Map can replace light_map while this pass sleeps inside a probe. Read one snapshot
            # the whole way through, so an index taken on one line is valid on the next.
            lm = list(self.light_map)
            mapped = [ip for ip in lm
                      if ip is not None and ip not in sw._AIR_IPS and not is_dmx(ip)]
            found_set = discover_govee(timeout=2.0, hint_ips=mapped, broadcast=False,
                                       none_on_skip=True)
            if found_set is None:
                return      # never asked — don't age anyone's miss counter. See none_on_skip.
            found_set = set(found_set)
            # Everything that answered has now proved it is there, which is all the
            # unheard-gate ever wanted to know. Feeding it from here as well as from
            # _startup_listen means a bulb that joins late is un-gated by the next sweep
            # even if the startup prober has already given up and gone away.
            if self.real is not None and getattr(self.real, "unheard_gate", False):
                self.real.heard_ips = frozenset(self.real.heard_ips | found_set)

            # Identity is the serial, not the address. Every answer names the device that sent
            # it, so check each slot is still talking to ITS light: after a cold start two
            # lights can trade addresses, and judged by address alone both slots look fine.
            # See _serial_moves.
            dev_id_map = load_settings().get('device_id_map', {}) or {}
            want_ids = {int(k): v for k, v in dev_id_map.items() if str(k).isdigit() and v}
            moves = self._serial_moves(
                lm, want_ids, {ip: _last_scan_ids.get(ip, "") for ip in found_set})
            if moves and not self._mapping_active and list(self.light_map) == lm:
                self._move_lights(moves, why="serial")
                lm = list(self.light_map)
                mapped = [ip for ip in lm
                          if ip is not None and ip not in sw._AIR_IPS and not is_dmx(ip)]

            # Auto-reconnect: if any device didn't respond, check whether it moved to
            # a new DHCP IP (common for bridged 192.168.68.x devices). We match by the
            # stable Govee hardware device ID captured at mapping time. A slot left with no
            # address by _serial_moves (its address went to another light) is looked for too.
            missing_ips = {ip for ip in mapped if ip not in found_set}
            vacated = [i for i, ip in enumerate(lm) if ip is None and want_ids.get(i)]
            if missing_ips or vacated:
                missing_with_id = [i for i, ip in enumerate(lm)
                                   if want_ids.get(i) and (ip is None or ip in missing_ips)]
                # Backoff. A full scan is not the cheap targeted probe above: it broadcasts,
                # ARP-sweeps br-lan AND unicasts up to BRIDGE_SWEEP_MAX addresses of the
                # bridged subnet, holding _discovery_lock for seconds. A device that is
                # missing for a REASON that rediscovery cannot fix — the usual one being a
                # bulb that came back from an abrupt power cut with LAN Control switched off,
                # which answers ping but no Govee probe, ever — otherwise re-ran that whole
                # flood every 30s forever, starving the 1.5s strip watchdog behind the same
                # lock. Measured on the rig 2026-09-20: that starvation was the dominant
                # source of bridged-rope re-arms. So back off 60s -> 120s while it keeps
                # failing, and drop straight back to eager on any success. The cap was 900s
                # until 2026-09-26: at a venue full of lossy lights the backoff sat at the cap
                # all night, so a light that genuinely moved address waited up to 15 minutes.
                # Two minutes still keeps the flood rare (the lock starvation above was a
                # 30s cadence, four times this).
                #
                # 2026-09-28: the scan itself is quiet now. It used every default, so each run
                # unicast all 254 bridged addresses (the router ARP-storms the venue's wifi for
                # every unused one -- the thing adcaf66 fixed for Map) and any light it had not
                # met before re-armed EVERY strip, a visible blink. At a 120s cadence both ran
                # all night. Now: local broadcast as before, the bridged side asks only the
                # missing lights' own addresses and their neighbours (a cold start shifts
                # addresses by one or two -- dnsmasq steps up from a MAC's "home" address when
                # it is taken), with the full sweep on every RECONNECT_FULL_SWEEP_EVERY-th run
                # for a light that moved further. A moved strip is armed fresh by _bus_attach,
                # so there is nothing for a fleet re-arm to add.
                if missing_with_id and time.time() >= self._reconnect_next_t:
                    self._reconnect_runs += 1
                    near = _neighbour_ips([lm[i] for i in missing_with_id],
                                          RECONNECT_NEIGHBOURS)
                    fresh = set(discover_govee(
                        timeout=3.0, broadcast=True, hint_ips=near, rearm_on_new=False,
                        bridge_sweep=(self._reconnect_runs % RECONNECT_FULL_SWEEP_EVERY == 0))
                        or ())
                    self._reconnect_next_t = time.time() + self._reconnect_backoff_s
                    self._reconnect_backoff_s = min(120.0, self._reconnect_backoff_s * 2)
                    mapped_set = set(mapped)
                    for pos in missing_with_id:
                        old_ip = lm[pos]
                        # Only move a slot that still holds what we measured; a remap in the
                        # meantime owns it now.
                        if (self._mapping_active or pos >= len(self.light_map)
                                or self.light_map[pos] != old_ip):
                            continue
                        expected_id = want_ids[pos]
                        for new_ip in fresh - mapped_set:
                            if _last_scan_ids.get(new_ip) == expected_id:
                                self._move_lights({pos: new_ip}, why="auto")
                                lm[pos] = new_ip
                                found_set.add(new_ip)
                                mapped_set.add(new_ip)
                                missing_ips.discard(old_ip)
                                # It worked, so the next device to go missing deserves an
                                # immediate look rather than inheriting this one's backoff.
                                self._reconnect_next_t = 0.0
                                self._reconnect_backoff_s = 60.0
                                break

            ip2mac = _ip_to_mac()          # leases + ARP — covers bulbs holding no lease
            assoc = read_wifi_signal()     # MACs currently ASSOCIATED to the AP (truth)

            # Hysteresis: a mapped bulb must miss TWO consecutive probe cycles
            # (~60s) before we alarm — a single dropped UDP packet no longer trips
            # the warning. A successful probe clears it immediately.
            confirmed = set()
            for i, ip in enumerate(lm):
                if ip is None or ip in sw._AIR_IPS or is_dmx(ip):
                    continue
                # A strip the 1.5s watchdog heard from seconds ago is answering, whatever
                # this 30s sweep just failed to hear. Same probe, same device, 20x the
                # sampling — so the watchdog wins. Without this, ordinary bursty probe loss
                # was being reported as "on Wi-Fi but LAN Control is off": 7 times in 17
                # minutes on 2026-09-21, on strips that were visibly running scenes, every
                # one clearing after exactly one tick. See _strip_answering_now.
                if ip in found_set or self._strip_answering_now(ip):
                    self._miss_counts[ip] = 0
                    self._light_heard_t[ip] = time.monotonic()
                else:
                    self._miss_counts[ip] = self._miss_counts.get(ip, 0) + 1
                if self._miss_counts[ip] >= self.HEALTH_MISS_CONFIRM:
                    confirmed.add(i)

            # Split confirmed faults by LIVE AP ASSOCIATION (authoritative), not the
            # DHCP lease file — some bulbs hold an IP with no current lease, so a
            # lease check under-reports Wi-Fi membership. Still associated → on Wi-Fi
            # but not answering LAN (LAN Control off / firmware wedge); not associated
            # → genuinely left Wi-Fi.
            # No AP table at all (we are not the AP — the normal case since the app moved to
            # the Pi) means the association test above can only ever say "not associated",
            # which would file every fault as GONE and hide the LAN-Control-off case
            # completely. Fall back to ICMP: answers ping but not the Govee probe ⇒ it is on
            # the network and simply not talking to us. See _icmp_alive.
            # Then by DURATION. Evidence says WHERE the light is; only persistence says
            # what is wrong with it. Three states, in rising order of how much we claim:
            #   not_replying — confirmed missing, but younger than LAN_OFF_CERTAIN_S. No
            #                  cause named, no advice offered. Most real drops clear here.
            #   lan_off      — on the network, and silent to every Govee probe for the whole
            #                  window. Now worth telling the operator to check the app.
            #   off_network  — not on the network, sustained. Powered off, or off Wi-Fi.
            now_m = time.monotonic()
            was_down = {i: now_m - t0 for i, t0 in self._fault_since.items()
                        if i not in confirmed}     # for the RECOVER line, read before pruning
            for i in list(self._fault_since):
                if i not in confirmed:
                    del self._fault_since[i]        # recovered — do not age a stale fault
            # One burst covering every confirmed fault at once — five back-to-back unicast
            # probes each (see _govee_probe_burst). Silence across all five is the positive
            # evidence that replaces the old five-minute wait; a single reply disproves the
            # fault outright, which is the cheapest false alarm we can possibly kill.
            burst_silent, burst_asked = _govee_probe_burst(
                [lm[i] for i in sorted(confirmed)])
            disproved = set()
            lan_off, dropped, faults, on_net_by_idx = [], [], [], {}
            for i in sorted(confirmed):
                ip = lm[i]
                if burst_asked and ip not in burst_silent:
                    # It answered five probes in a row. Whatever the 30s sweep failed to
                    # hear, this device is talking to us — clear it rather than carry a
                    # fault we have just disproved, and let the miss counter start over.
                    self._miss_counts[ip] = 0
                    self._fault_since.pop(i, None)
                    disproved.add(i)
                    continue
                entry = {"ip": ip, "mac": ip2mac.get(ip), "index": i}
                on_net = (ip2mac.get(ip) in assoc) if assoc else _icmp_alive(ip)
                on_net_by_idx[i] = on_net
                since = self._fault_since.setdefault(i, now_m)
                age = now_m - since
                # Both tests must pass. The floor stops us accusing a bulb that is merely
                # mid-reboot; the burst is what actually proves the listener is gone. With
                # no burst on the wire (lock busy) we claim nothing at all.
                if age < self.LAN_OFF_CERTAIN_S or not burst_asked:
                    state = "not_replying"
                else:
                    state = "lan_off" if on_net else "off_network"
                entry = dict(entry, state=state, since_s=round(age, 1))
                faults.append(entry)
                # lan_off/dropped stay DERIVED rather than separately computed, so the two
                # cannot disagree and nothing that already reads them breaks.
                if state == "lan_off":
                    lan_off.append(entry)
                elif state == "off_network":
                    dropped.append(entry)

            confirmed -= disproved     # before the DROP/RECOVER bookkeeping reads it
            if confirmed != self.offline_indices:
                for i in confirmed - self.offline_indices:
                    ip = lm[i]
                    mac = ip2mac.get(ip)
                    # Still associated at drop time ⇒ the link was up but the bulb
                    # stopped answering us (firmware/LAN wedge — points at something
                    # WE sent). Gone from the AP ⇒ it left Wi-Fi (RF/deauth).
                    # Same evidence the lan_off/dropped split just used, so the log and the
                    # UI can never disagree about which of the two faults this was.
                    cause = (("ASSOCIATED (link up, stopped answering — LAN Control off "
                              "in the Govee app, or firmware wedge?)"
                              if assoc else
                              "PINGS-BUT-SILENT (on the network, ignoring Govee probes — "
                              "LAN Control off in the Govee app?)")
                             if on_net_by_idx.get(i) else
                             ("GONE-FROM-AP (left Wi-Fi — RF/deauth?)" if assoc else
                              "UNREACHABLE (no ping either — off, or off Wi-Fi)"))
                    # state/age are what the UI is showing right now; cause is the raw
                    # evidence at drop time. Both on the line so the log and the panel can
                    # be read against each other -- a DROP that says state=not_replying and
                    # never reappears with state=lan_off is a false alarm, visibly.
                    st = next((f["state"] for f in faults if f["index"] == i), "?")
                    try:        # telemetry must never cost the fault bookkeeping below
                        heard = self._light_heard_t.get(ip)
                        self._note_light_drop(
                            i, cause,
                            silent_s=(time.monotonic() - heard) if heard else None)
                    except Exception:
                        pass
                    _diag_record("DROP",
                        f"L{i} {ip} mac={mac} snr={assoc.get(mac, '?')} "
                        f"state={st} age=0.0s — {cause} | "
                        f"{_diag_bulb_trend(ip, worker_driven=self._worker_driven(ip))}")
                    for ln in _ap_log_for_mac(mac):
                        _diag_record("APLOG", f"L{i} {ln}")
                    print(f"[Health] Light {i} ({ip}) went offline.")
                recovered = self.offline_indices - confirmed
                for i in recovered:
                    # offline_indices came from last pass's map, which may have been longer.
                    ip = lm[i] if i < len(lm) else None
                    try:
                        self._note_light_back(i)
                    except Exception:
                        pass
                    _diag_record("RECOVER",
                        f"L{i} {ip} back online after "
                        f"{('%.0fs' % was_down[i]) if i in was_down else '?'} | "
                        f"{_diag_bulb_trend(ip, worker_driven=self._worker_driven(ip))}")
                    print(f"[Health] Light {i} ({ip}) back online.")
                if recovered:
                    # A device that missed the initial connect scan (e.g. a strip slower
                    # to rejoin Wi-Fi than the bulbs after a reboot) got resolved with no
                    # known SKU at that point, so _resolve_seg_counts() defaulted it to a
                    # 1-segment flood (unrecognized-SKU fallback) — now that it's answered and
                    # _last_scan_devices has its real SKU, recompute so it picks up its
                    # true segment count without needing a manual Map.
                    self._resolve_seg_counts_live()
                self.offline_indices = confirmed
            self.faults = faults
            # Stop streaming at the ones we have PROVED are not listening. Rebuilt whole
            # every sweep, so a light that recovers is un-quieted by the same assignment.
            # not_replying is deliberately excluded — it is not proven, and a bulb that is
            # merely having a bad 90 seconds should keep getting the show.
            # 2026-09-28: a lan_off verdict on a BRIDGED light no longer quiets it. The burst
            # that proves "deaf" was measured on the rig's own AP (0 of 114 healthy bursts
            # missed); over a venue's wifi a healthy light answers 27-45% of probes, 0.5-2.5s
            # late, and at Bryan's (2026-09-26) the trickle is what took healthy lights off the
            # show ~50 times in 75 minutes. Sending to a bulb does not harm it
            # (bulb-send-rate-does-not-stress-the-bulbs), and the airtime a bridged bulb uses is
            # the venue's, not our AP's. Local lan_off and every off_network stay quiet.
            if self.real is not None:
                _bp = _bridge_prefixes()
                self.real.quiet_ips = frozenset(
                    f["ip"] for f in faults
                    if f["ip"] and (f["state"] == "off_network"
                                    or (f["state"] == "lan_off"
                                        and _device_net(f["ip"], _bp) == "local")))
            self.lan_off = lan_off
            self.dropped = dropped

        threading.Thread(target=_monitor, daemon=True).start()
        # React to a light joining the rig's own wifi within seconds rather than at the next
        # 30s pass. Only the real rig: the simulator has no router telling it anything.
        if self.real is not None and not (self._simulated or self._sim_devices):
            threading.Thread(target=self._net_event_loop, daemon=True).start()

        def _signal_monitor():
            # Samples the AP station table every SIGNAL_SAMPLE_S and keeps a
            # heavily-smoothed SNR per MAC (EMA) so a single noisy reading doesn't
            # swing the displayed level. iwinfo reads the existing association
            # list — no extra 2.4 GHz traffic.
            while True:
                _loop_cpu("sigmon")
                time.sleep(self.SIGNAL_SAMPLE_S)
                self._stall_check()       # catch a dead/wedged scene loop and auto-restart
                self._highlight_check()   # release a stranded hold (dropped release POST)
                (self._cached_proc_count, self._cached_worker_count,
                 self._cached_zombie_count) = _stage_lighting_process_count()  # see __init__
                self._cached_ip_to_mac = _ip_to_mac()   # see __init__ and signal_levels()
                # Refreshed BEFORE the simulated bail-out: signal_levels() reads it on every
                # /state rebuild to label each light's network, and a None here sends that call
                # back to load_settings() instead.
                self._cached_bridge_prefixes = _bridge_prefixes()
                if self._simulated:
                    continue
                try:          # a telemetry fault must not stop the signal sampling below
                    self._clash_check(_arp_macs())
                except Exception:
                    pass
                # Uplink to the bridged wifi. Sampled HERE rather than in signal_levels() for the
                # same reason the station table is: iwinfo's fork cost scales with this process's
                # RSS (~30-40ms/call) and /state rebuilds far more often than every 4s.
                self._cached_uplink = read_uplink_signal()
                raw = read_wifi_signal()
                if not raw:
                    continue
                # Only track our bulbs' MACs — read_wifi_signal() returns EVERY station on
                # the AP (guest phones included), so keying the EMA on all of them would grow
                # unboundedly over a weeks-long uptime. Cap it to the mapped bulbs.
                ip2mac = self._cached_ip_to_mac
                bulb_macs = {ip2mac.get(ip) for ip in self.light_map if ip is not None}
                bulb_macs.discard(None)
                a = self.SIGNAL_EMA_ALPHA
                for mac, snr in raw.items():
                    if mac not in bulb_macs:
                        continue
                    prev = self.signal_ema.get(mac)
                    self.signal_ema[mac] = snr if prev is None else a * snr + (1 - a) * prev
                # Drop EMA entries for MACs that are no longer mapped bulbs (post-remap).
                for mac in list(self.signal_ema):
                    if mac not in bulb_macs:
                        del self.signal_ema[mac]

        threading.Thread(target=_signal_monitor, daemon=True).start()

        def _bridge_monitor():
            # Its own thread, not a branch of _signal_monitor: one poll can take ~6s (SSH
            # timeout + 5 pings) and _signal_monitor carries the stall check, which must not
            # wait on the router. Counted under "sigmon" for CPU attribution.
            gw = None
            while True:
                _loop_cpu("sigmon")
                time.sleep(BRIDGE_POLL_S)
                if self._simulated or self._sim_devices:
                    continue
                try:
                    router = read_router_bridge()
                    gw = (router or {}).get("gateway") or gw or \
                        load_settings().get('bridge_gateway')
                    rtts = bridge_ping(gw) if gw else None
                    self._bridge_poll(router, rtts, BRIDGE_PINGS)
                    self._ingest_router_stations((router or {}).get("stations"))
                except Exception as e:
                    print("[Bridge] poll failed: %r" % (e,))

        threading.Thread(target=_bridge_monitor, daemon=True).start()

        def _diag_sampler():
            """Every DIAG_SAMPLE_S, snapshot each mapped bulb: the packet rate WE sent
            it, its SNR (reads the AP table — no extra RF), whether it holds a Wi-Fi
            lease, and whether it's answering LAN. One SAMPLE line per cycle ties our
            TX behaviour to the bulb's link health for post-mortem correlation."""
            prev_tx, prev_t = {}, time.monotonic()
            while True:
                _loop_cpu("diagsample")
                time.sleep(DIAG_SAMPLE_S)
                try:
                    if self._simulated or not self.light_map:
                        continue
                    now = time.monotonic()
                    elapsed = max(0.001, now - prev_t)
                    prev_t = now
                    lease_ips = {ip for _, ip in _dhcp_leases()}
                    # Off the router (the Pi) there is no lease file and no AP table, so every
                    # bulb read "snr=? lease=N" forever -- most of the bytes in the log. Print
                    # each field only where it can carry an answer.
                    have_leases = os.path.exists(DHCP_LEASES)
                    ip_to_mac = _ip_to_mac()
                    with _DIAG_LOCK:
                        tx_snapshot = dict(_TX_PKTS)
                    bulbs, parts = {}, []
                    for i, ip in enumerate(self.light_map):
                        if ip is None:
                            continue
                        mac = ip_to_mac.get(ip)
                        tot = tx_snapshot.get(ip, 0)
                        pps = round((tot - prev_tx.get(ip, tot)) / elapsed, 1)
                        prev_tx[ip] = tot
                        # Smoothed SNR from the engine's EMA (matches /state, no extra RF).
                        ema = self.signal_ema.get(mac) if mac else None
                        snr = int(round(ema)) if ema is not None else None
                        online = i not in self.offline_indices
                        lease = ip in lease_ips  # holds a current DHCP lease (else ARP-only)
                        bulbs[ip] = {"i": i, "mac": mac, "pps": pps, "snr": snr,
                                     "online": online, "lease": lease}
                        # snr present ⇒ associated to the AP; lease shows DHCP state;
                        # lan shows whether it's answering our commands.
                        parts.append(
                            f"L{i}({ip}) tx={pps:.1f}/s"
                            + (f" snr={snr}" if snr is not None else "")
                            + ((" lease=" + ("Y" if lease else "N")) if have_leases else "")
                            + f" lan={'Y' if online else 'N'}")
                    line = (f"SAMPLE scene={self.current} "
                            f"bps={self.tap.beat_seconds:.2f} | " + " | ".join(parts))
                    with _DIAG_LOCK:
                        _DIAG_RING.append({"ts": time.time(), "kind": "SAMPLE",
                                           "text": line,
                                           "data": {"scene": self.current, "bulbs": bulbs}})
                    _diag_write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + line)
                except Exception as e:
                    _crash_log(f"diag sampler error (continuing): {e!r}")

        threading.Thread(target=_diag_sampler, daemon=True).start()

    def _ingest_router_stations(self, stations):
        """Fold the router's station table ({mac: snr}, read over SSH by the bridge poll) into
        the same smoothed signal the AP-side monitor keeps. The Pi is not the AP, so without
        this every strip's signal read '?' in the logs and the UI. Only our own bulbs' MACs are
        kept, exactly as _signal_monitor does. Does NOT touch the fault logic (that reads
        read_wifi_signal() directly), so this changes what is shown and logged, nothing else."""
        if not stations:
            return
        ip2mac = self._cached_ip_to_mac or {}
        bulb_macs = {ip2mac.get(ip) for ip in self.light_map if ip is not None}
        bulb_macs.discard(None)
        a = self.SIGNAL_EMA_ALPHA
        for mac, snr in stations.items():
            if mac not in bulb_macs:
                continue
            prev = self.signal_ema.get(mac)
            self.signal_ema[mac] = snr if prev is None else a * snr + (1 - a) * prev
        for mac in list(self.signal_ema):
            if mac not in bulb_macs:
                del self.signal_ema[mac]

    def signal_levels(self):
        """Per stage-position smoothed signal level for the UI. Returns a list
        parallel to light_map: None where unmapped or no reading yet,
        {"snr": None, "status": "lost"} where the bulb is offline (so we report
        the loss instead of a stale last-known level), else
        {"snr": dB margin, "status": good|fair|weak}. Every entry for a mapped light also
        carries "net" ('local' or 'bridged') so the panel can say which wifi it is on.

        A BRIDGED light gets status 'bridged' and no snr, and that is a permanent property of
        where it sits, not a missing reading. SNR comes from `iwinfo <ap> assoclist` — OUR access
        point's station table. A bridged light is associated to somebody else's access point, so
        its signal figure lives in THAT router's table and there is no way to reach it from here:
        not a different command, not a longer timeout. The two ways to actually get a number for
        such a light are to move it onto the rig's own wifi, or to read the uplink health that
        every bridged light shares (see read_uplink_signal, published as `uplink`)."""
        offline = self.offline_indices
        bridge_prefixes = self._cached_bridge_prefixes
        if bridge_prefixes is None:
            bridge_prefixes = _bridge_prefixes()
        # Resolve IP→MAC via leases AND ARP: a bulb associated to the AP with a healthy
        # signal but holding no current DHCP lease must still show its level (was a
        # blind spot — lease-only keying hid half the rig from the signal display).
        # Cached (refreshed every SIGNAL_SAMPLE_S by _signal_monitor) rather than read fresh here
        # — this used to call _ip_to_mac() (DHCP leases + /proc/net/arp file reads) on every
        # /state rebuild, measured 18-50ms per call, see [[chronic-cpu-load-strip-flush-beat-pulse]].
        ip_to_mac = self._cached_ip_to_mac if self.signal_ema else {}
        out = []
        for idx, ip in enumerate(self.light_map):
            if ip is None:
                out.append(None)
                continue
            net = _device_net(ip, bridge_prefixes)
            if idx in offline:
                # Completely lost — don't keep showing the last good reading.
                out.append({"snr": None, "status": "lost", "net": net})
                continue
            if net == "bridged":
                # Structural, not a pending reading — see the docstring. Reported as its own
                # status so the panel can explain it instead of showing a blank that looks like
                # a bug, and so it never decays into a fake "lost".
                out.append({"snr": None, "status": "bridged", "net": net})
                continue
            ema = self.signal_ema.get(ip_to_mac.get(ip))
            if ema is None:
                out.append({"snr": None, "status": "pending", "net": net})
                continue
            snr = int(round(ema))
            status = ("weak" if snr < self.SIGNAL_WEAK_DB
                      else "fair" if snr < self.SIGNAL_FAIR_DB else "good")
            out.append({"snr": snr, "status": status, "net": net})
        return out

    def _adopt_new_lights(self, found):
        """Put the wifi lights in `found` on the stage, after what is mapped, but ONLY on a rig with no wifi light mapped
        yet (a fresh install; the owner 2026-12-06: "add them by themselves"). A rig someone has mapped is never changed:
        a light new to it waits for Map, as before. Nothing happens while Map, Remap, a simulation or the air test owns
        the map. Returns how many lights were added."""
        if (self._mapping_active or self._mapping_scanning or self._remap_active or self._simulated
                or self._sim_devices or getattr(self, "_air", None) is not None):
            return 0
        with _move_lights_lock:
            lm = list(self.light_map)
            if any(ip and ip not in sw._AIR_IPS and not is_dmx(ip) for ip in lm):
                return 0
            new = []
            for ip in found:
                if ip and not is_dmx(ip) and ip not in lm and ip not in new:
                    new.append(ip)
            if not new:
                return 0
            new_map = lm + new
            self.light_map = new_map
            self.real = GoveeDriver(new_map)
            self.virtual.resize(len(new_map))
            self.offline_indices = set()
            self.requires_remap = False
            self._resolve_seg_counts()
            self._build_slots()
        ids = dict(load_settings().get('device_id_map', {}) or {})
        for i, ip in enumerate(new_map):
            if ip in new and _last_scan_ids.get(ip):
                ids[str(i)] = _last_scan_ids[ip]
        save_settings(new_map)
        save_settings_keys(device_id_map=ids)
        _diag_record("AUTO-ADD", "fresh rig: %d light(s) found and put on the stage: %s" % (len(new), ", ".join(new)))
        _tm_event("AUTO-ADD", "found %d light%s and put %s on the stage. Open Map to place them."
                  % (len(new), "" if len(new) == 1 else "s", "it" if len(new) == 1 else "them"), sev=1, gap=0)
        return len(new)

    def _finish_mapping(self, keep_rest=False):
        grid_size = self._mapping_grid_size if self._mapping_grid_size > 0 else len(self._mapping_ips)
        disabled = self._mapping_disabled_positions
        # A remap re-places only the lights that were PULLED. Starting from a blank grid here —
        # which is right for a full Map — would wipe every light the operator deliberately kept.
        retained = self._remap_retained
        if retained is not None:
            new_map = [(retained[i] if i < len(retained) else None) for i in range(grid_size)]
        else:
            new_map = [None] * grid_size
        for disc_idx, stage_idx in self._mapping_assignments:
            if 0 <= stage_idx < grid_size and stage_idx not in disabled:
                new_map[stage_idx] = self._mapping_ips[disc_idx]
        kept = {}                       # stage index -> light that stays where it was
        if retained is not None:
            kept = {i: ip for i, ip in enumerate(retained) if ip}
        if keep_rest and "0.0.0.0" not in self._mapping_ips:        # (0.0.0.0: Simulate's pretend lights)
            # Left early (done_mapping): a light not reached keeps its old spot, unless something was put
            # there or it was left out on purpose.
            gone = set(new_map) | {self._mapping_ips[d] for d in self._mapping_excluded_disc}
            for i, ip in enumerate(self._mapping_old_map[:grid_size]):
                if ip and ip not in gone and new_map[i] is None and i not in disabled:
                    new_map[i] = kept[i] = ip
        # Per-segment devices: ip -> [cell per segment]. Segment 1's cell holds the IP in new_map
        # (via _mapping_assignments above); segments 2..N occupy extra cells that must be RESERVED so
        # the skipped-light fill below can't drop another device onto them.
        seg_placements = {}
        seg_disabled = {}
        reserved = set()
        for disc_idx, cells in self._mapping_seg_cells.items():
            if len(cells) != self._mapping_segs.get(
                    disc_idx, device_segments(_last_scan_devices.get(self._mapping_ips[disc_idx], ""))):
                continue   # incomplete placement — skip (device falls back to grid extension)
            ip = self._mapping_ips[disc_idx]
            valid = [c for c in cells if 0 <= c < grid_size and c not in disabled]
            if len(valid) != len(cells):
                continue
            seg_placements[ip] = valid
            reserved.update(valid)
            # Segments individually excluded ("don't use this light") got backfilled above with a
            # neighboring cell purely to keep this array the right length — that cell alias is NOT
            # a real placement, so remember which indices those are (see self._seg_disabled) or the
            # real, working LED at that physical segment would light up live despite the map
            # showing nothing there.
            excl = self._mapping_seg_excluded_idx.get(disc_idx)
            if excl:
                seg_disabled[ip] = sorted(excl)
        # There is deliberately NO backfill pass here. Until 2026-09-13 any discovered light that
        # ended the session without an assignment got dropped into the first free cell, which meant
        # a light the operator skipped could still silently reappear somewhere on the stage, and
        # "too many bulbs turned up, leave the extras out" was not expressible. A light that was
        # not placed by a tap is not on the map. `reserved` above is what keeps the (retired)
        # per-segment cells from being treated as free; it now has no consumer, and is left in
        # place with seg_placements rather than unpicking that whole retired block.
        # new_map has None for disabled/empty positions, IPs for active ones

        self._stop_mapping_loop()
        self.light_map = new_map
        self.real = GoveeDriver(new_map)
        self.virtual.resize(grid_size)
        self.offline_indices = set()
        self.requires_remap = False
        self._mapping_active = False
        self._mapping_grid_configured = False
        self._mapping_found_count = 0
        self._mapping_found_bridge = 0
        self._mapping_ips = []
        self._mapping_excluded_disc = set()
        self._mapping_awaiting_depopulate = False
        self._mapping_seg_depopulate = False
        self._mapping_seg_cells = {}
        self._mapping_seg_holes = {}
        self._mapping_seg_excluded_idx = {}
        self._mapping_current_seg = 1
        # The session is over, so it is no longer "mid-placement". This was never reset here, and
        # got away with it only because start_mapping() clears it on the way IN — but start_remap()
        # refuses while it is set (it will not cut into a Map that is already placing lights), so a
        # stale True meant Remap worked exactly once per server start and then silently did nothing.
        self._mapping_touched_lights = False
        self._end_virtual_stage()
        self._clear_remap()   # `retained` above is the local copy; the session is over
        # Resolve which mapped indices are strips (segment count > 1) and carry each strip's
        # chosen traveling-light direction onto its final stage index, then persist both so a
        # phone joining mid-show — and the next restart — sees the same spatial layout.
        # seg_placements is written async (durability), so also apply it in-memory + rebuild the
        # slot table now, or the first frames would race the disk write and fall back to extension.
        self._resolve_seg_counts()
        self._seg_placements = {ip: list(c) for ip, c in seg_placements.items()}
        self._seg_disabled = {ip: set(k) for ip, k in seg_disabled.items()}
        # _strip_dir MUST be committed BEFORE _build_slots(), not after. Root cause of the
        # 2026-09-07 report "Flip ⇄ while mapping a strip doesn't actually reverse the segment
        # order": the flip is only ever consumed by _strip_coords(), which _build_slots() calls to
        # lay out each strip's segments. This block used to run AFTER the _build_slots() below (and
        # after the one _resolve_seg_counts() does internally), so BOTH rebuilds read the PREVIOUS
        # session's _strip_dir off disk — the flip the operator had just chosen and watched the
        # chase confirm landed in memory and in settings.json, but never reached the live slot
        # table. It only took effect on the next server restart, which is exactly why it read as
        # "the button does nothing." _strip_indices is populated by _resolve_seg_counts() above, so
        # this is safe to compute here.
        strip_dir = {}
        # Retained strips first. This dict is otherwise rebuilt from THIS session's assignments
        # alone, which during a remap means every strip the operator did NOT pull silently loses
        # its direction and comes back with its segments running the wrong way, with nothing in
        # the UI to explain it. Retained lights keep their stage index, so the old keys still fit.
        for i in kept:
            if i in self._strip_indices and i in self._strip_dir:
                strip_dir[i] = self._strip_dir[i]
        for disc_idx, stage_idx in self._mapping_assignments:
            if stage_idx in self._strip_indices:
                strip_dir[stage_idx] = self._mapping_dirs.get(disc_idx, 1)
        self._strip_dir = dict(strip_dir)
        self._build_slots()
        self.first_preset()
        # Save stable device IDs so the health monitor can auto-reconnect a device
        # that came back on a new DHCP IP (common for bridged 192.168.68.x devices).
        # _last_scan_ids only knows devices that answered THIS session's scan. A light that was
        # quiet during it — asleep, or simply retained through a remap whose scan it missed —
        # would lose its stable id, and with it the health monitor's only way of finding it again
        # after a DHCP move. Carry the saved id forward for any slot whose IP did not change.
        prev_ids = load_settings().get('device_id_map', {}) or {}
        prev_map = self._mapping_old_map
        device_id_map = {}
        for i, ip in enumerate(new_map):
            if not ip:
                continue
            if _last_scan_ids.get(ip):
                device_id_map[str(i)] = _last_scan_ids[ip]
            elif i < len(prev_map) and prev_map[i] == ip and str(i) in prev_ids:
                device_id_map[str(i)] = prev_ids[str(i)]
        save_settings(new_map)
        self._clear_mic_light_picks()
        save_settings_keys(strip_dir={str(k): v for k, v in self._strip_dir.items()},
                           device_id_map=device_id_map,
                           seg_placements=seg_placements,
                           seg_disabled=seg_disabled)
        print(f"[Map] Mapping complete: {new_map}  strips={sorted(self._strip_indices)}"
              f"  strip_dir={self._strip_dir}  mapping_dirs={self._mapping_dirs}")
        self.start_health_monitor()  # keep offline/LAN-off state fresh post-calibration

        # Go straight to Pulse on a fresh map (no disco intro), starting on red.
        self._update_staged_color(255, 0, 0)
        self.set_scene("dim", reason="map-done")

    def sim_devices(self, spec, wire="loopback"):
        """Build a rig out of simulated devices: real drivers, real packets, no hardware.

        `spec` is like "4x15,1x1" — four 15-segment strips and one bulb. Session-only; nothing
        is written to settings.json.

        Two things make this different from simulate_mapping() above, and both are the whole
        point:

        1. It does NOT set self.real = None. simulate_mapping does, and the ~40 `if self.real:`
           guards then skip the entire driver — packet building, rate caps, locking, sockets —
           which makes it useless for stress testing. Here `real` is a genuine GoveeDriver and
           `strips` is the genuine StripDriver, so the 40Hz flush loop, the strip watchdog, the
           stall check, the roll pump and every scene all run for real. Only the final sendto
           is diverted (see _sendto_safe).
        2. It can actually make STRIPS. simulate_mapping can't: strip-vs-bulb is decided by
           _resolve_seg_counts looking the IP up in _last_scan_devices and calling
           device_segments(sku), and "0.0.0.0" isn't in that dict, so device_segments("")
           returns 1 and every simulated device is a flood. Rather than teach the classifier a
           new special case, seed it with real SKUs it already knows — H618F really is the
           15-segment strip on this rig, H14A1 really is a bulb — and let the existing code do
           the right thing with no new branches.

        Addresses come from 10.99.0.x: RFC1918, off the router's own subnet, so a stray packet
        can never reach somebody's real bulb."""
        self.air_test_stop("full simulation started")
        groups = []
        for part in str(spec).split(","):
            part = part.strip()
            if not part:
                continue
            count, _, seg = part.partition("x")
            # "8xdmx": eight wired DMX fixtures on a null DmxOutput (nothing leaves the Mac).
            # "2xhead": two moving heads on the same null output.
            kind = seg.strip().lower()
            groups.append((int(count), 0 if kind == "dmx" else -1 if kind == "head"
                           else int(seg or 1)))
        if not groups:
            raise ValueError("empty sim spec")

        n_dmx = sum(c for c, s_ in groups if s_ == 0)
        n_head = sum(c for c, s_ in groups if s_ == -1)
        dmx = (dmx_configure({"backend": "null", "count": n_dmx, "heads": {"count": n_head},
                              "fog": (load_settings().get("dmx") or {}).get("fog")})
               if n_dmx or n_head else None)
        dmx_addrs = iter(dmx.addresses()[:n_dmx] if dmx else ())
        head_addrs = iter(dmx.addresses()[n_dmx:] if dmx else ())
        new_map, sim_ips = [], set()
        for count, seg in groups:
            for _ in range(count):
                if seg == 0:
                    new_map.append(next(dmx_addrs))
                    continue
                if seg == -1:
                    new_map.append(next(head_addrs))
                    continue
                ip = "10.99.0.%d" % (len(new_map) + 1)
                # H618F = 15 segments, H14A1 = 1, both already in SKU_SEGMENTS. Anything else
                # gets a synthetic SKU registered in the learned-segments cache instead.
                if seg == 15 and SKU_SEGMENTS.get("H618F") == 15:   # H618F is 45 on this rig now: only reuse it if it still says 15
                    sku = "H618F"
                elif seg == 1:
                    sku = "H14A1"
                else:
                    sku = "SIM%d" % seg
                    SKU_SEGMENTS[sku] = seg
                _last_scan_devices[ip] = sku
                _last_scan_ids[ip] = "sim-%s" % ip
                new_map.append(ip)
                sim_ips.add(ip)

        # The one writer of the simulation globals, which live in strip_worker because the
        # send path does. Workers are told separately, through their config — see
        # _strip_worker_cfg — since they are separate processes and share no globals at all.
        sw.sim_set(wire if wire in ("loopback", "drop") else "loopback", sim_ips)
        self.light_map = new_map
        self.real = GoveeDriver(new_map)
        self.virtual.resize(len(new_map))
        self._resolve_seg_counts()
        self.offline_indices = set()
        self.requires_remap = False
        self._sim_devices = True
        n_strip = sum(c for c, s in groups if s > 1)
        n_seg = sum(c * s for c, s in groups if s > 1)
        print("[Sim] %d device(s): %d strip(s) / %d segments, %d bulb(s), %d DMX, %d head(s), "
              "wire=%s" % (len(new_map), n_strip, n_seg,
                           sum(c for c, s in groups if s == 1), n_dmx, n_head, sw._SIM_WIRE))
        _tm_event("SIM", "simulating %d devices (%d strip segments), wire=%s"
                  % (len(new_map), n_seg, sw._SIM_WIRE), sev=1, gap=0)
        self.set_scene("disco", reason="sim-start")
        return {"devices": len(new_map), "strips": n_strip, "segments": n_seg,
                "wire": sw._SIM_WIRE}

    def sim_off(self):
        """Drop the simulated rig. Does not attempt to re-adopt real lights — the startup
        retry loop does that on its own once _sim_devices is clear."""
        self.air_test_stop("simulation off")
        sw.sim_set(None, ())
        self._sim_devices = False
        self.light_map = []
        self.real = None
        self._resolve_seg_counts()
        _tm_event("SIM", "simulation off", sev=1, gap=0)
        return {"devices": 0}

    # ── Air load test ────────────────────────────────────────────────────────────
    # "How does the real rig cope with N more strips?" — asked of the Pi's CPU AND of the wifi.
    # Fake strips are appended to the running map and driven exactly like real ones (render,
    # slew, packet build, the workers, the 40Hz wire), and their packets really cross the air:
    # to ONE catcher machine on the wifi (a laptop running hil/air_load.py), never to a light.
    # The real lights keep their map, their cells, their driver state and their normal traffic.
    # The catcher reports what it received (air_catch_report), so the Health panel can say how
    # much of the extra traffic the air lost alongside how the real lights fared.
    AIR_MAX_STRIPS = 64
    AIR_IP_FMT = "10.98.0.%d"      # not --sim's 10.99.0.x, so the two can run together
    AIR_LOSS_WARN_PCT = 2.0        # one window at or over this is worth a Health line
    AIR_LOSS_WARN_GAP_S = 60.0

    def _air_tx_total(self):
        """Packets sent to the catcher so far, in-process path plus every worker."""
        total = float(sw._AIR_TX)
        bus = self._strip_bus
        if bus is not None:
            st = bus.stats
            for wid in range(self._strip_worker_n):
                total += st[wid * _STRIP_STAT_N + 6]
        return total

    def air_test_start(self, strips, catcher, segments=15, deadman_s=30.0, sizes=None):
        """Add `strips` fake strips of `segments` each on top of the running rig, their traffic
        sent to `catcher` = (ip, port). Calling it again while running changes the count (the
        laptop's --ramp) without ending the test. Session-only: nothing reaches settings.json.

        `sizes`, when given, is a list of segment counts used in place of `segments`, one per
        strip in order and repeated if `strips` is longer — a real rig is 4s next to 52s, not
        forty identical strips, and the per-strip cost is not linear in segments."""
        strips = int(strips)
        if not 1 <= strips <= self.AIR_MAX_STRIPS:
            raise ValueError("strips must be 1..%d" % self.AIR_MAX_STRIPS)
        if sizes:
            sizes = [int(x) for x in sizes]
            sizes = [sizes[k % len(sizes)] for k in range(strips)]
        else:
            sizes = [int(segments)] * strips
        if not all(1 <= x <= STRIP_MAX_SEGS for x in sizes):
            raise ValueError("segments must be 1..%d" % STRIP_MAX_SEGS)
        segments = sizes[0] if len(set(sizes)) == 1 else None
        try:
            catcher = (str(catcher[0]), int(catcher[1]))
            socket.inet_aton(catcher[0])
        except (TypeError, ValueError, IndexError, OSError):
            raise ValueError("catcher must be [ip, port]")
        if self._simulated or self.real is None:
            raise ValueError("air test needs a running rig (this one has no light driver)")
        if self._mapping_active:
            raise ValueError("air test refused while Map is open")
        with self._air_lock:
            prev = self._air
            real_map = (self.light_map[:self._air_tail_start] if prev is not None
                        else self.light_map)
            if not any(ip for ip in real_map):
                raise ValueError("air test needs a mapped rig")
            skus = []
            for n_seg in sizes:
                if n_seg == 15 and SKU_SEGMENTS.get("H618F") == 15:   # H618F is 45 on this rig now: only reuse it if it still says 15
                    skus.append("H618F")
                else:
                    skus.append("SIM%d" % n_seg)
                    SKU_SEGMENTS[skus[-1]] = n_seg
            ips = [self.AIR_IP_FMT % (k + 1) for k in range(strips)]

            def _attach():
                if prev is not None:
                    self._air_unmap()
                base = len(self.light_map)
                for ip, sku in zip(ips, skus):
                    _last_scan_devices[ip] = sku
                    _last_scan_ids[ip] = "air-" + ip
                # Redirect first: from here nothing addressed to 10.98.0.x can leave for real.
                sw.air_set(ips, catcher)
                self._air_tail_start = base        # before the map grows — see _n_geom
                if self.real is not None:
                    with self.real._lock:
                        self.real.strip_ips = frozenset(set(self.real.strip_ips) | set(ips))
                        self.real._ips = list(self.real._ips) + ips
                    # The unheard-gate holds the scene off any light it has never heard
                    # answer; a fake never answers, so it is let through by fiat.
                    self.real.heard_ips = frozenset(set(self.real.heard_ips) | set(ips))
                self.light_map = list(self.light_map) + ips
                self.virtual.set_length(base + len(ips))
                self._resolve_seg_counts()
                self._strip_cfg_dirty = True

            now = time.monotonic()
            if prev is None:
                # Recorded BEFORE the map changes, so that if the change fails half way there is
                # always a record of what to take back off — never fakes on the map with no
                # test to stop.
                self._air = {"ips": ips, "catcher": catcher, "segments": segments, "sizes": sizes,
                             "t0": now, "t_report": now, "deadman_s": float(deadman_s),
                             "tx_base": 0.0, "rx_base": None, "tx_last": 0.0, "rx_last": 0,
                             "tx_sum": 0.0, "rx_sum": 0.0, "worst_pct": 0.0,
                             "last_pct": None, "warn_t": None}
            else:
                prev["ips_old"] = prev["ips"]
            try:
                self._air_relayout(_attach)
            except Exception:
                # Put the real rig back whatever state the attach reached: the real map is
                # always the prefix, so truncating to it is safe from any point.
                a = self._air
                a["ips_old"] = sorted(set(ips) | set(a.get("ips_old") or a["ips"]))
                if self._air_tail_start is not None:
                    try:
                        self._air_relayout(self._air_unmap)
                    except Exception as e:
                        _crash_log("air test rollback failed: %r" % (e,))
                sw.air_set((), None)
                self._air = None
                raise
            finally:
                if self._air is not None:
                    self._air.pop("ips_old", None)
            tx0 = self._air_tx_total()
            if prev is None:
                self._air.update({"tx_base": tx0, "tx_last": tx0})
                _tm_event("SIM", "air test started: %d fake strips (%d segments) → %s"
                          % (strips, sum(sizes), catcher[0]), sev=1, gap=0)
            else:
                prev.update({"ips": ips, "catcher": catcher, "segments": segments, "sizes": sizes,
                             "t_report": now, "deadman_s": float(deadman_s)})
                _tm_event("SIM", "air test: now %d fake strips (%d segments)"
                          % (strips, sum(sizes)), sev=1, gap=0)
            print("[Air] %d fake strip(s), %d segments (%s) -> %s:%d"
                  % (strips, sum(sizes), "x%d" % segments if segments else "mixed %d-%d"
                     % (min(sizes), max(sizes)), catcher[0], catcher[1]))
            self._air_deadman_start()
            return self.air_status()

    def _air_relayout(self, mutate, reason="air-test"):
        """Run `mutate` (which grows or shrinks the map) with no scene painting, then start the
        same scene again. A running scene only picks up the slot table when it starts, so
        without the restart the fakes would never be painted; and a scene still holding slot
        numbers for strips that were just removed would index past the end and crash. The
        restart is one visible re-entry of the current scene on the real lights, at the start,
        end and each re-size of a test — never during it."""
        with self._scene_lock:
            self._kill()
            self._gen += 1        # anything the stopped thread still writes is now stale
            try:
                mutate()
            finally:
                if self.current:
                    self._set_scene_locked(self.current, instant=True, reason=reason)

    def _air_unmap(self):
        """Take the fake strips back off the map. Caller holds _air_lock and runs this inside
        _air_relayout. The real rig's entries are the prefix [0, _air_tail_start) and are kept
        exactly as they are now — including any address the reconnect path moved meanwhile."""
        base = self._air_tail_start
        a = self._air
        if base is None or a is None:
            return
        ips = set(a.get("ips_old") or a["ips"])
        self.light_map = [ip for ip in self.light_map[:base]]
        if self.real is not None:
            with self.real._lock:
                self.real._ips = list(self.real._ips[:base])
                self.real.strip_ips = frozenset(set(self.real.strip_ips) - ips)
                for d in (self.real._last, self.real._last_t, self.real._last_true,
                          self.real._resting):
                    for ip in ips:
                        d.pop(ip, None)
            self.real.heard_ips = frozenset(set(self.real.heard_ips) - ips)
        self.virtual.set_length(base)
        self._air_tail_start = None
        self._resolve_seg_counts()             # rebuilds the slots, which detaches the bus slots
        self._strip_cfg_dirty = True
        for ip in ips:
            _last_scan_devices.pop(ip, None)
            _last_scan_ids.pop(ip, None)
            self._strip_delay.pop(ip, None)
            self._miss_counts.pop(ip, None)
        # Last, so a frame already in flight for a fake strip is still caught rather than sent
        # to 10.98.0.x for real. Workers get the same change with their next config push, in the
        # same message as the detach.
        sw.air_set((), None)

    def air_test_stop(self, why=""):
        """End the test and put the rig back to exactly its real map. Safe to call when idle."""
        with self._air_lock:
            a = self._air
            if a is None:
                return {"running": False}
            summary = self._air_summary(a)
            self._air_relayout(self._air_unmap)
            self._air = None
        _tm_event("SIM", "air test ended after %s%s: %s"
                  % (_fmt_dur(time.monotonic() - a["t0"]), (" (" + why + ")") if why else "",
                     summary), sev=1, gap=0)
        print("[Air] stopped%s: %s" % ((" (" + why + ")") if why else "", summary))
        return {"running": False, "summary": summary}

    def _air_summary(self, a):
        if a["tx_sum"] <= 0:
            return "the laptop never reported what it caught"
        lost = max(0.0, 100.0 * (1.0 - a["rx_sum"] / a["tx_sum"]))
        return "%.1f%% of test messages lost overall, worst stretch %.1f%%" % (
            lost, a["worst_pct"])

    def air_catch_report(self, received):
        """The catcher's running total of packets received. Paired with our own sent count at
        this moment to give the loss over the stretch since the last report — a few ms of
        packets in flight either side is noise at a 5s report interval."""
        with self._air_lock:
            a = self._air
            if a is None:
                return {"running": False}
            received = int(received)
            tx = self._air_tx_total()
            now = time.monotonic()
            a["t_report"] = now
            if a["rx_base"] is None or received < a["rx_last"]:
                # First report, or the catcher restarted its count: start the window here.
                a["rx_base"] = received
                a["rx_last"] = received
                a["tx_last"] = tx
                return self.air_status()
            dtx = tx - a["tx_last"]
            drx = received - a["rx_last"]
            a["tx_last"], a["rx_last"] = tx, received
            if dtx > 0:
                pct = max(0.0, 100.0 * (1.0 - float(drx) / dtx))
                a["tx_sum"] += dtx
                a["rx_sum"] += min(drx, dtx)
                a["last_pct"] = pct
                a["worst_pct"] = max(a["worst_pct"], pct)
                # None, not 0.0, for "never warned": monotonic time can start near zero (it does
                # on macOS), and 0.0 would silence the first warning for a whole gap.
                if pct >= self.AIR_LOSS_WARN_PCT and (
                        a["warn_t"] is None or now - a["warn_t"] >= self.AIR_LOSS_WARN_GAP_S):
                    a["warn_t"] = now
                    _tm_event("AIR-LOSS", "air getting crowded: %.1f%% of test messages lost"
                              % pct, sev=2, gap=0)
            return self.air_status()

    def _air_strips_state(self):
        a, base = self._air, self._air_tail_start
        if a is None or base is None:
            return None
        return {"start": base, "sizes": list(a["sizes"])}

    def air_status(self):
        a = self._air
        if a is None:
            return {"running": False}
        lost = (100.0 * (1.0 - a["rx_sum"] / a["tx_sum"])) if a["tx_sum"] > 0 else None
        return {"running": True, "strips": len(a["ips"]), "segments": a["segments"],
                "sizes": list(a["sizes"]), "total_segments": sum(a["sizes"]),
                "catcher": list(a["catcher"]), "sent": int(self._air_tx_total() - a["tx_base"]),
                "loss_pct": None if lost is None else round(max(0.0, lost), 2),
                "last_loss_pct": None if a["last_pct"] is None else round(a["last_pct"], 2),
                "worst_loss_pct": round(a["worst_pct"], 2),
                "running_s": round(time.monotonic() - a["t0"], 1)}

    def _air_deadman_start(self):
        """One watcher per test: ends it when the laptop stops reporting (asleep, walked off,
        crashed), so a forgotten test can't keep loading the air all night."""
        a = self._air
        if a is None or a.get("watcher"):
            return

        def _watch(a=a):
            while True:
                time.sleep(1.0)
                with self._air_lock:
                    if self._air is not a:
                        return
                    late = time.monotonic() - a["t_report"] > a["deadman_s"]
                if late:
                    try:
                        self.air_test_stop("laptop stopped answering")
                    except Exception as e:
                        _crash_log("air test dead-man stop failed: %r" % (e,))
                    return

        a["watcher"] = True
        threading.Thread(target=_watch, name="air-deadman", daemon=True).start()

    def air_hello(self, catcher, n=5):
        """A few small packets to the catcher from a throwaway socket, so the laptop can tell
        "nothing arrives" (firewall, wrong address) apart from "the air lost it" before a test."""
        catcher = (str(catcher[0]), int(catcher[1]))
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for k in range(int(n)):
                s.sendto(b"stage-air-hello %d" % k, catcher)
                time.sleep(0.05)
        finally:
            s.close()
        return {"hello": int(n)}

    def _end_virtual_stage(self):
        """Leave Map's virtual stage. One with strips or heads in it ran on the --sim wire
        (see simulate_mapping), so switch that off too."""
        self._simulated = False
        if getattr(self, "_sim_from_map", False):
            self._sim_from_map = False
            self._sim_devices = False
            sw.sim_set(None, ())

    def simulate_mapping(self, grid_size, disabled_positions, strips=0, segments=15, heads=0):
        """Set up a virtual stage grid with no real lights — session only, not saved.

        `strips` and `heads` (picked in Map's Simulate, 2026-10-14: "choose how many moving heads,
        how many strips ... right now this seems like only able to be done in command line")
        turn that many positions into `segments`-segment strips (the first ones) and moving heads
        (the last ones). Those need real drivers -- a bulb grid with real=None can't make a strip
        or move a head -- so a mixed stage is built the --sim way (sim_devices): fake 10.99.0.x
        addresses on the diverted wire, and a null DMX output for the heads unless a real one is
        plugged in, in which case its heads are used (and really move)."""
        self._abandon_mapping_scan()
        self._stop_mapping_loop()
        self._mapping_scanning = False
        self._mapping_active = False
        self._mapping_error = None
        self._mapping_grid_configured = False
        self._mapping_grid_size = 0
        self._mapping_disabled_positions = set()
        self._mapping_found_count = 0
        self._mapping_found_bridge = 0
        self._mapping_ips = []

        disabled = set(disabled_positions)
        enabled = [i for i in range(grid_size) if i not in disabled]
        heads = max(0, min(int(heads), len(enabled), DmxOutput.HEAD_MAX))
        strips = max(0, min(int(strips), len(enabled) - heads))
        segments = max(2, min(120, int(segments)))
        if strips or heads:
            dmx = _DMX[0]
            if heads and (dmx is None or dmx.backend not in ("ola", "serial", "artnet", "plug")
                          or not dmx.heads_on or not dmx.head_starts):
                dmx = dmx_configure({"backend": "null", "count": 0, "heads": {"count": heads}})
            head_starts = list(dmx.head_starts)[:heads] if heads else []
            heads = len(head_starts)
            if segments == 15 and SKU_SEGMENTS.get("H618F") == 15:
                strip_sku = "H618F"
            else:
                strip_sku = "SIM%d" % segments
                SKU_SEGMENTS[strip_sku] = segments
            new_map, sim_ips = [None] * grid_size, set()
            for n, i in enumerate(enabled):
                if heads and n >= len(enabled) - heads:
                    new_map[i] = "dmx:%d" % head_starts[n - (len(enabled) - heads)]
                    continue
                ip = "10.99.0.%d" % (i + 1)
                _last_scan_devices[ip] = strip_sku if n < strips else "H14A1"
                _last_scan_ids[ip] = "sim-%s" % ip
                new_map[i] = ip
                sim_ips.add(ip)
            sw.sim_set("loopback", sim_ips)
            self.light_map = new_map
            self.real = GoveeDriver(new_map)
            self._sim_devices = True
            self._sim_from_map = True
        else:
            new_map = ["0.0.0.0"] * grid_size
            for i in disabled:
                if 0 <= i < grid_size:
                    new_map[i] = None
            self.light_map = new_map
            self.real = None  # no UDP sends — _set_light skips real driver when None
        self.virtual.resize(grid_size)
        self._resolve_seg_counts()
        self.offline_indices = set()
        self.requires_remap = False
        self._simulated = True
        self._mapping_touched_lights = True   # left the pre-mapping map — cancel must restore it
        print(f"[Simulate] Virtual grid: {grid_size} positions, {len(disabled)} disabled, "
              f"{strips} strip(s) x {segments} segments, {heads} moving head(s)")

        # Go straight to Pulse on a fresh map (no disco intro), starting on red.
        self._update_staged_color(255, 0, 0)
        self.set_scene("dim", reason="map-done")
