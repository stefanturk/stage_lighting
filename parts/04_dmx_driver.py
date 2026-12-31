# ── Drivers ───────────────────────────────────────────────────────────────────

class VirtualDriver:
    """Tracks the state of N virtual lights for the browser simulation."""

    def __init__(self, n=4):
        self._lights = [{"r": 0, "g": 0, "b": 0, "on": False} for _ in range(n)]
        self._lock = threading.Lock()
        # Beat Light: self._lights always holds the TRUE color (set_all/set_light/apply_frame are
        # untouched by pulsing). .state() applies pulse_blend live at read time instead — so a
        # scene writing concurrently during a flash is read back boosted consistently with
        # whatever's currently mid-ramp, rather than racing a separately-boosted cached copy.
        self.pulse_blend = 1.0   # 1.0 = normal (no effect); 0.0 = full flash peak
        self.pulse_cap = 5.0     # max peak multiplier; None = uncapped (Beat Light "hard" mode)
        self.pulse_tint = None   # Beat Light's flash tint (strip_worker._pulse_flash)
        # Parallel to _lights: True where this light is a DARK_REST_SCENES background rest rather
        # than the scene's own hero pixel, so .state() leaves it out of the flash (see _bri_apply).
        self._resting = [False] * len(self._lights)

    def set_all(self, r, g, b, on=True):
        with self._lock:
            self._lights = [{"r": r, "g": g, "b": b, "on": on}] * len(self._lights)
            self._resting = [False] * len(self._lights)   # a whole-fleet write has no rest pixels

    def set_light(self, index, r, g, b, on=True, resting=False):
        with self._lock:
            if 0 <= index < len(self._lights):
                self._lights[index] = {"r": r, "g": g, "b": b, "on": on}
                if index < len(self._resting):
                    self._resting[index] = resting

    def apply_frame(self, states):
        """Replace entire light state atomically. states: list of {r,g,b,on} dicts."""
        with self._lock:
            self._lights = list(states)
            self._resting = [False] * len(self._lights)

    def resize(self, n):
        with self._lock:
            self._lights = [{"r": 0, "g": 0, "b": 0, "on": False} for _ in range(n)]
            self._resting = [False] * n

    def set_length(self, n):
        """Grow or shrink to n lights, KEEPING the ones that stay. resize() blanks every light,
        which is right for a new map but wrong for the air load test adding fake strips to a
        running rig: the real lights would flash off for a frame."""
        with self._lock:
            k = min(n, len(self._lights))
            self._lights = self._lights[:k] + [{"r": 0, "g": 0, "b": 0, "on": False}
                                               for _ in range(n - k)]
            self._resting = (self._resting[:k] + [False] * n)[:n]

    def state(self):
        with self._lock:
            if self.pulse_blend == 1.0:
                return list(self._lights)
            out = []
            for i, d in enumerate(self._lights):
                if d["on"] and not (i < len(self._resting) and self._resting[i]):
                    orig = (d["r"], d["g"], d["b"])
                    r, g, b = _pulse_flash(*orig, self.pulse_cap, self.pulse_blend, self.pulse_tint)
                    out.append({"r": r, "g": g, "b": b, "on": True})
                else:
                    out.append(dict(d))
            return out


def is_dmx(addr):
    """A light_map address that is a DMX fixture ("dmx:<start channel>"), not a Govee IP.

    A wired DMX light is just one more 1-segment device to the engine: scenes, rollouts, Auto Dim
    and the sliders reach it through GoveeDriver.set_light like any bulb, and _send_ip hands it to
    DmxOutput instead of a socket. What it must NEVER do is enter a network path -- a probe, a
    discovery hint, the offline sweep, the unheard-gate -- where an address that cannot answer
    reads as a dead bulb."""
    return isinstance(addr, str) and addr.startswith("dmx:")


def dmx_start(addr):
    """Start channel (1-based) of a "dmx:N" address."""
    return int(addr[4:])


def _light_shapes(engine):
    """{map position: outline name} for every DMX light that isn't drawn as a circle."""
    d = dmx_output()
    out = {}
    for i, addr in enumerate(engine.light_map):
        if not is_dmx(addr):
            continue
        st = dmx_start(addr)
        if st == d.amki_start:
            out[str(i)] = "pentagon"
        elif d.is_scorp(st):
            out[str(i)] = "star"
        elif d.is_hex(st):
            out[str(i)] = "hexagon"
        elif d.is_fog(st):
            out[str(i)] = "cloud"
        elif not d.is_head(st):
            out[str(i)] = "rounded"
    return out


def dmx_label(start):
    """A DMX start channel the way a fixture's own menu shows it: 10 -> "A010" ("mention all
    DMX with address A (like A010) for address 10 ... This is helpful for people mapping",
    2026-10-17). For anything a person reads; light_map keys stay "dmx:N"."""
    return "A%03d" % int(start)


class _DmxSink(object):
    """One output of DmxOutput's "all" backend: its own handle, error, last-ok time and retry back-off, so one failing
    output never stalls another. `send(frame)` raises on failure; `close()` drops the handle; `kind` is "serial",
    "plug", "artnet" or "ola"; `is_present` is refreshed about once a second by DmxOutput._probe."""
    BACKOFF_MIN = 0.25
    BACKOFF_MAX = 2.0

    def __init__(self, kind, send, close):
        self.kind, self.send, self.close = kind, send, close
        self.is_present = False
        self.name = kind
        self.ok_t = 0.0             # monotonic time of the last good send
        self.err = None             # why the last send failed; None once one goes through
        self.down_since = None      # monotonic time sends started failing
        self.retry_at = 0.0         # no send before this (back-off)
        self.backoff = self.BACKOFF_MIN
        self.warned = False


class DmxOutput:
    """One DMX universe, pushed to OLA (or held in memory).

    Lights write RGB into a 512-byte buffer; one sender thread pushes the whole universe when it
    changed, at most SEND_HZ, plus a KEEPALIVE_S refresh. OLA itself keeps the cable refreshed
    between our sends, so a gap here never blacks a fixture out.

    The fixture layout is DATA (settings "dmx"), not code, because the ZQ01641's channel map was
    unconfirmed when this was written (2026-10-07): `rgb` are the 1-based offsets of red, green,
    blue within a fixture, and `fixed` pins every other channel to a constant -- the master dimmer
    at full (brightness rides on RGB, through the same _bri_apply window as a bulb), strobe off,
    mode manual. Confirming the real map means editing that block, nothing else.

    `spacing` is how far apart the fixtures' start addresses sit, and the first one sits at
    `spacing` too: at 10, the pars are set to 10, 20, 30 ... instead of the footprint's 1, 8, 15,
    22 ... -- numbers you can set on a fixture's menu without working anything out. The unused
    channels in between cost nothing (8 pars still reach only channel 86 of 512).

    Backends: "all" (the default, "auto" is the same: EVERY output that is present gets the identical frame at once --
    the USB-DMX cable, the wireless plug's USB port, every plug heard on Wi-Fi, and OLA when there is no cable and OLA
    is installed; each is an independent sink with its own error and back-off, see _send_multi; `backend` then names the
    cable-or-OLA fallback as it always did), "ola" (ola.StreamingClient, imported lazily so a Mac without OLA still runs),
    "serial" (a dumb FTDI USB-DMX cable such as the DSD TECH SH-RS09B, driven directly with
    pyserial: no OLA, works on the Mac and the Pi) and "null" (keeps frames in memory: the
    simulator and tests), plus the wireless DMX plug (dmx_wifi repo): "artnet" (UDP port 6454 to each IP in
    settings "plugs", 40 Hz, universe "artnet_universe") and "plug" (Enttec DMX USB Pro frames down the plug's own USB
    serial port; the plug makes the break itself). Naming one of the old backends explicitly behaves exactly as it
    always did. A failing output logs once and keeps retrying quietly; the rest of the rig never waits on it.

    `smooth_s` eases every colour channel toward what the engine wrote (a time constant, 0 =
    snap). A Govee bulb blurs anything faster than its own fade, so the engine's fast steps --
    a 0.4s hold ramp re-mixed every frame with a scene still moving underneath -- were never
    seen on a bulb; a par shows each one and reads as colour flicker (by eye, 2026-10-10).
    Only the RGB channels ease: a fixed channel (strobe, mode) must never sweep through values.
    `buf` stays the engine's target; `last_frame` is what went out.

    `delay_s` holds every frame back that long before it goes out (default 0 = off since
    2026-10-11: the user found 0.2 unnecessary by eye; strips use DEVICE_DELAY_DEFAULT_STRIP_S
    0.1). Kept as a setting in case a par ever needs to wait for the Govee lights beside it. Beat Light's flash is already baked into `buf` by _send_ip, so it
    rides the same line and stays on the colour it flashes -- unlike strips, no separate
    pulse queue is needed.

    A dumb cable is only alive while we refresh it -- there is no OLA holding the last frame -- so
    "serial" sends every tick, changed or not, and always the full 512-channel universe (~23ms on
    the wire): a cheap par flickered on a short 27-channel frame and was steady on a full one
    (by eye, 2026-10-10). `port` "auto" takes the first /dev/cu.usbserial-*
    (macOS's built-in FTDI driver) or /dev/ttyUSB* (Linux)."""

    SEND_HZ = 40.0
    PAR_MAX = 19                    # Fixed pars that fit (A010-A190), layout 4
    KEEPALIVE_S = 1.0
    DEFAULTS = {"backend": "all", "universe": 1, "count": 0, "footprint": 7, "spacing": 10,
                "start": 10,
                "rgb": [2, 3, 4], "fixed": {"1": 255, "5": 0, "6": 0, "7": 0}, "port": "auto",
                "smooth_s": 0.1, "gamma": 2.2, "delay_s": 0.0, "gap_ms": 8, "break": "baud",
                "enabled": True,
                # The wireless DMX plug (dmx_wifi repo, 2026-12-18). Backend "artnet": one UDP packet per
                # frame to each IP in "plugs" (or the LAN broadcast when "broadcast" is on). Backend "plug":
                # Enttec DMX USB Pro frames down the plug's own USB serial port ("plug_port" "auto" = the
                # first /dev/cu.usbmodem* or /dev/ttyACM*; the eval board's UART bridge is /dev/cu.usbserial*
                # and so has to be named, since "auto" would mistake it for the plain DMX cable).
                "plugs": [], "broadcast": False, "artnet_universe": 0,
                "plug_port": "auto", "plug_baud": 115200, "plug_usb_id": "303a:1001",
                # Finding plugs by itself: ArtPoll every plug_poll_s, keep the ArtPollReply nodes whose short
                # name starts with plug_name (the plug answers "DMX-plug-<4 digits>"). A plug unheard for
                # plug_lost_s drops off the list. A non-empty "plugs" list is an override: only those IPs.
                "plug_name": "DMX-plug", "plug_poll_s": 5.0, "plug_lost_s": 30.0,
                "plug_poll_to": ["255.255.255.255"]}
    # Moving heads (settings "dmx" -> "heads"), a second fixture profile on the same universe.
    # 13-channel layout confirmed by eye on the first head, 2026-10-13 (address A010):
    #   1 pan (0..255 = ~450 deg)   2 tilt (128 = straight up; lower leans toward the plug side)
    #   3 motor speed (higher = SLOWER)   4 dimmer   5 strobe (untested, held 0)
    #   6-9 R G B W (a real white LED)   10 green laser (dimmable: 10 = dim, 255 = full)
    #   11 ring pattern (0 off; 20 red/green spin, 70 green/blue full, 128 green slow spin,
    #      170 red+green counter-spin, 230+ fast multicolour flashing)   12 ring spin speed
    #   13 the head's own auto show (held 0)
    # Addresses (layout 3, 2026-10-17): the heads own 1-99 -- 10, 30, 50, 70, at most
    # HEAD_MAX -- the AMKI laser light sits at 85 (see AMKI_DEFAULTS), and the pars start
    # above them at 100, 110, ... The heads are the rig's own;
    # pars are borrowed add-ons, so they take what's left. Was pars 10.. and heads 300.., then
    # pars 110.. (layout 2); see _migrate_dmx_layout.
    #   pan/tilt   8-bit position; home_* is straight up (calibrated later on the rig)
    #   speed      the head's own motor speed; 0 is usually fastest. The engine glides the
    #              position itself at frame rate, so the motor only has to follow.
    #   dimmer     held at 255: brightness rides on RGBW like every other light
    #   rgbw       colour; white = min(r, g, b) so pastels come out brighter
    #   ring/laser  0 = off, ring_on/laser_on when the engine turns them on
    #   fixed      strobe 0 (never used: flashes are software), auto/sound mode 0, reset 0
    HEAD_MAX = 4
    HEAD_DEFAULTS = {"count": 0, "start": 260, "spacing": 20, "footprint": 13,
                     "pan": 1, "tilt": 2, "speed": 3, "dimmer": 4, "rgbw": [6, 7, 8, 9],
                     "ring": 11, "laser": 10, "fixed": {"5": 0, "12": 0, "13": 0},
                     "motor_speed": 0, "ring_on": 128, "laser_on": 255,
                     "home_pan": 128, "home_tilt": 128, "pan_deg": 450, "tilt_deg": 180,
                     "pan_sign": 1, "tilt_sign": 1, "aim_offset_deg": -45.0}
    # Swivel Color-Wheel (MINGJIE 60W moving head, 9-channel mode, 2026-11-28; from its manual):
    #   1 pan  2 tilt  3 colour (0-139 picks a wheel slot, 140-255 = auto colour change)
    #   4 pattern (0 = fixed)  5 strobe (0 = none)  6 dimmer  7 pan/tilt speed
    #   8 auto mode (0 = off)  9 RESET (250-255 held 5 s resets the head: MUST stay 0)
    # No RGB: brightness is the dimmer, colour is the nearest wheel slot. It moves exactly like
    # the RGB+Laser swivels (it is one of the "heads": same pan/tilt/mirroring code), but has no
    # laser or ring. Set its menu to bLAnd=bLAc (dark with no DMX) and SH 0.
    # pan 540 / tilt 270 degrees are the manual's. Its 11-channel mode (photo 2026-12-26) puts a fine
    # channel after pan and after tilt, the rest in the same order: use it if slow sweeps look steppy.
    # home_pan by eye on both, 2026-12-26: 128/128 is straight up but a quarter turn off, raw pan up
    # turns counter-clockwise from above like the RGB+Laser ones, and raw 86 / 170 leans at the audience.
    # So 128 - 90 degrees is the audience, which the engine calls aim_offset_deg: 128 - 42.5 + 21.25.
    WHEEL_MAX = 4
    WHEEL_DEFAULTS = {"count": 0, "start": 340, "spacing": 10, "on": True, "fine": False}
    WHEEL_PROFILE = {"footprint": 9, "pan": 1, "tilt": 2, "colour": 3, "pattern": 4, "dimmer": 6, "speed": 7,
                     "rgbw": [], "ring": 0, "laser": 0, "fixed": {"4": 0, "5": 0, "8": 0, "9": 0},
                     "motor_speed": 0, "home_pan": 106.75, "home_tilt": 128,
                     "pan_deg": 540, "tilt_deg": 270, "pan_sign": 1, "tilt_sign": 1,
                     "aim_offset_deg": -45.0}
    # The 11-channel mode ("a good idea because they are a bit choppy", 2026-12-28): one 8-bit step is 2.1 degrees of
    # pan, which shows on a slow move; the fine channels cut it into 256. Settings "wheel": {"fine": true}, Devices'
    # box, OFF until the lights' own menus say 11: a light in the other mode reads its colour as its tilt and its
    # dimmer as its own shows. 11 channels don't fit 10 apart, so the second sits at 351, and
    # the fourth goes past the fog machine (373 would run into the Scorpions at 380).
    WHEEL_PROFILE_FINE = dict(WHEEL_PROFILE, footprint=11, pan_fine=2, tilt=3, tilt_fine=4, colour=5, pattern=6,
                              dimmer=8, speed=9, fixed={"6": 0, "7": 0, "10": 0, "11": 0})
    WHEEL_STARTS_FINE = (340, 351, 362, 460)
    # Wheel slots: (ch3 value, (r, g, b) it shows), by eye at the rig 2026-12-26: 10 steps a slot,
    # these are the middles. 80-139 are half-and-half colours: WHEEL_SPLITS.
    WHEEL_SLOTS = [(5, (255, 255, 255)), (15, (255, 0, 0)), (25, (255, 220, 0)), (35, (0, 0, 255)),
                   (45, (0, 255, 0)), (55, (255, 110, 0)), (65, (160, 0, 255)), (75, (0, 210, 255))]
    # (ch3 value, its two colours): the pairs of neighbours on the wheel, 10 steps a pair like the whole
    # colours, these are the middles. By eye at the rig 2026-12-27; there are six, none with white,
    # and every blue in them is the light one.
    WHEEL_SPLITS = [(85, (160, 0, 255), (0, 210, 255)), (95, (160, 0, 255), (255, 110, 0)),
                    (105, (255, 110, 0), (0, 255, 0)), (115, (0, 255, 0), (0, 210, 255)),
                    (125, (0, 210, 255), (255, 220, 0)), (135, (255, 220, 0), (255, 0, 0))]
    # The pattern wheel (ch4), by eye the same evening: 8 steps a slot. 64-127 is the same with a shake
    # ("bad"), 128-255 flips through them all; neither is used. One pattern a scene: HeadMotion.PATTERNS.
    WHEEL_PATTERNS = {"plain": 4, "circle": 12, "spiderweb": 20, "trifecta": 28, "maze": 36, "dots": 44,
                      "swirl": 52, "tiger": 60}
    WHEEL_WHITE_SAT = 0.35          # paler than this is white
    WHEEL_STICK_DEG = 6.0           # a drifting colour must be this much nearer to turn the wheel
    # The wheel turns past every colour on the way, so the beam is dark while it does: this
    # much, plus this much a slot. By eye it turns about 0.1 s a slot (0.7 s end to end); the first
    # number is the safe margin ("not quite long enough for all color changes", 2026-12-26).
    WHEEL_TURN_S = (0.20, 0.10)
    WHEEL_HOLD_S = 0.4              # a lit colour stays at least this long: a scene changing colour
                                    # faster than the wheel turns skips colours, it doesn't go dark
    # The whip (`wheel_whip`, holding Rainbow while it plays): the wheel is sent end to end and turned
    # round as it arrives, lit all the way, so it never rests on a colour. 0.7 s each way, by eye.
    WHEEL_WHIP_S = 0.7
    # The AMKI "15 Eyes" laser/LED party light (YSH-502), one of it, settings "dmx" -> "amki".
    # 11 channels, confirmed by eye 2026-10-17 (manual + poking, rig paused):
    #   1 mode (0 = DMX; higher = its own sound/auto shows)   2/3 red laser left/right
    #   4 green laser   5 blue laser   6 laser motor speed   7 UV LEDs   8-10 LED red/green/blue
    #   11 LED flash (0 = LEDs OFF, 1-4 steady, 5-29 random, 30+ strobe slow->fast)
    # Lasers and UV dim (laser: 255 full, 128 mid, 40 barely, 20 off). Motor: 0-22 stopped, 26
    # slowest moving, ~50 already as fast as 255; the line <-> circle switching is the light's own.
    # Address 85 (user's pick, 2026-10-17): the gap between the last swivel (70-82) and the
    # first par (100). A 5th swivel or a second special light would not fit there.
    # More than one (2026-10-18, "Need to have ability for multip DMX background (just provide
    # address 085 now ...)"): every one is set to the same address and they light as one, so the
    # count is only what Devices shows -- Map still places one Background. It's on while its
    # tick box is on and the count is above 0, like the swivels' row.
    AMKI_DEFAULTS = {"on": False, "start": 420}
    AMKI_MAX = 4
    AMKI_FOOTPRINT = 11
    AMKI_CH = {"mode": 1, "red_l": 2, "red_r": 3, "green": 4, "blue": 5, "motor": 6, "uv": 7,
               "rgb": (8, 9, 10), "flash": 11}
    AMKI_STEADY = 2                 # ch11: LEDs on, no flashing
    # The ADJ Mega Hex Par (borrowed, 2026-11-02), settings "dmx" -> "hex": a par with six LED
    # colours. Set on the par to its 8-channel mode (Ch08), from the ADJ manual (06-19-2023, map
    # unchanged since the 2017 release; NOT yet checked on a real unit):
    #   1-3 R G B   4 white   5 amber   6 UV   7 master dimmer   8 shutter (0-31 = LEDs OFF,
    #   32-63 = on, 64+ strobes) -- held at HEX_SHUTTER_OPEN or the par shows nothing.
    # Addresses 260, 270, ... up to 8 of them (user, 2026-11-02: "save room for at least 12-16
    # PARs so I never have to change that. The Hex pars can go above"): the Fixed pars keep
    # 100-259 (16 of them), the Scorpions sit at 400/410. A Hex Par is a "par" everywhere a
    # par is (Map, Front White), but with its own brightness window ("hex", _bri_kind) and a
    # Blacklight box: its UV is on in the DARK scenes only (HeadMotion._tick_hex).
    HEX_DEFAULTS = {"count": 0, "start": 200, "spacing": 10, "on": True, "uv": True}
    HEX_MAX = 6
    HEX_FOOTPRINT = 8
    HEX_CH = {"rgb": (1, 2, 3), "white": 4, "amber": 5, "uv": 6, "dimmer": 7, "shutter": 8}
    HEX_SHUTTER_OPEN = 48
    # How much green an amber LED shows next to its red (amber ~ 255, 191, 0). A GUESS from the
    # usual 590nm amber; the split in set_rgb only decides how much of an orange is amber.
    HEX_AMBER_G = 0.75
    # The Chauvet Scorpion Dual RGB ILS (borrowed, 2026-11-02), settings "dmx" -> "scorp": a
    # strong aerial laser, its own thing apart from the swivel/Background lasers (HeadMotion
    # _tick_scorp plays it by scene "feel"). 10 channels, from the Chauvet manual Rev. 3, NOT yet
    # checked on a real unit:
    #   1 mode (0-17 = DMX manual)  2 pattern (32 shapes, 8 values each: SCORP_PAT_DMX)
    #   3 colour (0-14 = OFF -- and every other channel is dead until it's >= 15; SCORP_COLOUR)
    #   4 strobe (0-4 none, 5-255 slow -> fast, while ch3 is 15-126)  5 zoom (0-127 manual
    #   100% -> 5% size; 128-169 / 170-209 / 210-255 auto shrink / grow / both, slow -> fast)
    #   6 pan  7 tilt (0-127 manual, about +-15 deg; 128-191 auto sweep slow -> fast, 192-255
    #   reverse fast -> slow)  8-10 X/Y/Z rolling (same split; manual is 0-359 deg)
    # No dimmer: a laser is on in one of 7 colours or off. Addresses 400, 410 (user, 2026-11-02:
    # "scorpions could be off by 10"), far above the pars. It follows the colour of the lights
    # around its Map spot by vote, not a pixel. Tilt is only ever manual, inside the clean
    # 32..96 stretch (SCORP_AIM_DMX), never an auto sweep; each laser's own up/down limits are
    # set in Pointing > Lasers (HeadMotion.scorp_limits).
    # glide: the Devices "Up/down" box (2026-11-05). Off = every scene plays as usual but never
    # moves up/down, holding each laser at its calibrated straight out -- one controllable
    # plane, e.g. before the venue's limits are set.
    # linear: the Devices "Linear" box (2026-11-11). On = the flat line-ish shapes (safe with the
    # lasers facing the audience). Off = real shapes (star, plus, triangles...), for lasers
    # aimed straight up (HeadMotion.SCORP_SHAPES_ALT).
    SCORP_DEFAULTS = {"count": 0, "start": 380, "spacing": 10, "on": True, "lasers": True,
                      "glide": True, "linear": True}
    SCORP_MAX = 4
    # The fog machine (2026-12-26), settings "dmx" -> "fog": 2000 W, two nozzles, 16 RGB LEDs, 13
    # channels, mapped by eye. 1 fog; 2-4 left R G B; 7-9 right R G B; 5 / 10 strobe and 12 its own
    # auto show (never used, held 0); 6, 11, 13 did nothing visible (held 0). The LEDs are one Map
    # light in two halves, fed as a 2-segment strip (SceneEngine._wired_strip_tick), lit with the scene
    # whether or not it is fogging. Fog is NOT in `buf`: it is a level with a deadline (fog()) laid over each frame
    # as it goes out, so no stale buffer, settings change or crashed caller can keep it on.
    FOG_DEFAULTS = {"on": False, "start": 440, "leds": True}     # leds: Devices' LEDs box
    FOG_FOOTPRINT = 13
    FOG_RGB = ((2, 3, 4), (7, 8, 9))    # left half, right half
    FOG_MIN = 48                    # the weakest level that makes fog (32 makes none)
    FOG_ASK_MAX_S = 10.0            # the longest one fog() call can run
    FOG_RUN_MAX_S = 31.0            # and the longest unbroken run, however often it is renewed
    # Fog Max Brightness (2026-12-27): fog throws the machine's lights to full, in the scene's colour,
    # for this long after it ends, then they ease back to the scene's own brightness over this long.
    FOG_KICK_HOLD_S, FOG_KICK_FADE_S = 60.0, 120.0
    SCORP_FOOTPRINT = 10
    SCORP_CH = {"mode": 1, "pattern": 2, "colour": 3, "strobe": 4, "zoom": 5, "pan": 6,
                "tilt": 7, "xroll": 8, "yroll": 9, "zroll": 10}
    SCORP_COLOUR = {"multi": 22, "red": 38, "green": 54, "blue": 70, "yellow": 86,
                    "magenta": 102, "cyan": 118}

    # Aim, found by eye on the real unit (2026-11-05, shape 22): manual tilt is NOT a straight
    # 0-127 travel but a loop -- 0 straight out, 16 mid high, 32 most up, 64 straight, 80 down,
    # 96 most down, 112 mid low, 127 straight again -- so only 32..96 is one clean sweep. Pan
    # looks the same kind of knob (it turns the shape on the spot: a flat line got shorter at
    # 96 and squeezed small at 32 instead of sliding over). SCORP_AIM_DMX is the translator:
    # -100..100 onto that stretch, 0 = straight out, +100 = most up (tilt 32); for pan, which
    # end is left is not checked yet.
    SCORP_AIM_MID = 64
    SCORP_AIM_REACH = 32

    @classmethod
    def SCORP_AIM_DMX(cls, v):
        """Our aim -100..100 (0 straight out, + = up for tilt) -> the raw ch6/ch7 value."""
        v = max(-100.0, min(100.0, float(v)))
        return int(round(cls.SCORP_AIM_MID - cls.SCORP_AIM_REACH * v / 100.0))

    @staticmethod
    def SCORP_PAT_DMX(n):
        """Ch2 value for the manual's pattern number n (1..32), mid-band."""
        return (max(1, min(32, int(n))) - 1) * 8 + 4

    def __init__(self, cfg=None):
        c = dict(self.DEFAULTS)
        c.update(cfg or {})
        # "all" / "auto" (the default since 2026-12-19): every output that is present gets every frame (see _send_multi).
        # Before that "auto" (2026-12-06) picked ONE: the USB cable when one is plugged in, else OLA. Any other value
        # names one backend and behaves exactly as it always did.
        self._backend_cfg = str(c["backend"])
        self.multi = self._backend_cfg in ("auto", "all")
        self.port = str(c["port"])
        self.plugs = [str(x).strip() for x in (c["plugs"] or []) if str(x).strip()]
        self.broadcast = bool(c["broadcast"])
        self.artnet_universe = max(0, min(32767, int(c["artnet_universe"])))
        self.plug_port = str(c["plug_port"])
        self.plug_baud = max(9600, int(c["plug_baud"]))
        self.plug_usb_id = str(c["plug_usb_id"]).strip().lower()    # "" = no check
        self._udp = None            # Art-Net socket, opened on the first frame
        self.plug_name = str(c["plug_name"])
        self.plug_poll_s = max(0.5, float(c["plug_poll_s"]))
        self.plug_lost_s = max(self.plug_poll_s * 2, float(c["plug_lost_s"]))
        self.plug_poll_to = [str(x) for x in (c["plug_poll_to"] or [])]
        self._found = {}            # ip -> {"name", "long", "port", "t"} from ArtPollReply
        self._found_lock = threading.Lock()
        self._poll_thread = None
        self._art_seq = 0
        self._plug_ready_t = 0.0    # the plug resets when its port opens: no frames until then
        self._plug_ser = None       # the plug's USB serial port (the cable's is self._serial)
        self._sinks = []            # "all" backend: the outputs, see _send_multi
        self._present_t = -1e9      # last time the outputs' devices were looked for
        self._multi_t0 = None       # first frame of the "all" backend: starts the start-up grace
        self._ok_names = None       # the working outputs at the last look, to log joins and leaves
        self._ola_last, self._ola_t, self._ola_ok = None, 0.0, None
        self.backend = self._resolve_backend()
        self.universe = int(c["universe"])
        self.count = max(0, int(c["count"]))
        self.footprint = max(1, int(c["footprint"]))
        self.spacing = max(self.footprint, int(c["spacing"]))
        self.start = max(1, int(c["start"]))
        self.rgb = [int(x) for x in c["rgb"]][:3]
        self.fixed = {int(k): max(0, min(255, int(v))) for k, v in (c["fixed"] or {}).items()}
        self.smooth_s = max(0.0, float(c["smooth_s"]))
        # Brightness curve for every colour channel (pars and heads). A par or head is linear --
        # half the number is half the power, which the eye sees as nearly full -- while a Govee
        # bulb curves its own dimming, so at the same scene level the DMX lights looked brighter
        # than the bulbs beside them and Beat Light's dips barely showed (user, 2026-10-16:
        # "curve them differently so they are actually darker more of the time"). 1.0 = linear.
        self.gamma = max(0.2, min(5.0, float(c["gamma"])))
        self._gamma_lut = bytes(int(round(255 * (v / 255.0) ** self.gamma)) for v in range(256))
        self.delay_s = max(0.0, min(2.0, float(c["delay_s"])))
        # Quiet time after each serial frame before the next BREAK (see _send_serial). Bigger is
        # fewer frames a second but more room for USB/Pi timing jitter. Tried 20 on 2026-10-11
        # for 6 pars on long cable that flashed off now and then; no better by eye, back to 8.
        self.gap_s = max(0.001, min(0.2, float(c["gap_ms"]) / 1000.0))
        # How the serial backend starts each frame. "baud" (default): one 0x00 byte at 76800
        # baud, i.e. 117us low then 26us high, then back to 250000. "ioctl": pyserial's
        # break_condition. On the Pi (Linux ftdi_sio) the ioctl BREAK made 6 pars flash about
        # once a second even on a still frame with nothing else running; the baud break gave
        # 0 flashes in the same still-colour test (2026-10-11).
        self.break_mode = "ioctl" if str(c["break"]) == "ioctl" else "baud"
        # Devices panel "on" switch for every wired light at once. Off: Map stops offering
        # them and the universe is held at 0 (the count is kept for switching back on).
        self.enabled = bool(c["enabled"])
        # ...and per type (Devices panel, one tick box a row like the Govee types): a par or head
        # switched off is skipped by Map and held dark; a head stays parked straight up.
        self.pars_on = bool(c.get("pars_on", True))
        h = dict(self.HEAD_DEFAULTS)
        h.update(c.get("heads") or {})
        self.head = h
        self.heads_on = bool(h.get("on", True))
        # The swivels' green lasers, all of them (Devices, a tick box on the DMX Swivel row): off
        # holds the laser channel at 0 whatever asks for it -- a venue that says no lasers
        # (2026-10-16). Enforced in set_head, the one place a laser level reaches the wire.
        self.lasers_on = bool(h.get("lasers_on", True))
        # The swivels' "fully off when dim" rule (BEAM_CUT). Was a Devices box 2026-10-17 to try
        # without; the box was removed 2026-10-18 ("We can remove the dmx swivel off when dim
        # switch") and the rule is always on. A saved beam_cut is ignored.
        self.beam_cut = True
        self.head_footprint = max(1, int(h["footprint"]))
        self.head_spacing = max(self.head_footprint, int(h["spacing"]))
        hs = max(1, int(h["start"]))
        self.head_starts = [hs + k * self.head_spacing
                            for k in range(max(0, min(self.HEAD_MAX, int(h["count"]))))
                            if hs + k * self.head_spacing + self.head_footprint - 1 <= 512]
        self.rgb_head_starts = list(self.head_starts)
        # The Color-Wheel swivels join the same head machinery (pan/tilt/mirroring, the lists
        # below) but keep their own channel table, found per start with profile().
        wh = dict(self.WHEEL_DEFAULTS)
        wh.update(c.get("wheel") or {})
        self.wheel_on = bool(wh["on"])
        self.wheel_count = max(0, min(self.WHEEL_MAX, int(wh["count"])))
        self.wheel_fine = bool(wh.get("fine"))
        wp = dict(self.WHEEL_PROFILE_FINE if self.wheel_fine else self.WHEEL_PROFILE)
        wp["fixed"] = dict(wp["fixed"])
        self.wheel = wp
        wsp = max(wp["footprint"], int(wh["spacing"]))
        ws = max(1, int(wh["start"]))
        self.wheel_starts = [ws + k * wsp for k in range(self.wheel_count)
                             if ws + k * wsp + wp["footprint"] - 1 <= 512]
        if self.wheel_fine and ws == self.WHEEL_DEFAULTS["start"]:
            self.wheel_starts = list(self.WHEEL_STARTS_FINE[:self.wheel_count])
        self._wheel_set = frozenset(self.wheel_starts)
        self.head_starts = self.head_starts + self.wheel_starts
        self._head_set = frozenset(self.head_starts)
        self.head_fixed = {int(k): max(0, min(255, int(v))) for k, v in (h["fixed"] or {}).items()}
        a = dict(self.AMKI_DEFAULTS)
        a.update(c.get("amki") or {})
        st = max(1, min(512 - self.AMKI_FOOTPRINT + 1, int(a["start"])))
        self.amki_count = max(0, min(self.AMKI_MAX, int(a.get("count", 1 if a["on"] else 0))))
        self.amki_start = st if (bool(a["on"]) and self.amki_count) else None
        # The DMX Laser's own Lasers and LEDs boxes (Devices, 2026-10-18: "The new laser needs a
        # laser on off switch too ... should also have a "LED" Enable disable"). Independent of
        # the swivels' Lasers box. Enforced in set_amki / set_rgb, where the levels reach the wire.
        self.amki_lasers_on = bool(a.get("lasers", True))
        self.amki_leds_on = bool(a.get("leds", True))
        # ...and its Blacklight box (2026-10-18). The UV is otherwise at full all the time.
        self.amki_uv_on = bool(a.get("uv", True))
        x = dict(self.HEX_DEFAULTS)
        x.update(c.get("hex") or {})
        xs, xsp = max(1, int(x["start"])), max(self.HEX_FOOTPRINT, int(x["spacing"]))
        self.hex_on = bool(x["on"])
        self.hex_count = max(0, min(self.HEX_MAX, int(x["count"])))
        self.hex_starts = ([xs + k * xsp for k in range(self.hex_count)
                            if xs + k * xsp + self.HEX_FOOTPRINT - 1 <= 512]
                           if self.hex_on else [])
        self._hex_set = frozenset(self.hex_starts)
        self.hex_uv_on = bool(x["uv"])
        self.hex_uv = 0             # 0..255 the Hex Pars' UV now (HeadMotion._tick_hex)
        sc = dict(self.SCORP_DEFAULTS)
        sc.update(c.get("scorp") or {})
        ss, ssp = max(1, int(sc["start"])), max(self.SCORP_FOOTPRINT, int(sc["spacing"]))
        self.scorp_on = bool(sc["on"])
        self.scorp_count = max(0, min(self.SCORP_MAX, int(sc["count"])))
        self.scorp_starts = ([ss + k * ssp for k in range(self.scorp_count)
                              if ss + k * ssp + self.SCORP_FOOTPRINT - 1 <= 512]
                             if self.scorp_on else [])
        self.scorp_lasers_on = bool(sc["lasers"])
        self.scorp_glide_on = bool(sc["glide"])
        self.scorp_linear_on = bool(sc["linear"])
        fg = dict(self.FOG_DEFAULTS)
        fg.update(c.get("fog") or {})
        self.fog_start = (max(1, min(512 - self.FOG_FOOTPRINT + 1, int(fg["start"])))
                          if fg["on"] else None)
        self.fog_leds_on = bool(fg["leds"])
        self._fog_level, self._fog_until, self._fog_from, self._fog_sent = 0, 0.0, 0.0, 0
        self._fog_rgb = [(0, 0, 0)] * len(self.FOG_RGB)     # what the scene wants on each half
        self._fog_kick_from = -1e9                          # when the last fog ends / ended
        self._fog_leds, self._unplaced = {}, ()             # as last sent
        self._fog_ident = ((0, 0, 0), 0.0)                  # Map's identify colour, and until when
        # The AMKI's LEDs, switched by HeadMotion (_tick_amki): off in the dark scenes, where it
        # is UV and lasers only. _amki_rgb is the colour last asked for, to repaint on a switch.
        self.amki_led_on = True
        self._amki_rgb = (0, 0, 0)
        # Held scene button (SceneEngine._hold_strobe_edge): True on the strobe's dark half. The
        # wire frame then has every colour dark -- pars, the swivels' dimmers, the DMX Laser's
        # LEDs -- while lasers, motors and positions carry on. DMX has no Beat Light path.
        self.strobe_dark = False
        self.fog_lit = 1.0          # HeadMotion eases it to 0 in the lasers' scenes: the fog lights dark
        # Set by HeadMotion every tick for the scene playing (see set_rgb): the white LED alone,
        # hold the last lit colour through the scene's dark moments, a per-head tint override.
        self.white_only = False
        self.head_hold = False
        self.head_tint = {}
        # head start -> (0..255, white LED alone?): that head shows this level whatever the scene
        # paints (HeadMotion's pointing overrides: Disco Ball, a mic's spot, the Pointing page).
        # All four LEDs, or the white LED alone for a mic ("Make mic light just be white light,
        # no RGB, for the swivel", 2026-10-17). Per head, which the global flags here can't say.
        self.head_override = {}
        # The colour a head shows in "full colour" (the wake-up X, a held scene) when the scene has
        # painted none yet and the head has no last colour: after a restart that was pure white.
        # HeadMotion keeps it at the engine's live colour (2026-12-05).
        self.head_fallback = (255, 255, 255)
        # Heads whose beam is dark by design while their laser/ring play (Sparkle, Aurora): the
        # colour goes to black but the dimmer stays at full. The head's master dimmer seems to
        # dim the laser too -- Sparkle's lasers never showed with the dimmer at 0 (2026-10-14,
        # a guess from the rig: the wire said laser 255).
        self.head_blank = set()
        self.head_full = None       # "full"/"white"/"colour": a location scene's heads at full
        self._head_last = {}        # head start -> last non-black colour the scene painted
        self._head_lvl = {}         # head start -> 0..1 its RGBW level as last written
        self._head_dim = {}         # head start -> 0..1 the dimmer HeadMotion asked for
        self.wheel_whip = False     # see WHEEL_WHIP_S
        self.wheel_pattern = "plain"                    # WHEEL_PATTERNS, set by HeadMotion
        self.wheel_slots = {}                           # wheel swivel -> the ch3 value HeadMotion holds it on
        self.wheel_floor = 0.0                          # 0..1: scene paint never dims a wheel below this
        self.rgb_floor = 0.0                            # the same for the RGB+Laser ones (HeadMotion.RGB_FLOOR)
        self._wheel_hue = {}                            # start -> its last colour bright enough to trust
        self._pattern_at, self._pattern_dark = self.WHEEL_PATTERNS["plain"], 0.0    # last sent; dark until
        self._wheel_at, self._wheel_dark = {}, {}       # wheel swivel -> slot last sent; dark until
        self._whip_t0 = None
        self._over, self._over_until = {}, 0.0      # see override_heads
        self._head_cut = set()      # heads whose beam is cut to black (see BEAM_CUT)
        self._serial = None
        self._wire_free = 0.0       # monotonic time the last serial frame is off the wire
        self.buf = bytearray(512)
        self._out = [0.0] * 512     # eased output, see smooth_s
        ease = {s - 1 + off - 1 for s in range(self.start, 513, self.spacing)
                for off in self.rgb if 1 <= off <= self.footprint and s - 1 + off - 1 < 512}
        # a head's colour eases like a par's; its position is already glided by the engine
        in_head = {s - 1 + k for s in self.head_starts for k in range(self.head_fp(s))}
        ease -= in_head
        ease |= {s - 1 + int(off) - 1 for s in self.rgb_head_starts for off in h["rgbw"]}
        if self.amki_start:         # the AMKI's LEDs ease like a par; its lasers/UV/motor don't
            am = set(range(self.amki_start - 1, self.amki_start - 1 + self.AMKI_FOOTPRINT))
            ease -= am
            ease |= {self.amki_start - 1 + off - 1 for off in self.AMKI_CH["rgb"]}
        for s in self.hex_starts:   # a Hex Par's five colours ease; UV, dimmer, shutter don't
            ease -= set(range(s - 1, s - 1 + self.HEX_FOOTPRINT))
            ease |= {s - 1 + off - 1 for off in (1, 2, 3, 4, 5)}
        # A Scorpion has no LEDs: ch3 is a colour CODE (cyan 118 -> blue 70). Easing it swept the
        # codes between (102 magenta, 86 yellow) = a flash of the wrong colour on every change
        # ("light blue to dark blue, I saw orange", 2026-11-15). Its channels snap.
        for s in self.scorp_starts:
            ease -= set(range(s - 1, s - 1 + self.SCORP_FOOTPRINT))
        if self.fog_start:
            ease -= set(range(self.fog_start - 1, self.fog_start - 1 + self.FOG_FOOTPRINT))
        self._ease =sorted(i for i in ease if 0 <= i < 512)
        self._lock = threading.Lock()
        self._swap = threading.RLock()      # held while a frame is built, and by reconfigure()
        self._dirty = False
        self._sent_t = 0.0
        self._client = None
        self._warned = False
        self.sent = 0               # frames pushed (null backend: frames "sent")
        self.rate = 0.0             # frames/s that actually went out, over the last ~1s
        self._rate_mark = (time.monotonic(), 0)
        self._err = None            # why the last send failed; None once one goes through
        self._down_since = None     # monotonic time sends started failing
        self._ok_t = 0.0            # monotonic time of the last good send
        self._usb_reset_t = None    # monotonic time of the last USB controller reset (_usb_heal)
        self.last_frame = bytes(512)
        self._stop = threading.Event()
        self._thread = None
        # What goes out while every wired light is switched off in Devices. All zeros for a par
        # is dark, but a head at pan 0 / tilt 0 swings to the end of its travel -- so a head
        # stays parked straight up instead, with its dimmer at 0.
        self._off = bytearray(512)
        for s in self.head_starts:
            hp = self.profile(s)
            for key in ("pan", "tilt"):
                self._write_pos(self._off, s, hp, key, self._head_home_pan(hp) if key == "pan" else hp["home_tilt"])
        self._off = bytes(self._off)
        self.prime_heads()
        for st in self.scorp_starts:    # dark (colour 0), DMX mode, aimed at home
            self.buf[st - 1 + self.SCORP_CH["tilt"] - 1] = self.SCORP_AIM_MID
            self.buf[st - 1 + self.SCORP_CH["pan"] - 1] = 64

    def addresses(self):
        """The light_map addresses of the configured fixtures, in Map order: the Fixed pars
        (dmx:10, 20, ...), the swivels (dmx:260, 280, ...), the Color-Wheel swivels (dmx:340, ...), the
        Background (dmx:420) when it's on, the 6-Color pars (dmx:200, ...), then the Scorpions
        (dmx:380, ...), then the fog machine's lights (dmx:440). Layout 4, 2026-11-28."""
        if not self.enabled:
            return []
        return (["dmx:%d" % self.par_start(k) for k in range(self.live_pars())]
                + (["dmx:%d" % s for s in self.rgb_head_starts] if self.heads_on else [])
                + (["dmx:%d" % s for s in self.wheel_starts] if self.wheel_on else [])
                + (["dmx:%d" % self.amki_start] if self.amki_start else [])
                + ["dmx:%d" % s for s in self.hex_starts]
                + ["dmx:%d" % s for s in self.scorp_starts]
                + (["dmx:%d" % self.fog_start] if self.fog_start else []))

    def extras_owned(self):
        """0-based universe slots the AMKI and the Hex Pars own (empty when they're off)."""
        out = {s - 1 + j for s in self.hex_starts for j in range(self.HEX_FOOTPRINT)}
        out |= {s - 1 + j for s in self.scorp_starts for j in range(self.SCORP_FOOTPRINT)}
        if self.amki_start:
            out |= set(range(self.amki_start - 1, self.amki_start - 1 + self.AMKI_FOOTPRINT))
        if self.fog_start:
            out |= set(range(self.fog_start - 1, self.fog_start - 1 + self.FOG_FOOTPRINT))
        return out

    def fog(self, level, secs):
        """Fog at `level` for the next `secs`, then off by itself. Calling again renews it."""
        if self.fog_start is None or not self.enabled:
            return False
        now = time.monotonic()
        with self._lock:
            if now >= self._fog_until:
                self._fog_from = now
            self._fog_level = max(self.FOG_MIN, min(255, int(level)))
            self._fog_until = min(now + max(0.0, min(self.FOG_ASK_MAX_S, float(secs))),
                                  self._fog_from + self.FOG_RUN_MAX_S)
            self._fog_kick_from = self._fog_until
        self._ensure_thread()
        return True

    def fog_stop(self):
        """Fog off now. True when it was on, or its last frame may still say so."""
        with self._lock:
            now = time.monotonic()
            was = now < self._fog_until or self._fog_sent > 0
            self._fog_until = 0.0
            self._fog_kick_from = min(self._fog_kick_from, now)
        return was

    def fog_now(self, now):
        """The fog level that belongs on the wire at `now` (0 = off)."""
        with self._lock:
            return self._fog_level if self.fog_start and self.enabled and now < self._fog_until else 0

    def is_fog(self, start):
        return self.fog_start is not None and start == self.fog_start

    def set_fog_lights(self, cols):
        """The scene's colour for each half, [left, right]."""
        cols = [tuple(max(0, min(255, int(v))) for v in c) for c in cols][:len(self.FOG_RGB)]
        if cols != self._fog_rgb:
            self._fog_rgb = cols
            self._ensure_thread()

    def fog_kick(self, now):
        """How far the lights are thrown toward full at `now`, 0..1, after any fog. Always on (owner
        2026-12-27: no switch for it). Never in Off
        or Dim, which is also where Auto Dim goes."""
        t = now - self._fog_kick_from - self.FOG_KICK_HOLD_S
        if t >= self.FOG_KICK_FADE_S:
            return 0.0
        eng = _engine_ref[0]
        if eng is None or eng.current in ("off", "dim"):
            return 0.0
        return 1.0 if t <= 0 else 0.5 + 0.5 * math.cos(math.pi * t / self.FOG_KICK_FADE_S)

    def _fog_kicked(self, now):
        """The scene's colour on each half, with the kick: its own hue made full. A half the scene
        leaves dark (or nearly) takes the stage colour instead, eased so it doesn't jump."""
        k = self.fog_kick(now)
        if k <= 0.0:
            return self._fog_rgb
        def full(c):
            m = max(c)
            return [v * 255.0 / m for v in c] if m > 0 else [255.0] * 3
        stage, out = full(_engine_ref[0].live_color), []
        for c in self._fog_rgb:
            if max(c) == 0 and _engine_ref[0].current == "strobe":
                out.append(c)               # Strobe's dark beat stays dark
                continue
            own, w = full(c), min(1.0, max(c) / 40.0)
            tgt = full([s + (o - s) * w for s, o in zip(stage, own)])
            out.append(tuple(int(v + (t - v) * k) for v, t in zip(c, tgt)))
        return out

    def _fog_lights(self, now):
        """{0-based channel: value} for the machine's LEDs at `now`."""
        ident, until = self._fog_ident
        if now < until:
            cols = [ident] * len(self.FOG_RGB)
        else:
            cols = [(0, 0, 0)] * len(self.FOG_RGB) if self.strobe_dark or not self.fog_leds_on else self._fog_kicked(now)
            cols = [tuple(v * self.fog_lit for v in c) for c in cols]
        return {self.fog_start - 1 + off - 1: self._gamma_lut[int(v)]
                for offs, col in zip(self.FOG_RGB, cols) for off, v in zip(offs, col)}

    def _unplaced_starts(self):
        """Start channels of the configured lights that are not on the Map: they stay dark and still
        ("every DMX light needs to be placed before it can be used", 2026-12-26). Empty while Map is
        identifying lights, and when there is no engine to ask."""
        eng = _engine_ref[0]
        if eng is None or getattr(eng, "_mapping_active", False):
            return ()
        placed = set(eng.light_map)
        return [dmx_start(a) for a in self.addresses() if a not in placed]

    def _unplaced_masked(self, frame, starts):
        """`frame` with each light in `starts` dark, and parked if it moves. Fog itself is not a light:
        it works without a place on the Map."""
        f = bytearray(frame)
        for st in starts:
            if st in self._head_set:
                h = self.profile(st)
                for off in range(self.head_fp(st)):
                    f[st - 1 + off] = 0
                self._write_pos(f, st, h, "pan", self._head_home_pan(h))
                self._write_pos(f, st, h, "tilt", h["home_tilt"])
                if int(h.get("speed", 0) or 0):
                    f[st - 1 + int(h["speed"]) - 1] = max(0, min(255, int(h["motor_speed"])))
            else:
                n = (self.AMKI_FOOTPRINT if st == self.amki_start else self.HEX_FOOTPRINT if self.is_hex(st)
                     else self.SCORP_FOOTPRINT if self.is_scorp(st)
                     else self.FOG_FOOTPRINT if self.is_fog(st) else self.footprint)
                for off in range(min(n, 513 - st)):
                    f[st - 1 + off] = 0
                if self.is_scorp(st):
                    f[st - 1 + self.SCORP_CH["tilt"] - 1] = self.SCORP_AIM_MID
        return bytes(f)

    @staticmethod
    def _write_pos(buf, start, h, key, val):
        """A pan or tilt (0..255, any fraction) into `buf`: rounded to a step, or with the rest of it on the
        light's fine channel when it has one."""
        val = max(0.0, min(255.0, float(val)))
        fine = int(h.get(key + "_fine", 0) or 0)
        coarse = int(val) if fine else int(round(val))
        buf[start - 1 + int(h[key]) - 1] = coarse
        if fine:
            buf[start - 1 + fine - 1] = int((val - coarse) * 256.0)

    @staticmethod
    def _head_home_pan(h):
        return h["home_pan"] + h["pan_sign"] * float(h.get("aim_offset_deg", 0.0) or 0.0) / h["pan_deg"] * 255

    def is_hex(self, start):
        return start in self._hex_set

    def is_scorp(self, start):
        return start in self.scorp_starts

    def set_scorp(self, start, free_tilt=False, **vals):
        """Raw 0..255 values on one Scorpion's named channels (SCORP_CH). Mode is held at DMX
        manual; the colour (= the laser itself) is held 0 while its Devices Lasers box is off.
        free_tilt: the scorp_try audition only, where the aim is being found by eye -- tilt is
        sent as asked instead of kept inside the clean 32..96 stretch."""
        if start not in self.scorp_starts:
            return
        base = start - 1
        with self._lock:
            self.buf[base + self.SCORP_CH["mode"] - 1] = 0
            for key, val in vals.items():
                if key == "colour" and not self.scorp_lasers_on:
                    val = 0
                if key == "tilt" and not free_tilt:     # never outside the aim window
                    val = max(self.SCORP_AIM_MID - self.SCORP_AIM_REACH,
                              min(self.SCORP_AIM_MID + self.SCORP_AIM_REACH, int(val)))
                i = base + self.SCORP_CH[key] - 1
                v = max(0, min(255, int(val)))
                if self.buf[i] != v:
                    self.buf[i] = v
                    self._dirty = True
        self._ensure_thread()

    def set_hex_uv(self, level):
        """Every Hex Par's UV, 0..255 (held 0 while its Blacklight box is off)."""
        v = max(0, min(255, int(level))) if self.hex_uv_on else 0
        self.hex_uv = v
        with self._lock:
            for s in self.hex_starts:
                i = s - 1 + self.HEX_CH["uv"] - 1
                if self.buf[i] != v:
                    self.buf[i] = v
                    self._dirty = True
        if self.hex_starts:
            self._ensure_thread()

    def live_pars(self):
        """How many pars are actually driven (0 while the Pars row is switched off)."""
        return min(self.count, self.max_count()) if self.pars_on else 0

    def is_par(self, start):
        """True when `start` is one of the live Fixed pars' own addresses."""
        k, rem = divmod(start - self.start, self.spacing)
        return rem == 0 and 0 <= k < self.live_pars()

    def is_head(self, start):
        return start in self._head_set

    def is_wheel(self, start):
        return start in self._wheel_set

    def profile(self, start):
        """The channel table of the head at `start`: the RGB+Laser swivels' or the Color-Wheel's."""
        return self.wheel if start in self._wheel_set else self.head

    def head_fp(self, start):
        """How many channels the head at `start` owns."""
        return int(self.profile(start)["footprint"])

    @property
    def any_heads_on(self):
        """True while any kind of swivel is switched on (the RGB+Laser row or the Color-Wheel row)."""
        return bool(self.heads_on or (self.wheel_on and self.wheel_starts))

    def head_is_on(self, start):
        return self.wheel_on if start in self._wheel_set else self.heads_on

    # What the settings decide about the LIGHTS: reconfigure() takes these over and leaves everything else
    # (the picture, what each swivel was showing, the wheels' places) alone. WIRE_ATTRS decide where frames
    # go: those need a new sender. hil/test_dmx_devices_ticks.py fails if a setting is in neither list.
    FIXTURE_ATTRS = (
        "count", "footprint", "spacing", "start", "rgb", "fixed", "smooth_s", "gamma", "_gamma_lut", "delay_s",
        "enabled", "pars_on", "head", "heads_on", "lasers_on", "head_footprint", "head_spacing", "head_starts",
        "rgb_head_starts", "wheel_on", "wheel_count", "wheel_fine", "wheel", "wheel_starts", "_wheel_set", "_head_set",
        "head_fixed", "amki_count", "amki_start", "amki_lasers_on", "amki_leds_on", "amki_uv_on", "hex_on",
        "hex_count", "hex_starts", "_hex_set", "hex_uv_on", "scorp_on", "scorp_count", "scorp_starts",
        "scorp_lasers_on", "scorp_glide_on", "scorp_linear_on", "fog_start", "fog_leds_on", "_ease",
        "_off")
    WIRE_ATTRS = ("_backend_cfg", "multi", "port", "plugs", "broadcast", "artnet_universe", "plug_port",
                  "plug_baud", "plug_usb_id", "plug_name", "plug_poll_s", "plug_lost_s", "plug_poll_to",
                  "universe", "gap_s", "break_mode")

    def same_wire(self, other):
        return all(getattr(self, k) == getattr(other, k) for k in self.WIRE_ATTRS)

    def reconfigure(self, new):
        """Take over `new`'s lights while running. It used to be a new sender for every tick in Devices: the
        cable was closed in the middle of a frame and reopened, and what each swivel was showing was
        forgotten, so the Color-Wheel swivels flashed white (2026-12-27). Now lights whose settings did
        not change see no difference on the wire."""
        self.fog_stop()                 # any DMX change ends fog
        with self._swap:
            heads, head_set, prof = self.head_starts, self._head_set, {s: self.profile(s) for s in self.head_starts}
            on = {s for s in heads if self.head_is_on(s)}
            eased = self._ease
            self.__dict__.update({k: new.__dict__[k] for k in self.FIXTURE_ATTRS})
            for i in set(self._ease) - set(eased):      # starts easing from what is on the wire now
                self._out[i] = float(self.last_frame[i])
            self.settle(heads, head_set, prof.get, on)
        self._ensure_thread()

    def settle(self, was_starts, was_set, was_profile, was_on=None):
        """After a settings change: blank what no light owns any more, park the swivels that are new or were
        just switched off (`was_on`: those lit before; None = not known, park every one that is off)."""
        # A fixture that was just taken out of the count would otherwise hold its last colour
        # forever (nothing writes to it any more): blank every channel no fixture owns now. A
        # removed head keeps its position, so it doesn't swing to pan 0 / tilt 0 as it goes dark.
        owned = {self.par_start(k) - 1 + j
                 for k in range(self.live_pars()) for j in range(self.footprint)}
        owned |= {s - 1 + j for s in self.head_starts for j in range(self.head_fp(s))}
        owned |= self.extras_owned()
        for s in was_starts:
            if s not in self._head_set:
                h = was_profile(s)
                owned |= {s - 1 + int(h[k]) - 1 for k in ("pan", "tilt", "pan_fine", "tilt_fine") if h.get(k)}
        with self._lock:
            for i in range(512):
                if i not in owned:
                    self.buf[i] = 0
            self._dirty = True
        # a head that was just added starts at home, not 0,0
        # (so does one whose channels moved, the 11-channel box: what is in the buffer is laid out for the old
        # mode, and the light before it may have left a pan value on what is now a RESET)
        self.prime_heads(only=[s for s in self.head_starts if s not in was_set
                               or was_profile(s).get("footprint") != self.profile(s).get("footprint")])
        off = [s for s in self.head_starts if not self.head_is_on(s) and (was_on is None or s in was_on)]
        if off:                         # switched off: home, beam dark
            self.prime_heads(only=off)
            with self._lock:
                for s in off:
                    if s not in self._wheel_set:
                        for ch in self.head["rgbw"]:
                            self.buf[s - 1 + int(ch) - 1] = 0
        with self._lock:                # lasers switched off: out at once, not on the next tick
            if not self.lasers_on:
                for s in self.rgb_head_starts:
                    self.buf[s - 1 + int(self.head["laser"]) - 1] = 0
            if self.amki_start:
                chans = (("red_l", "red_r", "green", "blue") if not self.amki_lasers_on else ()) \
                    + (("uv",) if not self.amki_uv_on else ())
                for ch in [self.AMKI_CH[k] for k in chans] + list(self.AMKI_CH["rgb"] if not self.amki_leds_on else ()):
                    self.buf[self.amki_start - 1 + ch - 1] = 0
            if not self.scorp_lasers_on:
                for st in self.scorp_starts:
                    self.buf[st - 1 + self.SCORP_CH["colour"] - 1] = 0

    def prime_heads(self, only=None):
        """Write every head's constant channels and park it at home (straight up), so a head
        that no scene has painted yet still sits still, dark, and pointing up. `only`: just
        these starts (a reconfigure must not yank the heads already dancing back home)."""
        with self._lock:
            for s in (self.head_starts if only is None else only):
                h = self.profile(s)
                fp = self.head_fp(s)
                wheel = s in self._wheel_set
                base = s - 1
                self._head_dim.pop(s, None)
                self._head_lvl.pop(s, None)
                self._head_cut.discard(s)
                fixed = h["fixed"] if wheel else self.head_fixed
                for off, val in fixed.items():
                    off = int(off)
                    if 1 <= off <= fp:
                        self.buf[base + off - 1] = max(0, min(255, int(val)))
                # a Color-Wheel's dimmer IS its brightness: dark until a scene lights it. The
                # RGB heads' dimmer is held full (their colour carries the level).
                for key, val in (("dimmer", 0 if wheel else 255), ("speed", h["motor_speed"]),
                                 ("colour", self.wheel_colour_dmx(255, 255, 255)),
                                 ("ring", 0), ("laser", 0)):
                    off = int(h.get(key, 0))
                    if 1 <= off <= fp and not (key == "colour" and not wheel):
                        self.buf[base + off - 1] = max(0, min(255, int(val)))
                self._write_pos(self.buf, s, h, "pan", self._head_home_pan(h))
                self._write_pos(self.buf, s, h, "tilt", h["home_tilt"])
            self._dirty = True

    # A faint beam looks worse than none (user, 2026-10-14: "when the moving heads go to low
    # light, its better to just turn completely off"): once dimmer x colour level falls under
    # the first figure the dimmer goes to 0, and it comes back above the second, so a level
    # resting on the line can't flicker.
    BEAM_CUT = (0.15, 0.20)
    # The pars' lowest lit level on the wire (see set_rgb). A GUESS that 3 of 255 shows as a
    # faint glow on these pars; raise it if they still read as off.
    PAR_DMX_MIN = 3

    @classmethod
    def wheel_colour_dmx(cls, r, g, b, now=None):
        """ch3 for a Color-Wheel swivel showing (r, g, b): the slot in WHEEL_SLOTS nearest in hue, so
        a dim red is still red; pale colours are white. `now` = the slot it is on, kept unless
        another is clearly nearer. Never the 140-255 auto-change range, which no slot may use."""
        def hue_sat(c):
            h, s, _ = colorsys.rgb_to_hsv(*(max(0, x) / 255.0 for x in c))
            return h * 360.0, s
        hue, sat = hue_sat((r, g, b))
        pale = sat < cls.WHEEL_WHITE_SAT

        def off(sl):
            h, s = hue_sat(sl[1])
            if (s < cls.WHEEL_WHITE_SAT) != pale:
                return 1000.0
            return 0.0 if pale else abs((h - hue + 180.0) % 360.0 - 180.0) - (
                cls.WHEEL_STICK_DEG if sl[0] == now else 0.0)
        return max(0, min(139, int(min(cls.WHEEL_SLOTS, key=off)[0])))

    WHEEL_SPLIT_NEAR = 30 / 360.0   # a half this much further round than the nearest one still suits a colour

    @classmethod
    def wheel_split_for(cls, r, g, b, order=()):
        """The WHEEL_SPLITS value for a stage colour: the first in `order` (a scene's favourites, see
        HeadMotion.SPLIT_SCENES) with a half close to it. White has no hue: any pair suits it."""
        h, s, _ = colorsys.rgb_to_hsv(*(max(0, x) / 255.0 for x in (r, g, b)))
        d = {v: 0.0 if s < cls.WHEEL_WHITE_SAT else
             min(abs((colorsys.rgb_to_hsv(*(x / 255.0 for x in c))[0] - h + 0.5) % 1.0 - 0.5) for c in halves)
             for v, *halves in cls.WHEEL_SPLITS}
        near = min(d.values()) + cls.WHEEL_SPLIT_NEAR
        return next(v for v in list(order) + sorted(d, key=d.get) if d.get(v, 1.0) <= near)

    def _wheel_masked(self, frame, now):
        """`frame` with each Color-Wheel swivel dark while its wheel turns to a new slot; or, during
        the whip, with every wheel sent from end to end and lit. The scene's pattern goes in here too,
        and a new one is also turned to in the dark (a GUESS that its wheel is no slower than the other)."""
        pat = self.WHEEL_PATTERNS[self.wheel_pattern]
        if pat != self._pattern_at:
            a, per = self.WHEEL_TURN_S
            self._pattern_dark = max(self._pattern_dark, now + a + per * abs(pat - self._pattern_at) / 8.0)
            self._pattern_at = pat
        out = bytearray(frame)
        for st in self.wheel_starts:
            out[st - 1 + int(self.wheel["pattern"]) - 1] = pat
        frame, out = bytes(out), None
        if not self.wheel_whip:
            self._whip_t0 = None
        else:
            if self._whip_t0 is None:
                self._whip_t0 = now
            far = int((now - self._whip_t0) / self.WHEEL_WHIP_S) % 2 == 0
            slot = self.WHEEL_SLOTS[-1 if far else 0][0]
            out = bytearray(frame)
            for st in self.wheel_starts:
                out[st - 1 + int(self.wheel["colour"]) - 1] = self._wheel_at[st] = slot
            self._wheel_dark.clear()
            return bytes(out)
        for st in self.wheel_starts:
            c = st - 1 + int(self.wheel["colour"]) - 1
            slot, lit_at = frame[c], self._wheel_dark.get(st)
            was = self._wheel_at.get(st, slot)
            if slot != was and lit_at is not None and now < lit_at + self.WHEEL_HOLD_S \
                    and frame[st - 1 + int(self.wheel["dimmer"]) - 1]:
                out = out or bytearray(frame)
                out[c] = slot = was         # still turning, or only just lit: finish this one first
            self._wheel_at[st] = slot
            if slot != was:
                a, per = self.WHEEL_TURN_S
                self._wheel_dark[st] = max(self._wheel_dark.get(st, 0.0), now + a + per * abs(slot - was) / 10.0)
            if now < max(self._wheel_dark.get(st, 0.0), self._pattern_dark):
                out = out or bytearray(frame)
                out[st - 1 + int(self.wheel["dimmer"]) - 1] = 0
            elif now >= self._wheel_dark.get(st, 0.0) + self.WHEEL_HOLD_S:
                self._wheel_dark.pop(st, None)
        return bytes(out) if out else frame

    def _write_head_dimmer(self, start):
        """Under self._lock: the dimmer channel from the asked-for dimmer, cut near black."""
        dim = self._head_dim.get(start, 1.0)
        lvl = dim * self._head_lvl.get(start, 1.0)
        wheel = start in self._wheel_set
        if not self.beam_cut:
            self._head_cut.discard(start)
        elif lvl < self.BEAM_CUT[0]:
            self._head_cut.add(start)
        elif lvl > self.BEAM_CUT[1]:
            self._head_cut.discard(start)
        if start in self._head_cut:
            out = 0.0
        elif wheel:
            out = lvl           # no RGB: the dimmer carries the whole brightness (and its curve)
        else:
            out = dim
        v = max(0, min(255, int(round(out * 255))))
        if wheel:
            v = self._gamma_lut[v]
        self.buf[start - 1 + int(self.profile(start)["dimmer"]) - 1] = v

    # A laser level 0..1 on the wire: off below LASER_OFF_LV, else from LASER_DMX_LO (the
    # faintest step that shows: 40 by eye on the AMKI, 20 is off; GUESSED the same for the
    # swivels) up a "fat" curve, 1-(1-v)^2, that climbs fast and lingers near full, so a swell
    # is seen for its whole length ("Lasers need a fatty curve and long on off swell for us to
    # see it better", 2026-10-17). A straight 0..255 spent its bottom sixth invisible.
    LASER_DMX_LO = 40
    LASER_OFF_LV = 0.02

    @classmethod
    def laser_dmx(cls, v, hi=255):
        if v < cls.LASER_OFF_LV:
            return 0
        v = min(1.0, v)
        return int(round(cls.LASER_DMX_LO + (hi - cls.LASER_DMX_LO) * (1.0 - (1.0 - v) ** 2)))

    def set_head(self, start, pan=None, tilt=None, ring=None, laser=None, dimmer=None):
        """Position (0-255 each), the ring/laser effects (bool) and the beam's dimmer (0..1) of
        one head; None = leave."""
        if start not in self._head_set or not self.head_is_on(start):
            return              # (a swivel row switched off stays parked, dark and quiet)
        h = self.profile(start)
        base = start - 1
        with self._lock:
            for key, val in (("pan", pan), ("tilt", tilt)):
                if val is not None:
                    self._write_pos(self.buf, start, h, key, val)
            # ring: True/False or a raw pattern value; laser: True/False or a 0..1 level
            for key, val in (("ring", ring), ("laser", laser)):
                if val is None or not int(h.get(key, 0)):
                    continue            # (a Color-Wheel swivel has neither)
                if val is True or val is False:
                    val = int(h[key + "_on"]) if val else 0
                elif key == "laser":
                    val = self.laser_dmx(float(val), int(h["laser_on"]))
                if key == "laser" and not self.lasers_on:
                    val = 0
                self.buf[base + int(h[key]) - 1] = max(0, min(255, int(val)))
            if dimmer is not None:
                self._head_dim[start] = float(dimmer)
                self._write_head_dimmer(start)
            self._dirty = True
        self._ensure_thread()

    def set_amki(self, **vals):
        """Raw 0..255 values on the AMKI's named channels (AMKI_CH: red_l, red_r, green, blue,
        motor, uv); mode is held at DMX. Lasers are held 0 while its Devices Lasers box is off,
        the UV while its Blacklight box is off."""
        if not self.amki_start:
            return
        base = self.amki_start - 1
        with self._lock:
            self.buf[base + self.AMKI_CH["mode"] - 1] = 0
            for key, val in vals.items():
                if key in ("red_l", "red_r", "green", "blue") and not self.amki_lasers_on:
                    val = 0
                if key == "uv" and not self.amki_uv_on:
                    val = 0
                i = base + self.AMKI_CH[key] - 1
                v = max(0, min(255, int(val)))
                if self.buf[i] != v:
                    self.buf[i] = v
                    self._dirty = True
        self._ensure_thread()

    def set_ring_speed(self, start, val):
        """The ring's spin speed (ch12, 0..255) on one head; normally held 0 as a fixed channel."""
        if start not in self._head_set or start in self._wheel_set or not self.heads_on \
                or "12" not in {str(k) for k in self.head["fixed"]}:
            return
        with self._lock:
            i = start - 1 + 12 - 1
            v = max(0, min(255, int(val)))
            if self.buf[i] != v:
                self.buf[i] = v
                self._dirty = True

    def head_look(self, start):
        """What head `start` shows right now, read back off the wire buffer: ("#rrggbb", ring on).
        The colour is the beam as the eye sees it: RGB plus the white LED, times the dimmer, so
        a beam Chase/Sparkle switched off reads black."""
        if start not in self._head_set:
            return "#000000", False
        h, base = self.profile(start), start - 1
        if start in self._wheel_set:            # no RGB: the slot's colour at the dimmer's level
            with self._lock:
                v = self._gamma_lut.index(self.buf[base + int(h["dimmer"]) - 1]) \
                    if self.buf[base + int(h["dimmer"]) - 1] in self._gamma_lut else 0
                slot = self.buf[base + int(h["colour"]) - 1]
            c = next((rgb for n, rgb in self.WHEEL_SLOTS if n == slot), (255, 255, 255))
            return "#%02x%02x%02x" % tuple(x * v // 255 for x in c), False
        with self._lock:
            r, g, b, w = (self.buf[base + int(c) - 1] for c in h["rgbw"])
            dim = self.buf[base + int(h["dimmer"]) - 1] / 255.0
            ring = self.buf[base + int(h["ring"]) - 1] > 0
        # undo the brightness curve: the dot shows the colour the scene asked for
        r, g, b, w = (255 * (x / 255.0) ** (1.0 / self.gamma) for x in (r, g, b, w))
        r, g, b = (min(255, int(round((x + w) * dim))) for x in (r, g, b))
        return "#%02x%02x%02x" % (r, g, b), ring

    def status(self):
        """The Health panel's DMX tile (see health_summary). None when no fixtures are set up.

        Starts the sender if nothing has yet: with no par on the map nobody calls set_rgb, and a
        tile can't say "cable unplugged" about a cable nobody has tried to open."""
        if not self.count and not self.head_starts and not self.hex_starts and not self.scorp_starts \
                and not self.fog_start:
            return None
        if self.enabled:
            self._ensure_thread()
        now = time.monotonic()
        if not self.enabled:
            state = "off"
        elif self.backend not in ("ola", "serial", "artnet", "plug"):
            state = "sim"
        elif self.multi:
            # "ok" while any output works; "down" only when none does (after the start-up grace, see _send_multi)
            state = ("ok" if any(o["ok"] for o in self.outputs()) else
                     "down" if self._down_since is not None else "starting")
        elif self._down_since is not None:
            state = "down"
        elif self._ok_t and now - self._ok_t < 3.0:
            state = "ok"
        else:
            state = "starting"
        outs = self.outputs() if state != "sim" else []
        working = [o for o in outs if o["ok"]]
        return {"state": state, "backend": "all" if self.multi else self.backend,
                "plugs": ([p["ip"] for p in self.plugs_found()]
                          if (self.backend == "artnet" or self.multi) and not self.plugs else list(self.plugs)),
                "outputs": outs,
                # what each wireless plug says about its own reception (no addresses: this is on /health)
                "links": ([{k: p[k] for k in ("name", "rssi", "who", "loss")} for p in self.plugs_found()]
                          if state != "sim" and (self.backend == "artnet" or self.multi) else []),
                "wired": sum(1 for o in working if o["kind"] in ("wired", "plug-usb")),
                "wireless": sum(1 for o in working if o["kind"] == "wireless"),
                "count": (self.count + len(self.head_starts) + (1 if self.amki_start else 0)
                          + len(self.hex_starts) + len(self.scorp_starts)
                          + (1 if self.fog_start else 0)),
                "hz": round(self.rate, 1), "err": self._err,
                "down_s": round(now - self._down_since, 1) if self._down_since else 0.0}

    def par_start(self, k):
        """Start address of the k-th par (0-based)."""
        return self.start + k * self.spacing

    def max_count(self):
        """How many pars fit from `start` to the end of the universe (or to a head, or the Hex
        Pars' first address, above them -- counted even while the Hex Pars are off, so turning
        them on can never land on a par)."""
        hx = dict(self.HEX_DEFAULTS)
        above = [h for h in self.head_starts if h >= self.start]
        above += [a for a in (self.hex_starts[:1] or [int(hx["start"])]) if a >= self.start]
        end = min(above) if above else 513
        room = end - self.start - self.footprint
        return max(0, room // self.spacing + 1) if room >= 0 else 0

    def set_rgb(self, start, r, g, b):
        base = start - 1
        if self.amki_start and start == self.amki_start:
            # The AMKI's LEDs, painted like a par (user, 2026-10-17: "Keep the LED for this guy
            # following like its a par"). Mode held at DMX and the flash channel at steady: at
            # 0 the LEDs show nothing whatever the colour. Lasers/UV/motor are HeadMotion's.
            ch = self.AMKI_CH
            self._amki_rgb = (r, g, b)
            if not (self.amki_led_on and self.amki_leds_on):
                r = g = b = 0
            with self._lock:
                self.buf[base + ch["mode"] - 1] = 0
                self.buf[base + ch["flash"] - 1] = self.AMKI_STEADY
                for off, val in zip(ch["rgb"], (r, g, b)):
                    self.buf[base + off - 1] = self._gamma_lut[max(0, min(255, int(val)))]
                self._dirty = True
            self._ensure_thread()
            return
        if start in self._hex_set:
            self._set_hex(start, r, g, b)
            return
        if self.is_fog(start):          # only Map's identify comes this way; scenes: set_fog_lights
            self._fog_ident = ((r, g, b), time.monotonic() + 1.5)
            self._ensure_thread()
            return
        if start in self.scorp_starts:
            # A Scorpion has no LEDs to paint: its laser is HeadMotion's (_tick_scorp). Its Map
            # spot only places it (and takes a finger), so the pixel stops here -- the par
            # path below would write a par's channels over its pattern/colour/strobe.
            return
        if (not self.head_is_on(start)) if start in self._head_set else (not self.pars_on):
            return                      # that type is switched off in Devices: stay dark
        if start in self._wheel_set:
            self._set_wheel(start, r, g, b)
            return
        if start in self._head_set:
            # A spin scene lights the head by its own turn (HeadMotion): hold the last lit
            # colour through the scene's dark moments, and a tint (Siren) replaces the colour
            # at the scene's brightness.
            if max(r, g, b) > 0:
                self._head_last[start] = (r, g, b)
            elif self.head_hold:
                r, g, b = self._head_last.get(start, (0, 0, 0))
            tint = self.head_tint.get(start)
            if tint:
                lvl = max(r, g, b) / 255.0
                r, g, b = (int(round(c * lvl)) for c in tint)
            # RGBW: the white LED takes the part all three share and red/green/blue keep only
            # what's left, so asked-for white is the white LED alone and a pastel is white plus
            # one tint (user, 2026-10-13: "if a user requests white, it will just go white
            # without the 3 colors"). white_only (Hollywood, Stars): the white LED alone at the
            # scene's brightness, whatever the colour.
            # head_full (location scenes): full brightness whatever the scene's level -- the
            # white LED alone, or the scene's own colour scaled up to full.
            ov = self.head_override.get(start)
            blank = ov is None and start in self.head_blank
            if ov is not None:          # all four LEDs (user, 2026-10-14: "all on (rgb and white)")
                r = g = b = w = int(ov[0])
                if ov[1]:               # ...or a mic's: the white LED alone
                    r = g = b = 0
                elif len(ov) > 2 and ov[2]:
                    # the Disco Ball scene's cycling colour (2026-12-05): its RGB at the level, the
                    # white LED kept on (2026-12-08), the same colour the Disco Ball lights show
                    k = int(ov[0]) / 255.0
                    r, g, b = (int(round(c * k)) for c in ov[2])
                    w = int(ov[0])      # ...with the white LED kept on, so the head stays lit (2026-12-08)
            elif blank:
                r = g = b = w = 0
            elif self.head_full == "white":
                r, g, b, w = 0, 0, 0, 255
            elif self.head_full == "full":
                r, g, b, w = 255, 255, 255, 255
            elif self.head_full == "colour":
                r, g, b = (tint or self._head_last.get(start, self.head_fallback)) if max(r, g, b) == 0 \
                    else (r, g, b)
                k = 255.0 / max(1, r, g, b)
                r, g, b = (int(round(c * k)) for c in (r, g, b))
                w = min(r, g, b)
                r, g, b = r - w, g - w, b - w
            elif self.white_only:
                r, g, b, w = 0, 0, 0, max(r, g, b)
            else:
                if self.rgb_floor:
                    # A scene that fades its lights right out: head_hold kept the LAST colour, which is always the
                    # nearly black end of the fade, so these sat dark while they turned (Jellyfish, 2026-12-28).
                    lvl = max(max(r, g, b) / 255.0, self.rgb_floor)
                    if max(r, g, b) >= 24:
                        self._wheel_hue[start] = (r, g, b)
                    else:                       # nearly black: its hue is noise, keep the last real one
                        r, g, b = tint or self._wheel_hue.get(start, self.head_fallback)
                    k = 255.0 * lvl / max(1, r, g, b)
                    r, g, b = (int(round(c * k)) for c in (r, g, b))
                w = min(r, g, b)
                r, g, b = r - w, g - w, b - w
            with self._lock:
                for off, val in zip(self.head["rgbw"], (r, g, b, w)):
                    off = int(off)
                    if 1 <= off <= self.head_footprint:
                        self.buf[base + off - 1] = self._gamma_lut[max(0, min(255, int(val)))]
                # blank: black on purpose, so the near-black cut must not take the dimmer
                self._head_lvl[start] = 1.0 if blank else max(r, g, b, w) / 255.0
                self._write_head_dimmer(start)
                self._dirty = True
            self._ensure_thread()
            return
        if not self.is_par(start):
            return                      # not a par's address (a switched-off laser, a type that
                                        # isn't here): painting it would drive its other channels
        if base < 0 or base + self.footprint > 512:
            return
        rgb = [max(0, min(255, int(v))) for v in (r, g, b)]
        lut = self._gamma_lut
        m = max(rgb)
        if 0 < m and lut[m] < self.PAR_DMX_MIN:
            # A dim par stays dimly lit instead of rounding to off: the curve sends everything
            # under about 7% to 0 (5% -> 0.35), so the dim floor every scene rests at went
            # black on the pars (user, 2026-10-17: the fixed ones "can simply go to lower
            # brightness"). The brightest channel is lifted to the floor, the rest in proportion.
            out = [int(round(self.PAR_DMX_MIN * v / m)) for v in rgb]
        else:
            out = [lut[v] for v in rgb]
        with self._lock:
            for off, val in self.fixed.items():
                if 1 <= off <= self.footprint:
                    self.buf[base + off - 1] = val
            for off, val in zip(self.rgb, out):
                if 1 <= off <= self.footprint:
                    self.buf[base + off - 1] = val
            self._dirty = True
        self._ensure_thread()

    def _set_wheel(self, start, r, g, b):
        """One Color-Wheel swivel's colour: no LEDs to mix, so brightness is the dimmer and the
        colour is the nearest wheel slot. The same overrides as the RGB swivels (a mic's spot, a
        location scene at full) set the level; hold-through-dark and tints work the same."""
        if max(r, g, b) > 0:
            self._head_last[start] = (r, g, b)
        elif self.head_hold:
            r, g, b = self._head_last.get(start, (0, 0, 0))
        tint = self.head_tint.get(start)
        if tint:
            lvl = max(r, g, b) / 255.0
            r, g, b = (int(round(c * lvl)) for c in tint)
        ov = self.head_override.get(start)
        if ov is not None:
            lvl, (r, g, b) = int(ov[0]) / 255.0, (ov[2] if len(ov) > 2 and ov[2] else (255, 255, 255))
        elif start in self.head_blank:
            lvl = 0.0                   # beam dark by design (it has no laser/ring to show)
        elif self.head_full in ("white", "full"):
            lvl, (r, g, b) = 1.0, (255, 255, 255)
        elif self.head_full == "colour":
            if max(r, g, b) == 0:
                r, g, b = tint or self._head_last.get(start, self.head_fallback)
            lvl = 1.0
        else:
            lvl = max(r, g, b) / 255.0
            if self.white_only and lvl:
                r = g = b = 255
            elif max(r, g, b) >= 24:
                self._wheel_hue[start] = (r, g, b)
            elif self.wheel_floor:          # nearly black: its hue is noise, keep the last real one
                r, g, b = self._wheel_hue.get(start, self.head_fallback)
            lvl = max(lvl, self.wheel_floor)
        with self._lock:
            off = int(self.wheel["colour"])
            slot = self.wheel_slots.get(start)
            if slot and ov is None and not self.white_only and self.head_full not in ("white", "full"):
                self.buf[start - 1 + off - 1] = slot
            elif max(r, g, b):              # (dark: keep the slot, no wheel swing)
                self.buf[start - 1 + off - 1] = self.wheel_colour_dmx(
                    r, g, b, self.buf[start - 1 + off - 1])
            self._head_lvl[start] = lvl
            self._write_head_dimmer(start)
            self._dirty = True
        self._ensure_thread()

    def _set_hex(self, start, r, g, b):
        """One Hex Par's colour: white takes the part all three share (like the swivels' RGBW),
        amber the orange that's left (red plus HEX_AMBER_G of it in green), R/G/B the rest.
        Dimmer at full and the shutter open: brightness rides on the colours like a par."""
        rgb = [max(0, min(255, int(v))) for v in (r, g, b)]
        w = min(rgb)
        r, g, b = (v - w for v in rgb)
        a = min(r, int(g / self.HEX_AMBER_G)) if r and g else 0
        r, g = r - a, max(0, int(round(g - a * self.HEX_AMBER_G)))
        lut = self._gamma_lut
        vals = [r, g, b, w, a]
        m = max(vals)
        if 0 < m and lut[m] < self.PAR_DMX_MIN:  # dim stays dimly lit, as on the Fixed pars
            out = [int(round(self.PAR_DMX_MIN * v / m)) for v in vals]
        else:
            out = [lut[v] for v in vals]
        ch = self.HEX_CH
        base = start - 1
        with self._lock:
            for off, val in zip(ch["rgb"] + (ch["white"], ch["amber"]), out):
                self.buf[base + off - 1] = val
            self.buf[base + ch["uv"] - 1] = self.hex_uv
            self.buf[base + ch["dimmer"] - 1] = 255
            self.buf[base + ch["shutter"] - 1] = self.HEX_SHUTTER_OPEN
            self._dirty = True
        self._ensure_thread()

    def _ensure_thread(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="dmx-out", daemon=True)
            self._thread.start()

    def _eased(self, target, elapsed):
        """One easing step of `_out` toward `target`; returns (frame, still_moving)."""
        a = 1.0 if self.smooth_s <= 0 else 1.0 - math.exp(-elapsed / self.smooth_s)
        prev, out = self._out, bytearray(target)
        moving = False
        for i in self._ease:
            v = prev[i] + (target[i] - prev[i]) * a
            if abs(target[i] - v) < 0.5:
                v = float(target[i])
            else:
                moving = True
            prev[i] = v
            out[i] = int(round(v))
        return bytes(out), moving

    def _loop(self):
        dt = 1.0 / self.SEND_HZ
        last = time.monotonic()
        moving = False
        hist = deque()              # (t, buf snapshot), oldest first
        delayed = played = bytes(512)
        try:
            self._loop_body(dt, last, moving, hist, delayed, played)
        finally:
            if self._serial is not None:      # stopped: let the cable go (stop() may have raced a reopen)
                try:
                    self._serial.close()
                except Exception:
                    pass
                self._serial = None
            self._close_plug()

    def _loop_body(self, dt, last, moving, hist, delayed, played):
        due_t = last
        while not self._stop.is_set():
            _loop_cpu("dmx")
            now = time.monotonic()
            with self._swap:                # a Devices change waits for the frame being built
                with self._lock:
                    snap = bytes(self.buf) if self.enabled else self._off
                    dirty, self._dirty = self._dirty, False
                if self.strobe_dark and self.enabled:
                    snap = self._strobe_masked(snap)
                # Delay line (see delay_s): the frame from delay_s ago, or what was already playing
                # until the line has caught up.
                hist.append((now, snap))
                while len(hist) > 1 and hist[1][0] <= now - self.delay_s:
                    hist.popleft()
                if hist[0][0] <= now - self.delay_s:
                    delayed = hist[0][1]
                due = (moving or delayed != played or now - self._sent_t >= self.KEEPALIVE_S
                       or self.multi or self.backend in ("serial", "artnet", "plug")
                       or (dirty and self.delay_s <= 0))
                fog = self.fog_now(now)
                leds = self._fog_lights(now) if self.fog_start else {}
                unplaced = self._unplaced_starts()
                due = due or fog != self._fog_sent or bool(self._wheel_dark) \
                    or leds != self._fog_leds or unplaced != self._unplaced \
                    or self.wheel_whip or self._whip_t0 is not None or bool(self._over) \
                    or now < self._pattern_dark + 0.1 \
                    or self._pattern_at != self.WHEEL_PATTERNS[self.wheel_pattern]
                played = delayed
                target = delayed if due else None
                frame = None
                if target is not None:
                    frame, moving = self._eased(target, min(0.2, now - last))
                last = now
                if frame is not None:
                    if self.wheel_starts:
                        frame = self._wheel_masked(frame, now)
                    if leds:
                        frame = bytearray(frame)
                        for i, v in leds.items():
                            frame[i] = v
                        frame = bytes(frame)
                    if unplaced:
                        frame = self._unplaced_masked(frame, unplaced)
                    self._fog_leds, self._unplaced = leds, unplaced
                    if self._over:
                        frame = self._overridden(frame, now)
                    if self.fog_start:          # the last word on fog, see FOG_DEFAULTS
                        frame = bytearray(frame)
                        frame[self.fog_start - 1] = fog
                        frame = bytes(frame)
                        self._fog_sent = fog
            if frame is not None:
                self._send(frame)
                self._sent_t = now
            t0, n0 = self._rate_mark
            if now - t0 >= 1.0:
                self.rate = (self.sent - n0) / (now - t0)
                self._rate_mark = (now, self.sent)
            # a full serial frame takes ~23ms to drain, so wait out only what's left of the tick
            # Sleep to a schedule, not for a full step: every wake-up is a little late (up to 7 ms on a Mac), and with
            # `dt - elapsed` that lateness added up to 31 frames a second instead of 40 (measured 2026-12-30). More than
            # a step behind = start afresh, never a burst to catch up.
            due_t = max(due_t + dt, now)
            self._stop.wait(max(0.002, due_t - time.monotonic()))

    def _strobe_masked(self, snap):
        """`snap` with every colour channel dark (see strobe_dark)."""
        f = bytearray(snap)
        for k in range(self.live_pars()):
            base = self.par_start(k) - 1
            for off in self.rgb:
                if 1 <= off <= self.footprint and base + off - 1 < 512:
                    f[base + off - 1] = 0
        for st in self.rgb_head_starts:
            f[st - 1 + int(self.head["dimmer"]) - 1] = 0
        for st in self.wheel_starts:        # its dimmer is its brightness
            f[st - 1 + int(self.wheel["dimmer"]) - 1] = 0
        if self.amki_start:
            for off in self.AMKI_CH["rgb"]:
                f[self.amki_start - 1 + off - 1] = 0
        for st in self.hex_starts:
            for off in range(1, 7):     # the five colours and the UV
                f[st - 1 + off - 1] = 0
        for st in self.scorp_starts:    # a Scorpion has no dimmer: its colour 0 is laser off
            f[st - 1 + self.SCORP_CH["colour"] - 1] = 0
        return bytes(f)

    def _resolve_backend(self):
        if not self.multi:
            return self._backend_cfg
        if self.port != "auto" or glob.glob("/dev/cu.usbserial-*") or glob.glob("/dev/ttyUSB*"):
            return "serial"
        return "ola"

    ARTNET_PORT = 6454
    PLUG_BOOT_S = 2.5               # opening the plug's port resets the board; it needs ~2 s to boot

    @staticmethod
    def artnet_packet(seq, universe, frame):
        """One ArtDmx packet: "Art-Net\\0", opcode 0x5000 (low byte first), protocol 14, sequence, physical 0,
        universe (low byte first), length (high byte first, even, 2..512), the channels."""
        data = bytes(frame[:512])
        if len(data) < 2:
            data += bytes(2 - len(data))
        if len(data) % 2:
            data += b"\0"
        return (b"Art-Net\0" + b"\x00\x50" + b"\x00\x0e" + bytes([seq & 0xFF, 0])
                + bytes([universe & 0xFF, (universe >> 8) & 0x7F]) + len(data).to_bytes(2, "big") + data)

    @staticmethod
    def plug_frame(frame):
        """An Enttec DMX USB Pro "send DMX" message (label 6): 0x7E 0x06 lenLSB lenMSB, start code 0, channels, 0xE7."""
        data = b"\x00" + bytes(frame[:512])
        return b"\x7e\x06" + len(data).to_bytes(2, "little") + data + b"\xe7"

    ARTNET_POLL = b"Art-Net\0" + b"\x00\x20" + b"\x00\x0e" + b"\x00\x00"      # ArtPoll: opcode 0x2000, TalkToMe 0

    @staticmethod
    def parse_poll_reply(data, addr):
        """ArtPollReply (opcode 0x2100) -> {"ip","port","name","long"} or None. IP at 10..13, port at 14..15 (low
        byte first), short name 18 bytes at 26, long name 64 bytes at 44. An all-zero IP falls back to the sender."""
        if len(data) < 108 or data[:8] != b"Art-Net\0" or data[8:10] != b"\x00\x21":
            return None
        ip = ".".join(str(b) for b in data[10:14])
        if ip == "0.0.0.0":
            ip = addr[0]
        port = data[14] | (data[15] << 8) or 6454
        def text(a, b):
            return data[a:b].split(b"\0", 1)[0].decode("ascii", "replace").strip()
        out = {"ip": ip, "port": port, "name": text(26, 44), "long": text(44, 108)}
        # The plug's own words about its link, in the reply's report field (from firmware 0.22.0):
        # "... rssi=-48 who=you art=1234 lost=5". Another maker's node, or an older plug, has none.
        for key, val in re.findall(r"\b(rssi|who|art|lost)=(-?\w+)", text(108, 172)):
            if key == "who" or re.match(r"-?\d+$", val):
                out[key] = val if key == "who" else int(val)
        return out

    @staticmethod
    def link_loss(old, new):
        """Percent of frames lost between two replies of one plug, None when they don't say."""
        try:
            got, lost = new["art"] - old["art"], new["lost"] - old["lost"]
        except (KeyError, TypeError):
            return None
        if got < 0 or lost < 0 or got + lost < 40:      # it restarted, or nobody is sending
            return None
        return round(100.0 * lost / (got + lost), 1)

    def _poll_targets(self):
        out = []
        for t in self.plug_poll_to:
            host, _, prt = t.partition(":")
            out.append((host, int(prt) if prt.isdigit() else self.ARTNET_PORT))
        return out

    def _discover_loop(self):
        """Background: ArtPoll every plug_poll_s, collect ArtPollReply. Never blocks the sender, never raises."""
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except (AttributeError, OSError):
                pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                sock.bind(("", self.ARTNET_PORT))       # nodes may answer to the broadcast port
            except OSError:
                sock.bind(("", 0))                      # busy: unicast replies still reach this port
            sock.settimeout(0.2)
            next_poll = 0.0
            while not self._stop.is_set():
                now = time.monotonic()
                if now >= next_poll:
                    next_poll = now + self.plug_poll_s
                    for tgt in self._poll_targets():
                        try:
                            sock.sendto(self.ARTNET_POLL, tgt)
                        except OSError:
                            pass
                try:
                    data, addr = sock.recvfrom(1024)
                except socket.timeout:
                    data = None
                except OSError:
                    time.sleep(0.2)
                    continue
                if data:
                    r = self.parse_poll_reply(data, addr)
                    if r and r["name"].lower().startswith(self.plug_name.lower()):
                        with self._found_lock:
                            r["t"] = time.monotonic()
                            r["loss"] = self.link_loss(self._found.get(r["ip"], {}), r)
                            self._found[r["ip"]] = r
        except Exception as exc:
            _diag_record("DMX", "plug discovery stopped: %s" % (exc,))
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass

    def plugs_found(self):
        """Plugs heard from lately: [{"ip","port","name","long","age_s"}], newest list, oldest dropped."""
        now = time.monotonic()
        with self._found_lock:
            for ip in [k for k, v in self._found.items() if now - v["t"] > self.plug_lost_s]:
                del self._found[ip]
            return [dict(ip=v["ip"], port=v["port"], name=v["name"], long=v["long"], age_s=round(now - v["t"], 1),
                         rssi=v.get("rssi"), who=v.get("who"), loss=v.get("loss"))
                    for v in sorted(self._found.values(), key=lambda v: v["ip"])]

    def _send_artnet(self, frame):
        if self._udp is None:
            if self._stop.is_set():
                raise IOError("stopped")
            self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self._udp.setblocking(False)
        if self.plugs:                                      # the manual list overrides discovery
            targets = [(ip, self.ARTNET_PORT) for ip in self.plugs]
        else:
            if self._poll_thread is None and self.plug_poll_to:
                self._start_discovery()
            targets = [(p["ip"], p["port"]) for p in self.plugs_found()]
        if self.broadcast:
            targets.append(("255.255.255.255", self.ARTNET_PORT))
        if not targets:
            raise IOError("no plugs found yet (listening for ArtPollReply) and none set in settings dmx -> plugs")
        self._art_seq = (self._art_seq % 255) + 1          # 1..255; 0 would mean "sequence off"
        pkt = self.artnet_packet(self._art_seq, self.artnet_universe, frame)
        bad = None
        for tgt in targets:                                 # one dead plug must not starve the others
            try:
                self._udp.sendto(pkt, tgt)
            except BlockingIOError:
                pass                                        # a full socket buffer: drop this frame, like Wi-Fi would
            except OSError as exc:
                bad = exc
        if bad is not None and len(targets) == 1:
            raise bad

    @staticmethod
    def _usb_id_of(tty):
        """"vvvv:pppp" of the USB device behind a Linux tty node, or None when it can't be read."""
        try:
            d = os.path.realpath("/sys/class/tty/%s/device" % os.path.basename(tty))
            for _ in range(6):                      # the interface dir -> its parent device holds idVendor
                if os.path.exists(os.path.join(d, "idVendor")):
                    rd = lambda n: open(os.path.join(d, n)).read().strip().lower()
                    return "%s:%s" % (rd("idVendor"), rd("idProduct"))
                d = os.path.dirname(d)
        except Exception:
            pass
        return None

    def _plug_candidates(self):
        """The plug's USB serial ports. macOS: every /dev/cu.usbmodem* (its names carry no vendor id). Linux:
        /dev/ttyACM* only when the USB device is the plug's chip (plug_usb_id, 303a:1001), so another ACM device
        (an Arduino, a modem) is never sent DMX frames. An id that can't be read counts as "not the plug"."""
        mac = sorted(glob.glob("/dev/cu.usbmodem*"))
        if mac:
            return mac
        acm = sorted(glob.glob("/dev/ttyACM*"))
        if not self.plug_usb_id:
            return acm
        return [t for t in acm if self._usb_id_of(t) == self.plug_usb_id]

    def _plug_port_name(self):
        if self.plug_port != "auto":
            return self.plug_port
        found = self._plug_candidates()
        if not found:
            raise IOError("no DMX plug found (/dev/cu.usbmodem* or /dev/ttyACM*)")
        return found[0]

    def _send_plug(self, frame):
        if self._plug_ser is None:
            if self._stop.is_set():
                raise IOError("stopped")
            import serial
            s = serial.Serial()
            # "all": a plug that stops answering must not hold the cable's frames up for a second
            s.port, s.baudrate, s.timeout = self._plug_port_name(), self.plug_baud, 1
            s.write_timeout = 0.1 if self.multi else 1
            s.dtr = False                  # keep the board from being held in reset / bootloader
            s.rts = False
            s.exclusive = True
            s.open()
            self._plug_ser = s
            self._plug_ready_t = time.monotonic() + self.PLUG_BOOT_S
        if time.monotonic() < self._plug_ready_t:
            return                          # still booting after the port opened: hold the port, send nothing yet
        self._plug_ser.write(self.plug_frame(frame))
        # the plug makes its own break and timing; nothing to drain or wait out here

    def _serial_port(self):
        if self.port != "auto":
            return self.port
        found = sorted(glob.glob("/dev/cu.usbserial-*")) or sorted(glob.glob("/dev/ttyUSB*"))
        if not found:
            raise IOError("no USB-DMX cable found (/dev/cu.usbserial-* or /dev/ttyUSB*)")
        return found[0]

    def _send_serial(self, frame):
        if self._serial is None:
            if self._stop.is_set():
                raise IOError("stopped")     # a replaced output never takes the cable back
            import serial
            # exclusive: a second opener of the cable (another copy of the app, a leftover output) is refused instead
            # of mixing its frames into ours.
            self._serial = serial.Serial(self._serial_port(), baudrate=250000, bytesize=8,
                                         parity="N", stopbits=2, timeout=1, write_timeout=1,
                                         exclusive=True)
        s = self._serial
        # flush() is no proof the frame left: on the Mac it returns at once (measured 0.04ms for
        # a 22.6ms frame), so the next BREAK could land on the tail of the frame still going
        # out. That misframes the universe and both pars blink dark for a frame (by eye,
        # 2026-10-10: "brief off and back on, both at once", in waves). Wait out the wire time
        # ourselves, plus room for USB latency before the bytes start moving.
        wait = self._wire_free - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        if self.break_mode == "baud":
            s.baudrate = 76800
            s.write(b"\x00")           # BREAK 117us + mark-after-break 26us, see break_mode
            s.flush()
            time.sleep(0.003)           # flush() can return before the byte left (Mac)
            s.baudrate = 250000
        else:
            s.break_condition = True    # BREAK: line low >= 88us
            time.sleep(0.00015)
            s.break_condition = False   # mark-after-break >= 8us
            time.sleep(0.00002)
        s.write(b"\x00" + frame)       # start code 0, then all 512 channels
        s.flush()
        # 11 bits a slot at 250k baud, plus the gap (gap_ms)
        self._wire_free = time.monotonic() + (len(frame) + 1) * 11 / 250000.0 + self.gap_s

    def _send(self, frame):
        self.last_frame = frame
        if self.multi:
            self._send_multi(frame)
            return
        if self.backend not in ("ola", "serial", "artnet", "plug"):
            self.sent += 1
            return
        try:
            if self.backend == "serial":
                self._send_serial(frame)
            elif self.backend == "artnet":
                self._send_artnet(frame)
            elif self.backend == "plug":
                self._send_plug(frame)
            else:
                if self._client is None:
                    from ola.StreamingClient import StreamingClient
                    self._client = StreamingClient()
                self._client.SendDmx(self.universe, array.array("B", frame))
            self.sent += 1
            self._warned = False
            self._ok_t = time.monotonic()
            if self._down_since is not None:
                _tm_event("DMX-BACK", "DMX cable working again after %.0fs"
                          % (self._ok_t - self._down_since), sev=1)
                self._down_since = None
            self._err = None
        except Exception as exc:
            self._client = None
            self.rate = 0.0
            if self._udp is not None and self.backend == "artnet":
                try:
                    self._udp.close()
                except Exception:
                    pass
                self._udp = None
            if self._serial is not None:
                try:
                    self._serial.close()
                except Exception:
                    pass
                self._serial = None
            self._close_plug()
            self._err = "%s: %s" % (type(exc).__name__, exc)
            if self._down_since is None:
                self._down_since = time.monotonic()
                _tm_event("DMX-LOST", "DMX cable not working (%s)" % (exc,), sev=3)
            if not self._warned:
                self._warned = True
                print("[DMX] send failed (%s: %s) -- retrying quietly" % (type(exc).__name__, exc))
                _diag_record("DMX", "send failed: %s" % (exc,))
            if self.backend == "serial":
                self._usb_heal()

    def _close_plug(self):
        if self._plug_ser is not None:
            try:
                self._plug_ser.close()
            except Exception:
                pass
            self._plug_ser = None

    def _close_serial(self):
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
            self._serial = None

    def _close_udp(self):
        if self._udp is not None:
            try:
                self._udp.close()
            except Exception:
                pass
            self._udp = None

    def _close_ola(self):
        self._client = None

    def _send_ola(self, frame):
        """OLA keeps the cable refreshed itself, so as a sink of "all" it only gets changed frames plus a keepalive."""
        t = time.monotonic()
        if frame == self._ola_last and t - self._ola_t < self.KEEPALIVE_S:
            return
        if self._client is None:
            from ola.StreamingClient import StreamingClient
            self._client = StreamingClient()
        self._client.SendDmx(self.universe, array.array("B", frame))
        self._ola_last, self._ola_t = frame, t

    # ---- the "all" backend ------------------------------------------------------------------------------------
    # Every frame goes to every output whose device is there. The devices are looked for about once a second (a glob
    # per frame would be 40 a second); an absent one is skipped silently, and sending starts the moment it appears. An
    # output that errors is closed and retried on its own back-off (_DmxSink), so one dead output never stalls
    # another or the 40 Hz loop. The order is cable, plug on USB, Wi-Fi, OLA: the cable's send is the one that
    # takes ~23 ms, so with only a cable the timing is exactly the "serial" backend's.
    PROBE_S = 1.0
    MULTI_GRACE_S = 6.0             # at start-up an ArtPollReply may not have come yet: "starting", not "no output"

    def _make_sinks(self):
        return [_DmxSink("serial", self._send_serial, self._close_serial),
                _DmxSink("plug", self._send_plug, self._close_plug),
                _DmxSink("artnet", self._send_artnet, self._close_udp),
                _DmxSink("ola", self._send_ola, self._close_ola)]

    def _ola_importable(self):
        if self._ola_ok is None:
            try:
                import importlib.util
                self._ola_ok = importlib.util.find_spec("ola") is not None
            except Exception:
                self._ola_ok = False
        return self._ola_ok

    def _probe(self, now):
        """Which outputs have a device right now. Cheap: a few globs, once a second."""
        self._present_t = now
        if self.port != "auto":
            cable = [self.port]
        else:
            cable = sorted(glob.glob("/dev/cu.usbserial-*")) or sorted(glob.glob("/dev/ttyUSB*"))
        if self.plug_port != "auto":
            usb = [self.plug_port]
        else:
            usb = self._plug_candidates()
        self.backend = "serial" if cable else "ola"         # what "auto" always called the cable-or-OLA fallback
        if self._plug_thread_wanted():
            self._start_discovery()
        found = bool(self.plugs) or self.broadcast or bool(self.plugs_found())
        for sk in self._sinks:
            if sk.kind == "serial":
                here, sk.name = bool(cable), os.path.basename(cable[0]) if cable else "USB-DMX cable"
            elif sk.kind == "plug":
                here, sk.name = bool(usb), os.path.basename(usb[0]) if usb else "DMX plug"
            elif sk.kind == "artnet":
                here, sk.name = found, "Wi-Fi plugs"
            else:                                           # OLA: the Pi's fallback while no cable is plugged in
                here, sk.name = (not cable) and self._ola_importable(), "OLA"
            if here and not sk.is_present:
                sk.retry_at, sk.backoff, sk.err, sk.down_since = 0.0, sk.BACKOFF_MIN, None, None
            elif not here and sk.is_present:
                sk.close()                                  # unplugged: let go of the handle, quietly
                sk.err, sk.down_since, sk.ok_t = None, None, 0.0
            sk.is_present = here
        names = {(o["kind"], o["name"]) for o in self.outputs() if o["ok"]}
        if self._ok_names is not None and names != self._ok_names:
            for k, n in sorted(names - self._ok_names):
                print("[DMX] output joined: %s %s" % (k, n))
                _diag_record("DMX", "output joined: %s %s" % (k, n))
            for k, n in sorted(self._ok_names - names):
                print("[DMX] output left: %s %s" % (k, n))
                _diag_record("DMX", "output left: %s %s" % (k, n))
        self._ok_names = names

    def _plug_thread_wanted(self):
        return self._poll_thread is None and bool(self.plug_poll_to) and not self.plugs

    def _start_discovery(self):
        self._poll_thread = threading.Thread(target=self._discover_loop, daemon=True, name="artnet-poll")
        self._poll_thread.start()

    @staticmethod
    def _sink_ok(sk, now):
        return sk.is_present and sk.down_since is None and sk.ok_t > 0 and now - sk.ok_t < 3.0

    def outputs(self):
        """What the DMX tile lists: [{"kind": "wired"|"plug-usb"|"wireless", "name", "ok", "err"}], one per output
        that has a device (an absent one is not listed), one per Wi-Fi plug."""
        now = time.monotonic()
        out = []
        if self.multi:
            for sk in self._sinks:
                if not sk.is_present:
                    continue
                ok = self._sink_ok(sk, now)
                if sk.kind == "artnet":
                    names = list(self.plugs) or [(p["name"] or p["ip"]) for p in self.plugs_found()]
                    out += [{"kind": "wireless", "name": n, "ok": ok, "err": sk.err} for n in names]
                else:
                    out.append({"kind": "plug-usb" if sk.kind == "plug" else "wired", "name": sk.name,
                                "ok": ok, "err": sk.err})
            return out
        if self.backend not in ("ola", "serial", "artnet", "plug"):
            return out
        ok = self._down_since is None and bool(self._ok_t) and now - self._ok_t < 3.0
        if self.backend == "artnet":
            names = list(self.plugs) or [(p["name"] or p["ip"]) for p in self.plugs_found()]
            return [{"kind": "wireless", "name": n, "ok": ok, "err": self._err} for n in names]
        name = {"serial": self.port if self.port != "auto" else "USB-DMX cable", "ola": "OLA",
                "plug": self.plug_port if self.plug_port != "auto" else "DMX plug"}[self.backend]
        return [{"kind": "plug-usb" if self.backend == "plug" else "wired", "name": name,
                 "ok": ok, "err": self._err}]

    def _send_multi(self, frame):
        if not self._sinks:
            self._sinks = self._make_sinks()
        now = time.monotonic()
        if self._multi_t0 is None:
            self._multi_t0 = now
        if now - self._present_t >= self.PROBE_S:
            self._probe(now)
        sent = False
        for sk in self._sinks:
            if not sk.is_present or now < sk.retry_at:
                continue
            try:
                sk.send(frame)
            except Exception as exc:
                self._sink_failed(sk, exc)
            else:
                sent = True
                sk.ok_t = time.monotonic()
                sk.err, sk.down_since, sk.backoff, sk.warned = None, None, sk.BACKOFF_MIN, False
        now = time.monotonic()
        if sent:
            self.sent += 1
        if any(self._sink_ok(sk, now) for sk in self._sinks):
            self._warned = False
            self._ok_t = now
            self._err = None
            if self._down_since is not None:
                _tm_event("DMX-BACK", "DMX output working again after %.0fs" % (now - self._down_since), sev=1)
                self._down_since = None
            return
        # nothing works: say why, and once the start-up grace is over, raise the one alarm
        errs = [sk.err for sk in self._sinks if sk.is_present and sk.err]
        self._err = errs[0] if errs else ("no DMX output found (no cable, no plug on USB, no plug on Wi-Fi)")
        if self._down_since is None and now - self._multi_t0 >= self.MULTI_GRACE_S:
            self._down_since = now
            _tm_event("DMX-LOST", "no DMX output working (%s)" % (self._err,), sev=3)
            if not self._warned:
                self._warned = True
                print("[DMX] no output working (%s) -- retrying quietly" % (self._err,))
                _diag_record("DMX", "no output working: %s" % (self._err,))

    def _sink_failed(self, sk, exc):
        now = time.monotonic()
        try:
            sk.close()
        except Exception:
            pass
        sk.err = "%s: %s" % (type(exc).__name__, exc)
        if sk.down_since is None:
            sk.down_since = now
        sk.retry_at = now + sk.backoff
        sk.backoff = min(sk.BACKOFF_MAX, sk.backoff * 2)
        if not sk.warned:
            sk.warned = True
            print("[DMX] %s output failed (%s) -- retrying quietly" % (sk.kind, sk.err))
            _diag_record("DMX", "%s output failed: %s" % (sk.kind, sk.err))
        if sk.kind == "serial":
            self._usb_heal(sk.down_since)

    # A jammed USB controller (2026-10-18): one of the C-Media audio dongles on the hub stopped
    # answering, and within 30 s every device on the Pi's one USB chip (VL805) timed out (-110),
    # the DMX cable too -- swivels and lasers frozen for 20 minutes. Replugging does nothing
    # (the jam is in the chip); unbinding and rebinding the controller's driver is the same as
    # a power cycle for USB alone. Done ONLY when the cable is still plugged in (its tty exists)
    # and every send has failed for USB_HEAL_AFTER_S -- never for an unplugged cable, never more
    # than once per USB_HEAL_EVERY_S. The rig's user has passwordless sudo on the Pi.
    USB_HEAL_AFTER_S = 15.0
    USB_HEAL_EVERY_S = 600.0

    def _usb_heal(self, since=None):
        """`since`: when the cable started failing (the "all" backend passes its cable sink's own time)."""
        now = time.monotonic()
        since = self._down_since if since is None else since
        if (since is None or now - since < self.USB_HEAL_AFTER_S
                or (self._usb_reset_t is not None
                    and now - self._usb_reset_t < self.USB_HEAL_EVERY_S)
                or not sys.platform.startswith("linux")):
            return
        try:
            port = self._serial_port()          # raises when no cable is plugged in
            dev = os.path.realpath("/sys/class/tty/%s/device" % os.path.basename(port))
        except Exception:
            return
        # the controller is the PCI device the cable hangs off: .../0000:01:00.0/usb1/1-1/...
        pci = [c for c in dev.split("/") if re.match(r"^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$", c)]
        if not pci:
            return
        addr = pci[-1]
        drv = "/sys/bus/pci/devices/%s/driver" % addr
        if not os.path.exists(drv):
            return
        drv = os.path.realpath(drv)
        if not re.match(r"^/sys/bus/pci/drivers/[A-Za-z0-9_-]+$", drv):
            return
        self._usb_reset_t = now
        msg = "DMX cable stuck %.0fs while plugged in -- resetting the USB controller %s" % (
            now - since, addr)
        print("[DMX] " + msg)
        _diag_record("USB-RESET", msg)
        _tm_event("USB-RESET", msg, sev=3)

        def _run():
            try:
                r = subprocess.run(
                    ["sudo", "-n", "sh", "-c", "echo %s > %s/unbind; sleep 3; echo %s > %s/bind"
                     % (addr, drv, addr, drv)], capture_output=True, text=True, timeout=60)
                print("[DMX] USB controller reset %s%s" % (
                    "done" if r.returncode == 0 else "FAILED (%d)" % r.returncode,
                    (": " + r.stderr.strip()[:200]) if r.stderr.strip() else ""))
            except Exception as exc:
                print("[DMX] USB controller reset FAILED: %s" % (exc,))
        threading.Thread(target=_run, daemon=True, name="usb-heal").start()

    # Channel audition (2026-12-26): find what an unknown light's channels do (a fog machine, a new
    # swivel) by sending ONE channel through THIS output, so there is never a second DMX sender.
    TRY_MAX_S = 3.0                 # the FOG channel always lets go by itself within this
    TRY_FOG = (440,)                # channels that can never be kept on (fog must never run on)

    OVER_S = 300.0

    def override_heads(self, vals):
        """Hold {absolute channel: 0-255} of swivels that ARE in the show, over whatever the scene sends
        them (finding which way they face). Adds to what is held; {} lets go, and so does OVER_S without a
        call. A Color-Wheel's last two channels (its own shows, and RESET) are refused."""
        ok = {}
        for st in self.head_starts:
            fp = self.head_fp(st)
            banned = (fp - 1, fp) if st in self._wheel_set else ()
            ok.update((st + k, k + 1) for k in range(self.head_fp(st)) if k + 1 not in banned)
        held = {int(c): max(0, min(255, int(v))) for c, v in vals.items() if int(c) in ok}
        self._over = {**self._over, **held} if vals else {}
        self._over_until = time.monotonic() + self.OVER_S
        self._ensure_thread()
        return {"held": self._over, "refused": sorted(int(c) for c in vals if int(c) not in ok)}

    def _overridden(self, frame, now):
        if now > self._over_until:
            self._over = {}
            return frame
        out = bytearray(frame)
        for c, v in list(self._over.items()):
            out[c - 1] = v
        return bytes(out)

    def try_channels(self, vals, secs=1.0, keep=False, clear=False):
        """Hold {absolute channel 1-512: 0-255}. By default every channel lets go after `secs` (at most
        TRY_MAX_S). keep=True holds the non-fog ones until set again or clear=True (a light's colour
        channels stay on while the next one is tried); a TRY_FOG channel is always released. Refuses a
        channel a configured light owns, so it can't fight the show.
        Returns {"held": [...], "refused": [...], "secs": n, "kept": [...all channels now held]}."""
        secs = max(0.1, min(self.TRY_MAX_S, float(secs)))
        owned = set(self.extras_owned())
        for k in range(self.live_pars()):
            owned |= set(range(self.par_start(k) - 1, self.par_start(k) - 1 + self.footprint))
        for st in self.head_starts:
            owned |= set(range(st - 1, st - 1 + self.head_fp(st)))
        held, refused = {}, []
        for ch, v in (vals or {}).items():
            ch = int(ch)
            if not 1 <= ch <= 512 or (ch - 1) in owned:
                refused.append(ch)
            else:
                held[ch] = max(0, min(255, int(v)))
        kept = getattr(self, "_try_kept", None)
        if kept is None:
            kept = self._try_kept = set()
        with self._lock:
            if clear:
                for ch in kept:
                    self.buf[ch - 1] = 0
                kept.clear()
            for ch, v in held.items():
                self.buf[ch - 1] = v
                if keep and ch not in self.TRY_FOG and v:
                    kept.add(ch)
                else:
                    kept.discard(ch)
            self._dirty = True
        timed = [ch for ch in held if not (keep and ch not in self.TRY_FOG and held[ch])]

        def _release():
            with self._lock:
                for ch in timed:
                    if ch not in kept:
                        self.buf[ch - 1] = 0
                self._dirty = True
        t = threading.Timer(secs, _release)
        t.daemon = True
        t.start()
        return {"held": sorted(held), "refused": refused, "secs": secs, "kept": sorted(kept)}

    def stop(self):
        self._stop.set()
        if self._udp is not None:
            try:
                self._udp.close()
            except Exception:
                pass
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
        self._close_plug()


_DMX = [None]


# Where each DMX layout put things: (start, spacing) per type. Layout 1: pars 10.., heads 300..;
# layout 2: pars 110.., heads 10..; layout 3: pars 100.., heads 10.., Background 85, Hex 260..,
# Scorpions 400..; layout 4 (2026-11-28, Fixed -> 6-Color -> swivels -> lasers): pars 10..,
# 6-Color 200.., heads 260.., Scorpions 380.., Background 420. Frozen here on purpose: the
# migration must not read DmxOutput's defaults, which are always the NEWEST layout.
_DMX_LAYOUTS = {
    1: {"par": (10, 10), "head": (300, 20)},
    2: {"par": (110, 10), "head": (10, 20)},
    3: {"par": (100, 10), "head": (10, 20), "amki": 85, "hex": (260, 10), "scorp": (400, 10)},
    4: {"par": (10, 10), "head": (260, 20), "amki": 420, "hex": (200, 10), "scorp": (380, 10)},
}
_DMX_LAYOUT_NEWEST = 4
_DMX_SLOTS = {"par": 19, "head": 4, "hex": 6, "scorp": 4}      # layout 4's room per type
_DMX_OLD_SLOTS = {"par": 40, "head": 4, "hex": 8, "scorp": 4}  # what older layouts could hold


def _dmx_layout_map(d, layout):
    """{old address: layout-4 address} for every slot a layout-`layout` settings["dmx"] could have
    used, found by RANGE (not by count) so a light that is switched off or beyond the count still
    moves with its saved limits. An explicit start/spacing the user had saved is honoured as the
    OLD position; the new ones are always the layout defaults. A hex slot past layout 4's room
    (7th, 8th) is left out: it stays where it was, dark."""
    old, new = _DMX_LAYOUTS[layout], _DMX_LAYOUTS[_DMX_LAYOUT_NEWEST]
    out = {}

    def span(kind, section):
        st, sp = old[kind]
        if section:
            st, sp = int(section.get("start", st)), int(section.get("spacing", sp))
        return st, sp

    # heads first (below the pars), the Background, then the borrowed types, then the pars
    claimed = set()
    for kind in ("head", "scorp", "hex"):
        if kind not in old:
            continue
        st, sp = span(kind, d.get({"head": "heads", "scorp": "scorp", "hex": "hex"}[kind]))
        for k in range(_DMX_OLD_SLOTS[kind]):
            if k < _DMX_SLOTS[kind]:
                out[st + k * sp] = new[kind][0] + k * new[kind][1]
            claimed.add(st + k * sp)
    if "amki" in old:
        st = int((d.get("amki") or {}).get("start", old["amki"]))
        out[st] = new["amki"]
        claimed.add(st)
    st, sp = span("par", {k: d[k] for k in ("start", "spacing") if k in d})
    for k in range(_DMX_OLD_SLOTS["par"]):
        a = st + k * sp
        if a not in claimed and k < _DMX_SLOTS["par"]:
            out[a] = new["par"][0] + k * new["par"][1]
    return {a: b for a, b in out.items() if a != b}


def _dmx_layout_rekey(data, m):
    """Rewrite everything settings.json keys by DMX address through `m` (old -> new): the Map's
    light_map, swivel spots/limits, Stationary ticks, Disco-off ticks, laser limits, and the same
    four inside every saved Room. Builds new dicts, so an old key landing on another old key
    can't clobber it."""
    def addr(a):                            # "dmx:N" strings; anything else (IPs) untouched
        if isinstance(a, str) and is_dmx(a):
            return "dmx:%d" % m.get(dmx_start(a), dmx_start(a))
        return a

    def key(k):                             # "<start>" keys
        try:
            return str(m.get(int(k), int(k)))
        except (TypeError, ValueError):
            return k

    def lights(blob):
        if not isinstance(blob, dict):
            return blob
        out = dict(blob)
        if isinstance(blob.get("head_spots"), dict):
            out["head_spots"] = {n: ({key(k): v for k, v in sp.items()} if isinstance(sp, dict) else sp)
                                 for n, sp in blob["head_spots"].items()}
        if isinstance(blob.get("spot_lights"), dict):
            out["spot_lights"] = {n: ([addr(a) for a in v] if isinstance(v, list) else v)
                                  for n, v in blob["spot_lights"].items()}
        for k in ("head_disco_off", "head_upside_down"):
            if isinstance(blob.get(k), list):
                out[k] = [m.get(x, x) if isinstance(x, int) else x for x in blob[k]]
        return out

    def lasers(blob):
        if isinstance(blob, dict) and isinstance(blob.get("scorp_limits"), dict):
            return dict(blob, scorp_limits={key(k): v for k, v in blob["scorp_limits"].items()})
        return blob

    if isinstance(data.get("light_map"), list):
        data["light_map"] = [addr(a) for a in data["light_map"]]
    top = lights({k: data[k] for k in ("head_spots", "spot_lights", "head_disco_off", "head_upside_down") if k in data})
    data.update(top)
    for k in ("follow_heads", "follow_curves"):         # what each swivel follows, and its calibration
        if isinstance(data.get(k), dict):
            data[k] = {key(s): v for s, v in data[k].items()}
    if isinstance(data.get("disco_lights"), list):      # the first version's key
        data["disco_lights"] = [addr(a) for a in data["disco_lights"]]
    if "scorp_limits" in data:
        data["scorp_limits"] = lasers({"scorp_limits": data["scorp_limits"]})["scorp_limits"]
    if isinstance(data.get("rooms"), dict):
        data["rooms"] = {n: (dict(r, **{p: f(r[p]) for p, f in (("lights", lights), ("lasers", lasers))
                                        if p in r}) if isinstance(r, dict) else r)
                         for n, r in data["rooms"].items()}


def wheel_fine_switch(engine, fine):
    """Devices' 11-channel box: the Color-Wheel swivels' addresses change with the mode, so their Map spots, aimed
    spots, limits and ticks move along, in settings.json (saved Rooms too) and in the running program."""
    was = {}

    def _m(data):
        d = dict(data.get("dmx") or {})
        full = lambda f: DmxOutput(dict(d, backend="null", wheel=dict(d.get("wheel") or {}, count=DmxOutput.WHEEL_MAX,
                                                                      fine=f))).wheel_starts
        a, b = full(bool((d.get("wheel") or {}).get("fine"))), full(bool(fine))
        m = {x: y for x, y in zip(a, b) if x != y}
        was["m"] = m
        _dmx_layout_rekey(data, m)
        d["wheel"] = dict(d.get("wheel") or {}, fine=bool(fine))
        data["dmx"] = d
    mutate_settings(_m)
    m = was["m"]
    dmx_configure(load_settings().get("dmx"))
    if not m:
        return m
    addr = lambda a: "dmx:%d" % m[dmx_start(a)] if is_dmx(a) and dmx_start(a) in m else a
    moves = {i: addr(a) for i, a in enumerate(list(engine.light_map)) if addr(a) != a}
    if moves:
        engine._move_lights(moves, why="11-channel")
    hm = engine.heads
    if hm is not None:
        hm.spots = {n: {str(m.get(int(k), int(k))): v for k, v in sp.items()} for n, sp in hm.spots.items()}
        hm.disco_off = {m.get(s, s) for s in hm.disco_off}
        hm.upside_down = {m.get(s, s) for s in hm.upside_down}
        hm._range_cache = {}
        hm.follow.targets = {m.get(s, s): v for s, v in hm.follow.targets.items()}
        hm.follow.curves = {str(m.get(int(s), int(s))): v for s, v in hm.follow.curves.items()}
    _ROOM_UNDO.clear()                  # its snapshots hold the old addresses
    engine.spot_lights = {k: {addr(a) for a in v} for k, v in engine.spot_lights.items()}
    return m


def _migrate_dmx_layout():
    """Move a settings.json written with an older DMX layout to the newest (4: Fixed pars 10..,
    6-Color 200.., swivels 260.., Scorpions 380.., Background 420). Every light keeps its Map spot
    and its saved limits (see _dmx_layout_rekey). Explicit start/spacing in the dmx block are
    dropped so the new defaults apply, and the 6-Color / Fixed counts are clamped to layout 4's
    room. Runs once; returns True when it changed anything."""
    changed = []

    def _mig(data):
        d = dict(data.get("dmx") or {})
        layout = int(d.get("layout", 1))
        if layout >= _DMX_LAYOUT_NEWEST:
            return
        m = _dmx_layout_map(d, layout)
        _dmx_layout_rekey(data, m)
        for k in ("start", "spacing"):
            d.pop(k, None)
        for sect in ("heads", "hex", "scorp", "amki"):
            if isinstance(d.get(sect), dict):
                d[sect] = {k: v for k, v in d[sect].items() if k not in ("start", "spacing")}
        if isinstance(d.get("hex"), dict) and int(d["hex"].get("count", 0) or 0) > _DMX_SLOTS["hex"]:
            d["hex"]["count"] = _DMX_SLOTS["hex"]
        if int(d.get("count", 0) or 0) > _DMX_SLOTS["par"]:
            d["count"] = _DMX_SLOTS["par"]
        d["layout"] = _DMX_LAYOUT_NEWEST
        data["dmx"] = d
        changed.append(True)
    mutate_settings(_mig)
    return bool(changed)


# One DmxOutput per process, ever (2026-12-06). Without this lock two threads asking at once (the Mac app starts
# everything together) each built one: the engine painted one, and the other kept sending its stale frame on the same
# cable, so its frames went out between the real ones -- the pars flashed red and the lasers blipped every 1-10 s.
# lsof showed the cable open twice in the one process, both handles writing.
_DMX_LOCK = threading.RLock()


def dmx_output():
    """The process's DmxOutput, built from settings on first use (count 0 = no fixtures)."""
    with _DMX_LOCK:
        if _DMX[0] is None:
            _DMX[0] = DmxOutput(load_settings().get("dmx"))
        return _DMX[0]


def dmx_configure(cfg):
    """Apply new DMX settings. The sender that is running stays: only a different output (another backend,
    port or plug; the simulator's null one) builds a new one."""
    with _DMX_LOCK:
        return _dmx_configure_locked(cfg)


def _dmx_configure_locked(cfg):
    old, new = _DMX[0], DmxOutput(cfg)
    if old is not None and not old._stop.is_set() and old.same_wire(new):
        old.reconfigure(new)
        return old
    if old is not None:
        old.stop()
        with old._lock:
            new.buf[:] = old.buf        # keep the picture: the engine only re-sends on change
            new.wheel_pattern, new._pattern_at = old.wheel_pattern, old._pattern_at
            if new.fog_start == old.fog_start:
                new._fog_rgb, new._fog_kick_from = old._fog_rgb, min(old._fog_kick_from, time.monotonic())
        new.settle(old.head_starts, old._head_set, old.profile)
    _DMX[0] = new
    if old is not None and old.fog_stop():      # it was fogging: make sure an off frame follows
        new._ensure_thread()
    return _DMX[0]


