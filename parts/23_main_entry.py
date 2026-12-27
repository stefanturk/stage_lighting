def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bulbs", default="",
                    help="Comma-separated real bulb IPs (omit for auto-discovery)")
    ap.add_argument("--lights", type=int, default=8,
                    help="Number of virtual lights (default: 8)")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--discover", action="store_true",
                    help="Scan for Govee bulbs, print their IPs, and exit")
    # A startup flag rather than an env var: this server reads no environment today and that
    # is worth keeping. It also means sim can't be switched on by accident mid-party.
    ap.add_argument("--sim", default="",
                    help="Simulate devices instead of real ones, e.g. '4x15,1x1' = four "
                         "15-segment strips + one bulb. Real drivers and real packets; only "
                         "the final send is diverted. Works with no hardware at all.")
    ap.add_argument("--sim-wire", default="loopback", choices=("loopback", "drop"),
                    help="loopback (default): really sendto() a discard port, so the syscall "
                         "cost stays in the measurement. drop: skip the syscall entirely.")
    ap.add_argument("--strip-workers", default="0", metavar="N",
                    help="Drive the strips from N separate worker processes instead of the "
                         "in-process flush thread. The main process is GIL-bound to about one "
                         "core, so this is what lets the box's other cores carry the "
                         "per-segment slew and packet build. 'auto' sizes it from the saved "
                         "light map — see _auto_worker_count — and is what the service uses. "
                         "0 (default) keeps the original single-process path.")
    ap.add_argument("--stack-sample", action="store_true",
                    help="Run the scene-thread stack sampler (see _stack_sampler_loop) and "
                         "serve its tally at GET /diag?stack=1. A bring-up diagnostic: it is "
                         "the unbiased replacement for cProfile on the render path, which was "
                         "measured lying about it. Off by default — do not leave it on.")
    args = ap.parse_args()
    if args.sim and args.port == 9100:
        # 9100 is the Mac app's port: a test copy squatting on it blocks the real app from starting.
        ap.error("--sim must not use port 9100 (the Mac app's port); pick another, e.g. --port 9099")

    # BEFORE anything opens the sound card or the strips. A previous instance that died abruptly
    # leaves its audio child holding /dev/dsp (exclusive-open), which makes this instance
    # silently deaf — see _reap_orphaned_instance for the measurement. Skipped for --discover,
    # which is a read-only scan that has no business killing a running show.
    if not args.discover:
        _reaped = _reap_orphaned_instance()
        if _reaped:
            print("[startup] reaped %d orphan(s) from a previous instance: %s"
                  % (len(_reaped), ",".join(str(p) for p in _reaped)), flush=True)

    if args.discover:
        print("Scanning for Govee bulbs (3s)...")
        ips = discover_govee(timeout=3.0)
        if ips:
            print(f"Found {len(ips)} bulb(s):")
            for ip in ips:
                print(f"  {ip}")
        else:
            print("No Govee bulbs found.")
        return

    # Self-supervision: record this start, surface any prior OOM, capture future
    # crashes, and make procd respawn us forever. All router-guarded. Wrapped so a
    # diagnostic can NEVER prevent the lighting server from coming up.
    try:
        _install_crash_hooks()
        record_startup()
        _ensure_supervision()
        # First entry on the session timeline, carrying why the LAST session ended — so an
        # OOM or a crash-restart is the first thing visible in the panel rather than something
        # you have to go read crash.log over SSH to discover.
        _le = _LAST_EXIT or {}
        _tm_event("BOOT",
                  "started%s (prior exit: %s%s, restarts %s)"
                  % ((" — off for %s" % _fmt_dur(_le["down_s"]))
                     if _le.get("down_s") is not None else "",
                     _le.get("reason") or "none recorded",
                     ", OOM" if _le.get("oom") else "",
                     _le.get("restarts", "?")),
                  sev=(3 if _le.get("oom") else 1), gap=0)
    except Exception as _e:
        print(f"[selfheal] non-fatal init error, continuing: {_e}")

    if args.stack_sample or os.environ.get("STAGE_STACK_SAMPLE") == "1":
        _stack_sampler_start()
        print("[diag] scene stack sampler on (%gHz) — GET /diag?stack=1" % _STACK_SAMPLE_HZ)

    virtual = VirtualDriver(n=args.lights)
    tap = TapTempo()

    if args.bulbs:
        ips = [ip.strip() for ip in args.bulbs.split(",") if ip.strip()]
        real = GoveeDriver(ips)
        # Never blast white on connect — the scene loop ("off" at startup) paints
        # the bulbs the correct color within ~1s via KEEPALIVE re-sends.
        mode = f"sim + {args.bulbs}"
    else:
        real = None
        mode = "sim only"

    engine = SceneEngine(virtual, real, tap)
    _engine_ref[0] = engine
    _install_child_reaping_signal_handlers()
    # Session telemetry starts here, unconditionally — NOT from start_health_monitor(), which
    # is skipped entirely in sim/mapping states. A performance record that stops existing in
    # exactly the configurations you'd want to stress-test is worse than none.
    _metrics_init()
    threading.Thread(target=_metrics_sampler, args=(engine,), daemon=True).start()
    # Health history on disk. Off under --sim, so a Mac test run doesn't leave a trail of fake
    # nights; STAGE_TELEMETRY_DIR turns it on anywhere (the hil/ tests use it).
    _history_start(os.environ.get("STAGE_TELEMETRY_DIR") or (None if args.sim else HIST_DIR))
    try:
        _pruned = prune_dead_settings()
        if _pruned:
            print(f"[settings] Pruned dead key(s): {', '.join(_pruned)}")
    except OSError as e:
        print(f"[settings] Prune failed (harmless, keys are ignored anyway): {e}")
    try:
        if _migrate_dmx_layout():
            print("[settings] DMX addresses moved to layout 4 (Fixed 10.., 6-Color 200.., swivels 260.., lasers 380.., Background 420)")
    except (OSError, ValueError, TypeError) as e:
        print(f"[settings] DMX layout migration failed: {e}")
    # Talk to the wired lights straight away. A moving head with no DMX coming in runs its own
    # built-in show (user, 2026-10-16: "come on in annoying auto mode every time"), and the
    # sender otherwise starts on the first paint, after the Govee scan. prime_heads already
    # parked them straight up and dark.
    if not args.sim:
        try:
            _d = dmx_output()
            if _d.count or _d.head_starts:
                _d._ensure_thread()
                print("[DMX] sending from startup (heads parked up, dark)")
        except Exception as e:
            print(f"[DMX] early start failed (the first paint starts it instead): {e}")
    settings = load_settings()
    saved_map = settings.get("light_map", [])

    # Restore tuned per-scene presets so the mixer starts where you left it.
    try:
        # Back-compat: the scene formerly called "alternate" is now "checkers" — remap any
        # persisted per-scene speed/drift so a router settings.json written before the rename
        # still applies its tuned values to the renamed scene.
        # Scene ids that have been renamed. Persisted per-scene speed/drift is keyed by id, so
        # without this a rename silently resets the operator's saved settings for that scene to
        # the defaults — the change looks cosmetic and quietly loses tuning.
        _SCENE_RENAMES = {"alternate": "checkers",     # pre-4-way-style
                          "mid": "stage",              # was "centerfront" (Center Front)
                          "centerfront": "stage",      # renamed Stage 2026-10-12
                          "everywhere": "everywhereallatonce",
                          "white": "all",              # the "All" button; `all` is now the only id
                          "blackout": "off",           # alias removed
                          "moire": "ghosts",           # renamed 2026-10-18
                          "pulse": "dim"}              # the Dim scene stopped pulsing 2026-12-24

        def _mig_scene(k):
            return _SCENE_RENAMES.get(k, k)
        engine.scene_speeds.update(
            {_mig_scene(k): int(v) for k, v in settings.get("scene_speeds", {}).items()})
        engine.scene_drifts.update(
            {_mig_scene(k): float(v) for k, v in settings.get("scene_drifts", {}).items()})
        if "row_layout" in settings:
            rl = int(settings.get("row_layout", 2))
            engine.row_layout = rl if rl in (1, 2, 3, 4) else 2
        if "row_variant" in settings:
            engine.row_variant = _norm_row_variant(settings.get("row_variant"))
        if "grid_cols" in settings:
            engine.grid_cols = max(0, int(settings.get("grid_cols", 0)))
        # Restore each strip's persisted traveling-light direction (keyed by stage index).
        # Which lights belong to which singer. Lives under the same ui24 key as the channel
        # numbers it refers to, so a re-patch at the mixer moves both together.
        _ui24 = settings.get("ui24", {}) or {}
        # The shared audio map (parts/21c_audio_map.py): made from these settings the first time; after that its stream and
        # kick/snare channels win (it may have been edited in the video app). Saved here, before the capture child reads them.
        _ui24, _am_changed = audio_map_at_start(_ui24)
        if _am_changed:
            def _am_put(data, _u=_ui24):
                u = dict(data.get("ui24") or {})
                for _k in ("device", "beat_channels", "video_tap_channels"):
                    if _k in _u:
                        u[_k] = _u[_k]
                data["ui24"] = u
            try:
                mutate_settings(_am_put)
            except Exception as _e:          # the lights still start on the map's channels; only the next start may differ
                print("[audio_map] could not save the map's channels into settings.json: %s" % _e)
        engine.mic_light_enabled = bool(_ui24.get("mic_light_enabled", True))
        engine.audio_tempo.set_mic_master(engine.mic_light_enabled)
        engine.set_mic_lights(_migrate_mic_lights(_ui24))
        # Held on the engine rather than re-read per /state: the mixer channels carrying the beat
        # are config, not state, and /state is rebuilt 10x a second.
        engine._beat_channels = [int(c) for c in _ui24.get("beat_channels", [25, 26])]
        if isinstance(settings.get("strip_dir"), dict):
            engine._strip_dir = {int(k): (1 if int(v) >= 0 else -1)
                                 for k, v in settings["strip_dir"].items()}
        engine.set_speed_controls(
            strip_flush_hz=settings.get("strip_flush_hz", engine.strip_flush_hz),
            target_fps=settings.get("target_fps", engine.target_fps),
            motion_slew_s=settings.get("motion_slew_s", engine.strip_motion_slew_s),
            strip_recipes=settings.get("strip_recipes", engine.strip_recipes_enabled),
            beat_edge_snap=settings.get("beat_edge_snap", engine.beat_edge_snap))
        if "beat_latency_s" in settings:
            engine.beat_latency = max(0.0, min(0.5, float(settings.get("beat_latency_s", 0.10))))
        # Split strip/bulb brightness (2026-09, was one shared bri_min/bri_max pair). Prefer the
        # new per-type keys; an old settings.json with only the legacy shared pair seeds BOTH new
        # pairs from it (same values it already had) so nobody's brightness silently resets on the
        # first boot after this change.
        legacy_min = settings.get("bri_min")
        legacy_max = settings.get("bri_max")

        def _load_bri_pair(min_key, max_key):
            bmin = float(settings.get(min_key, legacy_min if legacy_min is not None else 0.0))
            bmax = float(settings.get(max_key, legacy_max if legacy_max is not None else 1.0))
            bmin = max(0.0, min(1.0, bmin))
            bmax = max(0.0, min(1.0, bmax))
            if bmax - bmin < 0.20:        # repair an impossible saved window
                bmax = min(1.0, bmin + 0.20)
            return bmin, bmax

        if any(k in settings for k in ("bri_min", "bri_max", "bri_min_strip", "bri_max_strip",
                                        "bri_min_bulb", "bri_max_bulb")):
            bmin_s, bmax_s = _load_bri_pair("bri_min_strip", "bri_max_strip")
            bmin_b, bmax_b = _load_bri_pair("bri_min_bulb", "bri_max_bulb")
            engine.bri_min_strip = engine.bri_min_strip_target = bmin_s
            engine.bri_max_strip = engine.bri_max_strip_target = bmax_s
            engine.bri_min_bulb = engine.bri_min_bulb_target = bmin_b
            engine.bri_max_bulb = engine.bri_max_bulb_target = bmax_b
        if "bri_min_dmx" in settings or "bri_max_dmx" in settings:
            bmin_d = max(0.0, min(1.0, float(settings.get("bri_min_dmx", 0.0))))
            bmax_d = max(0.0, min(1.0, float(settings.get("bri_max_dmx", 1.0))))
            if bmax_d - bmin_d < 0.20:
                bmax_d = min(1.0, bmin_d + 0.20)
            engine.bri_min_dmx = engine.bri_min_dmx_target = bmin_d
            engine.bri_max_dmx = engine.bri_max_dmx_target = bmax_d
        if "bri_min_head" in settings or "bri_max_head" in settings:
            bmin_h = max(0.0, min(1.0, float(settings.get("bri_min_head", 0.0))))
            bmax_h = max(0.0, min(1.0, float(settings.get("bri_max_head", 1.0))))
            if bmax_h - bmin_h < 0.20:
                bmax_h = min(1.0, bmin_h + 0.20)
            engine.bri_min_head = engine.bri_min_head_target = bmin_h
            engine.bri_max_head = engine.bri_max_head_target = bmax_h
        if "bri_min_hex" in settings or "bri_max_hex" in settings:
            bmin_x = max(0.0, min(1.0, float(settings.get("bri_min_hex", 0.0))))
            bmax_x = max(0.0, min(1.0, float(settings.get("bri_max_hex", 1.0))))
            if bmax_x - bmin_x < 0.20:
                bmax_x = min(1.0, bmin_x + 0.20)
            engine.bri_min_hex = engine.bri_min_hex_target = bmin_x
            engine.bri_max_hex = engine.bri_max_hex_target = bmax_x
        # Until its own slider is touched, a Color-Wheel swivel keeps the swivel slider it used to share.
        bmin_w = max(0.0, min(1.0, float(settings.get("bri_min_wheel", engine.bri_min_head))))
        bmax_w = max(0.0, min(1.0, float(settings.get("bri_max_wheel", engine.bri_max_head))))
        if bmax_w - bmin_w < 0.20:
            bmax_w = min(1.0, bmin_w + 0.20)
        engine.bri_min_wheel = engine.bri_min_wheel_target = bmin_w
        engine.bri_max_wheel = engine.bri_max_wheel_target = bmax_w
        _warmth = load_white_warmth(settings)
        if _warmth is not None:
            engine.white_warmth = engine.white_warmth_target = _warmth
        engine.front_white_on = bool(settings.get("front_white_on", False))
        if engine.scene_speeds or engine.scene_drifts:
            print(f"[settings] Restored presets: "
                  f"{len(engine.scene_speeds)} speed(s), "
                  f"{len(engine.scene_drifts)} drift(s), "
                  f"brightness strip {int(engine.bri_min_strip*100)}-{int(engine.bri_max_strip*100)}% "
                  f"bulb {int(engine.bri_min_bulb*100)}-{int(engine.bri_max_bulb*100)}%")
    except (TypeError, ValueError) as e:
        print(f"[settings] Ignoring malformed presets: {e}")

    # The listener runs from boot regardless of mode, so Auto Tap is already locked to whatever
    # is playing by the time anyone flips it on (only the OUTPUT is gated on tempo_source — see
    # AudioTempoDetector). It polls for its USB dongle in the background, so this is safe even if
    # the dongle isn't plugged in yet. The mode itself is persisted (never the BPM, which always
    # relocks live) so the rig comes back up the way it was left.
    engine.audio_tempo.sim_rig = bool(args.sim)     # --sim: no real mixer feed beside the simulated one
    engine.audio_tempo.start()
    # The picked sound card plugged in late, or pulled out: switch over by itself (parts/21d_sound_cards.py, every 15 s).
    audio_card_watch_start(engine)
    # Before anything can hear a chunk. The shared block is initialised to AUDIO_SOUND_FLOOR in
    # AudioTempoDetector.__init__, so a rig with no setting yet behaves exactly as it always has;
    # this only replaces it when the operator has moved the slider at some point.
    try:
        _floor = settings.get("sound_floor")
        if _floor is not None:
            print("[audio] Silence threshold %d (was %d by default)"
                  % (engine.audio_tempo.set_sound_floor(_floor), AUDIO_SOUND_FLOOR))
    except (TypeError, ValueError) as e:
        print(f"[audio] Ignoring malformed sound_floor: {e}")
    if str(settings.get("tempo_source", "manual")) == "audio":
        engine.tempo_source = "audio"
        print("[audio-tempo] Restoring audio tempo mode (waiting for USB audio device)")

    try:
        engine.heads.spots = {str(n): {str(k): [float(a[0]), float(a[1])] for k, a in v.items()}
                              for n, v in (settings.get("head_spots") or {}).items()
                              if n in HeadMotion.SPOTS}
    except (TypeError, ValueError, AttributeError, IndexError) as e:
        print(f"[heads] Ignoring malformed head_spots: {e}")
    try:
        _sl = {str(k): {str(a) for a in v}
               for k, v in (settings.get("spot_lights") or {}).items()
               if k in SceneEngine.SPOT_LIGHT_SPOTS}
    except (TypeError, AttributeError):
        _sl = {}
    if settings.get("disco_lights"):          # the first version: Disco Ball lights only
        _sl.setdefault("disco", set()).update(str(a) for a in settings["disco_lights"])
    engine.spot_lights = _sl
    engine._spot_prev = set(engine._spot_light_addrs())
    try:
        engine.heads.upside_down = {int(x) for x in (settings.get("head_upside_down") or [])}
    except (TypeError, ValueError):
        print("[heads] Ignoring malformed head_upside_down")
    engine.fog.load(settings)
    engine.fog.start()
    engine.heads.follow.load(settings)        # Follow spot (never raises; malformed = nobody follows)
    try:
        engine.heads.disco_off = {int(x) for x in (settings.get("head_disco_off") or [])}
    except (TypeError, ValueError):
        print("[heads] Ignoring malformed head_disco_off")
    try:
        engine.heads.scorp_limits = {str(int(k)): [float(x) for x in v[:3]]
                                     for k, v in (settings.get("scorp_limits") or {}).items()}
    except (TypeError, ValueError, AttributeError, IndexError) as e:
        print(f"[heads] Ignoring malformed scorp_limits: {e}")
    if bool(settings.get("pulse_enabled", False)):
        engine.start_pulse()
        print("[pulse] Restoring Beat Light mode")

    engine.auto_length = (str(settings.get("auto_length", "1"))
                          if str(settings.get("auto_length", "1")) in SceneEngine.AUTO_LENGTHS else "1")
    engine.silence_fallback_enabled = bool(settings.get("silence_fallback_enabled", False))
    _pulse_style = settings.get("pulse_style")
    if _pulse_style not in ("soft", "medium", "hard", "reverse"):
        # Migrate the old soft/hard-only bool (pre-4-way-style settings.json).
        _pulse_style = "hard" if settings.get("pulse_hard_enabled") else "medium"
    engine.pulse_style = _pulse_style
    _pulse_rate = settings.get("pulse_rate")
    if _pulse_rate not in (0.5, 1, 2, 4):
        _pulse_rate = 1
    engine.pulse_rate = _pulse_rate

    if bool(settings.get("auto_on", False)):
        engine.set_auto(True)
        print("[auto] Restoring Auto Scene")

    if args.sim:
        # Before the discovery/adopt machinery below, so it never races the sim map.
        try:
            engine.sim_devices(args.sim, args.sim_wire)
            # A simulated rig has no mixer, so give it a fake one. Without this every mic-light
            # meter, threshold and gate is dead in --sim and none of the feature is testable
            # away from the rig room.
            engine.audio_tempo.sim_desk_enable()
        except (ValueError, TypeError) as e:
            print(f"[Sim] bad --sim spec {args.sim!r}: {e}")
    # After the map (and --sim) exist, so the workers start with the real slot table and the
    # right wire mode in their first config rather than adopting them a push later.
    # Resolve --strip-workers to a number. Done here rather than at parse time because 'auto'
    # reads the saved map, and `settings` above is that same load — no second disk read, and no
    # chance of the two disagreeing.
    _sw = str(args.strip_workers).strip().lower()
    if _sw == "auto":
        args.strip_workers, _zones = _auto_worker_count(settings)
        print("[Strips] auto: %d zone(s) in the saved map -> %d worker(s)"
              % (_zones, args.strip_workers))
    else:
        try:
            args.strip_workers = int(_sw)
        except ValueError:
            # Never fail to boot over a launcher typo — the show matters more than the flag.
            print("[Strips] bad --strip-workers %r — staying on the in-process path" % _sw)
            args.strip_workers = 0
    if args.strip_workers > 0:
        # The runtime guard in _strip_worker_watchdog cannot help here: it protects workers that
        # are already running, and startup is when the box is at its most crowded (discovery,
        # the audio child coming up, and — if a previous instance was killed rather than exited
        # — possibly its orphans). The live w1 attempt died in exactly this window. So check the
        # room BEFORE spawning, and come up on the in-process path if it isn't there.
        _head_mb = _spawn_headroom_mb()
        _need_mb = STRIP_WORKER_MEM_FLOOR_MB + STRIP_WORKER_MEM_PER_PROC_MB * args.strip_workers
        if _head_mb is not None and _head_mb < _need_mb:
            print("[Strips] only %.1fMB headroom, need %.1fMB for %d worker(s) — staying on "
                  "the in-process flush loop" % (_head_mb, _need_mb, args.strip_workers))
            _crash_log("strip workers not started: %.1fMB headroom < %.1fMB needed"
                       % (_head_mb, _need_mb))
            args.strip_workers = 0
    if args.strip_workers > 0:
        try:
            engine._strip_workers_start(args.strip_workers)
        except Exception as _e:
            # Falling back to the in-process flush loop is always safe — it never stopped
            # existing — and is strictly better than not coming up at all.
            print(f"[Strips] worker start failed ({_e!r}) — staying on the in-process path")
            engine._strip_bus = None
    if not args.sim and not args.bulbs:
        def _attempt_connect():
            """Scan the LAN and, if any bulbs answer, build the real driver from the
            saved map (or adopt the discovered set) and start the health monitor.
            Returns True once connected. Safe to call repeatedly — this is both the
            boot path and the background self-heal retry.

            Never during Simulate mode: the operator explicitly asked for a virtual stage
            with no real lights (simulate_mapping sets engine.real = None), and without this
            guard the background retry below would rediscover real bulbs on the LAN, overwrite
            the simulated light_map, mark real bulbs offline (the unwanted "X"s), and resize
            the virtual grid down to however many real bulbs are mapped — exactly the reported
            "30+ lights collapse to 4" bug."""
            # _sim_devices for the same reason: a simulated rig's 10.99.0.x devices will never
            # answer a scan, so rediscovery would overwrite the sim map mid-run. One of exactly
            # three places where "fake devices, real drivers" has to suppress something —
            # the other two are the health monitor and the strip watchdog, both of which do
            # live discovery against IPs that cannot reply. Everything else stays live.
            if engine._simulated or engine._sim_devices or engine._air is not None:
                return False
            # Unicast the saved map as well as broadcasting. A light that is KNOWN but cannot
            # hear a broadcast — anything across the bridge, on its own subnet — otherwise comes
            # back from the scan with no SKU at all, and an unknown SKU falls through to the
            # 1-segment bulb default. Caught 2026-09-10 driving the rig off-router: the bridged
            # 15-segment strip was typed as a single bulb and the stage rendered 45 segments
            # instead of 60, silently and with an empty `offline` list. The hint costs one UDP
            # packet per mapped IP and is how every other discovery call in this file already
            # probes known lights (see the strip watchdog at :9396, rescan at :16803).
            discovered = discover_govee(
                timeout=3.0, hint_ips=[ip for ip in saved_map if ip is not None])
            # Wired DMX pars on the saved map are there whether or not any wifi light answers:
            # they can't answer a scan, so a rig of only pars (or pars plus lights still
            # waking up) used to boot with no driver at all and the pars sat dark until a
            # fresh Map (2026-10-10). They connect on their own, never count as offline, and
            # never count toward the "more lights than the map" remap check.
            wired = [ip for ip in saved_map if ip is not None and is_dmx(ip)]
            if not discovered and not wired:
                return False
            mapped_ips = [ip for ip in saved_map if ip is not None and not is_dmx(ip)]
            # A lone bulb isn't a stage. Stay on the virtual 2×4 default until at least 2 real
            # lights are involved, so a single discoverable bulb can't collapse the whole stage
            # down to one dot. (Adopts normally — incl. remap/offline handling — once 2+ exist.)
            if max(len(mapped_ips), len(discovered)) + len(wired) < 2:
                return False
            if saved_map and len(discovered) > len(mapped_ips):
                engine.requires_remap = True
                engine.light_map = list(saved_map)
                engine.real = GoveeDriver(saved_map)
                engine.virtual.resize(len(saved_map))
                engine._resolve_seg_counts()
                print(f"[Govee] {len(discovered)} lights found but map has {len(mapped_ips)} — remap required.")
                engine.start_health_monitor()
                return True
            if saved_map:
                engine.light_map = list(saved_map)
                found_set = set(discovered)
                engine.offline_indices = {i for i, ip in enumerate(saved_map)
                                          if ip is not None and not is_dmx(ip)
                                          and ip not in found_set}
            else:
                engine.light_map = list(discovered)
            engine.real = GoveeDriver(engine.light_map)
            engine.virtual.resize(len(engine.light_map))
            engine._resolve_seg_counts()
            print(f"[Govee] Connected — {len(engine.light_map)} position(s) mapped.")
            engine.start_health_monitor()
            return True

        def _startup_sequence():
            print("\n[Govee] Scanning for bulbs on LAN (3s)...")
            if _attempt_connect():
                # Boot straight into Disco and stay there (also overrides the Govee firmware
                # power-on BRIGHT WHITE default on the newly-connected real bulbs).
                #
                # reason="user" (not "boot") and the manual-park stamp below: without these,
                # this first-ever scene was IMMUNE to Auto Dim — a totally silent room right
                # after boot would arm (indicator green) but never actually pull the stage to
                # Pulse, because nothing had ever bought this pick the same 10s manual-park
                # grace window a real button press gets, so nothing was scheduled to expire and
                # trigger the manual-hold arming check in _beat_pulse_loop. Explicit
                # user request 2026-08-24: boot's Disco should behave exactly like a manual
                # Disco press — arm immediately, then the ordinary 10s window plays out and
                # (if still quiet) pulls the stage into Pulse with the indicator going green,
                # same as pressing Disco by hand would.
                # Stamped BEFORE the switch, not after: _beat_pulse_loop runs on its own thread
                # from boot and could otherwise observe current=="disco" for a moment with the
                # park guard not yet in place (quiet_since may already be seconds old by the time
                # this runs), entering Pulse immediately instead of after the intended 10s window
                # — live-caught 2026-08-24, the very race this fix exists to close.
                engine._manual_park_at = time.time()
                engine.set_scene("disco", reason="user")
                return

            # No bulbs at boot. Do NOT give up to a permanent sim mode — after a
            # power-cycle/outage the bulbs are often still re-associating (Govee's
            # BLE→Wi-Fi handshake is slow), so the one-shot boot scan used to leave the
            # rig dark until someone manually restarted. Show the saved map in sim and
            # keep retrying; reconnect automatically the moment bulbs reappear.
            if len([ip for ip in saved_map if ip is not None]) >= 2:
                engine.light_map = list(saved_map)
                engine.virtual.resize(len(saved_map))
                print("[Govee] No bulbs found — sim mode with saved map; will keep retrying.")
            else:
                # No real rig (or just a stale single bulb) — keep the 2×4 sim default.
                engine.virtual.resize(args.lights)
                print(f"[Govee] No bulbs found — sim mode ({args.lights}-light default); will keep retrying.")

            def _retry_connect():
                t_start = time.monotonic()
                while engine.real is None:
                    fresh = time.monotonic() - t_start < BOOT_RETRY_FAST_FOR_S
                    time.sleep(BOOT_RETRY_FAST_S if fresh else BOOT_RETRY_SLOW_S)
                    if engine._mapping_active or engine._simulated or engine.real is not None:
                        continue   # calibration/Simulate owns the driver; or we connected meanwhile
                    try:
                        if _attempt_connect():
                            print("[Govee] Bulbs reappeared — reconnected automatically.")
                            # Push a frame to the now-real bulbs so they don't sit at the
                            # Govee firmware power-on BRIGHT WHITE. Resume the operator's
                            # scene, or fall back to Disco if still idle.
                            engine.set_scene(engine.current if engine.current and engine.current != "off" else "disco",
                                             reason="discovery-resume")
                            return
                    except Exception as e:
                        _crash_log(f"discovery retry error (continuing): {e!r}")
            threading.Thread(target=_retry_connect, daemon=True).start()

        threading.Thread(target=_startup_sequence, daemon=True).start()

    _kill_port(args.port)

    try:
        _s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        _s.connect(("8.8.8.8", 80))
        lan_ip = _s.getsockname()[0]
        _s.close()
    except OSError:
        lan_ip = "127.0.0.1"
    hostname = socket.gethostname()
    lan_url  = f"http://{lan_ip}:{args.port}"
    mdns_url = f"http://{hostname}.local:{args.port}"
    print(f"\nStage Lighting  [{mode}]")
    print(f"  LAN:   {lan_url}")
    print(f"  mDNS:  {mdns_url}  ← use this on iPad\n")
    # A test/prototype run (--sim, or STAGE_NO_BROWSER=1) never opens a browser tab: every start used to pop a new
    # Chrome window, dozens in a testing session. Drive it with headless tests or open the printed URL by hand.
    # Nor does one started by another program: only a person at a terminal ("still opening stage lighting in safari a
    # lot", 2026-12-27).
    if webbrowser and not args.sim and not os.environ.get("STAGE_NO_BROWSER") and sys.stdout and sys.stdout.isatty():
        threading.Timer(0.5, lambda: webbrowser.open(lan_url)).start()

    # Sub-default GIL switch interval: with several compute threads (scene loop, strip
    # flush, HTTP) a woken sleeper measurably waited 100-500ms for the GIL (seen as both
    # audio-clock skew spikes and retired scene threads outliving their 0.5s join). 2ms
    # costs a little raw throughput but bounds those wakeups ~2.5x tighter.
    sys.setswitchinterval(0.002)
    handler = make_handler(engine, virtual, tap)
    for _attempt in range(10):
        try:
            server = ThreadingHTTPServerImpl(("", args.port), handler)
            break
        except OSError:
            if _attempt == 9:
                raise
            time.sleep(0.5)
    server.serve_forever()


