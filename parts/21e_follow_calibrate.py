"""Follow spot, calibration (2026-12-14, design: _private_notes/DESIGN_follow_spot.md).

"Calibrate follow": for ONE swivel, in a dark room, at its current lean: a baseline photo with the light dark, then 7-9 pan
steps with the light on; at each step wait for a FRESH photo from the video app (GET <video>/api/tile/<angle>.jpg), find the
bright spot by differencing from the baseline, and fit a monotone pan -> x curve that FollowSpot saves per head per tracking
angle. A light whose beam is not found fails with a plain message; nothing is guessed.

The swivel is moved the way a mic spot is: HeadMotion._override reads FollowSpot.cal (a pan, a lean, a level and a deadline)
-- no second DMX sender, ever. The stage goes dark (scene "off") for the run and the old scene comes back at the end,
whatever happens.
"""
import io as _fc_io
import urllib.error
import urllib.request


def follow_http_get(url, etag=None, timeout=4.0):
    """(status, bytes, etag). 304 = nothing newer. 0 = could not reach the video app. Never raises."""
    req = urllib.request.Request(url, headers={"If-None-Match": etag} if etag else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("ETag")
    except urllib.error.HTTPError as e:
        return (304, b"", etag) if e.code == 304 else (e.code, b"", None)
    except (OSError, ValueError):
        return 0, b"", None


def follow_decode_gray(data, size=(320, 180)):
    """JPEG/PNG bytes -> float32 array (rows, cols) of grey levels at a fixed small size (x as a FRACTION of the width is
    all that is wanted, so the aspect is not kept). PIL when it is installed; else the video app's own ffmpeg."""
    import numpy as np                  # (here, not at the top: the main process does not load numpy until it must)
    try:
        from PIL import Image
        im = Image.open(_fc_io.BytesIO(data)).convert("L").resize(size)
        return np.asarray(im, dtype=np.float32)
    except ImportError:
        pass
    p = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-vf", "scale=%d:%d" % size,
                        "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"], input=data, capture_output=True, timeout=10)
    if p.returncode != 0 or len(p.stdout) != size[0] * size[1]:
        raise ValueError("could not read the picture")
    return np.frombuffer(p.stdout, dtype=np.uint8).reshape(size[1], size[0]).astype(np.float32)


def follow_find_spot(base, lit, min_peak=35.0, min_pix=6):
    """x (0..1 across the picture) of the bright spot that `lit` has and `base` does not, or None. The spot is the brightest
    column cluster of the difference; a faint or tiny difference (noise, a flicker) is not a beam."""
    import numpy as np
    d = lit.astype(np.float32) - base.astype(np.float32)
    d[d < 0] = 0.0
    peak = float(d.max()) if d.size else 0.0
    if peak < min_peak:
        return None
    mask = d >= max(min_peak * 0.5, 0.5 * peak)
    if int(mask.sum()) < min_pix:
        return None
    cols = (d * mask).sum(axis=0)
    w = d.shape[1]
    c0 = int(cols.argmax())
    pad = int(0.08 * w) + 1
    lo, hi = max(0, c0 - pad), min(w, c0 + pad + 1)
    seg = cols[lo:hi]
    if seg.sum() <= 0:
        return None
    return float(((seg * np.arange(lo, hi)).sum() / seg.sum() + 0.5) / w)


def follow_fit_curve(points, max_rms=0.08):
    """[(pan, x)] of the steps where the spot was found -> ([[x, pan], ...] monotone and x-ascending, rms residual).
    The spot's x must rise (or fall) steadily with the pan: pool-adjacent-violators makes it so, and the RMS of what it had to
    change says how far the data was from a steady line. Raises ValueError (plain words) when it is too jumpy."""
    pts = sorted((float(p), float(x)) for p, x in points)
    if len(pts) < 2:
        raise ValueError("too few points")
    pans = [p for p, _ in pts]
    xs = [x for _, x in pts]
    n = len(xs)
    slope = sum((p - sum(pans) / n) * (x - sum(xs) / n) for p, x in pts)
    sign = 1.0 if slope >= 0 else -1.0
    ys = [sign * x for x in xs]                      # now it should be non-decreasing in pan
    blocks = []                                      # pool adjacent violators: [sum, count]
    for y in ys:
        blocks.append([y, 1])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            s, c = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += c
    fit = [b[0] / b[1] for b in blocks for _ in range(b[1])]
    rms = math.sqrt(sum((f - y) ** 2 for f, y in zip(fit, ys)) / n)
    if rms > max_rms:
        raise ValueError("the spot jumped around instead of following the swivel steadily")
    pairs = [(sign * f, p) for f, p in zip(fit, pans)]       # (x, pan)
    pairs.sort()
    merged = []
    for x, p in pairs:                                       # equal x (a pooled flat run): one point, the middle pan
        if merged and abs(merged[-1][0] - x) < 1e-4:
            merged[-1][2].append(p)
        else:
            merged.append([x, p, [p]])
    curve = [[x, sum(ps) / len(ps)] for x, _, ps in merged]
    if len(curve) < 2:
        raise ValueError("the spot barely moved while the swivel turned")
    return curve, rms


class FollowCalibrator:
    STEPS = 9                   # pan steps (7..9)
    MIN_FOUND = 4               # fewer steps with a beam than this: it fails
    SETTLE_BASE_S = 1.0         # the motor lags the command: wait this + the travel time, then ask for a NEW photo
    SETTLE_DEG_S = 90.0
    PHOTO_WAIT_S = 30.0         # give up waiting for a fresh photo after this
    POLL_S = 0.5
    CAL_MAX_S = 180.0           # the heads' hold on the swivel lapses by itself this long after the last step
    SPAN_DEG = 60.0             # no limits set: Stage pan +- this

    def __init__(self, engine, fetch=None, decode=None, sleep=None, clock=None):
        self.engine = engine
        self.fetch = fetch or follow_http_get
        self.decode = decode or follow_decode_gray
        self.sleep = sleep or time.sleep
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._thread = None
        self._cancel = False
        self._why = "down"
        self.photo = b""                         # the baseline picture (the lit spots are drawn over it by the page)
        self._set(status="idle", message="", points=[], curve=[], head=None, angle="", step=0, steps=0)
        self._prev = None                        # (head, angle, curve before) for Undo

    def _set(self, **kw):
        with self._lock:
            st = getattr(self, "state", {})
            st.update(kw)
            self.state = st

    def status(self):
        with self._lock:
            cal = self.engine.heads.follow.cal
            return dict(self.state, has_photo=bool(self.photo), can_undo=self._prev is not None,
                        aim=None if cal is None else {"head": cal["head"], "pan": cal["pan"], "lit": cal["lit"]})

    # ---- one run -------------------------------------------------------------------------------------------------
    def start(self, head, angle=None):
        """Begin in a thread. Returns (ok, message)."""
        if self._thread is not None and self._thread.is_alive():
            return False, "A calibration is already running."
        fs = self.engine.heads.follow
        angle = str(angle or fs.angle or "")
        if not angle:
            return False, "Pick which camera tracks the people first."
        dmx = _DMX[0]
        if dmx is None or int(head) not in (dmx.head_starts or []):
            return False, "That swivel is not set up."
        self._cancel = False
        self._set(status="running", message="Starting...", points=[], curve=[], head=int(head), angle=angle, step=0, steps=0)
        self._thread = threading.Thread(target=self.run, args=(int(head), angle), name="follow-calibrate", daemon=True)
        self._thread.start()
        return True, ""

    def cancel(self):
        self._cancel = True

    def _pans(self, hm, head, side, home):
        lim = hm._limits_of(head)
        lo, hi = lim if lim is not None else (home[0] - self.SPAN_DEG, home[0] + self.SPAN_DEG)
        lo, hi = max(-hm.MAX_PAN_DEG, lo), min(hm.MAX_PAN_DEG, hi)
        n = self.STEPS
        return [lo + (hi - lo) * i / (n - 1) for i in range(n)]

    def _photo_after(self, url):
        """The first picture captured AFTER this moment: ask for the newest, remember its ETag, then wait for a newer one
        (its capture came after my request, so after the swivel had settled). (bytes, etag) or (None, None)."""
        self._why = "down"
        st, data, tag = self.fetch(url, None)
        if st != 200:
            return None, None
        self._why = "stale"
        deadline = self.clock() + self.PHOTO_WAIT_S
        while self.clock() < deadline and not self._cancel:
            self.sleep(self.POLL_S)
            self._ping_video()
            st, data2, tag2 = self.fetch(url, tag)
            if st == 200 and tag2 != tag:
                return data2, tag2
            if st not in (200, 304):
                return None, None
        return None, None

    def _no_picture(self, step):
        where = " at step %d" % step if step else ""
        if getattr(self, "_why", "down") == "stale":
            return ("The camera has not made a new picture%s (I waited %d seconds), so I cannot tell where the beam is. "
                    "Is that camera streaming?" % (where, int(self.PHOTO_WAIT_S)))
        return ("I could not get a picture from the video app (%s)%s. Is it running, and does that camera have a picture?"
                % (self._base(), where))

    def _ping_video(self):
        """A GET of the video app's /state makes it treat us as a viewer, so its tile photos come at the quick rate."""
        try:
            self.fetch(self._base() + "/state", None)
        except Exception:                                   # noqa: BLE001
            pass

    def _base(self):
        return self.engine.heads.follow.video_url.rstrip("/")

    def run(self, head, angle):
        """The whole calibration, synchronously (start() runs it in a thread; tests call it directly)."""
        eng = self.engine
        hm = eng.heads
        fs = hm.follow
        prev_scene = getattr(eng, "current", None) or "off"
        ok, msg, curve = False, "", []
        points = []
        try:
            dmx = _DMX[0]
            side = hm._sides(dmx).get(head, 1) if dmx is not None else 1
            home = hm.spot("stage", head, side)
            pans = self._pans(hm, head, side, home)
            url = "%s/api/tile/%s.jpg" % (self._base(), urllib.parse.quote(angle))
            self._set(steps=len(pans), message="Dark room: turning everything else off")
            try:
                eng.set_scene("off", instant=True, reason="follow-calibrate")
            except Exception:                               # noqa: BLE001
                pass
            # 1. the baseline: the swivel at the first angle, its light OFF
            self._aim(fs, head, pans[0], home[1], 0.0)
            self.sleep(self.SETTLE_BASE_S + abs(pans[0] - (hm.pos.get(head) or (pans[0], 0))[0]) / self.SETTLE_DEG_S)
            self._set(message="Taking the dark picture")
            base_jpg, _ = self._photo_after(url)
            if base_jpg is None:
                raise ValueError(self._no_picture(0))
            base = self.decode(base_jpg)
            self.photo = base_jpg
            # 2. the steps
            found = 0
            prev_pan = pans[0]
            for i, pan in enumerate(pans):
                if self._cancel:
                    raise ValueError("Stopped.")
                self._set(step=i + 1, message="Step %d of %d: swivel at %d degrees" % (i + 1, len(pans), round(pan)))
                self._aim(fs, head, pan, home[1], 1.0)
                try:
                    eng.note_user_activity()                # the auto cycler must not change the scene mid-run
                except Exception:                           # noqa: BLE001
                    pass
                self.sleep(self.SETTLE_BASE_S + abs(pan - prev_pan) / self.SETTLE_DEG_S)
                prev_pan = pan
                jpg, _ = self._photo_after(url)
                if jpg is None:
                    if self._cancel:
                        raise ValueError("Stopped.")
                    raise ValueError(self._no_picture(i + 1))
                x = follow_find_spot(base, self.decode(jpg))
                points.append({"pan": round(pan, 2), "x": None if x is None else round(x, 4)})
                found += x is not None
                self._set(points=list(points))
            if found < self.MIN_FOUND:
                raise ValueError("I could not see this swivel's beam in the picture (found it at %d of %d angles). "
                                 "Check the room is dark, there is haze or a wall for the beam to land on, and the "
                                 "camera can see where this swivel points." % (found, len(pans)))
            curve, rms = follow_fit_curve([(p["pan"], p["x"]) for p in points if p["x"] is not None])
            ok = True
            self._prev = (head, angle, [list(c) for c in (fs.curve_of(head, angle) or [])] or None)
            fs.set_curve(head, angle, curve)
            fs.set_angle(angle)
            msg = "Done: found the beam at %d of %d angles. The swivel will follow people along this line." % (found, len(pans))
        except ValueError as e:
            msg = str(e)
        except Exception as e:                              # noqa: BLE001  (never leave the stage dark or the head held)
            msg = "Something went wrong: %s" % (e,)
        finally:
            fs.cal = None
            try:
                if prev_scene and prev_scene != "off":
                    eng.set_scene(prev_scene, instant=True, reason="follow-calibrate-end")
            except Exception:                               # noqa: BLE001
                pass
        self._set(status="done" if ok else "failed", message=msg, curve=curve, points=points)

    def _aim(self, fs, head, pan, tilt, lit):
        fs.cal = {"head": int(head), "pan": float(pan), "tilt": float(tilt), "lit": float(lit),
                  "until": self.clock() + self.CAL_MAX_S}

    def undo(self):
        """Put the curve the head had before this calibration back (or none, if it had none)."""
        if self._prev is None:
            return False
        head, angle, prev = self._prev
        self.engine.heads.follow.set_curve(head, angle, prev)
        self._prev = None
        self._set(status="idle", message="Put back the line this swivel had before.", curve=prev or [])
        return True


def follow_cal_of(engine):
    """The one calibrator for this engine (made the first time it is asked for)."""
    cal = getattr(engine, "_follow_cal", None)
    if cal is None:
        cal = engine._follow_cal = FollowCalibrator(engine)
    return cal


def follow_instruments(fs, fetch=None):
    """What a swivel can be told to follow: the video app's tagged people, per camera angle -- {"reachable", "angles":
    [{"id", "name", "instruments": [...]}]}. Instruments already chosen on a swivel are always offered too, so a swivel set
    while the video app was down still shows what it follows."""
    fetch = fetch or follow_http_get
    st, data, _ = fetch(fs.video_url.rstrip("/") + "/state", None)
    out, reachable = [], False
    if st == 200:
        try:
            for a in json.loads(data).get("angles") or []:
                inst = sorted({str(p.get("instrument") or "").strip() for p in (a.get("people") or [])} - {""})
                if inst:
                    out.append({"id": str(a.get("id")), "name": str(a.get("name") or a.get("id")), "instruments": inst})
            reachable = True
        except (ValueError, AttributeError, TypeError):
            pass
    return {"reachable": reachable, "angles": out, "chosen": fs.instruments()}
