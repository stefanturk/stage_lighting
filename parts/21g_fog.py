# Fog machine rules (2026-12-26): the Admin hold button and auto-fog.
#
# Two layers on purpose. DmxOutput.fog() is the hard one: fog only ever exists as a level with a
# deadline, checked by the DMX sender on every frame, so nothing here can leave it running. This
# class only decides WHEN to ask for fog. Every limit lives on the server, never in the page: two
# iPads share one wait, and a page that vanishes mid-press stops the fog within HOLD_BEAT_S.
#
# Found by eye on the real machine (2000 W, dual nozzle): level 32 and below makes nothing, 48 for
# 0.5 s is "the very weakest", 64 is soft, 144 pretty strong. So strength is steps, not % ("it seems to
# work like that", 2026-12-27); more may be added once tried on the machine.


class FogMachine:
    HOLD_BEAT_S = 0.5           # the page repeats "still holding" faster than this, or fog stops
    HOLD_MAX_S = 30.0           # one press, however long it is held: a safety stop, not a setting
    TICK_S = 0.1
    WAKE_GRACE_S = 3.0          # a scene starting this soon after an un-dim counts as "music is on"
    # Scenes whose beams show in smoke: the laser scenes, then the big swivel movers.
    BEAM_SCENES = frozenset(("ocean", "sparkle", "stars",
                             "lightsabers", "chase", "siren", "radar", "rainbow", "shift"))
    LEVELS = ((DmxOutput.FOG_MIN, "Weakest"), (64, "Soft"), (144, "Strong"), (255, "Max"))
    # name: (default, lowest, highest)
    NUMBERS = {"wait_min": (10.0, 1.0, 60.0),           # auto-fog at most once every this long
               "puff_s": (0.5, 0.1, 10.0),            # see puff_len
               "puff_level": (48, DmxOutput.FOG_MIN, 255)}
    SWITCHES = {"auto": False, "on_wake": True, "on_scene": True}
    # By eye: 0.1 s makes fog at 64 but not at 48, which needs 0.5 s.
    SHORT_OK_LEVEL, WEAK_MIN_S = 64, 0.5

    def __init__(self, engine):
        self.engine = engine
        self._lock = threading.RLock()
        self.cfg = {k: v[0] for k, v in self.NUMBERS.items()}
        self.cfg.update(self.SWITCHES)
        now = time.monotonic()
        self._started = now         # auto-fog waits one full wait after start-up
        self._last = None           # when fog last ended (button or auto)
        self._last_why = None
        self._skipped = False       # the wait was waved off by hand; the next fog, any fog, brings it back
        self._auto_until = 0.0      # end of the auto puff now running
        self._hold = None           # [press id, started, alive until]
        self._ended = deque(maxlen=64)      # presses that are over: a late beat can't restart one
        self._seen_exit = getattr(engine, "_dim_exit_mono", -1e9)
        self._seen_scene = getattr(engine, "current", None)
        self._thread = None

    @classmethod
    def step(cls, level):
        """The strength step nearest to `level`: anything asked for, or saved before there were steps."""
        return min((v for v, _ in cls.LEVELS), key=lambda v: abs(v - level))

    # ── settings ────────────────────────────────────────────────────────────────
    def _clean(self, d):
        """The known keys of `d`, clamped to their ranges; anything malformed is dropped."""
        out = {}
        for k, v in (d if isinstance(d, dict) else {}).items():
            if k in self.SWITCHES:
                out[k] = bool(v)
            elif k in self.NUMBERS:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(v):
                    continue
                default, lo, hi = self.NUMBERS[k]
                v = max(lo, min(hi, v))
                out[k] = self.step(v) if k == "puff_level" else round(v, 2)
        return out

    def load(self, settings):
        self.cfg.update(self._clean((settings or {}).get("fog")))

    def set(self, d, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            new = self._clean(d)
            self.cfg.update(new)
            if not self.cfg["auto"] and now < self._auto_until:     # off means off, mid-puff too
                self._auto_until = 0.0
                dmx_output().fog_stop()
            return dict(self.cfg)

    # ── the button ──────────────────────────────────────────────────────────────
    def hold(self, press, level, now=None):
        """One "still holding" beat of press `press`. Fog runs until HOLD_BEAT_S after the last beat,
        never past HOLD_MAX_S from the first."""
        now = time.monotonic() if now is None else now
        out = dmx_output()
        with self._lock:
            if out.fog_start is None or not out.enabled:
                return {"fog": False, "why": "none"}
            if press in self._ended:
                return {"fog": False, "why": "over"}
            h = self._hold
            if h is not None and h[0] != press:
                if now < h[2]:
                    return {"fog": False, "why": "busy"}        # another screen is holding it
                self._ended.append(h[0])
                h = None
            if h is None:
                h = self._hold = [press, now, now]
            left = h[1] + self.HOLD_MAX_S - now
            if left <= 0:
                self._end_hold(now)
                return {"fog": False, "why": "max"}
            secs = min(self.HOLD_BEAT_S, left)
            h[2] = now + secs
            self._auto_until = 0.0
            out.fog(self.step(level), secs)
            self._last, self._last_why, self._skipped = h[2], "button", False
            return {"fog": True, "left_s": round(left, 2)}

    def release(self, press, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            if self._hold is not None and self._hold[0] == press:
                self._end_hold(now)
            elif press not in self._ended:
                self._ended.append(press)

    def _end_hold(self, now):
        self._ended.append(self._hold[0])
        self._hold = None
        self._last = now
        dmx_output().fog_stop()

    # ── auto-fog ────────────────────────────────────────────────────────────────
    def _wait_s(self):
        return self.cfg["wait_min"] * 60.0

    def puff_len(self):
        """How long an auto puff really runs: a weak one shorter than WEAK_MIN_S would make no fog."""
        s = self.cfg["puff_s"]
        return s if self.cfg["puff_level"] >= self.SHORT_OK_LEVEL else max(s, self.WEAK_MIN_S)

    def ready_in(self, now):
        """Seconds until auto-fog may fire again (0 = now)."""
        if self._skipped:
            return 0.0
        since = self._started if self._last is None else max(self._last, self._started)
        return max(0.0, since + self._wait_s() - now)

    def skip_wait(self):
        """Admin's countdown was tapped: auto-fog may fire at its next trigger, this once."""
        with self._lock:
            self._skipped = True
        return {"ready_in_s": 0}

    def restart_wait(self, now=None):
        """The countdown was tapped while ready: wait all over again, as if fog had just run (none does)."""
        with self._lock:
            self._skipped, self._started = False, time.monotonic() if now is None else now
        return {"ready_in_s": int(self._wait_s())}

    def _music(self):
        eng = self.engine
        at = getattr(eng, "audio_tempo", None)
        return not (getattr(eng, "_auto_silent_active", False)
                    or at is None or at.no_signal)

    def tick(self, now=None):
        now = time.monotonic() if now is None else now
        eng = self.engine
        with self._lock:
            exit_t, scene = getattr(eng, "_dim_exit_mono", -1e9), eng.current
            woke, self._seen_exit = exit_t != self._seen_exit, exit_t
            changed, self._seen_scene = scene != self._seen_scene, scene
            out = dmx_output()
            if (not self.cfg["auto"] or out.fog_start is None or not out.enabled
                    or self._hold is not None and now < self._hold[2]
                    or scene == "off" or self.ready_in(now) > 0
                    or getattr(eng, "_mapping_active", False) or getattr(eng, "_remap_active", False)
                    # a simulated show must never fog the real room
                    or getattr(eng, "_sim_devices", False) and out.backend != "null"):
                return None         # too early or blocked: skipped, never saved for later
            why = None
            if woke and self.cfg["on_wake"]:
                why = "wake"
            elif (changed and self.cfg["on_scene"] and scene in self.BEAM_SCENES
                    and (self._music() or now - exit_t < self.WAKE_GRACE_S)):
                why = "scene"
            if why is None:
                return None
            secs = self.puff_len()
            out.fog(self.cfg["puff_level"], secs)
            self._auto_until = self._last = now + secs
            self._last_why, self._skipped = why, False
        _diag_record("FOG", "auto puff (%s): %.1f s at %d" % (why, secs, self.cfg["puff_level"]))
        return why

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="fog", daemon=True)
            self._thread.start()

    def _run(self):
        while True:
            time.sleep(self.TICK_S)
            try:
                self.tick()
            except Exception as exc:
                _diag_record("FOG", "tick failed: %r" % (exc,))
                time.sleep(5.0)

    # ── /state ──────────────────────────────────────────────────────────────────
    def state(self):
        """None while no fog machine is switched on in Devices: the page then shows nothing of it."""
        out = dmx_output()
        if out.fog_start is None or not out.enabled:
            return None
        now = time.monotonic()
        with self._lock:
            return dict(self.cfg, firing=out.fog_now(now) > 0, ready_in_s=int(self.ready_in(now)),
                        last_ago_s=None if self._last is None else max(0, int(now - self._last)),
                        last_why=self._last_why, levels=self.LEVELS, scenes=sorted(self.BEAM_SCENES))


def fog_shutdown():
    """Before this process goes away: put a fog-off frame on the wire. A machine that keeps its last
    DMX value would otherwise fog on until the next start."""
    out = _DMX[0]
    if out is not None and out.fog_stop():
        time.sleep(0.12)            # a few frames
