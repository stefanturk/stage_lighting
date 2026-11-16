# ── Bulb forensics (drop-cause diagnostics) ───────────────────────────────────
# Records what we SAY to each bulb (UDP packet rate) next to what the AP HEARS from
# it (SNR, Wi-Fi lease, association) — sampled every few seconds and flushed to disk
# — so when a bulb "falls off the Wi-Fi" we can reconstruct the seconds before the
# drop and tell WHY: a healthy SNR + high packet rate at the moment of the drop means
# WE flooded it (firmware/wifi-stack wedge); a decaying SNR means RF/interference.
# Pure instrumentation: never affects the show, and never raises — a diagnostic must
# not be able to crash the server. Exposed via GET /diag (JSON) and /diag?file=1 (raw).
DIAG_LOG = Path(__file__).parent / "bulb_diag.log"
DIAG_MAX_BYTES = 2_000_000           # small-disk cap; keep the most-recent tail past this
# Numbered rotation where there is room for it (the Pi): bulb_diag.log.1 .. .N, DIAG_FILE_BYTES
# each, all of them together under min(DIAG_TOTAL_MAX, 10% of free disk). A gig is 24-48h; the
# old 2MB halve-in-place kept about 75 minutes, so 2026-09-26's clash was mostly gone by morning.
DIAG_FILE_BYTES = 20_000_000
DIAG_TOTAL_MAX = 200_000_000
DIAG_SAMPLE_S = 5.0                  # how often the sampler snapshots every bulb
_DIAG_LOCK = threading.Lock()
_TX_PKTS: dict = {}                  # ip -> cumulative UDP color packets we've sent it
_TX_LAST: dict = {}                  # ip -> "r,g,b" of the last packet sent
_DIAG_RING: deque = deque(maxlen=900)    # recent samples + events for GET /diag (~75 min)

def _diag_tx(ip, r, g, b):
    """Record one outbound UDP color packet to a bulb. Called from GoveeDriver on
    every actual sendto (after the dirty-check), so it measures the REAL on-wire rate
    — keepalives included, redundant sends excluded."""
    with _DIAG_LOCK:
        _TX_PKTS[ip] = _TX_PKTS.get(ip, 0) + 1
        _TX_LAST[ip] = f"{r},{g},{b}"

_TX_FAIL_LAST: dict = {}   # ip -> monotonic time of last TXFAIL record (rate-limit)
TX_FAIL_LOG_S = 5.0        # min gap between TXFAIL log entries per ip

def _diag_tx_fail(ip, kind, reason):
    """Record a UDP send that failed even after _sendto_safe's retry. Rate-limited per ip
    so a sustained outage doesn't spam the ring/log — first failure and periodic
    follow-ups land in GET /diag and the on-disk log."""
    now = time.monotonic()
    with _DIAG_LOCK:
        last = _TX_FAIL_LAST.get(ip, 0.0)
        if now - last < TX_FAIL_LOG_S:
            return
        _TX_FAIL_LAST[ip] = now
    _diag_record("TXFAIL", f"{ip} {kind}: {reason}", {"ip": ip, "kind": kind, "reason": reason})
    _tm_event("TXFAIL", f"{ip} {kind}: {reason}", sev=2)

# strip_worker owns the send path but must not know about the diagnostics ring — it has to stay
# importable in a 6.6MB process. So the reporting is handed to it as a hook, set here and left
# None in a worker, where there is no ring to record into.
sw.tx_fail_hook = _diag_tx_fail

_DIAG_Q = deque(maxlen=2000)   # oldest lines drop rather than let a stall grow unbounded
_DIAG_Q_EV = threading.Event()
_DIAG_Q_STARTED = [False]
DIAG_FLUSH_S = 0.25            # at most this much forensics is at risk on a hard kill


def _diag_write(line):
    """Queue one line for the on-disk forensic log. A writer thread does the flash I/O.

    This used to stat + open + append + close inline, on the caller's thread. That put a
    synchronous flash write in the middle of the scene lock: profiled across 40 scene switches in
    the simulator it was 0.013s of the 0.048s remaining build time — 27%, and that is on an SSD.
    The router writes to flash on a MIPS core, where the same call is proportionally far more
    expensive, so the caller was paying an unbounded I/O wait to describe what it had just done.

    Batching also cuts the flash wear the _diag_record docstring already worries about: a burst of
    records becomes one append instead of one per line. The trade is that a hard kill (the OOM
    killer, a power cut) loses at most DIAG_FLUSH_S of log — the ring in /diag and crash.log are
    unaffected, and neither was ever this path.

    The rolling cap is checked once per batch rather than once per line, so the file can now sit
    up to one batch (bounded by the queue's maxlen, ~240KB against a 2MB cap) over it before the
    next rotation trims it. It was never an exact cap — it always appended one line past."""
    _DIAG_Q.append(line)
    _DIAG_Q_EV.set()
    if not _DIAG_Q_STARTED[0]:
        _DIAG_Q_STARTED[0] = True
        threading.Thread(target=_diag_writer_loop, daemon=True).start()


def _diag_keep():
    """How many rotated generations of DIAG_LOG to keep: 0 means the small-disk behaviour
    (halve in place at DIAG_MAX_BYTES). Asked at each rotation, so a disk that fills up
    shrinks the history rather than the other way round."""
    try:
        free = shutil.disk_usage(str(DIAG_LOG.parent)).free
    except OSError:
        return 0
    return max(0, min(DIAG_TOTAL_MAX, free // 10) // DIAG_FILE_BYTES - 1)

def _diag_rotate():
    """Rotate DIAG_LOG if it is over its cap. Never raises."""
    try:
        size = DIAG_LOG.stat().st_size
    except OSError:
        return
    keep = _diag_keep()
    try:
        if keep == 0:
            if size > DIAG_MAX_BYTES:
                DIAG_LOG.write_bytes(DIAG_LOG.read_bytes()[-(DIAG_MAX_BYTES // 2):])
            return
        if size <= DIAG_FILE_BYTES:
            return
        base = str(DIAG_LOG)
        n = keep
        while os.path.exists("%s.%d" % (base, n + 1)):   # generations a fuller disk can't keep
            os.remove("%s.%d" % (base, n + 1))
            n += 1
        for g in range(keep - 1, 0, -1):
            if os.path.exists("%s.%d" % (base, g)):
                os.replace("%s.%d" % (base, g), "%s.%d" % (base, g + 1))
        os.replace(base, base + ".1")
    except OSError:
        pass

def _diag_writer_loop():
    """Drain _DIAG_Q to disk in batches; rotate at the cap; never raises."""
    while True:
        _loop_cpu("diagwrite")
        _DIAG_Q_EV.wait(DIAG_FLUSH_S)
        _DIAG_Q_EV.clear()
        batch = []
        while _DIAG_Q:
            batch.append(_DIAG_Q.popleft())
        if not batch:
            continue
        _diag_rotate()
        try:
            with open(DIAG_LOG, "a") as f:
                f.write("\n".join(batch) + "\n")
        except OSError:
            pass

DIAG_FLOOD_MAX = 10          # max /diag entries per KIND per second — see _diag_record
_DIAG_RATE = {}              # kind -> (window start ts, written this window, suppressed)


def _diag_record(kind, text, data=None, to_disk=True):
    """Push a structured entry to the /diag ring AND the on-disk log (durable backup
    that survives a restart / an offline period — no internet needed to write it).

    `to_disk=False` keeps it in the ring only. For anything that fires per BEAT — the router's
    storage is flash, and an open/append/close at 1-2 Hz all night is both a real cost on a MIPS
    core and avoidable wear. Ring-only records are still served by GET /diag (JSON); they just
    don't survive a restart, which is the correct trade for a trace you collect during a run."""
    ts = time.time()
    # Per-kind flood guard. The ring holds 900 entries and GET /diag shows the last 200, so ANY
    # caller stuck in a fast loop erases the diagnostic history within seconds — and fills the
    # on-disk log with it. Live 2026-09-13: a flag that armed and disarmed itself every 20ms
    # made the /diag view 200 consecutive AUDIO-DIM-DECIDE lines spanning FOUR SECONDS, which is
    # precisely why that bug could not be read off the logs at all.
    #
    # So bound every kind to DIAG_FLOOD_MAX entries per second. Past that they are counted, not
    # written, and the next entry of that kind carries the count — so a flood becomes one loud
    # line instead of an erased ring. Deliberately generic rather than a gap argument at the one
    # call site that has bitten us: the next runaway logger will be somewhere else.
    # 10/s is far above anything healthy here (the busiest real kinds fire per beat, 1-2 Hz).
    drop = None
    with _DIAG_LOCK:
        win, n, sup = _DIAG_RATE.get(kind, (0.0, 0, 0))
        if ts - win >= 1.0:
            if sup:
                drop = sup           # the window that just closed had suppressed entries
            win, n, sup = ts, 0, 0
        if n >= DIAG_FLOOD_MAX:
            _DIAG_RATE[kind] = (win, n, sup + 1)
            return
        _DIAG_RATE[kind] = (win, n + 1, sup)
        if drop:
            text = f"[{drop} {kind} entries suppressed in the previous second] " + text
        _DIAG_RING.append({"ts": ts, "kind": kind, "text": text, "data": data or {}})
    if to_disk:
        _diag_write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))} {kind} {text}")

