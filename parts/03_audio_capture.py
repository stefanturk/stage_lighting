class _AudioShared(ctypes.Structure):
    """Fields _AudioCaptureWorker publishes from its own OS process and AudioTempoDetector's
    properties read from the main process — see the multiprocessing design note above
    AudioTempoDetector. Plain ctypes, no lock: every field here was already read/written without
    synchronization when this was one thread among several sharing the GIL (a torn read of a
    double/bool on a 32-bit MIPS is not a new risk this refactor introduces), so a
    mp_sharedctypes.RawValue costs nothing extra over that and avoids a lock per field access
    on the router's slowest resource. pll_period/pll_bpm/confirm_count exist only to carry the
    tempo-confirm and beat-align events across the process boundary — see _beat_pulse_loop."""
    _fields_ = [
        ("locked", ctypes.c_bool),
        ("no_signal", ctypes.c_bool),
        ("audible", ctypes.c_bool),
        ("silent_for", ctypes.c_double),
        ("level", ctypes.c_double),
        ("level_raw", ctypes.c_double),
        ("kick_level_raw", ctypes.c_double),   # each dongle's own raw peak, for the level meter —
        ("snare_level_raw", ctypes.c_double),  # level_raw above is max(kick, snare), not per-channel
        ("kick_env", ctypes.c_double),          # peak of the kick onset's own smoothed envelope
                                                 # (ko_fast) reached this chunk, i.e. exactly what
                                                 # gets compared against AUDIO_KICK_ABS_THRESH — a
                                                 # blind fixed floor is how this broke once already,
                                                 # so this is now a live number, not a guess
        ("snare_onset_env", ctypes.c_double),    # peak snare-bin value seen this chunk, compared
                                                  # against AUDIO_SNARE_ONSET_ABS_THRESH — same
                                                  # live-number-not-a-guess reasoning as kick_env
        ("gate", ctypes.c_double),
        # The silence threshold the operator set, in the same 0..32767 raw units as level_raw.
        # Written by the MAIN process (from settings, and from the BPM Detect slider) and read
        # by both capture loops on every chunk -- which is the whole reason it lives here rather
        # than going through cmd_q: it has to land on a running loop with no restart and no
        # queue drain, the same way a mic light's threshold does.
        ("sound_floor", ctypes.c_double),
        ("confidence", ctypes.c_double),
        ("backlog_s", ctypes.c_double),
        ("shed_s", ctypes.c_double),
        ("warmup_active", ctypes.c_bool),
        ("last_warmup_s", ctypes.c_double),
        ("shed_rate_sps", ctypes.c_double),
        ("warmup_flaps", ctypes.c_int),
        ("clock_skew", ctypes.c_double),
        ("clock_skew_lo", ctypes.c_double),
        ("capture_busy_s", ctypes.c_double),
        ("snare_merge_calls", ctypes.c_int),
        ("snare_merge_hits", ctypes.c_int),
        ("snare_period", ctypes.c_int),
        ("snare_contrast", ctypes.c_double),
        ("snare_slot", ctypes.c_int),
        ("snare_has_anchor", ctypes.c_bool),
        ("snare_anchor_t", ctypes.c_double),
        ("pll_period", ctypes.c_double),
        ("pll_bpm", ctypes.c_double),
        ("confirm_count", ctypes.c_ulong),
        # Per-mic-light-slot presence, 0..1, written by the Ui24 reader thread in this child and
        # read by SceneEngine in the main process. Fixed at 8 rather than sized to MIC_SLOTS: the
        # struct layout has to be identical in both processes, and a length that moved with
        # settings would mean a settings edit could silently mismatch them. Eight is headroom
        # over MIC_SLOTS, which is 8 today.
        ("mic_env", ctypes.c_double * 8),
        # Raw peak per slot in the same 0..32767 int16 units as kick_level_raw / snare_level_raw,
        # and that slot's OWN open threshold in those units -- each mic light now has its own
        # threshold, not one shared with every other channel, so the meter has to carry its own
        # tick too. A meter you cannot compare against the others is a meter you cannot read.
        ("mic_level_raw", ctypes.c_double * 8),
        ("mic_threshold", ctypes.c_double * 8),
        # The same peak AFTER that slot's band filter, held for only ~0.4s instead of
        # mic_level_raw's 3s. Two separate numbers on purpose: the main page's mic meters want
        # the slow one (a glance mid-song should show the loudest recent hit), and the threshold
        # slider wants the fast one (a 3s hold makes every drag lag by three seconds). Before
        # filtering existed the slider borrowed channel_levels for that -- which is now the
        # WRONG number, because it is the unfiltered channel and the gate no longer decides on
        # it. Tuning against a bar that is not what decides is a documented failure on this rig
        # (see the peak-hold comment in ui24_audio._process), and it fails silently, as a
        # slider that does nothing sensible.
        ("mic_live_raw", ctypes.c_double * 8),
        # Live peak of EVERY input channel the mixer stream offers, regardless of assignment --
        # what the config panels draw as a meter beside each channel, so choosing the right one
        # is "watch which bar moves" instead of trial and error against a running show. Fixed at
        # 32 for the same layout reason as mic_env above; the mixer offers 30 inputs.
        ("channel_levels", ctypes.c_double * 32),
        ("channel_count", ctypes.c_int),
        # WHICH input is live, for the Health panel's SOUND tile. Written only by
        # _AudioCaptureWorker._run, at the moment it picks a device. Plain ints rather than a
        # name: a char array here would need its own length discipline across the process
        # boundary, and the parent only ever needs to turn it back into one of three words.
        ("source_kind", ctypes.c_int),   # AUDIO_SOURCE_NONE / _DESK / _AUX
        ("source_ch", ctypes.c_int),     # inputs that source is giving us (aux: 1 or 2 dongles)
        ("lost_kind", ctypes.c_int),     # the input we had before source_kind went NONE
        # Every mic light's threshold is multiplied by this before the gate compares against
        # it. Written by the MAIN process when the scene changes (0.5 on Dim, else 1.0) and read
        # by the gate on every block, for the same no-restart reason as sound_floor above. The
        # thresholds published in mic_threshold stay the operator's own numbers, so the meter
        # can draw both lines. 0.0 (zero-init) is read as 1.0.
        ("mic_thresh_scale", ctypes.c_double),
        # Whether the capture child must run the mic-light band filters (2 vox FIRs cost ~10 points of a Pi core,
        # 2026-12-11 profile). On when the mic-light switch is on (mic_master) OR a Light Controls/audio panel was open
        # in the last few seconds (mic_meter_until, wall-clock seconds), so the meters keep working. Same shared-memory
        # reasoning as sound_floor: no queue, lands on a running loop.
        ("mic_master", ctypes.c_bool),
        ("mic_meter_until", ctypes.c_double),
    ]


AUDIO_SOURCE_NONE, AUDIO_SOURCE_DESK, AUDIO_SOURCE_AUX = 0, 1, 2
AUDIO_SOURCE_NAMES = {AUDIO_SOURCE_NONE: "none", AUDIO_SOURCE_DESK: "Mixer",
                      AUDIO_SOURCE_AUX: "Aux"}


class _SilenceHeal:
    """Bounded, escalating self-heal for a capture stream that has gone deaf.

    A dongle whose mixer gain collapsed, and a capture stream alive but delivering zeros, are
    indistinguishable from a genuinely quiet room from inside this process. So there are two
    cheap recoveries — re-apply the mixer gain, then reopen the device — and the question is
    only how often to keep trying them.

    THIS STATE MUST NOT LIVE IN THE CAPTURE LOOP. It used to: `healed_gain` / `healed_reopen` /
    `silence_started` were locals of _capture_loop, guarded by a comment promising each step
    fired "at most once per silence". The reopen step's own `break` returns to _run, which calls
    _capture_loop again — so the heal reset the flags that were supposed to bound it, and an
    empty room produced a gain re-apply every 30s and a reopen every 60s all night (measured:
    66 records in 56 minutes). The counter meant to stop the loop was reset by the loop. Exactly
    the same trap the granule learning fell into, and for exactly the same reason — see
    _capture_loop's `self._lag_max_chunks` comment.

    So: escalate rather than latch off. The first pass is fast, because a dongle that dies
    mid-set has to be caught in about a minute. Each further pass through an unbroken silence
    doubles the wait, capped at AUDIO_HEAL_MAX_INTERVAL_S. Any real sound clears everything, so
    the next failure is caught at full speed again — which is what makes the slow tail safe.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        """Forget the current silence. Called when real sound is heard."""
        self._t0 = None
        self._gain_at = None
        self._reopen_at = None
        self._cycles = 0
        self._quiet_for = 0.0

    def step(self, now, no_signal):
        """Advance the heal clock. Returns "gain", "reopen", or None.

        "reopen" is the caller's cue to break out and let its _run reopen the device; because
        this object outlives that call, the escalation survives it."""
        if not no_signal:
            self.reset()
            return None
        if self._t0 is None:
            self._t0 = now
            self._gain_at = AUDIO_SIGNAL_RECHECK_S
            self._reopen_at = 2 * AUDIO_SIGNAL_RECHECK_S
        quiet_for = self._quiet_for = now - self._t0
        if self._gain_at is not None and quiet_for > self._gain_at:
            self._gain_at = None
            return "gain"
        if self._reopen_at is not None and quiet_for > self._reopen_at:
            self._cycles += 1
            # Schedule the NEXT pass relative to now, so the gap grows even though the silence
            # clock itself is never restarted — restarting it is what the old code did wrong.
            gap = min(AUDIO_HEAL_MAX_INTERVAL_S,
                      AUDIO_SIGNAL_RECHECK_S * (2 ** self._cycles))
            self._gain_at = quiet_for + gap
            self._reopen_at = quiet_for + 2 * gap
            return "reopen"
        return None

    @property
    def quiet_for(self):
        """Seconds of unbroken silence as of the last step(), SPANNING reopens — which is the
        number the AUDIO-HEAL log line should carry. The old locals restarted this clock on
        every reopen, so the log always read "silent 30s" no matter how long the room had
        actually been quiet, which is part of why the loop went unnoticed for so long."""
        return self._quiet_for


# The audio capture child is SPAWNED (a fresh interpreter), never forked -- on every platform, not
# just macOS where spawn is already the default. A forked child inherits every fd the parent has
# open at that instant, and the watchdog relaunches it mid-show, when discover_govee's UDP 4002
# probe socket is open ~2/3 of the time. That socket is SO_REUSEPORT, so the kernel then split
# strip replies between the parent and the child's never-read copy: about half the answers
# vanished, strips "missed 3 probes", and the strip watchdog re-armed (and visibly blinked) them
# ~3 times a minute until the next restart. Seen live on the Pi 2026-09-23 after a USB unplug
# crashed the child. Spawn costs ~0.2s and ~23MB on the Pi for the fresh import, per relaunch.
_AUDIO_MP = multiprocessing.get_context("spawn")


class AudioTempoDetector:
    """Main-process handle for the audio capture subsystem, which runs in its own OS process
    (see _audio_capture_entry/_AudioCaptureWorker below) instead of a thread — this is what gets
    it off the GIL the render/HTTP threads share, so a busy scene-render or a /diag poll can no
    longer stall the audio clock (see [[auto-dim-latency-is-cpu-contention-not-timers]] and
    [[router-is-4-core-multiprocessing-plan]] in memory for why this exists). Every property here
    reads straight from shared memory (_AudioShared, no lock — see its docstring), so a read from
    SceneEngine or the /state handler costs about what a plain attribute read used to.

    reset_on_silence/hint_from_tap are the two rare commands that have to run INSIDE the capture
    process (they touch the live _BeatPLL/_SnarePattern objects, which only exist there) — they
    just enqueue onto cmd_q instead of calling straight through. adopt_now is different: it only
    needs to READ the child's current lock (shared.locked/pll_bpm) and then call tap/engine
    directly, both of which live in THIS process, so it needs no round trip at all.

    poll() is the other half of the boundary: SceneEngine._beat_pulse_loop calls it once per
    ~20ms tick to drain the capture process's diag lines into /diag's ring, and to apply the two
    events the capture loop used to fire straight into tap/engine before it was a separate
    process — a fresh confirmed-kick tempo, and a fresh drum-aligned beat."""

    def __init__(self, tap, engine, device=None, snare_device=None):
        self.tap = tap
        self.engine = engine
        self.device = device   # explicit ALSA device (e.g. "plughw:1,0"), else auto-detected
        self.snare_device = snare_device  # optional dedicated snare dongle; None -> auto-detect
        self.shared = mp_sharedctypes.RawValue(_AudioShared)
        # RawValue zero-inits everything (False/0.0), which is right for every field except
        # these two — matching _AudioCaptureWorker's/_SnarePattern's own fresh-start defaults so
        # a read before the child's first published chunk isn't misleading.
        self.shared.gate = AUDIO_SOUND_FLOOR
        self.shared.sound_floor = AUDIO_SOUND_FLOOR
        self.shared.snare_period = 1
        self.shared.snare_contrast = 1.0
        self.shared.mic_thresh_scale = 1.0
        self.shared.mic_master = True            # filters run until the engine says the switch is off
        self.shared.mic_meter_until = 0.0
        # Queues come from the SPAWN context the child is launched with (see _AUDIO_MP): a
        # fork-context SemLock handed to a spawned child raises at start().
        self.cmd_q = _AUDIO_MP.Queue()
        self.diag_q = _AUDIO_MP.Queue()
        self._proc = None
        self._last_confirm_count = 0   # edge tracker for the confirmed-bpm poll, see poll()
        self._last_restart_attempt = 0.0   # watchdog cooldown, see poll()
        self._restart_times = []   # recent respawn times -> escalating backoff, see _watchdog
        # Set once we are deliberately killing the child (deploy execv, SIGTERM). One-way: the
        # process is on its way out either way, and a stale False here is what orphans a child.
        self._shutting_down = False
        self._dead_since = None   # time.time() the watchdog first saw the child dead; see _watchdog
        self._poll_tick = 0   # see poll()'s POLL_SLOW_EVERY
        # Simulator-only fake mixer; None on a real rig and on a sim that never asked for one.
        # See sim_desk_enable.
        self._sim_desk = None
        self.sim_rig = False          # --sim: the simulated mixer is the only input (see _ui24_settings)
        self._sim_desk_thread = None
        self._sim_desk_stop = threading.Event()

    # ── published fields, all backed by shared memory ──────────────────────────────────────
    @property
    def locked(self):
        return bool(self.shared.locked)

    @property
    def confidence(self):
        return self.shared.confidence

    @property
    def no_signal(self):
        return bool(self.shared.no_signal)

    @property
    def source_name(self):
        """"Mixer" (the mixer over USB), "Aux" (the dongles) or "none"."""
        return AUDIO_SOURCE_NAMES.get(self.shared.source_kind, "none")

    def _card_device(self):
        """The card the mixer input opens (ui24 "device"), as last told by set_card, else as settings.json has it."""
        dev = getattr(self, "_card_dev", None)
        if dev is None:
            dev = self._card_dev = str((load_settings().get("ui24") or {}).get("device") or "")
        return dev

    @property
    def card_name(self):
        """The input in use as people call it (2026-12-02): "Ui24", "USB Aux", a picked card's own name
        ("Scarlett 2i2 USB"), or "" when nothing is live. audio_source stays "Mixer"/"Aux"/"none" for old pages."""
        kind = self.shared.source_kind
        if kind == AUDIO_SOURCE_AUX:
            return AUX_CARD
        if kind != AUDIO_SOURCE_DESK:
            return ""
        dev = self._card_device().strip()
        if dev.lower() in ("", "ui24"):
            return "Ui24"
        return audio_map.card_name(dev) if audio_map is not None else dev

    @property
    def card_channels(self):
        """How many channels the input in use has: the mixer feed's width, USB Aux's dongles (1 or 2), 0 with none."""
        kind = self.shared.source_kind
        if kind == AUDIO_SOURCE_AUX:
            return int(self.shared.source_ch)
        if kind != AUDIO_SOURCE_DESK:
            return 0
        return int(self.shared.channel_count)

    @property
    def lost_source_name(self):
        """What we were listening to before the input went away, while it is still away: the
        Health tile says "mixer lost", not just "No input". None while anything is live."""
        if self.shared.source_kind != AUDIO_SOURCE_NONE:
            return None
        return AUDIO_SOURCE_NAMES.get(self.shared.lost_kind) if self.shared.lost_kind else None

    @property
    def source_inputs(self):
        return int(self.shared.source_ch)

    @property
    def audible(self):
        return bool(self.shared.audible)

    @property
    def silent_for(self):
        return self.shared.silent_for

    @property
    def level(self):
        return self.shared.level

    @property
    def level_raw(self):
        return self.shared.level_raw

    @property
    def mic_env(self):
        """Per-mic-slot presence, 1.0 open or 0.0 shut, as a plain list. Written by the
        Ui24 reader thread in the capture child; all zeros when there is no multichannel
        source."""
        return [float(v) for v in self.shared.mic_env]

    @property
    def mic_level_raw(self):
        """Raw peak per mic slot, same units as kick_level_raw/snare_level_raw."""
        return [float(v) for v in self.shared.mic_level_raw]

    @property
    def mic_threshold(self):
        """Each slot's OWN open threshold, in those same raw units. 0 with no source."""
        return [float(v) for v in self.shared.mic_threshold]

    @property
    def mic_threshold_scale(self):
        """What every mic threshold is multiplied by right now: 0.5 on Dim, else 1.0."""
        return float(self.shared.mic_thresh_scale or 1.0)

    def set_mic_threshold_scale(self, k):
        self.shared.mic_thresh_scale = float(k)

    def set_mic_master(self, on):
        """The mic-light switch, for the capture child: off lets it skip the band filters unless a meter is open."""
        self.shared.mic_master = bool(on)

    @property
    def mic_filters_active(self):
        """True while the capture child runs the mic band filters (switch on, or a panel pinged lately): the same test the child makes."""
        return bool(self.shared.mic_master) or time.time() < self.shared.mic_meter_until

    def note_mic_meter(self, seconds=8.0):
        """A panel with mic meters is open (the UI pings every few seconds): keep the band filters running for a while."""
        self.shared.mic_meter_until = time.time() + float(seconds)

    @property
    def mic_live_raw(self):
        """Post-filter peak per slot, short-held -- what the threshold slider is drawn against.
        Equals the raw peak for a slot whose filter is "none"."""
        return [float(v) for v in self.shared.mic_live_raw]

    @property
    def channel_levels(self):
        """Live peak of every input channel the mixer offers, in the same raw 0..32767 units as
        kick_level_raw. Empty with no multichannel source, and trimmed to the channel count the
        device actually reported rather than the struct's fixed 32 -- a meter for a channel that
        does not exist is worse than no meter."""
        n = int(self.shared.channel_count)
        return [float(v) for v in self.shared.channel_levels[:n]]

    # ── simulator-only fake mixer ───────────────────────────────────────────────────────────
    # There is no Ui24 in --sim, so channel_levels / mic_env / mic_level_raw / mic_threshold are
    # all empty and nothing about Mic Light can be exercised away from the rig. This publishes
    # into exactly the same shared-memory fields the real Ui24 reader thread writes, through the
    # REAL ui24_audio._MicGate, so every consumer downstream — the engine's hold loop, /state,
    # the meters — is handed a mixer it cannot tell from a real one.
    #
    # Reusing the shipping gate rather than reimplementing its arithmetic is the whole point: a
    # hand-rolled stand-in would only prove that the test agrees with itself.
    #
    # Hard-refused unless the rig is simulated, so this can never reach a stage.
    SIM_DESK_HZ = 20.0        # a real desk's blocks arrive at about this rate

    def sim_desk_enable(self, channels=30):
        """Start publishing a fake mixer of `channels` inputs. Idempotent; re-enabling with a
        different count resizes it."""
        if not (self.engine._simulated or self.engine._sim_devices):
            raise RuntimeError("sim mixer refused: this rig is not simulated")
        channels = max(1, min(32, int(channels)))
        import ui24_audio
        d = self._sim_desk
        if d is None:
            self._sim_desk = {"levels": [0.0] * channels,
                              "gates": [ui24_audio._MicGate() for _ in range(8)],
                              # The fake mixer drives the silence clock too. Without it
                              # shared.silent_for sits at its zero-init 0.0 forever, which reads
                              # as "sound was heard just this instant" — so every consumer that
                              # asks whether the room is quiet (Auto Dim, and Mic Light's
                              # tuning suppression) is permanently told the band is playing, and
                              # neither branch can be exercised in the simulator at all.
                              "last_sound_t": time.monotonic()}
            self._sim_desk_stop.clear()
            self._sim_desk_thread = threading.Thread(target=self._sim_desk_loop, daemon=True)
            self._sim_desk_thread.start()
        elif len(d["levels"]) != channels:
            lv = d["levels"]
            d["levels"] = (lv + [0.0] * channels)[:channels]
        self._sim_desk_publish()
        return self.sim_desk_state()

    def sim_desk_off(self):
        """Stop the fake mixer and blank everything it published, so a later real source (or a
        later test) never inherits a level this one left behind."""
        self._sim_desk_stop.set()
        self._sim_desk = None
        self._sim_desk_thread = None
        for i in range(32):
            self.shared.channel_levels[i] = 0.0
        self.shared.channel_count = 0
        self.shared.silent_for = 0.0
        for i in range(8):
            self.shared.mic_env[i] = 0.0
            self.shared.mic_level_raw[i] = 0.0
            self.shared.mic_threshold[i] = 0.0
            self.shared.mic_live_raw[i] = 0.0
        return {"sim_desk": False}

    def sim_desk_set(self, channel, level):
        """Set one channel's live peak, in the same raw 0..32767 int16 units the real mixer
        reports. Enables the mixer on first use so a test is one call, not two."""
        if self._sim_desk is None:
            self.sim_desk_enable()
        d = self._sim_desk
        ch = int(channel)
        if not 1 <= ch <= len(d["levels"]):
            raise ValueError("channel %d outside the simulated desk's 1..%d"
                             % (ch, len(d["levels"])))
        d["levels"][ch - 1] = max(0.0, float(level))
        # Publish on THIS call rather than waiting for the next tick: a test that sets a level
        # and immediately reads /state must not race a 20Hz timer.
        self._sim_desk_publish()
        return self.sim_desk_state()

    def sim_desk_state(self):
        d = self._sim_desk
        if d is None:
            return {"sim_desk": False}
        return {"sim_desk": True,
                "channels": len(d["levels"]),
                "levels": [round(v, 1) for v in d["levels"]],
                "silent_for": round(self.silent_for, 2),
                "mic_env": [round(v, 3) for v in self.mic_env],
                "mic_threshold": [round(v, 1) for v in self.mic_threshold]}

    def _sim_desk_loop(self):
        # A real mixer publishes continuously whether or not anything changed, and the gate's
        # release is a function of elapsed time — so the tick is not optional decoration, it is
        # what makes the fade behave like the real one between /sim/mic calls.
        while not self._sim_desk_stop.wait(1.0 / self.SIM_DESK_HZ):
            try:
                self._sim_desk_publish()
            except Exception:
                pass

    def _sim_desk_publish(self):
        d = self._sim_desk
        if d is None:
            return
        now = time.monotonic()
        levels = d["levels"]
        for i, v in enumerate(levels[:32]):
            self.shared.channel_levels[i] = float(v)
        self.shared.channel_count = len(levels)
        # Same floor the real capture path uses for "something is playing", so the simulated
        # room is quiet or loud by the rig's own definition rather than a second one -- and the
        # LIVE floor, so dragging the slider in --sim does what it does on the rig.
        _floor = self.shared.sound_floor or AUDIO_SOUND_FLOOR
        if any(v >= _floor for v in levels):
            d["last_sound_t"] = now
        self.shared.silent_for = now - d["last_sound_t"]
        # Slot channel and threshold come from the engine's own live config, the same place the
        # real reader gets them, so re-pointing a mic mid-test needs nothing restarted.
        cfg = list(getattr(self.engine, "_mic_lights_cfg", None) or [])
        for slot in range(8):
            sl = cfg[slot] if slot < len(cfg) else None
            ch = (sl or {}).get("channel")
            thresh = float((sl or {}).get("threshold") or 0.0)
            peak = (float(levels[ch - 1])
                    if ch is not None and 1 <= int(ch) <= len(levels) else 0.0)
            g = d["gates"][slot]
            g.update(peak, now, thresh * self.mic_threshold_scale)
            self.shared.mic_env[slot] = g.value
            self.shared.mic_level_raw[slot] = g.level_raw
            self.shared.mic_threshold[slot] = thresh
            # The sim has no band filter -- it injects a level, not a waveform -- so the live
            # number is the injected peak itself. Publishing it anyway matters: the threshold
            # slider reads mic_live_raw now, and a sim that left it at zero would make the
            # slider untestable without a mixer, which is the whole point of --sim.
            self.shared.mic_live_raw[slot] = peak

    @property
    def kick_level_raw(self):
        return self.shared.kick_level_raw

    @property
    def snare_level_raw(self):
        return self.shared.snare_level_raw

    @property
    def kick_env(self):
        return self.shared.kick_env

    @property
    def snare_onset_env(self):
        return self.shared.snare_onset_env

    @property
    def gate(self):
        return self.shared.gate

    @property
    def backlog_s(self):
        return self.shared.backlog_s

    @property
    def shed_s(self):
        return self.shared.shed_s

    @property
    def warmup_active(self):
        return bool(self.shared.warmup_active)

    @property
    def last_warmup_s(self):
        return self.shared.last_warmup_s

    @property
    def shed_rate_sps(self):
        return self.shared.shed_rate_sps

    @property
    def warmup_flaps(self):
        return self.shared.warmup_flaps

    @warmup_flaps.setter
    def warmup_flaps(self, value):
        # SceneEngine._beat_pulse_loop does `at.warmup_flaps += 1` — a plain read-modify-write on
        # shared memory, same non-atomicity this counter already had as a GIL-shared int (it's a
        # diagnostic flap count for one log line, not something a lost increment can hurt).
        self.shared.warmup_flaps = value

    @property
    def clock_skew(self):
        return self.shared.clock_skew

    @property
    def clock_skew_lo(self):
        return self.shared.clock_skew_lo

    @property
    def _capture_busy_s(self):
        return self.shared.capture_busy_s

    @property
    def _snare_merge_calls(self):
        return self.shared.snare_merge_calls

    @property
    def _snare_merge_hits(self):
        return self.shared.snare_merge_hits

    @property
    def snare_period(self):
        """Beats between snare hits, 1 when there is no pattern worth reporting."""
        return self.shared.snare_period if self.shared.locked else 1

    @property
    def snare_anchor_t(self):
        """Absolute time of the most recent beat that carried the snare, or None."""
        return (self.shared.snare_anchor_t
                if (self.shared.locked and self.shared.snare_has_anchor) else None)

    @property
    def snare_contrast(self):
        return self.shared.snare_contrast if self.shared.locked else 1.0

    @property
    def snare_slot(self):
        """Which residue mod `snare_period` carries the snare, or None when there is no pattern."""
        return (self.shared.snare_slot
                if (self.shared.locked and self.shared.snare_period > 1) else None)

    # ── lifecycle ────────────────────────────────────────────────────────────────────────────
    def _ui24_settings(self):
        """Multichannel mixer config for the capture child, read HERE in the parent.

        Read in the parent and passed explicitly rather than letting the child read settings.json
        itself: the child is SPAWNED (see _AUDIO_MP), not forked, so it re-imports this module from
        scratch, and two processes racing the same file for startup config is a bug waiting for a
        deploy to expose it. Used by both spawn sites -- start() and the watchdog's relaunch --
        so a relaunched child can never come back with different config from the one it replaced.
        """
        try:
            cfg = load_settings().get("ui24", {}) or {}
        except Exception:
            cfg = {}
        # --sim has its own simulated mixer (sim_desk_enable). The real mixer feed must not open as well: on a Mac it opens
        # whatever input the machine has (the built-in mic, ONE channel) and writes it into the same shared
        # channel_levels / channel_count, so /state alternated between the simulated mixer's 30 channels and that 1. The Mic
        # Light rows hide a slot whose channel is past channelLevels.length, so hil/test_level_meter_live.py failed
        # about every other run (4 of 8 on commit 4e33f2a, before the Follow work). main() sets sim_rig before start().
        if getattr(self, "sim_rig", False):
            cfg = dict(cfg, enabled=False)
        return cfg

    def _aux_gain_db(self):
        """Aux dongle software trim for the capture child, read in the parent for the same
        reason as _ui24_settings. settings.json aux.input_gain_db, else AUX_INPUT_GAIN_DB."""
        try:
            return float((load_settings().get("aux", {}) or {}).get("input_gain_db",
                                                                    AUX_INPUT_GAIN_DB))
        except Exception:
            return AUX_INPUT_GAIN_DB

    def start(self):
        if self._proc is not None:
            return
        # Construct + .start() BEFORE assigning to self._proc — not after. _watchdog() runs
        # concurrently on _pulse_thread from the moment SceneEngine.__init__ returns, well before
        # main() ever calls this. If self._proc were assigned first (as it briefly was), there was
        # a real window where self._proc was non-None but .is_alive() still returned False (true
        # for any Process object before .start() has run) — exactly _watchdog()'s "died, relaunch"
        # signal. That race spawned a SECOND live audio-capture child on ~every boot (confirmed
        # live on the router: two children, same parent, PIDs a moment apart, right after a clean
        # reboot with zero deploys) — doubling the audio DSP pipeline's memory/CPU footprint on a
        # router that's already ~118MB-tight, and very likely the dominant contributor to the
        # chronic OOM-killer pattern. Assigning only after .start() means _watchdog() only ever
        # observes self._proc as None (not yet started) or already-alive (fully started) — never
        # the in-between state that fooled it.
        proc = _AUDIO_MP.Process(
            target=_audio_capture_entry,
            args=(self.shared, self.cmd_q, self.diag_q, self.device, self.snare_device,
                  self._ui24_settings(), self._aux_gain_db()),
            daemon=True)
        proc.start()
        self._proc = proc

    def terminate_child(self):
        """Called right before the deploy-restart os.execv (see the /deploy handler) — os.execv
        replaces THIS process's image but does nothing to a separate child process, which would
        otherwise be silently orphaned still holding /dev/dsp open (OSS capture devices are
        exclusive-open) and block the freshly execv'd process from ever capturing again.

        Sets _shutting_down FIRST, and that ordering is the whole point: _watchdog() runs on the
        beat-pulse loop and exists to relaunch a dead capture child, so without the flag it
        races us — we terminate the child, the watchdog sees it dead ~100ms later and starts a
        replacement, and THEN execv fires and orphans the replacement. Observed live
        2026-09-08: exactly that sequence put a second ~26MB child on the box during a deploy
        and OOM-killed the new instance. Terminating a child is not the same as one dying, and
        the watchdog cannot tell the difference on its own."""
        self._shutting_down = True
        proc = self._proc
        if proc is not None:
            if proc.is_alive():
                proc.terminate()
            # Join whether or not it was still alive. The is_alive() guard used to cover this
            # join too, so a child that had ALREADY died — the OOM case, i.e. exactly the state
            # the box is in when a deploy is most likely to be a rescue — was never reaped, and
            # os.execv then carried its zombie into the new image forever (the PID survives
            # execv, so nothing else will ever wait on it). Two such zombies were still on the
            # rig after the 2026-09-08 freeze. Reaping a dead child costs nothing.
            proc.join(timeout=2.0)

    # ── commands, run inside the capture process (see _AudioCaptureWorker._run_commands) ──────
    def reset_on_silence(self, why="dim-enter"):
        try:
            self.cmd_q.put_nowait(("reset_on_silence", why))
        except Exception:
            pass

    def hint_from_tap(self, bpm, t):
        try:
            self.cmd_q.put_nowait(("hint_from_tap", bpm, t))
        except Exception:
            pass

    @property
    def sound_floor(self):
        return self.shared.sound_floor or AUDIO_SOUND_FLOOR

    def set_sound_floor(self, raw):
        """The silence threshold, in raw int16-peak units. Applies to the running capture loops
        immediately.

        Straight into shared memory rather than through cmd_q, unlike set_beat_channels and
        set_mic_slots below: those ask the child to rebuild something, this is a number the
        capture loops re-read on every chunk. No queue to fill, nothing to go wrong when the
        child is busy, and it cannot arrive out of order with a second drag of the slider."""
        raw = max(0.0, min(32767.0, float(raw)))
        self.shared.sound_floor = raw
        return raw

    def set_beat_channels(self, channels):
        """Re-point kick/snare at different mixer channels in the capture child. Best-effort:
        a full queue means the child is wedged, and the config on disk still wins at restart."""
        try:
            self.cmd_q.put_nowait(("set_beat_channels", list(channels or [])))
            return True
        except Exception:
            return False

    def set_tap_channels(self, channels):
        """The mixer channels sent to video_streamer as the show's sound (the shared audio map's stream pair). Same best-effort
        contract as set_beat_channels."""
        try:
            self.cmd_q.put_nowait(("set_tap_channels", list(channels or [])))
            return True
        except Exception:
            return False

    def set_card(self, device, beat, tap):
        """Another sound card (parts/21d_sound_cards.py): its name, kick/snare and stream channels in ONE command, so the
        switch is one rebuild. Same best-effort contract as set_beat_channels."""
        self._card_dev = str(device or "")
        try:
            self.cmd_q.put_nowait(("set_card", str(device or ""), list(beat or []), list(tap or [])))
            return True
        except Exception:
            return False

    def set_mic_slots(self, slots):
        """Re-point a mic light's channel or threshold in the capture child, mid-show. Same
        best-effort contract as set_beat_channels: a full queue means the child is wedged, and
        the config on disk still wins at restart."""
        try:
            self.cmd_q.put_nowait(("mic_cfg", [
                {"channel": s.get("channel"), "threshold": float(s.get("threshold", 50.0)),
                 # Carried here as well as into settings.json. Dropping it here would fail in
                 # the nastiest possible way: correct after a restart, silently ignored
                 # mid-show, so changing a slot's filter would appear to do nothing until the
                 # next reboot made it retroactively true.
                 "filter": s.get("filter", ui24_audio.DEFAULT_MIC_FILTER)}
                for s in (slots or [])]))
            return True
        except Exception:
            return False

    def adopt_now(self):
        """Push whatever the background listener is currently locked to straight into the rig's
        tempo — called when Auto Tap is switched ON, so the BPM snaps immediately instead of
        waiting for the next confirmed kick (which may be most of a bar away, or never if the
        track is mid-breakdown). No-op if there's no lock to adopt. Reads the child's shared state
        directly rather than round-tripping through cmd_q — tap/engine live in THIS process, so
        there's nothing the child needs to do here."""
        if not self.shared.locked or not self.shared.pll_bpm:
            return
        old_beat_s = self.tap.beat_seconds
        self.tap.set_external_bpm(round(self.shared.pll_bpm, 1))
        self.engine._rephase_on_tempo_change(old_beat_s, self.tap.beat_seconds)

    RESTART_WINDOW_S = 300.0        # respawns inside this window drive the backoff below
    RESTART_COOLDOWN_MAX_S = 60.0   # ...capped here: a box under memory pressure gets a minute
                                    # to recover between fork attempts, instead of being asked
                                    # for another 26MB child every 2 seconds.

    def _watchdog(self):
        """Relaunch the capture child if it dies unexpectedly (e.g. OOM-killed — the router's
        ~118MB RAM is tight enough that this happens for real) instead of leaving kick/snare
        silently dead until someone notices and manually restarts the whole service. start() only
        launches once (self._proc stays a dead-but-non-None Process object forever after), so this
        is the only thing that notices. 2s cooldown between attempts so a crash-loop (e.g.
        genuinely out of memory system-wide) retries at a sane rate instead of hammering fork()
        every ~20ms tick."""
        if self._shutting_down:
            return          # we killed it on purpose — see terminate_child()
        if self._proc is None or self._proc.is_alive():
            self._dead_since = None
            return
        now = time.time()
        # When this death was first noticed, for "restarted after 4s" on the timeline — the
        # backoff below can hold a relaunch back for many ticks. getattr: bare test detectors.
        if getattr(self, "_dead_since", None) is None:
            self._dead_since = now
        # Escalating backoff, not a flat 2s. The flat retry was fine for a one-off death and
        # actively harmful for the case that actually happens on this box: when the child is
        # OOM-killed, the system is out of memory, and forking a fresh ~26MB child every 2s is
        # the worst possible response — each attempt competes for the memory whose absence
        # caused the kill. Observed 2026-09-08 as a spiral: repeated kills, load average 36,
        # HTTP dead, SSH timing out. Strip workers already had this lesson (see
        # _strip_worker_watch's cooldown); the audio child never got it.
        # Deliberately backs off rather than giving up like the strip workers do — kick/snare IS
        # the rig, so it keeps trying forever, just at a rate the box can survive.
        self._restart_times = [t for t in self._restart_times
                               if now - t <= self.RESTART_WINDOW_S][-16:]
        cooldown = min(self.RESTART_COOLDOWN_MAX_S,
                       2.0 * (2 ** len(self._restart_times)))
        if now - self._last_restart_attempt < cooldown:
            return
        self._last_restart_attempt = now
        self._restart_times.append(now)
        _crash_log(f"AUDIO-CAPTURE-DIED exitcode={self._proc.exitcode} — relaunching "
                   f"(attempt {len(self._restart_times)} in {self.RESTART_WINDOW_S:.0f}s, "
                   f"next backoff {cooldown:.0f}s)")
        # Reap it before dropping the reference. multiprocessing does not do this for us here:
        # the dead Process object is about to be overwritten, and nothing ever calls join() or
        # is_alive() on it again, so the kernel keeps the entry as a ZOMBIE — holding its pid and
        # pipe fds. One is harmless; one per OOM kill is the spiral's fuel (5 zombies and 29 fds
        # in the parent when the rig froze, against 16 fds healthy). join() on an
        # already-exited child returns immediately; the timeout is pure paranoia.
        try:
            self._proc.join(timeout=1.0)
        except Exception:
            pass
        # Until now a relaunch left no counted trace anywhere — the child would die (OOM is the
        # usual cause on this box) and come back with only a crash.log line to show for it.
        _tm_event("AUDIO-RESTART",
                  f"Sound input crashed (exit {self._proc.exitcode}) — restarted after "
                  f"{_fmt_dur(now - self._dead_since)}", sev=3, gap=0)
        # Same start()-before-assign ordering as start() above, for the same reason.
        proc = _AUDIO_MP.Process(
            target=_audio_capture_entry,
            args=(self.shared, self.cmd_q, self.diag_q, self.device, self.snare_device,
                  self._ui24_settings(), self._aux_gain_db()),
            daemon=True)
        proc.start()
        self._proc = proc

    # _watchdog()'s is_alive() and diag_q draining both cost a real syscall each (multiprocessing
    # primitives, not free in-process checks) — measured live 2026-08-28 at ~0.5-1.1ms and
    # ~2-3ms respectively, EVEN WHEN THE QUEUE IS EMPTY (get_nowait() on a multiprocessing.Queue
    # still polls the underlying pipe). At every-tick (~20ms/50Hz) cadence that was the dominant
    # cost of _beat_pulse_loop (see [[chronic-cpu-load-strip-flush-beat-pulse]]). Neither needs
    # that cadence: the watchdog's own restart has a 2s cooldown regardless, and diag_q only
    # feeds the human-facing /diag debug log. Only every POLL_SLOW_EVERY'th tick pays this cost;
    # the actual real-time beat-sync reads below (confirm_count/snare_anchor, plain shared-memory
    # ctypes reads, no syscall) still run every tick, unchanged.
    POLL_SLOW_EVERY = 5   # ~100ms cadence at the loop's nominal 20ms tick

    def poll(self):
        """Called once per SceneEngine._beat_pulse_loop tick (~20ms, see there)."""
        self._poll_tick += 1
        if self._poll_tick % self.POLL_SLOW_EVERY == 0:
            self._watchdog()
            n = 0
            while n < 50:
                try:
                    ts, kind, text, data = self.diag_q.get_nowait()
                except queue.Empty:
                    break
                with _DIAG_LOCK:
                    _DIAG_RING.append({"ts": ts, "kind": kind, "text": text, "data": data})
                # Mirror the ones that mean "the audio path was hurting" onto the session
                # timeline. This reuses the queue the child already writes to — the drain
                # costs 2-3ms per call even when empty (which is why POLL_SLOW_EVERY exists),
                # so a second IPC channel for this would be a real regression.
                if kind in _TM_AUDIO_EVENT_KINDS:
                    _tm_event(kind, text, sev=_TM_AUDIO_EVENT_KINDS[kind])
                n += 1

        confirm_count = self.shared.confirm_count
        if confirm_count != self._last_confirm_count:
            self._last_confirm_count = confirm_count
            # Only DRIVE the rig's tempo while Auto Tap is the selected source — the detector
            # itself runs continuously (see AudioTempoDetector.start) so the lock is already warm
            # whenever the user flips the toggle on (see adopt_now).
            if self.engine.tempo_source == "audio":
                old_beat_s = self.tap.beat_seconds
                self.tap.set_external_bpm(round(self.shared.pll_bpm, 1))
                self.engine._rephase_on_tempo_change(old_beat_s, self.tap.beat_seconds)

        if self.shared.snare_has_anchor and self.engine.tempo_source == "audio":
            # _align_to_audio_beat rate-limits itself (AUDIO_ALIGN_INTERVAL_S) — safe to call
            # every tick with whatever the child last published.
            self.engine._align_to_audio_beat(self.shared.snare_anchor_t, self.shared.pll_period,
                                             self.shared.confidence)


def _watch_parent(parent_pid, poll_s=2.0, exit_fn=None, getppid=None, sleep=None):
    """Run in the capture child (a thread): leave when the parent that started us is gone. A parent that is killed or force-quit leaves
    its child behind, still reading the mixer and sending the show's sound to the video app: 2026-12-08, a Mac had 15 of them, 16 senders
    at once, 16 times the sound. When the parent dies the child is handed to process 1, so its parent id changes."""
    exit_fn = exit_fn or os._exit
    getppid = getppid or os.getppid
    sleep = sleep or time.sleep
    while True:
        sleep(poll_s)
        if getppid() != parent_pid:
            exit_fn(0)
            return


def _audio_capture_entry(shared, cmd_q, diag_q, device, snare_device, ui24_cfg=None,
                         aux_gain_db=AUX_INPUT_GAIN_DB):
    """multiprocessing.Process target: runs _AudioCaptureWorker for the life of the child
    process. Rebinds this PROCESS's own copy of the module-level _diag_record so every existing
    _diag_record(...) call inside the worker (unchanged from before this refactor) transparently
    crosses into the main process's /diag ring via diag_q, instead of writing into a _DIAG_RING
    only this process can ever see. Only rebinding a global, not a call-site change, is what
    keeps the DSP code below byte-for-byte the logic it always was."""
    global _diag_record
    def _child_diag_record(kind, text, data=None, to_disk=True):
        ts = time.time()
        try:
            diag_q.put_nowait((ts, kind, text, data or {}))
        except Exception:
            pass   # a full/broken queue must never crash the audio process
        if to_disk:
            _diag_write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))} {kind} {text}")
    _diag_record = _child_diag_record
    threading.Thread(target=_watch_parent, args=(os.getppid(),), name="parent-watch", daemon=True).start()
    worker = _AudioCaptureWorker(shared, cmd_q, device, snare_device, ui24_cfg, aux_gain_db)
    worker.run_forever()


class _AudioCaptureWorker:
    """Runs in its OWN OS process (see _audio_capture_entry/AudioTempoDetector.start below),
    captures mono audio from /dev/dsp, and runs it through kick/high-band onset detection and a
    phase-locked beat clock. Everything below is unchanged from when this ran as a thread in the
    main process EXCEPT: published fields go through self.shared (an _AudioShared struct in
    shared memory, see there) instead of plain instance attributes, and the direct calls into
    TapTempo/SceneEngine on a confirmed kick / aligned beat are replaced with writes to
    shared.confirm_count/pll_bpm/snare_anchor_t — SceneEngine._beat_pulse_loop polls those once
    per ~20ms tick and makes the actual tap.set_external_bpm/_rephase_on_tempo_change/
    _align_to_audio_beat calls itself, since tap/engine live in the main process, not here.

    Listening runs CONTINUOUSLY from startup, regardless of engine.tempo_source; only the output
    is gated on tempo_source == "audio" (now checked by the main-process poller, not here). That
    way flipping Auto Tap on adopts a lock the detector has already had for the whole song
    (adopt_now) instead of bootstrapping from cold every time."""

    def __init__(self, shared, cmd_q, device=None, snare_device=None, ui24_cfg=None,
                 aux_gain_db=AUX_INPUT_GAIN_DB):
        self.shared = shared
        # Linear factor for the aux dongles only (a str /dev/dsp device); see AUX_INPUT_GAIN_DB.
        self._aux_gain = 10 ** (float(aux_gain_db) / 20.0)
        self.cmd_q = cmd_q
        self.ui24_cfg = ui24_cfg or {}   # multichannel mixer feed; see ui24_audio.open_source
        set_desk_card(self.ui24_cfg.get("device") or "")     # a picked sound card is never taken for an aux dongle
        self._tell_tap_multitrack()
        self._ui24 = None
        self._ui24_next_try = 0.0       # monotonic cooldown; replaces a one-shot latch that never
                                        # retried a failed open again for the life of the process
        # Both capture threads (kick and snare) call _ui24_source(), and the command thread
        # tears the source down on a beat-channel repoint. Unlocked, a mixer unplug made BOTH
        # capture threads see feeds_closed and close the same Ui24Source at once -> PortAudio
        # "double free or corruption", exit -6 (Pi, 2026-09-23). One owner of the teardown.
        self._ui24_lock = threading.RLock()
        self._aux_gen = 0               # USB Aux: bumped when which dongle is left/kick changes, so both dongle loops reopen
        self._ui24_error_since = None   # monotonic time the live source started erroring, so a dead
                                        # stream (mixer unplugged) gets rebuilt rather than handed
                                        # back broken forever. See _ui24_source.
        self._desk_hint_warned = False  # one-shot: the mixer hint matched no USB-Audio card. See
                                        # _usb_desk_present -- a silent mismatch would quietly
                                        # disable hot-plug switching for the whole process.
        self.device = device   # explicit ALSA device (e.g. "plughw:1,0"), else auto-detected
        self.snare_device = snare_device  # optional dedicated snare dongle; None -> auto-detect
                                  # AUDIO_DSP_DEVICE_SNARE, and if that's absent too, snare stays
                                  # derived from the kick device's own buffer (today's behavior)
        self._enabled = True   # the worker's own life IS the child process's life — nothing in
                                  # the codebase ever calls the old stop()/start() toggle (grepped
                                  # 2026-08-25), so this only ever needs to be True; kept as a flag
                                  # (not `while True`) purely so the existing loop bodies below
                                  # didn't need touching.
        self._thread = None
        self._proc = None
        self._snare_thread = None   # second capture thread, only runs when a snare dongle exists
        self._snare_proc = None
        self._cmd_thread = None
        self._snare_bins_ext = deque()  # (time, peak) fed by _snare_capture_loop, consumed by
                                  # _capture_loop exactly like its own local snare_bins deque
        self._snare_level_raw = 0     # raw broadband peak from the snare dongle's own chunk, so
        self._snare_level_t = 0.0     # _capture_loop's silence gate can hear it too (see there)
        self._snare_lag_max_chunks = None   # learned backlog threshold, snare dongle's own
        self._pll = None          # live _BeatPLL while capturing — see _capture_loop/hint_from_tap
        self._tap_confirm_t = 0.0 # wall time of the last manual-tap seed — see hint_from_tap
        self.heard_sound_ever = False  # has the mic EVER cleared the gate since capture started?
                                  # The honest "is this mic alive" test. Without it, a dead or
                                  # unplugged dongle reports no_signal 8s after boot and would drag
                                  # the rig into the Auto Dim fallback forever. Worker-local only —
                                  # nothing outside this process ever reads it.
        self._benign_reopen = False  # see _capture_loop's self-heal `break` and _run: True only
                                  # for the routine "silent 60s+, reopening the device" self-heal,
                                  # never for a real capture error — lets _run preserve
                                  # heard_sound_ever across it instead of wiping it (see _run).
        self._snare = None        # live _SnarePattern while capturing
        # Self-heal clocks, one per capture stream. On the INSTANCE, not in the capture loops,
        # because the reopen step ends those loops — see _SilenceHeal's docstring for the bug
        # this caused (66 heals in 56 minutes in an empty room).
        self._heal = _SilenceHeal()
        self._heal_snare = _SilenceHeal()
        self._lag_max_chunks = None   # learned capture-backlog threshold; see _capture_loop
        self._learn_bursts = []       # partial granule-learning progress (see _capture_loop) —
                                  # an instance attribute, not a function-local, so a device
                                  # reopen mid-measurement RESUMES instead of restarting from
                                  # zero. Under real sustained load the outer capture loop can
                                  # iterate slowly enough that AUDIO_CAPTURE_LEARN_ITERS takes
                                  # much longer than the ~60s self-heal reopen interval, and a
                                  # local list used to lose all progress on every single one of
                                  # those reopens — live-confirmed 2026-08-24: a ~6+ minute live
                                  # drum test never once learned lag_max_chunks, so backlog grew
                                  # past 6s with shed staying frozen at 0 the entire time.
        self.warmup_started_at = None   # worker-local; only last_warmup_s/shed_rate_sps (in
                                  # `shared`) are published once an episode completes
        self._warmup_shed_at_start = 0.0
        self._warmup_last_behind_wall = 0.0
        # Which input the learned granule above belongs to, and every other input's. The mixer
        # and the aux dongles deliver in very different granules (measured on the Pi 2026-09-23:
        # mixer 0.016s, dongle 0.512s), so a ceiling learned on one is wrong for the other — see
        # _swap_granule.
        self._granule_dev = None
        self._granule_saved = {}
        self._snare_granule_dev = None
        self._snare_granule_saved = {}

    @staticmethod
    def _granule_key(device):
        """The input a learned granule belongs to: the dongle's /dev/dsp path, or "desk" for the
        Ui24 (whose consumer objects are rebuilt on every reopen, so the object is no key)."""
        return device if isinstance(device, str) else "desk"

    def _swap_granule(self, device, snare=False):
        """Point the learned backlog ceiling at `device`'s own, before its capture loop reads it.

        The granule is learned once per INPUT, not once per process. "Once per process" was right
        while the rig only ever had one kind of input, and it is what stops the ~60s self-heal
        reopen from resetting the learning (see _capture_loop). But hot-swapping mixer -> aux
        (2026-09-23) kept the desk's 0.19s ceiling on a dongle that delivers 0.51s at a time, so
        every burst was cut to 0.19s and 0.32s thrown away — 0.64s of every second, on both
        streams, for as long as aux ran. A reopen of the SAME input keeps its values, so the
        self-heal case is unchanged; a different input restores its own, or learns fresh
        (learning drops nothing).

        The first input ever seen adopts whatever is already set, so a caller that pre-seeds the
        ceiling (the hil tests do) is not overridden."""
        key = self._granule_key(device)
        if snare:
            if self._snare_granule_dev is None:
                self._snare_granule_dev = key
            elif key != self._snare_granule_dev:
                self._snare_granule_saved[self._snare_granule_dev] = self._snare_lag_max_chunks
                self._snare_lag_max_chunks = self._snare_granule_saved.get(key)
                self._snare_granule_dev = key
            return
        if self._granule_dev is None:
            self._granule_dev = key
        elif key != self._granule_dev:
            self._granule_saved[self._granule_dev] = (self._lag_max_chunks, self._learn_bursts)
            self._lag_max_chunks, self._learn_bursts = self._granule_saved.get(key, (None, []))
            self._granule_dev = key

    def run_forever(self):
        """Child-process entry point (see _audio_capture_entry): starts the kick-capture,
        snare-capture, and command-drain loops as threads WITHIN this one process — exactly the
        two capture threads that used to run in the main process, now sharing a GIL only with
        each other and with nothing that renders light or serves HTTP."""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._snare_thread = threading.Thread(target=self._run_snare, daemon=True)
        self._snare_thread.start()
        self._run_commands()   # blocks forever on the main thread of this process

    def _run_commands(self):
        """Drains the rare main->child commands (a manual TAP, Auto Dim's reset_on_silence) —
        see AudioTempoDetector.hint_from_tap/reset_on_silence in the main process, which just
        enqueue onto cmd_q rather than calling these methods directly, since self._pll/self._snare
        live only in this process."""
        while True:
            try:
                msg = self.cmd_q.get(timeout=0.5)
            except queue.Empty:
                continue
            kind = msg[0]
            if kind == "hint_from_tap":
                self.hint_from_tap(msg[1], msg[2])
            elif kind == "reset_on_silence":
                self.reset_on_silence(msg[1])
            elif kind == "set_beat_channels":
                self.set_beat_channels(msg[1])
            elif kind == "set_tap_channels":
                self.set_tap_channels(msg[1])
            elif kind == "set_card":
                self.set_card(msg[1], msg[2], msg[3])
            elif kind == "mic_cfg":
                # Applied straight to the live source: channel and threshold take effect without
                # reopening the stream, so a mic can be re-aimed while the band is playing.
                if self._ui24 is not None:
                    try:
                        self._ui24.set_mic_slots(msg[1])
                    except Exception:
                        pass
                self.ui24_cfg = dict(self.ui24_cfg, mic_lights=msg[1])

    def set_beat_channels(self, channels):
        """Re-point kick/snare at different mixer channels without restarting the engine.

        The channels are baked into Ui24Source at open (they index the block's columns), so the
        source has to be rebuilt. Closing it closes the kick and snare consumers with it, which
        makes both capture loops see EOF and fall back to _find_device() -- the same path a
        replugged cable takes, reusing the self-heal rather than inventing a second one. Without
        this, picking a channel in the UI did nothing until the next restart, which looks
        exactly like having picked the wrong channel."""
        chans = [int(c) for c in (channels or [])]
        if not chans or chans == [int(c) for c in self.ui24_cfg.get("beat_channels", [])]:
            return
        self.ui24_cfg = dict(self.ui24_cfg, beat_channels=chans)
        _diag_record("AUDIO-HEAL", "beat channels -> %s, rebuilding source" % (chans,))
        self._aux_changed()
        self._rebuild_ui24_source()

    def set_tap_channels(self, channels):
        """The shared audio map's stream pair changed (2026-12-02): the mixer channels sent to video_streamer are set when the
        source opens (ui24_audio.Ui24Source sets TAP.channels), so it is rebuilt the same way as for kick/snare. Re-sending
        the same pair, or none, must never interrupt the show."""
        chans = [int(c) for c in (channels or [])]
        if not chans or chans == [int(c) for c in self.ui24_cfg.get("video_tap_channels", [7, 8])]:
            return
        self.ui24_cfg = dict(self.ui24_cfg, video_tap_channels=chans)
        _diag_record("AUDIO-HEAL", "stream channels -> %s, rebuilding source" % (chans,))
        self._aux_changed()
        self._rebuild_ui24_source()

    def set_card(self, device, beat, tap):
        """Open another sound card (2026-12-02, group 3 step 4) with that card's own kick/snare and stream channels: one
        rebuild, the same path as a kick/snare change. The same card and channels again never interrupt the show."""
        cfg = dict(self.ui24_cfg, device=device or "Ui24", enabled=True)   # a picked card is listened to, even on a rig started with it off
        if beat:
            cfg["beat_channels"] = [int(c) for c in beat]
        if tap:
            cfg["video_tap_channels"] = [int(c) for c in tap]
        keys = ("device", "enabled", "beat_channels", "video_tap_channels")
        if all(cfg.get(k) == self.ui24_cfg.get(k) for k in keys):
            return
        was_aux = is_aux_card(self.ui24_cfg.get("device"))
        self.ui24_cfg = cfg
        set_desk_card(cfg["device"])
        self._tell_tap_multitrack()
        _diag_record("AUDIO-HEAL", "sound card -> %s (kick/snare %s, stream %s), rebuilding source"
                     % (cfg["device"], cfg.get("beat_channels"), cfg.get("video_tap_channels")))
        if was_aux or is_aux_card(cfg["device"]):
            self._aux_gen += 1          # onto, off or within USB Aux: the dongle loops reopen with the new order
            self._ui24_next_try = 0.0   # back to the mixer: try it at once
        self._rebuild_ui24_source()

    def _tell_tap_multitrack(self):
        """Which channels the recorder gets. Ui24Source sets it when the mixer opens; on USB Aux that never happens, and USB Aux's
        own recording (VideoTap._aux_record) is off while the list is empty, so it is set from the settings here (2026-12-03)."""
        try:
            import ui24_audio
            ui24_audio.TAP.multitrack = ui24_audio.parse_multitrack(self.ui24_cfg or {})
        except Exception:
            pass

    def _aux_changed(self):
        if is_aux_card(self.ui24_cfg.get("device")):
            self._aux_gen += 1

    def _aux_dongle(self, i):
        """The /dev/dsp node of the kick (i=0) or snare (i=1) dongle, or None. On USB Aux the map's kick/snare say which
        dongle is which ([2, 1] = swapped); otherwise the first is the kick, as always."""
        cfg = self.ui24_cfg or {}
        if is_aux_card(cfg.get("device")):
            beat = [int(c) for c in (cfg.get("beat_channels") or [])]
            if sorted(beat) == [1, 2]:
                i = beat[i] - 1
        return _dongle_dsp_path(i, AUDIO_DSP_DEVICE_SNARE if i else AUDIO_DSP_DEVICE_KICK)

    def _aux_side(self, device):
        """Which side of the stream a dongle is (0 left, 1 right). On USB Aux the map's stream pair says ([2, 1] = swapped)."""
        cfg = self.ui24_cfg or {}
        left = 0
        if is_aux_card(cfg.get("device")):
            tap = [int(c) for c in (cfg.get("video_tap_channels") or [])]
            if tap and tap[0] in (1, 2):
                left = tap[0] - 1
        paths = _detect_usb_dongle_dsp_paths()
        if len(paths) < 2:
            return 0
        return 0 if device == paths[left] else 1

    def _rebuild_ui24_source(self):
        """Close the open mixer source so both capture loops reopen it with self.ui24_cfg, at once (no cooldown)."""
        with self._ui24_lock:
            src = self._ui24
            if src is None:
                return      # nothing open yet; the next open picks up the new config anyway
            try:
                src.close()
            except Exception:
                pass
            self._ui24 = None
            self._ui24_error_since = None
            self._ui24_next_try = 0.0

    def hint_from_tap(self, bpm, t):
        """A manual TAP while the listener is running: hand it to the PLL as an authoritative
        setpoint (see _BeatPLL.seed_from_tap). Works in manual mode too — it primes the lock so
        Auto Tap is already on the right tempo when it gets switched on."""
        pll = self._pll
        if pll is None:
            return
        if pll.seed_from_tap(bpm, t):
            # A tap counts as a beat confirmation for the lock-drop timer too, otherwise the
            # capture loop tears the fresh lock down on its very next chunk whenever the room is
            # quiet (last_confirmed still sitting back before the silence started).
            self._tap_confirm_t = t
            self.shared.locked = True
            self.shared.confidence = pll.confidence
            _diag_record("AUDIO-SEED", f"tap seeded bpm={bpm:.1f}")

    def reset_on_silence(self, why="dim-enter"):
        """Called the moment Auto Dim genuinely parks the stage (SceneEngine._enter_pulse_fallback)
        — the room has, by that already-tuned judgment, actually gone quiet, not just paused
        between hits.

        Without this, the room going quiet DIDN'T stop the detector trusting its old read: `locked`
        and `confidence` only zero out after AUDIO_LOCK_DROP_S (up to ~12s at high confidence, via
        AUDIO_LOCK_DROP_CONF_SCALE) — several times slower than Auto Dim's own ~3.5s door-to-door
        silence judgment — and even then, `_BeatPLL.bpm_hist` (the whole basis of `.confidence`,
        see its docstring) is deliberately NOT cleared on an ordinary re-bootstrap, so a kick or two
        after the room comes back can snap confidence straight back to whatever it was before the
        gap, on whatever grid — right or an octave off — that was last playing. Measured live:
        after a real stop, the very next lock reported high confidence within a couple of seconds,
        and twice re-locked onto double the true tempo right after.

        This does not touch `pll.period`/`.phase` — the free-running grid stays as a reasonable
        starting guess for what's about to resume (per _BeatPLL's own docstring, it's built to
        persist gently rather than reset on every hit) — but it has to EARN its confidence back
        through fresh bpm_hist evidence instead of inheriting trust from before the gap, and the
        tap octave anchor is released exactly as it already is on the slower no_signal path (the
        operator's tap described the song that just ended)."""
        self.shared.locked = False
        self.shared.confidence = 0.0
        pll = self._pll
        if pll is not None:
            pll.bpm_hist.clear()
            pll.release_tap_octave(why)
        snare = self._snare
        if snare is not None:
            snare.reset()

    def _find_device(self):
        """Detect whether the USB audio dongle's OSS-compat /dev/dsp node is present (created by
        kmod-usb-audio + snd_pcm_oss once the dongle is plugged in)."""
        src = self._ui24_source()
        if src is not None:
            return src.kick
        if ossaudiodev is None:
            return None
        if self.device:
            return self.device if os.path.exists(self.device) else None
        device = self._aux_dongle(0)
        return device if device and os.path.exists(device) else None

    def _zero_desk_levels(self):
        """Blank the desk-only readouts the moment the mixer goes away.

        mic_env / mic_level_raw / mic_live_raw / channel_levels have exactly one writer -- the
        Ui24 reader thread -- so a mixer that dies leaves every mic light latched at whatever it
        was showing and every input meter frozen on its last bar. Zeroing here is what makes an
        unplug LOOK like an unplug in the UI instead of like a room that is still singing.
        Nothing else publishes these, so there is no writer to race with."""
        for i in range(8):
            self.shared.mic_env[i] = 0.0
            self.shared.mic_level_raw[i] = 0.0
            self.shared.mic_live_raw[i] = 0.0
        for i in range(self.shared.channel_count):
            self.shared.channel_levels[i] = 0.0
        self.shared.channel_count = 0

    def _ui24_source(self):
        """The multichannel mixer feed, opened lazily and rebuilt on death, or None.

        A failed open is retried every AUDIO_UI24_RETRY_S (the same 5s cadence _find_device
        already polls the plain /dev/dsp path on) rather than only once ever. The old one-shot
        latch meant a mixer that was not up yet at boot, or any transient open failure, killed
        the feed for the rest of the process's life.

        A LIVE source can go dead too: unplugging the USB interface leaves Ui24Source._run()
        raising on every stream.read() forever against the same sounddevice handle, so replugging
        the cable does nothing -- that handle is still bound to a device index that is gone. Once
        .error has stayed set for AUDIO_UI24_DEAD_S the source is closed and reopened from
        scratch. The delay is what separates an unplug from a hiccup; Ui24Source._run clears
        .error on any successful block, so a hiccup never reaches this branch.

        Serialised on _ui24_lock: the second capture thread to arrive after an unplug must find
        the source already rebuilt (or None), never close the one the first thread is closing."""
        with self._ui24_lock:
            return self._ui24_source_locked()

    def _ui24_source_locked(self):
        now = time.monotonic()
        if self._ui24 is not None:
            # A closed beat feed is terminal and gets no grace period: unlike a read error, a
            # pipe does not come back. The capture loops close their own handle on the way out
            # (right for /dev/dsp, which reopens by path; fatal for a _Consumer, which cannot),
            # so ANY exit from a capture loop -- including the routine 60s silence self-heal --
            # leaves this source handing back a dead fd forever if it is not rebuilt here.
            if self._ui24.feeds_closed:
                _diag_record("AUDIO-HEAL", "ui24 beat feed closed, rebuilding source")
                try:
                    self._ui24.close()
                except Exception:
                    pass
                self._zero_desk_levels()
                self._ui24 = None
                self._ui24_error_since = None
                self._ui24_next_try = 0.0   # fall straight through to the reopen below
            elif self._ui24.stalled(AUDIO_UI24_STALL_S):
                # reads stopped without an error (the mixer vanished and PortAudio spun on the dead card): rebuild now, no grace
                _diag_record("AUDIO-HEAL", "ui24 reads stopped for over %.0fs, rebuilding" % AUDIO_UI24_STALL_S)
                try:
                    self._ui24.close()
                except Exception:
                    pass
                self._zero_desk_levels()
                self._ui24 = None
                self._ui24_error_since = None
                self._ui24_next_try = 0.0
            elif self._ui24.error is None:
                self._ui24_error_since = None
                return self._ui24
            elif self._ui24_error_since is None:
                self._ui24_error_since = now
                return self._ui24   # first sighting of the error -- start the grace clock
            elif now - self._ui24_error_since < AUDIO_UI24_DEAD_S:
                return self._ui24   # still inside the grace window -- may yet recover on its own
            else:
                _diag_record("AUDIO-HEAL", "ui24 source dead (%s), rebuilding" % self._ui24.error)
                try:
                    self._ui24.close()
                except Exception:
                    pass
                self._zero_desk_levels()
                self._ui24 = None
                self._ui24_error_since = None
                self._ui24_next_try = 0.0   # rebuild now, not after another cooldown
        if now < self._ui24_next_try:
            return None
        if is_aux_card(self.ui24_cfg.get("device")):
            return None                 # USB Aux is the pick: the dongles, not the mixer
        self._ui24_next_try = now + AUDIO_UI24_RETRY_S
        if not (self.ui24_cfg or {}).get("enabled", True):    # ui24_audio.desk_on; the module is imported just below
            return None
        try:
            import ui24_audio
        except Exception as e:
            _diag_record("AUDIO-ERR", "ui24 module unavailable: %r" % (e,))
            return None
        src, err = ui24_audio.open_source(self.ui24_cfg)
        if src is None:
            _diag_record("AUDIO-ERR", "ui24 source not opened: %s" % err)
            return None
        shared = self.shared

        def _publish(values, raws, thresholds, lives=None):
            for i, v in enumerate(values[:8]):
                shared.mic_env[i] = float(v)
            for i, v in enumerate(raws[:8]):
                shared.mic_level_raw[i] = float(v)
            for i, v in enumerate(thresholds[:8]):
                shared.mic_threshold[i] = float(v)
            for i, v in enumerate((lives or raws)[:8]):
                shared.mic_live_raw[i] = float(v)

        def _publish_levels(levels):
            n = min(len(levels), 32)
            for i in range(n):
                shared.channel_levels[i] = float(levels[i])
            shared.channel_count = n

        src.on_mic = _publish
        src.on_levels = _publish_levels
        src.on_diag = lambda text: _diag_record("UI24-READ", text)    # logging only: slow mixer reads, for video_streamer's 2 s holes (2026-11-29)
        src.thresh_scale = lambda: shared.mic_thresh_scale or 1.0
        src.mic_needed = lambda: bool(shared.mic_master) or time.time() < shared.mic_meter_until
        self._ui24 = src
        _diag_record("AUDIO-HEAL", "ui24 source open: beat=%s mode=%s mics=%s"
                     % (src.beat_channels, src.beat_mode,
                        [(s["channel"], s["threshold"]) for s in src.mic_slots
                         if s["channel"] is not None]))
        return src

    def _open_capture(self, device):
        """A Ui24 consumer is already handle-shaped (see ui24_audio._Consumer) and is handed
        back untouched; anything else is a /dev/dsp path to open. This is the ONLY place that
        has to know the difference -- the capture loops below are unchanged."""
        if not isinstance(device, str):
            return device
        return ossaudiodev.open(device, "r")

    def _heal_step(self, heal, device, now, silent):
        """Advance a silence self-heal clock -- but only for a /dev/dsp dongle.

        A Ui24 consumer is skipped outright. Neither recovery means anything for it: there is no
        mixer gain to re-apply (the log read "re-applying mixer gain -> None"), and a "reopen"
        closes a pipe that cannot reopen, so _ui24_source() has to rebuild the whole source. Worse,
        the kick and snare loops each carry their own clock and share that one source, so each
        reopen knocked the OTHER loop onto a closed fd a few seconds later. Measured on the Pi
        2026-09-14, ~60s into a quiet room: ~12s of AUDIO-ERR / rebuild / 3s _run sleep / 1.87s
        AUDIO-LAG drop, during which nothing was listening. Music that came back inside that
        window waited seconds to un-dim; music that came back before the 60s mark was instant --
        the "Auto Dim falls asleep after a while" report.

        A dead mixer is not left undetected by this: Ui24Source.error (read failures, held
        AUDIO_UI24_DEAD_S) and feeds_closed already rebuild it, and neither is a guess from
        silence."""
        if not isinstance(device, str):
            return None
        return heal.step(now, silent)

    def _find_snare_device(self):
        """Detect the optional dedicated snare dongle. Absent -> callers fall back to deriving
        the snare signal from the kick device's own buffer, exactly as before this dongle
        existed."""
        src = self._ui24_source()
        if src is not None:
            # None in "mixed" mode (a stereo DJ feed, where the beat cannot be split out). The
            # caller already handles an absent snare device by deriving the snare from the kick
            # buffer, which is exactly right for a mixed source -- no new code for that case.
            return src.snare
        if ossaudiodev is None:
            return None
        if self.snare_device:
            return self.snare_device if os.path.exists(self.snare_device) else None
        device = self._aux_dongle(1)
        return device if device and os.path.exists(device) else None

    def _usb_desk_present(self):
        """Cheap "has the Ui24 been plugged in?" probe: one /proc/asound/cards read, no PortAudio.

        Deliberately NOT `_ui24_source()`. That opens the mixer for real, and on a miss
        ui24_audio._find_device pays a full PortAudio _terminate()/_initialize() to defeat its
        cached device list -- hundreds of milliseconds, inside the realtime capture loop, which
        would splice the audio timeline and show up as AUDIO-LAG drops every recheck. This runs
        first so that price is only ever paid when there is actually something new to open.

        The match is the same hint ui24_audio.Ui24Source uses (cfg["device"], default "Ui24"),
        looked for in the ALSA card name. That the mixer appears in this file at all is already
        relied on by _detect_usb_dongle_dsp_paths, which excludes it BY THAT NAME.

        A card list we cannot read at all (no /proc, i.e. not Linux) answers True: better to fall
        through to the real open than to disable switching entirely on an unknown box.
        """
        text = _asound_cards_text()
        if text is None:
            return True
        hint = ((self.ui24_cfg or {}).get("device") or "Ui24").lower()
        usb = [ln.strip() for ln in text.splitlines()
               if ln.strip() and ln.strip()[0].isdigit() and "USB-Audio" in ln]
        if any(hint in ln.lower() for ln in usb):
            return True
        # A hint that matches nothing would silently disable hot-plug switching forever, and
        # "the USB still needs a restart" is exactly the bug this whole path exists to kill. Say
        # so once per process, naming what WAS there, so it is a log line and not a mystery.
        if usb and not self._desk_hint_warned:
            self._desk_hint_warned = True
            # AUDIO-SOURCE-DBG, not AUDIO-SOURCE: an unplugged mixer trips this too (only the
            # aux dongle is listed), so on Health it read as an error during every replug. It is
            # a debugging line and stays in /diag and the log.
            _diag_record("AUDIO-SOURCE-DBG",
                         "desk hint %r matches no USB-Audio card; saw %s" % (hint, usb))
        return False

    def _better_source_available(self, device):
        """True when we are on the aux dongle and the Ui24 mixer is now open and live.

        One-directional on purpose. The mixer is the preferred source (that is what _find_device
        has always said), so it preempts a working dongle; a dongle never preempts the mixer. A
        mixer that DIES is already handled without this -- Ui24Source.error / feeds_closed rebuild
        it in _ui24_source(), and a closed _Consumer pipe hands the capture loop an empty read,
        which it already treats as "device closed/unplugged" and breaks on.
        """
        if not isinstance(device, str):
            return False        # already on the mixer; nothing outranks it
        if not ui24_audio.desk_on(self.ui24_cfg) or is_aux_card(self.ui24_cfg.get("device")):
            return False
        if not self._usb_desk_present():
            return False
        return self._ui24_source() is not None

    def _no_device_silence(self, gone_since):
        """Keep the published audio picture honest while there is nothing to listen to.

        Every other writer of these fields is a capture loop, so when no device can be opened
        they simply STOP being written and hold whatever they said at the instant the cable came
        out. Auto Dim reads `silent_for` (see AUDIO_DIM_QUIET_S) and would keep reading the last
        loud value for ever, which is the "it appears to unsilence the rig because levels are
        pinned high" half of the 2026-09-21 unplug report: the stall break below ends the loop,
        but something still has to say the room has gone quiet.

        Deliberately the opposite of the carry-over in _run's restart path. That case is a
        reopen of a device that is still there and says nothing new about the room; this one is
        "we cannot hear anything at all", which is real evidence of silence and is what the
        stage should act on."""
        self.shared.silent_for = max(0.0, time.time() - gone_since)
        self.shared.level = 0.0
        self.shared.audible = False
        self.shared.no_signal = True
        for i in range(8):
            self.shared.mic_env[i] = 0.0
            self.shared.mic_level_raw[i] = 0.0
            self.shared.mic_live_raw[i] = 0.0
        for i in range(self.shared.channel_count):
            self.shared.channel_levels[i] = 0.0

    def _publish_source(self, device):
        """Say which input is live, and put a change of input on the timeline.

        Same desk-vs-dongle test _better_source_available uses: _find_device hands back the Ui24
        consumer object for the mixer and a /dev/dsp path STRING for a dongle. Called once per
        device (re)open, so a routine self-heal reopen of the same input changes nothing and
        emits nothing — only a real change of what we are listening to does."""
        was = self.shared.source_kind
        if not device:
            kind, ch = AUDIO_SOURCE_NONE, 0
        elif not isinstance(device, str):
            kind, ch = AUDIO_SOURCE_DESK, 1
        else:
            kind = AUDIO_SOURCE_AUX
            # _find_snare_device's dongle half, without its mixer half: that would re-ask
            # _ui24_source, which on a miss is the expensive PortAudio re-init this loop avoids.
            if self.snare_device:
                snare = self.snare_device
            else:
                snare = self._aux_dongle(1)
            ch = 2 if snare and os.path.exists(snare) else 1
        self.shared.source_ch = ch
        if kind == was:
            return
        self.shared.source_kind = kind
        # How long the rig had nothing to listen to, for the "listening to …" line that ends
        # it. getattr: set only here, and bare test workers never run __init__.
        gone_t = getattr(self, "_source_gone_t", None)
        if kind == AUDIO_SOURCE_NONE:
            self._source_gone_t = time.monotonic()
            self.shared.lost_kind = was
            _diag_record("AUDIO-GONE", "lost the %s input" % AUDIO_SOURCE_NAMES[was])
        else:
            self._source_gone_t = None
            dev = str((getattr(self, "ui24_cfg", None) or {}).get("device") or "").strip()
            label = AUX_CARD if kind == AUDIO_SOURCE_AUX else (
                dev if kind == AUDIO_SOURCE_DESK and dev.lower() not in ("", "ui24") else AUDIO_SOURCE_NAMES[kind])
            _diag_record("AUDIO-SOURCE", "listening to %s%s%s" % (
                label,
                " (%d inputs)" % ch if kind == AUDIO_SOURCE_AUX else "",
                (" — no sound for %s" % _fmt_dur(time.monotonic() - gone_t))
                if gone_t is not None else ""))

    def _run(self):
        gone_since = None
        while self._enabled:
            device = self._find_device()
            try:
                self._publish_source(device)
            except Exception:
                pass            # a readout; it must never be what stops us listening
            if not device:
                if gone_since is None:
                    gone_since = time.time()
                self._no_device_silence(gone_since)
                time.sleep(5)   # no dongle plugged in yet — keep polling, never crash the rig
                continue
            gone_since = None
            self._benign_reopen = False
            try:
                self._capture_loop(device)
            except Exception as e:
                _diag_record("AUDIO-ERR", f"capture loop error: {e!r}")
                self._benign_reopen = False   # a real crash always re-earns heard_sound_ever
            if self.shared.locked:
                self.shared.locked = False
                _diag_record("AUDIO-DROP", "capture stopped")
            self.shared.no_signal = False
            self.shared.audible = False
            # Deliberately NOT resetting self.silent_for to 0.0 here. It used to be, on EVERY
            # capture-loop restart including the routine "silent 60s+, reopening" self-heal —
            # which handed Auto Dim's _beat_pulse_loop a fake "sound just happened" reading
            # (silent_for==0.0, satisfying `sound = silent_for < AUDIO_DIM_SOUND_S`) every time
            # the device reopened, even in total silence. Live-confirmed 2026-08-24: this alone
            # explained a spurious dim-exit-resumed every ~60-90s, always right around a
            # "reopening" log line, always with the SCENE line's own level snapshot at noise
            # floor. A restart is not news about the room (same principle as heard_sound_ever
            # below and the quiet_since/loud_since hold already applied elsewhere) — silent_for
            # simply carries over whatever it already was; the capture loop's own first real
            # read will correct it either way within one chunk.
            # The routine "silent 60s+, reopening the device" self-heal already proves the room
            # was quiet — it is not news, and must not erase that evidence. Only a genuine error
            # or a real device loss (the "device closed/unplugged" break) should force re-earning
            # heard_sound_ever; wiping it on every benign reopen instead silently prevented Auto
            # Dim from ever arming during a long quiet spell (each ~60s reopen reset the clock
            # before the 1.4s entry debounce could ever complete), live-confirmed 2026-08-24.
            if not self._benign_reopen:
                self.heard_sound_ever = False
            self.shared.level = 0.0
            self.shared.confidence = 0.0
            if self._enabled:
                time.sleep(3)   # dongle may have been unplugged/replugged — keep retrying

    def _run_snare(self):
        """Sibling of _run() for the optional dedicated snare dongle. Idles harmlessly forever
        if none is ever plugged in — _capture_loop falls back to deriving the snare signal from
        the kick device's own buffer whenever _find_snare_device() comes back empty, exactly as
        it always did before this dongle existed."""
        while self._enabled:
            device = self._find_snare_device()
            if not device:
                time.sleep(5)
                continue
            try:
                self._snare_capture_loop(device)
            except Exception as e:
                _diag_record("AUDIO-ERR", f"snare capture loop error: {e!r}")
            if self._enabled:
                time.sleep(3)

    @staticmethod
    def _mixer_for_dsp(dsp_device):
        """OSS pairs /dev/dspN with /dev/mixerN (N omitted for card 0) — the two dongles need
        their OWN mixer node, or setting gain on one after opening the other just hits whichever
        card /dev/mixer happens to default to.

        Passing the device is not optional on the Pi. The bare default is /dev/mixer == ALSA card
        0, and card 0 is only the kick dongle on a box with no onboard sound (the old OpenWrt
        router). The Pi registers bcm2835 Headphones and two HDMI outputs first, so the dongles
        land on card 4+ and the bare call trims a headphone OUTPUT while the capture keeps the
        driver's default gain. Silent in every way except the level — see _capture_loop."""
        return dsp_device.replace("/dsp", "/mixer", 1) if dsp_device else "/dev/mixer"

    # `amixer sget` prints e.g. "Mono: Playback 16 [52%] [-7.00dB] [off] Capture 20 [57%] [8.00dB]
    # [on]" — we want the capture percent, which is the same 0-100 scale AUDIO_MIC_GAIN is in.
    _AMIXER_CAPTURE_RE = re.compile(r"Capture\s+\d+\s+\[(\d+)%\]")

    @staticmethod
    def _alsa_mic_gain(dsp_device, set_pct=None):
        """Read — and optionally set — the dongle's capture gain through ALSA, as a percent.
        Returns the percent ALSA reports afterwards, or None if there is no such control.

        Why this exists at all: OSS mixer nodes are not a given. The Pi has /dev/dsp0../dev/dsp5
        but NO /dev/mixer* whatsoever (confirmed on the rig 2026-09-20), so every openmixer() call
        in _apply_mixer_gain raises FileNotFoundError and AUDIO_MIC_GAIN has simply never been
        applied since the app moved off the router — the dongles have been running at the driver
        default the whole time. Measured on the same box: the default reads +8.00dB where
        AUDIO_MIC_GAIN=8 asks for -9.00dB, a 17dB overshoot, which is the aux input the owner
        reported having to pull ~20dB out of at the mixer.

        /dev/dspN pairs with ALSA card N (the 1:1 mapping _detect_usb_dongle_dsp_paths already
        relies on via /proc/asound/oss/devices). The control is 'Mic' and is volume-joined on
        these C-Media dongles, so the (unused, muted) playback side moves with it — harmless.
        `amixer` is a fork, so this is only ever called on loop entry, on a self-heal, and once
        per AUDIO-LEVEL log, never per chunk."""
        if not isinstance(dsp_device, str):
            return None
        card = dsp_device.rsplit("/dsp", 1)[-1]
        if not card.isdigit():
            return None
        try:
            if set_pct is not None:
                subprocess.call(["amixer", "-q", "-c", card, "sset", "Mic", "%d%%" % set_pct],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                # The C-Media dongles ship with 'Auto Gain Control' ON (both read [on] on the Pi
                # 2026-11-02). It levels the input itself: the aux sat flat at peak~=mean~=5000
                # however far the mixer send was turned up, so the beat chain saw no dynamics and
                # no gain we set meant anything. Off whenever we set the gain (loop entry and
                # every self-heal). A dongle without the control just ignores this.
                subprocess.call(["amixer", "-q", "-c", card, "sset", "Auto Gain Control", "off"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            out = subprocess.check_output(["amixer", "-c", card, "sget", "Mic"],
                                          universal_newlines=True, stderr=subprocess.DEVNULL)
        except Exception:
            return None      # no amixer, no such card, or no 'Mic' control — capture still works
        m = _AudioCaptureWorker._AMIXER_CAPTURE_RE.search(out)
        return int(m.group(1)) if m else None

    @staticmethod
    def _gain_node(dsp_device):
        """Which control the gain actually went through, for the AUDIO-LEVEL line. Saying
        "/dev/mixer4" when the box has no OSS mixer nodes at all would point the next person
        at a file that does not exist, which is how this stayed unnoticed for a week."""
        if not isinstance(dsp_device, str):
            return "ui24"
        node = _AudioCaptureWorker._mixer_for_dsp(dsp_device)
        if ossaudiodev is not None and os.path.exists(node):
            return node
        return "alsa:" + dsp_device.rsplit("/dsp", 1)[-1]

    def _apply_mixer_gain(self, dsp_device=None):
        """Set the dongle's OSS MIC gain to AUDIO_MIC_GAIN and return what the mixer reports back,
        or None if this dongle has no MIC control. The read-back is the point: it's the difference
        between "we asked for gain 8" and "the hardware is actually at gain 8", which is one of the
        few things that can silently turn a working capture deaf. Also used by the self-heal path
        in _capture_loop/_snare_capture_loop after a long silence. `dsp_device` picks which
        dongle's mixer to touch — omit for the kick dongle (matches the historical default)."""
        if dsp_device is not None and not isinstance(dsp_device, str):
            return None   # Ui24 feed: digital line level, nothing to trim
        try:
            if ossaudiodev is None:
                raise OSError("no ossaudiodev")
            mixer = ossaudiodev.openmixer(self._mixer_for_dsp(dsp_device))
            try:
                mixer.set(ossaudiodev.SOUND_MIXER_MIC, (AUDIO_MIC_GAIN, AUDIO_MIC_GAIN))
                return mixer.get(ossaudiodev.SOUND_MIXER_MIC)[0]
            finally:
                mixer.close()
        except OSError:
            # No OSS mixer node for this card — the Pi has none at all. Fall through to ALSA
            # rather than giving up, or the gain is never applied. See _alsa_mic_gain.
            return self._alsa_mic_gain(dsp_device, set_pct=AUDIO_MIC_GAIN)

    def _mixer_gain_readback(self, dsp_device=None):
        """What the mixer currently reports for MIC gain, without changing it. For AUDIO-LEVEL."""
        if dsp_device is not None and not isinstance(dsp_device, str):
            return None   # Ui24 feed: digital line level, nothing to trim
        try:
            if ossaudiodev is None:
                raise OSError("no ossaudiodev")
            mixer = ossaudiodev.openmixer(self._mixer_for_dsp(dsp_device))
            try:
                return mixer.get(ossaudiodev.SOUND_MIXER_MIC)[0]
            finally:
                mixer.close()
        except OSError:
            return self._alsa_mic_gain(dsp_device)      # read-only; see _apply_mixer_gain

    def _snare_capture_loop(self, device):
        """Sibling of _capture_loop for the optional dedicated snare dongle. Produces the exact
        same (bin_end_time, peak) pairs _capture_loop's inline snare proxy always has —
        identical audioop first-difference math, ~+6dB/octave high-pass at 8kHz — just reading
        a device of its own instead of borrowing the kick device's buffer. See _capture_loop for
        the rationale behind the backlog-drain/lag-learning and sample-counted, wall-clock-slewed
        timeline duplicated below: this is a second, independently-clocked USB dongle, so it
        needs its own instance of that machinery to keep its bin timestamps on the same real-time
        basis the kick loop's PLL grid uses. No kick filter/onset/PLL/tempo-estimator work
        happens here — that stays exactly where it was, on the kick dongle."""
        dsp = self._open_capture(device)
        self._snare_proc = dsp
        try:
            dsp.setfmt(AFMT_S16_LE)
            dsp.channels(1)
            capture_rate = float(dsp.speed(AUDIO_SAMPLE_RATE)) or float(AUDIO_SAMPLE_RATE)
            self._apply_mixer_gain(device)
            aux_gen, aux_side = getattr(self, "_aux_gen", 0), 0
            if isinstance(device, str):     # a dongle: its side of the USB Aux stream (2026-12-02), counted from now
                aux_side = self._aux_side(device)
                AUX_STEREO.restart(aux_side, min(2, max(1, len(_detect_usb_dongle_dsp_paths()))))

            t0 = time.time()
            skew_lo = None
            skew_lo_wall = t0
            last_slew_wall = t0
            next_src_check = t0 + AUDIO_SOURCE_RECHECK_S   # see _capture_loop's copy
            samples_seen = 0
            chunk_bytes = AUDIO_CAPTURE_CHUNK * 2
            chunk_s = AUDIO_CAPTURE_CHUNK / capture_rate
            drain_max_chunks = max(2, int(AUDIO_CAPTURE_DRAIN_MAX_S / chunk_s))
            learn_cap = max(2, int(AUDIO_CAPTURE_LEARN_MAX_S / chunk_s))
            self._swap_granule(device, snare=True)
            lag_max_chunks = self._snare_lag_max_chunks
            learn_iters = 0 if lag_max_chunks else AUDIO_CAPTURE_LEARN_ITERS
            learn_bursts = []
            learn_burst = 1
            lag_dropped_s = 0.0
            lag_events = 0
            lag_logged_t = 0.0
            carry = array.array("h")
            snare_last = b"\x00\x00"
            # Same target ~64Hz bin rate as _capture_loop's snare_per_bin*decim, computed
            # directly since this loop has no decimated `rate` of its own to derive it from.
            snare_raw_per_bin = max(1, int(round(capture_rate / AUDIO_ODF_RATE)))
            silence_started = None
            settle_until = t0 + AUDIO_REOPEN_SETTLE_S   # see AUDIO_REOPEN_SETTLE_S / _capture_loop

            last_data_wall = t0        # see AUDIO_FEED_STALL_S
            while self._enabled:
                if aux_gen != getattr(self, "_aux_gen", 0) and isinstance(device, str):
                    break       # USB Aux's left/right changed: reopen in the new order
                ready, _, _ = select.select([dsp], [], [], 0.5)
                if not ready:
                    if time.time() - last_data_wall >= AUDIO_FEED_STALL_S:
                        _diag_record("AUDIO-ERR", "snare feed silent %.1fs on %s, giving it up"
                                     % (time.time() - last_data_wall, _device_name(device)))
                        break
                    continue
                raw = dsp.read(chunk_bytes)
                if not raw:
                    break   # device closed/unplugged
                last_data_wall = time.time()
                if isinstance(device, str):
                    AUX_STEREO.push(aux_side, raw, capture_rate)     # the other half of the USB Aux stream

                pending = [raw]
                while len(pending) < drain_max_chunks:
                    more, _, _ = select.select([dsp], [], [], 0.0)
                    if not more:
                        break
                    nxt = dsp.read(chunk_bytes)
                    if not nxt:
                        break
                    if isinstance(device, str):
                        AUX_STEREO.push(aux_side, nxt, capture_rate)
                    pending.append(nxt)
                if learn_iters > 0:
                    learn_bursts.append(min(len(pending), learn_cap))
                    learn_iters -= 1
                    if learn_iters == 0:
                        learn_bursts.sort()
                        learn_burst = learn_bursts[len(learn_bursts) // 5]
                        lag_max_chunks = max(int(AUDIO_CAPTURE_LAG_S / chunk_s), 6 * learn_burst)
                        self._snare_lag_max_chunks = lag_max_chunks
                        _diag_record("AUDIO-LAG-SNARE",
                                     f"granule {learn_burst * chunk_s:.3f}s "
                                     f"({learn_burst} chunks, p20 of {len(learn_bursts)}); "
                                     f"dropping past {lag_max_chunks * chunk_s:.2f}s")
                elif len(pending) > lag_max_chunks:
                    gone_frames = sum(len(g) for g in pending[:-lag_max_chunks]) // 2
                    pending = pending[-lag_max_chunks:]
                    samples_seen += gone_frames
                    carry = array.array("h")
                    snare_last = b"\x00\x00"
                    lag_dropped_s += gone_frames / capture_rate
                    lag_events += 1
                    if time.time() - lag_logged_t > AUDIO_CAPTURE_LAG_LOG_S:
                        lag_logged_t = time.time()
                        _diag_record("AUDIO-LAG-SNARE",
                                     f"behind the room, dropped {gone_frames / capture_rate:.2f}s "
                                     f"({lag_dropped_s:.1f}s total over {lag_events} events)")
                raw = b"".join(pending) if len(pending) > 1 else pending[0]

                raw_buf = carry
                raw_buf.frombytes(raw[: len(raw) - (len(raw) % 2)])
                carry = array.array("h")   # no decimation here, so nothing is ever left over
                if not raw_buf:
                    continue

                # Snare-only gain trim (see AUDIO_SNARE_GAIN_TRIM) — applied here, before peak,
                # silence-gate, and onset/crack detection all derive from raw_buf below, so every
                # downstream consumer sees the same uniformly-quieter signal a real gain change
                # would produce. audioop.mul is the existing cheap-bulk-sample-math idiom already
                # used for the snare crack proxy just below — no per-sample Python loop.
                # The aux dongle trim (AUX_INPUT_GAIN_DB) folds in here too, so it is still one
                # multiply; it only applies to a /dev/dsp dongle, never the Ui24 feed.
                _trim = AUDIO_SNARE_GAIN_TRIM * (self._aux_gain if isinstance(device, str) else 1.0)
                if _trim != 1.0:
                    trimmed = array.array("h")
                    trimmed.frombytes(audioop.mul(raw_buf.tobytes(), 2, _trim))
                    raw_buf = trimmed

                wall = time.time()
                skew = wall - (t0 + (samples_seen + len(raw_buf)) / capture_rate)
                if skew_lo is None:
                    skew_lo = skew
                else:
                    skew_lo = min(skew, skew_lo + AUDIO_CLOCK_LEAK * max(0.0, wall - skew_lo_wall))
                skew_lo_wall = wall
                if abs(skew_lo) > AUDIO_CLOCK_RESYNC_S:
                    t0 += skew_lo
                    skew_lo = 0.0
                    last_slew_wall = wall
                else:
                    adj = skew_lo * min(1.0, AUDIO_CLOCK_SLEW * max(0.0, wall - last_slew_wall))
                    t0 += adj
                    skew_lo -= adj
                last_slew_wall = wall

                peak = max(max(raw_buf), -min(raw_buf))
                # Don't publish a fresh (re)open's own settle-window transient (see
                # AUDIO_REOPEN_SETTLE_S) — the kick loop's combined silence check
                # (using_ext_snare branch) would otherwise treat it as a real snare hit.
                if wall >= settle_until:
                    self._snare_level_raw = peak   # published for _capture_loop's silence gate
                    self._snare_level_t = wall
                # Read every chunk, never cached: the slider on the BPM Detect page writes
                # straight into shared memory, and a value read once at loop entry would only
                # take effect on the next reopen. `or` covers a shared block that predates the
                # field being initialised.
                gate = self.shared.sound_floor or AUDIO_SOUND_FLOOR
                if peak > gate:
                    silence_started = None
                elif silence_started is None:
                    silence_started = wall

                # Identical first-difference "snare crack" proxy to _capture_loop's — see that
                # method for the accuracy rationale (peak vs rms, the 8kHz high-pass argument).
                if AUDIO_SNARE_ENABLED:
                    rb = raw_buf.tobytes()
                    dbytes = audioop.add(rb, audioop.mul(snare_last + rb[:-2], 2, -1.0), 2)
                    snare_last = rb[-2:] if rb else snare_last
                    step = snare_raw_per_bin * 2
                    for bi0 in range(0, len(dbytes) - step + 1, step):
                        t_bin = t0 + (samples_seen + bi0 // 2 + snare_raw_per_bin) / capture_rate
                        self._snare_bins_ext.append(
                            (t_bin, float(audioop.max(dbytes[bi0:bi0 + step], 2))))
                    cutoff = t0 + samples_seen / capture_rate - AUDIO_SNARE_HOLD_S
                    while self._snare_bins_ext and self._snare_bins_ext[0][0] < cutoff:
                        self._snare_bins_ext.popleft()

                samples_seen += len(raw_buf)

                _act = self._heal_step(self._heal_snare, device, wall, silence_started is not None)
                if _act == "gain":
                    _diag_record("AUDIO-HEAL-SNARE",
                                 f"silent {self._heal_snare.quiet_for:.0f}s, re-applying mixer "
                                 f"gain -> {self._apply_mixer_gain(device)}")
                elif _act == "reopen":
                    _diag_record("AUDIO-HEAL-SNARE",
                                 f"silent {self._heal_snare.quiet_for:.0f}s, reopening {device}")
                    break   # _run_snare reopens the device on the next pass

                # Same mixer hot-plug probe the kick loop runs, for the same reason. Both loops
                # need it: they pick their devices independently, so leaving this one pinned to
                # the snare dongle while the kick moved to the mixer would mix two sources.
                if wall >= next_src_check:
                    next_src_check = wall + AUDIO_SOURCE_RECHECK_S
                    if self._better_source_available(device):
                        _diag_record("AUDIO-SOURCE-SNARE",
                                     f"Ui24 mixer available, leaving {device} for it")
                        break   # _run_snare re-picks via _find_snare_device
        finally:
            self._snare_proc = None
            try:
                dsp.close()
            except OSError:
                pass

    def _capture_loop(self, device):
        dsp = self._open_capture(device)
        self._proc = dsp
        try:
            dsp.setfmt(AFMT_S16_LE)
            dsp.channels(1)
            # The rate the driver actually GRANTED, not the one we asked for. Feeding a wrong rate
            # into the filters/clock scales every derived tempo and timeout by the same factor —
            # the return value used to be discarded, which made a silent rate substitution
            # indistinguishable from a working capture.
            capture_rate = float(dsp.speed(AUDIO_SAMPLE_RATE)) or float(AUDIO_SAMPLE_RATE)
            aux_gen, aux_side = getattr(self, "_aux_gen", 0), 0
            if isinstance(device, str):     # a dongle: its side of the USB Aux stream (2026-12-02), counted from now
                aux_side = self._aux_side(device)
                AUX_STEREO.restart(aux_side, min(2, max(1, len(_detect_usb_dongle_dsp_paths()))))
            # Decimate before any of the DSP runs. The router's CPU cannot run this loop's
            # per-sample filter/onset chain at the capture rate — measured live, it managed
            # 0.23x real time, i.e. it was deriving the tempo from under a quarter of the audio
            # and every seconds-scale timeout below stretched by ~4x (the "4s lock-drop takes 20s"
            # report). Block-averaging N raw samples into one is both an anti-alias filter and an
            # N-fold cost cut, and costs nothing musically: the kick band is under 150Hz, so
            # AUDIO_DECIMATED_RATE has an order of magnitude of headroom over it. The high band
            # drops from hi-hats to snare/clap territory, which only feeds _QuantumEstimator's
            # octave cross-check — a fair trade for a detector that actually hears every beat.
            decim = max(1, int(round(capture_rate / AUDIO_DECIMATED_RATE)))
            rate = capture_rate / decim
            if abs(capture_rate - AUDIO_SAMPLE_RATE) > 1:
                _diag_record("AUDIO-RATE",
                             f"asked {AUDIO_SAMPLE_RATE}Hz, granted {capture_rate:.0f}Hz")
            # `device`, NOT the bare default. Omitting it sends the gain to /dev/mixer -- ALSA
            # card 0 -- which on the OpenWrt router happened to BE the kick dongle and on the Pi
            # is the board's own headphone output. The effect on the Pi was that AUDIO_MIC_GAIN
            # was never applied to the aux capture at all: it sat at the driver default, which is
            # far hotter, and the desk's aux send had to be pulled ~20dB to compensate (reported
            # 2026-09-19). _snare_capture_loop always passed it; this one did not.
            self._apply_mixer_gain(device)

            kick_filt = _BandFilter(rate, "lp")
            high_filt = _BandFilter(rate, "hp")
            kick_onset = _OnsetDetector(rate, AUDIO_KICK_REFRACTORY_S)
            high_onset = _OnsetDetector(rate, AUDIO_HIGH_REFRACTORY_S)
            quantum_est = _QuantumEstimator()
            tempo_est = _TempoEstimator(rate)
            pll = _BeatPLL()
            self._pll = pll

            # Per-sample hot-path state, hoisted out of the kick_filt/kick_onset/tempo_est
            # objects into plain locals. Measured on the router: the per-sample loop (kick
            # filter + onset + tempo feed, AUDIO_HIGH_BAND is off so no high-band cost) was
            # costing ~400-700us of WALL TIME per decimated sample under sustained playback —
            # object/method dispatch overhead on this MIPS core, not the arithmetic itself,
            # which is a handful of multiply-adds. Same math, no object calls in the hot loop.
            # kick_filt is two cascaded one-pole LP stages at the same cutoff (see _BandFilter),
            # so one alpha covers both.
            kf_alpha = kick_filt.stages[0].alpha
            kf_y1 = kf_y2 = 0.0
            ko_fast_alpha = kick_onset.fast_alpha
            ko_refractory = kick_onset.refractory_s
            ko_fast = 0.0
            ko_armed = True
            ko_last_onset_t = -1e9
            ts_stride = tempo_est.stride
            ts_per_bin = tempo_est.per_bin
            ts_buf = tempo_est.buf
            ts_i = ts_k = 0
            ts_acc = ts_prev = 0.0
            ts_snare_prev = 0.0   # last raw snare_bins peek, so the merge compares a delta to a
                                  # delta (td is bin-over-bin, not a raw magnitude) — see the
                                  # instrumented finding in tempo_fix_plan.md before "fixing" this
            ts_bin_dt = 1.0 / tempo_est.odf_rate
            ts_norm_alpha = ts_bin_dt / (AUDIO_SNARE_NORM_SLOW_S + ts_bin_dt)
            kick_flux_slow = 0.0
            snare_flux_slow = 0.0
            t0 = time.time()
            t_start = t0          # fixed; t0 itself gets slewed below, so it can't measure elapsed
            skew_lo = None        # leaky-min envelope of the clock skew — see the slew block below
            skew_lo_wall = t0
            last_slew_wall = t0
            samples_seen = 0
            last_confirmed = t0
            # Carries self.silent_for (now held across a restart by _run, not reset to 0.0)
            # forward instead of restarting the count at t0. Without this, EVERY capture-loop
            # entry — including the routine self-heal reopen — recomputed silent_for as
            # (~0 + this chunk's duration) the instant it processed its first chunk, silently
            # undoing _run's own fix the moment real capture resumed: live-confirmed 2026-08-24,
            # a spurious dim-exit-resumed still landed a few seconds after every reopen even
            # after that fix, always at noise-floor level. On a genuine first boot self.silent_for
            # is 0.0 (its __init__ default), so this is a no-op there.
            last_sound_t = t0 - self.shared.silent_for
            settle_until = t0 + AUDIO_REOPEN_SETTLE_S   # see AUDIO_REOPEN_SETTLE_S
            trace_had_hit = self.shared.silent_for < AUDIO_DIM_QUIET_S   # edge-tracking, see below
            trace_quiet_logged = self.shared.silent_for >= AUDIO_DIM_QUIET_S
            last_quantum_apply = 0.0
            last_tempo_est = 0.0
            last_clock_log = t0
            last_level_log = t0
            # One full interval of grace before the first probe: we only just chose this device,
            # so asking again immediately is pure cost. Local, not instance state, because the
            # only thing the probe can do is END this loop. See AUDIO_SOURCE_RECHECK_S.
            next_src_check = t0 + AUDIO_SOURCE_RECHECK_S
            last_data_wall = t0        # see AUDIO_FEED_STALL_S
            # AUDIO-LEVEL accumulators, reset each log window.
            lvl_peak = lvl_sum = lvl_sumsq = 0.0
            lvl_chunks = lvl_above = lvl_clipped = 0
            # The self-heal's state deliberately does NOT live here — it is self._heal, because
            # its reopen step ends this function. See _SilenceHeal.
            cpu0 = time.process_time()
            # Per-window clock health. The cumulative realtime figure below averages away exactly
            # the thing that hurts: a BURST of dropped samples splices the stream, and because
            # onset times are sample-counted (t = t0 + samples_seen/rate) that splice is a phase
            # jump in the beat grid, not just a lost beat. Cumulative 0.94x can't tell a steady
            # 6% shortfall (harmless — the slew turns it into a smooth rate correction) from
            # 6% arriving as one gap a minute (ruinous). These three say which.
            clock_samples0 = 0
            clock_skew_max = 0.0
            clock_resyncs = 0
            # Wall time actually spent doing DSP work (per-sample chain + the periodic
            # autocorrelation) this AUDIO-CLOCK window, vs. process-wide cpu% which can't
            # separate "this thread is genuinely busy" from "this thread isn't scheduled" —
            # the router's Python has no thread_time() to do that split directly (see the
            # AUDIO-CLOCK cpu% comment below).
            capture_busy_accum = 0.0
            chunk_bytes = AUDIO_CAPTURE_CHUNK * 2
            # Backlog thresholds in CHUNKS, derived from the rate the driver actually granted and
            # the chunk size actually read — never from the nominal constants, which is the same
            # discipline the snare bin rate needs and for the same reason.
            chunk_s = AUDIO_CAPTURE_CHUNK / capture_rate
            drain_max_chunks = max(2, int(AUDIO_CAPTURE_DRAIN_MAX_S / chunk_s))
            # The device delivers in fragments, not in the chunk size we ask for, and the fragment
            # cannot be queried on this driver — so watch how much actually turns up at once and
            # only call something a backlog when it exceeds twice that. Until the granule is
            # learned, `lag_max_chunks` is None and NOTHING is dropped: an unmeasured threshold
            # dropping real audio is worse than a few seconds of lag at startup.
            # Learned ONCE per process, not per _capture_loop call. The device reopens after 60s
            # of declared silence (AUDIO-HEAL), which re-enters this function — and re-learning
            # each time meant the counter reset every ~60s while the loop needed longer than that
            # to finish, so on an idle rig the granule was never learned at all and nothing was
            # ever dropped. The fragment is a property of the dongle and the driver; it does not
            # change when the file descriptor does. It DOES change when the input does (mixer vs
            # aux dongle) — _swap_granule keeps one learned ceiling per input.
            learn_cap = max(2, int(AUDIO_CAPTURE_LEARN_MAX_S / chunk_s))
            self._swap_granule(device)
            lag_max_chunks = self._lag_max_chunks
            # self._learn_bursts (not a fresh list) so a reopen mid-measurement resumes instead
            # of restarting — see its declaration in __init__ for why this matters under load.
            learn_bursts = self._learn_bursts
            learn_iters = 0 if lag_max_chunks else max(0, AUDIO_CAPTURE_LEARN_ITERS - len(learn_bursts))
            learn_burst = 1
            lag_dropped_s = 0.0
            lag_events = 0
            lag_logged_t = 0.0
            # Shed since the last AUDIO-LAG line. That line is rate-limited to one per
            # AUDIO_CAPTURE_LAG_LOG_S, so the one drop it happened to fire on under-reports a bad
            # patch; this sum is what the Health panel shows as "skipped 1.4s to catch up".
            lag_unlogged_s = 0.0
            carry = array.array("h")   # raw samples left over from the last chunk's decimation
            # Snare signal (see _SnarePattern). `snare_bins` holds (bin_end_time, value) at the
            # raw rate / snare_raw_per_bin; `snare_last` is the LAST raw sample of the previous
            # chunk, so the first difference is continuous across the chunk boundary rather than
            # inventing a step there.
            snare = _SnarePattern()
            self._snare = snare
            # A dedicated snare dongle (see _snare_capture_loop) feeds snare_bins itself, on its
            # own clock — this loop then only CONSUMES it, exactly like it always consumed its
            # own locally-computed deque. Absent one, fall back to the historical single-buffer
            # behavior unchanged.
            using_ext_snare = self._find_snare_device() is not None
            snare_bins = self._snare_bins_ext if using_ext_snare else deque()
            snare_last = b"\x00\x00"
            # Derived from the integer divisor actually used, never from the nominal constant:
            # 1000/64 rounds to 16, so the real bin rate is 62.5 Hz. Indexing beats at 64 walks
            # the measurement window clean off the hit within ~15 beats, and that single mistake
            # produced four wrong conclusions before it was found.
            snare_per_bin = max(1, int(round(rate / AUDIO_ODF_RATE)))
            snare_raw_per_bin = snare_per_bin * decim
            snare_next_beat = None     # next grid time a snare strength is due at
            snare_beat_i = 0           # our own beat counter — see _SnarePattern.rotate
            snare_grid = None          # (phase, period) the counter was built against
            # snare_last_period/snare_was_unlocked: SURVIVE an unlock (unlike snare_grid, which
            # gets wiped below the instant pll.locked goes False) — see the reset-vs-rotate
            # decision where the grid is re-established, and its comment for why this needs to
            # be a genuine lock-state discontinuity, not just "the period changed".
            snare_last_period = None
            snare_was_unlocked = False
            # Snare-onset beat-confirmation state (see AUDIO_SNARE_ONSET_ABS_THRESH above) — same
            # edge-triggered/hysteresis shape as kick's ko_armed/ko_fast, just over the already-
            # computed per-bin snare value (~16ms cadence) instead of a per-sample envelope.
            so_armed = True
            so_last_onset_t = -1e9
            so_last_seen_t = -1e9      # cursor: bins newer than this haven't been checked yet
            while self._enabled:
                if aux_gen != getattr(self, "_aux_gen", 0) and isinstance(device, str):
                    break       # USB Aux's left/right changed: reopen in the new order
                # Poll with a timeout instead of a bare blocking read, so this loop notices
                # _enabled going False (set by stop()) within half a second even during genuine
                # silence, rather than sitting in read() until the next sample arrives.
                ready, _, _ = select.select([dsp], [], [], 0.5)
                if not ready:
                    # Nothing at all, for long enough that the device must be gone. See
                    # AUDIO_FEED_STALL_S -- this is the ONLY thing that ends this loop when the
                    # mixer is unplugged, because its pipe never closes.
                    if time.time() - last_data_wall >= AUDIO_FEED_STALL_S:
                        _diag_record("AUDIO-ERR", "feed silent %.1fs on %s, giving it up"
                                     % (time.time() - last_data_wall, _device_name(device)))
                        break
                    continue
                raw = dsp.read(chunk_bytes)
                if not raw:
                    break   # device closed/unplugged
                last_data_wall = time.time()
                if isinstance(device, str):
                    # the aux dongle is the live source: it is the show's sound for video_streamer too (the mixer sends its own)
                    AUX_STEREO.push(aux_side, raw, capture_rate)

                # ---- catch up with the room -------------------------------------------------
                # /dev/dsp buffers whatever this loop was too slow to collect, and until this
                # existed NOTHING ever emptied it. The clock correction below moves t0 to match
                # the sample count, which RELABELS a backlog as "now" rather than discarding it,
                # and the only true flush is the device reopen after 60s of declared silence — so
                # at a gig the lag accumulated while music played and never cleared between songs.
                # Measured with rig_lag_probe.py (steady noise, half-plateau crossing): 1.5s behind
                # after a 5s burst, 7.4s after 14s, 7.9s after 40s. It scales with playback
                # duration, which no threshold or hold constant in the detector can produce.
                #
                # A chunk ALREADY waiting when we finish the previous one is a chunk we are late
                # for. Collect every one of them. While the total is inside AUDIO_CAPTURE_LAG_S it
                # is simply appended, which is lossless and splice-free — the samples are
                # contiguous, so one long read is exactly equivalent to several short ones — and
                # costs only the DSP work we already owed. That covers ordinary jitter (a scene
                # change, a Govee flush) without dropping a sample.
                #
                # Past that we are not going to catch up by working harder, because working is
                # what put us behind. The OLDEST audio goes, `samples_seen` advances by what went
                # so the clock stays honest, and `carry`/`snare_last` are cleared: both exist to
                # make the stream continuous across a chunk boundary, and after a drop there is a
                # real discontinuity there. Keeping them would splice stale samples onto fresh
                # ones and hand the snare's first-difference a step edge that never happened.
                pending = [raw]
                while len(pending) < drain_max_chunks:
                    more, _, _ = select.select([dsp], [], [], 0.0)
                    if not more:
                        break
                    nxt = dsp.read(chunk_bytes)
                    if not nxt:
                        break
                    if isinstance(device, str):
                        # the dongle hands over ~0.5 s in bursts of 16 chunks: every one is the show's sound for video_streamer, not just the first (2026-11-28)
                        AUX_STEREO.push(aux_side, nxt, capture_rate)
                    pending.append(nxt)
                if learn_iters > 0:
                    # Learning: measure, never drop. One fragment arriving intact is the common
                    # case and must not be mistaken for lateness.
                    #
                    # A LOW PERCENTILE, not the max and not the median. What we want is the
                    # device's delivery granule, and the only thing that separates it from
                    # backlog is that backlog is never NEGATIVE: bursts are one fragment when the
                    # loop is keeping up and two or more when it is not, so the small end of the
                    # distribution is the hardware and the large end is load. Measured directly
                    # on this dongle with nothing else running (no filter, no onset detector, no
                    # lighting engine, so a burst can only be the device): 16 chunks = 0.512s,
                    # 97% of bursts, every 513ms.
                    #
                    # The max taught 0.99s against a true 0.51s — the startup backlog. The median
                    # taught 0.51s at idle but 0.99s again when it re-learned after a device
                    # reopen while the rig was under polling load. The 20th percentile is below
                    # anything load can add and still well above noise.
                    learn_bursts.append(min(len(pending), learn_cap))
                    learn_iters -= 1
                    if learn_iters == 0:
                        learn_bursts.sort()
                        learn_burst = learn_bursts[len(learn_bursts) // 5]
                        # SIX granules. 2x was chosen when it "shed nothing measurable", but
                        # measured again 2026-08-20 under an ordinary disco at 40fps the backlog
                        # sat pinned AT the 2-granule ceiling and shed ~0.5s of audio per 75s —
                        # every shed being beats the detector never hears. Since onset times are
                        # sample-counted and the clock now slews on the skew's lower envelope,
                        # a deep backlog costs only correction latency (the PLL learns about a
                        # beat a few seconds late), not timestamp accuracy — so continuous audio
                        # wins: live drumming with the lights + UI busy (2026-08-20) still shed
                        # ~1s/min at a 4-granule ceiling, with scheduling gaps of 2-3s.
                        # and the ceiling moves out to where only a real stall can hit it.
                        lag_max_chunks = max(int(AUDIO_CAPTURE_LAG_S / chunk_s),
                                             6 * learn_burst)
                        self._lag_max_chunks = lag_max_chunks
                        _diag_record("AUDIO-LAG",
                                     f"granule {learn_burst * chunk_s:.3f}s "
                                     f"({learn_burst} chunks, p20 of {len(learn_bursts)}); "
                                     f"dropping past {lag_max_chunks * chunk_s:.2f}s")
                elif len(pending) > lag_max_chunks:
                    gone_frames = sum(len(g) for g in pending[:-lag_max_chunks]) // 2
                    pending = pending[-lag_max_chunks:]
                    samples_seen += gone_frames // decim
                    carry = array.array("h")
                    snare_last = b"\x00\x00"
                    # The discarded audio may well have held a hit that would have refreshed
                    # last_sound_t -- silent_for = t_now - last_sound_t, and t_now keeps advancing
                    # with the wall clock regardless of what got dropped, so leaving last_sound_t
                    # alone here quietly counts every shed second as evidence the room went quiet.
                    # It didn't; the detector just never saw it. Same "detector knows nothing"
                    # principle Auto Dim already applies to a capture restart (see _beat_pulse_loop)
                    # -- advance last_sound_t by exactly what was dropped so silent_for HOLDS at
                    # whatever it already was across the gap, instead of growing through it.
                    last_sound_t += gone_frames / capture_rate
                    lag_dropped_s += gone_frames / capture_rate
                    lag_unlogged_s += gone_frames / capture_rate
                    lag_events += 1
                    if time.time() - lag_logged_t > AUDIO_CAPTURE_LAG_LOG_S:
                        lag_logged_t = time.time()
                        # The Health panel reads "dropped Ns" as how much sound was skipped:
                        # everything shed since the last line, not just this one drop.
                        _diag_record("AUDIO-LAG",
                                     f"behind the room, dropped {lag_unlogged_s:.2f}s since the "
                                     f"last line ({lag_dropped_s:.1f}s total over "
                                     f"{lag_events} events)")
                        lag_unlogged_s = 0.0
                self.shared.backlog_s = len(pending) * chunk_s  # /state: how far behind this read found us
                self.shared.shed_s = lag_dropped_s              # /state: total audio dropped to catch up

                # Warm-up episode tracker. "Behind" is set at HALF the shed ceiling
                # (lag_max_chunks) so an episode starts before anything is actually being
                # dropped yet — a future throttle (Phase 2) can react to "getting behind"
                # without waiting for the first real shed. Ending an episode needs a
                # SUSTAINED good read (AUDIO_WARMUP_CLEAR_S), not one lucky chunk, same
                # debounce discipline as everything else silence-adjacent in this file.
                now_wu = time.time()
                behind_now = (bool(lag_max_chunks)
                              and self.shared.backlog_s > chunk_s * max(1, lag_max_chunks // 2))
                if behind_now:
                    if not self.shared.warmup_active:
                        self.shared.warmup_active = True
                        self.warmup_started_at = now_wu
                        self._warmup_shed_at_start = self.shared.shed_s
                        self.shared.warmup_flaps = 0
                    self._warmup_last_behind_wall = now_wu
                elif (self.shared.warmup_active
                        and now_wu - self._warmup_last_behind_wall > AUDIO_WARMUP_CLEAR_S):
                    dur = now_wu - self.warmup_started_at
                    shed_amt = self.shared.shed_s - self._warmup_shed_at_start
                    self.shared.last_warmup_s = dur
                    self.shared.shed_rate_sps = shed_amt / dur if dur > 0 else 0.0
                    _diag_record("AUDIO-WARMUP",
                                 f"{dur:.1f}s, shed {shed_amt:.2f}s "
                                 f"({self.shared.shed_rate_sps:.3f}s/s), {self.shared.warmup_flaps} "
                                 f"Auto Dim flap(s)")
                    self.shared.warmup_active = False
                    self.warmup_started_at = None

                raw = b"".join(pending) if len(pending) > 1 else pending[0]
                # -----------------------------------------------------------------------------
                # Aux dongle software trim (AUX_INPUT_GAIN_DB), before the level meter, gate and
                # onset chain all read these samples. One C-level pass; never on the Ui24 feed.
                if self._aux_gain != 1.0 and isinstance(device, str):
                    raw = audioop.mul(raw[: len(raw) - (len(raw) % 2)], 2, self._aux_gain)

                raw_buf = carry
                raw_buf.frombytes(raw[: len(raw) - (len(raw) % 2)])
                # Block-average down to `rate`. The slicing sum runs in C, so the raw-rate cost is
                # one C-level pass instead of a Python-level iteration; only the decimated stream
                # goes through the (expensive) per-sample filter/onset chain below. Whatever
                # doesn't fill a whole block carries into the next chunk, so no sample is dropped
                # or double-counted across the boundary.
                usable = (len(raw_buf) // decim) * decim
                if decim == 1:
                    buf, carry = raw_buf, array.array("h")
                else:
                    buf = array.array("h", (sum(raw_buf[i:i + decim]) // decim
                                            for i in range(0, usable, decim)))
                    carry = raw_buf[usable:]
                if not buf:
                    continue

                # High-frequency summary of the band the decimation throws away, computed only
                # with audioop so nothing here is a per-sample Python cost: first difference of
                # the RAW samples (a +6dB/octave high-pass at 8kHz, which is what separates a
                # snare's crack from a kick), then one PEAK per bin. Measured on the router at
                # +10.1 ms per second of audio.
                #
                # Peak rather than rms: same cost, same signal, and it is the difference between
                # clearing the target on the full mix and missing it. Scored against the
                # reference labeller, rms gives 92/100/92% on pattern and 92/85/71% on landing
                # the flash on accented snares — that 71% is under the 75% bar. The peak gives
                # 94/92/96% and 92/88/77%. A snare is a transient; its peak says more about it
                # than its energy over 16ms does, and in a mix the energy is what the other
                # instruments contribute to.
                if AUDIO_SNARE_ENABLED and not using_ext_snare:
                    rb = raw_buf.tobytes()
                    dbytes = audioop.add(rb, audioop.mul(snare_last + rb[:-2], 2, -1.0), 2)
                    snare_last = rb[-2:] if rb else snare_last
                    step = snare_raw_per_bin * 2
                    for bi0 in range(0, len(dbytes) - step + 1, step):
                        t_bin = t0 + (samples_seen
                                      + (bi0 // 2 + snare_raw_per_bin) / decim) / rate
                        snare_bins.append(
                            (t_bin, float(audioop.max(dbytes[bi0:bi0 + step], 2))))
                    cutoff = t0 + samples_seen / rate - AUDIO_SNARE_HOLD_S
                    while snare_bins and snare_bins[0][0] < cutoff:
                        snare_bins.popleft()

                # Snare-hit beat confirmation (see AUDIO_SNARE_ONSET_ABS_THRESH above) — runs for
                # BOTH sources: by this point in the chunk, snare_bins already holds every bin
                # newly arrived this chunk, whether appended locally just above (mono) or by
                # _snare_capture_loop's own thread (using_ext_snare — self._snare_bins_ext is
                # shared within this one process, same as the existing read of it above). Walk
                # only the bins newer than the cursor so a hit is never double-counted across
                # chunks.
                if AUDIO_SNARE_ENABLED:
                    so_env_peak = 0.0
                    # list(...) first: when using_ext_snare, the snare dongle's own thread is
                    # concurrently appending/popleft-ing this same deque (see the other snare_bins
                    # read further below for the same reasoning) -- iterating it directly raises
                    # RuntimeError('deque mutated during iteration') under exactly that race. This
                    # site was missing the guard the other one already has; found live 2026-08-31
                    # (AUDIO-ERR, caught by _run's outer try/except and self-recovered, ~3s hiccup)
                    # after a capture-rate change shifted chunk timing enough to hit the window.
                    for tb, v in list(snare_bins):
                        if tb <= so_last_seen_t:
                            continue
                        if v > so_env_peak:
                            so_env_peak = v
                        onset = False
                        if not so_armed:
                            if v < AUDIO_SNARE_ONSET_ABS_THRESH_LOW:
                                so_armed = True
                        elif (v > AUDIO_SNARE_ONSET_ABS_THRESH
                              and tb - so_last_onset_t >= AUDIO_SNARE_ONSET_REFRACTORY_S):
                            so_last_onset_t = tb
                            so_armed = False
                            onset = True
                        if onset:
                            confirmed = pll.update_kick(tb, source="snare")
                            self.shared.confidence = pll.confidence
                            if confirmed:
                                last_confirmed = tb
                                self.shared.pll_bpm = pll.bpm
                                self.shared.confirm_count += 1
                                if not self.shared.locked:
                                    self.shared.locked = True
                                    _diag_record("AUDIO-LOCK", f"bpm={pll.bpm:.1f}")
                        so_last_seen_t = tb
                    self.shared.snare_onset_env = so_env_peak

                # Sample-counted time, slewed onto the wall clock. A pure sample counter (what
                # this used to be) silently runs SLOW whenever the driver drops samples we never
                # got, or the granted rate isn't the requested one — and every wall-clock-intended
                # constant below (LOCK_DROP_S, NO_SIGNAL_S) then stretches by that same factor.
                # That's the "4s lock-drop takes 20s" bug. Slewing keeps the clock strictly
                # monotonic (so onset refractory/PLL phase math stays sane) while pinning its
                # long-run RATE to real time; a skew too big to slew away is a genuine gap in the
                # audio, so it's jumped rather than smeared over the next minute.
                wall = time.time()
                # Measured at the END of the just-read burst, not the start: samples_seen hasn't
                # counted this buf yet, so the old form read (true offset + the whole burst's
                # duration) — and the device delivers in 0.5s fragments, so even a promptly
                # serviced read measured +0.5s and the slew equilibrated the clock a full
                # fragment late (worse under load, where a drained backlog is multiple seconds
                # of burst). Anchored at the end of the burst, a prompt read measures only the
                # fragment-complete -> processed delay: milliseconds, at any backlog depth.
                skew = wall - (t0 + (samples_seen + len(buf)) / rate)
                # Correct toward the LOWER ENVELOPE of the skew, not the instantaneous value.
                # The instantaneous skew is (true clock offset) + (capture-servicing backlog),
                # and the backlog term is strictly one-sided: a starved reader only ever makes
                # skew MORE positive, by 0.3-1s whenever the render/HTTP threads hold the GIL
                # (measured live 2026-08-20: skew p50 +0.39s under an ordinary disco at 40fps,
                # ~0.00s with the stage idle — and every excursion past 1s was a resync, i.e. a
                # full-second jump in every subsequent onset timestamp and therefore in the beat
                # grid the lights fire on). Onsets are sample-counted, so backlog does NOT make
                # their timestamps wrong — only this slew ever let it corrupt t0. The leaky min
                # rides the bottom of the skew (true offset, visible every time the reader gets
                # one prompt wakeup) and creeps up at AUDIO_CLOCK_LEAK so a genuine rate
                # shortfall — the thing the slew exists for — is still followed and absorbed.
                if skew_lo is None:
                    skew_lo = skew
                else:
                    skew_lo = min(skew, skew_lo + AUDIO_CLOCK_LEAK * max(0.0, wall - skew_lo_wall))
                skew_lo_wall = wall
                if abs(skew_lo) > AUDIO_CLOCK_RESYNC_S:
                    t0 += skew_lo
                    skew_lo = 0.0
                    last_slew_wall = wall
                    clock_resyncs += 1
                else:
                    adj = skew_lo * min(1.0, AUDIO_CLOCK_SLEW * max(0.0, wall - last_slew_wall))
                    t0 += adj
                    skew_lo -= adj
                last_slew_wall = wall
                clock_skew_max = max(clock_skew_max, abs(skew))
                self.shared.clock_skew = skew          # published raw for /state (realtime probe)
                self.shared.clock_skew_lo = skew_lo    # the envelope actually driving the clock

                # "Do I hear anything at all" is a raw-level question, answered once per 32ms
                # chunk — NOT the kick detector's job. Driving no_signal off kick onsets (as this
                # used to) left the toggle red through any intro without strong sub-150Hz content,
                # however loud the room was.
                #
                # The gate is one number: the floor the operator set on the BPM Detect page.
                # It used to be max(that, 6% of the recent music level), and the relative half
                # is gone (see the note where AUDIO_SILENCE_REL was) -- two thresholds where
                # only one is reachable from the room meant the unreachable one could silently
                # out-vote the slider at gig volume.
                peak = max(max(buf), -min(buf)) if buf else 0
                self.shared.kick_level_raw = peak   # this device's own peak, for the level meter —
                                                     # published before the cross-channel max below
                # A dedicated snare dongle hears a different part of the kit (see _capture_loop's
                # using_ext_snare setup below) — a real kit can be loud on one dongle and near-
                # floor on the other from one beat to the next (toms, rims, hats panned toward
                # whichever mic), so "is anything happening" has to listen to both, not just the
                # kick device. AUDIO_SNARE_LEVEL_STALE_S guards against a wedged/dead snare thread
                # silently keeping this gate open forever on a stale peak.
                snare_fresh = (using_ext_snare
                               and wall - self._snare_level_t < AUDIO_SNARE_LEVEL_STALE_S)
                self.shared.snare_level_raw = self._snare_level_raw if snare_fresh else 0.0
                if snare_fresh:
                    peak = max(peak, self._snare_level_raw)
                # Read every chunk, never cached -- see the snare loop's copy.
                gate = self.shared.sound_floor or AUDIO_SOUND_FLOOR
                self.shared.level = peak / 32767.0
                self.shared.level_raw = peak   # raw int16 peak, same units as AUDIO_SOUND_FLOOR
                self.shared.gate = gate        # current effective silence threshold, same units
                lvl_chunks += 1
                lvl_peak = max(lvl_peak, float(peak))
                lvl_sum += peak
                lvl_sumsq += float(peak) * peak
                if peak > 32000:
                    lvl_clipped += 1
                # last_sound_t has to be stamped at WHERE in this (possibly backlogged) buffer the
                # gate was last crossed, not simply "now" whenever ANY sample anywhere in buf was
                # loud: under backlog, buf can hold seconds of already-played audio, so a batch that
                # starts loud and ends quiet was stamping "sound right now" for as long as that old
                # audio sat in the queue — measured live, this cost Auto Dim's silence side several
                # extra seconds after the room actually went quiet. Scanning in small windows and
                # keeping the LAST one over gate still catches a transient anywhere in a big batch
                # (unlike checking only the newest slice, which can miss a hit that lands in a
                # quiet gap between two reads) while stamping the recency accurately either way.
                win = max(1, int(0.02 * rate))
                last_hit_end = None
                for wi in range(0, len(buf), win):
                    seg = buf[wi:wi + win]
                    if max(seg) > gate or -min(seg) > gate:
                        last_hit_end = wi + len(seg)
                # The scan above only ever looks at buf — this device's OWN raw samples — so a
                # hit that registered mainly on the snare dongle (folded into `peak`/self.level_raw
                # above via the max() at the top of this block, which is what the operator actually
                # SEES) never reset last_sound_t: the number shown could be well above gate while
                # this device's own buffer stayed quiet, and Auto Dim would just never un-dim.
                # Live-reported 2026-08-24: "I still see higher number and no un-dim." We don't
                # know exactly when inside the last second the snare fired (only that it was
                # recent enough to pass AUDIO_SNARE_LEVEL_STALE_S), so treat it as "just now" —
                # the end of this batch — same coarseness that timestamp already carries.
                if (using_ext_snare and wall - self._snare_level_t < AUDIO_SNARE_LEVEL_STALE_S
                        and self._snare_level_raw > gate):
                    last_hit_end = len(buf)
                # A freshly (re)opened device can produce one false-loud read before its buffer
                # actually settles (device init garbage, or the mixer-gain-reapply pop that
                # accompanies a self-heal reopen) — see AUDIO_REOPEN_SETTLE_S. Never let that
                # count as "sound": self.level_raw/gate above still update normally so the UI
                # shows whatever the mic actually read, but last_sound_t/heard_sound_ever/
                # no_signal below must not react to it.
                if wall < settle_until:
                    last_hit_end = None
                if last_hit_end is not None:
                    lvl_above += 1
                    last_sound_t = t0 + (samples_seen + last_hit_end) / rate
                    self.heard_sound_ever = True
                    if self.shared.no_signal:
                        self.shared.no_signal = False
                # Auto Dim's whole reaction time rides on this number, so it is written HERE —
                # before the per-sample kick/onset/PLL chain below, not after. That chain's cost
                # scales with len(buf), and under backlog buf can hold seconds of audio; measured
                # live, a backlogged chunk took long enough to grind through that a concurrent
                # /state poll saw no_signal already False while this (computed after the chain,
                # as it used to be) still reported silence for 2+ more seconds. Auto Dim's own
                # debounce (AUDIO_DIM_SOUND_S/QUIET_S) has nothing to do with onset detection, so
                # it should never be waiting on it.
                self.shared.silent_for = (t0 + (samples_seen + len(buf)) / rate) - last_sound_t

                # Edge-triggered trace for the latency investigation: exactly when the capture
                # thread itself first notices sound resuming / silence becoming provable, in wall
                # time, independent of _beat_pulse_loop's own 20ms poll. Cheap (fires once per
                # state edge, not per chunk) — correlate against AUDIO-DIM-DECIDE below and
                # SCENE-T to see where the gap between "mic heard it" and "light changed" is.
                had_hit = last_hit_end is not None
                if had_hit and not trace_had_hit:
                    # Ring only (to_disk=False), like the other per-edge traces: it fires on
                    # every onset after a gap, and on disk it crowded the 48h history.
                    _diag_record("AUDIO-DIM-TRACE",
                                 f"sound onset peak={peak:.0f} gate={gate:.0f}", to_disk=False)
                    trace_quiet_logged = False
                elif (not had_hit and not trace_quiet_logged
                        and self.shared.silent_for >= AUDIO_DIM_QUIET_S):
                    _diag_record("AUDIO-DIM-TRACE",
                                 f"silence proven silent_for={self.shared.silent_for:.3f}s",
                                 to_disk=False)
                    trace_quiet_logged = True
                trace_had_hit = had_hit

                _busy_t0 = time.time()
                ko_fast_peak = 0.0
                for s in buf:
                    t = t0 + samples_seen / rate
                    samples_seen += 1

                    # Inlined _BandFilter(kick_filt).process(s) — two cascaded one-pole LP
                    # stages, same math as _OnePole.process, no object/method dispatch.
                    kf_y1 += kf_alpha * (s - kf_y1)
                    kf_y2 += kf_alpha * (kf_y1 - kf_y2)
                    kv = kf_y2

                    # Inlined _TempoEstimator.process(s - kv) — see that method for the
                    # original, commented version; identical logic, plain locals instead of
                    # self.* attributes.
                    ts_i += 1
                    if ts_i >= ts_stride:
                        ts_i = 0
                        tv = s - kv
                        tv = tv if tv >= 0 else -tv
                        if tv > ts_acc:
                            ts_acc = tv
                        ts_k += 1
                        if ts_k >= ts_per_bin:
                            ts_k = 0
                            td = ts_acc - ts_prev
                            td = td if td > 0.0 else 0.0
                            kick_flux_slow += ts_norm_alpha * (td - kick_flux_slow)
                            if using_ext_snare and snare_bins:
                                self.shared.snare_merge_calls += 1
                                sd_raw = snare_bins[-1][1]
                                sd = (sd_raw - ts_snare_prev) * AUDIO_SNARE_ODF_WEIGHT
                                sd = sd if sd > 0.0 else 0.0
                                ts_snare_prev = sd_raw
                                snare_flux_slow += ts_norm_alpha * (sd - snare_flux_slow)
                                # Decide the winner on each channel's OWN recent scale, not raw
                                # amplitude (see AUDIO_SNARE_NORM_SLOW_S) — a channel that's just
                                # louder in absolute terms must not out-vote the other by default.
                                # The value actually appended below stays whichever channel's raw
                                # magnitude won; only the comparison is normalized.
                                td_n = td / kick_flux_slow if kick_flux_slow > 1e-9 else 0.0
                                sd_n = sd / snare_flux_slow if snare_flux_slow > 1e-9 else 0.0
                                if sd_n > td_n:
                                    td = sd
                                    self.shared.snare_merge_hits += 1
                            ts_buf.append(td)
                            ts_prev = ts_acc
                            ts_acc = 0.0

                    # Edge-triggered w/ hysteresis against a FIXED floor (AUDIO_KICK_ABS_THRESH),
                    # not a ratio against recent loudness — see the constant's comment above for
                    # why. Was: _OnsetDetector(kick_onset).process(kv, t), ratio-based.
                    mag = kv if kv >= 0 else -kv
                    ko_fast += ko_fast_alpha * (mag - ko_fast)
                    if ko_fast > ko_fast_peak:
                        ko_fast_peak = ko_fast
                    onset = False
                    if not ko_armed:
                        if ko_fast < AUDIO_KICK_ABS_THRESH_LOW:
                            ko_armed = True
                    elif (ko_fast > AUDIO_KICK_ABS_THRESH
                          and t - ko_last_onset_t >= ko_refractory):
                        ko_last_onset_t = t
                        ko_armed = False
                        onset = True

                    if onset:
                        confirmed = pll.update_kick(t)
                        self.shared.confidence = pll.confidence
                        if confirmed:
                            last_confirmed = t
                            # Only DRIVE the rig's tempo while Auto Tap is the selected source —
                            # the detector itself runs continuously (see run_forever/_run) so the
                            # lock is already warm whenever the user flips the toggle on. That
                            # gate now lives in the MAIN process (_beat_pulse_loop), since
                            # tempo_source/tap/engine all live there, not in this child process —
                            # this just publishes the confirmed bpm unconditionally (cheap, once
                            # per confirmed beat) and bumps a counter so the poller can tell a
                            # fresh confirmation from a stale one.
                            self.shared.pll_bpm = pll.bpm
                            self.shared.confirm_count += 1
                            if not self.shared.locked:
                                self.shared.locked = True
                                _diag_record("AUDIO-LOCK", f"bpm={pll.bpm:.1f}")

                    if AUDIO_HIGH_BAND:
                        hv = high_filt.process(s)
                        if high_onset.process(hv, t):
                            quantum_est.add(t)
                self.shared.kick_env = ko_fast_peak
                capture_busy_accum += time.time() - _busy_t0

                # Per-chunk, not per-sample: these are all coarse (seconds-scale) timeouts, and at
                # 8kHz the old per-sample versions ran ~8000x more often than they could ever
                # change anything — pure CPU burn on a core that's also driving the lights.
                t_now = t0 + samples_seen / rate

                # ── Snare pattern, once per beat of the PLL's grid ──────────────────────────
                # Driven off the grid rather than off onsets: the question is "how strong is the
                # snare ON this beat", which needs a value for every beat, including the ones the
                # snare skips. A beat is only scored once the bins covering its window have
                # arrived, so a hit landing slightly late is still caught.
                if (AUDIO_SNARE_ENABLED and pll.locked and pll.period
                        and pll.phase is not None):
                    if snare_grid != (pll.phase, pll.period):
                        # Reset the accumulator only across a genuine LOCK-STATE gap (audio_lock
                        # actually went False since the last grid, tracked in snare_was_unlocked —
                        # NOT snare_grid's own old period, which is already wiped to None the
                        # instant pll.locked drops, below) AND only when the tempo on the other
                        # side of that gap turns out to differ materially. Two things this must
                        # NOT do, on purpose:
                        #   - reset on an ordinary same-tempo dropout (a drummer's brief pause):
                        #     that's exactly what rotate() below exists to survive without losing
                        #     ~50 beats of good evidence.
                        #   - reset on an in-song tempo EVOLUTION while never unlocking, however
                        #     large a single regrid step ends up being once the continuous
                        #     tempo-adopt vote-gate finally approves it — that curve exists
                        #     specifically so a real tempo change is absorbed smoothly, and this
                        #     must not undercut it by wiping snare evidence out from under it.
                        # Found live 2026-09: a confident-looking (period=8) read appeared within
                        # ~2s of a fresh lock, far faster than AUDIO_SNARE_MIN_BEATS should allow,
                        # because a PRIOR lock at a very different BPM (~127 vs ~101) had left
                        # real (now-irrelevant) evidence sitting in the accumulator — an ordinary
                        # unlock never called snare.reset(), only a genuine silence-triggered
                        # reset_on_silence did, and that didn't fire between these two takes.
                        if (snare_was_unlocked and snare_last_period and pll.period
                                and abs(pll.period / snare_last_period - 1.0) > AUDIO_SNARE_RESET_TOL):
                            snare.reset()
                            snare_beat_i = 0
                            snare_next_beat = None
                        snare_was_unlocked = False
                        if snare_next_beat is None:
                            snare_next_beat = pll.phase + math.ceil(
                                (t_now - pll.phase) / pll.period) * pll.period
                        else:
                            # The PLL re-anchored at (near enough) the SAME period. Keep the
                            # accumulated evidence and rotate it by however many whole beats the
                            # grid moved — throwing away ~50 beats of history on every re-anchor
                            # would mean never settling on anything.
                            shifted = pll.phase + round(
                                (snare_next_beat - pll.phase) / pll.period) * pll.period
                            moved = round((shifted - snare_next_beat) / pll.period)
                            if moved:
                                snare.rotate(-moved)
                            snare_next_beat = shifted
                            if snare_next_beat < t_now:
                                snare_next_beat += pll.period * math.ceil(
                                    (t_now - snare_next_beat) / pll.period)
                        snare_grid = (pll.phase, pll.period)
                        snare_last_period = pll.period
                    while (snare_next_beat is not None
                           and snare_bins and snare_bins[-1][0] >= snare_next_beat + AUDIO_SNARE_WIN_S):
                        bt = snare_next_beat
                        # list(...) first: when using_ext_snare, the snare dongle's own thread is
                        # concurrently appending/popleft-ing this same deque, and iterating a
                        # deque while another thread mutates it raises RuntimeError.
                        vals = [v for (tb, v) in list(snare_bins) if abs(tb - bt) <= AUDIO_SNARE_WIN_S]
                        if vals:
                            snare.update(snare_beat_i, max(vals), bt)
                        snare_beat_i += 1
                        snare_next_beat += pll.period
                    # Publish the pattern snapshot every pass through this branch (chunk rate, not
                    # sample rate — cheap). SceneEngine._beat_pulse_loop reads these through
                    # AudioTempoDetector's properties (which reapply the `and self.locked` gate at
                    # read time — see there) and, when snare_has_anchor, calls
                    # engine._align_to_audio_beat itself: that call has to happen in the main
                    # process, since it hands the engine an absolute time to slide its OWN beat
                    # grid onto (tap/engine live there, not in this child process). Hand the
                    # engine an absolute time known to sit on the reported slot, so the beat GRID
                    # can be aligned to the drums rather than to whenever capture began.
                    self.shared.snare_period = snare.period
                    self.shared.snare_contrast = snare.contrast
                    self.shared.snare_slot = snare.slot
                    if snare.anchor_t is not None:
                        self.shared.snare_anchor_t = snare.anchor_t
                        self.shared.pll_period = pll.period
                        self.shared.snare_has_anchor = True
                else:
                    # Not locked right now — mark the gap (every pass through here, not just the
                    # first) so whenever a grid is next re-established, the reset-vs-rotate check
                    # above knows a genuine lock-state discontinuity happened, not just a period
                    # change while remaining continuously locked.
                    snare_was_unlocked = True
                    if snare_grid is not None:
                        snare_grid = None
                        snare_next_beat = None

                # The autocorrelation is the one genuinely expensive thing in this loop, so it runs
                # on a timer rather than per chunk. Used to back off further once locked+confident
                # (a 4x/8x slower "watchdog" tier, on the theory that a settled grid only needs
                # occasional policing) -- removed 2026-08-31: measured offline, a real tempo RAMP
                # can keep the PLL looking self-consistent enough to hold AUDIO_CONF_HIGH for many
                # seconds while it quietly lags several BPM behind the true, moving tempo (2 test
                # files, up to -7.7/+4.6 BPM by the end of an ~18s ramp) -- confidence measures
                # internal stability, not absolute accuracy, so it doesn't reliably "speed back up
                # by itself" the way the backed-off design assumed. A single constant interval
                # measured equal-or-better on every steady-tempo corpus file too (one file's error
                # dropped from +2.96 to +0.14 BPM), so this is a straight simplification, not a
                # tradeoff -- see scratchpad/findings_2026-08-31_ramp_tracking_fix.md.
                est_every = AUDIO_ODF_INTERVAL_S
                if self.shared.warmup_active:
                    est_every = max(est_every, AUDIO_ODF_WARMUP_INTERVAL_S)
                if tempo_est.ready() and t_now - last_tempo_est >= est_every:
                    last_tempo_est = t_now
                    _busy_t0 = time.time()
                    est_p = tempo_est.estimate()
                    capture_busy_accum += time.time() - _busy_t0
                    pll.apply_tempo_estimate(est_p)
                    # Continuous fine-tune toward the hint, every poll, independent of whether
                    # apply_tempo_estimate's own all-or-nothing regrid fired this tick -- that
                    # regrid only acts on a >AUDIO_TEMPO_ADOPT_TOL disagreement, so a period that's
                    # merely a couple % behind (the kick-onset gain schedule alone is too slow to
                    # close this, especially once accept_count is high) sits there "close enough"
                    # forever, even on a genuinely moving tempo. Bounded so it can only nudge
                    # toward a hint already in the right neighborhood -- an octave error is at
                    # least ~50% off by construction, well outside AUDIO_PLL_HINT_PULL_BOUND -- so
                    # this can never pull toward a wrong octave, only fine-tune within the right
                    # one. See AUDIO_PLL_HINT_PULL_GAIN's own comment for the measured effect.
                    if pll.locked and pll.hint_period and pll.period:
                        ratio = pll.period / pll.hint_period
                        if abs(ratio - 1.0) < AUDIO_PLL_HINT_PULL_BOUND:
                            pll.period += AUDIO_PLL_HINT_PULL_GAIN * (pll.hint_period - pll.period)
                    # Hearing the tempo IS confirmation of it. Off the wire the kick detector
                    # misses runs of beats — fills, quiet bars, a hat-heavy passage — and six
                    # missed beats was dropping the reported lock every fifteen seconds or so
                    # while the BPM on screen stayed perfectly correct. The autocorrelator can
                    # still see the pulse through all of that, so let it hold the lock up.
                    #
                    # Gated on the LEVEL, not on the estimator alone: the ODF window is 8s long,
                    # so for 8s after the music stops it still contains music and would happily
                    # keep confirming a tempo that is no longer playing. The level gate answers
                    # "is there sound right now" in 32ms and is the right authority for that.
                    if (est_p and pll.locked and pll.period
                            and abs(pll.period / est_p - 1.0) <= AUDIO_TEMPO_ADOPT_TOL
                            and t_now - last_sound_t < AUDIO_TEMPO_CONFIRM_SOUND_S):
                        last_confirmed = t_now

                if AUDIO_HIGH_BAND and pll.locked and t_now - last_quantum_apply > 2.0:
                    q = quantum_est.estimate()
                    if q:
                        pll.apply_quantum_hint(q)
                    last_quantum_apply = t_now

                if self._tap_confirm_t > last_confirmed:
                    last_confirmed = self._tap_confirm_t   # a manual tap confirms the beat too
                # Beat-relative, not wall-clock: AUDIO_LOCK_DROP_BEATS of missed beats means the
                # same musical thing at every tempo, where a flat timeout does not.
                # A grid that has been right for a while has earned patience. Six missed beats is
                # a fill, not a reason to blank the BPM readout: measured on the rig, a settled
                # correct lock at 118 BPM was being dropped and re-announced several times a
                # minute while the number on screen never changed. Confidence buys up to
                # AUDIO_LOCK_DROP_CONF_SCALE times longer — but only while the level gate still
                # hears something, so a hard STOP still drops the lock on the short timeout
                # rather than leaving a stale tempo up for ten seconds.
                slack = 1.0
                if (t_now - last_sound_t < AUDIO_TEMPO_CONFIRM_SOUND_S
                        and pll.confidence >= AUDIO_CONF_MID):
                    slack = 1.0 + AUDIO_LOCK_DROP_CONF_SCALE * min(1.0, pll.confidence)
                drop_beats = AUDIO_LOCK_DROP_BEATS * slack
                drop_after = min(AUDIO_LOCK_DROP_MAX_S * slack,
                                 max(AUDIO_LOCK_DROP_MIN_S,
                                     drop_beats * (pll.period or 0.5)))
                if self.shared.locked and t_now - last_confirmed > drop_after:
                    self.shared.locked = False
                    self.shared.confidence = 0.0
                    # The pattern belonged to whatever was playing. Keeping it across a lock drop
                    # would carry one song's backbeat into the next one's intro, which is exactly
                    # the sort of confidently-wrong behaviour the floor exists to prevent.
                    snare.reset()
                    snare_grid = None
                    snare_next_beat = None
                    _diag_record("AUDIO-DROP", f"no confirmed kick for {drop_after:.1f}s "
                                               f"({drop_beats:.0f} beats)")

                # The FAST silence trigger. Independent of no_signal (8s, drives scene changes) and
                # of the lock drop (a few beats, and a lock legitimately free-runs through fills) —
                # this one exists purely so Beat Light stops within a third of a second of the music
                # stopping, which no timeout on the musical timescale can do.
                hold = min(AUDIO_AUDIBLE_HOLD_MAX_S,
                           max(AUDIO_AUDIBLE_HOLD_S,
                               AUDIO_AUDIBLE_HOLD_BEATS * (pll.period or 0.5)))
                audible = t_now - last_sound_t < hold
                if audible != self.shared.audible:
                    self.shared.audible = audible
                # The raw number the two booleans are thresholds of. Auto Dim reads this rather
                # than either of them — it wants its own ~1.5s answer, where `audible` is 0.35-2s
                # (Beat Light) and `no_signal` is 4-8s (the tap-octave release, the self-heal).
                # Written unconditionally: unlike the flags there is no edge to debounce, and a
                # stale value here is what a consumer polling at 20 Hz would trip over.
                self.shared.silent_for = t_now - last_sound_t

                # Refresh the published confidence every chunk, not only on a kick onset. The
                # onset branch alone left it frozen at whatever the last kick happened to leave
                # — through fills, through quiet passages, and through the whole
                # AUDIO_LOCK_DROP_S window — so the UI reading was stale exactly when it was
                # most interesting. pll.confidence is two arithmetic ops; at one chunk (32ms)
                # this is free.
                self.shared.confidence = pll.confidence if self.shared.locked else 0.0

                # Beat-relative, like the lock drop and the audible hold, so "the music stopped"
                # is ONE event rather than three scattered across ten seconds: at 120 BPM this
                # lands at ~4s, just after Beat Light goes dark (~2s) and the lock drops (~3s),
                # instead of trailing them by five. Floored so a gap between songs still can't
                # trigger Auto Dim, which only acts after a further AUDIO_DIM_ENTER_S.
                quiet_after = min(AUDIO_NO_SIGNAL_MAX_S,
                                  max(AUDIO_NO_SIGNAL_MIN_S,
                                      AUDIO_NO_SIGNAL_BEATS * (pll.period or 0.5)))
                if not self.shared.no_signal and t_now - last_sound_t > quiet_after:
                    self.shared.no_signal = True
                    # The one release condition for the tap octave lock, alongside a fresh tap.
                    # "Until the next tap or complete silence" is the operator-facing rule, and
                    # this flag is the rig's existing definition of the room having actually
                    # stopped — the same one Auto Dim rides on. A lock drop or a quiet fill
                    # deliberately does NOT release it; those are the moments the lock is for.
                    pll.release_tap_octave("silence")
                    _diag_record("AUDIO-SILENCE",
                                 f"no sound for {quiet_after:.1f}s (gate={gate:.0f} "
                                 f"peak={peak})")

                # Bounded self-heal for a capture that has gone deaf — gain re-apply, then a
                # device reopen, escalating while the silence lasts and reset by any real sound.
                # The clock is self._heal (instance, not local) precisely because the reopen
                # below ends this function; see _SilenceHeal for what that cost.
                _act = self._heal_step(self._heal, device, t_now, self.shared.no_signal)
                if _act == "gain":
                    _diag_record("AUDIO-HEAL",
                                 f"silent {self._heal.quiet_for:.0f}s, re-applying mixer "
                                 f"gain -> {self._apply_mixer_gain(device)}")
                elif _act == "reopen":
                    self._benign_reopen = True   # tell _run this wasn't a real error
                    _diag_record("AUDIO-HEAL",
                                 f"silent {self._heal.quiet_for:.0f}s, reopening {device}")
                    break   # _run reopens the device on the next pass

                # Has the Ui24 mixer turned up while we have been listening to the aux dongle?
                # Without this the answer is only ever asked at loop ENTRY, and a loop that is
                # hearing audio never exits -- which is why plugging the mixer in used to need a
                # restart. Benign, like the self-heal reopen above: this is not an error and must
                # not cost heard_sound_ever (see the comment block in _run).
                if wall >= next_src_check:
                    next_src_check = wall + AUDIO_SOURCE_RECHECK_S
                    if self._better_source_available(device):
                        self._benign_reopen = True
                        # Not on Health: the "listening to …" line that follows is the one a
                        # person wants. This stays in /diag for debugging the switch itself.
                        _diag_record("AUDIO-SOURCE-DBG",
                                     f"Ui24 mixer available, leaving {device} for it")
                        break   # _run re-picks, and _find_device prefers the mixer

                if AUDIO_LEVEL_LOG_S and wall - last_level_log >= AUDIO_LEVEL_LOG_S and lvl_chunks:
                    # The only window into what the mic is actually hearing. peak/mean/rms are raw
                    # sample units out of 32767; above% is the fraction of chunks that cleared the
                    # gate, i.e. how much of the window counted as "sound" at all.
                    _diag_record("AUDIO-LEVEL",
                                 f"peak={lvl_peak:.0f} mean={lvl_sum / lvl_chunks:.0f} "
                                 f"rms={(lvl_sumsq / lvl_chunks) ** 0.5:.0f} "
                                 f"above={100.0 * lvl_above / lvl_chunks:.0f}% "
                                 f"gate={gate:.0f} clip={lvl_clipped} "
                                 f"mic_gain={self._mixer_gain_readback(device)}"
                                 f"@{self._gain_node(device)} "
                                 f"no_signal={self.shared.no_signal}")
                    last_level_log = wall
                    lvl_peak = lvl_sum = lvl_sumsq = 0.0
                    lvl_chunks = lvl_above = lvl_clipped = 0

                if AUDIO_CLOCK_LOG_S and wall - last_clock_log >= AUDIO_CLOCK_LOG_S:
                    span = wall - last_clock_log
                    cpu1 = time.process_time()
                    # realtime<1.0 means samples are arriving/being processed slower than real
                    # time (driver overruns or a CPU-bound loop) — that shortfall is exactly what
                    # the slew above absorbs. cpu% is the WHOLE process (3.6 has no thread_time),
                    # so it includes the light-driver threads, not just this loop. busy% is this
                    # thread's OWN wall-clock time spent inside the per-sample chain plus the
                    # periodic estimate() call, this window — the split cpu% can't give: low
                    # busy% with a bad realtime%/lag means this thread is ready but not being
                    # SCHEDULED (GIL/other threads), not that its own work got expensive.
                    self.shared.capture_busy_s = capture_busy_accum / span * 100.0
                    _diag_record("AUDIO-CLOCK",
                                 f"rate={rate:.0f} skew={skew:+.3f}s lo={skew_lo:+.3f}s "
                                 f"realtime={(samples_seen / rate) / max(1e-6, wall - t_start):.3f}x "
                                 f"win={((samples_seen - clock_samples0) / rate) / span:.3f}x "
                                 f"skewmax={clock_skew_max:.3f}s resync={clock_resyncs} "
                                 f"lag={lag_dropped_s:.2f}s/{lag_events} "
                                 f"cpu={(cpu1 - cpu0) / span * 100:.0f}% "
                                 f"busy={self.shared.capture_busy_s:.0f}%")
                    last_clock_log = wall
                    cpu0 = cpu1
                    clock_samples0 = samples_seen
                    clock_skew_max = 0.0
                    clock_resyncs = 0
                    capture_busy_accum = 0.0

                    # Per-window like the rest of this line: "did we fall behind during THIS
                    # minute" is the actionable question. A cumulative total would average away a
                    # bad patch exactly the way `realtime=` averaged away the backlog itself.
                    lag_dropped_s = 0.0
                    lag_events = 0
        finally:
            self._pll = None
            self._proc = None
            try:
                dsp.close()
            except Exception:
                pass


