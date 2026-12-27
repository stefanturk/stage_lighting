# ── Session metrics ───────────────────────────────────────────────────────────
# A memory-only, fixed-size record of how this session has been running: one numeric sample
# per second plus discrete events (audio drops, stalls, slow scene switches, user actions),
# served to the UI's Health panel by GET /metrics. Reset on every restart by design — this
# answers "what broke during tonight's set", not "what happened last week".
#
# THIS CODE NEVER TOUCHES FLASH, and _tm_event deliberately has no disk code path at all —
# not even a to_disk=False call into _diag_record. That is not paranoia: temporary
# instrumentation that called _diag_record() at ~4Hz WITH its default to_disk=True once drove
# this router's load average to 23 and wedged the HTTP server in D-state I/O wait, and the fix
# could not be pushed over HTTP because /deploy was part of what had stopped answering
# (recovery needed SSH scp). A future edit can flip a default back; it cannot invent a code
# path that was never written. Keep it that way.
#
# It also keeps its own lock. _DIAG_LOCK is taken by _diag_tx on EVERY outbound packet, so
# sharing it would put telemetry bookkeeping behind the hottest lock in the program.
TM_SAMPLE_S = 1.0                 # audio backlog/shed move on ~1s timescales; finer buys nothing
TM_WINDOW_S = 6 * 3600            # default ring depth (see _metrics_init for the 12h upgrade)
TM_WINDOW_S_MAX = 12 * 3600
TM_WINDOW_MEM_KB = 40_000         # MemAvailable needed before taking the full 12h window
TM_EVENTS_MAX = 2000
TM_EVENT_GAP_S = 1.0              # default min gap between same-kind events (storms collapse)
TM_MAX_POINTS = 2000              # server-side decimation ceiling for a full history dump

# Series names, in payload order. All are already-computed numbers; this is plumbing, not
# new measurement — except frame_late_*/late_ms_max, see _PACE below.
TM_SERIES = (
    "cpu_load1", "proc_cpu_pct", "mem_avail_mb", "audio_backlog_s", "audio_shed_rate", "audio_skew",
    "audio_capture_busy", "audio_level", "frame_late_flush", "frame_late_pulse",
    "frame_late_scene", "late_ms_max", "tx_pps", "strip_fps", "flush_hz", "threads", "http_reqs",
    "state_build_ms", "state_cpu_ms", "state_json_ms", "scene_switch_ms", "sample_slip_ms",
    "scene_hz",
    # Worst gap this sample between a beat-grid boundary and the frame that acted on it. The
    # scene-side companion to Beat Light's pulse_off_ms; see SceneEngine._beat_edge.
    "scene_beat_off_ms",
    # Frame-phase accounting (see _PHASE). scene_body_ms is the mean wall cost of one scene
    # frame EXCLUDING its pacing sleep — the "is the frame too expensive" number, against a
    # 25ms budget at 40Hz. seg_dedupe_pct is the share of segment writes a scene offered that
    # were already showing that exact colour, i.e. how much of the output path a scene is
    # spending on repainting what is already there.
    #
    # There was a strip_lock_ms series here for one afternoon, reporting time blocked on
    # _strip_lock. It is gone because it did its job: the answer was zero, measured, and a
    # series that can only ever report zero is the latched-telemetry bug this codebase has
    # already been bitten by twice (see _refresh_last_exit, the strip re-arm watchdog).
    "scene_body_ms", "seg_dedupe_pct",
    # Per-loop CPU, as a percent of one core. These are what turn "the process is at 112%"
    # into "and here is the loop responsible".
    "cpu_flush", "cpu_workers", "cpu_scene", "cpu_pulse", "cpu_roll",
    # The rest of the main process. Added 2026-09-09 after the scene loop was measured taking
    # 446ms of wall clock per frame while receiving only 40.6% of one core — proc_cpu_pct said
    # 117%, and scene+pulse+roll accounted for barely half of it. Everything the main process
    # burns that ISN'T the render competes with the render for the same GIL, so "who else is
    # running" is a first-class number here, not housekeeping.
    "cpu_metrics", "cpu_diagwrite", "cpu_drift", "cpu_wkwatch", "cpu_stripwatch",
    "cpu_bulbdelay", "cpu_idlereassert", "cpu_pulsedelay", "cpu_auto", "cpu_tapchase",
    "cpu_sigmon", "cpu_diagsample", "cpu_monitor", "cpu_http",
    # proc_cpu_pct minus every attributed bucket: what is still unaccounted for. A residual
    # series is the only guard against an attribution table that quietly stops adding up.
    "cpu_unattributed",
    # ── The air, not the box (2026-09-16; see _RADIO) ────────────────────────────
    # tx_blocked_pps is a RATE and zero at rest. The probe series are HELD between probes (the
    # strip watchdog's is every 1.5s, the health monitor's every 30s, against a 1Hz ring), so
    # probe_age_s ships with them and says how old the reading is. Read a high probe_age_s as
    # "no fresh answer", never as "healthy": both probes stand down while mapping and in --sim.
    # probe_n is how many lights the reading covers — without it a miss PERCENTAGE is unreadable.
    "tx_blocked_pps", "probe_ms", "probe_ms_max", "probe_miss_pct", "probe_age_s", "probe_n",
    # The bridge to the house wifi (see bridge_verdict). HELD between 30s polls; -1 before the
    # first one, and when that poll had no answer to time.
    "bridge_rtt_ms", "bridge_loss_pct",
    # The tempo the lights followed (TapTempo.bpm: the ear's estimate under Auto Tap, the tapped
    # tempo otherwise). The Health panel's BPM tile draws it to show how steady a night was.
    "bpm",
    # Frames/s the wired DMX cable actually took (DmxOutput.rate); 0 with no DMX set up.
    "dmx_hz",
)
# Series where a decimation bucket must report its MAX, not its mean: these are spike
# detectors, and averaging a 400ms stall across a 20-sample bucket erases the thing we
# built the panel to find.
TM_SERIES_MAX = frozenset((
    "audio_shed_rate", "frame_late_flush", "frame_late_pulse", "frame_late_scene",
    "late_ms_max", "state_build_ms", "state_cpu_ms", "state_json_ms", "scene_switch_ms",
    "sample_slip_ms",
    # A spike detector: the complaint is that the error VARIES, so a decimation bucket that
    # averaged a 300ms miss across 20 samples would erase the thing the series exists to find.
    "scene_beat_off_ms",
    # The worst round-trip within one probe. Averaging that across a decimation bucket would
    # erase the single slow reply that says the air was busy — which is the whole point.
    "probe_ms_max",
))

# Diag kinds from the audio capture CHILD that belong on the timeline, and their severity.
# Everything else the child emits stays in _DIAG_RING only — this panel is for "what broke",
# not for the full DSP trace.
_TM_AUDIO_EVENT_KINDS = {
    "AUDIO-DROP": 3, "AUDIO-LAG": 3, "AUDIO-LAG-SNARE": 2, "AUDIO-WARMUP": 2,
    "AUDIO-ERR": 3, "AUDIO-HEAL": 1, "AUDIO-SILENCE": 1, "AUDIO-LOCK": 1,
    # The input itself: gone (cable out, mixer off) and which one we are now listening to. Both
    # emitted by _AudioCaptureWorker._run. AUDIO-GONE is what the Health panel counts as an
    # "audio loss" — AUDIO-DROP is only the beat lock letting go, which every song ending does.
    "AUDIO-GONE": 3, "AUDIO-SOURCE": 1,
}

# POST routes the action recorder skips, because they are already represented on the timeline
# as INTERVALS (a hold that lasts 20s must read as one bar, not as the 14 keepalive POSTs the
# browser happens to send during it — see set_highlight / _tapchase).
_TM_QUIET_ROUTES = frozenset(("/highlight", "/tapchase/start", "/tapchase/stop",
                              "/remap/toggle", "/sim/mic",
                              "/api/follow/position", "/follow/calibrate/cancel"))

_TM_LOCK = threading.Lock()
_TM_T0_MONO = time.monotonic()
_TM_T0_WALL = time.time()
_TM_EVENTS: deque = deque(maxlen=TM_EVENTS_MAX)
_TM_EVENT_LAST: dict = {}         # kind -> (t_rel, entry) for storm collapsing
# kind -> how many times it happened this session. Separate from _TM_EVENTS on purpose: that
# ring evicts after TM_EVENTS_MAX and collapses storms into one row, and the Health panel's
# TONIGHT line has to count every occurrence for the whole night regardless.
_TM_KIND_COUNT: dict = {}
# Every TAP press that produced a tempo: [t_rel, tapped bpm]. Its own ring, not _TM_EVENTS: a
# night of tapping must not push the problem events that ring exists for off its end.
TM_TAPS_MAX = 5000
_TM_TAPS: deque = deque(maxlen=TM_TAPS_MAX)
_TM = None                        # the _SessionMetrics ring; None until _metrics_init()

# Lock-free counters written from hot paths. Plain int/float updates on a plain dict: a lost
# increment under the GIL is irrelevant, a lock in the 40Hz strip flush loop is not (I4).
# The frame_late_* ones are incremented ONLY inside branches that had already decided the tick
# was late, so the steady-state cost of this instrumentation is exactly zero.
_PACE = {
    "flush_late": 0, "pulse_late": 0, "scene_late": 0, "late_ms": 0.0,
    "http_reqs": 0, "state_build_ms": 0.0, "state_cpu_ms": 0.0, "state_json_ms": 0.0,
    "scene_switch_ms": 0.0, "flush_ticks": 0,
    # Scene-loop iterations. The ONLY way to tell "rendered 40 frames and deduped 32" from
    # "only ever rendered 8" — which matters because those two have opposite fixes (dither vs.
    # make the frame cheaper), and strip_fps cannot distinguish them. Added 2026-09-09 when the
    # rig was measured delivering 8.5 fps per strip against a 40Hz target.
    "scene_ticks": 0,
}

# ── Radio instrumentation (2026-09-16) ───────────────────────────────────────────
#
# Everything above measures the BOX: is the frame too expensive, is the loop keeping its rate.
# Nothing measured the AIR, and the rig is about to go from ~12 ropes to 30+ on one shared
# 2.4GHz channel. The next thing anyone will want to build is an airtime governor — something
# that pushes the send rate down when the channel is full — and building that without numbers
# means it will throttle a perfectly good show on a hunch. So: measure first, govern later.
#
# Two numbers, both free at steady state, in the same style as _PACE:
#
#   tx_blocked  Colour changes the per-bulb rate cap (min_send_s) SWALLOWED. Not errors — this
#               is the wire being asked for more than 20 packets/sec/bulb and saying no. It is
#               the demand side of airtime: how much the show WANTED to say versus how much it
#               was allowed to. Counted only inside the branch that was already returning, so
#               it costs one increment on a path that was doing nothing anyway.
#
#   probe_*     Round-trip of the health monitor's unicast scan probe. Same UDP, same channel,
#               same lights as the colour traffic, so its latency is a direct read of how long
#               a packet is queueing for the air. A busy channel makes replies LATE well before
#               it makes them vanish, which is why this is the leading indicator and the
#               existing offline count is the lagging one.
#
# TWO loops issue that probe, and both are recorded — they are the same UDP to the same lights,
# and more samples is strictly better here. The strip watchdog dominates: it probes the armed
# strips every STRIP_WATCH_S (1.5s), against the health monitor's every-30s sweep of the whole
# map. So the series updates every second or two in practice, NOT every 30s. Measured live
# 2026-09-16: probe_age_s median 1.27s.
#
# The two probe DIFFERENT populations, which is why `probe_n` is published alongside: 25% missed
# out of 4 armed strips is one rope, and 25% out of 20 mapped lights is five. Without n, the
# percentage alone cannot be read.
#
# probe_* is HELD between probes rather than zeroed, because even 1.5s is slower than the ring's
# 1Hz and a probe can stop entirely (the watchdog stands down when no strip is armed, the monitor
# while mapping). Zeroing would fill those gaps with a rig that has no latency at all, which
# reads as healthy. Held, the series steps to each probe's real
# answer and stays there until the next one replaces it — it can go down as freely as up, which
# is what separates this from the latched-telemetry bug this file has been bitten by twice
# (see _refresh_last_exit and the "restarts 214" crash-log scan). `probe_age_s` is published
# alongside so a stale reading can never be mistaken for a fresh one.
_RADIO = {
    "tx_blocked": 0,       # read-and-zeroed by the sampler, like _PACE
}
# Written whole (never mutated field by field) so a reader can never see half of one probe's
# result next to half of the previous one's. The sampler only ever rebinds this name.
_PROBE = {"mean_ms": 0.0, "max_ms": 0.0, "miss_pct": 0.0, "n": 0, "at": 0.0}

def _probe_record(sent, replies, t_send):
    """One targeted health probe's result. `replies` is [(ip, monotonic_reply_time)].

    Called from every unicast-only scan — the strip watchdog's 1.5s liveness probe of armed
    strips and the health monitor's 30s sweep of the whole map alike. Deliberately NOT from a
    full broadcast scan, whose latency is dominated by the ARP sweep and the broadcast storm it
    sets off, and which would therefore not be comparable sample to sample."""
    global _PROBE
    if not sent:
        return
    lat = sorted(max(0.0, (t - t_send) * 1000.0) for _, t in replies)
    _PROBE = {
        "mean_ms": (sum(lat) / len(lat)) if lat else 0.0,
        "max_ms": (lat[-1] if lat else 0.0),
        # Of what we asked, how much never answered. A reply lost to collision and a light that
        # is genuinely gone look identical here on purpose: both mean the air did not carry it.
        "miss_pct": 100.0 * (len(sent) - len(lat)) / len(sent),
        "n": len(sent),
        "at": time.monotonic(),
    }

# ── Frame-phase accounting (Phase 0 of the render-split work, 2026-09-09) ────────
#
# This exists because cProfile LIED about this exact code path. It named _bri_apply at 24% and
# _dark_breathe_rgb (now _dark_rest_rgb) at 16%; removing essentially all of both moved
# scene_hz by 0.00x (6ffaf2d).
# Its per-call bookkeeping is charged to whatever is called most, and the scene loop makes
# ~16.7k tiny calls per frame, so the small frequent things absorbed time they never spent.
# DO NOT cProfile the scene loop. Everything here is built to avoid that failure in two ways:
#
#   · **Per FRAME, never per slot.** Two time.monotonic() reads per frame is a rounding error
#     against a 250ms frame. Two per *slot* would be 3000 reads/frame and would reproduce
#     exactly the bias this replaces.
#   · **Zero cost when there is nothing to report.** The lock counters below only take a
#     timestamp on a contended acquire — an uncontended one is a bare acquire(False) and is
#     never timed. Same discipline as _PACE's frame_late_* counters.
#
# The within-frame breakdown deliberately does NOT live here. It comes from the stack sampler
# (_stack_sampler_loop), which is unbiased by call count by construction.
_PHASE = {
    # Wall seconds the scene loop spent in its own body, i.e. between _frame_wait_dt returning
    # a sleep duration and the next call arriving. Excludes the pacing sleep itself, so
    # body_ms/frame against the 25ms budget is the "is the frame too expensive" number, while
    # scene_hz stays the "did it hit the rate" number.
    "scene_body_s": 0.0,
    "scene_body_n": 0,
    # Wall seconds BLOCKED waiting for _strip_lock, and how often that happened at all. The
    # whole point: ~90ms of every 250ms frame is unaccounted for by cpu_scene, and one
    # candidate is 1500 per-segment lock acquisitions per frame fighting /state rebuilds that
    # hold the same lock while copying the entire buffer.
    "lock_wait_s": 0.0,
    "lock_blocked_n": 0,
    "lock_acq_n": 0,
    # Segment writes offered by scenes vs. those skipped as already-showing-that-colour (see
    # _strip_write_seg). Counted because the first live measurement of the dedupe showed no
    # change in scene_hz at all, and "it must be helping" is exactly the reasoning that
    # produced the falsified cProfile conclusion. A scene whose every segment genuinely
    # changes every frame — Disco, whose sawtooth envelope re-derives all of them — cannot
    # benefit, and this is what says so out loud instead of leaving it to be argued.
    "seg_offered": 0,
    "seg_skipped": 0,
}


class _WaitLock:
    """threading.Lock that measures ONLY contention, and costs nothing when there is none.

    The uncontended path is a single acquire(False) — no clock reads, no try/finally beyond
    what `with` already does. Only when that non-blocking attempt FAILS do we take a timestamp
    and block, so the instrument's cost is proportional to the problem it is looking for
    rather than to how often the lock is used. That distinction is the entire lesson of
    6ffaf2d: an instrument that scales with call count will find whatever is called most,
    which is not the same thing as finding what is slow.

    Drop-in for threading.Lock: supports the context-manager protocol plus acquire/release, so
    anything already written as `with self._strip_lock:` needs no change.
    """
    __slots__ = ("_lk",)

    def __init__(self):
        self._lk = threading.Lock()

    def acquire(self, blocking=True, timeout=-1):
        _PHASE["lock_acq_n"] += 1
        if self._lk.acquire(False):
            return True
        if not blocking:
            return False
        # Contended. NOW it is worth two clock reads — this is the branch we are hunting.
        t0 = time.monotonic()
        got = self._lk.acquire(True) if timeout < 0 else self._lk.acquire(True, timeout)
        _PHASE["lock_wait_s"] += time.monotonic() - t0
        _PHASE["lock_blocked_n"] += 1
        return got

    def release(self):
        self._lk.release()

    def locked(self):
        return self._lk.locked()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self._lk.release()
        return False

# Per-LOOP CPU attribution: name -> cumulative CPU seconds burned by that loop's own thread.
#
# proc_cpu_pct says the process is using 112% of a core; it cannot say WHICH loop. Reading
# /proc/<pid>/task/*/stat over SSH gets per-thread numbers but no names — CPython doesn't set
# OS thread names — so a hot thread can only be identified by guessing at creation order.
# CLOCK_THREAD_CPUTIME_ID answers it directly from inside the loop that owns the thread. It is
# a vDSO read (tens of ns), called once per iteration at 40-50Hz, so the instrument costs
# nothing measurable against what it measures.
#
# Keyed name -> {thread ident: cumulative}, NOT name -> cumulative. A crossfade runs two scene
# threads at once (see _is_current: the outgoing generation keeps rendering for the whole
# rollout window, up to ~3s). Each has its own independent CLOCK_THREAD_CPUTIME_ID starting at
# 0, so with one slot per name they overwrote each other and the sampler differenced one
# thread's clock against another's — garbage, usually negative, and silently clamped to 0.0 by
# the very guard added to paper over it. cpu_scene therefore could not show the one window we
# most needed to see: the ~3s per scene change when the rig renders TWO scenes at once.
_LOOP_CPU = {}


def _loop_cpu(name):
    """Stamp the calling thread's cumulative CPU against `name`. Call once per loop iteration."""
    try:
        _LOOP_CPU.setdefault(name, {})[threading.get_ident()] = \
            time.clock_gettime(time.CLOCK_THREAD_CPUTIME_ID)
    except (AttributeError, OSError):
        pass


def _thread_cpu_s():
    """This thread's own CPU seconds, or None where the clock isn't available.

    Same clock _loop_cpu stamps with; broken out so a one-off measurement (a request handler,
    say) can take it without owning a _LOOP_CPU bucket."""
    try:
        return time.clock_gettime(time.CLOCK_THREAD_CPUTIME_ID)
    except (AttributeError, OSError):
        return None


def _loop_cpu_snapshot():
    """A copy deep enough to difference against later — the inner dicts are mutated in place."""
    return {name: dict(m) for name, m in _LOOP_CPU.items()}


def _loop_cpu_delta(prev, now, name):
    """CPU seconds burned under `name` between two snapshots, SUMMED over every thread.

    A thread absent from `prev` counts from zero, which is correct: a thread's CPU clock starts
    at 0 when the thread does, so its whole life so far belongs to this window."""
    pm, nm = prev.get(name) or {}, now.get(name) or {}
    total = 0.0
    for ident, cur in nm.items():
        total += max(0.0, cur - pm.get(ident, 0.0))
    return total


# Every _loop_cpu bucket that lives in THIS process. "flush" is excluded CONDITIONALLY, and the
# condition is the whole point: with strip workers running, cpu_flush is substituted with the
# workers' own CPU (see the sampler), which is by definition not competing for this process's
# GIL — including it would make the residual negative and hide the thing the residual exists to
# reveal. With workers OFF, the flush loop runs in this process like every other bucket here,
# and leaving it out simply inflates the residual. The sampler and _thread_census both add it
# back in that case; it is not listed here because membership of this tuple cannot depend on
# runtime state.
_CPU_BUCKETS_IN_PROC = (
    "scene", "pulse", "roll", "metrics", "diagwrite", "drift", "wkwatch", "stripwatch",
    "bulbdelay", "idlereassert", "pulsedelay", "auto", "tapchase", "sigmon", "diagsample",
    "monitor",
    # Not a loop: the thread-per-request HTTP server (see ThreadingHTTPServerImpl). It belongs
    # here anyway — it is real CPU in this process competing for the same GIL as the render
    # loop, and leaving it out is what made cpu_unattributed sit at ~5% unexplained.
    "http",
)


def _loop_cpu_prune(live_idents):
    """Drop entries for threads that have exited. Scene threads are replaced on every switch, so
    without this the table grows by one entry per scene change for the life of the process.
    Called AFTER the delta is taken, so a thread that died this window still contributes its
    final slice."""
    for m in _LOOP_CPU.values():
        for ident in [i for i in m if i not in live_idents]:
            del m[ident]


def _task_cpu_s():
    """Linux only: every thread in THIS process -> CPU seconds, keyed by kernel tid.

    Python can only read CLOCK_THREAD_CPUTIME_ID for the thread doing the asking, so a thread
    that never calls _loop_cpu is invisible to the attribution table — which is precisely the
    population we are trying to name. /proc/self/task is the one source that sees all of them
    from outside, and threading.Thread.native_id is the key that joins it back to a name.

    Returns {} off Linux (a dev Mac), which is honest rather than empty-looking: the caller
    reports the residual either way and simply cannot break it down there."""
    out = {}
    try:
        ticks = float(os.sysconf("SC_CLK_TCK"))
    except (ValueError, OSError, AttributeError):
        return out
    try:
        tids = os.listdir("/proc/self/task")
    except OSError:
        return out
    for tid in tids:
        try:
            with open("/proc/self/task/%s/stat" % tid) as f:
                line = f.read()
            # The comm field is parenthesised and may itself contain spaces and ')', so split
            # AFTER the last one rather than on whitespace — the classic /proc/stat parsing bug.
            rest = line[line.rindex(")") + 2:].split()
            out[int(tid)] = (float(rest[11]) + float(rest[12])) / ticks   # utime + stime
        except (OSError, ValueError, IndexError):
            continue
    return out


def _thread_census(window_s=3.0, include_flush=False):
    """Which threads burned this process's CPU, and which of them any bucket actually names.

    cpu_unattributed has sat near 40% of proc_cpu_pct on both the router and a Mac 20x faster
    — the same PROPORTION on both, which is the signature of an accounting gap rather than a
    hidden workload. This measures the gap directly instead of reasoning about it: hold the
    process's total against the sum of the buckets, and list every live thread beside the
    bucket that claims it. A thread with real CPU and no bucket is the answer.

    Costs one window_s sleep and two cheap snapshots; it is a dev diagnostic behind the same
    auth as the rest of /diag, and it adds no permanent instrumentation."""
    t0_proc, t0_wall = time.process_time(), time.monotonic()
    t0_loop, t0_task = _loop_cpu_snapshot(), _task_cpu_s()
    time.sleep(max(0.1, float(window_s)))
    t1_proc, t1_wall = time.process_time(), time.monotonic()
    t1_loop, t1_task = _loop_cpu_snapshot(), _task_cpu_s()

    wall = max(1e-6, t1_wall - t0_wall)
    pct = lambda s: round(100.0 * s / wall, 2)          # percent of ONE core, as proc_cpu_pct is
    proc_s = t1_proc - t0_proc

    # Same rule the sampler uses, passed in rather than guessed, so this endpoint and the
    # cpu_unattributed series can never tell two different stories about the same process.
    counted = tuple(_CPU_BUCKETS_IN_PROC) + (("flush",) if include_flush else ())
    buckets = {}
    for name in counted:
        d = _loop_cpu_delta(t0_loop, t1_loop, name)
        if d > 0:
            buckets[name] = pct(d)
    attributed_s = sum(_loop_cpu_delta(t0_loop, t1_loop, n) for n in counted)

    # ident -> bucket, so a live thread can say which bucket (if any) is counting it.
    owner = {}
    for name, per in t1_loop.items():
        for ident in per:
            owner[ident] = name

    threads = []
    for th in threading.enumerate():
        native = getattr(th, "native_id", None)
        cpu = None
        if native is not None and native in t1_task:
            cpu = pct(t1_task[native] - t0_task.get(native, 0.0))
        threads.append({"name": th.name, "ident": th.ident, "tid": native,
                        "bucket": owner.get(th.ident), "cpu_pct": cpu,
                        "daemon": th.daemon})
    # Busiest first where we have the numbers; unmeasurable threads sort last rather than as 0,
    # so "we could not measure this" never masquerades as "this was idle".
    threads.sort(key=lambda r: (r["cpu_pct"] is None, -(r["cpu_pct"] or 0.0)))

    unnamed = [r for r in threads if r["bucket"] is None and (r["cpu_pct"] or 0.0) > 0.05]
    # Buckets that exist and are being stamped but are NOT summed into `attributed` — i.e. CPU
    # the residual is charged for by construction. `flush` is the live one: it is excluded so
    # that with strip workers running the workers' own CPU can be substituted for it, which is
    # right for that case and wrong for every other, because with workers OFF this loop runs in
    # THIS process and competes for THIS GIL. Reported rather than quietly folded in, because
    # which answer is correct depends on a runtime condition and the reader needs to see it.
    excluded = {}
    for name in t1_loop:
        if name not in counted:
            d = _loop_cpu_delta(t0_loop, t1_loop, name)
            if d > 0:
                excluded[name] = pct(d)
    return {
        "excluded_buckets": dict(sorted(excluded.items(), key=lambda kv: -kv[1])),
        "window_s": round(wall, 3),
        "per_thread_cpu": bool(t1_task),   # False off Linux — see _task_cpu_s
        "proc_cpu_pct": pct(proc_s),
        "attributed_pct": pct(attributed_s),
        "unattributed_pct": pct(proc_s - attributed_s),
        "unattributed_share": round(100.0 * (proc_s - attributed_s) / max(1e-9, proc_s), 1),
        "buckets": dict(sorted(buckets.items(), key=lambda kv: -kv[1])),
        "unnamed_threads": [r["name"] for r in unnamed],
        "threads": threads,
    }


# ── Stack sampler: the unbiased within-frame breakdown ───────────────────────────
#
# The replacement for cProfile on the scene path (see _PHASE). A background thread wakes at
# ~50Hz, reads sys._current_frames(), and tallies which function the SCENE thread is standing
# in at that instant. Where a deterministic profiler charges per call — and therefore finds
# whatever is called most often — this charges per unit of TIME, which is the thing we
# actually want to divide up.
#
# Two honest caveats, both stated rather than papered over:
#   · It is a plain thread, not a SIGPROF handler. A signal handler would interrupt syscalls in
#     a 17k-line live server that drives real hardware; that is not a trade worth making to
#     profile a render loop. The cost is that the sampler must itself take the GIL to run, so
#     it wakes slightly more readily when the scene thread has RELEASED the GIL (blocking on a
#     lock, a socket, a sleep). The bias therefore runs TOWARD over-reporting blocked time —
#     which is the direction that cannot fool us here, because blocked time is the hypothesis
#     under test and an over-report is a falsifiable one.
#   · It only samples the scene thread. Everything else already has cpu_* attribution.
#
# OFF unless explicitly switched on (--stack-sample / STAGE_STACK_SAMPLE=1). It is a diagnostic
# for a bring-up session, not something to leave running on a 118MB box.
_STACK_SAMPLES: dict = {}          # "root | file:line func" -> hits
# The sampler thread writes _STACK_SAMPLES at 50Hz while /diag?stack=1 reads it. Without this
# lock the reader raised RuntimeError("dictionary changed size during iteration") and the HTTP
# thread died mid-response — the endpoint just closed the connection with zero bytes, which
# reads as "the router dropped it" rather than as a crash. Reproduced 200/200 times against a
# concurrent writer. It worked at first only because a freshly-started sampler has not added a
# NEW key yet; once it is warm, every read races.
_STACK_LOCK = threading.Lock()
_STACK_SAMPLER_ON = False
_STACK_SAMPLE_HZ = 50.0
# A sample is IDLE when its innermost Python frame is inside threading.py — i.e. the thread is
# parked in Event.wait/Condition.wait. That test is reliable for the scene loop, whose pacer is
# `self._tls.stop.wait(self._frame_wait_dt())`, and reliable is the only kind of test worth
# having here.
#
# It is deliberately NOT generalised into a cross-loop "who is busy" chart. A thread parked in
# time.sleep() has no Python frame for the sleep at all — the leaf is the loop function itself,
# sitting on the time.sleep line — so an idle/busy split across all threads silently counts
# every sleeping loop as busy. The first attempt did exactly that and reported five parked
# loops at 18.6% each. Which loop burns CPU is already answered correctly and cheaply by
# _LOOP_CPU / the cpu_* series; this sampler exists for the breakdown WITHIN one loop, and that
# is the only claim it makes.
def _stack_is_idle(leaf):
    return leaf.startswith("threading.py:")


def _stack_sampler_loop(stop_evt):
    """Tally EVERY thread's stack position at ~50Hz. Never raises; a diagnostic that can take
    down the show is worse than no diagnostic.

    Keyed by the thread's ROOT frame, not by its ident. Idents are recycled by CPython once a
    thread exits, and scene threads are replaced on every scene change — the first version of
    this sampler watched the idents registered under _LOOP_CPU["scene"] and promptly attributed
    8.6% of the scene loop to strip_worker._sendto_safe, which the scene thread never calls. A
    dead scene thread's ident had been handed to the flush thread. The root frame is the
    thread's entry point (_disco_loop, _strip_flush_loop, …), so it identifies the loop from the
    sample itself and cannot go stale.
    """
    period = 1.0 / _STACK_SAMPLE_HZ
    while not stop_evt.is_set():
        try:
            for ident, f in sys._current_frames().items():
                if ident == threading.get_ident():
                    continue                      # don't profile the profiler
                leaf = "%s:%d %s" % (os.path.basename(f.f_code.co_filename),
                                     f.f_lineno, f.f_code.co_name)
                # The OUTERMOST frame that is not threading's own bootstrap. A plain
                # walk-to-the-top lands on Thread._bootstrap for every thread in the process
                # and buckets all of them together, which is what the first run did.
                root = f
                node = f
                while node is not None:
                    if os.path.basename(node.f_code.co_filename) != "threading.py":
                        root = node
                    node = node.f_back
                key = "%s | %s" % (root.f_code.co_name, leaf)
                with _STACK_LOCK:
                    _STACK_SAMPLES[key] = _STACK_SAMPLES.get(key, 0) + 1
        except Exception:
            pass
        stop_evt.wait(period)


def _qs_one(path, key):
    """One query-string value from a request path, or None. urllib.parse is already imported for
    the UI's own form handling; this is just the single-value convenience the /diag routes want."""
    try:
        return urllib.parse.parse_qs(urllib.parse.urlparse(path).query).get(key, [None])[0]
    except Exception:
        return None


def _stack_sampler_start():
    """Turn the sampler on. A function rather than an assignment at the call site because
    _STACK_SAMPLER_ON is module state and main() would otherwise bind a local."""
    global _STACK_SAMPLER_ON
    if _STACK_SAMPLER_ON:
        return
    _STACK_SAMPLER_ON = True
    threading.Thread(target=_stack_sampler_loop, args=(threading.Event(),),
                     daemon=True).start()


def _stack_sample_report(top=25, root=None):
    """Sorted hit counts. Read via GET /diag?stack=1; never resets itself, so two reads can be
    differenced to scope a window.

    `loops` is the per-thread-entry-point rollup — "how much of all sampled time is this loop"
    — and `rows` is the leaf breakdown, optionally filtered to one loop via ?root=<name>, which
    is how you get the scene loop's own pie chart without every other thread's sleep dominating
    it."""
    # ONE snapshot under the lock, then work off the copy. Reading the live dict twice (as this
    # did) is both a race and a chance to report `loops` and `rows` from different instants.
    with _STACK_LOCK:
        snap = list(_STACK_SAMPLES.items())
    loops = {}
    for k, n in snap:
        rt = k.split(" | ", 1)[0]
        loops[rt] = loops.get(rt, 0) + n
    items = [(k.split(" | ", 1)[-1], n) for k, n in snap
             if root is None or k.split(" | ", 1)[0] == root]
    idle = sum(n for leaf, n in items if _stack_is_idle(leaf))
    work = sum(n for leaf, n in items if not _stack_is_idle(leaf))
    rows = sorted((kv for kv in items if not _stack_is_idle(kv[0])),
                  key=lambda kv: -kv[1])[:top]
    # Aggregated BY FUNCTION as well as by line. A render loop's cost is spread across every
    # line of a long function, so a line-level view of a diffuse profile shows nothing above a
    # few percent and invites the reader to conclude there is no hot spot when there may be a
    # hot *function*. Rolled up here rather than client-side because the line list is
    # truncated to `top` and summing a truncated list is how you get a confident wrong total.
    by_fn = {}
    for leaf, n in items:
        if _stack_is_idle(leaf):
            continue
        fn = leaf.rsplit(" ", 1)[-1]
        by_fn[fn] = by_fn.get(fn, 0) + n
    return {"root": root,
            # Raw sample counts per thread entry point. NOT a time share — every pass samples
            # every thread, parked or not. Use it to find a root name to filter on.
            "loops": sorted(loops.items(), key=lambda kv: -kv[1]),
            # The actual pie chart: samples where the selected loop was running Python, with
            # the pacing sleep separated out rather than folded in.
            "idle_samples": idle,
            "work_samples": work,
            "idle_pct": round(100.0 * idle / max(1, idle + work), 1),
            "rows": [[leaf, n, round(100.0 * n / max(1, work), 1)] for leaf, n in rows],
            "by_fn": [[k, n, round(100.0 * n / max(1, work), 1)]
                      for k, n in sorted(by_fn.items(), key=lambda kv: -kv[1])[:top]]}


def _tm_rel(now=None):
    """Seconds since telemetry start, on the MONOTONIC clock. Everything on the timeline uses
    this. _DIAG_RING uses time.time(), which is wrong here — the router's wall clock steps
    when NTP lands, and a timeline that jumps is worse than no timeline."""
    return (now if now is not None else time.monotonic()) - _TM_T0_MONO


def _tm_event(kind, text, sev=1, dur=0.0, gap=TM_EVENT_GAP_S):
    """Record one timeline event. Returns the entry (a LIST, so callers holding an open
    interval — a hold, a tapchase — can patch its duration in place when it ends).

    Never writes to disk. Never raises. See the module comment above for why both matter.

    A repeat of the same `kind` within `gap` seconds bumps the previous entry's count instead
    of appending, so a burst of 47 TXFAILs reads as one row saying x47 rather than flooding
    the ring and pushing out the events that explain it. Pass gap=0 for kinds where every
    occurrence is individually meaningful (actions, scene switches)."""
    t = _tm_rel()
    entry = [round(t, 3), kind, sev, text, dur, 1, 0]
    with _TM_LOCK:
        _TM_KIND_COUNT[kind] = _TM_KIND_COUNT.get(kind, 0) + 1
        if gap > 0:
            prev = _TM_EVENT_LAST.get(kind)
            if prev is not None and t - prev[0] < gap:
                prev[1][5] += 1
                return prev[1]
        _TM_EVENTS.append(entry)
        _TM_EVENT_LAST[kind] = (t, entry)
    return entry


# The DROP line's cause, in words for the Health panel. Keyed on the cause's leading token;
# bulb_diag.log keeps the full engineering text.
_DROP_CAUSE_WORDS = {
    "ASSOCIATED": "on Wi-Fi but ignoring us",
    "PINGS-BUT-SILENT": "on Wi-Fi but ignoring us",
    "GONE-FROM-AP": "left Wi-Fi",
    "UNREACHABLE": "off, or off Wi-Fi",
}


_SKU_NAMES_CACHE = [None, {}]   # [settings.json mtime, sku_names] — see _light_nickname


def _light_nickname(ip):
    """The operator's nickname for this light's MODEL (settings "sku_names", edited in Settings >
    Devices), or "" if it has none or its SKU is not known yet. The SKU comes from the last
    scan/probe that heard it. settings.json is re-read only when its mtime changes: the Health
    block asks for this on every /metrics build."""
    if ip and is_dmx(ip):       # wired: fixed names, not renamable (user, 2026-10-16)
        d = dmx_output()
        if d.amki_start and dmx_start(ip) == d.amki_start:
            return "DMX Background"
        if d.is_hex(dmx_start(ip)):
            return "DMX Hex Par"
        if d.is_scorp(dmx_start(ip)):
            return "DMX Scorpion"
        if d.is_fog(dmx_start(ip)):
            return "DMX Fog lights"
        return "DMX Swivel" if d.is_head(dmx_start(ip)) else "DMX Fixed"
    else:
        sku = _last_scan_devices.get(ip) if ip else None
    if not sku:
        return ""
    try:
        mt = SETTINGS_PATH.stat().st_mtime
        if mt != _SKU_NAMES_CACHE[0]:
            _SKU_NAMES_CACHE[1] = load_settings().get("sku_names", {}) or {}
            _SKU_NAMES_CACHE[0] = mt
    except OSError:
        return ""
    return str(_SKU_NAMES_CACHE[1].get(sku, "") or "").strip()


def _fmt_dur(s):
    """90 -> "1m 30s", 42 -> "42s", 3700 -> "1h 1m". For event text a person reads."""
    s = int(round(max(0.0, s)))
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm %ds" % (s // 60, s % 60)
    return "%dh %dm" % (s // 3600, (s % 3600) // 60)


def _tm_close(entry, now=None):
    """Close an open interval event (hold, tapchase, mapping): stamp its real duration."""
    if entry is None:
        return
    entry[4] = round(max(0.0, _tm_rel(now) - entry[0]), 3)
    entry[6] = 0


class _SessionMetrics:
    """Fixed-size numeric history: one array.array('f') ring per series.

    Deliberately NOT a list of tuples or a deque of dicts. A boxed Python float costs ~24
    bytes plus an 8-byte pointer, so a full-window store built that way runs to several MB —
    on a box that was measured with 12-14MB of MemAvailable and no swap. array('f') is a flat
    4 bytes per value and its __setitem__ is a C-level store.

    There is no per-sample timestamp. Samples live on a fixed grid (t = i * sample_s); when
    the sampler thread can't run on time, that lateness is recorded AS A SERIES
    (sample_slip_ms) instead. That is both cheaper and strictly more useful: "the 1Hz sampler
    itself couldn't get scheduled" is the single best whole-box health signal available, and
    it tells the reader which seconds of every OTHER series to distrust."""

    def __init__(self, window_s, sample_s=TM_SAMPLE_S):
        self.sample_s = float(sample_s)
        self.n = max(60, int(window_s / self.sample_s))
        self.window_s = self.n * self.sample_s
        self.names = TM_SERIES
        # array * n allocates the whole ring once, up front, with no big temporary list —
        # important on a no-swap box where a late large allocation is an OOM, not a slowdown.
        self._buf = {name: array.array('f', [0.0]) * self.n for name in self.names}
        self.seq = 0          # total samples ever written; index = seq % n
        self._lock = threading.Lock()

    def bytes_used(self):
        return len(self.names) * self.n * 4

    def add_sample(self, vals):
        i = self.seq % self.n
        with self._lock:
            for name in self.names:
                v = vals.get(name)
                # -1.0 is the explicit "not available" marker (e.g. MemAvailable off Linux).
                # A None reaching array.__setitem__ raises, and an exception here would kill
                # the sampler thread and silently end telemetry for the session.
                self._buf[name][i] = float(v) if isinstance(v, (int, float)) else -1.0
            self.seq += 1

    def snapshot(self, since=0, max_points=TM_MAX_POINTS):
        """Samples with global index in [since, seq) — i.e. `since` is the first index the
        caller has NOT seen, which is exactly the `next` value handed back last time. Passing
        `next` straight back therefore yields no overlap and no gap.

        `since=0` means the whole ring: the only expensive call, and the only one decimated."""
        with self._lock:
            seq, n = self.seq, self.n
            first = max(int(since), seq - n, 0)
            count = seq - first
            if count <= 0:
                return {"first": seq, "next": seq, "stride": 1,
                        "series": {name: [] for name in self.names}}
            # DECIMATE WHILE READING, never after. This used to build the full-depth lists
            # first and shrink them afterwards, so peak memory scaled with RING DEPTH rather
            # than with the response: at the 12h depth this ring can take, 43200 samples x 46
            # series is ~2M Python floats, tens of MB, on a box that runs at ~12MB free.
            # Measured 2026-09-10 before this fix: 17.2s and 1.07MB of response for a ring only
            # an HOUR deep, and the projection to full depth is an OOM. Peak is now bounded by
            # the OUTPUT size (max_points) plus one series' worth of raw samples.
            stride = 1 if count <= max_points else int(math.ceil(count / float(max_points)))
            names = list(self.names)
        # ONE SERIES AT A TIME, AND THE LOCK IS ONLY HELD FOR THE COPY.
        #
        # The whole read used to happen inside the lock, walking the ring element by element
        # with a modulo per element — ~2M interpreted iterations at full depth, during which
        # add_sample could not run. That is the 1Hz sampler, so opening the Health panel made
        # sample_slip_ms spike, and on the router /metrics simply returned nothing for 30s+
        # while `?events=1` (which never touches the ring) answered in 0.9s. The lock was the
        # bug, not the byte count: measured here, the writer kept 3% of its own rate.
        #
        # Now each series is lifted out with an array slice (a memcpy, one or two of them
        # depending on whether this window wraps the end of the buffer), the lock is dropped,
        # and the decimation happens against that private copy. Slicing and the builtin
        # max/sum also iterate in C instead of through a list comprehension, so it is both
        # faster AND interruptible. Peak extra memory is ONE series (~170KB at full depth),
        # not the whole ring — the constraint the in-place design existed to satisfy still
        # holds, which is the only reason this is allowed to allocate at all.
        raw = {}
        start = first % n
        stop_at = start + count
        for name in names:
            with self._lock:
                buf = self._buf[name]
                flat = buf[start:stop_at] if stop_at <= n else buf[start:] + buf[:stop_at - n]
            if stride == 1:
                raw[name] = flat.tolist()
                continue
            if name in TM_SERIES_MAX:
                raw[name] = [max(flat[k:k + stride]) for k in range(0, count, stride)]
            else:
                out = []
                for k in range(0, count, stride):
                    chunk = flat[k:k + stride]
                    out.append(sum(chunk) / len(chunk))
                raw[name] = out
        with self._lock:
            # Dropping the lock between series means the ring could in principle advance far
            # enough to overwrite samples already copied for earlier series, mixing two eras in
            # one response. It takes a FULL ring of writes inside a single call to do that —
            # over 11 hours at 1Hz — so this cannot fire in practice; it is here so the
            # guarantee is checked rather than assumed, the way the torn brightness-table read
            # in the strip workers is checked. Report the range that is actually still intact.
            lost = max(0, (self.seq - n) - first)
        if lost:
            first += lost
        return {"first": first, "next": seq, "stride": stride,
                "series": {k: [round(x, 4) for x in v] for k, v in raw.items()}}


def _metrics_init():
    """Allocate the ring, sized against real free memory.

    12h at 1Hz is 2.94MB across 17 series. The live rig was measured at 12-14MB MemAvailable
    with no swap, so taking a quarter of the headroom by default is not a reasonable thing to
    do to a machine that is also running the show — hence 6h (1.47MB) unless there is room to
    spare. The chosen window ships in every payload, so the UI never has to assume."""
    global _TM
    if _TM is not None:
        return _TM
    window = TM_WINDOW_S
    avail = _mem_available_kb()
    if avail is not None and avail >= TM_WINDOW_MEM_KB:
        window = TM_WINDOW_S_MAX
    _TM = _SessionMetrics(window)
    print("[metrics] session ring: %.0fh @ %.0fs, %d series, %.2f MB"
          % (_TM.window_s / 3600.0, _TM.sample_s, len(_TM.names),
             _TM.bytes_used() / 1048576.0))
    return _TM


def _metrics_sampler(engine):
    """One sample per second. Budget is under 1ms — getloadavg, one small procfs read, a
    handful of free shared-memory loads off the audio child's ctypes struct, and 17 array
    stores. Deliberately NOT merged into _diag_sampler, which runs at 5s and does per-bulb
    work: coupling them would either slow this to 5s or make that five times more expensive.

    Wrapped so that no single bad sample can end telemetry for the session."""
    at = engine.audio_tempo
    tx_prev = float(sum(_TX_PKTS.values()))
    strip_prev = float(sw._TX_STRIP_FRAMES)
    cpu_prev, wall_prev = time.process_time(), time.monotonic()
    loop_prev = _loop_cpu_snapshot()
    shed_prev = float(getattr(at, "shed_s", 0.0) or 0.0)
    wk_prev = {}
    phase_prev = dict(_PHASE)     # cumulative baseline; see the differencing note below
    next_tick = time.monotonic() + TM_SAMPLE_S
    while True:
        _loop_cpu("metrics")
        time.sleep(max(0.0, next_tick - time.monotonic()))
        now = time.monotonic()
        slip_ms = max(0.0, (now - next_tick) * 1000.0)
        next_tick += TM_SAMPLE_S
        if now - next_tick > TM_SAMPLE_S:      # fell more than a full period behind; re-anchor
            next_tick = now + TM_SAMPLE_S
        try:
            tx_now = float(sum(_TX_PKTS.values()))
            strip_now = float(sw._TX_STRIP_FRAMES)
            cpu_now, wall_now = time.process_time(), time.monotonic()
            loop_now = _loop_cpu_snapshot()
            wall_dt = max(1e-6, wall_now - wall_prev)

            def _loop_pct(name):
                # Summed over every thread in the bucket — during a crossfade "scene" holds two,
                # and their total is exactly the number that was missing (see _LOOP_CPU).
                return _loop_cpu_delta(loop_prev, loop_now, name) / wall_dt * 100.0
            shed_now = float(getattr(at, "shed_s", 0.0) or 0.0)
            mem_kb = _mem_available_kb()
            # With strip workers running, the numbers that describe strip output live in the
            # workers, not in _PACE/_TX_STRIP_FRAMES (which only ever see the in-process path).
            # Substituting them here rather than adding parallel series means the Health panel,
            # the plots and the hil/ thresholds all keep reading the same names and comparing
            # like with like across the two paths.
            try:
                wk_now = engine._strip_worker_metrics()
            except Exception:
                wk_now = None
            if wk_now is not None:
                for k in wk_now:
                    wk_prev.setdefault(k, 0.0)
            # Read-and-zero: each sample reports the interval since the last one.
            pace = dict(_PACE)
            _PACE["flush_late"] = _PACE["pulse_late"] = _PACE["scene_late"] = 0
            _PACE["late_ms"] = 0.0
            _PACE["http_reqs"] = 0
            _PACE["state_build_ms"] = 0.0
            _PACE["state_cpu_ms"] = 0.0
            _PACE["state_json_ms"] = 0.0
            _PACE["scene_switch_ms"] = 0.0
            _PACE["flush_ticks"] = 0
            _PACE["scene_ticks"] = 0
            # Differenced, NOT read-and-zeroed like _PACE. _PHASE has a second reader —
            # GET /diag?stack=1 — and zeroing it here left that endpoint showing whatever
            # fraction of a second had elapsed since the last sample, which is how the first
            # local run reported 19 frames for a 30-second window.
            # Read-and-zero, like _PACE above: each sample reports its own interval. Rebinding
            # the key is one bytecode op, so a send racing this can only ever be counted into
            # the next window, never lost twice or double-counted.
            blocked = _RADIO["tx_blocked"]
            _RADIO["tx_blocked"] = 0
            probe = _PROBE          # one atomic read of a dict that is only ever replaced whole
            phase_now = dict(_PHASE)
            phase = {k: phase_now[k] - phase_prev.get(k, 0) for k in phase_now}
            phase_prev = phase_now
            if wk_now is not None:
                def _wk(k):
                    return max(0.0, wk_now[k] - wk_prev.get(k, 0.0))
                pace["flush_ticks"] = _wk("ticks")
                pace["flush_late"] = _wk("late")
                pace["late_ms"] = max(pace["late_ms"], wk_now["worst_ms"])
                strip_now = strip_prev + _wk("frames")
                # Worker CPU is off this process's clock entirely, so it has to be reported as a
                # percent of a core the same way proc_cpu_pct is, not left out of the picture.
                wk_cpu_pct = 100.0 * _wk("cpu_s") / wall_dt
            else:
                wk_cpu_pct = 0.0
            proc_pct = 100.0 * (cpu_now - cpu_prev) / max(1e-6, wall_now - wall_prev)
            _TM.add_sample({
                "cpu_load1": os.getloadavg()[0],
                # THIS process's own CPU, as a percent of one core. cpu_load1 is a 1-minute
                # average and physically cannot respond inside a 10-20s test phase — measured
                # during bring-up, it reported a difference between phases that was really
                # just the tail of the previous one. Anything asking "did that gesture cost
                # CPU?" must read this series, not load1.
                "proc_cpu_pct": proc_pct,
                "mem_avail_mb": (mem_kb / 1024.0) if mem_kb is not None else -1.0,
                "audio_backlog_s": getattr(at, "backlog_s", 0.0),
                # A RATE, not the cumulative counter: seconds of audio dropped per second is
                # the number that plots meaningfully and reads as "are we losing audio NOW".
                "audio_shed_rate": max(0.0, shed_now - shed_prev) / TM_SAMPLE_S,
                "audio_skew": getattr(at, "clock_skew", 0.0),
                "audio_capture_busy": getattr(at, "_capture_busy_s", 0.0),
                "audio_level": getattr(at, "level", 0.0),
                "frame_late_flush": pace["flush_late"],
                "frame_late_pulse": pace["pulse_late"],
                "frame_late_scene": pace["scene_late"],
                # Drained, not read: a running max that is never reset reports the worst edge
                # since boot forever, which is the same latched-telemetry failure the /state
                # field above is written to avoid. Reads 0.0 whenever no beat-locked scene
                # reported an edge during the sample.
                "scene_beat_off_ms": engine._drain_beat_off() * 1000.0,
                "late_ms_max": pace["late_ms"],
                "tx_pps": max(0.0, tx_now - tx_prev) / TM_SAMPLE_S,
                # Strip frames/sec, kept separate from bulb packets: this is the one that
                # should step up when a hold lands on a scene whose per-frame randomness
                # defeats StripDriver's unchanged-frame throttle.
                "strip_fps": max(0.0, strip_now - strip_prev) / TM_SAMPLE_S,
                "flush_hz": pace["flush_ticks"] / TM_SAMPLE_S,
                # Frames the scene loop actually RENDERED, against target_fps. The gap between
                # this and strip_fps is dedupe; the gap between this and target_fps is starvation.
                "scene_hz": pace["scene_ticks"] / TM_SAMPLE_S,
                # Per FRAME, not per second: divided by the frames actually rendered in the
                # window, so it stays comparable when scene_hz itself is moving.
                "scene_body_ms": (1000.0 * phase["scene_body_s"] / phase["scene_body_n"]
                                  if phase["scene_body_n"] else 0.0),
                "seg_dedupe_pct": (100.0 * phase["seg_skipped"] / phase["seg_offered"]
                                   if phase["seg_offered"] else 0.0),
                "threads": threading.active_count(),
                "http_reqs": pace["http_reqs"],
                "state_build_ms": pace["state_build_ms"],
                # The same rebuild in CPU terms. build_ms >> cpu_ms means the handler is
                # starving for the GIL, not doing too much work — see the /state handler.
                "state_cpu_ms": pace["state_cpu_ms"],
                # ...and how much of that CPU was json.dumps alone.
                "state_json_ms": pace["state_json_ms"],
                "scene_switch_ms": pace["scene_switch_ms"],
                "sample_slip_ms": slip_ms,
                "cpu_flush": wk_cpu_pct if wk_now is not None else _loop_pct("flush"),
                # Strip output CPU spent OUTSIDE this process. Its own series as well, so the
                # panel can show plainly whether the split is actually using the other cores —
                # proc_cpu_pct is per-process and by construction can never reveal that.
                "cpu_workers": wk_cpu_pct,
                "cpu_scene": _loop_pct("scene"),
                "cpu_pulse": _loop_pct("pulse"),
                "cpu_roll": _loop_pct("roll"),
                "cpu_metrics": _loop_pct("metrics"),
                "cpu_diagwrite": _loop_pct("diagwrite"),
                "cpu_drift": _loop_pct("drift"),
                "cpu_wkwatch": _loop_pct("wkwatch"),
                "cpu_stripwatch": _loop_pct("stripwatch"),
                "cpu_bulbdelay": _loop_pct("bulbdelay"),
                "cpu_idlereassert": _loop_pct("idlereassert"),
                "cpu_pulsedelay": _loop_pct("pulsedelay"),
                "cpu_auto": _loop_pct("auto"),
                "cpu_tapchase": _loop_pct("tapchase"),
                "cpu_sigmon": _loop_pct("sigmon"),
                "cpu_diagsample": _loop_pct("diagsample"),
                "cpu_monitor": _loop_pct("monitor"),
                "cpu_http": _loop_pct("http"),
                # `flush` is added back in ONLY when the workers are off. The exclusion in
                # _CPU_BUCKETS_IN_PROC is right when they are running (cpu_flush is then the
                # workers' own CPU, off this process's clock, and subtracting it would drive the
                # residual negative) and wrong the rest of the time, because with workers off
                # the flush loop runs HERE and competes for THIS GIL. Measured 2026-09-10 via
                # GET /diag?threads=1: flush was 2.61% of a 4.76% residual — 55% of the
                # "unexplained 40%" was a bucket we were declining to count.
                # ── The air (see _RADIO) ─────────────────────────────────────────
                # Colour changes per second the per-bulb rate cap swallowed. Zero means the
                # show is asking for less than the wire allows; a big number means the scene
                # WANTS more airtime than 20 packets/sec/bulb gives it, which is the case an
                # airtime governor would have to be sized against.
                "tx_blocked_pps": blocked / TM_SAMPLE_S,
                # Held between probes, by design — the probe runs every 30s. probe_age_s is
                # how stale the reading is; treat anything old as "no answer", not as "good".
                "probe_ms": probe["mean_ms"],
                "probe_ms_max": probe["max_ms"],
                "probe_miss_pct": probe["miss_pct"],
                "probe_age_s": (now - probe["at"]) if probe["at"] else -1.0,
                # How many lights that reading covers. The watchdog probes armed strips and the
                # monitor probes the whole map, so miss_pct alone means different things at
                # different moments — 25%% of 4 strips is one rope, 25%% of 20 lights is five.
                "probe_n": float(probe["n"]),
                "bridge_rtt_ms": (getattr(engine, "_bridge", None) or {}).get("rtt_ms"),
                "bridge_loss_pct": (getattr(engine, "_bridge", None) or {}).get("loss_pct"),
                "bpm": engine.tap.bpm,
                "dmx_hz": _DMX[0].rate if _DMX[0] is not None else 0.0,
                "cpu_unattributed": max(0.0, proc_pct
                    - sum(_loop_pct(b) for b in _CPU_BUCKETS_IN_PROC)
                    - (0.0 if wk_now is not None else _loop_pct("flush"))),
            })
            tx_prev, strip_prev, shed_prev = tx_now, strip_now, shed_now
            if wk_now is not None:
                wk_prev = wk_now
            cpu_prev, wall_prev = cpu_now, wall_now
            loop_prev = loop_now
            # After the delta, never before — a thread that exited this window still owed its
            # final slice.
            _loop_cpu_prune({t.ident for t in threading.enumerate()})
        except Exception:
            pass


