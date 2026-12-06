# ── Ocean colour ripples ──────────────────────────────────────────────────────
# Ocean's swell (the `_wave` field inside _ocean_thread) moves BRIGHTNESS across the stage. Colour
# used to be almost static under it — a ±0.05 nudge locked to the same crest — so the scene read as
# one colour breathing rather than water. These two helpers add a SECOND field that moves colour,
# deliberately decoupled from the first: its own clock (OCEAN_HUE_TIME_SCALE times slower than the
# swell) and its own wavelengths, so a colour patch and a bright patch drift apart and back together
# instead of travelling locked to each other. That decoupling is the whole point — a hue offset
# driven by the brightness wave would just recolour the crests and still read as one moving thing.
#
# Module-level (not closures inside _ocean_thread) so the tests can call the shipping code rather
# than a copy of it — see warmth_from_request above for the same reason.
OCEAN_HUE_RIPPLE_BASE  = 0.07   # colour travel at drift 0, in turns of the wheel (±25°) — visible
                                # as colour MOVING without leaving the chosen colour's family
OCEAN_HUE_RIPPLE_DRIFT = 0.10   # extra travel added at full drift (±61° total — e.g. blue through
                                # teal and back toward violet)
OCEAN_HUE_SPREAD       = 0.125  # the fixed end-to-end hue tilt across the stage, in turns of the
                                # wheel. Was `0.05 + drift * 0.15` (2026-09-20: 0.125 is exactly
                                # that expression at mid-drift). Holding it constant is what makes
                                # the drift slider LINEAR: two drift-scaled terms used to compound,
                                # so the bottom of the slider was nearly flat and the top moved in
                                # a rush. ocean_ripple_span() is now the only drift-driven term, so
                                # total travel still lands where it did at full drift (0.125 tilt +
                                # ±0.17 ripple) and the middle of the slider is finally usable.
OCEAN_HUE_TIME_SCALE   = 2.6    # the colour field advances this many times slower than the swell.
                                # Not an integer ratio on purpose: the two fields must never lock
                                # into a fixed phase relationship, or they stop reading as separate.


def ocean_hue_ripple(x, t):
    """The colour field: a -1..1 number for position `x` at colour-clock time `t`.

    Two travelling components at different wavelengths AND different speeds (here, in opposite
    directions), so the pattern deforms as it goes — patches wander and interfere instead of the
    whole field sliding across rigidly as one block. The differing SPEEDS are what carry that;
    mutation-tested 2026-09-13, matching them is the change the deform test catches. Amplitudes sum to 1.0, so the result is bounded by ±1 and
    a caller can scale it by a span and know exactly how far the hue can move. Every time
    coefficient is a multiple of 0.05, so `t` wraps every 20.0 with no phase jump — the same idiom
    the brightness wave uses."""
    h  = 0.62 * math.sin(2 * math.pi * (0.75 * x - 0.25 * t) + 0.9)
    h += 0.38 * math.sin(2 * math.pi * (1.45 * x + 0.15 * t) + 3.3)
    return h


# Ocean's dark patches (2026-09-23 request: "small patches of a few segments of near darkness
# with one of complete darkness in the middle, moving around. Similar to the way the colors move
# around"). A third field, on its own clock again, so a dark patch drifts through the swell and
# the colour ripple instead of riding either. Each patch follows its own Lissajous path over the
# rig's real (x, y) extents. Frequencies are multiples of 0.05, so the clock wraps every 20.0.
# 2026-10-07, then the same day again: "~10 segments instead of just 3, making a broad
# transition from 1-N/2 from full to darkness." The Gaussian is gone: brightness now climbs in a
# straight line from black at the centre to full at OCEAN_DARK_RADIUS cells out, so a patch is
# ~10 segments across with an even ramp each side. At 0/1/2/3/4/5 cells: 0/.2/.4/.6/.8/1.
# Then "dont LOOK like they are 10 segments wide, maybe cuz of how subtle they are ... try out 30
# segments wide for this test, but then maybe scale with size": radius 5 -> 15, a trial value.
OCEAN_DARK_RADIUS     = 15.0  # cells from a centre to full brightness (strip segments are 1 cell apart)
OCEAN_DARK_TIME_SCALE = 1.7   # dark clock runs this many times slower than the swell — not an
                              # integer, and not 2.6 (the colour field's), so none of them lock
OCEAN_DARK_SLOTS_PER_PATCH = 40   # one patch per this many lights, at least 2
OCEAN_DARK_PATHS = (          # (unused x, y cycles, unused x phase, y phase) per dark-clock unit
    (0.10, 0.15, 0.0, 1.3), (0.15, 0.10, 2.1, 0.4), (0.05, 0.20, 4.0, 2.7),
    (0.20, 0.05, 1.1, 5.2), (0.10, 0.05, 3.3, 0.8), (0.05, 0.15, 5.5, 3.9))
# Across the stage the patches no longer wander on their own paths. 2026-10-07: "make ocean's
# darkness waves not come right after each other in the same direction ... a little more
# regular". Independent Lissajous x paths let two patches bunch up and travel together. Now even
# patches travel one way and odd ones the other, each group evenly spaced over the run and
# wrapping, so two going the same way are always a full spacing apart. The odd group is offset
# by half a spacing so the two groups never start on top of each other.
OCEAN_DARK_TRAVEL = 0.15      # runs (span + both margins) per dark-clock unit; x 20 is whole


def ocean_dark_centres(t, extents, n, margin=0.0):
    """Where Ocean's `n` dark patches are at dark-clock time `t`, over (min_x, min_y, max_x,
    max_y). Across: evenly spaced, alternate patches travelling opposite ways, wrapping
    `margin` past each end so a patch slides fully off before it reappears. Up/down: each
    patch's own slow sine from OCEAN_DARK_PATHS."""
    min_x, min_y, max_x, max_y = extents
    run = (max_x - min_x) + 2.0 * margin
    out = []
    for k, (_fx, fy, _px, py) in enumerate(OCEAN_DARK_PATHS[:max(0, n)]):
        odd = k % 2
        group = (n + 1 - odd) // 2              # patches travelling this patch's way
        u = (OCEAN_DARK_TRAVEL * t + (k // 2 + 0.5 * odd) / group) % 1.0
        if odd:
            u = 1.0 - u
        out.append((min_x - margin + run * u,
                    min_y + (max_y - min_y) * (0.5 + 0.5 * math.sin(2 * math.pi * fy * t + py))))
    return out


def ocean_dark_mask(x, y, centres, radius=OCEAN_DARK_RADIUS):
    """0..1 brightness multiplier for a light at (x, y): 0 at a patch centre, rising linearly to
    1 at `radius` cells out, 1 beyond. Overlapping patches multiply."""
    m = 1.0
    r2 = radius * radius
    for cx, cy in centres:
        d2 = (x - cx) ** 2 + (y - cy) ** 2
        if d2 < r2:
            m *= math.sqrt(d2) / radius
    return m


# Subdivide's run sizes, (cells, weight). 2026-10-07 (user: "subdivide needs a bit more
# randomness", chosen: a wider size mix): was a flat 3-5. Weighted toward small so the packet count
# stays close to the 2026-09-20 "double the amount" level (mean 4.3 cells, was 3.7) while the odd
# 6-8 cell packet breaks up the evenness. Minimum stays 3: a 2-cell run is all boundary blend.
SUBDIVIDE_RUN_WEIGHTS = ((3, 6), (4, 4), (5, 2), (6, 1), (7, 1), (8, 1))


class SubdivideRuns:
    """Subdivide's endless strip of alternating bright/dim runs along the diagonal.

    Replaces a fixed 48-cell tile read cyclically (`d % L`), which repeated the same packets every
    48 cells for the whole scene (2026-10-07, chosen: "the pattern keeps changing"). Runs are made
    lazily as the slide reaches new indices and dropped once every slot is past them, so there is
    no wrap, the pattern never repeats, and memory stays flat. The old tile's odd-run-count merge
    (see hil/test_subdivide_spread.py) cannot happen without a wrap.

    Not thread-safe; one per scene thread."""

    def __init__(self, lo, rng=random):
        self._rng = rng
        self._sizes = [s for s, w in SUBDIVIDE_RUN_WEIGHTS for _ in range(w)]
        self.starts, self.lens, self.bright = [], [], []
        self._add(lo, True)

    def _add(self, start, bright):
        self.starts.append(start)
        self.lens.append(self._rng.choice(self._sizes))
        self.bright.append(bright)

    def run_at(self, d):
        """(bright, cells to the nearest run edge: 1 = on the boundary cell). The neighbour across
        that edge is always the other phase, since runs alternate."""
        while d >= self.starts[-1] + self.lens[-1]:
            self._add(self.starts[-1] + self.lens[-1], not self.bright[-1])
        i = bisect.bisect_right(self.starts, d) - 1
        if i < 0:
            # Behind the first run (the slide only moves forward, so only a slot that sits far
            # behind the field's own minimum lands here): read it as more of the first run.
            i = 0
        st = self.starts[i]
        return self.bright[i], max(1, min(d - st + 1, st + self.lens[i] - d))

    def trim(self, lo):
        """Forget runs that end before `lo`, keeping the one that contains it."""
        k = bisect.bisect_right(self.starts, lo) - 1
        if k > 0:
            del self.starts[:k], self.lens[:k], self.bright[:k]


def comet_desc_t0(anchor, k, speed, period, now):
    """The `t0` Fireworks publishes for the segment at spatial index `k` — the instant a head
    reaches it — back-dated by whole train periods so it is never in the future.

    The plain value is `anchor + k / speed`: where the FIRST head of the train launched at
    `anchor` arrives. The catch is that every blast RE-ANCHORS the train (`pool["anchor"] = t`),
    so at the instant a blast fires, that expression is in the future for every segment past
    index 0 — up to a whole crossing ahead. strip_worker._comet_rgb deliberately refuses to wrap
    a negative age (`if period > 0.0 and age >= 0.0`), so those segments fell through to
    rest_color and went DARK, discarding the head that was genuinely in flight there. One head
    per blast was lost, from about 0.59 of the way along the strip to its end: the previous
    blast's second comet, which at that moment is exactly that far across. Reported 2026-09-20 as
    "Fireworks at ultra on some BPM makes every other comet die at the midpoint".

    Subtracting WHOLE PERIODS is phase-preserving: the worker measures age modulo `period`, and
    the blast interval is exactly FIREWORKS_COMETS_PER_BLAST * period, so a back-dated t0
    describes the identical set of head instants. Nothing moves; the comet simply stops being
    erased. `now` only ever increases, so a t0 that is not in the future at publish time can
    never become so while the description stands.

    The worker's guard stays as it is — it is right for the single-comet and entry cases, where
    a negative age really does mean "before this train existed"."""
    t0 = anchor + k / speed
    if period > 0.0 and t0 > now:
        t0 -= period * math.ceil((t0 - now) / period)
    return t0


def ocean_ripple_span(drift):
    """How far Ocean's colour is allowed to travel, in turns of the wheel, at this drift amount."""
    return OCEAN_HUE_RIPPLE_BASE + OCEAN_HUE_RIPPLE_DRIFT * max(0.0, min(1.0, float(drift)))


# The warm wheel (2026-10-18: "less greens and more red yellows"). Every hue the scenes STEP to --
# a drift walk, a variance spread, an opposite, a rainbow -- goes through hue_add, which steps in
# this wheel's units: warm_hue(cold_u(h) + d). It used to give red -> yellow twice its share and
# yellow -> green -> cyan a quarter, so walks rushed past green. Removed later the same day
# ("Remove the 'avoid green' logic in random colors"): the knots are now the identity, so every
# step is a plain hue step again. Kept as a table (not deleted) so a future bias is one line.
WARM_WHEEL = ((0.00, 0.000), (1.00, 1.000))


def warm_hue(u):
    """Real hue (0..1) at warm-wheel position u."""
    u %= 1.0
    for (u0, h0), (u1, h1) in zip(WARM_WHEEL, WARM_WHEEL[1:]):
        if u <= u1:
            return (h0 + (h1 - h0) * (u - u0) / (u1 - u0)) % 1.0
    return u


def cold_u(h):
    """Warm-wheel position of real hue h (warm_hue's inverse)."""
    h %= 1.0
    for (u0, h0), (u1, h1) in zip(WARM_WHEEL, WARM_WHEEL[1:]):
        if h <= h1:
            return u0 + (u1 - u0) * (h - h0) / (h1 - h0)
    return h


def hue_add(h, d):
    """Hue h stepped by d around the warm wheel (see WARM_WHEEL)."""
    if d == 0:
        return h % 1.0
    return warm_hue(cold_u(h) + d)


def ocean_hue_at(base_h, u, ripple, hue_t):
    """Ocean's hue for a light at normalized field position `u`, 0..1 across the WHOLE stage.

    `u` is a PHYSICAL coordinate (see SceneEngine._field_u_map), never a rank within a row. That
    distinction is the 2026-09-20 fix: the hue used to be driven by `ci / n_r` — a slot's rank
    among whatever else shared its y bucket. On a rig whose strips are vertical and of unequal
    length (this one: 45 / 12 / 42 segments, giving 89 pseudo-rows of 1-5 slots), a segment's rank
    changes PARTWAY DOWN a strip every time a neighbouring strip runs out, so the hue jumped
    mid-strip by tens of degrees. Reported as "each strip has a few segments (even just one) at a
    totally different color". Sampling real position makes the field continuous by construction:
    physically adjacent segments have adjacent `u`, so they cannot disagree.

    Both render paths call this, and only this, so they cannot drift apart."""
    # Plain wheel steps, not hue_add: this field must stay smooth segment to segment
    # (hil/test_ocean_continuity) whatever WARM_WHEEL is set to.
    return (base_h + (u - 0.5) * OCEAN_HUE_SPREAD + ripple * ocean_hue_ripple(u, hue_t)) % 1.0


def save_settings_keys(**kwargs):
    """Durably persist arbitrary top-level settings keys (merged into the existing file) on a
    daemon thread. Used for the stage-map config (row_layout, row_variant, grid_cols) so every
    device that reads /state — or rejoins mid-show — sees the same calibrated grid."""
    def _write():
        try:
            with _settings_write_lock:
                try:
                    data = json.loads(SETTINGS_PATH.read_text())
                except (FileNotFoundError, json.JSONDecodeError):
                    data = {}
                data.update(kwargs)
                _write_settings_durably(data)
        except OSError as e:
            print(f"[settings] Save failed: {e}")
    threading.Thread(target=_write, daemon=True).start()


# ── Segment-count discovery (plug-and-play) ────────────────────────────────────
# A strip / multi-zone device extends the stage grid by N render points; a plain flood is
# N == 1. The segment count is the SINGLE source of truth: >1 ⇒ multi-zone (extends the
# grid), 1 ⇒ a normal flood. It is NOT on the LAN scan wire (the scan returns only ip+sku),
# so we resolve it through a layered system that LEARNS and caches per-SKU forever:
#   1. learned cache  settings["sku_segments"][sku]   (written by cloud fetch OR manual entry)
#   2. built-in seed table SKU_SEGMENTS               (known devices, fully offline)
#   3. default 1 (single-zone flood)                  (safe — an unknown device is never
#                                                       mis-driven; it works as one whole-device
#                                                       color and upgrades to spatial the moment
#                                                       its count resolves)
# Zero-touch upgrade: discovery does ONE background HTTPS call to the Govee Developer API that
# resolves every unknown SKU at once and caches it — so internet (router WAN) is only needed the
# first time a new device is onboarded. The key lives in secrets.local.json (gitignored, not
# committed) — see SECRETS_PATH above. Empty means Govee cloud lookup is silently skipped.
GOVEE_API_KEY = _SECRETS.get("govee_api_key", "")
SKU_SEGMENTS = {
    # This rig's own hardware. H61D3/H618F/H619Z were counted by eye on the live rig 2026-09-16
    # (the Govee cloud says 15 for all three, but that is the app's segment-editor granularity,
    # not the hardware). They lived only in the Pi's settings.json until 2026-10-04, when that
    # copy was lost and all three ropes fell back to this table's old 15s. Keep them here so a
    # reset settings file can't undo them. Too HIGH makes a strip unresponsive; too low only
    # makes its segments uneven, so lower a count here if a rope ever goes dead.
    "H61D3": 42,   # Stage Ropes
    "H618F": 45,   # Boom Boom Room Overhead
    "H619Z": 12,   # Pedalboard
    "H7057": 4, "H14A1": 1,
    "H3511": 42,
    # Confirmed real specs (not the GUESS_SEGMENTS fallback) for guest-owned SKUs seen bridged in
    # at the 2026-07 event, sourced from Govee/retail listings since the cloud API can never see
    # another account's devices (see GUESS_SEGMENTS below). Every one of these was previously
    # silently defaulting to the guessed 15, which is why several strips lit unevenly/incompletely.
    "H61A9": 42,   # RGBIC neon rope light, 10ft — listing states "42 controllable segments"
    "H70A1": 20,   # Outdoor Strip Lights Pro, 32.8ft — confirmed via real device capture (ic=20)
    "H7052": 15,   # Outdoor Ground/Pathway Lights 2, 50ft — 15 discrete stake pucks
    "H7053": 30,   # Outdoor Ground/Pathway Lights 2, 100ft — 30 discrete stake pucks
    "H3501": 8,    # Outdoor Pathway Lights 2 Lite, 8-pack — 8 discrete stake heads
    "H706A": 60,   # Permanent Outdoor Lights Pro, 100ft — 60 discrete eave lights
    "H7037": 15,   # Outdoor String Lights 2, 48ft — 15 discrete bulbs
    "H6056": 12,   # Flow Plus/Pro light bars (2-bar set) — real usable range is 0..11 (6 segs/bar);
                   # the API's elementRange advertises up to 15 but segments 12-14 are "phantom"
                   # (200 OK, nothing lights) — confirmed via a dedicated reverse-engineering repo
                   # for this exact SKU (jbaruch/govee-h6056).
    # Seen at Bryan's, 2026-09; researched 2026-10-04. Estimates, not measured on the rig.
    "H61A8": 42,   # Outdoor neon rope, 10m — no published count; assumed like the H61A9/H61D3 ropes
    "H7087": 3,    # Outdoor Tree Lights, 3 spotlights on one string — one zone per head
    "H802A": 10,   # RGBIC LED strip, 16.4ft — Govee's other 16.4ft strips here are 10; cloud said 15
    # These three do NOT expose Govee's segmentedColorRgb capability at all (confirmed via two
    # independent reverse-engineered LAN libraries — govee-local-api and hypercolor — which both
    # register them with 0 segments, plus LedFx's own hands-on test notes for H6811 explicitly
    # recording "Govee Seg: NA"). They only ever accept ONE whole-device color, never per-segment
    # — driving them as a 15-zone strip (the guess) sent commands for zones they can't address,
    # which is exactly why they lit unevenly/partially. 1 = flood (matches SEG_MIN, whole-device).
    "H6810": 1,    # LED Net Lights, 2.8x4.7ft — no segment API, continuous mesh, whole-device only
    "H6811": 1,    # LED Net Lights, 2.8x9.4ft — no segment API, continuous mesh, whole-device only
    "H608D": 1,    # RGBIC String Downlights, 32.8ft — no segment API, whole-device only

    # Everything below is from a broader crawl of open-source LAN-control libraries
    # (Galorhallen/govee-local-api, hyperb1iss/hypercolor, wez/govee2mqtt) covering Govee's whole
    # flood/strip/string/rope catalog, NOT specifically devices this rig has seen — pre-loaded so
    # an unfamiliar SKU at a future gig resolves correctly on sight instead of guessing 15 and
    # waiting for someone to notice it's wrong. Less certain than the hand-verified entries above
    # (a couple of SKUs in the source crawl — H6056, H619Z — had a stale segment number despite a
    # correct product-type match; a Python dict keeps the LAST assignment for a repeated key, so
    # any SKU already hardcoded above is deliberately NOT repeated here, leaving the verified value
    # in effect). Still: a researched, form-factor-aware guess beats the blind GUESS_SEGMENTS=15
    # fallback in nearly every case — an actual flood mis-guessed as a 15-zone strip fails the same
    # way H6810/H6811/H608D did above. Full reference w/ per-SKU confidence: see the "Govee LAN
    # Device Field Reference" artifact from this session.
    "H7060": 1, "H7061": 1, "H7062": 1, "H7065": 1,
    "H6039": 12, "H6062": 1, "H6065": 1, "H6069": 20, "H6088": 6, "H608B": 15, "H60A4": 11,
    "H60B1": 3, "H60B2": 3, "H60C1": 3, "H610A": 1, "H610B": 1, "H610E": 7, "H610F": 7, "H6117": 1,
    "H612C": 10, "H612D": 20, "H612F": 5, "H6141": 1, "H6159": 1, "H615E": 1, "H6163": 1,
    "H6167": 12, "H6169": 15, "H616D": 15, "H6172": 1, "H6173": 1, "H6176": 1, "H617E": 1,
    "H618A": 15, "H618C": 15, "H618E": 15, "H619A": 10, "H619B": 10, "H619C": 10, "H619D": 10,
    "H619E": 10, "H61A0": 1, "H61A1": 1, "H61A2": 1, "H61A3": 1, "H61A5": 1, "H61B3": 15,
    "H61B8": 40, "H61E1": 1, "H61E5": 12, "H61E6": 15, "H61F2": 4, "H61F5": 10, "H61F6": 20,
    "H6609": 18, "H6640": 14, "H6641": 14,
    "H7012": 1, "H7013": 1, "H7021": 1, "H7025": 15, "H7026": 30, "H7028": 1, "H702A": 15,
    "H702B": 1, "H7039": 45, "H7041": 1, "H7042": 1, "H705D": 9, "H705E": 18, "H705F": 27,
    "H7076": 15, "H7078": 4, "H7093": 2, "H70A2": 20, "H70A3": 15, "H70B5": 3, "H70C4": 10,
    "H70C5": 10, "H70C7": 10, "H70D1": 10, "H70D2": 10, "H805C": 9, "H8072": 8, "H808A": 5,
    "H80A1": 14, "H80C5": 10, "H80D1": 1,
}
# SEG_MAX was 56 until 2026-09-16, which silently clamped any hand-entered count above it: the
# Devices panel would accept 84, save 56, and the strip would keep looking half-lit with no
# indication why. Kept <= strip_worker.STRIP_MAX_SEGS (128), which is the hard shared-memory
# ceiling — a count above that would index off the end of the bus.
SEG_MIN, SEG_MAX = 1, 120
# Mapping's strip picture (see SceneEngine._light_mapping_bulb): segment 1, segment N, the rest.
MAP_SEG_START, MAP_SEG_END, MAP_SEG_MID = (0, 255, 0), (255, 0, 0), (14, 14, 14)

def device_segments(sku):
    """Resolve a SKU's addressable-segment count. >1 ⇒ multi-zone device that extends the
    grid; 1 ⇒ a plain flood. Precedence: learned cache > seed table > 1. Clamped [SEG_MIN, SEG_MAX]."""
    if not sku:
        return 1
    n = load_settings().get("sku_segments", {}).get(sku)
    if n is None:
        n = SKU_SEGMENTS.get(sku, 1)
    try:
        n = int(n)
    except (TypeError, ValueError):
        n = 1
    return max(SEG_MIN, min(SEG_MAX, n))


def _segments_from_cloud(api_key, skus):
    """One Govee Developer-API call resolving the segment count for every SKU it knows about.
    Returns {sku: count}. Fully best-effort: ANY failure returns {} and never raises — discovery
    and the show must never break on a cloud hiccup.

    Shells out to curl rather than using urllib/ssl: this embedded Python 3.6 build's _ssl module
    is broken (ImportError relocating _ssl.cpython-36.so — OpenSSL/Python mismatch on this OpenWrt
    image), so urlopen("https://...") can never succeed here even though the network path is fine.
    curl links its own OpenSSL and works.

    Govee describes a device's segment field in one of two shapes depending on model: an enum with
    an explicit `options` list (e.g. H618F), or an `Array` with `size.max` / `elementRange` bounds
    (e.g. the H61D3 rope light — elementRange 0..14 = 15 addressable segments). Both are handled;
    a device with no segmentedColorRgb capability at all is a single-zone flood (1)."""
    try:
        proc = subprocess.run(
            ["curl", "-s", "-m", "6",
             "-H", f"Govee-API-Key: {api_key}",
             "-H", "Content-Type: application/json",
             "https://openapi.api.govee.com/router/api/v1/user/devices"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8.0)
        data = json.loads(proc.stdout.decode())
    except Exception as e:            # curl/subprocess/json/timeout — never let it escape
        print(f"[segments] cloud fetch skipped ({e})")
        return {}
    out = {}
    for dev in (data.get("data") or []):
        sku = dev.get("sku")
        if not sku:
            continue
        count = 1
        for cap in (dev.get("capabilities") or []):
            if cap.get("instance") != "segmentedColorRgb":
                continue
            for field in (((cap.get("parameters") or {}).get("fields")) or []):
                if field.get("fieldName") != "segment":
                    continue
                opts = field.get("options") or []
                if opts:
                    count = len(opts)
                else:
                    size_max = (field.get("size") or {}).get("max")
                    if size_max:
                        count = int(size_max)
                    else:
                        er = field.get("elementRange") or {}
                        if "min" in er and "max" in er:
                            count = int(er["max"]) - int(er["min"]) + 1
        out[sku] = count
    return out


GUESS_SEGMENTS = 15  # auto-guess for a SKU the cloud can't resolve. The Govee Developer API only
                      # ever returns devices registered to the baked-in key's OWN account — a
                      # bridged guest's bulbs (a different house's own Govee account) can never
                      # appear there no matter how long we wait, so there's no amount of retrying
                      # that turns them into a real answer. 15 is Govee's usual cloud answer, kept
                      # LOW on purpose: an over-long frame makes a strip unresponsive, while too
                      # few segments only makes them uneven. Better "probably a strip" than
                      # silently mis-driving it as a single flood forever.

def _resolve_unknown_segments(skus):
    """If any SKU isn't yet resolved (cache ∪ seed table), fetch counts for ALL of them in one
    background call using the baked-in Govee API key, then auto-guess GUESS_SEGMENTS for whatever
    the cloud still couldn't resolve (out-of-account devices) — never left stuck at the unresolved
    default. All already known → no-op. Cached forever via sku_segments, so this only ever runs
    once per new SKU."""
    s = load_settings()
    key = GOVEE_API_KEY
    learned = s.get("sku_segments", {})
    unknown = [k for k in set(skus) if k and k not in learned and k not in SKU_SEGMENTS]
    if not unknown:
        return

    def _go():
        # The cloud answers for EVERY device on the account, not just the SKUs we asked about.
        # Merging all of it overwrote hand-set counts: each new guest SKU (Bryan's H802A,
        # 2026-09) re-saved the rig's own ropes at the cloud's 15 over the by-eye 42/45/12.
        # Only ever fill in what was unknown.
        counts = {k: v for k, v in _segments_from_cloud(key, unknown).items() if k in unknown}
        for k in unknown:
            counts.setdefault(k, GUESS_SEGMENTS)
        merged = dict(load_settings().get("sku_segments", {}))
        merged.update({k: int(v) for k, v in counts.items()})
        save_settings_keys(sku_segments=merged)
        print(f"[segments] resolved: {counts}")
        # Self-heal the mapping-comet race: if the operator is still sitting on the device
        # whose SKU just resolved (and hasn't manually overridden its segment count since),
        # restart its identify chase so it picks up the real segment count instead of the
        # is_strip=False it locked in on first visit. Mirrors the restart pattern already
        # used by _apply_per_segment_toggle_to_mapping when segment info changes mid-session.
        engine = _engine_ref[0]
        if engine is not None:
            try:
                if (engine._mapping_active and not engine._mapping_awaiting_depopulate
                        and engine._mapping_current < len(engine._mapping_ips)):
                    disc_idx = engine._mapping_current
                    sku = _last_scan_devices.get(engine._mapping_ips[disc_idx], "")
                    if sku in counts and disc_idx not in engine._mapping_segs:
                        engine._light_mapping_bulb(disc_idx)
                else:
                    # Not in mapping: this resolve landed for the LIVE stage (e.g. boot-time
                    # scan of a device new this session, like "boom boom room" defaulting to a single
                    # light until its cloud segment count came back). _resolve_seg_counts()
                    # rebuilt _strip_indices/_seg_counts synchronously at boot using the
                    # not-yet-resolved default, and nothing else ever revisits that — previously
                    # only opening mapping (which reruns its own scan+resolve) fixed it. Re-run
                    # it now so the strip is correctly classified without a manual mapping trip.
                    engine._resolve_seg_counts_live()
            except Exception:
                pass
    threading.Thread(target=_go, daemon=True).start()


# Which outer rows a 3- or 4-row map has. 'audience'/'background' pick the one outer row of a
# 3-row map (4 rows = both). 'aud2'/'bg2' (2026-10-12) are 4-row maps with TWO audience rows
# (back, front, audience, audience) or two background rows (bg, bg, back, front); on a 3-row
# map they read as plain audience/background.
ROW_VARIANTS = ('audience', 'background', 'aud2', 'bg2')


def _norm_row_variant(v):
    v = str(v)
    return v if v in ROW_VARIANTS else 'audience'


def save_row_layout(layout, variant=None, grid_cols=None):
    """Persist the stage-map row layout (1–4 rows) and, for a 3-row stage, which outer row is
    present (variant: 'audience' or 'background'), plus the grid column count. Shared via /state
    so EVERY device shows the same configuration — a phone joining mid-show reads it and doesn't
    have to re-calibrate or guess."""
    n = int(layout) if int(layout) in (1, 2, 3, 4) else 2
    keys = {'row_layout': n}
    if variant is not None:
        keys['row_variant'] = _norm_row_variant(variant)
    if grid_cols is not None:
        keys['grid_cols'] = int(grid_cols)
    save_settings_keys(**keys)


def apply_layout_from_body(engine, body, grid_size=None):
    """Read row_layout / row_variant / grid_cols out of a request body onto the engine and persist
    them. `grid_size` (if given) is used to derive cols when the body omits them. Returns the
    normalized (layout, variant, cols)."""
    layout = int(body.get('layout', engine.row_layout) or engine.row_layout)
    layout = layout if layout in (1, 2, 3, 4) else 2
    engine.row_layout = layout
    if 'variant' in body:
        engine.row_variant = _norm_row_variant(body.get('variant'))
    cols = int(body.get('cols', 0) or 0)
    if cols <= 0 and grid_size and layout >= 1:
        cols = max(1, -(-int(grid_size) // layout))   # ceil so every light fits in a row
    if cols > 0:
        engine.grid_cols = cols
    save_row_layout(engine.row_layout, engine.row_variant, engine.grid_cols)
    engine._resolve_disabled_rows()   # row membership may have just shifted
    return engine.row_layout, engine.row_variant, engine.grid_cols


