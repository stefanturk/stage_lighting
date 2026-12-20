# ── History that survives a power-off (2026-09-28) ─────────────────────────────────────────
# The ring above lives in RAM, so a power cut used to wipe the Health panel. This keeps what the
# panel SHOWS -- its tile series, the timeline events and the TAP dots -- on the SD card, for the
# last HIST_KEEP_S of ON-time across however many power-ons that took.
#
# One folder per power-on under telemetry/, named by its start (ms since the epoch):
#   meta.json    t0_wall, sample_s, the series names in record order
#   samples.f32  append-only; one record per ring sample, len(series) native float32s. The grid
#                is the ring's (t = i * sample_s), so a record needs no timestamp.
#   events.jsonl, taps.jsonl   append-only, the ring entries as written
# A thread appends what is new every HIST_FLUSH_S and fsyncs, so a power cut loses at most that
# much; a restart (deploy, Restart button, systemd stop) flushes first and loses nothing.
# _tm_event still never touches the disk -- the writer copies from the rings on its own thread.
HIST_SERIES = ("audio_backlog_s", "probe_miss_pct", "proc_cpu_pct", "flush_hz",
               "bridge_rtt_ms", "bpm", "dmx_hz")
HIST_KEEP_S = 48 * 3600
HIST_FLUSH_S = 60.0
HIST_DIR = Path(__file__).parent / "telemetry"
_HIST = {"root": None, "dir": None, "seq": 0, "ev_last": None, "tap_last": None,
         "err": None, "past_key": None, "past": None}
_HIST_LOCK = threading.Lock()


def _hist_sessions(root):
    """[(start_ms, path)] of every saved power-on under root, oldest first."""
    out = []
    try:
        for d in root.iterdir():
            if d.is_dir() and d.name.isdigit():
                out.append((int(d.name), d))
    except OSError:
        pass
    return sorted(out)


def _hist_meta(d):
    try:
        m = json.loads((d / "meta.json").read_text())
        if m.get("series") and m.get("sample_s"):
            return m
    except (OSError, ValueError):
        pass
    return None


def _hist_len(d, meta):
    """Whole records in samples.f32. A power cut can leave a torn last record; it is ignored."""
    try:
        return (d / "samples.f32").stat().st_size // (4 * len(meta["series"]))
    except OSError:
        return 0


def _hist_prune(root, keep_s=HIST_KEEP_S):
    """Delete whole power-ons that lie entirely beyond keep_s of on-time, newest counted first.
    A folder with no readable meta.json (a power cut in its first instant) goes too."""
    on = 0.0
    for _ms, d in reversed(_hist_sessions(root)):
        m = _hist_meta(d)
        if m is None or on >= keep_s:
            shutil.rmtree(d, ignore_errors=True)
            continue
        on += _hist_len(d, m) * float(m["sample_s"])


def _hist_new_entries(ring, key):
    """Entries of `ring` (a deque of lists, time-ordered) not yet written, found by identity.
    If the last written one has been evicted, anything newer than its time."""
    items = list(ring)
    last = _HIST[key]
    if last is None:
        return items
    for i in range(len(items) - 1, -1, -1):
        if items[i] is last:
            return items[i + 1:]
    return [e for e in items if e[0] > last[0]]


def _history_flush():
    """Append everything new to the current power-on's files. Never raises."""
    d = _HIST["dir"]
    if d is None or _TM is None:
        return
    with _HIST_LOCK:
        try:
            with _TM._lock:
                seq, n = _TM.seq, _TM.n
                first = max(_HIST["seq"], seq - n)
                count = seq - first
                start = first % n
                cols = []
                for name in HIST_SERIES:
                    buf = _TM._buf[name]
                    cols.append(buf[start:start + count] if start + count <= n
                                else buf[start:] + buf[:start + count - n])
            rec = array.array('f')
            # Samples the ring overwrote before they were saved (only possible if this thread
            # stalled for the whole ring depth) are kept as "not available", so the grid holds.
            rec.extend([-1.0] * (len(HIST_SERIES) * (first - _HIST["seq"])))
            for k in range(count):
                for c in cols:
                    rec.append(c[k])
            with _TM_LOCK:
                ev_src = _hist_new_entries(_TM_EVENTS, "ev_last")
                tap_src = _hist_new_entries(_TM_TAPS, "tap_last")
                evs = [list(e) for e in ev_src]
                taps = [list(t) for t in tap_src]
            # Each file's marker moves only once ITS write landed, so a failed write is retried
            # next time and never repeated for a file that did make it.
            def _mark_samples():
                _HIST["seq"] = seq

            def _mark_events():
                if ev_src:
                    _HIST["ev_last"] = ev_src[-1]

            def _mark_taps():
                if tap_src:
                    _HIST["tap_last"] = tap_src[-1]
            for fname, data, mark in (
                    ("samples.f32", rec.tobytes(), _mark_samples),
                    ("events.jsonl", "".join(json.dumps(e) + "\n" for e in evs).encode(),
                     _mark_events),
                    ("taps.jsonl", "".join(json.dumps(t) + "\n" for t in taps).encode(),
                     _mark_taps)):
                if data:
                    with open(d / fname, "ab") as f:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                mark()
        except Exception as e:
            if _HIST["err"] != repr(e):
                _HIST["err"] = repr(e)
                print("[history] could not save: %r" % (e,))


def _history_loop():
    while True:
        time.sleep(HIST_FLUSH_S)
        _history_flush()


def _history_start(root):
    """Open this power-on's folder and start the writer. root=None leaves history off."""
    if root is None:
        return
    try:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        _hist_prune(root)
        d = root / str(int(_TM_T0_WALL * 1000))
        d.mkdir(exist_ok=True)
        (d / "meta.json").write_text(json.dumps({
            "t0_wall": round(_TM_T0_WALL, 3), "sample_s": _TM.sample_s if _TM else TM_SAMPLE_S,
            "series": list(HIST_SERIES)}))
    except OSError as e:
        print("[history] off: %r" % (e,))
        return
    _HIST["root"], _HIST["dir"] = root, d
    threading.Thread(target=_history_loop, daemon=True, name="history").start()
    print("[history] saving to %s (keeps %.0fh of on-time)" % (d, HIST_KEEP_S / 3600.0))


def _hist_decimate(flat, stride, use_max):
    if stride <= 1:
        return list(flat)
    if use_max:
        return [max(flat[k:k + stride]) for k in range(0, len(flat), stride)]
    return [sum(flat[k:k + stride]) / len(flat[k:k + stride]) for k in range(0, len(flat), stride)]


def _hist_jsonl(path, t_from):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue            # the torn last line of a power cut
                if isinstance(e, list) and e and e[0] >= t_from:
                    out.append(e)
    except OSError:
        pass
    return out


def _history_past(max_points=TM_MAX_POINTS):
    """GET /metrics?past=1: every earlier power-on still inside HIST_KEEP_S of on-time (this one
    counted first), oldest first, decimated together to about max_points samples. The oldest may
    be trimmed to its last part; start_s says where its kept part begins, in its own seconds.

    Past power-ons never change, so the answer is cached until the file list changes or ten
    minutes pass (the trim moves as this power-on grows)."""
    root, cur = _HIST["root"], _HIST["dir"]
    if root is None:
        return []
    past = [(ms, d) for ms, d in _hist_sessions(root) if d != cur]
    key = (tuple(ms for ms, _d in past), int(_tm_rel() // 600))
    if _HIST["past_key"] == key and _HIST["past"] is not None:
        return _HIST["past"]
    budget = HIST_KEEP_S - _tm_rel()
    keep = []
    for _ms, d in reversed(past):
        if budget <= 0:
            break
        m = _hist_meta(d)
        if m is None:
            continue
        n = _hist_len(d, m)
        ss = float(m["sample_s"])
        skip = max(0, n - int(budget / ss))
        budget -= n * ss
        if n > skip:
            keep.append((d, m, n, skip))
    keep.reverse()
    total = sum(n - skip for _d, _m, n, skip in keep)
    stride = max(1, int(math.ceil(total / float(max_points)))) if total else 1
    out = []
    for d, m, n, skip in keep:
        names, ss = m["series"], float(m["sample_s"])
        try:
            with open(d / "samples.f32", "rb") as f:
                raw = f.read(n * 4 * len(names))
        except OSError:
            continue
        arr = array.array('f')
        arr.frombytes(raw)
        series = {}
        for j, name in enumerate(names):
            col = arr[j::len(names)][skip:]
            series[name] = [round(x, 4) for x in
                            _hist_decimate(col, stride, name in TM_SERIES_MAX)]
        start_s = skip * ss
        out.append({"t0_wall": m.get("t0_wall"), "sample_s": ss, "stride": stride,
                    "start_s": start_s, "dur_s": n * ss, "series": series,
                    "events": _hist_jsonl(d / "events.jsonl", start_s),
                    "taps": _hist_jsonl(d / "taps.jsonl", start_s)})
    _HIST["past_key"], _HIST["past"] = key, out
    return out


def _metrics_payload(since=0, events_only=False, engine=None):
    """The GET /metrics body. Incremental by default — at 1Hz sampling and a 2s poll this is
    two samples of 17 floats, regardless of how deep the ring is. With an engine it also
    carries the Health panel's `health` block (SceneEngine.health_summary)."""
    now = time.monotonic()
    out = {
        "t0_wall": round(_TM_T0_WALL, 3),
        "now_rel": round(_tm_rel(now), 3),
        "uptime_s": round(_tm_rel(now), 1),
        "sample_s": _TM.sample_s if _TM else TM_SAMPLE_S,
        "window_s": _TM.window_s if _TM else TM_WINDOW_S,
        "names": list(TM_SERIES),
        "sim_devices": bool(sw._SIM_WIRE),
    }
    with _TM_LOCK:
        # Open intervals are serialized with their duration SO FAR, flagged so the UI can
        # draw them as still running rather than as a finished bar of the wrong length.
        events = []
        for e in _TM_EVENTS:
            if e[6]:
                events.append(e[:4] + [round(max(0.0, _tm_rel(now) - e[0]), 3), e[5], 1])
            else:
                events.append(list(e))
        # All of them, every poll: at most TM_TAPS_MAX pairs, and usually a handful. Cheaper
        # than teaching the incremental `since` a second clock.
        out["taps"] = [list(x) for x in _TM_TAPS]
    out["events"] = events
    if engine is not None:
        try:
            out["health"] = engine.health_summary()
        except Exception as e:
            out["health"] = {"error": repr(e)}
        try:
            out["air"] = engine.air_status()
        except Exception as e:
            out["air"] = {"error": repr(e)}
    if not events_only and _TM is not None:
        out.update(_TM.snapshot(since))
    return out


def _diag_bulb_trend(ip, n=8, worker_driven=False):
    """Compact 'last n samples' trend for one bulb pulled from the ring: SNR history
    and packets/sec history. Lets a DROP line carry its own before-picture.

    worker_driven: this address's frames are sent by a strip WORKER process, not by us, so
    _TX_PKTS (which only counts the parent's own sendto) knows nothing about it and would read
    0.0/s. That reads as "we stopped sending to it" on the exact line where that matters most,
    when in fact the workers were streaming at ~40Hz. Print '?' instead — the same treatment the
    already-dead lease=/snr= readouts get. Fixing it properly means plumbing the workers'
    _TX_STRIP_FRAMES back per-IP, which is a separate job."""
    snrs, pps = [], []
    with _DIAG_LOCK:
        for e in list(_DIAG_RING)[-80:]:
            if e.get("kind") != "SAMPLE":
                continue
            b = e.get("data", {}).get("bulbs", {}).get(ip)
            if not b:
                continue
            snrs.append(b.get("snr"))
            pps.append(b.get("pps"))
    snrs, pps = snrs[-n:], pps[-n:]
    fmt = lambda xs: "→".join("?" if x is None else str(x) for x in xs) or "—"
    tx = "?" if worker_driven else fmt(pps)
    return f"snr[{fmt(snrs)}] tx/s[{tx}]"

def _ip_to_mac():
    """ip -> mac, from DHCP leases first then the ARP table — so we can still name a
    bulb that answers LAN while holding no current lease (a key drop signature)."""
    m = {ip: mac for mac, ip in _dhcp_leases()}
    try:
        with open("/proc/net/arp") as f:
            for line in f:
                p = line.split()
                if len(p) >= 4 and p[2] == "0x2" and not p[0].startswith("127."):
                    m.setdefault(p[0], p[3].lower())
    except OSError:
        pass
    return m

def _net_snapshot():
    """Router-only ground truth of who is ACTUALLY on the AP: DHCP leases, the LAN
    ARP table, and the association list of EVERY wifi interface. Explains a bulb that
    answers LAN but shows no lease/SNR — associated to a different radio, a static IP,
    or only a stale ARP entry. Read-only; adds no 2.4 GHz traffic of its own."""
    snap = {"on_router": _on_router(), "leases": [], "arp": [], "wifi": {}, "ifaces": []}
    if not _on_router():
        return snap
    snap["leases"] = [{"mac": m, "ip": ip} for m, ip in _dhcp_leases()]
    try:
        with open("/proc/net/arp") as f:
            for line in list(f)[1:]:
                p = line.split()
                if len(p) >= 6 and p[0].startswith("192.168.8."):
                    snap["arp"].append({"ip": p[0], "flags": p[2],
                                        "mac": p[3].lower(), "dev": p[-1]})
    except OSError:
        pass
    try:
        out = subprocess.check_output(["iwinfo"], universal_newlines=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
        ifaces = re.findall(r'^(\S+)\s+ESSID', out, re.MULTILINE)
    except (OSError, subprocess.SubprocessError):
        ifaces = []
    snap["ifaces"] = ifaces or [_wifi_iface()]
    for ifc in snap["ifaces"]:
        try:
            al = subprocess.check_output(["iwinfo", ifc, "assoclist"],
                                         universal_newlines=True,
                                         stderr=subprocess.DEVNULL, timeout=5)
            snap["wifi"][ifc] = [m.lower() for m in
                                 re.findall(r'^([0-9A-Fa-f:]{17})', al, re.MULTILINE)]
        except (OSError, subprocess.SubprocessError):
            snap["wifi"][ifc] = []
    return snap

def _ap_log_for_mac(mac, lines=400):
    """Router-only: pull recent hostapd/kernel log lines mentioning a bulb's MAC
    (deauth/disassoc reason codes, auth failures) — the AP's side of the story when
    a bulb drops. Empty off-router or on error."""
    if not mac or not _on_router():
        return []
    try:
        out = subprocess.check_output(["logread", "-l", str(lines)],
                                      universal_newlines=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    m = mac.lower()
    return [ln.strip() for ln in out.splitlines() if m in ln.lower()][-12:]

def _iface_broadcasts():
    """Return list of (src_ip, broadcast_ip) for all active non-loopback IPv4 interfaces."""
    results = []
    try:
        out = subprocess.check_output(['ip', 'addr', 'show'], universal_newlines=True,
                                      stderr=subprocess.DEVNULL)
        for m in re.finditer(r'inet (\d+\.\d+\.\d+\.\d+)/\d+ brd (\d+\.\d+\.\d+\.\d+)', out):
            src, brd = m.group(1), m.group(2)
            if not src.startswith('127.'):
                results.append((src, brd))
    except Exception:
        pass
    if not results:
        # macOS fallback
        try:
            out = subprocess.check_output(['ifconfig'], universal_newlines=True,
                                          stderr=subprocess.DEVNULL)
            for m in re.finditer(r'inet (\d+\.\d+\.\d+\.\d+).*broadcast (\d+\.\d+\.\d+\.\d+)', out):
                src, brd = m.group(1), m.group(2)
                if not src.startswith('127.'):
                    results.append((src, brd))
        except Exception:
            pass
    if not results:
        results.append(('', '255.255.255.255'))
    return results

def _bridge_prefixes():
    """settings.bridge_prefixes, the subnets reached across the router's bridge (see discover_govee).

    With no setting, the Pi/router keep the house wifi's 192.168.68. as always. A Mac gets none
    (2026-12-06): it sits on the lights' own wifi, nothing on its side relays a bridged light's
    reply to it, and a default sweep there only sprays 1024 probes at whatever house it is in."""
    default = [] if sys.platform == "darwin" else ["192.168.68."]
    return [p for p in load_settings().get('bridge_prefixes', default) if p]


def _iface_addr(name):
    """(src_ip, broadcast_ip, prefix) of interface `name`, or None. Linux `ip`, then macOS `ifconfig`."""
    try:
        out = subprocess.check_output(['ip', 'addr', 'show', name],
                                      universal_newlines=True, stderr=subprocess.DEVNULL)
        m = re.search(r'inet (\d+\.\d+\.\d+\.\d+)/\d+ brd (\d+\.\d+\.\d+\.\d+)', out)
        if m:
            src, brd = m.group(1), m.group(2)
            return src, brd, src.rsplit('.', 1)[0] + '.'
    except Exception:
        pass
    try:
        out = subprocess.check_output(['ifconfig', name], universal_newlines=True,
                                      stderr=subprocess.DEVNULL)
        m = re.search(r'inet (\d+\.\d+\.\d+\.\d+).*broadcast (\d+\.\d+\.\d+\.\d+)', out)
        if m:
            src, brd = m.group(1), m.group(2)
            return src, brd, src.rsplit('.', 1)[0] + '.'
    except Exception:
        pass
    return None


def _default_route_iface():
    """The interface the default route leaves by ("en0", "wlan0"), or None."""
    for cmd, pat in ((['ip', 'route', 'show', 'default'], r'\bdev (\S+)'),
                     (['route', '-n', 'get', 'default'], r'interface:\s*(\S+)')):
        try:
            out = subprocess.check_output(cmd, universal_newlines=True,
                                          stderr=subprocess.DEVNULL, timeout=3)
        except Exception:
            continue
        m = re.search(pat, out)
        if m:
            return m.group(1)
    return None


def _lan_iface():
    """Return (src_ip, broadcast_ip, prefix) for the the rig's router LAN interface
    (br-lan on the GL.iNet router), or None when it can't be found. Used to scope discovery
    to the LAN so we never broadcast to, grab, or spray bulbs on the WAN/house side.
    `prefix` is e.g. "192.168.8.". Honors settings.lan_iface (default "br-lan").

    Without a LAN, allowed_prefixes collapses to bridge_prefixes alone, so discovery REJECTS
    every responder on the actual stage LAN and the rig comes up empty (measured 2026-09-10 and
    again 2026-12-06 on the Mac app: 4 lights in the ARP table, 0 found). The tempting
    workaround is to add the LAN's own prefix to bridge_prefixes, and it is a trap:
    bridge_prefixes also picks the tighter STRIP_WATCH_MISSES_BRIDGE threshold. So when no
    lan_iface is set and there is no br-lan (a Mac, a fresh Pi), the interface the default
    route leaves by is the LAN: the network this computer is actually on. Looked up per
    call, so switching wifi is followed on the next scan."""
    settings = load_settings()
    name = settings.get('lan_iface', 'br-lan')
    got = _iface_addr(name)
    if got is None and 'lan_iface' not in settings:
        route = _default_route_iface()
        if route and route != name:
            got = _iface_addr(route)
    return got

# True when the server only listens on this computer (the Mac app, unless phone access is on).
# mac/launcher.py sets it. Nothing else can open a localhost address, so the Admin QR hides then.
LISTEN_LOCAL_ONLY = False


def _dash_address(port):
    """The address to put in the Admin "Play on this device" QR, or None when nobody else can
    open it: None when the server listens on this computer only, and None when no LAN address is
    found. The address is the one the default route leaves by (what _lan_iface finds), as a plain
    IP, never a .lan or .local name (a phone often cannot resolve those)."""
    if LISTEN_LOCAL_ONLY:
        return None
    try:
        got = _lan_iface()
    except Exception:
        got = None
    if not got or not got[0] or str(got[0]).startswith('127.'):
        return None
    return "http://%s:%d/" % (got[0], int(port))


# The router's client-mode ("bridge") interface, by name. sta1 is what this GL.iNet actually
# calls it — verified live 2026-09-16, `wireless.sta.ifname='sta1'` on radio1. The other two are
# the names other OpenWrt/GL builds use, kept so a re-flash or a different box still self-detects.
# settings.bridge_iface overrides the lot.
BRIDGE_IFACE_CANDIDATES = ('sta1', 'wlan-sta0', 'apcli0')

# Ceiling on the bridged unicast sweep (see _bridge_sweep_targets). A /22 uplink — which is what
# the home network hands out — is 1016 host addresses, and sweeping all of them would make every Map
# scan a multi-second flood of someone else's network for no added reach in practice. 512 is two
# /24s' worth: enough for a normal home LAN, bounded enough to stay polite.
BRIDGE_SWEEP_MAX = 512
# Gap between probes. The sweep leaves the Pi over ETHERNET and crosses to the bridged net over
# the router's 5GHz uplink, so unlike an on-LAN broadcast it never touches the 2.4GHz air the
# lights live in — but it is still a stranger's network, so it goes out paced rather than burst.
BRIDGE_SWEEP_PACE_S = 0.002

def _bridge_sweep_targets(prefixes, cap=BRIDGE_SWEEP_MAX, skip=()):
    """Every host address (.1-.254) under each /24-shaped prefix, in order, capped at `cap`.

    Why a sweep is needed at all: a bridged light sits behind the router's NAT, so a broadcast
    cannot reach it (broadcasts do not cross a routed boundary) and it never appears in
    _arp_ips() either (ARP only ever holds hosts on the rig's own wire). A unicast probe is the
    only one that arrives. Verified on the rig 2026-09-16: a UDP round trip from the Pi to a
    third-party host on the bridged subnet comes home through the router's NAT on conntrack.

    That covers getting a probe OUT. Getting the reply BACK needs a router change this file
    cannot make: a Govee device answers on fixed port 4002, not on the port the probe came from
    (measured against a live rope 2026-09-16), so its reply does not match the conntrack entry
    the probe created and arrives at the router's own uplink address instead, where nothing
    relays it. A DNAT redirect on the router completes the path.
    Until that is applied, this sweep is addressed correctly and still hears nothing back."""
    out = []
    for p in prefixes:
        # Only a full three-octet prefix names a sweepable /24. A shorter one ("192.168.")
        # would describe 65k addresses, and expanding it here is not what the caller meant.
        if not p.endswith('.') or p.count('.') != 3:
            continue
        for host in range(1, 255):
            ip = "%s%d" % (p, host)
            if ip in skip:
                continue
            out.append(ip)
            if len(out) >= cap:
                return out
    return out

def _bridge_iface_prefixes(name=None):
    """Auto-detect the subnet(s) of the router's wireless-uplink interface — the "bridge" to
    whatever other wifi its Govee bulbs happen to live on (a different venue's home network,
    someone else's router, etc.) — as dotted-octet prefixes discover_govee() already understands
    (e.g. ["192.168.68.", "192.168.69."] for a /22). No one has to type a subnet in: this reads
    the interface's live IP/CIDR instead. Honors settings.bridge_iface; with that unset it tries
    BRIDGE_IFACE_CANDIDATES in order and takes the first that answers.

    Returns [] if no candidate exists/is up — which is the normal case on the Pi, where the rig
    reaches the bridged subnet through the router rather than over an interface of its own, so
    settings.bridge_prefixes has to be set by hand there. Also [] for anything wider than a /16
    (almost certainly not a home LAN — bail rather than accidentally scanning a huge range)."""
    names = [name] if name else list(BRIDGE_IFACE_CANDIDATES)
    for name in names:
        got = _bridge_iface_prefixes_one(name)
        if got:
            return got
    return []

def _bridge_iface_prefixes_one(name):
    """_bridge_iface_prefixes for exactly one interface name."""
    try:
        out = subprocess.check_output(['ip', '-4', 'addr', 'show', name],
                                      universal_newlines=True, stderr=subprocess.DEVNULL)
    except Exception:
        return []
    return _prefixes_from_ip_addr(out)


def _prefixes_from_ip_addr(out):
    """`ip -4 addr show <iface>` output -> dotted-octet prefixes covering its subnet. [] for no
    address, or anything wider than a /16. See _bridge_iface_prefixes."""
    try:
        m = re.search(r'inet (\d+\.\d+\.\d+\.\d+)/(\d+)', out or "")
        if not m:
            return []
        ip_str, bits = m.group(1), int(m.group(2))
        if bits < 16:
            return []
        if bits >= 24:
            return ['.'.join(ip_str.split('.')[:3]) + '.']
        net = ipaddress.ip_network(f"{ip_str}/{bits}", strict=False)
        prefixes = []
        cur = int(net.network_address)
        last = int(net.broadcast_address)
        while cur <= last:
            prefixes.append('.'.join(str(ipaddress.ip_address(cur)).split('.')[:3]) + '.')
            cur += 256
        return prefixes
    except Exception:
        return []

def _ensure_bridge_prefixes_detected():
    """Merge any newly-detected bridge subnet (see _bridge_iface_prefixes) into
    settings.bridge_prefixes so a router freshly bridged to a different wifi — a new venue, a
    friend's network — gets its bulbs found on the next Map session without anyone typing a
    subnet in by hand. Call at the start of a mapping session. No-op (no extra write) if nothing
    new was detected.

    On the Pi there is no uplink interface to read (the router holds it), so this asks the
    router instead -- see _router_uplink_prefixes. Until 2026-09-28 it silently did nothing on
    the Pi, and at Bryan's (a /22, 192.168.68-71.x) any light handed a 69-71 address was
    invisible to the rig."""
    detected = _bridge_iface_prefixes() or _router_uplink_prefixes()
    if not detected:
        return
    existing = _bridge_prefixes()
    new = [p for p in detected if p not in existing]
    if not new:
        return
    print(f"[Map] Detected new bridge subnet(s) {new} — adding to bridge_prefixes")
    def _merge(data):
        data['bridge_prefixes'] = existing + new
    mutate_settings(_merge)

# Cached (SSID, SSID) for the two networks a light can be reached over, plus the monotonic time
# it was read. SSIDs change roughly never — only when the router is re-bridged to a different
# venue's wifi — so a long TTL is right and the uci subprocess never lands in a hot path.
_WIFI_NAMES_CACHE = None
_WIFI_NAMES_TTL_S = 300.0

def _wifi_names():
    """Human names for the two networks the rig's lights can sit on, for the Devices panel.

    Returns {"local": <ap ssid>, "bridged": <upstream ssid or None>}. "Local" is the router's own
    access point — the one the rig hosts, normally "the rig's router". "Bridged" is the network the
    router is joined to as a client (wireless.*.mode='sta'), e.g. a house wifi whose bulbs are
    reachable through settings.bridge_prefixes.

    Read from OpenWrt's uci, because that is where the SSIDs actually live and there is no API
    for them. Every failure mode — no uci (running on a laptop or in --sim), a vendor build that
    names its sections differently, a router with no upstream at all — falls back to None, and
    the caller shows "Local"/"Bridged" instead. Never raises."""
    global _WIFI_NAMES_CACHE
    hit = _WIFI_NAMES_CACHE
    if hit is not None and time.monotonic() - hit[0] < _WIFI_NAMES_TTL_S:
        return hit[1]
    names = {"local": None, "bridged": None}
    try:
        out = subprocess.run(["uci", "-q", "show", "wireless"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=3.0).stdout.decode("utf-8", "replace")
        names = _parse_wifi_names(out)
    except Exception:
        pass                      # not an OpenWrt box, or uci is unavailable — fall back to labels
    _WIFI_NAMES_CACHE = (time.monotonic(), names)
    return names

def _parse_wifi_names(out):
    """_wifi_names' parser, split out so the same `uci -q show wireless` text can come from the
    router over SSH (see read_router_bridge) — on the Pi there is no local uci to run."""
    names = {"local": None, "bridged": None}
    try:
        # uci prints one flat "wireless.<section>.<option>='value'" line per option, so collect
        # each section's options and then pick sections by role rather than by section NAME —
        # names are vendor-specific (default_radio0, guest2g, sta, ...) and can't be relied on.
        secs = {}
        for line in out.splitlines():
            key, _, val = line.partition('=')
            parts = key.split('.')
            if len(parts) != 3 or parts[0] != 'wireless':
                continue
            secs.setdefault(parts[1], {})[parts[2]] = val.strip().strip("'")
        for opts in secs.values():
            if opts.get('disabled') == '1' or not opts.get('ssid'):
                continue
            mode = opts.get('mode')
            # The guest AP is a real enabled AP too, so require the LAN network — that is the one
            # the lights are actually on.
            if mode == 'ap' and opts.get('network') == 'lan' and not names["local"]:
                names["local"] = opts['ssid']
            elif mode == 'sta' and not names["bridged"]:
                names["bridged"] = opts['ssid']
    except Exception:
        pass
    return names

def _device_net(ip, bridge_prefixes=None):
    """Which network a light's ip sits on: 'bridged' if it falls under one of
    settings.bridge_prefixes, otherwise 'local' (the rig's own AP). Same test the scanner and the
    strip watchdog already use — see discover_govee / _strip_watchdog_loop."""
    if bridge_prefixes is None:
        bridge_prefixes = _bridge_prefixes()
    return "bridged" if any(ip.startswith(p) for p in bridge_prefixes) else "local"

def _arp_ips():
    """Return IPs of complete ARP entries (flags=0x2) — recently-seen LAN devices."""
    ips = []
    try:
        with open('/proc/net/arp') as f:
            for line in f:
                parts = line.split()
                # Format: IP HW_type Flags HW_addr Mask Device
                if len(parts) >= 6 and parts[2] == '0x2' and not parts[0].startswith('127.'):
                    ips.append(parts[0])
    except Exception:
        pass
    return ips

def _arp_macs():
    """ip -> mac from this machine's own ARP table, complete entries only. Unlike _ip_to_mac
    it never consults DHCP leases: the clash watch needs the MAC that is ANSWERING for an
    address right now, not the one the router last handed it to."""
    m = {}
    try:
        with open('/proc/net/arp') as f:
            for line in f:
                p = line.split()
                if len(p) >= 4 and p[2] == '0x2' and not p[0].startswith('127.'):
                    m[p[0]] = p[3].lower()
    except OSError:
        pass
    return m

DHCP_LEASES = "/tmp/dhcp.leases"

def _dhcp_leases():
    """Return list of (mac_lower, ip) from the router's DHCP lease file.
    Empty off-router (file absent)."""
    out = []
    try:
        with open(DHCP_LEASES) as f:
            for line in f:
                p = line.split()
                if len(p) >= 3:
                    out.append((p[1].lower(), p[2]))
    except OSError:
        pass
    return out

def govee_lan_off(discovered_ips):
    """Govee bulbs that hold a DHCP lease (on Wi-Fi) but did NOT answer the LAN
    scan — i.e. LAN Control is turned off in the Govee app. Bulbs are identified
    by MAC OUI prefix from settings.govee_ouis (default 5c:e7:53). Returns a list
    of {"ip", "mac"}. Empty when off-router or when no OUIs configured."""
    ouis = [o.lower() for o in load_settings().get('govee_ouis', ['5c:e7:53'])]
    if not ouis:
        return []
    on_lan = set(discovered_ips or [])
    seen, result = set(), []
    for mac, ip in _dhcp_leases():
        if ip in on_lan or ip in seen:
            continue
        if any(mac.startswith(o) for o in ouis):
            seen.add(ip)
            result.append({"ip": ip, "mac": mac})
    return result

LAN_OFF_BURST_ROUNDS = 5   # how many back-to-back probes a "LAN Control is off" verdict costs.
# Why a BURST rather than a long wait. Measured on the rig 2026-09-21, probing all 11 mapped
# devices from the AP, 12 bursts of 5 each: a device with LAN Control ON never missed a whole
# burst — 0/12 for every one of the nine live devices — even though single-probe loss ran as
# high as 16.7% on one of them and 8.3% on another. The two bulbs with LAN Control OFF missed
# every burst (12/12) and every single probe (0/60). The separation is total. So five
# consecutive misses is positive PROOF, not a guess, and that is what lets the UI name the
# fault in seconds instead of waiting out a five-minute timer that proved nothing either way.


# Extra listening time after a burst when any address sits on the bridge. The burst's own
# windows were tuned on the rig's AP, where replies land in ~28ms. At a venue (2026-09-25,
# Bryan's) bridged lights answered in 0.5-2.5s, so a healthy one routinely replied AFTER the
# last 0.3s window closed -- and "never answered a burst" is what quiets a bulb and names a fault.
BRIDGE_REPLY_TAIL_S = 2.5


def _govee_probe_burst(ips, rounds=LAN_OFF_BURST_ROUNDS, wait_s=0.3, tail_s=None):
    """Fire `rounds` back-to-back unicast Govee scans at every ip and report who NEVER answered.

    Returns (silent_set, asked). `asked` is False when the discovery lock was busy or port 4002
    was unavailable, so no probe ever reached the wire — the same "never asked" vs "asked and
    heard nothing" distinction discover_govee's none_on_skip exists for. A fault must never be
    named from a burst we did not actually send.

    Every ip shares the same rounds, so one call costs ~rounds * wait_s no matter how many
    devices are faulted. That is deliberate: this holds _discovery_lock, which the 1.5s strip
    watchdog also needs, so the cost must not scale with the number of faults.
    """
    ips = [ip for ip in ips if ip and not is_dmx(ip)]     # a DMX fixture cannot answer a scan
    if not ips:
        return set(), True
    if tail_s is None:
        tail_s = BRIDGE_REPLY_TAIL_S if _count_bridged(ips) else 0.0
    if not _discovery_lock.acquire(timeout=2.0):
        return set(), False
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except (AttributeError, OSError):
            pass
        sock.settimeout(0.1)
        try:
            sock.bind(('', 4002))
        except OSError:
            sock.close()
            return set(), False
        msg = json.dumps({"msg": {"cmd": "scan",
                                  "data": {"account_topic": "reserve"}}}).encode()
        heard = set()
        try:
            for _ in range(rounds):
                for ip in ips:
                    try:
                        sock.sendto(msg, (ip, 4001))
                    except OSError:
                        pass        # one unroutable address must not end the burst
                deadline = time.time() + wait_s
                while time.time() < deadline:
                    try:
                        _data, addr = sock.recvfrom(4096)
                    except OSError:
                        continue    # includes the per-recv timeout
                    heard.add(addr[0])
            # Late replies from slow bridged lights -- see BRIDGE_REPLY_TAIL_S. Ends early the
            # moment everyone has answered, so a healthy rig pays nothing for it.
            deadline = time.time() + tail_s
            while time.time() < deadline and any(ip not in heard for ip in ips):
                try:
                    _data, addr = sock.recvfrom(4096)
                except OSError:
                    continue
                heard.add(addr[0])
        finally:
            sock.close()
        return {ip for ip in ips if ip not in heard}, True
    finally:
        _discovery_lock.release()


def _icmp_alive(ip, timeout_s=1.0):
    """True when `ip` answers a single ICMP echo. Best-effort — False on any error.

    The point is to tell two confirmed faults apart when there is no AP association table to
    consult. On the router `read_wifi_signal()` answered that authoritatively; on the Pi it is
    structurally empty (iwinfo lives on the router, and the Pi is not the AP), so every fault
    was landing in `dropped` and the "LAN Control is off" case had become invisible — which is
    exactly the fault that keeps happening: a bulb yanked off power comes back on Wi-Fi with
    LAN Control switched off in its own firmware, pings perfectly, and answers no Govee probe
    ever again until it is re-enabled in the Govee app. Ping is the one signal the Pi does have
    that separates "still on the network, not talking to us" from "gone".

    One packet, one second, and only for devices already confirmed faulty (at most a handful,
    once every 30s), so it adds no meaningful traffic to the air the lights use."""
    try:
        return subprocess.call(
            ['ping', '-c', '1', '-W', str(max(1, int(round(timeout_s)))), ip],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    except Exception:
        return False

def _wifi_iface():
    """The AP's 2.4 GHz interface for signal readings (override settings.wifi_iface)."""
    return load_settings().get('wifi_iface', 'wlan0')

# First line of each station block in `iwinfo <iface> assoclist`, e.g.
#   5C:E7:53:FA:5D:14  -58 dBm / -82 dBm (SNR 24)  4000 ms ago
_ASSOC_RE = re.compile(
    r'^([0-9A-Fa-f:]{17})\s+(-?\d+)\s*dBm\s*/\s*(-?\d+)\s*dBm(?:\s*\(SNR\s*(\d+)\))?',
    re.MULTILINE)

def read_wifi_signal(iface=None):
    """Return {mac_lower: snr_db} from the AP's station table. SNR is the margin
    above the noise floor (signal - noise) — our "signal level". Reads the AP's
    existing association list, so it adds NO 2.4 GHz traffic. Empty off-router
    (iwinfo absent) or on error."""
    iface = iface or _wifi_iface()
    try:
        out = subprocess.check_output(['iwinfo', iface, 'assoclist'],
                                      universal_newlines=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {}
    sig = {}
    for mac, signal_dbm, noise_dbm, snr in _ASSOC_RE.findall(out):
        try:
            snr_db = int(snr) if snr else int(signal_dbm) - int(noise_dbm)
        except ValueError:
            continue
        sig[mac.lower()] = snr_db
    return sig

# `iwinfo <sta-iface> info` header, e.g.
#   sta1      ESSID: "the home network"
#             Tx-Power: 0 dBm  Link Quality: 60/70
#             Signal: -50 dBm  Noise: unknown
_UPLINK_QUAL_RE = re.compile(r'Link Quality:\s*(\d+)\s*/\s*(\d+)')
_UPLINK_SIG_RE = re.compile(r'Signal:\s*(-?\d+)\s*dBm')
_UPLINK_NOISE_RE = re.compile(r'Noise:\s*(-?\d+)\s*dBm')
_UPLINK_CHAN_RE = re.compile(r'Channel:\s*(\d+)\s*\(([\d.]+)\s*GHz\)')

def _sta_iface():
    """The interface the router joins the upstream wifi with (override settings.sta_iface).
    'sta1' on this hardware; `iwinfo` lists it with Mode: Client."""
    return load_settings().get('sta_iface', 'sta1')

def read_uplink_signal(iface=None):
    """Health of the rig's own uplink to the BRIDGED wifi — the shared path every bridged light
    is reached through. Returns {"ssid", "signal_dbm", "snr", "quality", "quality_max"} with any
    field None when the driver doesn't report it, or None off-router.

    Why this exists: a bridged light is associated to SOMEBODY ELSE'S access point, so its
    per-light SNR lives in that router's station table and is not obtainable from here at any
    price — see signal_levels. This is the closest honest substitute: it is one number for the
    whole bridged path, not per light, and it moves for reasons that affect every bridged light
    at once. On this hardware the client radio reports Signal and Link Quality but NOT a noise
    floor, so `snr` is usually None and `quality` is the number worth showing."""
    iface = iface or _sta_iface()
    try:
        out = subprocess.check_output(['iwinfo', iface, 'info'], universal_newlines=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_uplink_info(out)

def _parse_uplink_info(out):
    """read_uplink_signal's parser, split out so `iwinfo <sta> info` text fetched from the
    router over SSH (read_router_bridge) goes through the same code. Adds the channel and band,
    which is what says whether the bridge is on 5 GHz (right) or 2.4 (sharing the lights' air)."""
    if 'Mode: Client' not in out:
        return None               # not a client interface — nothing is bridged through it
    def _one(rx, cast=int):
        m = rx.search(out)
        try:
            return cast(m.group(1)) if m else None
        except ValueError:
            return None
    m = re.search(r'ESSID:\s*"([^"]*)"', out)
    sig, noise = _one(_UPLINK_SIG_RE), _one(_UPLINK_NOISE_RE)
    q = _UPLINK_QUAL_RE.search(out)
    ch = _UPLINK_CHAN_RE.search(out)
    return {"ssid": m.group(1) if m else None,
            "signal_dbm": sig,
            "snr": (sig - noise) if (sig is not None and noise is not None) else None,
            "quality": int(q.group(1)) if q else None,
            "quality_max": int(q.group(2)) if q else None,
            "channel": int(ch.group(1)) if ch else None,
            "ghz": float(ch.group(2)) if ch else None}

# ── The bridge, as the Pi sees it (Health panel BRIDGE tile) ─────────────────────────────────
# On the Pi, read_uplink_signal() and _wifi_names() are structurally empty: iwinfo and uci live
# on the ROUTER, and the Pi is just a box on its LAN. So the Pi asks the router, over SSH with a
# key (one-time setup: a key in ~stefan/.ssh/router_key, its .pub appended to the router's
# /etc/dropbear/authorized_keys — which a router firmware update wipes, see the party_machine
# skill). One SSH round trip every BRIDGE_POLL_S carries all three answers.
#
# The router can say "associated, -55 dBm, channel 40" and still be passing nothing, so the
# timing half — the Pi pinging the house router THROUGH the bridge — is measured independently
# and needs no key at all. With no key it is the whole reading ("timing only").
#
# Checked live 2026-09-23: the bridge (sta1) is on 5 GHz, channel 40, which is RIGHT — the
# lights are 2.4-only and the rig's router's AP is on the router's single 2.4 radio; a 2.4 bridge
# would force both onto one channel and halve the lights' airtime. Hence warn on 2.4.
BRIDGE_POLL_S = 30.0
BRIDGE_PINGS = 5
BRIDGE_SSH_TIMEOUT_S = 5.0
BRIDGE_WARN_DBM = -70           # weaker than this and the bridge starts dropping rate
BRIDGE_WARN_LOSS_PCT = 2.0
BRIDGE_WARN_P90_MS = 50.0
BRIDGE_WEAK_HOLD_S = 30.0       # a warn must persist this long (two polls) before it's an event
BRIDGE_WEAK_GAP_S = 600.0       # and then not again for this long — it's a nudge, not a storm
_BRIDGE_SEP = "@@@"
_BRIDGE_ROUTER_CMD = ("iwinfo {sta} info; echo " + _BRIDGE_SEP +
                      "; ip -4 route show default; echo " + _BRIDGE_SEP +
                      "; uci -q show wireless; echo " + _BRIDGE_SEP +
                      "; iwinfo {ap} assoclist")
_ROUTE_GW_RE = re.compile(r'default via (\d+\.\d+\.\d+\.\d+)')
_PING_RTT_RE = re.compile(r'time[=<]([\d.]+)\s*ms')


def parse_router_bridge(text):
    """The three sections of _BRIDGE_ROUTER_CMD's output -> {"uplink", "gateway", "names"}.
    uplink is _parse_uplink_info's dict, or None when the client radio isn't associated (no
    "Mode: Client" — iwinfo prints nothing useful for a down sta interface). Never raises."""
    parts = (text or "").split(_BRIDGE_SEP)
    parts += [""] * (4 - len(parts))
    try:
        uplink = _parse_uplink_info(parts[0])
    except Exception:
        uplink = None
    if uplink is not None and not uplink.get("ssid"):
        uplink = None               # a client interface with no ESSID is not associated
    m = _ROUTE_GW_RE.search(parts[1])
    # 2026-12-19: the 4th section is the rig router's own station table, so the Pi (which is not
    # the AP) can still log each strip's signal. {mac: snr}; empty when the section is missing.
    stations = {}
    for mac, signal_dbm, noise_dbm, snr in _ASSOC_RE.findall(parts[3]):
        try:
            stations[mac.lower()] = int(snr) if snr else int(signal_dbm) - int(noise_dbm)
        except ValueError:
            pass
    return {"uplink": uplink, "gateway": m.group(1) if m else None,
            "names": _parse_wifi_names(parts[2]), "stations": stations}


def _router_ssh_key():
    return os.path.expanduser(load_settings().get('router_ssh_key', '~/.ssh/router_key'))


def _router_run(remote_cmd):
    """Run one command on the router over the Pi's SSH key. Returns its stdout as text, or None
    when the router can't be asked (no key, SSH refused, timeout, non-zero exit). Never raises;
    never blocks longer than BRIDGE_SSH_TIMEOUT_S. The router's dropbear only speaks the legacy
    algorithms."""
    key = _router_ssh_key()
    if not os.path.exists(key):
        return None
    host = load_settings().get('router_host', '192.168.8.1')
    cmd = ["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
           "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
           "-o", "LogLevel=ERROR",
           "-o", "HostKeyAlgorithms=+ssh-rsa", "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
           "-o", "KexAlgorithms=+diffie-hellman-group14-sha1",
           "root@" + host, remote_cmd]
    try:
        out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, timeout=BRIDGE_SSH_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.decode("utf-8", "replace")


def read_router_bridge():
    """Ask the router about its bridge. Returns parse_router_bridge's dict, or None when the
    router can't be asked. See _router_run."""
    out = _router_run(_BRIDGE_ROUTER_CMD.format(sta=_sta_iface(), ap=_wifi_iface()))
    return None if out is None else parse_router_bridge(out)


def _router_uplink_prefixes():
    """The bridged wifi's subnet as prefixes, read from the ROUTER's uplink interface -- the
    Pi's own fallback for _bridge_iface_prefixes, which can only read interfaces on this box.
    [] when the router can't be asked or the uplink has no address."""
    if _on_router():
        return []
    out = _router_run("ip -4 addr show " + _sta_iface())
    return _prefixes_from_ip_addr(out) if out else []


def bridge_ping(ip, count=BRIDGE_PINGS):
    """Ping `ip` `count` times, 0.2s apart. Returns the reply times in ms (one per answer), or
    None if ping couldn't run at all — which is not the same as every ping being lost ([])."""
    try:
        out = subprocess.run(["ping", "-n", "-c", str(count), "-i", "0.2", "-W", "1", ip],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, timeout=count * 0.2 + 3.0)
    except (OSError, subprocess.SubprocessError):
        return None
    return [float(x) for x in _PING_RTT_RE.findall(out.stdout.decode("utf-8", "replace"))]


def _pctl(xs, q):
    """Nearest-rank percentile of a small list; None when empty."""
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, int(math.ceil(q * len(s))) - 1))]


def signal_word(dbm):
    """-55 -> "great". Words the Health tile can show without a legend."""
    if dbm is None:
        return None
    return "great" if dbm >= -60 else "good" if dbm >= BRIDGE_WARN_DBM else \
        "weak" if dbm >= -80 else "bad"


def bridge_verdict(router, rtts, sent):
    """One poll's reading -> the dict the Health tile shows. Pure; the unit under test.

    router: read_router_bridge()'s dict, or None if the router couldn't be asked.
    rtts/sent: bridge_ping's answer times and how many were sent; rtts None = no ping ran.

    state: "down" when the router says its client radio isn't associated, or — router silent —
    when every ping through the bridge was lost. When the router says associated but the house
    router ignores pings, that's a warning, not "down": the lights sit on the same wifi as that
    router and may be answering fine. "unknown" when there is nothing to go on."""
    up = router.get("uplink") if router else None
    b = {"source": "router" if router else "timing",
         "ssid": (up or {}).get("ssid") or ((router or {}).get("names") or {}).get("bridged"),
         "ghz": (up or {}).get("ghz"), "channel": (up or {}).get("channel"),
         "signal_dbm": (up or {}).get("signal_dbm"),
         "signal_word": signal_word((up or {}).get("signal_dbm")),
         "rtt_ms": None, "rtt_p90_ms": None, "loss_pct": None, "warn": []}
    if rtts is not None and sent:
        b["loss_pct"] = round(100.0 * (sent - len(rtts)) / sent, 1)
        if rtts:
            b["rtt_ms"] = round(_pctl(rtts, 0.5), 1)
            b["rtt_p90_ms"] = round(_pctl(rtts, 0.9), 1)
    lost_all = b["loss_pct"] is not None and b["loss_pct"] >= 100.0
    if router is not None and up is None:
        b["state"] = "down"
    elif router is None and lost_all:
        b["state"] = "down"
    elif router is None and b["loss_pct"] is None:
        b["state"] = "unknown"
    else:
        w = b["warn"]
        if b["ghz"] is not None and b["ghz"] < 3.0:
            w.append("on 2.4 GHz")
        if b["signal_dbm"] is not None and b["signal_dbm"] < BRIDGE_WARN_DBM:
            w.append("weak signal")
        if lost_all:
            w.append("house router not answering")
        elif b["loss_pct"] is not None and b["loss_pct"] > BRIDGE_WARN_LOSS_PCT:
            w.append("%g%% lost" % b["loss_pct"])
        if b["rtt_p90_ms"] is not None and b["rtt_p90_ms"] > BRIDGE_WARN_P90_MS:
            w.append("slow")
        b["state"] = "weak" if w else "up"
    return b


def discover_govee(timeout=3.0, hint_ips=None, on_found=None, broadcast=True,
                   none_on_skip=False, rearm_on_new=True, bridge_sweep=True):
    """Discover Govee bulbs on the the rig's router LAN via UDP scan. Returns list of IPs.
    hint_ips: previously known IPs to unicast in addition to the broadcast/ARP scan.
    on_found: optional callback(count) called each time a new bulb is found.
    broadcast: when False, skip the broadcast sweep + ARP probe and only unicast the
        hint_ips (a light, targeted health check — far less 2.4 GHz traffic).
    none_on_skip: return None — not [] — when _discovery_lock is held by someone else and
        this call never got to put a probe on the wire. The two outcomes are NOT the same
        and callers that count consecutive misses must not confuse them: [] means "asked,
        nobody answered", None means "never asked, we learned nothing". Conflating them is
        what made the the home network rope blink (live-diagnosed 2026-09-20): every
        "Discovery skipped — another scan in progress." line in service.log was immediately
        followed by "[Strips] 192.168.68.60 back after 1 missed probes — razer re-armed",
        i.e. a lock timeout was being scored as the strip having gone off the air, and the
        re-arm visibly re-inits an H61D3. Default False so the callers that genuinely want
        "whatever answered" (Map, calibration, one-shot scans) are unchanged.
    bridge_sweep: when False, a full scan skips the unicast sweep of every bridged address and
        asks only hint_ips there. discover_govee_until turns it off on most of its rounds.
    Scoped to the LAN subnet (br-lan) when it can be identified, so it never finds,
    probes, or accepts WAN/house bulbs — EXCEPT subnets opted in via settings.bridge_prefixes
    (e.g. ["192.168.68."]), which are swept and accepted too (for lights reachable across a
    bridge). Serialized via _discovery_lock to prevent port 4002 conflicts. Filters by
    sku_whitelist from settings.json when non-empty."""
    global _last_scan_devices, _last_scan_ids
    if hint_ips:
        hint_ips = [ip for ip in hint_ips if not is_dmx(ip)]   # wired, nothing to scan for
    SCAN_MSG = json.dumps({"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}).encode()
    whitelist = load_settings().get('sku_whitelist', [])
    ips_before_scan = set(_last_scan_devices.keys())
    found = []
    if not _discovery_lock.acquire(timeout=5.0):
        print("  Discovery skipped — another scan in progress.")
        return None if none_on_skip else found
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except AttributeError:
            pass
        sock.settimeout(0.3)
        sock.bind(('', 4002))

        # LAN scoping: when we can identify br-lan, broadcast ONLY there and accept
        # only responders on its subnet — never the WAN/house side. Off-router (dev)
        # `lan` is None and we fall back to all-interface behavior.
        # Bridge support: settings.bridge_prefixes (e.g. ["192.168.68."]) opt-in extra
        # subnets reachable across a wireless/physical bridge — discovery also sweeps and
        # accepts those, so a known light on the home net (e.g. the LED strip) is reachable
        # while the default guard still blocks every OTHER off-LAN bulb.
        lan = _lan_iface()
        lan_prefix = lan[2] if lan else None
        # Default covers the the home network bridge subnet even if settings.json is missing/fresh
        # (e.g. after a router firmware reset wipes it) — settings.json can still override.
        bridge_prefixes = _bridge_prefixes()
        # The set of subnet prefixes we'll broadcast to / accept responders from. Empty only
        # off-router with no bridge configured → no filter (dev: accept all).
        allowed_prefixes = ([lan_prefix] if lan_prefix else []) + bridge_prefixes

        # Broadcast sweep (skipped for a targeted health check)
        if broadcast:
            bcasts = [(lan[0], lan[1])] if lan else _iface_broadcasts()
            # Extend the sweep to each bridged subnet via the local interface that lives on it
            # (e.g. the router's WAN address on the home net), so a directed broadcast actually
            # reaches that segment instead of only br-lan.
            if bridge_prefixes:
                for src_ip, brd_ip in _iface_broadcasts():
                    if any(src_ip.startswith(p) for p in bridge_prefixes) \
                            and (src_ip, brd_ip) not in bcasts:
                        bcasts.append((src_ip, brd_ip))
            for src_ip, brd_ip in bcasts:
                try:
                    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    if src_ip:
                        tx.bind((src_ip, 0))
                    tx.sendto(SCAN_MSG, (brd_ip, 4001))
                    tx.close()
                except OSError:
                    pass

        # Unicast targets: known IPs always; ARP-cached LAN devices only on a full
        # scan. Filter to the LAN subnet so we never probe WAN/house bulbs.
        unicast_targets = set(_arp_ips()) if broadcast else set()
        if hint_ips:
            unicast_targets.update(hint_ips)
        if allowed_prefixes:
            unicast_targets = {ip for ip in unicast_targets
                               if any(ip.startswith(p) for p in allowed_prefixes)}
        for ip in unicast_targets:
            try:
                tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                tx.sendto(SCAN_MSG, (ip, 4001))
                tx.close()
            except OSError:
                pass

        # Bridged subnets get a unicast sweep on top, because nothing above can reach them: the
        # broadcast cannot cross the router, and _arp_ips() cannot see past it either. Without
        # this a light on the house wifi is simply invisible to the rig — which is exactly what
        # has been true since the app moved to the Pi (the Pi holds no address on that subnet at
        # all, so even the directed-broadcast branch above finds no interface to send from).
        # Full scans only: the strip watchdog passes broadcast=False and must stay cheap.
        if broadcast and bridge_sweep and bridge_prefixes:
            tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for ip in _bridge_sweep_targets(bridge_prefixes, skip=unicast_targets):
                try:
                    tx.sendto(SCAN_MSG, (ip, 4001))
                except OSError:
                    pass        # one unroutable address must not end the sweep
                time.sleep(BRIDGE_SWEEP_PACE_S)
            tx.close()

        # Every probe is now on the wire; the clock for round-trip starts here. See _RADIO.
        _probe_t0 = time.monotonic()
        _probe_replies = []

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
                _probe_rx = time.monotonic()
                try:
                    msg_data = json.loads(data).get('msg', {}).get('data', {})
                    ip = msg_data.get('ip', addr[0])
                    sku = msg_data.get('sku', '')
                    device_id = msg_data.get('device', '')
                except (json.JSONDecodeError, KeyError):
                    ip = addr[0]
                    sku = ''
                    device_id = ''
                if allowed_prefixes and not any(ip.startswith(p) for p in allowed_prefixes):
                    continue  # ignore WAN/house responders outside the LAN + bridged subnets
                if ip not in found:
                    # Timed before the whitelist/SKU filtering below on purpose: this measures
                    # the AIR, and a packet that crossed the room and came back took just as
                    # long whether or not we go on to accept the device it came from.
                    _probe_replies.append((ip, _probe_rx))
                    _last_scan_devices[ip] = sku
                    if device_id:
                        _last_scan_ids[ip] = device_id
                    # Bridged-subnet responders bypass sku_whitelist: bridge_prefixes is
                    # itself an opt-in list of trusted subnets, and each bulb there only
                    # answers because its owner explicitly flipped LAN Control on for it
                    # in the Govee app — that's the real gate, not the SKU. Without this,
                    # every newly-added bridged bulb model needs a manual whitelist edit
                    # before mapping can see it. The local LAN side keeps the SKU filter
                    # (any device can join that wifi, so it's the only real guard there).
                    is_bridged = bool(bridge_prefixes) and any(ip.startswith(p) for p in bridge_prefixes)
                    if whitelist and sku and sku not in whitelist and not is_bridged:
                        pass  # filtered out by whitelist
                    else:
                        found.append(ip)
                        _last_heard_t[ip] = _probe_rx
                        if on_found:
                            on_found(len(found))
            except socket.timeout:
                pass  # keep polling until deadline
        sock.close()
        # Only the targeted probe is recorded. A full broadcast scan's latency is dominated by
        # the ARP sweep and the broadcast storm it sets off, so mixing the two would make the
        # series mean different things at different times — see _probe_record.
        if not broadcast and hint_ips:
            try:
                _probe_record(list(hint_ips), _probe_replies, _probe_t0)
            except Exception:
                pass    # an instrument must never be able to break discovery
    except OSError as e:
        print("  Discovery error: {}".format(e))
    finally:
        _discovery_lock.release()
    # Plug-and-play: resolve the segment count for any SKU we've never seen, so a brand-new
    # strip/multi-zone device integrates itself (it gets a built-in guess, which Devices can
    # correct). Best-effort + backgrounded — never blocks.
    try:
        _resolve_unknown_segments([_last_scan_devices.get(ip, "") for ip in found])
    except Exception:
        pass
    # A brand-new device IP showing up (not just a new SKU — a second device of an already-known
    # SKU counts too) on a real broadcast sweep is the best available proxy for "something was
    # just paired via the Govee app", the event that appears to silently knock every OTHER strip
    # out of streaming mode. Skip the very first scan of a fresh process (ips_before_scan empty)
    # so a normal startup never triggers a pointless rearm of not-yet-armed strips.
    # rearm_on_new=False from discover_govee_until: its later rounds keep turning up slow lights
    # for the first time, and each one would otherwise re-arm every strip mid-show.
    if broadcast and ips_before_scan and rearm_on_new:
        new_ips = [ip for ip in found if ip not in ips_before_scan]
        if new_ips:
            try:
                _rearm_all_strips(f"new device(s) joined LAN: {new_ips}")
            except Exception:
                pass
    return found



# Map's search keeps asking until the operator taps Done, or until nothing new has answered for
# MAP_SCAN_QUIET_S. It used to be one 3s listen. Measured on a venue's wifi 2026-09-25 (22 Govee
# lights, reached over the bridge): replies took 100-550ms, and six of the lights answered only
# 27-45% of direct probes, so one 3s listen caught a different 11-24 of them every time. Asking
# every round for 20s leaves a light that answers 27% of the time about a 1% chance of being missed.
MAP_SCAN_ROUND_S = 1.5
MAP_SCAN_QUIET_S = 20.0
MAP_SCAN_MAX_S = 90.0

# When the boot scan finds nobody, how long to wait before looking again. Measured on a whole-room
# cold start 2026-10-07: the Pi was up at 13s, the router's wifi at ~71s, the lights joined at
# ~129s and had addresses at ~143s, and the old flat 30s wait then found them at ~151s (up to 30s
# late on an unlucky cycle). Look every 2s while the rig is fresh, then fall back to 30s so a rig
# left on with no lights doesn't scan forever.
BOOT_RETRY_FAST_S = 2.0
BOOT_RETRY_FAST_FOR_S = 300.0
BOOT_RETRY_SLOW_S = 30.0
# After connecting, run Map's full search in the background until every mapped wifi light has
# answered, for at most BOOT_SEARCH_FOR_S (see start_health_monitor's _startup_search). Each pass
# ends after BOOT_SEARCH_QUIET_S with nothing new or BOOT_SEARCH_MAX_S in all, then waits GAP.
# Round 0 of every pass sweeps the whole bridged subnet (MAP_BRIDGE_SWEEP_EVERY).
BOOT_SEARCH_FOR_S = 600.0
BOOT_SEARCH_QUIET_S = 15.0
BOOT_SEARCH_MAX_S = 45.0
BOOT_SEARCH_GAP_S = 20.0
# Only every Nth round sweeps all of the bridged subnet; the rest ask just the lights the rig has
# already heard of. Measured from the Pi on a venue's wifi 2026-09-25: six rounds of the full
# 254-address sweep heard 12 of 20 known lights, six rounds asking only those 20 heard 17. Each
# unused address makes the router ARP for it on the venue's wifi, and that storm is what the
# lights were missing probes under.
MAP_BRIDGE_SWEEP_EVERY = 5


# The health monitor's reconnect scan asks each missing light's old address and this many
# either side of it (see the reconnect block in start_health_monitor). The full bridged sweep
# runs only every RECONNECT_FULL_SWEEP_EVERY-th scan: ~10 minutes apart at the 120s backoff cap.
RECONNECT_NEIGHBOURS = 3
RECONNECT_FULL_SWEEP_EVERY = 5


def _neighbour_ips(ips, spread):
    """Each ip plus `spread` addresses either side of it on the same /24, host part 1-254."""
    out = []
    for ip in ips:
        if not ip:
            continue
        head, _, last = ip.rpartition('.')
        try:
            n = int(last)
        except ValueError:
            continue
        for h in range(max(1, n - spread), min(254, n + spread) + 1):
            cand = f"{head}.{h}"
            if cand not in out:
                out.append(cand)
    return out


# The router tells the Pi when a device joins its wifi: its syslog is forwarded to the Pi
# (scripts/router_syslog.py) and that relay passes hostapd's AP-STA-CONNECTED and dnsmasq's DHCPACK
# lines on to SceneEngine._net_event_loop here. A DHCPACK counts as a JOIN only when the same MAC
# associated within NET_JOIN_WINDOW_S before it: a lease renewal has no fresh association, and
# reacting to one would re-arm (blink) a strip every few hours for nothing.
NET_EVENT_PORT = 5515
NET_JOIN_WINDOW_S = 60.0
_NET_STA_RE = re.compile(r"AP-STA-CONNECTED ([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})")
_NET_ACK_RE = re.compile(
    r"DHCPACK\([^)]*\) (\d+\.\d+\.\d+\.\d+) ([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})")


def _parse_net_event(line):
    """One relayed router log line -> ("sta", mac) | ("ack", ip, mac) | None. MACs lower-case."""
    m = _NET_ACK_RE.search(line)
    if m:
        return ("ack", m.group(1), m.group(2).lower())
    m = _NET_STA_RE.search(line)
    if m:
        return ("sta", m.group(1).lower())
    return None


class _JoinTracker:
    """Pairs each DHCPACK with the association before it. feed() returns (ip, mac) for a real
    join, else None. The association is used up by its first DHCPACK: dnsmasq can ACK twice
    for one join, and that must not be two joins."""

    def __init__(self, window_s=NET_JOIN_WINDOW_S):
        self.window_s = window_s
        self._sta = {}

    def feed(self, line, now):
        ev = _parse_net_event(line)
        if ev is None:
            return None
        if ev[0] == "sta":
            self._sta[ev[1]] = now
            if len(self._sta) > 256:        # a busy venue AP; keep only the recent ones
                self._sta = {m: t for m, t in self._sta.items()
                             if now - t <= self.window_s}
            return None
        _, ip, mac = ev
        t = self._sta.pop(mac, None)
        if t is None or now - t > self.window_s:
            return None                     # a lease renewal, not a join
        return (ip, mac)


# How _on_light_joined asks a newly joined address: waits between tries, ~8s in all. A Govee
# light's LAN listener comes up a moment after it has its address.
NET_JOIN_PROBE_WAITS = (1.0, 1.0, 1.0, 2.0, 3.0)
# One rejoin is one re-arm. The join handler and the strip watchdog both see a strip come back;
# whichever re-arms first stamps it, and the other stays out for this long.
REARM_DEDUPE_S = 30.0
# The health pass and a join can both decide to move lights; one at a time.
_move_lights_lock = threading.RLock()


def _bridged_set(ips):
    """Which of `ips` sit under settings.bridge_prefixes (reached over the bridge)."""
    prefixes = _bridge_prefixes()
    return {ip for ip in ips if ip and any(ip.startswith(p) for p in prefixes)}


def _count_bridged(ips):
    """How many of `ips` sit under settings.bridge_prefixes (reached over the bridge)."""
    return len(_bridged_set(ips))


def discover_govee_until(stop, hint_ips=None, on_found=None, round_s=MAP_SCAN_ROUND_S,
                         quiet_s=MAP_SCAN_QUIET_S, max_s=MAP_SCAN_MAX_S):
    """Repeat full discover_govee() rounds and keep the union, in first-heard order. Ends when
    `stop` (a threading.Event) is set, when quiet_s passes with no new light (counted from the
    start too, so an empty network gives up), or at max_s. Each round takes and releases
    _discovery_lock on its own, so the strip watchdog still gets its turns in between."""
    found = []
    t0 = last_new = time.monotonic()
    rnd = 0
    while not stop.is_set():
        # Ask by name every light this process has ever heard (a sweep or the health monitor
        # put it in _last_scan_devices) that this search hasn't found yet.
        hints = [ip for ip in dict.fromkeys(list(hint_ips or ()) + list(_last_scan_devices))
                 if ip not in found]
        got = discover_govee(timeout=round_s, hint_ips=hints, none_on_skip=True,
                             rearm_on_new=False,
                             bridge_sweep=(rnd % MAP_BRIDGE_SWEEP_EVERY == 0))
        rnd += 1
        # Replies read by the other callers sharing port 4002 count too. Measured 2026-09-25 on a
        # venue's bridged wifi: replies took 0.5-2.5s, so most landed in the strip watchdog's or
        # health monitor's listen, and a 20s search found ~5 of 22 lights.
        heard = sorted((t, ip) for ip, t in list(_last_heard_t.items()) if t >= t0)
        for ip in list(got or ()) + [ip for _, ip in heard]:
            if ip not in found:
                found.append(ip)
                last_new = time.monotonic()
                if on_found:
                    on_found(found)
        now = time.monotonic()
        if now - t0 >= max_s or now - last_new >= quiet_s:
            break
    return found

