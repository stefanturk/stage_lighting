# ── HTTP Server ───────────────────────────────────────────────────────────────

# How often a PARKED loop wakes anyway, as a backstop against a missed signal. Both loops below
# are signalled the instant they have work, so this is not a latency budget — it is the interval
# at which a lost wake-up would be noticed, and it is why neither can deadlock if one is dropped.
# Half a second costs ~2 wakes/second each; the 50Hz and 40Hz they replaced cost 3.6% and 5.2% of
# a core respectively, at idle, forever. See [[render-loop-measured-2026-09-09]] for why a bare
# wake is expensive here: on this CPU the GIL handoff, not the loop body, is the cost.
TAPCHASE_IDLE_POLL_S = 0.5
MIC_POLL_S = 0.01        # armed: the brief is "like an auto-mute", and 10ms is the fastest a
                         # light can honestly be told about an 8ms capture block.
MIC_IDLE_POLL_S = 0.5    # parked: nothing is configured, so this is only a backstop in case a
                         # wake is ever missed. See _mic_light_loop.
PULSE_QUEUE_IDLE_POLL_S = 0.5

STATE_CACHE_S = 0.1    # cap /state's recomputation rate to ~10Hz. The iPad polls at ~30Hz
                       # (_pollIntervalMs in ui/index.html), and the UI is a reference display
                       # allowed to lag — the real lights are not. This protects the audio
                       # capture thread's CPU/GIL budget from a handler that rebuilds a full
                       # per-light state dict (several O(lights) passes) on every request.
                       # Was 0.25 (4Hz): raised 2026-08-29 once a rebuild's own cost came down to
                       # ~30-80ms (from ~1.5-1.9s) after fixing the KEEPALIVE_S/audio-poll/proc-
                       # scan/signal_levels costs earlier this session — see
                       # [[chronic-cpu-load-strip-flush-beat-pulse]]. HIL-verify under real audio
                       # before trusting this value; a rebuild that's slow again (e.g. a future
                       # per-request I/O regression) will cost proportionally more at 10Hz than
                       # it did at 4Hz, so re-measure if cpu_load1 ever climbs unexpectedly.
                       #
                       # That warning came true on 2026-09-08 — and is now ENFORCED rather than
                       # just written down. The rig grew (four 15-segment strips + 10 bulbs) and
                       # a rebuild measured 96ms MEDIAN on the router, well past the 30-80ms this
                       # 10Hz value was chosen for. At 10Hz that is ~1000ms of work per second:
                       # /state alone would eat a whole core whenever the iPad is open (the UI
                       # polls at ~30Hz, so this cache rate IS the rebuild rate), stolen straight
                       # from the scene and flush loops — the "laggy when I was doing a lot on the
                       # iPad" report. No single fixed rate can be right for both a 5-light rig
                       # and a 100-strip one, so this is now the FLOOR, and the interval actually
                       # used is derived from what a rebuild really costs (see STATE_CACHE_DUTY).
STATE_CACHE_DUTY = 4.0     # Rebuild at most once per (4 x its own measured cost), so /state is
                           # capped near 25% of one core however big the rig gets. A cheap 20ms
                           # rebuild stays at the 10Hz floor; the measured 96ms one settles around
                           # 2.6Hz, still live-feeling for a display explicitly allowed to lag.
STATE_CACHE_MAX_S = 1.0    # ...but never slower than 1Hz however expensive things get. Past this
                           # the UI stops feeling connected to the lights, and a rebuild costing
                           # 250ms+ is a bug to fix rather than a rate to keep backing off from.



def _state_cache_interval(build_s):
    """How long to serve a cached /state, given what the last rebuild actually cost.

    The policy in one line: never spend more than 1/STATE_CACHE_DUTY of a core describing the
    rig. Held between a floor (STATE_CACHE_S — no point going faster than the UI can use) and a
    ceiling (STATE_CACHE_MAX_S — below 1Hz the UI stops feeling connected to the lights)."""
    return min(STATE_CACHE_MAX_S, max(STATE_CACHE_S, build_s * STATE_CACHE_DUTY))


METRICS_CACHE_S = 1.0        # delta responses — matches the sampler's own cadence
METRICS_FULL_CACHE_S = 5.0   # the one expensive response: a decimated full-history dump
DIAG_CACHE_S = 0.5     # /diag has no built-in caller-side throttling (unlike the iPad's /state
                       # polling) — it's a manual debugging endpoint, so nothing stopped a repeat-
                       # curl polling loop from re-serializing the WHOLE ring (up to 900 entries,
                       # ~75 minutes) on every single call. Live-measured 2026-08-25: polling /diag
                       # every 0.3-0.5s drove audio_skew from ~1s to 99s in about two minutes, then
                       # it recovered on its own once the polling stopped — this endpoint was
                       # capable of manufacturing the exact symptom it's meant to help diagnose.
DIAG_DEFAULT_ENTRIES = 200  # default cap on entries serialized per call, same reasoning as the
                       # cache above — most debugging only needs recent history; pass ?n=<count>
                       # for more (still bounded by the ring's own 900-entry maxlen).

def make_handler(engine: SceneEngine, virtual: VirtualDriver, tap: TapTempo):
    ui_file = Path(__file__).parent / "ui" / "index.html"

    def _page_icon_png():
        """The page's own home-screen icon (the base64 PNG in its apple-touch-icon link), as bytes; None if it is not there."""
        import base64, re as _re
        try:
            m = _re.search(r'rel="apple-touch-icon"\s+href="data:image/png;base64,([A-Za-z0-9+/=]+)"', ui_file.read_text())
            return base64.b64decode(m.group(1)) if m else None
        except Exception:
            return None
    # "every" is the live rebuild interval, re-derived from each rebuild's own cost so a bigger
    # rig automatically polls itself less rather than starving the lights — see STATE_CACHE_DUTY.
    _state_cache = {"t": 0.0, "body": None, "every": STATE_CACHE_S}
    _diag_cache = {"t": 0.0, "body": None}
    # Two tiers, and both matter. The delta tier matches the sampler's own 1Hz cadence, so a
    # client polling faster than that literally cannot obtain new data — it just re-serves
    # bytes. The full-history tier is slower still, because that response is the only
    # expensive one. Between them, no client (including a `while true; do curl; done`) can
    # make /metrics cost what /diag was once measured costing: polling it every 0.3-0.5s drove
    # audio_skew from ~1s to 99s in two minutes.
    # "key" is (since, events_only) — see the /metrics handler for why the request shape has to
    # be part of the cache identity, not just the timestamp.
    _metrics_cache = {"t": 0.0, "body": None, "key": None}
    _metrics_full_cache = {"t": 0.0, "body": None, "key": None}

    class Handler(BaseHTTPRequestHandler):
        # Bound every blocking socket op (header readline + body rfile.read). Originally written
        # for a single-threaded server, where a /deploy POST cut off mid-upload (Mac walks off the
        # wifi/bridge while the body streams) left rfile.read() blocking forever on a
        # Content-Length that never arrives — the process stayed alive and LISTENing but never
        # accepted ANOTHER connection (every other client, iPad polling included, frozen out too),
        # and procd wouldn't restart it since it hadn't crashed (see the party_machine skill's
        # "Interrupted Deploy → Server Hang" section — this was that bug's root cause). The server
        # is threaded now (see ThreadingHTTPServerImpl below), so a hung request only ties up its
        # own thread's connection, not every client — but the timeout stays as defense-in-depth
        # against a request that's merely slow, not fully dead, and it bounds how long a stuck
        # thread lingers either way. 30s is far more than any legit request needs (a ~170KB deploy
        # over wifi is well under 1s); on timeout the read raises socket.timeout, the handler
        # unwinds, and the connection closes.
        timeout = 30

        def handle_one_request(self):
            # A timed-out / dropped connection raises socket.timeout (or a reset)
            # out of the base reader. Swallow it quietly so it doesn't spew a
            # traceback per drop; just mark the connection done and move on.
            try:
                super().handle_one_request()
            except socket.timeout:
                self.close_connection = True

        def do_GET(self):
            _PACE["http_reqs"] += 1   # counted, not recorded — /state alone is ~30Hz
            if self.path == "/":
                self._file(ui_file, "text/html")
            elif self.path.split("?")[0] in ("/favicon.ico", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"):
                # Safari asks the host for these by name and ignores icons inlined in the page. Without
                # them that name showed whatever the router's own site had given Safari for that name.
                body = _page_icon_png()
                if body is None:
                    self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", len(body))
                    self.send_header("Cache-Control", "max-age=86400")
                    self.end_headers()
                    self.wfile.write(body)
            elif self.path == "/devices":
                # `new`: heard by Find lights and not on the map yet.
                # `net` is which wifi the light is reachable over ('local' = the rig's own AP,
                # 'bridged' = the network the router joined as a client). The Devices panel shows
                # it instead of an IP address — an SSID is something the operator recognises, a
                # 10.x/192.168.x is not. Prefixes are loaded once for the whole response.
                _bp = _bridge_prefixes()
                _new = set(engine._remap_new_ips())
                self._json({ip: {"sku": sku, "net": _device_net(ip, _bp), "new": ip in _new}
                            for ip, sku in _last_scan_devices.items()})
            elif self.path == "/audio_map":
                # The shared audio map (parts/21c_audio_map.py): what both apps read, and why it is not in use if it is not.
                self._json(audio_map_get())
            elif self.path == "/audio_devices":
                # The sound cards plugged in now, which is picked and which in use (parts/21d_sound_cards.py).
                self._json(audio_devices_get())
            elif self.path == "/settings":
                s = load_settings()
                self._json({"sku_whitelist": s.get("sku_whitelist", []),
                            "sku_names": s.get("sku_names", {}),
                            "bridge_prefixes": s.get("bridge_prefixes", []),
                            # Plug-and-play segment discovery: the learned per-SKU counts (so the
                            # Devices menu can show + edit them). Unknown models get a built-in guess.
                            "sku_segments": s.get("sku_segments", {}),
                            "seed_segments": SKU_SEGMENTS,
                            "sku_dim_off": s.get("sku_dim_off") or [],
                            "sku_partial": [k for k in (s.get("sku_partial") or []) if k in engine.PARTIAL_PIECES],
                            "partial_skus": sorted(engine.PARTIAL_PIECES),
                            # The clamp the Devices panel's segment box must honour. Published
                            # rather than hardcoded in the UI so the two can't drift: a box that
                            # let you type 200 while the server quietly saved 120 would look
                            # exactly like the bug this box exists to fix.
                            "seg_max": SEG_MAX,
                            # Real SSIDs for the two networks a light can be on, so the Devices
                            # panel can label a light with the wifi the operator knows it by
                            # rather than Local/Bridged. Either may be None — see _wifi_names.
                            "wifi_names": _wifi_names(),
                            # Physical rows (front/back/audience, per _rows()) flagged to stop
                            # receiving runtime updates — frozen at their last color, not remapped.
                            "disabled_rows": sorted(engine._disabled_rows),
                            "row_count": len(engine._rows()),
                            # Wired DMX fixtures Map adds to its line (DmxOutput).
                            "dmx_count": dmx_output().count,
                            "dmx_heads": len(dmx_output().rgb_head_starts),
                            "dmx_head_addresses": DmxOutput(dict(
                                s.get("dmx") or {}, heads=dict(
                                    (s.get("dmx") or {}).get("heads") or {},
                                    count=DmxOutput.HEAD_MAX))
                            ).rgb_head_starts,
                            "dmx_enabled": dmx_output().enabled,
                            "dmx_head_max": DmxOutput.HEAD_MAX,
                            "dmx_pars_on": dmx_output().pars_on,
                            "dmx_heads_on": dmx_output().heads_on,
                            "dmx_lasers_on": dmx_output().lasers_on,
                            "dmx_amki_on": dmx_output().amki_start is not None,
                            "dmx_amki_count": dmx_output().amki_count,
                            "dmx_amki_max": DmxOutput.AMKI_MAX,
                            "dmx_amki_lasers": dmx_output().amki_lasers_on,
                            "dmx_amki_leds": dmx_output().amki_leds_on,
                            "dmx_amki_uv": dmx_output().amki_uv_on,
                            "dmx_amki_start": DmxOutput(dict(
                                s.get("dmx") or {}, amki=dict(
                                    (s.get("dmx") or {}).get("amki") or {}, on=True))
                            ).amki_start,
                            "dmx_wheel_on": dmx_output().wheel_on,
                            "dmx_wheel_count": len(dmx_output().wheel_starts),
                            "dmx_wheel_max": DmxOutput.WHEEL_MAX,
                            "dmx_wheel_fine": dmx_output().wheel_fine,
                            "dmx_wheel_addresses": DmxOutput(dict(
                                s.get("dmx") or {}, wheel=dict(
                                    (s.get("dmx") or {}).get("wheel") or {}, on=True,
                                    count=DmxOutput.WHEEL_MAX))
                            ).wheel_starts,
                            "dmx_hex_on": dmx_output().hex_on,
                            "dmx_hex_count": dmx_output().hex_count,
                            "dmx_hex_max": DmxOutput.HEX_MAX,
                            "dmx_hex_uv": dmx_output().hex_uv_on,
                            "dmx_hex_addresses": DmxOutput(dict(
                                s.get("dmx") or {}, hex=dict(
                                    (s.get("dmx") or {}).get("hex") or {}, on=True,
                                    count=DmxOutput.HEX_MAX))
                            ).hex_starts,
                            # wired addresses placed on Map, so a Devices hint can say which
                            # still need placing
                            "dmx_on_map": [dmx_start(a) for a in engine.light_map
                                           if isinstance(a, str) and is_dmx(a)],
                            "dmx_fog_on": dmx_output().fog_start is not None,
                            "dmx_fog_leds": dmx_output().fog_leds_on,
                            # set up once, even if switched off now: Devices keeps its row
                            "dmx_fog_known": bool((s.get("dmx") or {}).get("fog")),
                            "dmx_fog_start": int(((s.get("dmx") or {}).get("fog") or {}).get(
                                "start", DmxOutput.FOG_DEFAULTS["start"])),
                            "dmx_scorp_on": dmx_output().scorp_on,
                            "dmx_scorp_count": dmx_output().scorp_count,
                            "dmx_scorp_max": DmxOutput.SCORP_MAX,
                            "dmx_scorp_lasers": dmx_output().scorp_lasers_on,
                            "dmx_scorp_glide": dmx_output().scorp_glide_on,
                            "dmx_scorp_linear": dmx_output().scorp_linear_on,
                            "dmx_scorp_addresses": DmxOutput(dict(
                                s.get("dmx") or {}, scorp=dict(
                                    (s.get("dmx") or {}).get("scorp") or {}, on=True,
                                    count=DmxOutput.SCORP_MAX))
                            ).scorp_starts,
                            "strip_auto_rearm": engine.strip_auto_rearm,
                            "dmx_max": dmx_output().max_count(),
                            # So the panel can say what to set each fixture's address to.
                            "dmx_addresses": [dmx_start(a) for a in DmxOutput(
                                dict(s.get("dmx") or {}, count=DmxOutput.PAR_MAX, enabled=True, pars_on=True)).addresses()]})
            elif self.path == "/discover":
                # Diagnostic ONLY: report what's on the LAN. Never rebuilds the
                # live driver and never pushes a color — doing so used to flash
                # every responder bright white and could grab non-mapped/house
                # bulbs. Devices' Find lights (find_lights) is the only path that
                # is allowed to change engine.real.
                ips = discover_govee(timeout=3.0)
                if ips:
                    print(f"Discovered Govee bulbs: {ips}")
                self._json({"discovered": ips, "connected": bool(ips),
                            "lan_off": govee_lan_off(ips)})
            elif self.path.startswith("/diag"):
                # Leaks ARP/lease tables and the full forensic log — never called by the iPad
                # UI (dev/debug tool only), so gating it can't brick a live show.
                if not _check_deploy_auth(self):
                    self.send_response(401); self.end_headers(); return
                if "threads=1" in self.path:
                    # Who is actually burning this process's CPU, and which bucket (if any)
                    # counts them — the direct measurement behind cpu_unattributed. Costs one
                    # `win` second sleep on this request's own thread; the server is threaded,
                    # so nothing else waits on it.
                    try:
                        _win = float(_qs_one(self.path, "win") or 3.0)
                    except ValueError:
                        _win = 3.0
                    self._json(_thread_census(
                        max(0.5, min(30.0, _win)),
                        # Workers off -> the flush loop is this process's own CPU. Read from
                        # the bus the same way _strip_worker_metrics gates on it.
                        include_flush=(engine._strip_bus is None)))
                elif "stack=1" in self.path:
                    # The scene loop's time pie chart, sampled rather than counted. Two reads
                    # differenced scope it to a window; it never self-resets.
                    #
                    # Asking for it STARTS it. This endpoint is auth-gated and dev-only, and the
                    # alternative is editing the router's init.d command line — i.e. a config
                    # change to the boot path of a live show, left behind for someone to find
                    # later — to run a diagnostic that should outlive nothing. The sampler is
                    # one 50Hz thread; stopping it is a restart, which a deploy does anyway.
                    if "stack=off" not in self.path:
                        _stack_sampler_start()
                    if "reset=1" in self.path:
                        # Scope a measurement to one window without differencing two reads.
                        with _STACK_LOCK:
                            _STACK_SAMPLES.clear()
                    try:
                        _top = int(_qs_one(self.path, "top") or 30)
                    except ValueError:
                        _top = 30
                    self._json({"on": _STACK_SAMPLER_ON, "hz": _STACK_SAMPLE_HZ,
                                "phase": dict(_PHASE),
                                "stack": _stack_sample_report(
                                    max(1, min(500, _top)), _qs_one(self.path, "root"))})
                elif "net=1" in self.path:
                    # Router ground truth: who's really on the AP (leases/ARP/assoclist).
                    self._json(_net_snapshot())
                elif "file=1" in self.path:
                    # Raw durable log — pull the whole forensic file over HTTP (no SSH).
                    try:
                        txt = DIAG_LOG.read_text(errors="replace")[-400000:]
                    except OSError:
                        txt = "(no diagnostics log yet)\n"
                    body = txt.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", len(body))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    _now_d = time.monotonic()
                    if (_diag_cache["body"] is not None
                            and _now_d - _diag_cache["t"] < DIAG_CACHE_S):
                        self._json_bytes(_diag_cache["body"])
                        return
                    n_match = re.search(r"[?&]n=(\d+)", self.path)
                    n = min(int(n_match.group(1)), len(_DIAG_RING)) if n_match else DIAG_DEFAULT_ENTRIES
                    now = time.time()
                    with _DIAG_LOCK:
                        ring_slice = list(_DIAG_RING)[-n:]
                        entries = [{"ago": round(now - e["ts"], 1), "kind": e["kind"],
                                    "text": e["text"]} for e in reversed(ring_slice)]
                    events = [e for e in entries
                              if e["kind"] in ("DROP", "RECOVER", "APLOG",
                                               "AUDIO-LOCK", "AUDIO-DROP", "AUDIO-ERR",
                                               "AUDIO-WARMUP", "AUDIO-GONE", "AUDIO-SOURCE")]
                    body = json.dumps({"now": now, "sample_s": DIAG_SAMPLE_S,
                                "light_map": engine.light_map,
                                "events": events, "entries": entries}).encode()
                    _diag_cache["t"] = _now_d
                    _diag_cache["body"] = body
                    self._json_bytes(body)
            elif self.path.startswith("/metrics"):
                # Read-only session telemetry for the UI's Health panel. UNAUTHENTICATED, and
                # deliberately so: the UI carries no token (that's why it never calls /diag),
                # and every NUMBER here is already published by unauthenticated /state — load,
                # memory, audio backlog/shed/skew, stalls, last_exit. Event text is scene and
                # route names, not network topology. /diag stays gated because it sits beside
                # /deploy and can dump the raw log and ARP/lease tables; this can't do either.
                # The `health` block names light NUMBERS and carries only each problem light's
                # last address octet — see SceneEngine.health_summary.
                _qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if _qs.get("past", ["0"])[0] == "1":
                    # Earlier power-ons, read once when the panel opens (see _history_past).
                    self._json({"sessions": _history_past()})
                    return
                try:
                    _since = int(_qs.get("since", ["0"])[0])
                except ValueError:
                    _since = 0
                _events_only = _qs.get("events", ["0"])[0] == "1"
                _full = (_since <= 0) and not _events_only
                _cache = _metrics_full_cache if _full else _metrics_cache
                _ttl = METRICS_FULL_CACHE_S if _full else METRICS_CACHE_S
                _now_m = time.monotonic()
                # Keyed on WHAT WAS ASKED as well as when. Keying on time alone served an
                # events-only body (which carries no `next` cursor) to a ?since= request made
                # inside the same 1s window — reproduced 2026-09-10, two differently-shaped
                # requests a moment apart came back byte-identical, and the HIL harness died on
                # the missing cursor. Distinct `since` values are distinct responses too, so
                # they belong in the key for the same reason.
                _key = (_since, _events_only)
                if (_cache["body"] is not None and _cache.get("key") == _key
                        and _now_m - _cache["t"] < _ttl):
                    self._json_bytes(_cache["body"])
                    return
                try:
                    body = json.dumps(_metrics_payload(_since, _events_only, engine)).encode()
                except Exception as e:
                    body = json.dumps({"error": repr(e)}).encode()
                _cache["t"] = _now_m
                _cache["key"] = _key
                _cache["body"] = body
                self._json_bytes(body)
            elif self.path == "/follow/instruments":
                self._json(follow_instruments(engine.heads.follow))
            elif self.path == "/follow/cal":
                self._json(follow_cal_of(engine).status())
            elif self.path.startswith("/follow/cal/photo.jpg"):
                _jpg = follow_cal_of(engine).photo
                if not _jpg:
                    self.send_response(404); self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", len(_jpg))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(_jpg)
            elif self.path == "/follow":
                # Follow spot: which swivel follows whom, the saved curves' angles, live positions.
                self._json(engine.heads.follow.state())
            elif self.path == "/favorites":     # the Scenes window's presets
                self._json(engine.presets_state())
            elif self.path == "/dash_addr":
                # Where another device can open this dashboard (None = hide the Admin QR).
                self._json({"url": _dash_address(self.server.server_address[1])})
            elif self.path == "/state":
                _now_c = time.monotonic()
                if (_state_cache["body"] is not None
                        and _now_c - _state_cache["t"] < _state_cache["every"]):
                    self._json_bytes(_state_cache["body"])
                    return
                # Rebuild cost, measured only on a genuine cache MISS — inside the early
                # return above it would record 0 and tell us nothing.
                _t_build = time.monotonic()
                _c_build = _thread_cpu_s()
                sc = engine.staged_color
                _mic_armed, _mic_lit = engine.mic_state()
                _seg_cells = engine._segment_occupied_cells()
                _seg_lights = engine._segment_lights_state()
                # Hoisted out of the json.dumps() call it used to sit inside, purely so the two
                # halves can be timed apart. They have completely different fixes: gathering is
                # engine work (make the passes cheaper), encoding is the serializer (make the
                # payload smaller). On a Mac sim the whole rebuild is 0.2ms and dumps() is HALF
                # of it, which is why this split had to be measured on the router rather than
                # assumed — and note sys.float_repr_style is 'legacy' there, so every float in
                # this document encodes to 17 digits. See [[router-python-legacy-float-repr]].
                _state_doc = {
                    "scene": engine.current,
                    # Monotonic, incremented once per real scene switch (see _start()) —
                    # synchronously true the instant a switch becomes real, well before the new
                    # scene's render thread paints anything. Lets the client tell "this poll is
                    # for a switch I already know about or a newer one" from "this poll started
                    # before my last tap and is stale" WITHOUT guessing at a wall-clock window
                    # (see the /scene handler's own comment for the bug this replaced).
                    "scene_gen": engine._gen,
                    "bpm": round(tap.bpm, 1),
                    "tempo_source": engine.tempo_source,
                    "audio_lock": engine.audio_tempo.locked,
                    "audio_confidence": round(engine.audio_tempo.confidence, 3),
                    "audio_no_signal": engine.audio_tempo.no_signal,
                    "audio_audible": engine.audio_tempo.audible,
                    # Seconds since the gate last saw anything — the number Auto Dim thresholds
                    # (AUDIO_DIM_QUIET_S/_SOUND_S). Published so a dim that fires too eagerly or
                    # too late can be diagnosed from rig_watch rather than by guessing which of
                    # the three silence clocks was responsible.
                    "audio_silent_for": round(engine.audio_tempo.silent_for, 2),
                    "audio_level": round(engine.audio_tempo.level, 4),
                    # Raw peak / current effective silence gate, same int16-peak units as
                    # AUDIO_SOUND_FLOOR — lets the level/gate debug readout show real numbers
                    # instead of the normalized 0-1 audio_level above.
                    "audio_level_raw": round(getattr(engine.audio_tempo, "level_raw", 0.0)),
                    "audio_gate": round(getattr(engine.audio_tempo, "gate", AUDIO_SOUND_FLOOR)),
                    # What the operator SET, as against audio_gate which is what the running
                    # loop last used. They are the same number now that the relative half is
                    # gone, and publishing both is what would make it obvious if they ever
                    # stopped being -- the slider is drawn from this one.
                    "audio_sound_floor": round(getattr(engine.audio_tempo, "sound_floor",
                                                       AUDIO_SOUND_FLOOR)),
                    # Per-channel raw peaks (same units) for the kick/snare level meter — lets the
                    # operator see at a glance whether either dongle is getting input at all.
                    "audio_kick_level_raw": round(getattr(engine.audio_tempo, "kick_level_raw", 0.0)),
                    "audio_snare_level_raw": round(getattr(engine.audio_tempo, "snare_level_raw", 0.0)),
                    "audio_kick_env": round(getattr(engine.audio_tempo, "kick_env", 0.0)),
                    "audio_snare_onset_env": round(getattr(engine.audio_tempo, "snare_onset_env", 0.0)),
                    # True while a manual Pulse/Off pick is still holding off Auto Dim's own
                    # undim (see AUTO_MANUAL_PARK_HOLD_S / request_scene's _manual_park_at stamp).
                    "auto_dim_manual_hold": (time.time() - engine._manual_park_at) < AUTO_MANUAL_PARK_HOLD_S,
                    "audio_skew": round(getattr(engine.audio_tempo, "clock_skew", 0.0), 3),
                    "audio_skew_lo": round(getattr(engine.audio_tempo, "clock_skew_lo", 0.0), 3),
                    "audio_backlog_s": round(getattr(engine.audio_tempo, "backlog_s", 0.0), 3),
                    "audio_shed_s": round(getattr(engine.audio_tempo, "shed_s", 0.0), 2),
                    # Warm-up episode tracking (see _capture_loop) — was reconstructed by
                    # hand from external polling scripts all night on 2026-08-24; now permanent.
                    "audio_warmup_active": bool(getattr(engine.audio_tempo, "warmup_active", False)),
                    "audio_last_warmup_s": round(getattr(engine.audio_tempo, "last_warmup_s", 0.0), 1),
                    "audio_shed_rate_sps": round(getattr(engine.audio_tempo, "shed_rate_sps", 0.0), 3),
                    "audio_warmup_flaps": getattr(engine.audio_tempo, "warmup_flaps", 0),
                    "audio_capture_busy_pct": round(getattr(engine.audio_tempo, "_capture_busy_s", 0.0), 0),
                    "audio_snare_merge_calls": getattr(engine.audio_tempo, "_snare_merge_calls", 0),
                    "audio_snare_merge_hits": getattr(engine.audio_tempo, "_snare_merge_hits", 0),
                    # 1-minute load average (POSIX, ~4 real cores on the router — see
                    # router-is-4-core-multiprocessing-plan) for the CPU diagnostic gauge.
                    "cpu_load1": round(os.getloadavg()[0], 2),
                    # OOM-pressure and process-count visibility over HTTP — see _mem_available_kb/
                    # _stage_lighting_process_count. Added specifically because SSH stops answering
                    # under exactly the load conditions these are meant to diagnose.
                    "mem_available_kb": _mem_available_kb(),
                    "stage_lighting_process_count": engine._cached_proc_count,
                    # Counted separately: a strip worker's cmdline is strip_worker.py, so it is
                    # invisible to the count above (which read a flat 2 with a healthy worker).
                    "strip_worker_process_count": engine._cached_worker_count,
                    "zombie_process_count": engine._cached_zombie_count,
                    "pulse_off_ms": round(getattr(engine, "_pulse_fire_off", 0.0) * 1000, 1),
                    # How late the SCENE found the same beat grid, so the two can be compared in
                    # one sample. None (not 0, and not the last value) once no beat-locked scene
                    # has reported for 3s: a health field that keeps publishing a stale verdict
                    # forever is the latched-telemetry bug this codebase has already shipped
                    # three times -- _refresh_last_exit's "restarts 214", the strip re-arm
                    # watchdog, and desc_veto reading '' on a scene that never asked.
                    "desc_restates": engine._desc_restates,
                    "scene_beat_off_ms": (
                        round(engine._scene_beat_off * 1000, 1)
                        if (engine._scene_beat_off_t
                            and time.monotonic() - engine._scene_beat_off_t < 3.0) else None),
                    "pulse_enabled": engine.pulse_enabled,
                    # Moving heads: the UI shows the laser button + Disco Ball only when > 0.
                    "heads": (len(dmx_output().head_starts)
                              if dmx_output().enabled and dmx_output().any_heads_on else 0),
                    "fog": engine.fog.state(),      # None = no fog machine
                    "laser_on": engine.heads.laser_on,
                    # The LASER button: hidden with no laser on the Map (2026-12-31), greyed when every kind there
                    # is switched off in Devices.
                    "laser_lights": len(_laser_lights(engine)),
                    "lasers_allowed": any(_laser_lights(engine)),
                    "head_point": dict(engine.heads.point_state(),
                                       spot_lights=engine.spot_light_state(),
                                       rooms=room_list()),
                    "disco_lights_n": len(engine.spot_lights.get("disco", ())),
                    "disco_configured": engine.disco_configured(),
                    # Map positions drawn as a shape other than a circle, by kind of light
                    # (2026-11-06): Background = pentagon, Scorpion = star, Hex Par = hexagon,
                    # Fixed par = rounded square; swivels and bulbs stay round. The UI keeps the
                    # outlines in LIGHT_SHAPES.
                    "light_shapes": _light_shapes(engine),
                    # Map positions of the heads lasering right now: the UI rings those dots green.
                    # (and the Scorpions while their laser is on)
                    "laser_dots": [engine.light_map.index("dmx:%d" % st)
                                   for st in sorted(engine.heads.laser_starts
                                                    | engine.heads.scorp_lit)
                                   if "dmx:%d" % st in engine.light_map],
                    # Where each placed head points, by map position: [pan, tilt] in degrees
                    # from home (tilt 0 = straight up). The map draws it as a little beam.
                    # Third: 0..1 how lit its beam is (Chase/Sparkle switch it on and off).
                    # Fourth/fifth: the beam's colour off the wire (black = off) and whether
                    # the "horse racing" ring is running (the map draws a spinning rainbow rim).
                    "head_pose": {str(engine.light_map.index("dmx:%d" % st)):
                                  [round(pt[0] - engine.heads.aim_of(st)), round(pt[1]),
                                   round(engine.heads.beam.get(st, 1.0), 2),
                                   *dmx_output().head_look(st)]
                                  for st, pt in list(engine.heads.pos.items())
                                  if "dmx:%d" % st in engine.light_map},
                    # The REQUESTED values, so the UI's button lights up the instant it is
                    # pressed even though the change itself waits for the flash to finish. The
                    # _active pair says what is actually driving the lights right now.
                    "pulse_style": engine._pulse_style_req or engine.pulse_style,
                    "pulse_rate": (engine._pulse_rate_req
                                   if engine._pulse_rate_req is not None else engine.pulse_rate),
                    "pulse_style_active": engine.pulse_style,
                    "pulse_rate_active": engine.pulse_rate,
                    "favorite_scenes": engine.all_favorites(),
                    # On but NOT flashing is a real, common state (no lock, nothing audible,
                    # confidence under AUDIO_CONF_FLASH_MIN, Auto Dim parked, scene is off/strobe)
                    # and it used to be indistinguishable in the UI from on-and-flashing. The
                    # counter ticks once per actual flash, so the toggle can blink in step with the
                    # lamps instead of with a guess at the grid.
                    "pulse_firing": engine._pulse_firing,
                    "pulse_fire_seq": engine._pulse_fire_seq,
                    "silence_fallback_enabled": engine.silence_fallback_enabled,
                    "silence_active": engine._pulse_fallback_active,
                    "snare_period": engine.audio_tempo.snare_period,
                    "snare_contrast": round(engine.audio_tempo.snare_contrast, 2),
                    # The slot is the half of the answer the period cannot give: "every 2 beats" is
                    # only right if it is also the RIGHT 2. Published so the rig harness can score
                    # which beat the pattern claims, and the anchor so a flash time can be checked
                    # against it without guessing at the grid.
                    "snare_slot": engine.audio_tempo.snare_slot,
                    "snare_anchor_t": engine.audio_tempo.snare_anchor_t,
                    # The real stage only. The air load test's fake strips are appended after the
                    # real devices (see air_test_start); the page sizes its stage map from this
                    # list's length, so publishing them would re-grid every square on the iPad
                    # for the length of a test. rig_map below still describes them.
                    "lights": engine.virtual.state()[:engine._n_geom()],
                    "staged_color": {"r": sc[0], "g": sc[1], "b": sc[2]},
                    "speeds": engine.scene_speeds,
                    "scene_drifts": engine.scene_drifts,
                    "bri_min_strip": engine.bri_min_strip_target,
                    "bri_max_strip": engine.bri_max_strip_target,
                    "bri_min_bulb": engine.bri_min_bulb_target,
                    "bri_max_bulb": engine.bri_max_bulb_target,
                    "bri_min_dmx": engine.bri_min_dmx_target,
                    "bri_max_dmx": engine.bri_max_dmx_target,
                    "bri_min_head": engine.bri_min_head_target,
                    "bri_max_head": engine.bri_max_head_target,
                    "bri_min_hex": engine.bri_min_hex_target,
                    "bri_max_hex": engine.bri_max_hex_target,
                    "bri_min_wheel": engine.bri_min_wheel_target,
                    "bri_max_wheel": engine.bri_max_wheel_target,
                    "wheel_n": (len(dmx_output().wheel_starts)
                                if dmx_output().enabled and dmx_output().wheel_on else 0),
                    # placed Govee lights by which brightness row drives them (Admin hides an empty row)
                    "strip_n": _wireless_counts(engine)[1],
                    "wireless_n": _wireless_counts(engine)[0],
                    "hex_count": (len(dmx_output().hex_starts) if dmx_output().enabled else 0),
                    # the UI hides the DMX rail at 0 (switched off in Devices reads as 0), and
                    # the heads' rail while `heads` is 0
                    "dmx_count": (dmx_output().count if dmx_output().enabled else 0),
                    "white_warmth": engine.white_warmth_target,
                    "front_white_on": engine.front_white_on,
                    # how many single lights it reaches (checks the Stage Front lookup)
                    "front_white_n": len(engine._front_white_targets()),
                    # the switch's colour: green while it is whitening a light, red while it is on
                    # but this scene (or this map) gives it nothing to do
                    "front_white_live": engine._front_white_live(),
                    "live_color_is_white": engine._live_color_is_white,
                    "row_layout": engine.row_layout,
                    "row_variant": engine.row_variant,
                    "grid_cols": engine.grid_cols,
                    "target_fps": round(engine.target_fps, 1),
                    # The WIRE rate for strips, which target_fps above does not control
                    # (see SceneEngine.STRIP_FLUSH_HZ_MIN). Published so "the strips look
                    # chunky" can be checked against the dial before anything is profiled.
                    "strip_flush_hz": round(engine.strip_flush_hz, 1),
                    # Live singer presence, 0..1 per configured vocal channel, and who they light.
                    # All zeros with no multichannel source attached.
                    "mic_env": [round(v, 3) for v in engine.audio_tempo.mic_env],
                    "mic_level_raw": [int(v) for v in engine.audio_tempo.mic_level_raw],
                    "mic_threshold": [int(v) for v in engine.audio_tempo.mic_threshold],
                    # 0.5 on Dim: the gate is opening at half of each mic_threshold, and the
                    # meters draw a second line there.
                    "mic_threshold_scale": engine.audio_tempo.mic_threshold_scale,
                    # Post-filter, short-held: what the threshold slider draws against. The
                    # unfiltered channel_levels below is still right for a channel with no slot.
                    "mic_live_raw": [int(v) for v in engine.audio_tempo.mic_live_raw],
                    "mic_filters_active": bool(engine.audio_tempo.mic_filters_active),
                    "mic_lights": {str(k): v for k, v in engine._mic_lights.items()},
                    "mic_lights_cfg": engine._mic_lights_cfg,
                    "mic_light_enabled": engine.mic_light_enabled,
                    # The browser needs the same default the server would apply, so a
                    # freshly touched channel shows the number it is actually going to get
                    # rather than a literal of its own that drifts the next time this moves.
                    "mic_default_threshold": ui24_audio.DEFAULT_MIC_THRESHOLD,
                    # What the Mic Light switch paints itself with. Both are decided server-side
                    # — see SceneEngine.mic_state — so the knob cannot drift from what the rig
                    # is actually doing.
                    "mic_armed": _mic_armed,
                    "mic_desk": engine.mic_desk(),
                    "mic_lit": _mic_lit,
                    # Which devices a live mic is holding RIGHT NOW. Published because the
                    # alternative way to answer "is the mic light actually working" is to look
                    # at the stage and guess, and a threshold that is 10 raw too high looks
                    # exactly like a broken feed from there.
                    "mic_held": sorted(engine._mic_held),
                    # Every input channel's live peak, assigned or not, so the config panels can
                    # show which one is actually carrying signal. Empty list with no mixer.
                    "channel_levels": [int(v) for v in engine.audio_tempo.channel_levels],
                    # Which input is live ("Mixer" / "Aux" / "none") and, for Aux, how many
                    # of its two sides are plugged in. The Audio page says where Kick and Snare
                    # are coming from when there is no mixer to meter.
                    "audio_source": engine.audio_tempo.source_name,
                    "audio_inputs": engine.audio_tempo.source_inputs,
                    # The input in use by its own name and width (2026-12-02): both apps' pages key off these.
                    "audio_card": engine.audio_tempo.card_name,
                    "audio_channels": engine.audio_tempo.card_channels,
                    "beat_channels": engine._beat_channels,
                    "motion_slew_s": round(engine.strip_motion_slew_s, 3),
                    # Lever B master switch — off by default. See SceneEngine.strip_recipes_enabled.
                    "strip_recipes": engine.strip_recipes_enabled,
                    # In the SAME sample as scene_beat_off_ms on purpose -- otherwise an A/B
                    # reading cannot say which leg it belongs to.
                    "beat_edge_snap": engine.beat_edge_snap,
                    # How many strip segments the WORKERS are currently drawing, and why not
                    # more — the headline number for Lever B. See _desc_active/_desc_veto.
                    "desc_segs": len(engine._desc_state),
                    "desc_veto": engine._desc_veto,
                    "beat_latency": engine.beat_latency,
                    "beat_sync": engine.beat_sync,
                    "auto": engine.auto_on,
                    "auto_length": engine.auto_length,
                    "mood_hears": engine.mood_hears,
                    **engine._auto_state_readout(),
                    "drift": engine.drift_amount,
                    "phase_origin": engine.phase_origin,
                    "live_color": {"r": engine.live_color[0], "g": engine.live_color[1], "b": engine.live_color[2]},
                    # Real lights only: the air load test's fakes are in bulb_ips too (they are
                    # driven like real strips) but are not lights anyone can find.
                    "bulb_count": len([ip for ip in engine.real.bulb_ips
                                       if ip not in sw._AIR_IPS]) if engine.real else 0,
                    "offline": list(engine.offline_indices),
                    # faults is the whole picture, one entry per confirmed fault with the
                    # state we can defend and how long it has lasted. lan_off/dropped are
                    # DERIVED slices of it (see start_health_monitor), kept so existing readers
                    # keep working; 'not_replying' appears only in faults, which is what stops a
                    # young fault raising a warning that names a cause.
                    "faults": engine.faults,
                    "lan_off": engine.lan_off,
                    "dropped": engine.dropped,
                    "signal": engine.signal_levels(),
                    # Names for the two networks a light can sit on, and the health of the
                    # uplink to the bridged one (the shared path every bridged light rides, and
                    # the only signal figure obtainable for them — see signal_levels).
                    "wifi_names": _wifi_names(),
                    "uplink": engine._cached_uplink,
                    "last_exit": _LAST_EXIT,
                    "last_frame_age": round(time.monotonic() - engine._last_frame_t, 1),
                    "stalls": engine._stall_count,
                    "last_stall": engine._last_stall,
                    # Cells occupied by a per-segment device's segments 2..N read as None in
                    # light_map (device space holds the device once, at segment 1) — but they're not
                    # empty: they're circles. Exclude them so the UI doesn't offer them as free.
                    "empty_positions": [i for i, ip in enumerate(engine.light_map)
                                        if ip is None and i not in _seg_cells],
                    # Real, mapped positions whose row (Rows panel) or device type (Devices
                    # panel) is toggled off — visually distinct from empty_positions:
                    # something IS there, it's just paused.
                    "disabled_row_positions": sorted(engine._disabled_row_indices
                                                      | engine._disabled_sku_indices),
                    # Mapped strips: each one's direction + segment count, so the UI draws a
                    # square + direction arrow for it (the user-facing grid never renumbers/grows).
                    # per_segment strips are drawn as N individual circles instead (see segment_lights).
                    "strips": {str(i): {"segments": engine._seg_counts.get(i, 1),
                                        # Which way it RUNS from its plug, flip included:
                                        # the arrow is the operator's check that it is right.
                                        "direction": engine._strip_run_dir(i),
                                        "vertical": False,
                                        "per_segment": engine.light_map[i] in engine._seg_placements
                                            and _last_scan_devices.get(engine.light_map[i], "")
                                                in engine._per_segment_skus}
                               for i in engine._strip_indices if i < engine._n_geom()},
                    # What the rig IS, as opposed to what it is currently doing: grid shape,
                    # every mapped device's kind/segments/position, and a --sim-syntax `spec`
                    # summarising the whole thing. Cached against the map generation, so this is
                    # free on every poll that isn't the first after a remap. See _rig_map().
                    "rig_map": engine._rig_map(),
                    # Per-segment device circles: cell -> its segment's live color (see above).
                    "segment_lights": _seg_lights,
                    # Grid-extension ("Strip" checked) devices: dev_idx -> every segment's live
                    # color, so the UI can paint the single square as a blur of N sub-squares.
                    "strip_colors": engine._strip_square_colors(),
                    # The air load test's fake strips, for the map's TEST STRIPS block: where
                    # they start in device space and each one's segment count. None when no test
                    # is running. Their colours are in strip_colors like any strip's.
                    "air_strips": engine._air_strips_state(),
                    # Seconds left on the generic scene-entry strip fade (_strip_entry_until /
                    # STRIP_ENTRY_FADE_S), 0.0 when it is not running. Published because
                    # strip_colors above is _strip_buf, i.e. what the scene WANTS -- the entry
                    # window lives downstream in _slew_toward, so nothing else in /state can
                    # distinguish "the scene painted a sharp edge" from "the flush loop spent
                    # two seconds easing it away". A wipe measured perfect in --sim while the
                    # real strips faded, for exactly that reason. Not used by the UI.
                    "strip_entry_s": max(0.0, engine._strip_entry_until - time.monotonic()),
                    "mapping": {
                        "active": engine._mapping_active,
                        "scanning": engine._mapping_scanning,
                        # "Don't use this light" devices are dropped from every scan-derived
                        # count below — the operator already decided not to use them, so they
                        # shouldn't count as "missing" or need explaining (see
                        # _mapping_excluded_disc / dont_use_current_light).
                        "found_count": engine._mapping_found_count - len(engine._mapping_excluded_disc),
                        "found_bridge": engine._mapping_found_bridge,
                        # Wired DMX fixtures from settings "dmx" count. A scan never finds them
                        # (they don't answer); Map adds them when the scan ends, so the scanning
                        # line shows them separately and the grid step's found_count includes them.
                        "found_dmx": len(dmx_output().addresses()),
                        # ...of which moving heads, so the readout can name them apart
                        "found_heads": (len(dmx_output().rgb_head_starts)
                                        if dmx_output().enabled else 0),
                        "found_wheel": (len(dmx_output().wheel_starts)
                                        if dmx_output().enabled and dmx_output().wheel_on else 0),
                        # ...and the DMX Background (the AMKI laser), listed on its own
                        "found_amki": (1 if dmx_output().enabled and dmx_output().amki_start
                                       else 0),
                        "found_hex": (len(dmx_output().hex_starts)
                                      if dmx_output().enabled else 0),
                        "found_fog": 1 if dmx_output().enabled and dmx_output().fog_start else 0,
                        "found_scorp": (len(dmx_output().scorp_starts)
                                        if dmx_output().enabled else 0),
                        # Cells the found devices need (per-segment strips count each segment).
                        # The grid panel's minimum/default/auto-disable math runs on THIS.
                        "cells_needed": engine._mapping_cells_needed(),
                        "lan_off": len([e for e in engine._mapping_lan_off_entries
                                        if e["ip"] not in engine._mapping_excluded_ips()]),
                        "error": engine._mapping_error,
                        "current": engine._mapping_current,
                        "total": len(engine._mapping_ips),
                        # Placement runs off a line of lights ("Later" sends one to the back), so
                        # progress is placed-so-far out of placed + still in the line.
                        "placed": len(engine._mapping_assignments),
                        "left": len(engine._mapping_queue),
                        "later_count": len({e[1] for e in engine._mapping_history if e[0] == "later"}
                                           & set(engine._mapping_queue[1:])),
                        "assigned_positions": list(engine._mapping_assigned_positions),
                        "requires_remap": engine.requires_remap,
                        "grid_configured": engine._mapping_grid_configured,
                        "grid_size": engine._mapping_grid_size,
                        "disabled_positions": list(engine._mapping_disabled_positions),
                        # "Don't use this light" was tapped for the current device — the assign
                        # grid should ask "which position should stay empty?" instead of assigning.
                        "awaiting_depopulate": engine._mapping_awaiting_depopulate,
                        "simulated": engine._simulated,
                        # The bulb currently being placed: is it a strip, and its live direction +
                        # segment count — so the mapping overlay shows Flip ⇄ and segment +/-.
                        "is_strip": engine._mapping_active and engine._mapping_seg > 1,
                        "direction": engine._mapping_dir,
                        "segments": engine._mapping_seg,
                        "sku": engine._mapping_current_sku(),
                        "is_dmx": bool(engine._mapping_active
                                       and engine._mapping_current < len(engine._mapping_ips)
                                       and is_dmx(engine._mapping_ips[engine._mapping_current])),
                        "bridged": bool(engine._mapping_active and engine._mapping_queue
                                        and _bridged_set([engine._mapping_ips[engine._mapping_current]])),
                        # Per-segment ("Strip" unchecked) placement: the operator maps each segment
                        # individually. The overlay shows "Segment k of N" instead of Flip/segment
                        # controls (which only apply to grid-extension strips).
                        "per_segment": engine._mapping_active and engine._mapping_seg > 1
                                       and engine._mapping_current_sku() in engine._per_segment_skus,
                        "seg_index": engine._mapping_current_seg,
                    },
                    # Remap. `phase` is "pick" while the show runs untouched and the operator is
                    # choosing which lights to pull; it is "place" once place_remap() has seeded a
                    # normal mapping session, and in that phase the UI shows the ORDINARY mapping
                    # overlay — everything it needs is already in the "mapping" block above.
                    "remap": {
                        "active": engine._remap_active,
                        "phase": engine._remap_phase,
                        "selected": sorted(engine._remap_selected),
                        # Devices the scan found that are not on the map. Auto-queued at Place.
                        "new_count": len(engine._remap_new_ips()) if engine._remap_active else 0,
                        "new": engine.map_new_lights() if engine._remap_active else [],
                        "picked": engine.map_picked(),
                        "moves": len(engine._remap_moves),
                        # The stage as it stands, for the pick grid: True where a light sits.
                        "map": [ip is not None for ip in engine.light_map],
                    },
                    # Devices > Find lights
                    "find": {"searching": engine._mapping_scanning, "count": len(engine._found_ips),
                             "bridge": _count_bridged(engine._found_ips),
                             "lan_off": len(engine._mapping_lan_off_entries)},
                }
                _c_encode = _thread_cpu_s()
                _state_body = json.dumps(_state_doc).encode()
                _state_cache["t"] = _now_c
                _state_cache["body"] = _state_body
                _build_s = time.monotonic() - _t_build
                # Self-tune the cache so /state can never eat more than 1/STATE_CACHE_DUTY of a
                # core, whatever the rig costs to describe. See STATE_CACHE_S.
                #
                # Deliberately still driven by WALL time, even though state_cpu_ms below proves
                # the CPU cost is a small fraction of it. The gap is this thread being descheduled
                # while the render loop holds the GIL, and backing /state off exactly when the box
                # is busiest is the behaviour we want: the lights outrank the iPad, which is a
                # reference display explicitly allowed to lag. Switching this to CPU time would
                # quadruple the rebuild rate precisely when there is least room for it.
                _state_cache["every"] = _state_cache_interval(_build_s)
                _PACE["state_build_ms"] = max(_PACE["state_build_ms"], _build_s * 1000.0)
                # ...and the same rebuild in CPU terms. Published because the wall number alone
                # cannot tell "this rebuild is expensive" from "this rebuild kept losing the GIL",
                # and those have opposite fixes: make it cheaper vs. take load off the process.
                if _c_build is not None:
                    _cpu_now = _thread_cpu_s()
                    if _cpu_now is not None:
                        _PACE["state_cpu_ms"] = max(_PACE["state_cpu_ms"],
                                                    (_cpu_now - _c_build) * 1000.0)
                        if _c_encode is not None:
                            _PACE["state_json_ms"] = max(_PACE["state_json_ms"],
                                                         (_cpu_now - _c_encode) * 1000.0)
                self._json_bytes(_state_body)
            else:
                self.send_response(404); self.end_headers()

        def do_POST(self):
            """Thin wrapper: time every user action and put it on the session timeline.

            One choke point rather than ~30 call sites, so it cannot drift out of sync as
            routes get added — and the concept already lived here alone (_USER_ACTIONS below).
            The `handled_ms` this yields for free is the number that says whether a lag is in
            the request or somewhere downstream of it.

            GETs are deliberately not recorded: /state alone is 30Hz and would bury everything."""
            _PACE["http_reqs"] += 1
            self._tm_payload = None
            _t0 = time.monotonic()
            try:
                return self._do_POST_inner()
            finally:
                try:
                    _route = self.path.split("?")[0]
                    if _route not in _TM_QUIET_ROUTES:
                        _ms = (time.monotonic() - _t0) * 1000.0
                        _extra = (" " + self._tm_payload) if self._tm_payload else ""
                        _tm_event("ACT", "%s%s [%s] %.0fms"
                                  % (_route, _extra, engine.current, _ms),
                                  sev=0, gap=0)
                except Exception:
                    pass

        def _do_POST_inner(self):
            # Any genuine user action resets the auto-cycler's idle countdown, so
            # auto won't change scene/color a moment after the user just did. (Auto
            # toggling, mapping, deploy and read-only paths are intentionally excluded.)
            _USER_ACTIONS = ("/scene/", "/tap", "/color", "/speed", "/tempo_source", "/pulse",
                             "/pulse_style", "/silence_fallback", "/favorites",
                             "/drift", "/brightness", "/warmth", "/front_white", "/highlight",
                             "/settings",
                             "/tapchase/")
            if any(self.path == p or self.path.startswith(p) for p in _USER_ACTIONS):
                engine.note_user_activity()
            if self.path.startswith("/scene/"):
                rest = self.path[len("/scene/"):]
                name, _, query = rest.partition("?")
                instant = "instant=1" in query   # hold/preview → snap, no roll-out, no beat-sync wait
                if "held=1" in query:            # a held scene button: heads lit at full
                    engine.heads.rollout(name.partition("?")[0])
                # Holding All = full brightness (2026-11-15); any other /scene request clears it.
                engine._all_full = bool("held=1" in query and name == "all")
                # Optional ?r=&g=&b=: stage this color as part of the SAME request that switches
                # the scene, instead of the client firing /color and /scene back to back. Added
                # 2026-09-07 for the hold-to-preview release path (hold Strobe, let go, land back
                # on the previous scene with the previous color), which is the one place that
                # always changes both at once. Two separate POSTs raced: nothing orders them, and
                # if /color landed AFTER /scene it set _color_dirty on the scene that had just
                # started — whose maintenance loop then washed the whole zone flat to the staged
                # color ("it comes back to a FULLY SOLID color everywhere"). If it landed after in
                # the other direction the scene simply opened on the held color instead of the
                # restored one. Doing it here is atomic under the engine's own _scene_lock —
                # _set_scene_locked clears _color_dirty itself, so there is no wash left pending —
                # and it saves a full network round-trip off the release, which is the rest of
                # what read as "the old scene doesn't come back smoothly".
                qs = urllib.parse.parse_qs(query)
                ride = None
                try:
                    cr, cg, cb = (int(qs[k][0]) for k in ("r", "g", "b"))
                except (KeyError, ValueError, IndexError):
                    pass
                else:
                    if all(0 <= v <= 255 for v in (cr, cg, cb)):
                        white = qs.get("is_white", ["0"])[0] == "1"
                        if instant:
                            engine._update_staged_color(cr, cg, cb, is_white=white)
                        else:
                            # A tap (2026-10-08): the iPad held a colour tap back and it now
                            # rides this scene. Staged inside the switch, once the old scene is
                            # reading its frozen colour (see _set_scene_locked), so the old scene
                            # never shows it; under beat_sync it waits for the deferred switch too.
                            ride = (cr, cg, cb, white)
                # Answer honestly instead of accepting it and doing nothing. The engine refuses an
                # unknown name too (see _set_scene_locked), but a 200 for a scene that will never
                # appear is how a stale client stays broken quietly.
                if name not in SceneEngine.SCENE_NAMES:
                    self.send_response(400); self.end_headers(); return
                if name == "discoball" and not engine.disco_configured():
                    # Answered like a normal tap but nothing switches; the page shows the message.
                    self._json({"scene": engine.current, "scene_gen": engine._gen,
                                "bpm": round(tap.bpm, 1), "drift": engine.drift_amount,
                                "scene_refused": "Configure the disco ball first: Admin > Pointing > Disco Ball."})
                    return
                # 2026-08-28: back to a direct, synchronous request_scene() call — the
                # request_scene_async/_switch_worker indirection this used to go through existed
                # ONLY to keep a switch's cost (~0.3-0.5s: thread joins, entry setup, first sends)
                # from blocking the single-threaded HTTP server's one shared handler. The server is
                # threaded now (see ThreadingHTTPServerImpl), so blocking THIS request's own thread
                # no longer holds up any other client — the original justification is gone. What
                # the indirection left behind instead was a NEW race, exposed once two /scene POSTs
                # could genuinely run concurrently: request_scene_async wrote into one shared
                # latest-wins slot (self._switch_req) with no lock ordering against the HTTP layer,
                # so two overlapping presses could have the OLDER one clobber the slot after the
                # newer one, and the async worker would silently apply the wrong scene while both
                # requests' HTTP responses had already told their own clients they'd won — this
                # read to the user as "the tap undoes itself" days after the original single-
                # threaded-server version of that same symptom (see the now-stale comment below's
                # history) had supposedly been fixed. Calling request_scene() directly serializes
                # concurrent presses through the engine's own self._scene_lock instead of an
                # unguarded dict write, so whichever one actually finishes last is what wins —
                # never a silently dropped request.
                engine.request_scene(name, instant=instant,
                                      reason="preview" if instant else "user",
                                      color=ride)
                self._json({
                    # Always the requested name, never engine.current: still true under beat_sync
                    # (request_scene defers to pending_scene + a Timer there, so engine.current
                    # isn't updated yet when this response is built), and harmless in the common
                    # non-beat_sync path above since request_scene already applied `name`
                    # synchronously by the time we get here — echoing it is simply correct either
                    # way, not a stale guess. Echoing engine.current here instead used to be wrong
                    # back when scene switches ran fully async off this response (see the removed
                    # request_scene_async) — that made setScene()'s own applyState() call "undo"
                    # the optimistic button press a moment before the next poll "redid" it.
                    "scene": name,
                    # NOT "lights" — root-caused 2026-08-28 as the actual cause of the "stage mock
                    # flashes back to the old scene" bug. request_scene() above returns as soon as
                    # the new scene's render thread is STARTED (_start(), stage_lighting.py ~10315),
                    # not once it's painted a frame — that thread is fire-and-forget. So
                    # engine.virtual.state() read here is still whatever the OUTGOING scene last
                    # painted. For a single isolated tap that's invisible (the stage mock was
                    # already showing that). After a rapid multi-tap (B, C, D within half a
                    # second), by the time this response for the winning tap comes back, that
                    # snapshot is genuinely stale (the very first scene, pre-tap) — and this
                    # response used to force it onto the stage mock directly via applyState(),
                    # with no staleness guard at all, reading as "it flashed back to the old
                    # scene" until the next poll() cycle quietly corrected it. There is no way to
                    # sample a correct "lights" value here — poll() is the only path that can ever
                    # be right (it runs continuously against a render loop that paints every
                    # ~25ms), so it's the only path that gets to touch lights at all now.
                    "scene_gen": engine._gen,
                    "bpm": round(tap.bpm, 1),
                    "drift": engine.drift_amount,
                })
            elif self.path == "/tap":
                old_beat_s = tap.beat_seconds
                tap.tap()
                # The auto-scene state machine's Tap Tempo Override fires once the operator
                # actually STOPS tapping, not on their first, roughest guess — see
                # note_tap_tempo_tap / note_tap_tempo_start.
                engine.note_tap_tempo_tap()
                # tap_bpm, not the value tap() returns: while Auto Tap is driving, .bpm IS the
                # audio override, so acting on it would hand the detector back its own estimate
                # and the tap would do nothing at all.
                tapped = tap.tap_bpm
                if tapped is not None:
                    with _TM_LOCK:
                        _TM_TAPS.append([round(_tm_rel(), 3), round(tapped, 1)])
                    # Hand the tap to the audio PLL as an authoritative setpoint — a tap is the
                    # operator overruling the kick detector, including deliberately halving or
                    # doubling the tempo (see _BeatPLL.seed_from_tap).
                    engine.audio_tempo.hint_from_tap(tapped, time.time())
                    if engine.tempo_source == "audio":
                        # The external override is what the rig actually reads, so the tap has to
                        # set it too or nothing changes until the PLL's next confirmed kick.
                        tap.set_external_bpm(round(tapped, 1))
                bpm = round(tap.bpm, 1)
                # Re-anchor the phase continuously onto the new tempo (see
                # _rephase_on_tempo_change) instead of snapping to a fixed reference —
                # keeps a running scene's swap cadence from freezing/resetting mid-tap.
                engine._rephase_on_tempo_change(old_beat_s, tap.beat_seconds)
                self._json({"bpm": bpm})
            elif self.path == "/tempo_source":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                mode = body.get("mode")
                if mode not in ("manual", "audio"):
                    self.send_response(400); self.end_headers(); return
                if mode != engine.tempo_source:
                    # The detector itself keeps listening either way (started once at boot) —
                    # this only switches whether it DRIVES the tempo, so flipping Auto Tap on
                    # adopts a lock it may have been holding for the whole song.
                    engine.tempo_source = mode
                    if mode == "audio":
                        engine.audio_tempo.adopt_now()
                    else:
                        tap.clear_external_bpm()
                    save_settings_keys(tempo_source=mode)
                self._json({"tempo_source": engine.tempo_source,
                            "audio_lock": engine.audio_tempo.locked})
            elif self.path == "/pulse":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                on = bool(body.get("on"))
                if on != engine.pulse_enabled:
                    if on:
                        engine.start_pulse()
                    else:
                        engine.stop_pulse()
                    save_settings_keys(pulse_enabled=on)
                self._json({"pulse_enabled": engine.pulse_enabled})
            elif self.path in ("/follow/calibrate", "/follow/calibrate/cancel", "/follow/calibrate/undo"):
                # Calibrate follow (Pointing page): {"head": start, "angle": id} starts a run; cancel stops it; undo puts the
                # line this swivel had before back.
                length = int(self.headers.get("Content-Length", 0))
                try:
                    body = json.loads(self.rfile.read(min(length, 4096))) if length else {}
                except (ValueError, UnicodeDecodeError):
                    body = {}
                body = body if isinstance(body, dict) else {}
                _cal = follow_cal_of(engine)
                if self.path.endswith("/cancel"):
                    _cal.cancel()
                    self._json({"ok": True})
                elif self.path.endswith("/undo"):
                    self._json({"ok": _cal.undo()})
                else:
                    try:
                        _ok, _msg = _cal.start(int(body.get("head")), body.get("angle"))
                    except (TypeError, ValueError):
                        _ok, _msg = False, "Pick a swivel first."
                    self._json({"ok": _ok, "message": _msg})
            elif self.path == "/api/follow/position":
                # Follow spot (2026-12-14): the video app on THIS Pi posts a tagged person's place several times a
                # second: {"instrument", "x" 0..1, "conf" 0..1, "t" epoch}. From the Pi itself it needs no token (one
                # engine, one DMX sender; nothing else to look up); any other source needs the normal token. A request
                # that came through a proxy (forwarded-for headers) is NOT local, whatever address it shows. An
                # instrument nobody follows, or a person with no tag, is ignored quietly: always 200.
                _ip = self.client_address[0] if self.client_address else ""
                _fwd = any(self.headers.get(h) for h in ("X-Forwarded-For", "X-Real-IP", "Forwarded"))
                _local = _ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1") and not _fwd
                if not (_local or _check_deploy_auth(self)):
                    self._json_code(401, {"error": "token needed"})
                    return
                length = int(self.headers.get("Content-Length", 0))
                try:
                    body = json.loads(self.rfile.read(min(length, 4096))) if length else {}
                except (ValueError, UnicodeDecodeError):
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                took = engine.heads.follow.post(body.get("instrument"), body.get("x"), body.get("conf", 1.0),
                                                body.get("t"))
                self._json({"ok": True, "followed": bool(took)})
            elif self.path == "/dmx_try":
                # Channel audition: {"set": {"441": 255}, "secs": 1}. Holds those absolute channels for
                # at most 3 s through the rig's own output, then zeroes them. From the Pi itself it needs no
                # token; anything else (or anything via a proxy) needs the normal one.
                _ip = self.client_address[0] if self.client_address else ""
                _fwd = any(self.headers.get(h) for h in ("X-Forwarded-For", "X-Real-IP", "Forwarded"))
                _local = _ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1") and not _fwd
                if not (_local or _check_deploy_auth(self)):
                    self._json_code(401, {"error": "token needed"})
                    return
                length = int(self.headers.get("Content-Length", 0))
                try:
                    body = json.loads(self.rfile.read(min(length, 4096))) if length else {}
                except (ValueError, UnicodeDecodeError):
                    body = {}
                try:
                    if isinstance((body or {}).get("heads"), dict):     # swivels in the show: {} lets go
                        self._json({"ok": True, **dmx_output().override_heads(body["heads"])})
                        return
                    out = dmx_output().try_channels(dict((body or {}).get("set") or {}),
                                                    (body or {}).get("secs", 1.0),
                                                    keep=bool((body or {}).get("keep")),
                                                    clear=bool((body or {}).get("clear")))
                    self._json({"ok": True, **out})
                except (ValueError, TypeError, AttributeError):
                    self._json_code(400, {"error": "bad request"})
            elif self.path == "/heads":
                # Moving heads: the green laser button (laser: held or not).
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                if "laser" in body:
                    engine.heads.laser_held = bool(body["laser"])
                for key in ("ring_try", "ring_speed_try"):     # ring audition; null clears
                    if key in body:
                        v = body[key]
                        setattr(engine.heads, key, None if v is None else max(0, min(255, int(v))))
                if "follow_set" in body:                        # Follow: {"head": start, "instrument": name|null}
                    v = body["follow_set"] or {}
                    if v.get("head") is not None:
                        engine.heads.follow.set_head(int(v["head"]), v.get("instrument"))
                if "follow_angle" in body:                      # the tracking angle the curves belong to
                    engine.heads.follow.set_angle(body["follow_angle"])
                if "follow_video_url" in body:                  # where the video app is (default http://127.0.0.1:9200)
                    engine.heads.follow.set_video_url(body["follow_video_url"])
                if "follow_speed" in body:                      # deg/s limit
                    engine.heads.follow.set_max_deg_s(float(body["follow_speed"]))
                if "follow_curve_clear" in body:                # {"head", "angle"}: forget a calibration
                    v = body["follow_curve_clear"] or {}
                    if v.get("head") is not None:
                        engine.heads.follow.set_curve(int(v["head"]), v.get("angle") or engine.heads.follow.angle, None)
                if "ring_cycle" in body:                        # ring cycle audition
                    v = body["ring_cycle"]
                    engine.heads.ring_cycle = [max(0, min(255, int(x))) for x in v] if v else None
                    engine.heads._cycle_t0 = None
                if "scorp_try" in body:                         # Scorpion audition; null clears
                    v = body["scorp_try"]

                    def _scorp_try_clean(d):
                        out = {k: max(0, min(255, int(x))) for k, x in d.items()
                               if k in DmxOutput.SCORP_CH and k != "mode" or k == "pattern"}
                        out.update({k: max(-100.0, min(100.0, float(x))) for k, x in d.items()
                                    if k in ("up", "side")})
                        if d.get("zoom_to") is not None:
                            out["zoom_to"] = max(0, min(127, int(d["zoom_to"])))
                        for wk in ("zoom_wave", "up_wave"):
                            if d.get(wk) is not None:
                                out[wk] = max(0.0, float(d[wk]))
                        return out
                    engine.heads.scorp_try = None if v is None else dict(
                        _scorp_try_clean(v),
                        **({"each": [_scorp_try_clean(e or {}) for e in v["each"]]}
                           if v.get("each") else {}))
                if "pose_try" in body:                          # pose audition; null clears
                    v = body["pose_try"]
                    engine.heads.pose_try = None if v is None else (float(v[0]), float(v[1]))
                hm = engine.heads
                if "point" in body:
                    # Pointing page: {"spot": s|null, "edit": start|null}; re-sent as its
                    # keepalive. A spot of null leaves (the heads glide back to the scene).
                    v = body["point"] or {}
                    sp = v.get("spot")
                    hm.point_preview = sp if sp in HeadMotion.SPOTS else None
                    ed = v.get("edit")
                    hm.point_edit = int(ed) if ed is not None and hm.point_preview else None
                    hm.point_seen_t = time.monotonic()
                    hm.point_stat = bool(v.get("stat")) and hm.point_preview is not None
                    _pk = hm.point_preview if hm.point_stat else None
                    if _pk != getattr(engine, "_pt_key", None):
                        engine._pt_key = _pk
                        engine.refresh_spot_lights()
                if "point_set" in body:
                    # {"spot", "head", "pan", "tilt"}: aim one head on one spot (saved ~1 s later)
                    v = body["point_set"]
                    if v.get("spot") in HeadMotion.SPOTS:
                        hm.set_spot(v["spot"], int(v["head"]), v["pan"], v["tilt"])
                        hm.point_seen_t = time.monotonic()
                if "point_clear" in body:
                    # {"spot", "head"}: forget that head's saved angle there (No limit, or Undo
                    # back to never set)
                    v = body["point_clear"] or {}
                    if v.get("spot") in HeadMotion.SPOTS and v.get("head") is not None:
                        hm.clear_spot(v["spot"], int(v["head"]))
                        hm.point_seen_t = time.monotonic()
                if body.get("room_undo"):             # Undo right after a Reset or a Load
                    room_undo(engine)
                    hm.point_seen_t = time.monotonic()
                _rooms_asked = any(k in body for k in ("room_save", "room_load", "room_delete",
                                                       "room_reset"))
                if _rooms_asked:
                    # Pointing > Rooms: {"room_save": {"name", "parts"}}, {"room_load": {...}},
                    # {"room_delete": {"name"}}, {"room_reset": {"parts"}}. parts is a list of
                    # "lights" / "lasers" / "audio".
                    for _k in ("room_save", "room_load", "room_delete", "room_reset"):
                        v = body.get(_k)
                        if v is None:
                            continue
                        v = v or {}
                        _parts = [p for p in (v.get("parts") or []) if p in ROOM_PARTS]
                        if _k == "room_save":
                            room_save(engine, v.get("name"), _parts)
                        elif _k == "room_load":
                            room_load(engine, room_name_ok(v.get("name")), _parts)
                        elif _k == "room_delete":
                            room_delete(room_name_ok(v.get("name")))
                        elif _parts:
                            room_reset(engine, _parts)
                    hm.point_seen_t = time.monotonic()
                if "scorp_point" in body:
                    # Pointing > Lasers: {"laser": start, "limit": "hi"|"lo"} | null, re-sent as
                    # its keepalive; that laser holds at the limit, the scene plays on
                    v = body["scorp_point"]
                    if v and v.get("limit") in ("hi", "lo", "straight") and v.get("laser") is not None:
                        hm.scorp_point = {"laser": int(v["laser"]), "limit": v["limit"]}
                        hm.scorp_point_t = time.monotonic()
                    else:
                        hm.scorp_point = None
                if "scorp_limit_set" in body:
                    # {"laser", "limit", "value" -100..100}: saved ~1 s later
                    v = body["scorp_limit_set"]
                    if v.get("limit") in ("hi", "lo", "straight"):
                        hm.set_scorp_limit(int(v["laser"]), v["limit"], float(v["value"]))
                        hm.scorp_point_t = time.monotonic()
                if "disco" in body:
                    # No disco ball set up: the switch cannot go on (2026-12-11).
                    hm.disco = bool(body["disco"]) and engine.disco_configured()
                    engine.refresh_spot_lights()
                if body.get("no_disco_ball"):
                    engine.no_disco_ball()
                if "spot_light" in body:
                    v = body["spot_light"] or {}
                    engine.set_spot_light(str(v["spot"]), str(v["addr"]), bool(v["on"]))
                if "upside_down" in body:
                    v = body["upside_down"] or {}
                    hm.set_upside_down(int(v["head"]), bool(v["on"]))
                if "disco_head" in body:
                    v = body["disco_head"] or {}
                    hm.set_disco_head(int(v["head"]), bool(v["on"]))
                self._json({"point": dict(hm.point_state(), spot_lights=engine.spot_light_state(),
                                          rooms=room_list()),
                            "laser_held": engine.heads.laser_held,
                            "pose_try": engine.heads.pose_try,
                            "scorp_try": engine.heads.scorp_try,
                            "ring_cycle": engine.heads.ring_cycle,
                            "ring_try": engine.heads.ring_try,
                            "ring_speed_try": engine.heads.ring_speed_try})
            elif self.path == "/pulse_style":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                style = body.get("style")
                if style not in ("soft", "medium", "hard", "reverse"):
                    self.send_response(400); self.end_headers(); return
                # Requested, not applied: _beat_pulse_loop commits it once the flash cycle in
                # flight reaches the trough (usually within a tick, since most of the time there
                # is no cycle open at all). Compared against the REQUESTED value so pressing the
                # same button twice is still a no-op.
                if style != (engine._pulse_style_req or engine.pulse_style):
                    engine._pulse_style_req = style
                    save_settings_keys(pulse_style=style)
                self._json({"pulse_style": engine._pulse_style_req or engine.pulse_style})
            elif self.path == "/pulse_rate":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                rate = body.get("rate")
                if rate not in (0.5, 1, 2, 4):
                    self.send_response(400); self.end_headers(); return
                # Requested, not applied — same deferral as /pulse_style above.
                cur_rate = (engine._pulse_rate_req if engine._pulse_rate_req is not None
                            else engine.pulse_rate)
                if rate != cur_rate:
                    engine._pulse_rate_req = rate
                    save_settings_keys(pulse_rate=rate)
                self._json({"pulse_rate": (engine._pulse_rate_req
                                           if engine._pulse_rate_req is not None
                                           else engine.pulse_rate)})
            elif self.path == "/favorites":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                if "scenes" in body:            # the whole choice at once: a preset, or Undo
                    names = body["scenes"]
                    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                        self.send_response(400); self.end_headers(); return
                    ok, err = engine.set_favorites(names)
                    self._json({"ok": ok, "error": err, "favorite_scenes": engine.all_favorites()})
                    return
                scene = body.get("scene")
                favorite = bool(body.get("favorite"))
                if scene not in SceneEngine.AUTO_SCENES and scene not in SceneEngine.HOLD_SCENES:
                    self.send_response(400); self.end_headers(); return
                ok, err = engine.set_favorite(scene, favorite)
                self._json({"ok": ok, "error": err,
                            "favorite_scenes": engine.all_favorites()})
            elif self.path == "/auto_length":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                if not engine.set_auto_length(body.get("value")):
                    self.send_response(400); self.end_headers(); return
                save_settings_keys(auto_length=engine.auto_length)
                self._json({"auto_length": engine.auto_length})
            elif self.path == "/silence_fallback":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                on = bool(body.get("on"))
                if on != engine.silence_fallback_enabled:
                    engine.silence_fallback_enabled = on
                    save_settings_keys(silence_fallback_enabled=on)
                    if not on:
                        engine._disarm_dim()   # the ring clears now; the stage stays put
                    if on:
                        # Explicitly turning Auto Dim ON is exactly as strong an override as
                        # picking Pulse/Off itself — it must not sit blocked behind a manual-
                        # pick grace window left over from whatever scene the operator was
                        # just on (see request_scene's broadened _manual_park_at stamping).
                        # Not scoped to current in (pulse, off): on ANY other scene, if the
                        # room is already quiet, this clears the only remaining obstruction so
                        # _beat_pulse_loop's ordinary quiet_since/AUDIO_DIM_ENTER_S entry check
                        # can fire on its very next pass instead of waiting out a stale hold.
                        engine._manual_park_at = 0.0
                        # ...but on Off/Dim/Pulse it must not WAKE the show off the music that is
                        # playing right now; it waits to hear a quiet spell first.
                        engine._dim_wait_quiet = engine.current in engine.WAKE_SCENES
                self._json({"silence_fallback_enabled": engine.silence_fallback_enabled})
            elif self.path == "/color":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine._update_staged_color(body["r"], body["g"], body["b"],
                                            is_white=bool(body.get("is_white")))
                engine._apply_drift_to_scene(from_color_change=True)
                # The wrapper can't read the body itself (this handler already consumed it),
                # so hand the summary back to it. Three such handoffs beats 30 call sites.
                self._tm_payload = "rgb(%s,%s,%s)" % (body["r"], body["g"], body["b"])
                sc = engine.staged_color
                self._json({"staged_color": {"r": sc[0], "g": sc[1], "b": sc[2]}})
            elif self.path == "/speed":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                sp = max(0, min(3, int(body["speed"])))
                if body.get("all"):
                    # Favorites' "all scenes speed" row (2026-10-18): every scene at once,
                    # saved once.
                    for name in SceneEngine.SCENE_NAMES:
                        engine.scene_speeds[name] = sp
                else:
                    engine.scene_speeds[body["scene"]] = sp
                save_presets(engine.scene_speeds, engine.scene_drifts)
                self._json({"speeds": engine.scene_speeds})
            elif self.path == "/settings":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                if "beat_sync" in body:
                    engine.beat_sync = bool(body["beat_sync"])
                if "strip_auto_rearm" in body:
                    engine.strip_auto_rearm = bool(body["strip_auto_rearm"])
                    on = engine.strip_auto_rearm
                    mutate_settings(lambda data: data.__setitem__("strip_auto_rearm", on))
                if "dmx_enabled" in body:
                    def _merge_dmx_on(data):
                        d = dict(data.get("dmx") or {})
                        d["enabled"] = bool(body["dmx_enabled"])
                        data["dmx"] = d
                    mutate_settings(_merge_dmx_on)
                    if not engine._sim_devices and "dmx_count" not in body:
                        dmx_configure(load_settings().get("dmx"))
                if ("dmx_pars_on" in body or "dmx_heads_on" in body or "dmx_lasers_on" in body
                        or "dmx_amki_on" in body or "dmx_fog_on" in body or "dmx_fog_leds" in body
                        or "dmx_amki_lasers" in body or "dmx_amki_leds" in body
                        or "dmx_amki_uv" in body or "dmx_amki_count" in body
                        or "dmx_hex_on" in body or "dmx_hex_count" in body
                        or "dmx_wheel_on" in body or "dmx_wheel_count" in body
                        or "dmx_hex_uv" in body
                        or "dmx_scorp_on" in body or "dmx_scorp_count" in body
                        or "dmx_scorp_lasers" in body or "dmx_scorp_glide" in body
                        or "dmx_scorp_linear" in body):
                    # Devices panel: the Pars / Moving heads rows' own tick boxes.
                    def _merge_dmx_types(data):
                        d = dict(data.get("dmx") or {})
                        if "dmx_pars_on" in body:
                            d["pars_on"] = bool(body["dmx_pars_on"])
                        if "dmx_heads_on" in body:
                            d["heads"] = dict(d.get("heads") or {}, on=bool(body["dmx_heads_on"]))
                        if "dmx_lasers_on" in body:
                            d["heads"] = dict(d.get("heads") or {},
                                              lasers_on=bool(body["dmx_lasers_on"]))
                        if "dmx_fog_on" in body:
                            d["fog"] = dict(d.get("fog") or {}, on=bool(body["dmx_fog_on"]))
                        if "dmx_fog_leds" in body:
                            d["fog"] = dict(d.get("fog") or {}, leds=bool(body["dmx_fog_leds"]))
                        if "dmx_amki_on" in body:
                            d["amki"] = dict(d.get("amki") or {}, on=bool(body["dmx_amki_on"]))
                        if "dmx_amki_count" in body:    # Devices' qty, all at one address; 0 = none
                            try:
                                n = max(0, min(DmxOutput.AMKI_MAX, int(body["dmx_amki_count"])))
                            except (TypeError, ValueError):
                                n = None
                            if n is not None:
                                d["amki"] = dict(d.get("amki") or {}, count=n)
                        for key in ("lasers", "leds", "uv"):
                            if "dmx_amki_" + key in body:
                                d["amki"] = dict(d.get("amki") or {},
                                                 **{key: bool(body["dmx_amki_" + key])})
                        # The Hex Pars' row (2026-11-02): on, qty, Blacklight
                        for key in ("on", "uv"):
                            if "dmx_hex_" + key in body:
                                d["hex"] = dict(d.get("hex") or {},
                                                **{key: bool(body["dmx_hex_" + key])})
                        if "dmx_hex_count" in body:
                            try:
                                n = max(0, min(DmxOutput.HEX_MAX, int(body["dmx_hex_count"])))
                            except (TypeError, ValueError):
                                n = None
                            if n is not None:
                                d["hex"] = dict(d.get("hex") or {}, count=n)
                        # The Scorpions' row (2026-11-02): on, qty, Lasers, Up/down glide
                        for key in ("on", "lasers", "glide", "linear"):
                            if "dmx_scorp_" + key in body:
                                d["scorp"] = dict(d.get("scorp") or {},
                                                  **{key: bool(body["dmx_scorp_" + key])})
                        # The Color-Wheel swivels' row (2026-11-28): on, qty
                        if "dmx_wheel_on" in body:
                            d["wheel"] = dict(d.get("wheel") or {}, on=bool(body["dmx_wheel_on"]))
                        if "dmx_wheel_count" in body:
                            try:
                                n = max(0, min(DmxOutput.WHEEL_MAX, int(body["dmx_wheel_count"])))
                            except (TypeError, ValueError):
                                n = None
                            if n is not None:
                                d["wheel"] = dict(d.get("wheel") or {}, count=n)
                        if "dmx_scorp_count" in body:
                            try:
                                n = max(0, min(DmxOutput.SCORP_MAX, int(body["dmx_scorp_count"])))
                            except (TypeError, ValueError):
                                n = None
                            if n is not None:
                                d["scorp"] = dict(d.get("scorp") or {}, count=n)
                        data["dmx"] = d
                    mutate_settings(_merge_dmx_types)
                    if not engine._sim_devices and "dmx_count" not in body:
                        dmx_configure(load_settings().get("dmx"))
                        if "dmx_fog_on" in body:            # its lights are a strip only while it is on
                            engine._resolve_seg_counts_live()
                if "dmx_wheel_fine" in body and not engine._sim_devices:
                    wheel_fine_switch(engine, bool(body["dmx_wheel_fine"]))
                if "dmx_heads" in body:
                    # How many moving heads (Devices panel); they sit at 10, 30, 50, 70
                    def _merge_heads(data):
                        d = dict(data.get("dmx") or {})
                        h = dict(d.get("heads") or {})
                        try:
                            h["count"] = max(0, min(DmxOutput.HEAD_MAX, int(body["dmx_heads"])))
                        except (TypeError, ValueError):
                            return
                        d["heads"] = h
                        # pars stop below the first head: trim them rather than leave a count
                        # that silently maps fewer lights than it says
                        d["count"] = min(int(d.get("count") or 0), DmxOutput(d).max_count())
                        data["dmx"] = d
                    mutate_settings(_merge_heads)
                    if not engine._sim_devices and "dmx_count" not in body:
                        dmx_configure(load_settings().get("dmx"))
                if "dmx_count" in body:
                    # How many wired DMX fixtures Map should offer (Devices panel). Addresses follow
                    # from the spacing: 10, 20, 30, ... Rebuilding the output keeps it in step.
                    def _merge_dmx(data):
                        d = dict(data.get("dmx") or {})
                        cap = DmxOutput(d).max_count()
                        try:
                            d["count"] = max(0, min(cap, int(body["dmx_count"])))
                        except (TypeError, ValueError):
                            return
                        data["dmx"] = d
                    mutate_settings(_merge_dmx)
                    if not engine._sim_devices:
                        dmx_configure(load_settings().get("dmx"))
                if "sku_segments" in body:
                    # Plug-and-play segment discovery: manual per-SKU count override (the offline
                    # path — read the count off the Govee app, type it once, learned for that SKU).
                    # An unknown SKU gets a built-in guess (GUESS_SEGMENTS); this is how it is corrected.
                    # sku_per_segment is deliberately NOT accepted here any more — per-segment
                    # placement is retired, see _per_segment_skus.
                    def _merge_skus(data):
                        if "sku_segments" in body and isinstance(body["sku_segments"], dict):
                            seg = dict(data.get("sku_segments", {}))
                            for k, v in body["sku_segments"].items():
                                try:
                                    seg[str(k)] = max(SEG_MIN, min(SEG_MAX, int(v)))
                                except (TypeError, ValueError):
                                    pass
                            data["sku_segments"] = seg
                    mutate_settings(_merge_skus)
                    # Re-resolve so a changed count takes effect on the live rig immediately.
                    engine._resolve_seg_counts_live()
                if "sku_dim" in body or "sku_partial" in body:
                    engine.set_strip_looks(body.get("sku_dim"), body.get("sku_partial"))
                if any(k in body for k in
                       ("sku_whitelist", "sku_names", "bridge_prefixes")):
                    def _merge_devices(data):
                        if "sku_whitelist" in body:
                            data['sku_whitelist'] = body['sku_whitelist']
                        if "sku_names" in body and isinstance(body['sku_names'], dict):
                            # Keep only non-empty trimmed names so cleared fields fall
                            # back to the built-in defaults rather than persisting "".
                            names = {str(k): str(v).strip()
                                     for k, v in body['sku_names'].items() if str(v).strip()}
                            data['sku_names'] = names
                        if "bridge_prefixes" in body and isinstance(body['bridge_prefixes'], list):
                            # Extra subnet prefixes reachable across a bridge. Normalize each to a
                            # trailing-dot prefix ("192.168.68" → "192.168.68.") so startswith() is
                            # an exact-octet match and can't leak (e.g. .68 matching .680/.6).
                            prefixes = []
                            for p in body['bridge_prefixes']:
                                p = str(p).strip()
                                if p and not p.endswith('.'):
                                    p += '.'
                                if p:
                                    prefixes.append(p)
                            data['bridge_prefixes'] = prefixes
                    mutate_settings(_merge_devices)
                    if "sku_whitelist" in body:
                        # Live-freeze already-mapped devices of a now-excluded SKU (see
                        # _resolve_disabled_skus), and drop any not-yet-assigned matching device
                        # from an in-progress mapping session instead of leaving it stale until
                        # the next full rescan (see _apply_sku_whitelist_to_mapping).
                        engine._resolve_disabled_skus()
                        engine._apply_sku_whitelist_to_mapping()
                if "disabled_rows" in body and isinstance(body["disabled_rows"], list):
                    # Live-apply, like sku_per_segment — sticks even if the mapping overlay is
                    # later cancelled, because it's a runtime freeze, not a remap.
                    def _merge_rows(data):
                        rows = []
                        for r in body["disabled_rows"]:
                            try:
                                rows.append(int(r))
                            except (TypeError, ValueError):
                                pass
                        data["disabled_rows"] = sorted(set(rows))
                    mutate_settings(_merge_rows)
                    engine._resolve_disabled_rows()
                self._json({"beat_sync": engine.beat_sync})
            elif self.path == "/drift":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                amount = float(body["amount"])
                if body.get("all"):
                    # Admin's "all scenes colour drift" knob (2026-12-06): every scene at once, like the
                    # speed row. The running scene follows too unless the page says its colour can't drift
                    # (a colour with noDrift holds still whatever the knob says).
                    amount = max(0.0, min(1.0, amount))
                    for name in set(SceneEngine.SCENE_NAMES) | {engine.current}:
                        engine.scene_drifts[name] = amount
                    if body.get("apply_current", True):
                        engine.set_drift(amount)
                elif body.get("scene") and body["scene"] != engine.current:
                    # Admin undo puts one scene's drift back (2026-12-06): that scene is not running,
                    # so only its saved value changes.
                    engine.scene_drifts[str(body["scene"])] = max(0.0, min(1.0, amount))
                else:
                    engine.scene_drifts[engine.current] = amount
                    engine.set_drift(amount)
                save_presets(engine.scene_speeds, engine.scene_drifts)
                self._json({"drift": engine.drift_amount})
            elif self.path == "/brightness":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                # Accept 0..1 floats or 0..100 ints; set_brightness clamps + enforces the gap.
                # kind picks which slider this call is for — split strip/bulb 2026-09 (was one
                # shared window); defaults to strip for any older client that omits it.
                bmin = float(body["min"]); bmax = float(body["max"])
                kind = (body.get("kind") if body.get("kind") in ("bulb", "dmx", "head", "hex", "wheel")
                        else "strip")
                if bmin > 1.0 or bmax > 1.0:
                    bmin /= 100.0; bmax /= 100.0
                engine.set_brightness(bmin, bmax, kind)
                save_brightness(engine.bri_min_strip_target, engine.bri_max_strip_target,
                                 engine.bri_min_bulb_target, engine.bri_max_bulb_target,
                                 engine.bri_min_dmx_target, engine.bri_max_dmx_target,
                                 engine.bri_min_head_target, engine.bri_max_head_target,
                                 engine.bri_min_hex_target, engine.bri_max_hex_target,
                                 engine.bri_min_wheel_target, engine.bri_max_wheel_target)
                self._json({"bri_min_strip": engine.bri_min_strip_target,
                            "bri_max_strip": engine.bri_max_strip_target,
                            "bri_min_bulb": engine.bri_min_bulb_target,
                            "bri_max_bulb": engine.bri_max_bulb_target,
                            "bri_min_dmx": engine.bri_min_dmx_target,
                            "bri_max_dmx": engine.bri_max_dmx_target,
                            "bri_min_head": engine.bri_min_head_target,
                            "bri_max_head": engine.bri_max_head_target,
                            "bri_min_hex": engine.bri_min_hex_target,
                            "bri_max_hex": engine.bri_max_hex_target,
                            "bri_min_wheel": engine.bri_min_wheel_target,
                            "bri_max_wheel": engine.bri_max_wheel_target})
            elif self.path == "/fog":
                # {"hold": id, "level": n}  one beat of a press (repeat every ~150 ms)
                # {"release": id}           finger up
                # {"skip_wait": true}       auto fog may fire at its next trigger, once
                # {"restart_wait": true}    auto fog waits its full time again, from now
                # {"set": {...}}            settings, saved
                length = int(self.headers.get("Content-Length", 0))
                try:
                    body = json.loads(self.rfile.read(min(length, 4096))) if length else {}
                    if "hold" in body:
                        out = engine.fog.hold(str(body["hold"])[:40], int(body.get("level", 0)))
                    elif "release" in body:
                        engine.fog.release(str(body["release"])[:40])
                        out = {"fog": False}
                    elif body.get("skip_wait"):
                        out = engine.fog.skip_wait()
                    elif body.get("restart_wait"):
                        out = engine.fog.restart_wait()
                    else:
                        out = engine.fog.set(body.get("set"))
                        save_settings_keys(fog=out)
                except (ValueError, TypeError, AttributeError, OverflowError):
                    self._json_code(400, {"error": "bad request"})
                    return
                self._json(out)
            elif self.path == "/front_white":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                if "on" in body:
                    engine.front_white_on = bool(body["on"])
                save_settings_keys(front_white_on=engine.front_white_on)
                self._json({"front_white_on": engine.front_white_on})
            elif self.path == "/warmth":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine.set_white_warmth(warmth_from_request(body["value"]))
                save_settings_keys(white_warmth=engine.white_warmth_target)
                self._json({"white_warmth": engine.white_warmth_target})
            elif self.path == "/rows":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                layout, variant, cols = apply_layout_from_body(engine, body, grid_size=engine._n())
                self._json({"row_layout": layout, "row_variant": variant, "grid_cols": cols})
            elif self.path == "/fps":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                fps, slew, recipes, snap, sflush = engine.set_speed_controls(
                    target_fps=body.get("target_fps"),
                    motion_slew_s=body.get("motion_slew_s"),
                    strip_recipes=body.get("strip_recipes"),
                    beat_edge_snap=body.get("beat_edge_snap"),
                    strip_flush_hz=body.get("strip_flush_hz"))
                save_settings_keys(target_fps=fps, motion_slew_s=slew,
                                   strip_recipes=recipes, beat_edge_snap=snap,
                                   strip_flush_hz=sflush)
                self._json({"target_fps": round(fps, 1),
                            "motion_slew_s": round(slew, 3),
                            "strip_recipes": recipes,
                            "beat_edge_snap": snap,
                            "strip_flush_hz": round(sflush, 1)})
            elif self.path == "/audio_map":
                # Save an edited audio map {"map", "rev"}: 409 if someone saved since that rev, 400 if it breaks a rule.
                length = int(self.headers.get("Content-Length", 0))
                try:
                    body = json.loads(self.rfile.read(length)) if length else {}
                except ValueError:
                    body = None
                _code, _out = audio_map_post(engine, body)
                self._json_code(_code, _out)
            elif self.path == "/mic_meter":
                # Heartbeat from an open audio panel: keep the capture child's mic band filters running a few more seconds.
                engine.audio_tempo.note_mic_meter()
                self._json({"ok": True})
            elif self.path in ("/mic_lights", "/vox"):
                # Assign lights to any instrument's mic or line input, up to 4 slots, each with
                # its OWN threshold. /vox is the old name, kept so an existing bookmark or script
                # does not 404 -- it takes the same body and does the same thing.
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                _s = load_settings()
                _cfg = dict(_s.get("ui24", {}) or {})
                # "tuning" used to live here: while the Mic Light panel was open it suppressed
                # every mic light unless the room was silent, so that dragging a threshold
                # mid-song could not put on a light show. Removed 2026-09-14 on request -- the
                # cost of it was that opening the panel to map ONE channel stopped every other
                # mic light on the rig, which is what actually gets noticed on stage. The trade
                # is real and deliberate: a threshold dragged mid-song now fires its lights.
                if "on" in body:
                    engine.mic_light_enabled = bool(body.get("on"))
                    engine.audio_tempo.set_mic_master(engine.mic_light_enabled)
                    _cfg["mic_light_enabled"] = engine.mic_light_enabled
                    engine._mic_wake.set()      # arming must not wait out the idle poll
                # Mic Light is always binary now. The old "fade" look (brightness proportional
                # to how loud the singer was) is gone, so the key goes with it rather than
                # sitting in settings.json unread — an ignored setting is a setting someone will
                # eventually change and wonder why nothing happened.
                _cfg.pop("mic_light_mode", None)
                _cfg.pop("mic_hold_s", None)      # the hold and the fade are SceneEngine
                _cfg.pop("mic_release_s", None)   # constants now — MIC_HOLD_S / MIC_FADE_S
                _mic_live = False
                if "slots" in body:
                    slots = [{"channel": (int(sl["channel"])
                                          if sl.get("channel") is not None else None),
                              "threshold": float(sl.get("threshold",
                                                        ui24_audio.DEFAULT_MIC_THRESHOLD)),
                              "lights": [int(d) for d in (sl.get("lights") or [])],
                              "enabled": bool(sl.get("enabled", True)),
                              "filter": _mic_filter(sl.get("filter")),
                              **_mic_learned(sl)}
                             for sl in (body.get("slots") or [])][:ui24_audio.MIC_SLOTS]
                    _cfg["mic_lights"] = slots
                    engine.set_mic_lights(slots)
                    # Channel and threshold reach the LIVE capture child (see
                    # AudioTempoDetector.set_mic_slots) -- only light assignment is local to this
                    # process -- so a re-aimed mic or a moved threshold takes effect the instant
                    # it is set, mid-show, with no restart.
                    _mic_live = engine.audio_tempo.set_mic_slots(
                        [{"channel": sl["channel"], "threshold": sl["threshold"],
                          "filter": sl["filter"]}
                         for sl in slots])
                if "spot_swap" in body:
                    # Mic Light's "Swap with...": the singer's swivel spot follows their lights
                    # to the other slot (spots are keyed mic1..mic4 by slot).
                    try:
                        _a, _b = (int(x) for x in body["spot_swap"])
                        engine.heads.swap_spots("mic%d" % _a, "mic%d" % _b)
                    except (TypeError, ValueError):
                        pass
                # The silence threshold. Top-level, not inside the ui24 block: it gates BOTH
                # sources, and the aux dongle has nothing to do with the desk's config.
                if "sound_floor" in body:
                    _floor = engine.audio_tempo.set_sound_floor(body.get("sound_floor"))
                    save_settings_keys(sound_floor=_floor)
                for _k in ("enabled", "device", "beat_channels", "beat_mode"):
                    if _k in body:
                        _cfg[_k] = body[_k]
                save_settings_keys(ui24=_cfg)
                # Kick/snare channels DO reach the running capture child (it rebuilds the mixer
                # source in place), so picking one takes effect while you are still standing at
                # the mixer.
                _live = False
                if "beat_channels" in body:
                    engine._beat_channels = [int(c) for c in _cfg.get("beat_channels", [])]
                    _live = engine.audio_tempo.set_beat_channels(engine._beat_channels)
                    audio_map_follow_lights(_cfg)          # the shared audio map follows the picker
                self._json({"ui24": _cfg,
                            "mic_light_enabled": engine.mic_light_enabled,
                                    "device_to_mic_slots": {str(k): v for k, v
                                                    in engine._mic_lights.items()},
                            "sound_floor": engine.audio_tempo.sound_floor,
                            "mic_applied_live": _mic_live,
                            "beat_channels_applied_live": _live,
                            "note": "light assignment, mic channel/threshold and kick/snare "
                                    "channels all apply immediately"})
            elif self.path == "/auto":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                on = bool(body.get("on", False))
                engine.set_auto(on)
                save_settings_keys(auto_on=on)
                self._json({"auto": engine.auto_on})
            elif self.path == "/highlight":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                engine.set_ui_highlight(body.get("indices", []))
                self._json({"highlight": sorted(engine._highlight)})
            elif self.path == "/sim":
                # Auth-gated, unlike the rest of the control surface. This route can replace
                # the light map, so an unauthenticated version could silently seize the rig
                # mid-set — that would be a bug, not a feature. The gate is what lets the HIL
                # harness add load on top of a real map without that risk.
                if not _check_deploy_auth(self):
                    self.send_response(401); self.end_headers(); return
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                try:
                    if body.get("off"):
                        self._json(engine.sim_off())
                    else:
                        self._json(engine.sim_devices(body.get("spec", "4x15,1x1"),
                                                      body.get("wire", "loopback")))
                except (ValueError, TypeError) as e:
                    self._json({"error": str(e)})
            elif self.path in ("/air", "/air/catch"):
                # The air load test (see SceneEngine.air_test_start). Auth-gated like /sim: it
                # grows the live map and points traffic at an address of the caller's choosing.
                #   /air        {"strips": N, "segments": 15, "catcher": [ip, port]} starts or
                #               re-sizes it; {"off": true} stops it; {"hello": [ip, port]}
                #               sends a few test packets so the laptop can check its firewall.
                #   /air/catch  {"received": N}, the catcher's running total, every few seconds.
                #               It is also the dead-man heartbeat.
                if not _check_deploy_auth(self):
                    self.send_response(401); self.end_headers(); return
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                try:
                    if self.path == "/air/catch":
                        self._json(engine.air_catch_report(body.get("received", 0)))
                    elif body.get("off"):
                        self._json(engine.air_test_stop(body.get("why") or "stopped from the laptop"))
                    elif body.get("hello"):
                        self._json(engine.air_hello(body["hello"]))
                    else:
                        self._json(engine.air_test_start(body.get("strips", 0), body.get("catcher"),
                                                         body.get("segments", 15),
                                                         body.get("deadman_s", 30.0),
                                                         body.get("sizes")))
                except (ValueError, TypeError, KeyError, OSError) as e:
                    self._json({"error": str(e)})
            elif self.path == "/sim/mic":
                # Drive one fake mixer channel's level. Deliberately NOT auth-gated the way /sim
                # is: /sim can replace the light map, this cannot do anything at all unless the
                # rig is already simulated — sim_desk_set refuses outright otherwise, so there is
                # no state on a real stage for it to reach.
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                try:
                    if body.get("off"):
                        self._json(engine.audio_tempo.sim_desk_off())
                    elif "channel" in body:
                        self._json(engine.audio_tempo.sim_desk_set(body["channel"],
                                                                   body.get("level", 0)))
                    else:
                        self._json(engine.audio_tempo.sim_desk_enable(
                            body.get("channels", 30)))
                except (ValueError, TypeError, RuntimeError) as e:
                    self._json({"error": str(e)})
            elif self.path == "/strips/resync":
                # Manual recovery for a strip frozen out of streaming mode. Unauthenticated on
                # purpose: this is a light-control action like /scene, not an admin one like
                # /deploy. The worst a stranger on the LAN can do with it is make the strips
                # re-init, which is what the button is for.
                self._json({"ok": True, "n": engine.resync_strips()})
            elif self.path == "/bulbs/hush":
                # Test-only (see GoveeDriver.hushed): body {"on": false} lifts it, anything else
                # sets it. Unauthenticated like /strips/resync: the worst it does is freeze the
                # bulbs on their current colour until it is lifted or the rig restarts.
                length = int(self.headers.get("Content-Length", 0) or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                GoveeDriver.hushed = bool(body.get("on", True))
                self._json({"hushed": GoveeDriver.hushed})
            elif self.path == "/bulbs/rate":
                # Test-only, for the same power-off investigation as /bulbs/hush: body {"hz": 4}
                # caps every bulb at that many colour changes a second (1-20; 20 is the shipped
                # MIN_SEND_S). ~4 is what the router era actually managed. Set on the class too so
                # a rebuilt driver keeps it; never persisted, so a restart returns to 20.
                length = int(self.headers.get("Content-Length", 0) or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                hz = max(1.0, min(20.0, float(body.get("hz", 20.0))))
                GoveeDriver.MIN_SEND_S = 1.0 / hz
                if engine.real is not None:
                    engine.real.min_send_s = GoveeDriver.MIN_SEND_S
                self._json({"hz": hz})
            elif self.path == "/restart":
                # The Health panel's "Restart" button (5-second hold to fire). Same sequence a
                # code deploy uses, minus the file write -- see _restart_for_supervisor.
                #
                # Unauthenticated, like /strips/resync and unlike /deploy. The iPad UI holds no
                # token and deliberately never receives one, and the worst this does is take the
                # stage dark for the ~15s systemd needs to bring us back (Restart=always,
                # RestartSec=5). /deploy stays gated because it WRITES CODE; this only restarts
                # the code already on disk. Reply first: the process is about to vanish, and a
                # button with no answer looks like a rig that failed to hear you.
                self._json({"ok": True})
                _restart_for_supervisor("manual restart")
            elif self.path == "/tapchase/start":
                engine.tapchase_start()
                self._json({"tapchase": True})
            elif self.path == "/tapchase/stop":
                engine.tapchase_stop()
                self._json({"tapchase": False})
            elif self.path == "/remap/start":
                engine.start_remap()
                self._json({"ok": True})
            elif self.path == "/remap/toggle":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine.toggle_remap_position(int(body["index"]))
                self._json({"ok": True})
            elif self.path == "/remap/move":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                ok = engine.move_light(int(body["from"]), int(body["to"]))
                self._json({"ok": bool(ok)})
            elif self.path == "/remap/add":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                ok = bool(engine.add_light(str(body["addr"]), int(body["to"])))
                self._json({"ok": ok, "strip": ok and int(body["to"]) in engine._strip_indices
                            and not is_dmx(str(body["addr"]))})
            elif self.path == "/remap/undo_move":
                self._json({"ok": bool(engine.undo_move_light())})
            elif self.path == "/remap/place":
                engine.place_remap()
                self._json({"ok": True})
            elif self.path == "/remap/cancel":
                engine.cancel_remap()
                self._json({"ok": True})
            elif self.path == "/remap/identify":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                idx = body.get("index")
                self._json({"ok": bool(engine.identify(None if idx is None else int(idx), body.get("addr")))})
            elif self.path == "/remap/flip":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                self._json({"ok": bool(engine.flip_strip(int(body["index"])))})
            elif self.path == "/remap/segments":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                self._json({"segments": engine.set_light_segments(int(body["index"]), int(body["value"]))})
            elif self.path == "/map/open":
                engine.open_map()
                self._json({"ok": True})
            elif self.path == "/map/start_over":
                engine.start_over()
                self._json({"ok": True})
            elif self.path == "/find/start":
                engine.find_lights()
                self._json({"ok": True})
            elif self.path == "/find/stop":
                engine.finish_mapping_scan()
                self._json({"ok": True})
            elif self.path == "/mapping/assign":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine.assign_mapping_position(int(body["index"]))
                self._json({"ok": True})
            elif self.path == "/mapping/retry":
                engine.retry_mapping_bulb()
                self._json({"ok": True})
            elif self.path == "/mapping/skip":
                engine.skip_current_light()
                self._json({"ok": True})
            elif self.path == "/mapping/later":
                engine.later_current_light()
                self._json({"ok": True})
            elif self.path == "/mapping/depopulate":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine.depopulate_position(int(body["index"]))
                self._json({"ok": True})
            elif self.path == "/mapping/flip":
                engine.flip_mapping_strip()
                self._json({"ok": True, "direction": engine._mapping_dir})
            elif self.path == "/mapping/segments":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                engine.set_mapping_segments(delta=body.get("delta"), value=body.get("value"))
                self._json({"ok": True, "segments": engine._mapping_seg})
            elif self.path == "/mapping/undo":
                engine.undo_mapping()
                self._json({"ok": True})
            elif self.path == "/mapping/done":
                engine.done_mapping()
                self._json({"ok": True})
            elif self.path == "/mapping/cancel":
                engine.cancel_mapping()
                self._json({"ok": True})
            elif self.path == "/mapping/grid":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                engine._mapping_grid_size = int(body.get('grid_size',
                                                         engine._mapping_cells_needed()
                                                         or engine._mapping_found_count))
                engine._mapping_disabled_positions = set(body.get('disabled_positions', []))
                # Persist the row layout chosen during calibration so devices that join mid-show
                # (and the server's /state) match the calibrated config — fixes a phone joining after
                # an iPad calibration showing 1×8 instead of the calibrated 2×4 (or a 4-row grid).
                if 'layout' in body:
                    apply_layout_from_body(engine, body, grid_size=engine._mapping_grid_size)
                engine._mapping_grid_configured = True
                engine._mapping_active = True
                engine._mapping_touched_lights = True   # the identify chase is about to start for real
                engine._mapping_seed_queue()
                def _start_assign():
                    engine.set_scene("off", reason="map-identify")
                    time.sleep(0.1)
                    if engine._mapping_queue:
                        engine._light_mapping_bulb(engine._mapping_current)
                threading.Thread(target=_start_assign, daemon=True).start()
                self._json({"ok": True})
            elif self.path == "/mapping/simulate":
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length)) if length else {}
                grid_size = max(1, min(100, int(body.get('grid_size', 8))))
                disabled = body.get('disabled_positions', [])
                if 'layout' in body:
                    apply_layout_from_body(engine, body, grid_size=grid_size)
                engine.simulate_mapping(grid_size, disabled, body.get('strips', 0),
                                        body.get('segments', 15), body.get('heads', 0))
                self._json({"ok": True})
            elif self.path.startswith("/deploy"):
                # Unauthenticated code push = root RCE for anyone who can reach this port
                # (which, per the wan-zone firewall config, is anyone on whatever network
                # this router is bridged into, not just the rig's router guests) — gated below.
                # Never called by the iPad UI, so gating it can't brick a live show.
                if not _check_deploy_auth(self):
                    self.send_response(401); self.end_headers(); return
                fname = ''
                if '?f=' in self.path:
                    fname = self.path.split('?f=', 1)[1].split('&')[0]
                # strip_worker.py was missing here from the day it was split out, which made
                # the worker half of the program the only part of it that could not be shipped
                # over HTTP at all — it had to go by scp, i.e. by a path with none of this
                # route's auth, size cap or restart handling.
                # ui24_audio.py was missing here for the same reason strip_worker.py was, and
                # with the same consequence: the desk-input half of the program could only be
                # shipped by scp, on a path with none of this route's auth, size cap or restart.
                # Found 2026-09-21, shipping a gain change that lives entirely in that file.
                ALLOWED = {'stage_lighting.py', 'strip_worker.py', 'run.py', 'ui24_audio.py',
                           'audio_map.py', 'ui/index.html'}
                # parts/NN_name.py: the program is being split into part files that stage_lighting.py
                # (the hub) execs into its own namespace. Exact-shape match, never a path join of
                # whatever the caller sent: no '..', no nesting, no other extension.
                if not (fname in ALLOWED or re.fullmatch(r'parts/[A-Za-z0-9_]+\.py', fname)):
                    self.send_response(400); self.end_headers(); return
                # &restart=0 stores the file without restarting. A multi-file push sends every
                # part with restart=0 and the hub LAST (no flag), so the rig restarts once, onto a
                # complete set, instead of once per file onto a half-old/half-new mix.
                no_restart = '&restart=0' in self.path
                content_length = int(self.headers.get('Content-Length', 0))
                if content_length > 2_000_000:
                    self.send_response(413); self.end_headers(); return
                body = self.rfile.read(content_length)
                dest = Path(__file__).parent / fname
                dest.parent.mkdir(parents=True, exist_ok=True)
                # Write-then-rename: an audio-child respawn (which re-reads every part from disk)
                # during a deploy must never see a half-written part.
                _tmp = dest.with_name(dest.name + '.tmp')
                _tmp.write_bytes(body)
                os.replace(str(_tmp), str(dest))
                self._json({'ok': True, 'file': fname, 'bytes': len(body)})
                # strip_worker.py restarts too: a worker only reads it when it is spawned, so
                # a push with no restart leaves the running workers on the old code with no
                # sign that anything is out of step — and the bus layout is shared between the
                # two, which is the one kind of skew that paints the wrong strip the wrong
                # colour instead of raising.
                # ui24_audio.py is imported by the capture child at startup, so a push with no
                # restart leaves the running child on the old code -- same skew argument as above.
                if not no_restart and (fname in ('stage_lighting.py', 'strip_worker.py', 'run.py',
                                                 'ui24_audio.py') or fname.startswith('parts/')):
                    _restart_for_supervisor('deploy')
            else:
                self.send_response(404); self.end_headers()

        def _json(self, data):
            self._json_bytes(json.dumps(data).encode())

        def _json_code(self, code, data):
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", len(body))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _json_bytes(self, body):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", len(body))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path, mime):
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", len(body))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass  # silence request logs

    return Handler


class ThreadingHTTPServerImpl(socketserver.ThreadingMixIn, HTTPServer):
    """Plain HTTPServer serialized every request through one socket accept loop — a slow or stuck
    client (mid-/deploy upload, a big /diag?file=1 read) blocked every OTHER client, iPad polling
    included, for the same reason a dropped connection could wedge the whole process (see
    Handler.timeout's comment / the party_machine skill's "Interrupted Deploy → Server Hang").
    ThreadingMixIn spawns one thread per connection instead, so a slow request only holds up
    itself. Not the stdlib http.server.ThreadingHTTPServer (Python 3.7+; this router runs 3.6.5,
    confirmed via `python3 --version` over SSH) — same effect, built from the ThreadingMixIn that's
    been in socketserver since Python 2. daemon_threads=True so a still-hung request thread can't
    block process exit/restart the way the old single accept-thread hang used to.

    Engine state accessed from request handlers already assumes concurrent access from the scene
    threads, strip flush/watchdog loops, and the audio process reader — that's the majority of what
    a request touches, and none of it is new. The one place genuinely new concurrency shows up is
    two HTTP requests now able to race EACH OTHER (previously serialized by the single-threaded
    server); settings.json writes are the one shared-file resource that mattered, and every write
    path already goes through _settings_write_lock (save_settings/save_presets/save_brightness/
    save_settings_keys/mutate_settings) for exactly this kind of race, predating this change."""
    daemon_threads = True

    def process_request_thread(self, request, client_address):
        """Charge every request's CPU to an "http" bucket, so the per-loop table adds up.

        The 16 named buckets all belong to long-lived loops; nothing covered the thread-per-
        request server, which is where /state's rebuild and every POST actually run. That was
        the whole of cpu_unattributed — a residual series exists precisely so an unexplained 5%
        cannot sit there indefinitely being assumed to be interpreter overhead.

        Stamped AFTER the request, not before: _loop_cpu records the calling thread's CUMULATIVE
        CPU, and one of these threads only runs once, so a stamp on the way in would record ~0
        and attribute nothing. _loop_cpu_prune drops the entry once the thread exits."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            _loop_cpu("http")


def _kill_port(port):
    """Kill any process already listening on `port`. Uses netstat (busybox-compatible)."""
    try:
        out = subprocess.check_output(
            ["netstat", "-tlnp"],
            universal_newlines=True,
            stderr=subprocess.DEVNULL,
        )
        for line in out.splitlines():
            if f":{port} " not in line and f":{port}\t" not in line:
                continue
            parts = line.split()
            if not parts:
                continue
            pid_field = parts[-1]
            if '/' not in pid_field:
                continue
            pid = int(pid_field.split('/')[0])
            if pid == os.getpid():
                continue
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.5)
            # SIGKILL fallback: a stale instance that ignores SIGTERM would otherwise
            # keep its scene threads blasting UDP at the bulbs alongside us.
            try:
                os.kill(pid, 0)          # still alive?
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    except (subprocess.CalledProcessError, FileNotFoundError, ValueError, OSError):
        pass


def _laser_lights(engine):
    """[may it laser?] for each light on the Map with a laser that is switched on: the RGB+Laser swivels, the Laser
    Backgrounds and the Scorpions."""
    dmx, out = dmx_output(), []
    if not dmx.enabled:
        return out
    for a in list(engine.light_map):
        if not a or not is_dmx(a):
            continue
        st = dmx_start(a)
        if st in dmx.rgb_head_starts:
            if dmx.heads_on:
                out.append(dmx.lasers_on)
        elif st == dmx.amki_start:
            out.append(dmx.amki_lasers_on)
        elif dmx.is_scorp(st):
            out.append(dmx.scorp_lasers_on)
    return out


def _wireless_counts(engine):
    """(bulbs, strips) placed on the Map. A bulb string counts as a bulb: it uses that brightness."""
    strings, strips, bulbs = engine._bulb_string_indices, 0, 0
    for i, addr in enumerate(list(engine.light_map)):
        if not addr or is_dmx(addr):
            continue
        if engine._seg_counts.get(i, 1) > 1 and i not in strings:
            strips += 1
        else:
            bulbs += 1
    return bulbs, strips


def _terminate_own_children(why):
    """Kill this process's OS children — the audio capture child and any strip workers.

    Python's default SIGTERM disposition kills the interpreter outright: no atexit, no
    multiprocessing cleanup. `daemon=True` on a Process only reaps the child on a *clean*
    interpreter exit, so every `/etc/init.d/stage_lighting stop|restart` was leaving a full
    ~26MB audio child running with nobody to notice — procd starts the replacement, the orphan
    keeps its memory and its exclusive open on /dev/dsp, and the box briefly carries two of
    everything. On this 118MB router that overlap is enough to OOM-kill the new instance during
    startup: seen live 2026-09-08 on the very first `--strip-workers 1` attempt, which died
    before it drove a single frame and then crash-looped at load 18.

    At w0 there was always just enough slack to absorb the orphan, which is why this went
    unnoticed for months. It is a restart bug, not a worker bug — the workers only made it
    expensive enough to see.

    Strip workers no longer DEPEND on this — their control pipe closes when this process dies
    however it dies, and they exit on that EOF by themselves, which is the one shutdown path a
    SIGKILLed parent can still offer. This stays because it is faster and tidier (it also
    removes the mapping file), not because it is the only thing standing between us and an
    orphan."""
    try:
        fog_shutdown()
    except Exception:
        pass
    eng = _engine_ref[0]
    if eng is None:
        return
    try:
        at = getattr(eng, "audio_tempo", None)
        if at is not None:
            at.terminate_child()
    except Exception:
        pass
    try:
        # Same reason, one level out: os.execv and SIGTERM both leave strip workers running,
        # and an orphaned worker keeps streaming to strips the new instance also owns.
        if getattr(eng, "_strip_bus", None) is not None:
            eng._strip_workers_giveup(why)
    except Exception:
        pass


def _restart_for_supervisor(reason, delay=1.5):
    """Bring this process down so the supervisor starts a fresh one. Fires on a thread so the
    HTTP response that asked for it is already on the wire.

    Two callers: POST /deploy (after writing new code) and POST /restart (the Health panel's
    Restart button, added 2026-09-19). Extracted from the /deploy handler unchanged -- every
    comment below was earned by a deploy that left NOTHING running, and the sequence
    (kill children, let the kernel reclaim, log the memory, exit) is the one that stopped it.

    `reason` is a short tag for crash.log; it also names who killed the children.

    This does not return."""
    def _run():
        time.sleep(delay)
        # The audio capture subsystem runs in its OWN OS process (see
        # AudioTempoDetector/router-is-4-core-multiprocessing-plan in memory) —
        # os.execv only replaces THIS process's image, so without this the child
        # is silently orphaned still holding /dev/dsp open (OSS capture devices
        # are exclusive-open) and the freshly execv'd process would never be able
        # to capture again.
        # Strip workers are orphaned by execv for exactly the same reason, and
        # an orphan keeps streaming to strips the new instance also owns — two
        # processes fighting over one strip, which reads as "the strip glitches
        # after a deploy" with nothing in any log.
        _terminate_own_children(reason)
        # Bracket the restart. A deploy has repeatedly left NOTHING running,
        # and the only trace was "workers giving up" followed by silence: no
        # STARTED line, no execv error, no OOM in dmesg. That silence spans two
        # very different failures -- execv never returning at all, versus the
        # fresh image dying during startup -- and without a line here they are
        # indistinguishable after the fact.
        #
        # The window it dies in is the RECOMPILE. Since 2026-09-10 the service is
        # launched via run.py so stage_lighting is IMPORTED and its bytecode
        # caches — but a deploy has just replaced the source, so this one restart
        # still finds the cache stale and pays the full ~41MB compile. Every
        # restart after it (watchdog, reboot, crash) loads 1.7MB of cached
        # bytecode instead. See run.py for the measurements.
        # Give the kernel a moment to actually reclaim what those children
        # were holding. This is not politeness: measured on the rig at 67
        # minutes uptime, the audio child alone held 14.9MB RSS and 16.0MB of
        # zram swap, with system MemAvailable down to 10.9MB. execv fired
        # immediately after the kill, i.e. potentially before any of that came
        # back, and the fresh interpreter then has to COMPILE 1.16MB of source
        # (the cache is stale the moment a deploy replaces it), which peaks at
        # ~41MB — measured, and linear in file size. Deploys correlate perfectly
        # with this: every one onto a process running over an hour died, every
        # one onto a process running a few minutes survived, 7 for 7 on
        # 2026-09-09/10, and the avail= figures below straddle that 41MB.
        time.sleep(1.0)
        try:
            _mi = {}
            with open("/proc/meminfo") as _f:
                for _line in _f:
                    _k, _, _v = _line.partition(":")
                    _mi[_k] = _v.strip().split(" ")[0]
            _mem = "avail=%skB free=%skB swapfree=%skB" % (
                _mi.get("MemAvailable", "?"), _mi.get("MemFree", "?"),
                _mi.get("SwapFree", "?"))
        except (OSError, ValueError):
            _mem = "meminfo unavailable"
        # EXIT AND LET THE SUPERVISOR START US, rather than os.execv'ing in
        # place (which this did until 2026-09-10).
        #
        # Why: startup has to compile 1.16MB of source whenever a deploy has just
        # replaced it, and that peaks around 46MB. execv restarts IN PLACE, so the
        # fresh interpreter only ever gets whatever was free at that instant —
        # measured across four trials at 27MB (died), 33MB (lived), 36MB (lived)
        # and, before the settle delay existed, 20MB (died). A coin flip on a
        # margin of a few MB.
        #
        # Exiting first hands the whole process image back before the new one
        # starts. Measured by doing exactly this by hand: MemAvailable at the
        # moment of a supervisor start is ~49MB, comfortably clear of the compile.
        # That is the same procedure that has shipped every large change today
        # without a single failure.
        #
        # This is only safe because procd genuinely respawns this service, which
        # was RE-TESTED 2026-09-10 the way the watchdog comment demands: watchdog
        # stood down via wd.off, SIGKILL the pid procd itself reports as the
        # instance (NOT the first ps match — the audio child shares the cmdline
        # and killing it proves nothing), and a new pid was serving 33s later.
        # An older note in this file claimed procd here has no respawn at all;
        # the instance now reports {threshold 3600, timeout 5, retry 100} and
        # demonstrably acts on it. The 1-minute watchdog remains the backstop if
        # that ever regresses — it is what makes this change recoverable rather
        # than a gamble.
        #
        # NOTE FOR ANYONE READING crash.log: the pid CHANGES across a deploy now.
        # It used to stay the same (execv preserves it), and "STARTED pid == the
        # restarting pid" was the test for whether a deploy survived. That test is
        # inverted now — see scratchpad/zram_trial.sh.
        _history_flush()          # the last minute of Health history, before we go
        _crash_log("%s: exiting for supervisor restart (pid=%d) %s"
                   % (reason, os.getpid(), _mem))
        os._exit(0)
    threading.Thread(target=_run, daemon=True).start()

def _install_child_reaping_signal_handlers():
    """Make SIGTERM/SIGINT take our children with us. procd's `stop` sends SIGTERM and then
    SIGKILLs what is left, so the handler has to be fast and must not try to shut the show down
    gracefully — reap, then re-raise the default disposition so the exit code stays honest."""
    def _handler(signum, _frame):
        _terminate_own_children("received signal %d" % signum)
        # On its own thread with a short wait: this handler runs on the main thread, which may
        # be interrupted while holding a lock the flush needs. A lost minute beats a hung stop.
        _hf = threading.Thread(target=_history_flush, daemon=True)
        _hf.start()
        _hf.join(2.0)
        try:
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)
        except Exception:
            os._exit(0)
    for _sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(_sig, _handler)
        except (ValueError, OSError, AttributeError):
            pass          # not the main thread, or a platform without it — never fatal


