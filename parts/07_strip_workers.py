# ── Strip output workers (multi-core) ─────────────────────────────────────────
# Why this exists: the lighting process is GIL-bound, so it can only ever use about ONE of
# the router's four cores. Measured on the live rig, it sits pinned near 110% of a core under
# every workload — scene render ~49%, strip flush ~27%, beat/Auto-Dim ~10% — and dropping the
# animation frame rate by 70% freed only 8%, because the remaining threads simply absorb the
# slack. The consequence is that the 40Hz strip flush actually achieves ~20Hz with ~11 late
# ticks/sec and stalls to 300-500ms. No amount of tuning inside one core fixes that.
#
# So the strip output pipeline moves OUT of the main process: N worker processes, each owning
# a shard of the strips, each with its own socket, doing the per-segment slew, the packet
# build and the send. The audio capture was moved out for exactly this reason already (see
# router-is-4-core-multiprocessing-plan) — this is the same trick applied to the other half.
#
# A worker is a SPAWNED subprocess running strip_worker.py, not a fork of this process, and
# that distinction is the entire second attempt at this feature. A fork looks free and is not:
# CPython refcounts every object it touches, so a forked worker private-copies the interpreter
# page by page and drifts from ~1MB toward ~28MB over minutes — live, two of them ran 35Hz for
# several minutes and then took the router to load average 47 with nothing having crashed.
# strip_worker.py imports no part of this file and measures 6.6MB, flat. Its header has the
# numbers, the bus layout, and why the control channel is a pipe.
#
# Everything here is inert unless workers are enabled; the original in-process
# _strip_flush_loop is kept intact and is still the default fallback, so this whole path can
# be turned off at runtime if it ever misbehaves during a set.

# --- Memory-pressure guard ---------------------------------------------------------------
# Death-counting alone is NOT enough to keep the workers safe on this box, and that is a
# measured result, not a precaution. Live with 2 workers the rig held ~35Hz for several
# minutes and then degraded into a starvation spiral — load average 47, /state dead, SSH
# unable to finish a banner exchange — with *nothing ever crashing*, so the death counter in
# _strip_worker_watchdog never so much as incremented. The box suffocates quietly.
#
# Two triggers, because the two observables fail in different orders. MemAvailable falling is
# the clean signal when a worker's copy-on-write pages diverge fast; but at 2 workers it sat
# around 8MB while the box was already thrashing, so memory alone would have missed it. Load
# average catches that case: it is a 1-minute average and therefore laggy, but the real
# failure took minutes, and load1 climbing past 12 on a 4-core router whose w0 idle is ~2.8 is
# unambiguous — nothing healthy does that.
#
# Both are deliberately set to fire while the box is still well enough to hand off cleanly.
# Standing the workers down costs frame rate; not standing them down costs the show.
STRIP_WORKER_MEM_FLOOR_MB = 6.0   # w0 idle measured ~13MB; healthy w2 measured ~8MB
STRIP_WORKER_LOAD_CEILING = 12.0  # w0 idle load1 ~2.8; the live failure reached 47
STRIP_WORKER_PRESSURE_TICKS = 5   # consecutive 2s watchdog checks, so ~10s of sustained bad
# What one worker actually costs the box, for the startup check below. The question this
# answers is "will we still be above the floor once it is running?", so it is the MARGINAL
# cost, not the worker's RSS.
#
# Measured on the router 2026-09-08 by holding one real worker open against a real bus:
# MemAvailable 15.1MB -> 11.6MB, so **3.5MB marginal**, while the worker itself reports 6.7MB
# RSS. The ~3.2MB gap is the python3 text it shares with the main process — real sharing, not
# the copy-on-write kind that breaks, because a spawned worker never writes to those pages.
# 5.0 is that measurement with room for its sockets and per-strip state.
#
# Sized so it does not block startup at the router's normal ~13-15MB available: an earlier,
# hand-picked 8.0 needed 14.0MB free and would have quietly refused to spawn on a healthy box,
# which is a worse failure than being slightly optimistic — the runtime guard is what catches
# the box going under, and this check only exists to avoid starting into a hole.
#
# Unlike the forked design's figure, this number does not move after startup. That was the
# whole problem: a fork genuinely only cost ~1MB at the moment it happened, which is why its
# check passed and the box died twenty minutes later.
STRIP_WORKER_MEM_PER_PROC_MB = 5.0

# How much free swap counts toward the startup check — see _spawn_headroom_mb for why it is
# discounted and capped rather than added straight on. The router carries 48MB of zram as of
# 2026-09-09; the cap is sized so swap can pay for the workers themselves and nothing more.
STRIP_WORKER_SWAP_CREDIT_FRAC   = 0.5
STRIP_WORKER_SWAP_CREDIT_MAX_MB = 8.0

# Where the shared frame mapping lives. /tmp is tmpfs on the router — RAM-backed, so this is
# never a flash write — and an ordinary file elsewhere, which works identically for the sim and
# the tests. The pid keeps two instances (a restart overlapping its predecessor) from adopting
# each other's frame data.
STRIP_BUS_DIR = "/tmp" if os.path.isdir("/tmp") else "."


def _strip_worker_launch(bus_path, wid, n):
    """Start one worker process. Module level, and taking everything explicitly, because it is
    called from two very different places: startup (no engine exists yet) and the engine's
    watchdog relaunch.

    stdin is the control channel — config, Beat Light wakes, and (by closing) the stop signal.
    stdout/stderr are deliberately left attached to ours so a worker's traceback lands in the
    service log like everything else.

    `-u` matters: without it a worker's output sits in a 4KB buffer and is lost when it is
    killed, which is exactly the moment the output was worth having."""
    p = subprocess.Popen(
        [sys.executable, "-u", str(Path(__file__).parent / "strip_worker.py"),
         bus_path, str(wid), str(n), str(CRASH_LOG)],
        stdin=subprocess.PIPE)
    # The parent must never block writing to a worker: a wedged worker that stops reading would
    # otherwise fill the pipe buffer and take the scene thread down with it. Non-blocking turns
    # that into a dropped message, which _strip_worker_cfg_push is built to retry.
    try:
        os.set_blocking(p.stdin.fileno(), False)
    except (AttributeError, OSError):
        pass
    return p


_STRIP_BUS_PREFIX = "stage_lighting_strip_bus."


def _sweep_stale_strip_buses():
    """Remove mapping files left by instances that are gone.

    _strip_workers_giveup unlinks ours on a clean stop, but the case that matters here is the
    unclean one: a SIGKILL or an OOM-kill runs no cleanup at all, and procd then respawns us.
    Each orphan is only ~38KB on tmpfs, so this is tidiness rather than a memory fix — but a
    router that crash-loops overnight would otherwise accumulate them with nothing ever
    reaping them, and a directory full of stale bus files is a confusing thing to walk into
    when diagnosing the next problem.

    Keyed on the pid in the name: if that process is gone, so is any claim on the file."""
    try:
        names = os.listdir(STRIP_BUS_DIR)
    except OSError:
        return
    for name in names:
        if not name.startswith(_STRIP_BUS_PREFIX):
            continue
        try:
            pid = int(name[len(_STRIP_BUS_PREFIX):])
        except ValueError:
            continue
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, 0)          # still running — not ours to remove
            continue
        except OSError as e:
            if e.errno == errno.EPERM:
                continue             # alive, just not ours
        try:
            os.unlink(os.path.join(STRIP_BUS_DIR, name))
        except OSError:
            pass


# ── How many workers this rig actually needs ────────────────────────────────────
# Measured on the Pi 2026-09-16 against a 50-rope sim (2100 zones), recipes on:
#
#     1 worker  -> flush_hz 18    (fails — the wire rate collapses)
#     2 workers -> flush_hz 40.0, scene_hz 40.0
#     4 workers -> flush_hz 40.0, scene_hz 40.0
#     6 workers -> flush_hz 40.0, scene_hz 40.0
#
# So the worker count is a FLOOR, not a curve. Below two the wire starves; above two nothing
# further is bought, because with recipes on the workers are send-bound and the sends are not
# what saturates. That is why this scales so gently, and why the cap is 4 rather than
# STRIP_MAX_WORKERS: past the core count more processes are measurably WORSE (w3 lost to w2 on
# the 4-core router, 2026-09-09 — main is GIL-bound to about one core no matter what, so
# main + workers + the audio child simply oversubscribe the box).
#
# What the scaling is for is headroom, not throughput: each worker owns `slot %% n_workers`, so
# one worker's share of the per-segment slew and packet build grows linearly with rope count,
# and a box slower than this Pi will hit its floor earlier than this one did.
STRIP_WORKER_MIN = 2
STRIP_WORKER_MAX = 4
STRIP_ZONES_PER_WORKER = 1000


def _auto_worker_count(settings=None):
    """Worker count for the saved light map: one per STRIP_ZONES_PER_WORKER zones, clamped to
    [STRIP_WORKER_MIN, STRIP_WORKER_MAX]. Returns (n_workers, zones_counted).

    Deliberately reads the SAVED map rather than asking the engine: this runs at spawn time,
    which is before discovery, so _resolve_seg_counts has not run yet and _seg_counts is empty.
    The sources used here are the same persisted ones that method falls back to when a light
    sleeps through a scan (device_id_map -> id_skus -> sku_segments), and that is exactly the
    situation this has to survive — a whole rig powering on at once, half of it not yet awake.

    Consequences of being wrong are small in both directions, which is why an estimate is
    acceptable: too few workers and the count is still at least the floor that measured fine at
    50 ropes; too many and the cost is ~5MB of RSS and an idle process. A rig whose map has
    never been built counts zero zones and gets STRIP_WORKER_MIN — what the service asked for
    by hand before this existed."""
    s = settings if settings is not None else load_settings()
    ids = s.get("device_id_map", {}) or {}
    id_skus = s.get("id_skus", {}) or {}
    ip_skus = s.get("ip_skus", {}) or {}
    # device_segments() is NOT used here on purpose: it resolves against load_settings(), i.e.
    # whatever is on disk, and would silently ignore the dict we were handed. That difference is
    # invisible on the rig (the dict IS the disk copy) and wrong everywhere else — a test, a
    # second install, or any caller passing a hypothetical map. Same precedence, same clamp.
    learned = s.get("sku_segments", {}) or {}
    zones = 0
    for idx, ip in enumerate(s.get("light_map", []) or []):
        if not ip:
            continue
        sku = id_skus.get(ids.get(str(idx), ""), "") or ip_skus.get(ip, "")
        # A bulb is one zone and still costs a send, so it counts. An unknown SKU resolves to 1,
        # which is the safe direction: this can only ever UNDER-count, and under-counting lands
        # on STRIP_WORKER_MIN, which is the configuration that measured fine at 50 ropes.
        try:
            n_seg = int(learned.get(sku, SKU_SEGMENTS.get(sku, 1))) if sku else 1
        except (TypeError, ValueError):
            n_seg = 1
        zones += max(SEG_MIN, min(SEG_MAX, n_seg))
    n = -(-zones // STRIP_ZONES_PER_WORKER)      # integer ceil
    return max(STRIP_WORKER_MIN, min(STRIP_WORKER_MAX, n)), zones


def _strip_workers_spawn(n):
    """Spawn N strip workers and return the bundle the engine adopts. None if n <= 0.

    Nothing here needs the engine — a worker's entire input is the shared mapping plus its
    control pipe — so this can run at whatever point in startup is cheapest."""
    if n <= 0:
        return None
    n = min(n, STRIP_MAX_WORKERS)
    _sweep_stale_strip_buses()
    bus_path = os.path.join(STRIP_BUS_DIR, "stage_lighting_strip_bus.%d" % os.getpid())
    bus = StripBus(bus_path, create=True)
    procs, born = [], []
    for wid in range(n):
        procs.append(_strip_worker_launch(bus_path, wid, n))
        born.append(time.monotonic())
    return dict(bus=bus, n=n, procs=procs, born=born)


