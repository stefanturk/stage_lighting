# ── Self-supervision & crash instrumentation ───────────────────────────────────
# A dead lighting server means the lights page returns 502 mid-show. Two safeguards:
#   1) procd must never permanently give up respawning us (init.d retry=0). We
#      patch the live init script so this lands without re-running setup.sh / SSH.
#   2) when the process *does* die, record WHY (traceback, or kernel OOM-kill) so
#      the next start can surface it on /state — diagnosable remotely, no SSH.

CRASH_LOG   = Path(__file__).parent / "crash.log"
INIT_SCRIPT = "/etc/init.d/stage_lighting"
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ")
_LAST_EXIT = {"ts": None, "reason": None, "detail": None, "oom": False, "restarts": 0,
              "down_s": None}
# The log is an operational record, not an archive. Left unbounded it reached 2.3MB / 20945
# lines in two weeks, and _refresh_last_exit() re-read and re-parsed ALL of it on every single
# write — including the audio watchdog's write on every respawn, which is to say once every two
# seconds during an OOM spiral, allocating the whole file each time at the exact moment the box
# had no memory. Rotate it, and never read more than the tail.
CRASH_LOG_MAX_B  = 256 * 1024
CRASH_LOG_TAIL_B = 96 * 1024
# "restarts" answers "is this thing flapping *now*". Counted over all time it only ever grows
# and is dominated by ordinary deploys, so it can never answer that.
CRASH_RESTART_WINDOW_S = 24 * 3600.0

def _on_router():
    """True only on the OpenWrt router (root + procd init present). Everything
    that touches /etc or the kernel log no-ops on the dev Mac."""
    try:
        return sys.platform != "darwin" and os.geteuid() == 0 and os.path.isdir("/etc/init.d")
    except (AttributeError, OSError):
        return False

def _mem_available_kb():
    """/proc/meminfo's MemAvailable (kernel's own free+reclaimable estimate — a better OOM-risk
    signal than raw MemFree, same number `free` shows as available). Added after finding this
    router's OOM-killer had been firing across restarts with no way to see memory pressure over
    HTTP — only via SSH, which is exactly what stops responding under the load we're trying to
    diagnose. Returns None if unreadable (non-Linux dev machine, permissions)."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None

def _swap_free_kb():
    """/proc/meminfo's SwapFree. Zero on a box with no swap, None if unreadable.

    Added 2026-09-09 when zram was enabled on the router (48MB, lz4). Everything memory-related
    in this file was written for a SWAPLESS box and several comments say so explicitly — this is
    the one number that changes that assumption, so it is read separately rather than folded
    into MemAvailable, which deliberately does not count it."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("SwapFree:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None

def _spawn_headroom_mb():
    """Memory available to start a strip worker into, in MB, or None if /proc is unreadable.

    MemAvailable plus a DISCOUNTED, CAPPED credit for free swap. Both qualifiers matter:

    Discounted, because swap is not RAM. A page that lands in zram costs a decompress the next
    time it is touched, and the 40Hz flush loop cannot pay that on hot state. What free swap
    genuinely buys is protection against the box *dying* — the OOM killer has somewhere to go —
    which is precisely the risk this check exists to manage. Frame rate is the runtime guard's
    problem, not this one's.

    Capped, so that swap can cover the workers' own cost but never stand in for the base floor.
    A box at 3MB MemAvailable is thrashing no matter how much zram is free, and must still be
    refused; without the cap, 46MB of free swap would wave it through.

    Before this existed the check read a healthy rig at ~15MB available as unable to afford two
    workers (it wants 16MB), and fell back to the in-process flush loop at ~20Hz — slower than
    the single worker it was replacing. Measured 2026-09-09: w2 holds 39-40Hz where w1 holds
    31-39 and w3 only manages 14-24."""
    mem_kb = _mem_available_kb()
    if mem_kb is None:
        return None
    mem_mb = mem_kb / 1024.0
    swap_kb = _swap_free_kb() or 0
    credit = min(swap_kb / 1024.0 * STRIP_WORKER_SWAP_CREDIT_FRAC,
                 STRIP_WORKER_SWAP_CREDIT_MAX_MB)
    return mem_mb + credit

def _reap_orphaned_instance(quiet=False):
    """Kill leftovers from a PREVIOUS instance before this one starts, and say what was killed.

    THE BUG THIS FIXES, observed live 2026-09-10: SIGKILL the main process (or let it segfault,
    or let the OOM killer take it) and its AUDIO CAPTURE CHILD is not killed with it — it is
    re-parented to init and keeps running, still holding /dev/dsp. OSS capture devices are
    EXCLUSIVE-OPEN, so the freshly started instance can never open the microphone. Measured: the
    restarted rig reported audio_level_raw 0 and audio_capture_busy_pct 0.0 — stone deaf, with
    no beat detection at all — while `audio_no_signal` cheerfully read False and nothing in the
    telemetry flagged it. Killing the orphan by hand restored audio within seconds.

    That path is no longer exotic: /deploy exits and lets procd start a fresh process, and procd
    respawns after a crash, so "the main process died abruptly and something restarted it" is now
    the NORMAL recovery route rather than a rarity. A deliberate restart is unaffected — it calls
    _terminate_own_children first, which is still the right thing and still runs.

    Orphans are identified as: a process whose cmdline mentions THIS install directory, that is
    not us, and whose parent is init (ppid 1). The ppid test is what makes this safe — an orphan
    is re-parented to init by definition, whereas anything a human launched from a shell is not.
    Strip workers are reaped for the same reason: an orphan keeps streaming to strips this
    instance also owns, which reads as "the strip glitches after a restart" with nothing in any
    log.

    Note the deliberate consequence for two live instances: the NEWER one wins, because it is the
    one running this. That is the desired resolution — two instances fighting over port 9000 and
    the lights is strictly worse than either alone, and it is exactly the state the procd/watchdog
    race produced on 2026-09-10."""
    me = os.getpid()
    here = os.path.dirname(os.path.abspath(__file__))
    killed = []
    try:
        pids = [d for d in os.listdir("/proc") if d.isdigit()]
    except OSError:
        return killed                      # not Linux, or no /proc — nothing to do
    for d in pids:
        pid = int(d)
        if pid == me:
            continue
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
            if here not in cmd:
                continue
            with open("/proc/%d/stat" % pid) as f:
                ppid = int(f.read().split(") ")[-1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if ppid != 1:
            continue                       # not an orphan — a shell's child, or our own
        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except OSError:
            pass
    if killed and not quiet:
        _crash_log("reaped %d orphan(s) from a previous instance: %s"
                   % (len(killed), ",".join(str(k) for k in killed)))
    return killed


def _stage_lighting_process_count():
    """(main_processes, strip_workers, zombies) actually running, counted from /proc.

    main_processes should be exactly 2 once fully started (this process + its one audio-capture
    child). A count of 3+ is the direct, HTTP-visible signature of the start()/_watchdog() race
    that used to double-spawn the audio capture child on every boot (see AudioTempoDetector.
    start(), [[audio-capture-double-spawn-race-fixed]] — already fixed).

    strip_workers is counted separately because a spawned worker's cmdline is strip_worker.py,
    NOT stage_lighting.py — so it was invisible here, and /state reported a flat 2 with a
    perfectly healthy worker running. That matters because "check the process count after a
    restart" is the standing way to confirm a deploy came up clean, and it was silently unable to
    see a third of what is running.

    NOT cheap on this router despite the old assumption here: listing /proc and opening every
    PID's cmdline measured ~180-320ms live (once 1044ms) — the same category of mistake as
    StripDriver's old "iwinfo is local/free" comment. Called from SceneEngine._signal_monitor at
    its own slow cadence and cached; /state reads the cache instead of calling this inline."""
    n = w = z = 0
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as f:
                    cmd = f.read()
            except OSError:
                continue
            if not cmd:
                # An empty cmdline is a process with no image left — our own unreaped children
                # are the ones that matter here. Zombies were completely invisible until the
                # 2026-09-08 freeze, where 5 of them were the clearest single symptom on a box
                # whose parent had gone from 18MB to 44MB. Counted so it never has to be found
                # by hand over ssh again. See AudioTempoDetector._watchdog for the leak itself.
                try:
                    with open(f"/proc/{entry}/stat", "rb") as f:
                        if b") Z" in f.read(200):
                            z += 1
                except OSError:
                    pass
                continue
            if b"strip_worker.py" in cmd:
                w += 1
            elif b"stage_lighting.py" in cmd:
                n += 1
    except OSError:
        return None, None, None
    return n, w, z


def _crash_log(line):
    """Append a timestamped record to the crash log; never raises. A record's
    first line carries the timestamp; embedded newlines (tracebacks) do not."""
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            if CRASH_LOG.stat().st_size > CRASH_LOG_MAX_B:
                # Keep exactly one generation: enough to look back at what led up to a crash,
                # bounded enough that a flapping service can't fill /overlay.
                os.replace(str(CRASH_LOG), str(CRASH_LOG) + ".1")
        except OSError:
            pass
        with open(CRASH_LOG, "a") as f:
            f.write(f"{ts} {line}\n")
    except OSError:
        pass
    _refresh_last_exit()

def _refresh_last_exit():
    """Parse the crash log into the cached /state.last_exit summary. Called only
    when something is logged (not on every poll), so it's cheap."""
    try:
        # Tail only. This runs on EVERY _crash_log() write, so it must cost the same whether the
        # log is 2KB or 2MB — see CRASH_LOG_TAIL_B. A tail can start mid-record; the leading
        # fragment is dropped below by requiring a timestamp to open a record.
        with open(CRASH_LOG, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - CRASH_LOG_TAIL_B))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return
    records, cur = [], None
    for ln in text.splitlines():
        if _TS_RE.match(ln):
            if cur is not None:
                records.append(cur)
            cur = ln
        elif cur is not None:
            cur += "\n" + ln
    if cur is not None:
        records.append(cur)

    now = time.time()
    def _age(r):
        """Seconds since a record was written, or None if its stamp won't parse."""
        try:
            return now - time.mktime(time.strptime(r[:19], "%Y-%m-%d %H:%M:%S"))
        except (ValueError, OverflowError):
            return None

    # Only restarts inside the window: a start a month ago says nothing about right now, and
    # counting it made the figure grow forever and read as a crash loop that wasn't happening.
    _LAST_EXIT["restarts"] = sum(
        1 for r in records
        if r[20:].startswith("STARTED")
        and (_age(r) is None or _age(r) <= CRASH_RESTART_WINDOW_S))
    _LAST_EXIT.update({"ts": None, "reason": None, "detail": None, "oom": False,
                       "down_s": None})
    # Only genuine failures count — STARTED and informational records (e.g. the
    # init.d patch note) must never mask the real last crash.
    FAIL = ("EXIT", "THREAD-DEATH", "OOM")
    # ...and only failures belonging to THIS session or the one right before it. A clean
    # shutdown writes no record, so an unscoped backwards scan latches onto the last crash
    # ever recorded and reports it as "prior exit" forever after: the live rig spent nine days
    # and dozens of restarts insisting its previous session had died of a traceback from
    # 2026-08-31. The second-most-recent STARTED is the boundary — anything at or after it
    # ended either the previous session or this one.
    starts = [i for i, r in enumerate(records) if r[20:].startswith("STARTED")]
    boundary = starts[-2] if len(starts) >= 2 else -1
    # How long the rig was off between the previous session and this one, for the BOOT line
    # ("off for 18s"). Only when the record right before this STARTED is the previous session
    # actually ENDING — a restart request or a crash. A power cut or SIGKILL writes nothing, so
    # the record before it could be hours older than the death and the gap would be a lie.
    if starts and starts[-1] > 0:
        prev = records[starts[-1] - 1][20:]
        if "exiting for supervisor restart" in prev or prev.startswith(FAIL):
            try:
                t_end = time.mktime(time.strptime(records[starts[-1] - 1][:19],
                                                  "%Y-%m-%d %H:%M:%S"))
                t_start = time.mktime(time.strptime(records[starts[-1]][:19],
                                                    "%Y-%m-%d %H:%M:%S"))
                _LAST_EXIT["down_s"] = max(0.0, t_start - t_end)
            except (ValueError, OverflowError):
                pass
    for i in range(len(records) - 1, boundary, -1):    # most recent qualifying failure wins
        r = records[i]
        body = r[20:]
        if not body.startswith(FAIL):
            continue
        _LAST_EXIT["ts"]     = r[:19]
        _LAST_EXIT["oom"]    = body.startswith("OOM")
        _LAST_EXIT["reason"] = body.split("\n", 1)[0][:200]
        _LAST_EXIT["detail"] = "\n".join(r.splitlines()[-12:])[-1200:]
        break

def _read_recent_oom():
    """Look for a recent kernel OOM-kill of our python process. An OOM SIGKILL
    leaves no Python traceback, so this is the only way to confirm it. Router-only.
    Decodes with errors='replace' — kernel logs carry non-UTF-8 bytes — and never
    raises, so a diagnostic can never take down the server it's diagnosing."""
    if not _on_router():
        return None
    for cmd in (["logread"], ["dmesg"]):
        try:
            out = subprocess.check_output(cmd, text=True, errors="replace",
                                          stderr=subprocess.DEVNULL, timeout=5)
            hits = [ln for ln in out.splitlines()
                    if "Out of memory" in ln
                    or ("Killed process" in ln and "python" in ln.lower())]
            if hits:
                return hits[-1].strip()[:300]
        except Exception:
            continue
    return None

def _install_crash_hooks():
    """Capture fatal exceptions to the crash log. Daemon-thread deaths are
    otherwise completely silent, which hides slow failures that precede a crash."""
    import traceback as _tb
    _prev = sys.excepthook
    def _sys_hook(et, ev, tb):
        if et is not KeyboardInterrupt:
            _crash_log("EXIT main-thread exception\n"
                       + "".join(_tb.format_exception(et, ev, tb)).rstrip())
        _prev(et, ev, tb)
    sys.excepthook = _sys_hook
    def _thread_hook(args):
        if args.exc_type not in (SystemExit, KeyboardInterrupt):
            _crash_log(f"THREAD-DEATH {args.thread.name}\n"
                       + "".join(_tb.format_exception(
                           args.exc_type, args.exc_value, args.exc_traceback)).rstrip())
    try:
        threading.excepthook = _thread_hook   # Python 3.8+
    except (AttributeError, TypeError):
        pass

WATCHDOG_SCRIPT = "/root/stage_lighting/watchdog.sh"
WATCHDOG_CRON = "/etc/crontabs/root"


def _ensure_supervision():
    """Keep the one-minute watchdog cron installed. No-op off-router.

    THIS USED TO PATCH THE INIT SCRIPT to set procd's respawn retry to 0, believing that meant
    "never give up". Measured 2026-09-09: it means the opposite on this router, and in fact
    procd does not implement respawn here AT ALL -- SIGKILL the main pid and the instance goes
    {"running": false} and stays there, with no respawn key in the ubus dump at retry 0, 100 or
    literal values. So the old code was, at best, writing a setting nothing reads, and at worst
    re-introducing the exact value that guarantees a dead rig. It is gone.

    What replaces it is maintenance of the thing that does work: init.d/watchdog.sh on a cron.
    That matters because this router has been fully wiped by a firmware update before, and the
    recovery checklist is easy to complete without noticing the rig no longer restarts itself.
    Only the cron LINE is written here -- the script itself ships in the repo, and if it is
    missing that is said out loud rather than silently reconstructed from a second copy that
    could drift from the first."""
    if not _on_router():
        return
    try:
        if not os.path.exists(WATCHDOG_SCRIPT):
            _crash_log("SUPERVISION: %s missing — nothing will restart this process if it "
                       "dies (procd does not respawn on this router)" % WATCHDOG_SCRIPT)
            return
        try:
            with open(WATCHDOG_CRON) as f:
                crontab = f.read()
        except OSError:
            crontab = ""
        if WATCHDOG_SCRIPT in crontab:
            return
        with open(WATCHDOG_CRON, "w") as f:
            f.write(crontab.rstrip("\n") + ("\n" if crontab.strip() else "")
                    + "* * * * * %s\n" % WATCHDOG_SCRIPT)
        _crash_log("SUPERVISION: installed watchdog cron (was absent)")
    except OSError as e:
        _crash_log("SUPERVISION: could not install watchdog cron: %s" % e)

def record_startup():
    """Note this start, then scan for prior-death OOM evidence OFF the critical
    path. The OOM scan shells out to logread/dmesg (slow, and historically the
    one place that could raise) — never let it delay or break the HTTP bind."""
    _crash_log(f"STARTED pid={os.getpid()}")
    def _scan():
        try:
            oom = _read_recent_oom()
            if oom:
                _crash_log(f"OOM prior-death? {oom}")
        except Exception:
            pass
    threading.Thread(target=_scan, daemon=True).start()


# ── Secrets (gitignored, must exist identically on both the router and the Mac —
# the router has been fully wiped before, so this file's the recovery artifact,
# not something regenerated) ────────────────────────────────────────────────────

SECRETS_PATH = Path(__file__).parent / "secrets.local.json"

def _load_secrets():
    try:
        return json.loads(SECRETS_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {}

_SECRETS = _load_secrets()
# Gates /deploy (arbitrary-code-push) and /diag (info leak) — the only two routes
# the live iPad UI never calls, so gating them can't brick control mid-event.
# Missing token = fail closed (both routes 401) rather than fail open.
DEPLOY_AUTH_TOKEN = _SECRETS.get("deploy_auth_token", "")

def _check_deploy_auth(handler):
    if not DEPLOY_AUTH_TOKEN:
        return False
    token = handler.headers.get("X-Auth-Token", "")
    if not token:
        m = re.search(r"[?&]key=([^&]+)", handler.path)
        token = m.group(1) if m else ""
    return hmac.compare_digest(token, DEPLOY_AUTH_TOKEN)


# ── Settings Persistence ───────────────────────────────────────────────────────

SETTINGS_PATH = Path(__file__).parent / "settings.json"

# Serializes every read-modify-write of settings.json so concurrent savers
# (light_map vs. presets) can't clobber each other's keys.
_settings_write_lock = threading.Lock()
_presets_timer = None
_presets_timer_lock = threading.Lock()

def load_settings():
    """Load persisted light_map from disk."""
    try:
        return json.loads(SETTINGS_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

def _write_settings_durably(data):
    """Persist settings so they survive a HARD power-cut, not just a graceful restart.

    A plain write_text() leaves the data in the router's page cache; on a power yank
    (e.g. cycling the modem/power strip) the unflushed write is lost and the bulbs come
    back with default speeds/drifts — even though a graceful os.execv restart kept them.
    Fix: write a temp file, fsync it, atomically rename over the real file, then fsync
    the directory so the rename itself is durable on flash."""
    tmp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
    with open(tmp, "w") as f:
        f.write(json.dumps(data, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, SETTINGS_PATH)
    dfd = os.open(str(SETTINGS_PATH.parent), os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)

def save_settings(light_map):
    """Persist light_map to disk, preserving other settings keys."""
    # The air load test appends fake strips to the live map; they are session-only and always
    # the tail, so dropping them leaves the real map's indices exactly as they are.
    light_map = [ip for ip in light_map if ip is None or ip not in sw._AIR_IPS]
    def _write():
        try:
            with _settings_write_lock:
                try:
                    data = json.loads(SETTINGS_PATH.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                data['light_map'] = light_map
                _write_settings_durably(data)
        except OSError as e:
            print(f"[settings] Save failed: {e}")
    threading.Thread(target=_write, daemon=True).start()

def save_presets(scene_speeds, scene_drifts, delay=10.0):
    """Debounced persist of per-scene speed/drift presets. Rapid slider moves
    coalesce into a single write ~delay seconds after the last change, so the
    last value always wins and the mixer comes back with your tuned presets."""
    global _presets_timer
    speeds = dict(scene_speeds)
    drifts = dict(scene_drifts)

    def _write():
        try:
            with _settings_write_lock:
                try:
                    data = json.loads(SETTINGS_PATH.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                data['scene_speeds'] = speeds
                data['scene_drifts'] = drifts
                _write_settings_durably(data)
        except OSError as e:
            print(f"[settings] Preset save failed: {e}")

    with _presets_timer_lock:
        if _presets_timer is not None:
            _presets_timer.cancel()
        _presets_timer = threading.Timer(delay, _write)
        _presets_timer.daemon = True
        _presets_timer.start()

def save_brightness(bri_min_strip, bri_max_strip, bri_min_bulb, bri_max_bulb,
                    bri_min_dmx=0.0, bri_max_dmx=1.0, bri_min_head=0.0, bri_max_head=1.0,
                    bri_min_hex=0.0, bri_max_hex=1.0, bri_min_wheel=0.0, bri_max_wheel=1.0):
    """Persist both brightness windows (strip + bulb, split 2026-09) as top-level settings
    keys. Infrequent (a knob you set occasionally), so write straight through on a daemon
    thread — durable, same fsync path as the presets."""
    bmin_s, bmax_s = float(bri_min_strip), float(bri_max_strip)
    bmin_b, bmax_b = float(bri_min_bulb), float(bri_max_bulb)
    bmin_d, bmax_d = float(bri_min_dmx), float(bri_max_dmx)
    bmin_h, bmax_h = float(bri_min_head), float(bri_max_head)
    bmin_x, bmax_x = float(bri_min_hex), float(bri_max_hex)
    bmin_w, bmax_w = float(bri_min_wheel), float(bri_max_wheel)

    def _write():
        try:
            with _settings_write_lock:
                try:
                    data = json.loads(SETTINGS_PATH.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                data['bri_min_strip'] = bmin_s
                data['bri_max_strip'] = bmax_s
                data['bri_min_bulb'] = bmin_b
                data['bri_max_bulb'] = bmax_b
                data['bri_min_dmx'] = bmin_d
                data['bri_max_dmx'] = bmax_d
                data['bri_min_head'] = bmin_h
                data['bri_max_head'] = bmax_h
                data['bri_min_hex'] = bmin_x
                data['bri_max_hex'] = bmax_x
                data['bri_min_wheel'] = bmin_w
                data['bri_max_wheel'] = bmax_w
                # Legacy shared keys removed on write now that the two are independent — leaving
                # them would let a future downgrade/rollback read stale, pre-split values.
                data.pop('bri_min', None)
                data.pop('bri_max', None)
                _write_settings_durably(data)
        except OSError as e:
            print(f"[settings] Brightness save failed: {e}")
    threading.Thread(target=_write, daemon=True).start()


def mutate_settings(fn):
    """Locked, durable, SYNCHRONOUS read-modify-write of settings.json: `fn(data)` mutates the
    loaded dict in place. Use this (not a bare read + write_text) for any handler that edits the
    file and then acts on the result — it takes _settings_write_lock so a concurrent debounced
    save_presets/save_brightness can't clobber the keys we just merged, and it fsyncs so the edit
    survives a power-cut like every other saver."""
    with _settings_write_lock:
        try:
            data = json.loads(SETTINGS_PATH.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        fn(data)
        _write_settings_durably(data)


# Keys that older builds wrote but nothing reads any more. Pruned once at startup so the file
# describes exactly the state we actually keep — no fossils. Add to this list when a persisted
# feature is removed (send_hz died with the Send knob; sawtooth_on died when the sawtooth
# brightness envelope became unconditional).
DEAD_SETTINGS_KEYS = ("send_hz", "sawtooth_on")


def prune_dead_settings():
    """Drop DEAD_SETTINGS_KEYS from settings.json if present. Returns the list pruned."""
    found = [k for k in DEAD_SETTINGS_KEYS if k in load_settings()]
    if found:
        def _drop(data):
            for k in found:
                data.pop(k, None)
        mutate_settings(_drop)
    return found


def warmth_from_request(value):
    """One warmth number off the wire -> a 0..1 fraction.

    Accepts either convention the UI might send: a 0..1 float, or the 0..100 integer a plain
    range input produces. Copied deliberately from /brightness, which has the same ambiguity —
    1.0 is the boundary and is NOT rescaled, so "fully cool" survives the round trip."""
    value = float(value)
    if value > 1.0:
        value /= 100.0
    return max(0.0, min(1.0, value))


def load_white_warmth(settings):
    """The saved warmth knob position, clamped — or None when the file has never held one.

    None is a distinct answer from 0.0: it means "leave the engine's own default alone" rather
    than "fully warm", which is the difference between an untouched rig booting bright white and
    booting orange."""
    if "white_warmth" not in settings:
        return None
    try:
        return max(0.0, min(1.0, float(settings["white_warmth"])))
    except (TypeError, ValueError):
        return None


