class GoveeDriver:
    PORT = 4003
    KEEPALIVE_S = 1.0   # re-send an unchanged color at most this often (heals dropped UDP)
    # Ceiling per bulb — a newer frame always carries the latest color shortly after a dropped one.
    # Forced sends (on/off, color changes) bypass this and always land.
    MIN_SEND_S = 0.05  # 50 ms → ≤20 packets/sec/bulb
    # Beat Light reassert nudges skip wire changes smaller than this many counts (~2% brightness)
    # — see _send_ip's min_delta. Keeps the decay tail from bursting the whole fleet per step.
    NUDGE_MIN_DELTA = 6
    strip_ips = frozenset()   # class default so a driver built without __init__ still has it
    # Addresses a confirmed fault has PROVEN are not listening (SceneEngine.start_health_monitor
    # keeps this current from self.faults; only lan_off / off_network land here, never the
    # unproven not_replying). Such a bulb is dark and ignoring us, but at scene rate it was
    # still taking ~10 packets/sec of 2.4 GHz airtime away from the lights that do work —
    # measured on the rig 2026-09-21, four bulbs streaming at 9-15/s while answering nothing.
    quiet_ips = frozenset()
    QUIET_RETRY_S = 5.0   # trickle rate for those. Slow enough to stop shouting; often enough
    # that a bulb is repainted within seconds of coming back, without waiting for a health sweep.

    # Addresses that have ANSWERED us at least once since this process started. Not the same
    # question as quiet_ips: that one is "we proved it stopped listening", this one is "it has
    # never yet proved it is there at all". A mapped address we have never heard from may be a
    # bulb that is still booting, still finding the AP, or still bringing its LAN listener up.
    # Streaming a scene at it through that window means every Govee bulb on the rig gets hit with
    # a packet flood in the seconds it is least ready for one -- and an abrupt whole-rig power
    # cut is exactly when every bulb is in that state at once. See SceneEngine._startup_listen
    # for why this is the suspect and how the gate is lifted.
    heard_ips = frozenset()
    # ...but ONLY when someone has deliberately armed the gate. The class default is off so that
    # every other way a driver gets built -- calibration, the simulator, a test -- is ungated by
    # construction and can never be darkened by this. start_health_monitor arms it once, at
    # startup, and _startup_listen is the only thing that ever disarms it.
    unheard_gate = False
    # Test-only switch for the power-off investigation (2026-10-18): some H14A1 bulbs come back
    # bright white with LAN Control off after an abrupt whole-rig power cut. The leading guess is
    # that a bulb saves each new colour to its flash and the cut lands mid-save. POST /bulbs/hush
    # sets this so every bulb holds its colour and hears NOTHING from us (no keepalive, no Beat
    # Light) before a power cut, which tells us whether our stream is involved at all. Class-level
    # so a driver rebuilt by a remap honours it too; never persisted, so a restart always clears it.
    hushed = False

    def __init__(self, ips):
        self._ips = list(ips)
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.min_send_s = type(self).MIN_SEND_S
        # Dirty-tracking: skip a send when the bulb is already at that color.
        self._last = {}     # ip -> (r, g, b) last actually TRANSMITTED (post pulse_blend)
        self._last_t = {}   # ip -> monotonic time of last send
        # Beat Light: the last TRUE color requested by a caller (scene code or a pulse reassert),
        # before any pulse_blend transform. Kept separate from self._last (which holds whatever
        # was actually put on the wire) so a pulse ramp always re-derives its flash from the real
        # target — never from its own previous boosted output, and never stomped by a scene's
        # concurrent write landing between two ramp ticks (both paths go through _send_ip, which
        # applies whatever pulse_blend currently is to this same true value).
        self._last_true = {}   # ip -> (r, g, b, on)
        # ip -> "this bulb's current true color is a DARK_REST_SCENES background rest, not the
        # scene's own hero pixel". _send_ip leaves those out of the beat flash — see _bri_apply.
        self._resting = {}
        self.pulse_blend = 1.0   # 1.0 = normal (no effect); 0.0 = full flash peak
        self.pulse_cap = 5.0     # max peak multiplier; None = uncapped (Beat Light "hard" mode)
        self.pulse_tint = None   # Beat Light's flash tint (strip_worker._pulse_flash)
        # Strips the engine currently drives as razer streams (kept current by
        # SceneEngine._resolve_seg_counts). _send_ip refuses them outright: a colorwc knocks an
        # H61D3 out of streaming mode, so the strip freezes on that colour while its worker keeps
        # streaming frames it ignores. Found live 2026-09-15 on rope #19: a missed scan filed it as
        # a bulb, _last_true kept it forever, and every Beat Light pulse_reassert re-froze it.
        self.strip_ips = frozenset()

    def forget(self, ip):
        """Drop everything this driver remembers about an ip, so no reassert path can ever
        resend to it. Used when an ip turns out to be a strip."""
        with self._lock:
            for d in (self._last, self._last_t, self._last_true, self._resting):
                d.pop(ip, None)

    @property
    def bulb_ips(self):
        return [ip for ip in self._ips if ip is not None]

    @staticmethod
    def _pkt(r, g, b):
        return json.dumps({"msg": {"cmd": "colorwc", "data": {
            "color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0,
        }}}).encode()

    def _send_ip(self, ip, r, g, b, on, force=False, min_delta=0):
        """Unicast one bulb, skipping redundant sends. Caller must hold self._lock.
        `min_delta` (Beat Light reassert nudges only) additionally skips a send whose wire bytes
        moved by less than that many counts per channel — an ease-out decay's tail is a train of
        1-6-count steps, each imperceptible but each a full fleet-wide packet burst; the ramp's
        forced final step still lands the exact true color, so skipped tail packets cost at most
        a ~2% brightness snap at the end."""
        if ip is None or ip in self.strip_ips:
            return          # never colorwc a streaming strip — see strip_ips in __init__
        self._last_true[ip] = (r, g, b, on)
        if ip[:4] == "dmx:":
            # A wired DMX fixture (is_dmx). Same Beat Light boost as a bulb, then straight into
            # the universe: none of what follows is about DMX. Off is a true 0 (the 1,1,1 below
            # keeps a Govee bulb's radio awake), there is no airtime to cap, and a fixture can
            # never "answer", so the quiet/unheard gates would only hold it dark.
            if not on:
                r = g = b = 0
            elif self.pulse_blend != 1.0 and not self._resting.get(ip):
                r, g, b = _pulse_flash(r, g, b, self.pulse_cap, self.pulse_blend,
                                       self.pulse_tint)
            dmx_output().set_rgb(dmx_start(ip), int(r), int(g), int(b))
            self._last[ip] = (int(r), int(g), int(b))
            self._last_t[ip] = time.monotonic()
            return
        if self.hushed:
            # See hushed. Ahead of every other guard and of `force`: the point is total silence.
            _RADIO["tx_blocked"] += 1
            return
        if not on:
            r, g, b = 1, 1, 1
        elif self.pulse_blend != 1.0 and not self._resting.get(ip):
            r, g, b = _pulse_flash(r, g, b, self.pulse_cap, self.pulse_blend, self.pulse_tint)
        r, g, b = int(r), int(g), int(b)
        now = time.monotonic()
        if ip in self.quiet_ips and now - self._last_t.get(ip, 0.0) < self.QUIET_RETRY_S:
            # Proven deaf — see quiet_ips. This deliberately applies to FORCED sends too: a
            # scene change is urgent for the stage, but a bulb that cannot hear us has no more
            # use for an urgent packet than a routine one, and forced full-fleet repaints are
            # exactly when the air is tightest. Counted as blocked, same as the rate cap.
            _RADIO["tx_blocked"] += 1
            return
        if self.unheard_gate and ip not in self.heard_ips:
            # Never heard from in this run -- see heard_ips. Total silence, not the quiet_ips
            # trickle: a bulb we have PROVED is deaf cannot be harmed by a packet, but one that
            # has not answered yet may simply be mid-boot, and not disturbing it is the entire
            # point of the gate. Like the quiet guard this is ahead of `if not force`, so a scene
            # change cannot punch through it either. The probe in _startup_listen is the one
            # thing still talking to this address, at roughly one packet every two seconds
            # against the ~250/sec the rig would otherwise be sending.
            _RADIO["tx_blocked"] += 1
            return
        if not force:
            last = self._last.get(ip)
            same = last == (r, g, b)
            since = now - self._last_t.get(ip, 0.0)
            if same and since < self.KEEPALIVE_S:
                return  # already at this color and keepalive not yet due
            if not same and since < self.min_send_s:
                # A colour change the wire refused to carry yet. Counted (see _RADIO): this is
                # the demand side of airtime — how much the show wanted to say versus how much
                # 20 packets/sec/bulb allows — and it is the number an airtime governor would
                # have to be built against. Free: this branch was already returning.
                _RADIO["tx_blocked"] += 1
                return  # rate cap: a newer frame will carry the latest color in <min_send_s
            if min_delta and not same and last is not None and \
               max(abs(r - last[0]), abs(g - last[1]), abs(b - last[2])) < min_delta:
                return  # sub-perceptual nudge — not worth a packet (see docstring)
        if not _sendto_safe(self._sock, self._pkt(r, g, b), ip, self.PORT, "colorwc"):
            return
        self._last[ip] = (r, g, b)
        self._last_t[ip] = now
        _diag_tx(ip, r, g, b)   # forensics: count the real on-wire packet

    def set_all(self, r, g, b, on=True, force=False, spread_s=0.0):
        """Unicast to each known IP — broadcast goes via WAN on multi-interface router.

        `spread_s` smears a big forced full-stage burst across a short window instead of firing all
        N packets in one tight loop — at 70–80 bulbs a synchronized burst is the worst case for the
        shared 2.4 GHz airtime (the trigger for Govee BLE-fallback drops). Off (0.0) by default, so
        small rigs send exactly as before."""
        if not self._ips:
            return
        live = [ip for ip in self._ips if ip is not None]
        if spread_s > 0 and len(live) > 40:
            gap = spread_s / len(live)
            for ip in self._ips:
                with self._lock:
                    self._resting[ip] = False   # a whole-fleet write has no rest pixels
                    self._send_ip(ip, r, g, b, on, force)
                if gap:
                    time.sleep(gap)
            return
        with self._lock:
            for ip in self._ips:
                self._resting[ip] = False
                self._send_ip(ip, r, g, b, on, force)

    def set_light(self, index, r, g, b, on=True, force=False, resting=False):
        """Set one light. on=False dims to near-black to keep bulb powered. `resting` marks a
        DARK_REST_SCENES background-rest color rather than the scene's own hero pixel — never
        boost it on a beat, see _send_ip."""
        if index < 0 or index >= len(self._ips) or self._ips[index] is None:
            return
        with self._lock:
            self._resting[self._ips[index]] = resting
            self._send_ip(self._ips[index], r, g, b, on, force)

    def clear_rate_cap(self):
        """Forget when each bulb was last sent to, so the very next frame goes out immediately
        instead of being swallowed by MIN_SEND_S. Only for a scene change out of a scene that
        just did a FORCED full-fleet write — Strobe's off-half is the case this exists for: it
        leaves every bulb at near-black with a fresh _last_t stamp, so the incoming scene's first
        (unforced) frame is dropped by the rate cap and the stage stays dark until a later frame
        gets through. Deliberately does NOT touch _last: dirty-tracking still suppresses genuinely
        redundant packets, so this can't cause a burst on a stage that is already correct."""
        with self._lock:
            self._last_t.clear()

    def pulse_reassert(self, final=False):
        """Beat Light: re-send every bulb's TRUE target (self._last_true) through the normal send
        path, so it picks up whatever self.pulse_blend currently is. Runs UNFORCED mid-ramp — the
        dirty check + per-bulb rate cap in _send_ip stay in charge, so a bulb whose post-blend
        wire bytes haven't changed gets no packet at all, and one that just took a scene write
        isn't pushed past min_send_s (a dropped step is retried by the next one). The old forced
        version was the soft-mode strobe: a forced full-fleet burst on every ramp step put 91% of
        all packets into synchronized 13-17-packet bursts at 20 bursts/sec (measured offline),
        the exact load Govee firmware answers with BLE-fallback drops — bulbs then render stale
        peaks late and skip decay steps, which reads as an on/off strobe for the whole decay
        window. `final=True` (a ramp's last step, hard mode's edges) forces past the caps so the
        peak/true-color restore is always guaranteed to land."""
        self._reassert(force=final, min_delta=0 if final else self.NUDGE_MIN_DELTA)

    def reassert_stale(self, older_than, skip_ips=()):
        """Re-send the true target of every bulb that has not had a packet in `older_than`
        seconds, forced past both the dirty check and the rate cap.

        The heal for a bulb that missed a write with no frame coming to correct it. Dirty-tracking
        assumes a sent packet arrived: once self._last says a bulb is black, nothing more is sent
        for as long as the stage stays black — so a bulb that was off the air (or simply dropped
        the packet) during the transition holds its old color indefinitely. That is not a
        millisecond race; a static scene sends NOTHING, so the window is however long the scene
        lasts. Observed 2026-09-08 as two bulbs stuck green through 32 minutes of a silent Off,
        with the engine and the driver both certain the whole rig was black.

        Per-BULB staleness rather than "the whole stage is idle" (which is what this was until
        2026-09-08) because idleness is not the real condition. A scene that animates some bulbs
        and leaves others alone — a chase down one row, anything that only writes the slots it
        changes — keeps the stage busy while those untouched bulbs go just as unheard as they do
        under Off. Keying off each bulb's own last packet covers that case and still behaves
        exactly as before on a static stage, where every bulb is stale at once.

        Cost is bounded by construction: a bulb the scene IS painting is never stale, so it never
        gets an extra packet, and the worst case is one packet per bulb per interval.

        KEEPALIVE_S cannot cover this by itself — it is a rate limit inside _send_ip, so it only
        heals while something is already sending. This is the caller that turns it into a
        schedule. See SceneEngine._idle_reassert_loop for when it runs.

        `skip_ips` is the strips: they are driven as razer frames by the flush loop, which has its
        own keepalive, and a colorwc packet arriving at a strip mid-stream is one of the ways a
        strip silently falls out of streaming mode and goes black. Bulbs only."""
        cutoff = time.monotonic() - older_than
        with self._lock:
            stale = [ip for ip, t in self._last_t.items() if t <= cutoff]
            # A bulb that has never been sent to at all has no _last_t entry, but it does have a
            # true color the moment any caller has set one — include it, or a bulb whose very
            # first write was the one that got lost is the one case this never heals.
            stale += [ip for ip in self._last_true if ip not in self._last_t]
        self._reassert(force=True, min_delta=0, skip_ips=skip_ips, only_ips=set(stale))

    def reassert_idle(self, skip_ips=()):
        """reassert_stale with no staleness requirement: repaint the whole fleet, forced.
        Same guarantee, no waiting — for the moments we already know the stage may be wrong
        (a device rejoining, a scene wedge) rather than the steady background sweep."""
        self._reassert(force=True, min_delta=0, skip_ips=skip_ips)

    def _reassert(self, force, min_delta, skip_ips=(), only_ips=None):
        with self._lock:
            for ip, (r, g, b, on) in list(self._last_true.items()):
                if ip not in self._ips or ip in skip_ips:
                    continue
                if only_ips is not None and ip not in only_ips:
                    continue
                self._send_ip(ip, r, g, b, on, force=force, min_delta=min_delta)


_discovery_lock = threading.Lock()
_last_scan_devices: dict = {}  # {ip: sku} populated by each discover_govee call
_last_scan_ids: dict = {}      # {ip: govee_device_id} stable hardware ID, survives IP drift
# {ip: monotonic time} of the last accepted reply, from ANY discover_govee call. All calls share
# port 4002, so a slow light's reply to Map's probe is often read by the strip watchdog's or the
# health monitor's call instead. discover_govee_until counts those too. See its comment.
_last_heard_t: dict = {}
_engine_ref = [None]           # set by main() once the engine exists; lets discover_govee reach it

def _rearm_all_strips(reason):
    """Best-effort: forget every strip's razer-activation state so the flush loop redoes the
    full first-time activation (brightness pin -> razer ON -> settle) on its very next frame.

    Why this exists: pairing a brand-new Govee device via the Govee app appears to trigger an
    account-wide LAN-control/streaming-session resync on Govee's side — every OTHER strip stays
    on Wi-Fi and keeps answering discovery probes throughout, so the engine's Wi-Fi-drop-based
    strip watchdog (_strip_watchdog_loop) never notices anything is wrong, yet the strips
    silently stop obeying frames (confirmed live 2026-07-16: tcpdump showed frames still
    streaming at 40Hz to every strip while none of them were lighting up; a full service
    restart — which wipes this same in-memory state — fixed it instantly). This re-triggers
    that same recovery automatically instead of requiring an SSH restart.

    Deliberately NOT a periodic/blind re-arm: a redundant razer-ON sent to an already-obeying
    strip visibly re-inits streaming mode on some SKUs (H61D3 blinked once per re-send, see
    StripDriver.frame). Only fires on the specific, rare event most likely to cause the
    account-wide resync — a genuinely new device IP showing up on the LAN — not on a timer."""
    engine = _engine_ref[0]
    if engine is None:
        return
    try:
        ips = engine._armed_strip_ips()   # worker-aware — see SceneEngine._armed_strip_ips
    except Exception:
        return
    if not ips:
        return
    if not getattr(engine, "strip_auto_rearm", True):
        engine._auto_rearm_blocked("%d strip(s)" % len(ips), reason)
        return
    print(f"[Strips] {reason} — re-arming {len(ips)} strip(s) as a precaution")
    for ip in ips:
        engine.strips.rearm(ip)
        engine._strip_worker_rearm(ip)

