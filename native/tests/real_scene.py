"""Runs Stage Lighting's REAL scene loops, untouched, on a fake clock and a made-up map, and records what every light shows.
Nothing is transcribed, so this is the answer key for the C++ (and later for swapping the C++ into Stage Lighting itself).
Imports stage_lighting read-only: no server, no outputs, no threads. See gen_real_vectors.py."""
import ast, os, sys, types
SL = os.environ.get("STAGE_LIGHTING", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.dont_write_bytecode = True
sys.path.insert(0, SL); _cwd = os.getcwd(); os.chdir(SL)
import stage_lighting as sl
os.chdir(_cwd)
import time as _real_time

FRAME = 0.025


class Clock:
    """Stands in for the `time` module inside stage_lighting."""
    now = 0.0
    time = monotonic = perf_counter = staticmethod(lambda: Clock.now)
    @staticmethod
    def sleep(s): Clock.now += max(0.0, s)
    strftime, localtime, gmtime = _real_time.strftime, _real_time.localtime, _real_time.gmtime


class Rand:
    """Stands in for `random`: the plug's own xorshift stream, so both sides draw the same numbers."""
    def __init__(self, seed): self.x = seed & 0xFFFFFFFF
    def random(self):
        x = self.x; x ^= (x << 13) & 0xFFFFFFFF; x ^= x >> 17; x ^= (x << 5) & 0xFFFFFFFF; self.x = x
        return (x >> 8) / 16777216.0
    def Random(self, key):                                   # Stars picks each round's play by number: "stars-rope|7". more.cpp, stars_ropes
        return Rand(((int(key.rsplit("|", 1)[1]) * 2654435761) & 0xFFFFFFFF ^ 0x5BD1E995) or 1)
    def uniform(self, a, b): return a + (b - a) * self.random()
    def randrange(self, a, b=None): a, b = (0, a) if b is None else (a, b); return a + min(b - a - 1, int(self.random() * (b - a)))
    def randint(self, a, b): return self.randrange(a, b + 1)
    def choice(self, s): return s[self.randrange(len(s))]
    def shuffle(self, s):
        for i in range(len(s) - 1, 0, -1): j = self.randrange(i + 1); s[i], s[j] = s[j], s[i]
    def sample(self, s, k): s = list(s); self.shuffle(s); return s[:k]
    def choices(self, s, weights=None, k=1):
        w = list(weights or [1] * len(s)); out = []
        for _ in range(k):
            t, i = self.random() * sum(w), 0
            while i < len(w) - 1 and t >= w[i]: t -= w[i]; i += 1
            out.append(s[i])
        return out


class Stop(Exception): pass


class OrderedSet(set):
    """`set` for the scenes: walked smallest first, so a tie or a draw doesn't hang on Python's hashing."""
    def __iter__(self): return iter(sorted(set.__iter__(self)))


class NoDriver:
    """Is there, but can do nothing: a scene that tried to send would stop with an error."""
    def __getattr__(self, k): raise RuntimeError("the answer key tried to use the driver: " + k)


def _inner_loop(name):
    """A loop that set_scene keeps inside itself (Ocean, Everywhere), lifted out as it stands."""
    src = open(os.path.join(SL, "parts/16_engine_set_scene.py")).read()
    for f in ast.walk(ast.parse(src)):
        body = getattr(f, "body", None)
        if not isinstance(f, ast.If) or not any(isinstance(x, ast.FunctionDef) and x.name == name for x in body): continue
        keep = [x for x in body if isinstance(x, (ast.FunctionDef, ast.Assign))]
        wrap = ast.parse("def _made(self):\n    return %s" % name); wrap.body[0].body = keep + wrap.body[0].body
        got = {}; exec(compile(wrap, "16_engine_set_scene.py", "exec"), sl.__dict__, got); return got["_made"]
    raise LookupError(name)


class Event:
    """The loop's stop flag. Every wait is a frame: note the lights, move the clock."""
    def __init__(self, eng): self.e = eng
    def is_set(self): return False
    def wait(self, s=None):
        e = self.e; e.frames.append((Clock.now - e.t_start, list(e.shown)))
        if len(e.frames) >= e.want: raise Stop
        Clock.now += FRAME
        return False


class Tap:
    def __init__(self, beat_s): self.beat_seconds = beat_s; self.bpm = 60.0 / beat_s


def _plain_defaults():
    """Every `self.x = <plain value>` of the real __init__, so the stand-in starts out with Stage Lighting's own defaults."""
    out = {}
    tree = ast.parse(open(os.path.join(SL, "parts/21_scene_engine.py")).read())
    for f in ast.walk(tree):
        if not (isinstance(f, ast.FunctionDef) and f.name == "__init__"): continue
        for a in ast.walk(f):
            if isinstance(a, ast.Assign) and len(a.targets) == 1 and isinstance(a.targets[0], ast.Attribute):
                try: out[a.targets[0].attr] = ast.literal_eval(a.value)
                except ValueError:
                    v = a.value
                    if isinstance(v, ast.Call) and getattr(v.func, "id", "") in ("set", "dict", "list") and not v.args: out[a.targets[0].attr] = {"set": set, "dict": dict, "list": list}[v.func.id]()
    return out


DEFAULTS = _plain_defaults()


class _Lock:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    acquire = release = lambda self, *a, **k: True


class Engine(sl.SceneEngine):
    def __init__(self, n, rows, holes, scene, speed, drift, rgb, beat_s, frames, instant=True, strips=None, flips=(), air=()):     # not SceneEngine's own: that one starts threads
        import copy
        for k, v in DEFAULTS.items():
            try: setattr(self, k, copy.deepcopy(v))
            except AttributeError: pass                    # a read-only property
        self.virtual = sl.VirtualDriver(n); self._drift_lock = self._scene_lock = self._lock = _Lock()
        self.light_map = [None if i in holes else "dmx:%d" % (10 + 10 * i) for i in range(n)]
        self.row_layout, self.row_variant, self.grid_cols = rows, "audience", 0
        self._slots = [(i, 0) for i in range(n)]; self._slot_xy = [self._cell(i) for i in range(n)]
        self._strip_indices, self._seg_counts, self._seg_disabled, self._per_seg_cell_slot, self._slot_seg_pos = set(), {}, {}, {}, {}
        self._strip_raw_buf, self._dev_slot, self._dev_slots, self._highlight, self._highlight_fade, self._highlight_segs = {}, {}, {}, set(), {}, set()
        self.current, self.scene_speeds, self.scene_drifts = scene, {scene: speed}, {scene: drift}
        self.live_color = tuple(rgb); self.staged_color = tuple(rgb); self.drift_amount = drift; self.white_warmth = 1.0; self._instant = instant
        self.tap = Tap(beat_s); self.phase_origin = Clock.now; self.beat_latency = 0.0; self._tls = types.SimpleNamespace(stop=Event(self), gen=0)
        self._entry_gate = self._color_wash = self._color_fade = None; self._color_dirty = False
        for i in air: self.light_map[i] = "10.99.1.%d" % i      # a bulb on Wi-Fi
        self.real = NoDriver(); self._strip_n = {}
        if strips: self._lay_strips(strips, flips)
        self.shown = [(0, 0, 0)] * len(self._slots); self.frames = []; self.want = frames; self.t_start = Clock.now
    def _lay_strips(self, strips, flips):
        """{map cell: pieces}: Stage Lighting's own _build_slots lays every piece out as a light of its own."""
        for i in strips: self.light_map[i] = "10.99.0.%d" % i
        self._strip_indices = set(strips); self._comet_strip_indices = set(strips); self._bulb_string_indices = set()
        self._seg_counts = {i: strips.get(i, 1) for i in range(len(self.light_map))}
        self._per_segment_skus, self._seg_placements, self._strip_dir = set(), {}, {i: -1 for i in flips}
        self._strip_buf, self._strip_rest_buf, self._strip_bus, self._strip_lock = {}, {}, None, _Lock()
        self.real = None                                     # nothing to announce the pieces to
        self._build_slots(); self.real = NoDriver()
        self._strip_indices, self._comet_strip_indices = OrderedSet(strips), OrderedSet(strips)
    def _is_current(self, *a): return True
    def _stop_drift(self, *a, **k): pass                 # the real ones run a thread
    _restart_drift = _stop_drift
    def _fireworks_strips(self, *a, **k):
        if self._strip_indices: return super()._fireworks_strips(*a, **k)
    def _frame_wait_dt(self, *a, **k): return FRAME
    def _live_color_eased(self, *a, **k): return tuple(self.live_color)
    def _set_slot(self, s, r, g, b, on=True, *a, **k): self.shown[s] = (int(r), int(g), int(b)) if on else (0, 0, 0)
    def _set_light(self, i, r, g, b, on=True, *a, **k):
        for s in self._cell_slots(i) if self._strip_indices else (i,): self._set_slot(s, r, g, b, on)
    def _paint_reliable(self, colors):                       # the real one sends every look twice with a wait in between, for bulbs that miss one
        for i, c in enumerate(colors): self._set_slot(i, *(c or (0, 0, 0)))


def run(loop, seed=1, args=None, **kw):
    """The frames [(t, [(r, g, b), ...]), ...] of `loop` (a method name)."""
    Clock.now = 0.0; sl.time = Clock; sl.random = Rand(seed); sl.set = OrderedSet
    sl.SubdivideRuns.__init__.__defaults__ = (sl.random,)      # it holds on to the module it was defined with
    e = Engine(**kw)
    if loop.endswith("_thread"): f, args = _inner_loop(loop)(e), ()
    else: f = getattr(e, loop)
    try: f(*(kw["rgb"] if args is None else args))
    except Stop: pass
    return e.frames
