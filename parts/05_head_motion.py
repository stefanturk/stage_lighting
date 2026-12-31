class HeadMotion:
    """Where the moving heads point, and their ring/laser effects.

    What the user asked for: flowy, dance-like movement, each scene its own move but built from
    a few shared pieces. Rebuilt 2026-10-12 from the doc "Moving Heads: Movement per Scene", and
    again 2026-10-13 after watching the first real head:
      - low angles (beams over the audience, not the ceiling) except Hollywood's sky;
      - never still: heads ease faster and slower instead of stopping ("stops feel robotic");
      - face the audience by default, the band only while spinning round;
      - no "light on, jerk the head somewhere": light on, sweep, light off, wait until it is
        fully dark, snap back dark, repeat;
      - the laser fades on and off (except Strobe's blip).

    Every scene is one HEAD_MOVES row: a BLOCK and its dials.
      orbit   a smooth loop: pan = az + pan*sin(w), tilt = lean + nod*cos(w) (ratio 2:
              nod*sin(2w), a figure 8); w advances at the song's tempo.
      drift   a smooth curve (Catmull-Rom) through random waypoints, one every `beats`: speed
              rises and falls but never reaches zero. `gather`: every other waypoint all heads
              meet in the middle.
      spin    kind "reset": lit, a full turn from -pan to +pan at a steady speed, fade dark,
              snap back dark the fastest way, repeat; the heads are 1/n of a cycle apart so one
              is always lit. `lean` (lo, hi) with mode fixed / rise (lap by lap up, then again)
              / vary (a new lean each lap). `beam_half`: lit only facing the audience half.
              kind "pendulum": a full turn one way then back, easing at the ends, never dark.
      stroke  Everywhere: light on, a curved arc through the zone being lit, fade dark, snap
              back dark to the next arc's start.
      hop     Checkers: hold lit, fade dark, move dark, light up, hold. Heads opposite.
      hit     a kick on the beat: fast out, slow drift back (Fireworks).
      follow  Split: lean toward the wipe front.
      station glide lit into a place with a flourish (`intro`, STATION_IN_S), stay still for `hold` beats (by
              speed), go dark, and on to the next of its `spots`: `again` = move back in the dark and do the
              flourish again, else move there in the dark. `stay`: the first place, all scene.
      pose    a fixed spot (Heartbeat: the head stays still, only its lasers play).
    Directions are degrees from home, since 2026-10-13: pan 0 = the audience, +90 = the
    audience's right (map right), +-180 = the band; tilt = lean away from straight up (90 =
    level; negative leans the other way). Checked on the first head 2026-10-13, base screen
    toward the audience and cables at the back: raw pan 128 + tilt above 128 leans toward the
    screen and raw pan up turns the lean right, hence pan_sign = tilt_sign = +1.

    TEAM says how the heads relate, from their left-to-right order on the map:
      together   all the same.     mirror   right half is the left half reflected (pan negated);
      alternate  every other head reflected.    ripple   the same move, each head `lag` later.
      random     each its own.     `lag` on mirror staggers the pairs from the centre out.
    PACE: the speed knob scales every move by the scene's family -- calm, crazy or hold.
    """

    HZ = 25.0
    GLIDE_S = 2.5
    SPOT_GLIDE_S = 0.7          # Stage / Audience / Background: quick, see _tick (a GUESS)
    MAX_TILT_DEG = 85.0
    MAX_PAN_DEG = 220.0         # inside the 450 degree travel either side of home
    # speed knob -> how many times faster than the HEAD_MOVES row's own `beats`, per family.
    # Raised 2026-10-13 ("move faster ... just slowing down and speeding up").
    # 2026-10-18: calm Ultra 1.6 -> 2.4 ("look for other scenes that may use an ultra speed that
    # is still pretty slow"): Ocean, Stars, Mirror and the other calm rows were barely faster
    # at Ultra than at Fast.
    PACE = {"calm": [0.5, 0.8, 1.2, 2.4],
            "crazy": [0.6, 1.0, 1.5, 2.2],
            "hold": [0.6, 1.0, 2.0, 4.0]}
    # Hold scenes play for a couple of seconds, so their swivels are quick at every speed and lit from the first
    # tick ("if its only held for 2 seconds its a flurry of 2 seconds, even if at slow speed", 2026-12-27). A row
    # with `swing_s` takes this many seconds a cycle at Slow..Ultra: no tempo, no PACE, no lit-speed cap (the old
    # cap and dark snap held Lightsabers and Everywhere to ~9 s a cycle at every speed). Ultra is a GUESS at
    # the motors' limit.
    HOLD_SWING_S = (4.0, 3.3, 2.7, 2.2)
    HOLD_SWING_HALF_S = tuple(2.0 * s for s in HOLD_SWING_S)    # Siren, Lightsabers: half that speed (2026-12-27)
    HOLD_GLIDE_S = 0.8          # ...and this long to join the move from wherever the heads were
    # Orbits and drifts speed up and slow down by +/-surge over SURGE_BEATS, so a loop never
    # feels metronomic. Spins, strokes and hops keep a steady clock (their heads are phased).
    SURGE = 0.3
    SURGE_BEATS = 32.0
    _HOME = dict(block="pose", team="together", pan=0, lean=0)
    # The Color-Wheel swivels' pattern in each scene: ONE a scene, and most have one ("every scene should
    # only use ONE pattern, mostly not all", 2026-12-26). Not listed = plain beam: the scenes that need a
    # clean beam or real light (All, Disco Ball, Stage). The circles are the ones that show in smoke
    # ("obviously cool with smoke in the room", 2026-12-27).
    PATTERN_KEEP = ("off", "strobe")    # keep the last scene's: Off is dark, and a held Strobe must hit at once
    PATTERNS = {
        "ocean": "swirl", "chase": "circle", "lightsabers": "circle", "ghosts": "spiderweb", "aurora": "swirl", "sparkle": "dots",
        "stars": "dots", "jellyfish": "spiderweb",
        "mirror": "trifecta", "subdivide": "maze", "layers": "tiger", "rainbow": "swirl", "normie": "circle",
        "core": "circle", "fireworks": "spiderweb",
        "split": "tiger", "checkers": "maze", "shift": "trifecta", "disco": "dots", "heartbeat": "circle",
        "radar": "circle", "ripple": "circle",
        "everywhereallatonce": "spiderweb", "siren": "circle", "audience": "dots", "hollywood": "swirl",
        "dim": "circle",
    }
    # The Color-Wheel swivels' own looks (2026-12-27).
    # Half-and-half beams (WHEEL_SPLITS): scenes that are two colours even with no drift, plus a few that
    # suit it; about a third. Both show the same pair: the scene's first favourite below that suits the
    # stage colour (wheel_split_for), and it follows that colour only now and then ("Once a color is split, thats
    # already pretty colorful so we dont want them changing all the time"; since 2026-12-27 "need to be able to
    # change color as the scene changes", see COLOUR_BEATS). Very colourful scenes stay solid.
    # The orders were searched for so all six pairs come up about equally often over the stage colours
    # ("make all 6 somewhat equally likely"); hil/test_swivel_looks.py checks that.
    SPLIT_SCENES = {
        "split": (125, 135, 85, 95, 115, 105), "shift": (115, 85, 95, 135, 125, 105),
        "layers": (125, 115, 95, 135, 85, 105), "core": (85, 135, 95, 105, 125, 115),
        "heartbeat": (115, 95, 85, 105, 135, 125), "siren": (135, 95, 115, 85, 125, 105),
        "subdivide": (105, 95, 85, 115, 135, 125), "fireworks": (85, 125, 105, 95, 115, 135),
        "ghosts": (135, 115, 125, 95, 85, 105), "mirror": (105, 125, 85, 115, 135, 95)}
    SPLIT_PICK_S = 0.5          # the new scene's colour arrives a moment after its name
    # The wheels take up a drifted stage colour at most this often, and then only when the beam is dark or its
    # move has just ended a cycle (_colour_tick). The RGB swivels wear the same colour, so all of them match
    # ("all swivels are more often the same color", 2026-12-27), except in the scenes made of many colours, where
    # each keeps the colour painted at its own spot.
    # Point and stay ("animate, stop, turn off, maybe reanimate on some scenes, and move in the dark on others, and
    # turn on, repeat", 2026-12-27). Pan stays within about +-90 so the room's edges don't shrink the places.
    STATION_IN_S = 3.0
    COLOUR_BEATS = 32.0
    MIXED_BEATS = 8.0
    MIXED_SCENES = frozenset(("disco", "everywhereallatonce", "rainbow", "strobe", "normie"))     # (Normie: its pastels)
    # The Color-Wheel swivels sit these out, as long as an RGB+Laser swivel with its lasers on is there to carry
    # the scene. (Jellyfish was theirs alone for a day: both kinds since 2026-12-27.)
    WHEEL_OFF = frozenset(("ocean", "sparkle", "stars"))        # the lasers' scenes
    # They have one bright beam and a dimmer, so a scene's dark moments blinked them off a lot ("stay on
    # for longer"): they rest at this share of their slider instead, except where the blink is the scene.
    WHEEL_FLOOR = 0.5
    WHEEL_BLINK = frozenset(("off", "dim", "strobe", "heartbeat"))
    # The RGB+Laser swivels rest at the same share of theirs in the scenes that fade every light right out: they
    # turned there with the beam nearly black ("doesnt even use the RGB swivels even tho they are moving", 2026-12-28).
    RGB_FLOOR = frozenset(("jellyfish", "ripple"))
    # Leans below were raised 2026-12-27: "ALL swivels should probably go to their max or closer to their
    # max more often"; they were set before the Front and Back limits (_guard) kept beams off eyes.
    HEAD_MOVES = {
        # Dark
        "ocean": dict(block="orbit", team="mirror", lag=0.12, beats=24, az=0, pan=45, lean=35,
                      nod=10),
        # Sparkle: lasers only, swaying gently (2026-10-14). Mirrored since 2026-10-16, like
        # Ocean, Wave, Heartbeat, Checkers, Stars, Hollywood and Strobe ("If no reason not to,
        # might as well mirror"); Split follows its wipe front and Aurora is a still pose.
        # Leaning in toward the centre and a little back toward the band, more upright ("point
        # the heads more toward the center than the outside ... biased for center and otherwise
        # upright. Can face the band slightly too", 2026-10-17; was the audience +/- 70, lean 30):
        # pan +90 is inward (as Subdivide's gather), 180 the band.
        "sparkle": dict(block="drift", team="mirror", beats=8, pan=(100, 40), lean=(20, 8),
                        pace="calm"),
        # Chase: lit for the whole slow turn, ends included (2026-10-13).
        # 2026-12-27: points and stays (block "station"), a big sweep into each new place.
        "chase": dict(block="station", team="mirror", intro="sweep", again=True, hold=(32, 24, 16, 8),
                      spots=((60, 72), (-60, 72), (0, 50), (85, 80))),
        # Fireworks: nearly straight up, tipped a little toward the middle of the audience, very
        # slow ("very slow movements instead of the boom movements", 2026-10-13).
        "fireworks": dict(block="drift", team="mirror", beats=12, pan=(0, 20), lean=(18, 8),
                          pace="calm"),
        # Normal
        # Aurora: ring only, facing the audience, completely still (2026-10-14: "just put on
        # the circle show").
        "aurora": dict(block="pose", team="together", pan=0, lean=60),
        "subdivide": dict(block="drift", team="mirror", beats=6, pan=(0, 120), lean=(72, 15),
                          gather=True),
        # Mirror: the heads swing opposite ways at once, reflected ("Mirror doesnt seem to be
        # mirroring position at all", 2026-10-14). Lit both ways and never dark, like Siren --
        # it was a lit lap and a dark snap back ("Mirror turns the swivel lights on and off but
        # mostly off. Need to make it the opposite", 2026-10-17; the sim measured it lit ~85% of
        # the time at normal speed, so what the user saw may be more than the dark snap). The
        # lean steps each pass (_lean_drift, ~42-82).
        "mirror": dict(block="spin", kind="pendulum", team="mirror", beats=16, pan=MAX_PAN_DEG,
                       lean=80, nod=0, steady=True),
        # Rainbow: an arc across the stage plane, one horizon to the other.
        "rainbow": dict(block="swing", team="mirror", beats=8, az=90, amp=90),
        # Crazy
        # Split (2026-11-06: "just swivel back and forth and slightly angled symmetrically.
        # Something gentle"): a slow mirrored pendulum, lit both ways. It used to lean toward the
        # wipe front by Map position (block "follow"), which read as erratic.
        "split": dict(block="spin", kind="pendulum", team="mirror", beats=16, pan=45,
                      lean=82, nod=0, steady=True, pace="crazy"),      # its old row's pace
        # Checkers: hold, dark, hop, lit -- every bar now (was every 2 bars: "Checkers needs to
        # move the swivels more", 2026-12-05), wider pan and lean, the heads opposite each other.
        # The cycle can't go below LIT_MIN_S + the dark move (about 3.3 s), so at slow tempos it
        # hops as often as it can.
        # 2026-12-27: each head is white or the stage colour and they trade on every hop (_checker_tint).
        "checkers": dict(block="hop", team="mirror", beats=4, pan=(0, 110), lean=(70, 18)),
        # Heartbeat: a small sway, low since it no longer lasers.
        "heartbeat": dict(block="orbit", team="mirror", beats=16, az=0, pan=10, lean=65, nod=5),
        # Disco: straight up, swinging all the way left then all the way right, fast ("lights
        # straight up but spinning left and then right all the way, pretty fast", 2026-10-14);
        # `fast` lifts the lit speed cap. Then 4x slower and a steady beam ("Disco heads can
        # spin 4x slower and not flash", 2026-10-14); `steady` skips the hit pulse. 2026-10-18:
        # twice as fast again, beats 24 -> 12 ("Speed of swivels on Disco is too slow"; Ultra
        # ~2.7 s there and back at 120 BPM). 2026-12-27: "Disco needs to make the swivels tilt like all
        # the way down" -- low, so `fast` (no speed cap, fine straight up) became a cap of its own.
        "disco": dict(block="spin", kind="pendulum", team="mirror", beats=12, pan=MAX_PAN_DEG,
                      lean=MAX_TILT_DEG, nod=0, lit_max=260.0, steady=True,
                      steps=False),
        # Hold: the fast ones at the top speed
        # Stage: every head on the one spot mid-stage, a little behind the speakers, white.
        "stage": dict(block="orbit", team="mirror", beats=16, az=115, pan=6, lean=55, nod=4),
        # Everywhere: a stroke over each zone, then lit across to the next one (`lit`; dark until 2026-12-27).
        "everywhereallatonce": dict(block="stroke", team="mirror", beats=4, lit=True, width=60.0,
                                    swing_s=HOLD_SWING_S),
        # Lightsabers: big circles, rising lap by lap. Left and right took turns (a duel) until
        # 2026-10-16, then the same lap, mirrored, like Chase. 2026-10-18: "Increase speed of
        # lightsaber rotation on swivels x2, reverse the direction, and alternate each in 180
        # degree phase" -- beats 16 -> 8, `reverse`, `half` (every other head half a lap on),
        # and a higher lit speed cap (`lit_max`, a GUESS at what the motor follows; the 180
        # default held it to ~1.3x at 120 BPM).
        # 2026-11-06 ("crazier, definitely by starting with the swivels doing a big lightsaber
        # motion at first (both, then later the animation can do one at a time)"): `opening` =
        # the first lap, both heads swing together (and the Scorpion boosts); the half-lap
        # offset between them then eases in over the next lap. beats 8 -> 6.
        # 2026-12-27: swings all the way round and back, always lit, the two sides opposite ways. The full
        # turns went dark ~2.5 s a lap to snap back, so it opened dark and ignored the speed knob.
        # `opening` still boosts the Scorpion for the first cycle.
        "lightsabers": dict(block="spin", kind="pendulum", team="mirror", beats=6, swing_s=HOLD_SWING_HALF_S,
                            opening=1, pan=MAX_PAN_DEG, lean=78, nod=0, steady=True),
        # Audience: bright beams sweeping back and forth over that zone.
        "audience": dict(block="orbit", team="mirror", beats=16, az=0, pan=60, lean=65, nod=6),
        # Siren: low, swinging all the way round and back, lit both ways and never dark, flashing
        # between the colour and its opposite (2026-10-16: "keep flashing even when going to
        # the other way"; was a lit lap and a dark snap back in red / blue). SIREN_FLIPS.
        "siren": dict(block="spin", kind="pendulum", team="mirror", beats=12, swing_s=HOLD_SWING_HALF_S, pan=MAX_PAN_DEG,
                      lean=MAX_TILT_DEG, nod=0, steady=True),
        # Stars: straight up, each head on its own big slow swing left and right ("point the
        # swivels completely straight up and spin all the wave in circles left and right slowly,
        # and not the same as each other, both kinda doing their own thing but big slow swings
        # and straight up", 2026-10-18). `sway`: every head at its own rate (SWAY_RATE) and
        # phase (team "random"). beats 32 (~16 s a swing at 120 BPM) is a GUESS.
        "stars": dict(block="sway", team="random", beats=32, pan=200, lean=0),
        # Hollywood: searchlights in the sky, slow even though it's a Hold scene. The same
        # wander as before, but neighbours swing opposite ways ("alternate": every other head
        # left to right flips, so the two on each side cross and the halves still mirror), and
        # higher, 7-25 deg from straight up plus the small circle, was 10-50 ("make Hollywood
        # animations opposite of each other in some way, and also make it angle more upward",
        # 2026-10-17).
        # 2026-12-27: the speed knob sets how low they dip, not how fast ("Make hollywood speed control furthest
        # angle down instead of speed"): from as it was at Slow (about 30 from straight up) to 45, halfway down
        # to level, at Ultra. `lows` = the lean row for each speed; they always move at Slow's pace.
        "hollywood": dict(block="drift", team="alternate", beats=8, pan=(0, 150), lean=(16, 9),
                          lows=((16, 9), (18.5, 11.5), (20.5, 13.5), (23, 16)), pace="calm"),
        # The row scenes (2026-10-17). Shift: a quick mirrored sway, high; Layers: a slow
        # wander toward the audience; Normie: very slow, nearly straight up, like Fireworks.
        # 2026-10-18 ("We need more of our non-laser swivel scenes to use a lower elevation ...
        # big swings if they are in the right direction"): Shift swings like Rainbow but toward
        # and away from the audience, a big ~160 degree arc from over the crowd to over the band,
        # stopping 10 short of level; lit_max lets it be quick (a GUESS at what the motor takes).
        # 2026-10-31: a third the speed ("Shift moves the heads WAY TOO FAST, even at low
        # speed"; beats 6 -> 18), and the swing line drifts up to 20 degrees left and right,
        # the two sides mirrored, one full drift every 4 swings ("they should all point up to
        # 20 degrees left and right and keep moving in this rotation over time").
        "shift": dict(block="swing", team="mirror", beats=18, az=0, amp=88, lit_max=320.0,
                      side=20.0, side_swings=4.0),
        # Layers: low, just above the crowd's heads, fanning +/-50 either side, mirrored so the
        # beams cross mid-crowd; the lean holds still (steps=False).
        # 2026-12-27: points and stays, a fan unfolding from upright into each new place.
        "layers": dict(block="station", team="mirror", intro="fan", again=True, hold=(96, 64, 48, 32),
                       spots=((35, 82), (-40, 82), (0, 78), (75, 72))),
        # Normie: dark and straight up, like Dim ("Normie can have the swivel lights just off",
        # 2026-10-18).
        # 2026-12-27: lit, one place for the whole scene, reached by a swing that settles.
        "normie": dict(block="station", team="mirror", intro="settle", stay=True, hold=(64, 64, 64, 64),
                       spots=((40, 50),)),
        # Core (2026-10-18): a gentle mirrored sway over the band, like Shift but calmer.
        # 2026-10-18: a spiral -- 45 up, circles growing from 4 to 30 degrees over 4 turns, a
        # dark collapse, again; the sides turn opposite ways. 2026-11-06: it faces the audience
        # (az 0), not the band on the back wall (az 180).
        # 2026-12-27: points and stays. The spiral winds in to its first place; after that it moves in the dark.
        "core": dict(block="station", team="mirror", intro="spiral", again=False, hold=(48, 32, 24, 16),
                     spots=((0, 60), (45, 66), (-40, 60), (75, 50))),
        # Ghosts (2026-10-18; "Moire" until later that day): a slow Lissajous knot, low.
        "ghosts": dict(block="liss", team="mirror", beats=32, az=0, pan=40, lean=76, nod=12,
                      pace="calm"),
        # Radar: both heads turn the way the wedge does, at its rate, lit; at the end of the
        # travel one goes dark and jumps back while the other is still lit (block "sweep").
        "radar": dict(block="sweep", team="together", beats=8, pan=MAX_PAN_DEG, lean=78),
        # Jellyfish (2026-12-06; 2026-12-08 "spin full complete circles in a cooler way"): slow full
        # turns, a new lean each lap so the beams trace cones, not a flat disc. Ripple: a mirrored pendulum, one way then the other, like the ripples'
        # left / right turns.
        "jellyfish": dict(block="spin", kind="reset", team="mirror", sync=True, beats=40,
                          pan=MAX_PAN_DEG, lean=(60, 88), mode="vary", pace="calm"),
        "ripple": dict(block="ripple", team="together", az=0, pan=110, lean=65, lean_sweep=25),
        # The fixed row (Normal; "Dynamic" until 2026-10-17)
        # All: 45 up over the crowd, held still, each turned to where its own audience is (aim_of;
        # 2026-12-27, "just make them point towards wherever audience is defined"; was a touch inward).
        "all": dict(block="pose", team="together", pan=0, lean=45),
        # Dim: dark (role "dark") and straight up, like Off ("Dim should put lights staight up
        # how off does", 2026-10-14).
        "dim": _HOME,
        # (a cycle is one random spot to the next, half of a there-and-back)
        "strobe": dict(block="drift", team="mirror", beats=2, swing_s=tuple(s / 2.0 for s in HOLD_SWING_S),
                       pan=(0, 150), lean=(68, 20)),
        "off": _HOME,
    }
    # What each scene shows on its heads (user, 2026-10-13: "minimal and intentional", never
    # beam + laser + ring at once; aiming for about 20% laser, under 10% ring only, 20% ring,
    # the rest beam only). Unlisted: the beam alone.
    #   laser      beam + green laser; leans high (20-40) so the dots land above people
    #   ring       beam + ring; faces the audience
    #   ring_only  the ring alone, beam dark, toward the audience
    #   laser_ring lasers + ring, beam dark (Sparkle: "only lasers and maybe ring light on")
    #   laser_only the swivel lasers alone, beam dark (Ocean, 2026-12-05: "I don't actually like
    #              the scenes with lasers AND lights when they are alternating on and off" -- one
    #              or the other per scene, so Ocean is the lasers, Shift and Heartbeat the lights)
    #   dark       nothing at all (Dim: "disco ball lights should be off, and spinning circle
    #              should be off", 2026-10-14)
    HEAD_ROLE = {"ocean": "laser_only", "sparkle": "laser_ring", "stars": "laser",
                 "aurora": "ring_only", "dim": "dark",
                 "rainbow": "ring", "disco": "ring", "siren": "ring",
                 "audience": "ring", "stage": "ring", "strobe": "ring"}
    # Location scenes: the heads join the zone at full brightness -- every LED flat out
    # (Audience, Stage: "full blast white (ie all red/blue/green, not just white", 2026-10-14)
    # or the scene's own colour made full (Background).
    # Radar and Ghosts (2026-10-18, "the swivels spin but there is no light ... They should be on
    # at all times"): their scenes sit mostly dark, so the heads take the colour at full instead.
    # 2026-10-31, the same for the scenes whose paint left the heads under BEAM_CUT much of the
    # time ("keep the swivel lights on for a higher duty cycle ... okay with them turning off
    # like 25% of the time"; sim measured Everywhere 23%, Checkers 52%, Lightsabers 56%,
    # Subdivide 71%, Fireworks 75%, Split 78% lit). Only their moves' dark travel is left
    # (LIT_SHARE_MIN).
    HEAD_FULL = {"audience": "full", "stage": "full", "siren": "colour",
                 "radar": "colour", "ghosts": "colour",
                 "subdivide": "colour", "checkers": "colour", "everywhereallatonce": "colour",
                 "split": "colour", "fireworks": "colour", "lightsabers": "colour"}
    MAX_LEAN_DEG = 90.0         # the hard limit (level); Rainbow's arc goes all the way down
    # Moves that go dark while they travel fast: how long the beam takes to fade out (still
    # moving), the fast dark move, then a still dark wait so the motor -- which lags the
    # command -- has truly arrived before the light comes back ("hold for longer before
    # turning on the light. Its turning on when still moving", 2026-10-13).
    DARK_FADE_S = 0.25
    DARK_MOVE_S = {"spin": 1.0, "stroke": 0.7, "hop": 0.6}
    DARK_WAIT_S = 1.2
    # Disco Ball's own wait once the last head has arrived: none ("You can remove the wait time
    # on the disco ball light. I recommended 0.2 secs but seems good already without that",
    # 2026-10-17). It used DARK_WAIT_S until then. Back to 0.1 s 2026-10-18 ("actually need to
    # wait 0.1 second longer than we are currently").
    DISCO_WAIT_S = 0.1
    DISCO_SHOW_DEG = 25.0       # the nearer head's sweep while the farther one catches up (a guess)
    DISCO_SHOW_HZ = 1.2
    # A move that goes dark to travel stays lit at least this share of its cycle: the cycle
    # stretches (the dark fade/move/wait keep their length, so the motor still arrives before
    # the light comes back). "Im okay with them turning off like 25% of the time", 2026-10-31.
    LIT_SHARE_MIN = 0.75
    # Checkers' hop may spend less of its cycle lit (2026-12-05, "Checkers needs to move the
    # swivels more"): the 0.75 floor made the cycle at least 8.2 s whatever its beats said. The
    # still wait before the light returns is kept, so it never lights while moving.
    LIT_SHARE_HOP = 0.6
    LIT_MIN_S = 1.2             # stroke / hop: lit at least this long a cycle
    # The fastest a lit beam is asked to travel ("We dont want super fast movement with light
    # on"); a scene whose move would go faster at this tempo and speed is slowed to it.
    LIT_MAX_DEG_S = 180.0
    # ...raised at the top two speeds (2026-10-18), so Ultra is not held back to Fast's pace by
    # the cap: Chase 6.3 -> ~4.6 s a cycle at Ultra, Siren 5.8 -> ~3.2, Lightsabers 5.1 -> ~4.0.
    # What the motor really follows is a GUESS (as Lightsabers' 260 is).
    LIT_MAX_SPEED_MULT = (1.0, 1.0, 1.3, 1.8)       # Slow, Normal, Fast, Ultra
    SWAY_RATE = (0.75, 1.25)    # sway: each head's own speed, x the scene's (so they drift apart)
    DRIFT_CIRCLE = (12.0, 6.0)  # drift: the little circle (pan, tilt degrees) it rides on
    STROKE_PAN = 35.0           # ...half its width
    STROKE_LIFT = 15.0          # ...how far it curves up in the middle
    # Holding a scene button goes straight into the scene's own move -- no X ("When going to
    # hold scenes, they should NOT do the X, but instead go straight to their animation",
    # 2026-10-14). Waking from Auto Dim does the X: the heads glide lit into crossed beams at
    # ROLLOUT_X, bend on toward the audience at ROLLOUT_FWD, then ease into the scene's own
    # move ("I want the X when it comes out of autodim", 2026-10-14). Seconds per stage: into
    # the X, hold it, turn to the audience, ease into the scene. A held button for a scene
    # outside the Hold row does it too (2026-10-16). NO_X scenes skip it; a reset spin's first
    # lit lap waits until it is done. The tap chase's speed-up leaves NO_X alone too.
    ROLLOUT_STAGES = (0.8, 0.6, 2.0, 1.5)
    ROLLOUT_X = (125.0, 50.0)
    ROLLOUT_FWD = (30.0, 70.0)
    DIM_WAKE_S = 3.0            # a scene change this soon after Auto Dim lets go is its wake-up
    # Only a "fresh" un-dim gets the X: none in the 30 s before it. A single practice kick wakes
    # the stage, it re-dims, the next kick wakes it again -- that second X was annoying, so a
    # quick re-wake goes straight to the scene (2026-10-31). Held buttons are not affected.
    DIM_X_GAP_S = 30.0
    NO_X = {"strobe", "off", "hollywood"}
    # A held scene button: the heads stay lit at full brightness (the scene's colour turned all
    # the way up) the whole time it is held, whatever the move would do ("This is a big moment",
    # 2026-10-14). Lets go by itself after HELD_MAX_S in case the release never arrives.
    HELD_MAX_S = 60.0
    HELD_UNLIT = {"strobe", "off"}  # ...but these keep their own look (Strobe flashes)
    # Reset spins (a lit lap, a dark snap back): entering, the head goes dark straight to its
    # lap's start in ENTRY_GLIDE_S, and the clock is set so that lap starts ENTRY_S after the
    # scene does -- it used to glide slowly after the moving spin, then swing 360+ back to the
    # start ("Why doesnt it just go to the starting point quickly?", 2026-10-14).
    ENTRY_GLIDE_S = 1.0
    ENTRY_S = 1.8
    # Sparkle: the beam flicks on and off at random. Faded over BEAM_FADE_S; BEAM_FADE per scene.
    BEAM_TWINKLE = {}
    BEAM_FADE_S = 0.3
    BEAM_FADE = {"disco": 0.04, "heartbeat": 0.08}   # Heartbeat: crisp turns (see TURNS)
    # Disco: the beam dips nearly to black between hits and jumps up on each one.
    DISCO_FLOOR = 0.05
    FOLLOW_S = 0.3              # Split: how quickly a head turns after the wipe front
    # Everywhere: where the heads aim for each zone its scene lights (_everywhere_loc).
    AIM = {"left": (-90, 84), "right": (90, 84), "front": (0, 84), "back": (180, 80)}
    # Scenes whose heads show the white LED alone (any colour, at the scene's brightness).
    WHITE_LED = {"hollywood", "stars"}
    # Spin scenes light the head by its own turn, so the scene's dark moments don't blank it
    # (DmxOutput.head_hold). Siren paints them itself: the scene's colour and its opposite
    # (the hue Siren's own loop is on, SceneEngine._siren_hs), the two heads always opposite,
    # flipping this many times a beat by the speed knob, slow .. ultra ("Slow would be once
    # every beat, ultra would be 8x faster", 2026-10-16; then halved, "Sirens light flashing on
    # the swivels can be 1/2 the rate it currently is", 2026-10-17).
    SIREN_FLIPS = (0.5, 1, 2, 4)
    # The ring (ch11 pattern, ch12 spin speed). Patterns come in bands 10 wide (0-9 off): 10
    # white spin, 40 rainbow spin, 60/70/80 full R+G / G+B / R+B spinning, 120/130/140/150 a
    # growing green/red/blue/yellow ring, 180 blue+red spinning opposite ways. A single-step sweep
    # 2026-10-13 found no other colours (no pink, no cyan growing ring). Never 50/210/220 (the
    # user: no "Google" effects) nor 230+ (flashes everything).
    # Each ring scene does ONE of two things ("Any scene with circles going should either A)
    # change scenes between a few similar ones, to fit the colour of the light as much as
    # possible, or B) stay on a single circle scene, and just vary the speed. No need for combo
    # of both", 2026-10-14; table approved the same day). Scenes in neither: no ring.
    # A, RING_MATCH: the circle from the scene's family closest to the colour it paints the lead
    # head, kept for a whole turn before it may switch; speed follows the scene. Aura: the full
    # spins.
    RING_MATCH = {
        "aurora": {"red": 80, "magenta": 80, "green": 60, "yellow": 60, "blue": 70, "cyan": 70,
                   "white": 10},
    }
    # B, RING_BREATHE: one circle; its speed breathes fastest -> slowest -> fastest, a smooth
    # RING_BREATHE_S round trip (about 8 s each way) between RING_BREATHE_RANGE.
    # A number is the scene's one pattern. "single" / "pair" pick the pattern by colour instead
    # (the speed still breathes): "The circle lights dont seem to be in sync with the color of
    # the scene ... I saw red scene and green circle, which looks bad", 2026-10-31. Sparkle was
    # the growing green ring whatever its colour, Siren blue+red whatever its colour.
    #   single  the growing ring nearest the lead head's colour (RING_SINGLE); in-betweens go
    #           to the nearest single colour, never a two-colour spin (user's pick)
    #   pair    the two-colour spin holding the scene's main hue (RING_PAIR)
    RING_BREATHE = {"disco": 40, "rainbow": 40, "siren": "pair", "sparkle": "single",
                    "strobe": 10, "audience": 10, "stage": 10}
    RING_SINGLE = {"red": 130, "green": 120, "blue": 140, "yellow": 150, "white": 10}
    RING_PAIR = {"red": 80, "magenta": 80, "blue": 80, "green": 70, "cyan": 70, "yellow": 60,
                 "white": 10}
    RING_BREATHE_S = 16.0
    RING_BREATHE_RANGE = (30, 255)
    # The A scenes breathe too, gentler ("include some (maybe not as much) speed variation on
    # the circle lights", 2026-10-14): same cosine, a narrower band. ch12 below 70 all looks
    # the same speed (RING_FLAT_SPEED), so the band starts there.
    RING_BREATHE_SOFT = (70, 170)
    # A circle stays at least this long before the colour match may change it ("Make circle
    # lights last longer on a given scene before changing to another one", 2026-10-14).
    RING_HOLD_MIN_S = 8.0
    # Counter-spin: a circle with a twin that spins the other way swaps to it every
    # RING_TWIN_BEATS (4 bars; was 2 until "last longer", 2026-10-14), so it runs backwards
    # half the time ("I want it to be counter
    # spin for 1/2 the time ... Switch off every few bars", 2026-10-14). Only these have a twin:
    # R+G (20, 60) <-> 170, R+B 80 <-> B+R 180, rainbow 40 <-> colour-changing 200 (the
    # closest match -- check it by eye).
    RING_TWIN = {20: 170, 60: 170, 80: 180, 40: 200, 170: 60, 180: 80, 200: 40}
    RING_TWIN_BEATS = 16
    # ...except these, which keep their one circle and only vary its speed (Rainbow: "keep the
    # single rainbow circle animation and just change the speed", 2026-10-16).
    RING_NO_TWIN = {"rainbow"}
    RING_WHITE = 10
    RING_COLOUR = {"red": 130, "green": 120, "blue": 140, "yellow": 150,
                   "cyan": 70, "magenta": 80, "white": RING_WHITE}
    # The ring keeps a colour for a whole turn before it may switch ("only switches to another
    # colour after making a complete rotation"). Timed by the user on the growing green ring,
    # 4 turns each (2026-10-14): ch12 30 -> 3.55 s a turn, 70 looked the same, 200 -> 1.15 s.
    # So the dial is flat up to RING_FLAT_SPEED, then turns/s rise in a line through the 200
    # point (255 is a guess off that line, ~0.9 s). See _ring_turn_s.
    RING_TURN_S = 3.55
    RING_FLAT_SPEED = 70
    RING_TURN_FAST = (200, 1.15)
    # ...but a colour switched after one timed turn cut it short: the user asked for "1/4 more
    # time", then "0.2 seconds less" (4.2 s at 30), watching the green -> red -> blue ->
    # yellow cycle (2026-10-14). A new pattern seems to take a moment to get going, so a
    # whole turn on the head is this much longer.
    # Then "0.1 more second" shorter (4.1 s at 30), same day.
    RING_TURN_HOLD = 1.155
    # Spin speed follows the scene: RING_SPEED_BASE x pace x tempo/120 x (0.5 + 0.8 x how lit
    # the head is), within RING_SPEED_RANGE, eased over RING_SPEED_EASE_S.
    RING_SPEED_BASE = 30.0
    RING_SPEED_RANGE = (10, 150)
    RING_SPEED_EASE_S = 1.0
    # How each scene plays the green laser, head by head. Unlisted scenes: off.
    #   follow    a head's laser is on while the scene lights that head's own beam
    #   twinkle   each head flicks on and off at random, on about LASER_TWINKLE_ON of the time
    #   blip      both on for the first LASER_BLIP of every step
    #   pingpong  one side per step, swapping
    #   together  both on one step, off the next
    #   solid     both on (never turns off)
    #   hit       on for LASER_MIN_S from each of the scene's beat hits (Fireworks)
    #   recolor   a flash each time the scene gives that head a new colour (Disco)
    # A step is SPEED_BEATS / LASER_STEP_DIV beats, so the speed knob scales it like the scenes.
    # Only HEAD_ROLE "laser" scenes play one (2026-10-13), plus Sparkle and Shift.
    #   top       on while the head points within LASER_TOP_DEG of straight up (Shift)
    # Heartbeat and Shift lost theirs 2026-12-05 (their swivels are lights only now: the beam
    # used to go dark while the laser played). The patterns "blip" and "top" are kept in _laser.
    LASER_PATTERNS = {"ocean": "pingpong", "stars": "solid", "sparkle": "solid"}
    # Shift's lasers: only through the top of the swing, never toward the band or the crowd
    # ("turn lasers on only in the 160 degree swing, in the middle (when facing upward, not
    # toward band or audience)", 2026-10-31). Judged on the head's final tilt, so a glide, the
    # rollout X or a hand can't carry a lit laser down.
    LASER_TOP_DEG = 30.0
    LASER_TWINKLE_ON = {}
    # Scenes whose lasers swell and fade, the two sides of each mirrored pair taking turns being
    # the brighter, on two slow sines that never line up ("vary the brightness of the lasers over
    # time, make all of the heads kind of randomly or quasi-randomly alternate which is
    # brighter", 2026-10-17): (floor 0..1, period 1, period 2 in beats). See _laser_wave.
    # Floor 0 (was 0.35) so each side swells all the way out and back (2026-10-17).
    LASER_WAVE = {"sparkle": (0.0, 12.0, 19.4)}
    LASER_BLIP = {"heartbeat": 0.3}
    # Scenes whose swivels take clean turns, light then laser, every head (and the DMX
    # Background) on one shared step clock: (light ends, laser starts, laser ends) as fractions
    # of the step; the gaps between are dark. Heartbeat's light used to show whenever its laser
    # was off, following its bulb's own randomly dealt flash, so it stayed on far longer than the
    # laser and out of step with it ("we need to end the lights a little sooner, and start them
    # later ... they seem spoaradic", 2026-10-17). Then the step itself was the laser patterns'
    # (SPEED_BEATS / LASER_STEP_DIV, Med 2 beats) while the bulbs flash every
    # HEARTBEAT_STRIDE_BEATS (Med 4), so the turns ran twice per flash ("Lasers and light is not
    # completely happening in sync and opposite (on heartbeat for example)", 2026-10-18). Now
    # TURN_STEP_BEATS puts the step on the bulbs' own flash clock, and the light turn opens on the
    # flash with the laser in the other half. The fractions are a GUESS; tune by eye.
    TURNS = {"heartbeat": (0.45, 0.55, 0.95)}
    TURN_STEP_BEATS = {"heartbeat": "HEARTBEAT_STRIDE_BEATS"}   # a SceneEngine constant (defined later)
    LASER_BLIP_DEFAULT = 0.15
    LASER_STEP_DIV = 2.0
    LASER_FOLLOW_V = 0.25       # a head's beam counts as lit above this (0-1 of full)
    # (Stars' laser followed its light's twinkle until 2026-10-16: "Lets keep the laser on the
    # whole time" -- solid now, so its swivels are lasers only.)
    LASER_FOLLOW_AT = {}
    LASER_RECOLOR_MIN = 90      # a smaller change (0-255, summed RGB) is a fade, not a flip
    LASER_RECOLOR_S = 1.0       # Disco's flash ("leave it on for more time", 2026-10-13)
    # The laser fades in and out over LASER_FADE_S (the channel is dimmable; "it looks very
    # binary", 2026-10-13); 0 = instant. A held button comes in over LASER_HELD_FADE_S.
    # 0.3 s still read as on/off; 1.0 s from "long on off swell", 2026-10-17 (a guess, tune by eye).
    LASER_FADE_S = 1.0
    LASER_FADE = {"heartbeat": 0.1}
    LASER_HELD_FADE_S = 0.1
    # A soft floor on how briefly the laser shows: once on, these patterns keep it on at least
    # this long so a flicker doesn't read as a glitch.
    LASER_MIN_S = 0.5
    LASER_SOFT_MIN = {"twinkle", "follow", "pingpong", "together"}
    # (Auto Laser, the switch that added lasers to Chase now and then, was removed: "Remove
    # auto laser. Not needed. Holding laser is good!", 2026-10-14.)
    # (Beat Light used to blip both swivels' lasers for 0.15 s on every flash in the Crazy
    # scenes, wherever the heads pointed -- removed 2026-10-31: it fired off the beat clock, not
    # a real kick, and shone in people's eyes; "I'd like to remove this entirely, if its not
    # sophisticated enough". The heads take no part in Beat Light now.)
    # Holding a head's dot on the map: a spotlight. That head glides to the saved Stage spot
    # in the scene's colour at full brightness, laser off, over HAND_IN_S, and back into the
    # dance over HAND_OUT_S when let go. A singer on a mic light that uses the head still wins
    # (the mic override). It used to glide straight up and laser, in every scene ("when on All
    # and I hold down on a swivel, it turns on the laser", 2026-10-17; the user picked the
    # spotlight).
    HAND_IN_S = 0.6
    HAND_OUT_S = 1.5
    # Holding the LASER button: the swivels keep dancing, but every lean away from straight up
    # is scaled by LASER_LIFT, so the whole move rides higher -- the shape squeezed upward, not
    # cut off at a line ("the swivels aim up more and continue their animation otherwise,
    # ideally in a "continuous" way, not just cutting off ability to go low", 2026-10-18).
    # Eases in over LASER_LIFT_IN_S and back over LASER_LIFT_OUT_S. 0.5 is a GUESS.
    LASER_LIFT = 0.5
    LASER_LIFT_IN_S = 0.5
    LASER_LIFT_OUT_S = 1.0
    # Holding the playing scene (the tap chase): the heads keep the scene's own move, its
    # lasers and its light, only faster ("on hold, no need for the swivels to do anything
    # different, they can just do their usual scene animation, but 1.5-2x faster if possible",
    # 2026-10-25). It replaced the frenzy (big mirrored loops / pointing straight up and
    # swinging, lasers ping-ponging). HOLD_SPEED_MULT is a GUESS inside that range; the lit
    # speed cap is raised by the same factor, or it would take the speed-up straight back on a
    # fast scene. The motor still caps the real speed. Eases in and out over HOLD_IN_S/OUT_S.
    HOLD_SPEED_MULT = 1.75
    HOLD_IN_S = 0.4
    HOLD_OUT_S = 1.5
    # A held laser button lets go by itself after this long, in case the release never arrives
    # (iPad asleep, wifi dropped mid-hold).
    LASER_HOLD_MAX_S = 30.0

    def __init__(self, engine):
        self.engine = engine
        self.scene = None
        self.spec = self._HOME
        self.phase = 0.0            # move cycles; never reset, so a scene change cannot jump
        self.pos = {}               # head start -> (pan_deg, tilt_deg) last written
        self.glide_from = {}        # head start -> position the current glide started at
        self.glide_t0 = 0.0
        self._stroke_c = {}         # Everywhere: stroke cycle -> the zone centre it sweeps
        self._cycle_s = 8.0         # seconds one move cycle takes right now (see _tick)
        self._lit_from = {}         # reset spin: head start -> first lap it may light (scene entry)
        self._ring = None           # (ring pattern, monotonic time it came on), every head
        self._ring_spd = None       # the rings' eased spin speed, every head
        self._rip_last = {}         # head start -> last (pan, lean) of Ripple's sweep
        self._follow = {}           # head start -> eased lean toward Split's wipe front
        self._rollout = None        # (scene, monotonic start, {start: pose it began from})
        self.held = None            # (scene, monotonic time) while its button is held down
        self._x_out = set()         # the heads skipping the X that runs now (see _x_sits_out)
        self._x_want = None         # (scene, monotonic time): a held button asked for the X
        self._entry = False         # a reset spin was just entered: set its clock (see ENTRY_S)
        self.beam = {}              # head start -> 0..1 the beam's dimmer, as last written
        # what colour the swivels are on, see _colour_tick
        self._colour = self._staged = self._colour_cyc = None
        self._colour_beat, self._colour_open = 0.0, -1e9
        self._station0 = 0.0        # the phase a station scene began at
        self._low = None            # Hollywood's lean row now, easing to its speed's (`lows`)
        self._aim = 0.0             # aim_offset_deg this tick: the real audience vs scene pan 0 (see aim_of)
        self._aim_most = 0.0        # the furthest any head's aim is from pan 0
        self._beam_tw = {}          # head start -> (on, monotonic time to re-roll) for Sparkle
        self.laser_held_t = None     # the green laser button: monotonic time it went down
        self.beats = 0.0            # beats since start (the surge's slow swell)
        self.laser_on = False        # what the laser is showing now (for the UI)
        self.laser_starts = set()    # ...and on which heads (for the map's green glow)
        self._laser_lv = {}          # head start -> 0..1 the laser's eased level
        self._amki_gate = 0.0        # 0..1 the AMKI's lasers, eased toward "swivel lasers on"
        self._amki_ph = 0.0          # cycles of its red/red/green breathing (see _tick_amki)
        self._amki_scene = None      # the scene its motor breathing started with...
        self._amki_t0 = 0.0          # ...and when (monotonic)
        self._scorp_cols = {}        # Scorpion start -> its colour now (SCORP_COLOUR key)...
        self._scorp_wants = {}       # ...the vote's pick and since when (monotonic)
        self._scorp_picks = {}       # Scorpion start -> (vote pick, lit share), every 0.2 s
        self._scorp_vote_t = -1e9
        # Pointing > Lasers (2026-11-05): per-laser up/down limits, -100..100, settings key
        # scorp_limits {"<start>": [highest, lowest]}; every movement runs between them. While
        # the page sends scorp_point {"laser", "limit"} (keepalive, SCORP_POINT_ALIVE_S) that
        # laser holds at the limit being set and the rest keep playing the scene.
        self.scorp_limits = {}
        self.scorp_point = None
        self.scorp_point_t = 0.0
        self._scorp_save_at = None
        self._scorp_vote_t = 0.0     # monotonic time of the last vote
        self.scorp_lit = set()       # Scorpion starts whose laser is on now (Map's green ring)
        self._twinkle = {}           # head start -> (on, monotonic time to re-roll)
        self._recolor = {}           # head start -> (last scene colour, monotonic time it flipped)
        self._laser_t = {}           # head start -> monotonic time its laser last came on
        self._hand_w = {}            # head start -> 0..1 how far into "held on the map" (up)
        self._lift_w = 0.0           # 0..1 how far into the LASER button's lift (LASER_LIFT)
        self._hold_w = 0.0           # 0..1 how far into the tap chase's speed-up
        self._warned = False        # logged a failed tick once already
        # Ring audition (POST /heads {"ring_try": N, "ring_speed_try": N}, never saved): while
        # set, every head shows ring pattern N (ch11) at spin speed N (ch12) in every scene, so
        # the user can judge patterns through the rig itself -- never a second raw DMX sender
        # (a leftover one fought the rig and strobed the head, 2026-10-13).
        self.ring_try = None
        self.ring_speed_try = None
        # Pose audition (POST /heads {"pose_try": [pan, tilt]}, null clears, never saved): every
        # head lit and held at that pan/tilt in the scene frame (pan 0 = the audience, + =
        # clockwise; tilt = lean from straight up), to check by eye which way is which.
        self.pose_try = None
        # Scorpion audition (POST /heads {"scorp_try": {"pattern": 1..32, "colour": .., "zoom":
        # .., ...}}, null clears, never saved): every Scorpion holds exactly those raw channel
        # values (SCORP_CH names; missing = 0, pan/tilt 64 = middle) in every scene; "up" /
        # "side" (-100..100, SCORP_AIM_DMX) aim it instead of raw tilt / pan, so the user can page the 32
        # shapes and find the aim by eye with Claude in the terminal (2026-11-05).
        self.scorp_try = None
        # Ring cycle audition (POST /heads {"ring_cycle": [120, 130, ...]}, null clears): the
        # patterns one whole turn each, back to back, at ring_speed_try (default 30).
        self.ring_cycle = None
        self._cycle_t0 = None
        # Pointing (Admin -> Pointing, the DISCO button, mic lights): saved spots, per head, in
        # the head's real frame (the pan/tilt it is sent, aim included) so what was aimed is
        # what comes back. {spot: {"<start>": [pan, tilt]}}; settings key head_spots.
        self.spots = {}
        self.point_preview = None   # spot every head shows while the Pointing page is open
        self.point_edit = None      # head start being aimed (the others dim white)
        self.point_stat = False     # Pointing is on its Stationary tab (ticked lights show white)
        self.point_seen_t = 0.0     # the page's last keepalive
        self.disco = False          # the DISCO button: every head on its Disco Ball spot
        self.disco_off = set()      # head starts that SKIP the Disco switch (Pointing); settings head_disco_off
        self.upside_down = set()    # head starts hung upside down (Pointing, per swivel); settings head_upside_down
        self._ov_w = {}             # head start -> 0..1 how far into its pointing override
        self._ov_pos = {}           # head start -> (pan, tilt) the override is at (slewed)
        self._ov_tgt = {}           # head start -> its last override target (to glide out from)
        self._ov_dist = {}          # head start -> degrees left to its Disco Ball spot (arrive together)
        self._ov_show = {}          # head start -> (pan, tilt) offset of the Disco trip's little sweep
        self._ov_now = set()        # heads overridden this tick (ring/laser hard off)
        self._disco_arr = {}        # head start -> monotonic time it reached its Disco Ball spot
        self._disco_show = False    # Disco Ball revealed: every head there and settled
        self._mic_on = {}           # mic slot -> monotonic time it went live
        self._mic_slot = {}         # head start -> the mic slot whose spot it shows
        self._spots_save_at = None  # monotonic time to write head_spots (debounced)
        self.follow = FollowSpot(self)   # Follow spot: swivels that follow a tagged person (see FollowSpot)
        self._thread = threading.Thread(target=self._loop, name="head-motion", daemon=True)
        self._thread.start()

    @staticmethod
    def _ease(u):
        u = max(0.0, min(1.0, u))
        return u * u * (3.0 - 2.0 * u)

    @staticmethod
    def _approach(w, on, dt, in_s, out_s):
        """Step a 0..1 blend weight toward 1 (on) or 0 over in_s / out_s seconds."""
        if on:
            return min(1.0, w + dt / in_s)
        return max(0.0, w - dt / out_s)

    @staticmethod
    def _rng(*key):
        """A random source fixed by `key`: the same waypoint every time it is asked for, so the
        moves need no memory of what they drew."""
        return random.Random("|".join(str(k) for k in key))

    @staticmethod
    def _catmull(p0, p1, p2, p3, u):
        u2, u3 = u * u, u * u * u
        return tuple(0.5 * (2 * b + (c - a) * u + (2 * a - 5 * b + 4 * c - d) * u2
                            + (3 * b - a - 3 * c + d) * u3)
                     for a, b, c, d in zip(p0, p1, p2, p3))

    def _order(self, dmx):
        """Head starts left to right across the map (an unplaced head after, by address)."""
        eng = self.engine
        lm = list(getattr(eng, "light_map", None) or [])

        def key(s):
            a = "dmx:%d" % s
            if a in lm:
                try:
                    col, row = eng._cell(lm.index(a))
                    return (0, col, row, s)
                except Exception:
                    pass
            return (1, 0, 0, s)
        return sorted(dmx.head_starts, key=key)

    def _team(self, dmx):
        """{start: (k, n, side, d)}: k = place left to right, side = +1 on the left half and -1
        on the right (an odd middle head counts as left), d = place from the centre out (0 =
        innermost), so a head and its mirror partner share d."""
        order = self._order(dmx)
        n = len(order)
        out = {}
        for k, s in enumerate(order):
            left = k < (n + 1) // 2
            d = ((n + 1) // 2 - 1 - k) if left else (k - (n + 1) // 2)
            out[s] = (k, n, 1 if left else -1, d)
        return out

    def _sides(self, dmx):
        """{head start: +1 / -1}: left half / right half of the map."""
        return {s: t[2] for s, t in self._team(dmx).items()}

    def _sign_lag(self, spec, k, n, side, d):
        """How one head plays the scene's move: (pan sign, phase lag in cycles, random key).
        Heads with the same key share their random waypoints before the sign is applied."""
        team = spec.get("team", "together")
        lag = float(spec.get("lag", 0.0))
        if team == "mirror":
            return side, lag * d, ("m", d)
        if team == "alternate":
            return (1 if k % 2 == 0 else -1), 0.0, ("a",)
        if team == "ripple":
            return 1, lag * k, ("r", k)
        if team == "random":
            return 1, (k * 0.618) % 1.0, ("x", k)
        return 1, 0.0, ("t",)

    def _pace(self, name):
        groups = SceneEngine.SCENE_GROUPS
        if "pace" in self.HEAD_MOVES.get(name, {}):
            fam = self.HEAD_MOVES[name]["pace"]
        elif name in SceneEngine.HOLD_SCENES:
            fam = "hold"
        elif name in groups["CRAZY"]:
            fam = "crazy"
        else:
            fam = "calm"
        speed = max(0, min(3, self.engine.scene_speeds.get(name, 1)))
        if "lows" in self.HEAD_MOVES.get(name, {}):
            speed = 0                   # the knob sets the lean instead
        return self.PACE[fam][speed]

    def _rgb(self, start):
        """(r, g, b) the scene paints this head's beam ((0, 0, 0) off or not on the map)."""
        eng = self.engine
        try:
            d = eng.virtual._lights[eng.light_map.index("dmx:%d" % start)]
        except (ValueError, IndexError, AttributeError):
            return (0, 0, 0)
        return (d["r"], d["g"], d["b"]) if d["on"] else (0, 0, 0)

    def _colour_tick(self, dmx, name, now, lc, wheels):
        """The colour the swivels show this tick, and dmx.wheel_slots for the Color-Wheel ones (`wheels`: those
        lit in this scene). A wheel can't glide between colours, so a drifting stage colour is taken up only at
        a good moment, at most every COLOUR_BEATS: when a move ends its cycle or a beam is dark anyway (a still
        scene: on a bar). A new scene, or a colour somebody picks, is taken at once."""
        eng = self.engine
        staged = getattr(eng, "staged_color", None)
        if staged != self._staged:
            if self._staged is not None:
                self._colour_open = now + self.SPLIT_PICK_S
            self._staged = staged
        picked = now < self._colour_open
        block = self.spec["block"]
        if "beats" in self.spec or (block == "station" and not self.spec.get("stay")):      # a swing is at its far end a quarter cycle in; the rest end on the whole one
            cyc = math.floor(self.phase + (0.25 if block in ("orbit", "swing", "sway") else 0.0))
        else:
            cyc = math.floor(self.beats / 4.0)
        edge, self._colour_cyc = cyc != self._colour_cyc, cyc
        if not wheels or not lc:
            dmx.wheel_slots = {}
            self._colour = None
            return lc
        mixed = name in self.MIXED_SCENES
        due = self.beats - self._colour_beat >= (self.MIXED_BEATS if mixed else self.COLOUR_BEATS)
        dark = any(self.beam.get(s, 1.0) <= 0.0 or s in dmx._head_cut for s in wheels)
        if not (self._colour is None or picked or now - self.glide_t0 < self.SPLIT_PICK_S or (due and (edge or dark))):
            return self._colour
        self._colour_beat = self.beats
        self._colour = col = tuple(int(c) for c in (staged if picked and staged else lc))
        if name in self.SPLIT_SCENES:
            v = DmxOutput.wheel_split_for(*col, order=self.SPLIT_SCENES[name])
            dmx.wheel_slots = {s: v for s in wheels}
        elif name == "checkers":        # white or the colour, by _checker_tint
            dmx.wheel_slots = {}
        else:
            dmx.wheel_slots = {s: DmxOutput.wheel_colour_dmx(*(dmx._head_last.get(s, col) if mixed else col),
                                                             now=dmx.wheel_slots.get(s)) for s in wheels}
        return col

    def _match_tints(self, dmx, name, col, wheels, team):
        """{RGB swivel: colour} so they show what the Color-Wheel swivels can: the same whole colour, or one half
        each of a half-and-half beam. Empty in the scenes made of many colours (MIXED_SCENES)."""
        if not wheels or name in self.MIXED_SCENES or name in ("checkers", "siren"):
            return {}
        v = dmx.wheel_slots.get(wheels[0])
        cols = [c for sl, *c in DmxOutput.WHEEL_SPLITS if sl == v]
        if cols:
            if colorsys.rgb_to_hsv(*(c / 255.0 for c in col))[1] < DmxOutput.WHEEL_WHITE_SAT:
                return {}               # a white stage: they can be white, which no split has
            cols = cols[0]
        else:
            cols = [c for sl, c in DmxOutput.WHEEL_SLOTS if sl == v]
        rgb = sorted((s for s in team if not dmx.is_wheel(s)), key=lambda s: team[s][0])
        return {s: cols[i % len(cols)] for i, s in enumerate(rgb)} if cols else {}

    def _sitting_out(self, dmx, name, team):
        """The heads that stay dark in scene `name`: the Color-Wheel ones in WHEEL_OFF, as long as the lasers
        are there to carry it; in Disco Ball, those not ticked for it."""
        if name == "discoball":
            return {s for s in team if s in self.disco_off}
        if name not in self.WHEEL_OFF or not dmx.lasers_on:
            return set()
        lm = getattr(self.engine, "light_map", None) or ()
        wheels = {s for s in team if dmx.is_wheel(s)}
        return wheels if any("dmx:%d" % s in lm for s in set(team) - wheels) else set()

    def _checker_tint(self, k, colour):
        """Checkers: head `k` is white or the stage colour, its neighbours the other, trading on every hop.
        The trade lands as the dark move starts, so it is never seen changing."""
        hop = int(math.floor(self.phase + 1.0 - self._lit_share("hop")))
        if (k + hop) % 2 or not colour or max(colour) <= 0:
            return (255, 255, 255)
        return tuple(int(v) for v in colour)

    def _lit(self, start):
        """0..1: how bright the scene paints this head's own beam (0 when it isn't on the map)."""
        eng = self.engine
        try:
            d = eng.virtual._lights[eng.light_map.index("dmx:%d" % start)]
        except (ValueError, IndexError, AttributeError):
            return 0.0
        return max(d["r"], d["g"], d["b"]) / 255.0 if d["on"] else 0.0

    def _x_sits_out(self, dmx, name):
        """The heads that skip the wake-up X into scene `name`: their beam stays dark in it (Dim; the lasers' scenes;
        Aurora's rings), so they go straight to the scene's own move ("they should not do X when going to a scene with
        no swivels anyway. Just skip and do the regular animation", 2026-12-31). Held buttons too."""
        team = {s: t for s, t in self._team(dmx).items() if dmx.head_is_on(s)}
        role = self.HEAD_ROLE.get(name, "light")
        if role == "dark":
            return set(team), team
        out = self._sitting_out(dmx, name, team)
        if role == "ring_only" or (name in self.WHEEL_OFF and dmx.lasers_on):
            out = out | {s for s in team if not dmx.is_wheel(s)}
        return out, team

    def _scene_changed(self, name, now, dmx):
        _exit = getattr(self.engine, "_dim_exit_mono", -1e9)
        woke = (self.scene in SceneEngine.WAKE_SCENES
                and now - _exit < self.DIM_WAKE_S
                and _exit - getattr(self.engine, "_dim_exit_prev_mono", -1e9) >= self.DIM_X_GAP_S)
        # A held button for a normal (not Hold-row) scene does the X too (2026-10-16: "Im still
        # not seeing the X happen when all scenes (except Hold Scenes) are held down").
        # rollout() runs just before the switch, so its mark is recent.
        xw = self._x_want
        self._x_want = None
        if xw is not None and xw[0] == name and now - xw[1] < self.DIM_WAKE_S:
            woke = True
        self.scene = name
        self.__dict__["_range_cache"] = {}      # limited heads measure the new move afresh
        self.spec = self.HEAD_MOVES.get(name, self._HOME)
        self.glide_from = dict(self.pos)
        self.glide_t0 = now
        self._stroke_c = {}
        self._lit_from = {}
        if self.held is not None and self.held[0] != name:
            self.held = None            # let go: the scene changed back
        self._entry = self.spec.get("block") == "spin" and self.spec.get("kind") == "reset"
        if "swing_s" in self.spec and self.spec.get("kind") == "pendulum":
            self.phase = math.floor(self.phase) + 0.25      # mid-swing, facing the audience, at full speed
        if self.spec.get("block") == "station":
            self.phase = self._station0 = float(math.floor(self.phase) + 1)
        self._rollout = None
        if woke and name not in self.NO_X:
            self._x_out, team = self._x_sits_out(dmx, name)
            if set(team) - self._x_out:
                self._rollout = (name, now, dict(self.pos))

    def rollout(self, name):
        """A scene button was held: keep the heads lit at full while it is held. A Hold-row
        scene goes straight into its own move; any other scene opens with the X."""
        now = time.monotonic()
        self.held = (name, now)
        if name not in SceneEngine.HOLD_SCENES and name not in self.NO_X:
            self._x_want = (name, now)

    def _rollout_pose(self, start, side, now):
        """(pose, weight, lit) of the Auto Dim wake-up X for one head, or None when none is
        running. Weight 1 = the rollout owns the head, easing to 0 as the scene's move takes
        over; lit: the beam is on (through the X, its hold and the turn to the audience)."""
        ro = self._rollout
        if ro is None or ro[0] != self.scene or start in self._x_out:
            return None
        u = now - ro[1]
        a, h, b, e = self.ROLLOUT_STAGES
        if u >= a + h + b + e:
            self._rollout = None
            return None
        x = (self.ROLLOUT_X[0] * side + self.aim_of(start), self.ROLLOUT_X[1])
        fwd = (self.ROLLOUT_FWD[0] * side + self.aim_of(start), self.ROLLOUT_FWD[1])
        p0 = ro[2].get(start, (0.0, 0.0))

        def mix(p, q, f):
            f = self._ease(f)
            return p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f
        if u < a:
            return mix(p0, x, u / a), 1.0, True
        if u < a + h:
            return x, 1.0, True
        if u < a + h + b:
            return mix(x, fwd, (u - a - h) / b), 1.0, True
        # easing into a reset spin, the head heads dark for its lap's start (lit, it would be
        # a lit jerk across the stage)
        reset = self.spec.get("block") == "spin" and self.spec.get("kind") == "reset"
        return fwd, 1.0 - self._ease((u - a - h - b) / e), not reset

    def _twinkle_beam(self, start, now, beat_s):
        """Sparkle: 0 or 1, re-rolled at random every half to two beats."""
        on, until = self._beam_tw.get(start, (True, 0.0))
        if now >= until:
            on = random.random() < self.BEAM_TWINKLE[self.scene]
            until = now + random.uniform(0.5, 2.0) * beat_s
            self._beam_tw[start] = (on, until)
        return 1.0 if on else 0.0

    # ── Pointing ──────────────────────────────────────────────────────────────────────
    # Left limit / Right limit (2026-11-24, "Calibrate swivels max left and right too, so it
    # doesnt point at the wall if its up against one"): two more Pointing targets, saved like the
    # spots, but only their pan is used -- the edges of the pan a scene's move may use on that head
    # (see _limits_of / _squeeze). A finger LEFT on the pad raises pan (PT_PAN_SIGN -1), so the
    # left limit is the top of the range.
    LIMIT_SPOTS = ("limit_l", "limit_r", "limit_f", "limit_b")
    # limit_f / limit_b (2026-12-11): the same idea for the lean. Only the TILT of the saved spot is used:
    # how low the beam may go toward the audience (limit_f) and toward the band (limit_b). They protect
    # people's eyes, so they go by where the beam really points, whichever way the head is turned, blended
    # smoothly round the circle, and no scene may break them (see _guard). Until 2026-12-27 limit_f capped a
    # positive lean and limit_b a negative one, so a head turned round used the wrong one.
    # limit_l / limit_r are the room's edges: these scenes, whole turns by design, ignore them.
    FULL_TURN_SCENES = frozenset(("siren", "lightsabers", "radar", "jellyfish", "disco"))
    LIMIT_MIN_W = 10.0          # a squeeze target narrower than this: use the whole limited range
    SPOTS = ("audience", "stage", "mic1", "mic2", "mic3", "mic4", "disco") + LIMIT_SPOTS
    SPOT_SCENES = ("audience", "stage")     # sway round their saved spot
    POINT_ALIVE_S = 10.0        # the Pointing page went quiet this long: heads back to the scene
    POINT_DIM = 0.3             # the heads not being aimed: dim white (over DmxOutput.BEAM_CUT)
    OV_IN_S, OV_OUT_S = 0.6, 1.5
    OV_SLEW_DEG_S = 180.0       # how fast an override moves between spots (the lit speed cap)
    SPOT_SAVE_S = 1.0           # write head_spots this long after the last change (SD card)

    def spot(self, name, start, side=1):
        """(pan, tilt) of head `start` on spot `name`, real frame: the saved angle, or where the
        rig pointed before anything was saved (a mic: the Audience centre; Disco: straight up)."""
        v = (self.spots.get(name) or {}).get(str(start))
        if v:
            return float(v[0]), float(v[1])
        return self._spot_default(name, side, start)

    def aim_of(self, start):
        """The pan that faces head `start` at the audience, which is pan 0 of every scene: its saved Audience spot;
        else the middle of its Left / Right limits, which are the room's edges; else the usual angle (_aim).
        Per head since 2026-12-27: each base stands a little differently, and one angle for all of them had the
        wake-up X and every scene pointing off to one side."""
        v = (self.spots.get("audience") or {}).get(str(start))
        if v:
            pan = float(v[0])
            if float(v[1]) < 0.0:       # leaning past upright: the beam faces the other way
                pan += 180.0 if pan <= 0.0 else -180.0
            return pan
        if all((self.spots.get(k) or {}).get(str(start)) for k in ("limit_l", "limit_r")):
            return sum(self._limits_of(start)) / 2.0
        return self._aim

    def _limits_of(self, start):
        """(lo, hi) pan degrees, real frame, that scene moves may use on head `start`, or None
        when it has no limit. One side unset: that side is the travel end."""
        lt = (self.spots.get("limit_l") or {}).get(str(start))
        rt = (self.spots.get("limit_r") or {}).get(str(start))
        if not lt and not rt:
            return None
        hi = float(lt[0]) if lt else self.MAX_PAN_DEG
        lo = float(rt[0]) if rt else -self.MAX_PAN_DEG
        return (lo, hi) if lo <= hi else (hi, lo)       # set the wrong way round: swapped

    def _tilt_limits_of(self, start):
        """(-back, front): the lowest lean on head `start` toward the band and toward the audience, or None when
        neither the Front nor the Back limit is set. One side unset: that side is the full lean."""
        f = (self.spots.get("limit_f") or {}).get(str(start))
        b = (self.spots.get("limit_b") or {}).get(str(start))
        if not f and not b:
            return None
        hi = max(0.0, float(f[1])) if f else self.MAX_LEAN_DEG
        lo = min(0.0, float(b[1])) if b else -self.MAX_LEAN_DEG
        return (lo, hi)

    def _guard(self, start, pan, tilt, span=None):
        """The lean `tilt` kept off people's eyes for a beam at (pan, tilt), real frame. The lowest it may
        go is the Front limit facing the audience, the Back limit facing the band, and a smooth blend of
        the two in between. `span` = the (least, most) lean the scene uses: a move that would go too low
        is then fitted under the limit, keeping some of its nod, instead of lying flat against it."""
        lim = self._tilt_limits_of(start)
        if lim is None:
            return tilt
        face = math.cos(math.radians(pan - self.aim_of(start)))
        if tilt < 0.0:
            face = -face                    # leaning past upright: the beam is on the other side
        low = -lim[0] + (lim[1] + lim[0]) * (1.0 + face) / 2.0
        a = abs(tilt)
        if span is not None and span[1] > low:
            lo, hi = span
            to = min(lo, low - min(hi - lo, 0.25 * low))
            a = to + (a - lo) * (low - to) / max(1e-6, hi - lo) if hi - lo > 1e-6 else low
        return math.copysign(max(0.0, min(a, low)), tilt)

    @classmethod
    def _squeeze(cls, a, b, lo, hi):
        """pan -> pan: a scene sweeping [a, b] fitted inside the limits [lo, hi]. Inside already:
        unchanged, though still held at the limits (Everywhere's next zone or Checkers' next hop can
        wander past what was measured). Otherwise scaled (same timing, smaller swing) onto the part of [a, b] that is
        inside, so it still reaches the limit it crossed; a scene mostly outside uses the whole
        [lo, hi]. Always clamped to [lo, hi] at the end."""
        def clamp(p):
            return max(lo, min(hi, p))
        if a >= lo and b <= hi:
            return clamp
        t0, t1 = max(a, lo), min(b, hi)
        if t1 - t0 < cls.LIMIT_MIN_W:
            t0, t1 = lo, hi
        if b - a < 1e-6:
            return clamp
        k = (t1 - t0) / (b - a)
        return lambda p: clamp(t0 + (p - a) * k)

    def _spot_default(self, name, side, start=None):
        aim = self.aim_of(start)
        if name == "disco":
            return aim, 0.0
        # A limit that isn't set shows what "No limit" really means: the end a scene may go to
        # ("No limit doesn't seem to be the very leftmost", 2026-12-26; was a quarter turn).
        end = {"limit_f": (aim, self.MAX_LEAN_DEG), "limit_b": (aim, -self.MAX_LEAN_DEG),
               "limit_l": (self.MAX_PAN_DEG, self.MAX_LEAN_DEG),
               "limit_r": (-self.MAX_PAN_DEG, self.MAX_LEAN_DEG)}.get(name)
        if end:
            return end
        spec = self.HEAD_MOVES.get(name if name in ("audience", "stage")
                                   else "audience")
        sign = side if spec.get("team") == "mirror" else 1
        c = spec["az"] * sign + aim
        c += -360.0 if c > 180.0 else 360.0 if c < -180.0 else 0.0
        return c, float(spec["lean"])

    def set_spot(self, name, start, pan, tilt):
        pan = max(-self.MAX_PAN_DEG, min(self.MAX_PAN_DEG, float(pan)))
        tilt = max(-self.MAX_LEAN_DEG, min(self.MAX_LEAN_DEG, float(tilt)))
        self.spots.setdefault(name, {})[str(int(start))] = [round(pan, 1), round(tilt, 1)]
        self._spots_save_at = time.monotonic() + self.SPOT_SAVE_S
        return pan, tilt

    def clear_spot(self, name, start):
        """Forget head `start`'s saved angle on `name` (Pointing's No limit, or Undo back to
        never set): a limit goes away, a spot goes back to its default."""
        v = self.spots.get(name) or {}
        v.pop(str(int(start)), None)
        if not v:
            self.spots.pop(name, None)
        self._spots_save_at = time.monotonic() + self.SPOT_SAVE_S

    def swap_spots(self, a, b):
        """Trade two saved spots on every head (Mic Light's Swap: a singer changed mics)."""
        va, vb = self.spots.pop(a, None), self.spots.pop(b, None)
        if vb:
            self.spots[a] = vb
        if va:
            self.spots[b] = va
        self._spots_save_at = time.monotonic() + self.SPOT_SAVE_S

    def _head_nums(self, dmx):
        """{"<start>": the number on the head's Map dot (light_map position + 1)}."""
        out = {}
        lm = list(getattr(self.engine, "light_map", None) or [])
        for s in (dmx.head_starts if dmx is not None else []):
            try:
                out[str(s)] = lm.index("dmx:%d" % s) + 1
            except ValueError:
                pass
        return out

    def point_state(self):
        """For /state: every head's angle on every spot (saved or default), what is saved, and
        what the Pointing page / DISCO button are doing."""
        dmx = _DMX[0]
        sides = self._sides(dmx) if dmx is not None and dmx.head_starts else {}
        return {"spots": {n: {str(s): [round(a, 1) for a in self.spot(n, s, sd)]
                              for s, sd in sides.items()} for n in self.SPOTS},
                "saved": {n: sorted(v) for n, v in self.spots.items() if v},
                "preview": self.point_preview, "edit": self.point_edit, "disco": self.disco,
                "disco_off": sorted(self.disco_off),
                "upside_down": sorted(self.upside_down),
                "follow": {"heads": {str(k): v for k, v in sorted(self.follow.targets.items())},
                           "calibrated": {k: sorted(v) for k, v in self.follow.curves.items()},
                           "angle": self.follow.angle},
                "head_nums": self._head_nums(dmx),
                "scorp": self.scorp_state(dmx)}

    def _pointing(self):
        return (self.point_preview is not None
                and time.monotonic() - self.point_seen_t < self.POINT_ALIVE_S)

    def _mic_slots(self, eng, sides, now):
        """Which mic's spot each mic-lit head shows: of the mics lighting it right now, the one
        that started most recently; through the mic's hold, the one it showed last."""
        held = set(getattr(eng, "_mic_held", ()) or ())
        table = dict(getattr(eng, "_mic_lights", None) or {})
        try:
            env = list(eng.audio_tempo.mic_env)
        except AttributeError:
            env = []
        rel = dict(getattr(eng, "_mic_release_at", None) or {})
        for sl in range(len(env)):
            if env[sl] > 0.0 or rel.get(sl, 0.0) > now:
                self._mic_on.setdefault(sl, now)
            else:
                self._mic_on.pop(sl, None)
        lm = list(getattr(eng, "light_map", None) or [])
        for s in sides:
            key = "dmx:%d" % s
            dev = lm.index(key) if key in lm else None
            if dev is None or dev not in held:
                self._mic_slot.pop(s, None)
                continue
            live = [sl for sl in table.get(dev, ()) if sl in self._mic_on]
            if live:
                self._mic_slot[s] = max(live, key=lambda sl: self._mic_on[sl])

    def _override(self, start, side, name):
        """(target (pan, tilt), white 0..1, kind) that takes this head over, or None: the
        Pointing page ("point"), then the DISCO button ("disco"), then a mic ("mic"). Each one is
        full white -- R, G, B and the white LED all on, or the white LED alone for a mic -- ring
        and lasers hard off."""
        if self._pointing():
            lvl = 1.0 if self.point_edit in (None, start) else self.POINT_DIM
            pan, tilt = self.spot(self.point_preview, start, side)
            if self.point_preview in ("limit_l", "limit_r"):
                tilt = self.MAX_LEAN_DEG    # a turn limit is about the turn only: hold the beam level (2026-12-22) so the wall end is easy to see
            return (pan, tilt), lvl, "point"
        if self.follow.targets or self.follow.cal:     # (nothing follows or calibrates: scenes unchanged)
            cal = self.follow.cal
            if cal is not None and cal["head"] == start and time.monotonic() < cal["until"]:
                # Calibrate follow: the run holds this swivel at one pan, lit or dark (never saved)
                return (cal["pan"], cal["tilt"]), cal["lit"], "follow"
            if name == "off":
                # The stage is dark: a following swivel goes dark with it, like a mic light (2026-12-15).
                # Forget where it was so it re-seeds from where the head really is when the stage wakes.
                self.follow._st.pop(int(start), None)
            else:
                fp = self.follow.target(start, side, getattr(self, "_tick_now", None) or time.monotonic())
                if fp is not None:
                    return fp, 1.0, "follow"
        if self._disco_wanted(name) and self._disco_in(start, name):
            # dark until every head is there (see _disco_reveal)
            return self.spot("disco", start, side), 1.0 if self._disco_show else 0.0, "disco"
        sl = self._mic_slot.get(start)
        if sl is not None:
            return self.spot("mic%d" % (sl + 1), start, side), 1.0, "mic"
        return None

    def _disco_in(self, start, name):
        """Does this head join the Disco Ball? Only the ones left ticked in Pointing, on the switch and in
        the scene alike (2026-12-27; the scene took every head until then). In the scene the rest are dark."""
        return start not in self.disco_off

    def set_upside_down(self, start, on):
        (self.upside_down.add if on else self.upside_down.discard)(int(start))
        save_settings_keys(head_upside_down=sorted(self.upside_down))

    def to_hung(self, start, pan, tilt, half_pan=225.0, half_tilt=90.0):
        """(pan, tilt) to SEND for a head that hangs upside down, given the (pan, tilt) a standing head would be
        sent for the same beam. Everything upstream (scenes, spots, Pointing, limits) stays in the standing frame, so
        left stays left, front stays front and a spot aimed once stays on its place; this is the one place the
        mount shows. Turning the head over about the audience axis negates the turn measured from the audience
        (pan -> 2*aim - pan) and puts the swivel's axis straight down, so the lean from straight up becomes
        180 - lean (a lean past upright is the same beam as 180 degrees round, so it is folded first). A tilt the
        fixture cannot reach (past +-half_tilt) is held at its end: such a head cannot aim above level."""
        if tilt < 0.0:
            pan, tilt = pan + 180.0, -tilt
        pan = 2.0 * self._aim - pan
        pan = (pan + 180.0) % 360.0 - 180.0 if abs(pan) > half_pan else pan
        return (max(-half_pan, min(half_pan, pan)),
                max(-half_tilt, min(half_tilt, 180.0 - tilt)))

    def set_disco_head(self, start, on):
        (self.disco_off.discard if on else self.disco_off.add)(int(start))
        save_settings_keys(head_disco_off=sorted(self.disco_off))

    def _disco_wanted(self, name):
        """The DISCO switch holds the heads on the ball -- except in the big moments, when they
        do the scene's own move: a Hold scene, Hollywood, the un-dim X, a held scene button
        ("keep it on there 90% of the time, but take it off in important moments", 2026-10-31).
        Afterwards they travel back dark and light all at once (_disco_reveal)."""
        if name == "discoball":
            return True             # the scene itself: always, whatever the switch
        if not self.disco or name in ("off", "dim", "hollywood") \
                or name in SceneEngine.HOLD_SCENES:
            return False
        if self._rollout is not None and self._rollout[0] == name:
            return False
        return not (self.held is not None and self.held[0] == name)

    def _disco_reveal(self, name, team, now):
        """Disco Ball: the heads travel to their spots dark and light all at once when the last
        one has arrived and sat still DISCO_WAIT_S -- the motor lags the command ("turn those
        lights off for the time that they are moving, and just turn the lights on when both have
        gotten to the position, plus 0.2 seconds for settle or similar, if we have used a
        constant in the past, use the same. The idea is to turn the thing on all at once, for a
        nice surprise", 2026-10-17). (active, revealed this tick)."""
        team = [s for s in team if self._disco_in(s, name)]
        if not (self._disco_wanted(name) and not self._pointing() and team):
            self._disco_arr.clear()
            self._disco_show = False
            return False, False
        if self._disco_show:
            return True, False
        if team and all(s in self._disco_arr for s in team) \
                and now - max(self._disco_arr.values()) >= self.DISCO_WAIT_S:
            self._disco_show = True
            return True, True
        return True, False

    def _apply_override(self, dmx, start, side, name, pan, tilt, dt):
        """Blend the head's scene pose toward its override; returns (pan, tilt, overridden)."""
        ov = self._override(start, side, name)
        w = self._approach(self._ov_w.get(start, 0.0), ov is not None, dt,
                           self.OV_IN_S, self.OV_OUT_S)
        self._ov_w[start] = w
        # Disco Ball on its way: no white takeover yet -- the scene's own light stays on while the
        # head travels, and the white comes on at the reveal ("keep the lights on while they
        # swivel to the disco ball", 2026-11-15).
        white = ((int(round(255 * ov[1])), ov[2] in ("mic", "follow"))
                 if ov is not None and not (ov[2] == "disco" and ov[1] <= 0.0) else None)
        if white is not None and ov[2] == "disco":
            # the Disco Ball scene's cycling colour, the one its lights show (None: the DISCO
            # switch over another scene stays white)
            try:
                white += (self.engine.disco_ball_rgb(),)
            except Exception:                   # noqa: BLE001
                pass
        if dmx.head_override.get(start) != white:      # (a rebuilt DmxOutput starts empty)
            if white is None:
                dmx.head_override.pop(start, None)
            else:
                dmx.head_override[start] = white
            dmx.set_rgb(start, *self._rgb(start))       # repaint: the override is in set_rgb
        if ov is not None:
            self._ov_tgt[start] = ov[0]
        if w <= 0.0:
            self._ov_pos.pop(start, None)
            self._ov_dist.pop(start, None)
            return pan, tilt, False
        tgt = self._ov_tgt[start]
        cur = self._ov_pos.get(start, (pan, tilt))
        if ov is not None and self._pointing() and self.point_edit == start:
            cur = tgt                   # being aimed: follow the finger, no slew
        else:
            step = self.OV_SLEW_DEG_S * dt
            show = (0.0, 0.0)
            if ov is not None and ov[2] == "disco":
                # Every head lands on the ball at the SAME instant: the farthest one moves at the
                # lit speed cap and each other head slows in proportion to how far it has to go
                # (2026-11-15). The nearer head fills its spare time with a little sweep that dies
                # away exactly as it arrives (a display offset only; its real position is exact).
                dist = max(abs(c - t) for c, t in zip(cur, tgt))
                self._ov_dist[start] = dist
                far = max(self._ov_dist.values())
                if far > 1.0:
                    step = step * dist / far
                    slack = 1.0 - dist / far
                    t_left = far / self.OV_SLEW_DEG_S
                    amp = self.DISCO_SHOW_DEG * slack * min(1.0, t_left / 1.0)
                    ph = 2.0 * math.pi * self.DISCO_SHOW_HZ * time.monotonic() + start
                    show = (amp * math.sin(ph), amp * math.cos(ph))
            else:
                self._ov_dist.pop(start, None)
            cur = tuple(c + max(-step, min(step, t - c)) for c, t in zip(cur, tgt))
            self._ov_show[start] = show
        self._ov_pos[start] = cur
        if ov is not None and ov[2] == "disco":
            if w >= 1.0 and max(abs(c - t) for c, t in zip(cur, tgt)) < 1.0:
                self._disco_arr.setdefault(start, time.monotonic())
            else:
                self._disco_arr.pop(start, None)
        e = self._ease(w)
        sh = self._ov_show.get(start, (0.0, 0.0)) if ov is not None else (0.0, 0.0)
        return (pan + (cur[0] + sh[0] - pan) * e, tilt + (cur[1] + sh[1] - tilt) * e,
                ov is not None)

    @property
    def laser_held(self):
        t = self.laser_held_t
        return t is not None and time.monotonic() - t < self.LASER_HOLD_MAX_S

    @laser_held.setter
    def laser_held(self, on):
        self.laser_held_t = time.monotonic() if on else None

    def effects(self, name, sides=None, now=None):
        """(ring on, {head start: laser on}) for scene `name`. `sides` is _sides()'s
        {start: +1/-1}; None reads the live DMX output. The scene's LASER_PATTERNS entry plays
        the laser, Off is
        always dark, and a held button wins over everything: both solid on."""
        ring = self.HEAD_ROLE.get(name) in ("ring", "ring_only", "laser_ring")
        if sides is None:
            dmx = _DMX[0]
            sides = self._sides(dmx) if dmx is not None else {}
        if self.laser_held:                 # the button's laser replaces the ring: never all 3
            return False, {s: True for s in sides}
        pattern = self.LASER_PATTERNS.get(name)
        if name == "off" or pattern is None:
            return ring, {s: False for s in sides}
        now = time.monotonic() if now is None else now
        out = {}
        for s, side in sides.items():
            on = self._laser(pattern, name, s, side, now)
            t = self._laser_t.get(s)
            if on and t is None:
                self._laser_t[s] = now
            elif not on and t is not None:
                if pattern in self.LASER_SOFT_MIN and now - t < self.LASER_MIN_S:
                    on = True                   # hold it a moment longer
                else:
                    self._laser_t.pop(s, None)
            out[s] = on
        return ring, out

    def _laser_wave(self, name, side, d):
        """0..1 laser level for a LASER_WAVE scene: one side of pair `d` up while the other is
        down; each pair on its own phase."""
        lo, p1, p2 = self.LASER_WAVE[name]
        ph = 2.0 * math.pi * 0.37 * d
        x = side * (0.6 * math.sin(2.0 * math.pi * self.beats / p1 + ph)
                    + 0.4 * math.sin(2.0 * math.pi * self.beats / p2 + 1.7 * ph))
        return lo + (1.0 - lo) * (0.5 + 0.5 * x)

    # The AMKI laser light's lasers (DmxOutput.AMKI_CH). They play while the swivels' lasers do
    # and in every scene with the big lasers on (SCORP_LOOK, 2026-12-31), and the Devices "Lasers" box rules them too ("I only want to use lasers when the other
    # lasers are on", 2026-10-17); AMKI_GATE_S eases them in and out with the swivels'.
    # All four lasers (red L, green, red R, blue) breathe on their own clock, a quarter of a cycle
    # apart: each fades out over AMKI_LASER_FADE_S, stays off AMKI_LASER_OFF_S, fades back in, and
    # stays on AMKI_LASER_ON_S, so about two are bright at any moment and one is always on its
    # way out or in ("Include blue in the rotation of lasers, and make only about 2 of them on at
    # any time, or a little more", 2026-10-17). The fades are long because 0.75 s ones looked
    # binary ("I cant see the swells very well"). Seconds are at the fastest scene speed, times
    # AMKI_LASER_SLOW[speed]; wall clock, not beats, so it stays slow. Reds sit opposite each
    # other in the order, so one red is always up. A level goes out through DmxOutput.laser_dmx.
    AMKI_GATE_S = 0.3
    AMKI_LASER_FADE_S = 2.0
    AMKI_LASER_OFF_S = 1.5
    AMKI_LASER_ON_S = 2.75
    AMKI_LASER_ORDER = ("red_l", "green", "red_r", "blue")
    AMKI_LASER_SLOW = (3.0, 2.0, 1.5, 1.0)     # by scene speed 0..3
    # Its laser motor (ch6) breathes like the swivels' circles (RING_BREATHE_S): fastest at the
    # scene change, slowest half a breath later, back up ("Fast, slower, slowest (still moving,
    # never line), back up and repeat ... always start with fast", 2026-10-17). By eye: 26 is
    # the slowest that still moves (22 stops), ~50 already looks like 255.
    AMKI_SPIN = (26, 50)
    # Its UV LEDs: full all the time, every scene, Off and Dim too ("That thing just need to be
    # always full brightness, especially the UV!", "Off should keep blacklight on", 2026-10-18;
    # was the dark scenes only). Its Devices Blacklight box switches it off (set_amki).

    def _amki_breath(self, u):
        """0..1 one of the AMKI's lasers at `u` (0..1) through its cycle: fade out, off, fade in,
        then on for the rest (AMKI_LASER_FADE_S / OFF_S / ON_S as shares of the cycle)."""
        f, o, n = self.AMKI_LASER_FADE_S, self.AMKI_LASER_OFF_S, self.AMKI_LASER_ON_S
        t = u * (2.0 * f + o + n)
        if t < f:
            return 1.0 - self._ease(t / f)
        if t < f + o:
            return 0.0
        if t < 2.0 * f + o:
            return self._ease((t - f - o) / f)
        return 1.0

    def _tick_amki(self, dmx, now, dt):
        eng = self.engine
        name = getattr(eng, "current", None) or "off"
        # With the swivels' lasers, and in every scene that has the big standalone lasers on, whether or not one is
        # connected ("AMKI party laser should fire whenever the standalone big lasers are on", 2026-12-31).
        big = self.SCORP_LOOK.get(name, self.SCORP_LOOK["off"])[0] and not getattr(eng, "_mapping_active", False)
        want = 1.0 if ((self.laser_on or self.laser_held or big) and dmx.amki_lasers_on) else 0.0
        self._amki_gate += (want - self._amki_gate) * min(1.0, dt / self.AMKI_GATE_S)
        g = self._amki_gate
        speed = max(0, min(3, int(getattr(eng, "scene_speeds", {}).get(name, 1))))
        cycle_s = (2.0 * self.AMKI_LASER_FADE_S + self.AMKI_LASER_OFF_S
                   + self.AMKI_LASER_ON_S) * self.AMKI_LASER_SLOW[speed]
        self._amki_ph = (self._amki_ph + dt / cycle_s) % 1.0
        n = len(self.AMKI_LASER_ORDER)
        lv = {key: self._amki_breath((self._amki_ph + k / n) % 1.0)
              for k, key in enumerate(self.AMKI_LASER_ORDER)}

        def out(v):
            return DmxOutput.laser_dmx(v * g)

        if name != self._amki_scene:
            self._amki_scene, self._amki_t0 = name, now
        slow, fast = self.AMKI_SPIN
        c = 0.5 + 0.5 * math.cos(2.0 * math.pi * (now - self._amki_t0) / self.RING_BREATHE_S)
        motor = int(round(slow + (fast - slow) * c))

        uv = 255
        # A TURNS scene: every laser on the swivels' laser turn, the LEDs on their light turn,
        # instead of the slow rotation (no gate ease either -- it would smear each turn).
        turn = self._turn(name)
        if turn is not None:
            on = 1.0 if ((turn[0] or self.laser_held) and dmx.amki_lasers_on) else 0.0
            lv = {key: on for key in self.AMKI_LASER_ORDER}
            g = 1.0
        # Dark scenes: UV and lasers only, no LEDs ("For the dark scenes (ocean through aurora),
        # make the background NOT do LEDs, only UV and Lasers", 2026-10-17).
        led_on = name not in SceneEngine.SCENE_GROUPS["DARK"] and (turn is None or turn[1])
        if led_on != dmx.amki_led_on:
            dmx.amki_led_on = led_on
            dmx.set_rgb(dmx.amki_start, *dmx._amki_rgb)

        dmx.set_amki(**{key: out(v) for key, v in lv.items()},
                     motor=motor, uv=uv)

    def _tick_hex(self, dmx):
        """The Hex Pars' UV: on in the DARK scenes, off everywhere else (their colours are the
        scene's, painted like any par)."""
        name = getattr(self.engine, "current", None) or "off"
        uv = 255 if name in SceneEngine.SCENE_GROUPS["DARK"] else 0
        if uv != dmx.hex_uv:
            dmx.set_hex_uv(uv)

    # ── The Scorpions (borrowed aerial lasers) ─────────────────────────────────────────────
    # Rebuilt 2026-11-05 from what the user saw on the real unit (paged by hand with scorp_try):
    # one shape per scene, a movement, a colour, and a SYMMETRY -- each laser plays its part
    # from where it sits on the Map, the way the swivels do (_team / _sign_lag), so 1, 2 or 4+
    # lasers (left / right / front / back / centre) all make sense. Edit a scene here, one word.
    # Shapes are the manual's ch2 pattern numbers, picked by eye (memory: scorpion-shapes-by-eye).
    SCORP_SHAPES = {"longlines": 22, "mountains": 15, "sine": 16, "dots": 30, "rainbowdots": 31,
                    # Linear off (lasers aimed up): real shapes, by eye 2026-11-05
                    "star": 8, "plus": 7, "triangles": 17, "smallcircles": 29, "heart": 26,
                    "bowtie": 10, "crazytri": 18,
                    # more to look at (all by eye 2026-11-05; no robots, no big circles)
                    "tri": 3, "bigsquare": 4, "squares": 6, "knee": 9, "morecircles": 11,
                    "shortcircles": 12, "cactus": 13, "holes": 14, "ugly": 25}
    # Linear box OFF: scene -> the shape it draws instead of its SCORP_LOOK one. Movement, colour
    # and symmetry stay. Any scene missing here keeps its linear shape.
    SCORP_SHAPES_ALT = {
        "ocean": "morecircles", "sparkle": "shortcircles", "aurora": "squares",
        "ghosts": "morecircles", "chase": "cactus", "stars": "star",
        "jellyfish": "smallcircles", "ripple": "tri",
        "fireworks": "smallcircles", "subdivide": "triangles", "mirror": "plus",
        "rainbow": "holes", "layers": "knee", "core": "bigsquare", "normie": "smallcircles",
        "heartbeat": "heart", "radar": "plus", "split": "triangles", "checkers": "squares",
        "disco": "crazytri", "shift": "triangles",
        "everywhereallatonce": "tri", "siren": "ugly", "strobe": "star",
        "lightsabers": "cactus", "stage": "plus", "audience": "holes",
        "all": "star", "discoball": "bowtie", "hollywood": "bowtie", "dim": "bowtie", "off": "crazytri",
    }
    SCORP_SHAPES_BREATHE_S = 10.0   # Linear off: every shape breathes, slower than the 6 s linear one
    # scene: (on normally, shape, movement, colour, symmetry)
    #   movement  glide (top limit to bottom and back, full size) | breathe (full size to ~40%
    #             and back, at mid height) | both | pulse_shrink (Fireworks: each blast full ->
    #             40%, dark the last 25%) | pulse_grow (Heartbeat: 40% -> full, dark the last 25%)
    #             | thin (Radar: glide while the size breathes between smallest and ~20%) | flat
    #             (All: full size, straight out, still). "Straight out" is each laser's own
    #             calibrated height (scorp_straight_of), not the middle of its limits.
    #   colour    match (nearest solid colour to the lights AROUND that laser) | multi (the
    #             multi program) | strobe (match, plus the laser's strobe by the speed knob)
    #   symmetry  together | mirror (left/right opposite, centre halfway) | ripple (phase
    #             1/n apart across the stage) | ripple_soft (1/(2n), the Dark row) | ripple_fb
    #             (front to back) | alternate (neighbours take turns each bar; one laser = on) |
    #             sides (lit only while its own part of the stage is lit, in its colour) |
    #             random (own phase AND a wandering speed, always the whole range)
    # "On normally": every scene where the swivel / Background lasers are on, plus the user's
    # picks (2026-11-05). Off ones light only with LASER held, a finger on Map, or a hot mic.
    SCORP_LOOK = {
        # Dark
        "ocean":     (True,  "sine",        "glide",        "match", "mirror"),
        "sparkle":   (True,  "dots",        "breathe",      "match", "random"),
        "aurora":    (True,  "rainbowdots", "glide",        "multi", "mirror"),
        "ghosts":    (True,  "longlines",   "both",         "match", "mirror"),
        "jellyfish": (True,  "sine",        "glide",        "match", "ripple_soft"),
        "ripple":    (True,  "longlines",   "glide",        "match", "mirror"),
        "chase":     (False, "longlines",   "breathe",      "match", "ripple_soft"),
        "stars":     (True,  "dots",        "glide",        "match", "random"),
        # Standard
        "fireworks": (True,  "longlines",   "pulse_shrink", "multi", "together"),
        "subdivide": (True,  "mountains",   "breathe",      "match", "ripple"),
        "mirror":    (True,  "longlines",   "glide",        "match", "mirror"),
        "rainbow":   (True,  "rainbowdots", "both",         "multi", "ripple"),
        "layers":    (True,  "longlines",   "glide",        "match", "ripple_fb"),
        "core":      (False, "mountains",   "breathe",      "match", "together"),
        "normie":    (False, "longlines",   "glide",        "match", "together"),
        # Crazy
        "heartbeat": (True,  "sine",        "pulse_grow",   "match", "together"),
        "radar":     (True,  "longlines",   "thin",         "match", "mirror"),
        "split":     (False, "longlines",   "glide",        "match", "sides"),
        "checkers":  (False, "mountains",   "glide",        "match", "alternate"),
        "disco":     (True,  "dots",        "breathe",      "multi", "mirror"),
        "shift":     (True,  "sine",        "glide",        "match", "ripple"),
        # Hold
        "everywhereallatonce": (True, "sine", "both",       "match", "sides"),
        "siren":     (True,  "mountains",   "both",         "multi", "mirror"),
        "strobe":    (True,  "longlines",   "breathe",      "multi", "together"),
        "lightsabers": (True, "rainbowdots", "breathe",     "multi", "ripple"),
        "stage":     (False, "longlines",   "glide",        "match", "together"),
        "audience":  (False, "longlines",   "glide",        "match", "together"),
        # Normal ("Make ALL's Laser just be flat and wide and stable at 0 degrees")
        "discoball": (False, "longlines",   "glide",        "match", "together"),
        "all":       (False, "longlines",   "flat",         "match", "together"),
        "hollywood": (False, "longlines",   "flat",         "match", "together"),
        "dim":     (False, "longlines",   "flat",         "match", "together"),
        "off":       (False, "longlines",   "flat",         "match", "together"),
    }
    # Timings at Slow/Med, found by eye 2026-11-05: a 13 s glide is the slowest that hides the
    # 64 raw tilt steps, so the speed knob only ever speeds up (SCORP_SPEED).
    SCORP_GLIDE_S = 13.0
    SCORP_BREATHE_S = 6.0
    SCORP_SPEED = (1.0, 1.0, 1.5, 2.0)      # Slow, Med, Fast, Ultra
    SCORP_BOOST = 2.0                       # LASER held in a scene that's already on
    SCORP_PULSE_LIT = 0.75                  # pulses: lit for this share of each beat, then dark
    SCORP_RANDOM_TRIP_S = (10.0, 18.0)      # Random: a trip wanders between these
    SCORP_STROBE = (0.3, 0.5, 0.75, 1.0)    # Strobe's laser strobe (0..1) by speed knob
    SCORP_PROGRAM_SPEED = 80                # ch4 with the multi program (colour 255), by eye
    SCORP_SIDE_X = 0.15                     # |x| under this on the Map = a centre laser
    SCORP_POINT_ALIVE_S = 10.0              # Pointing > Lasers went quiet this long: let go
    SCORP_LIMIT_SAVE_S = 1.0

    @staticmethod
    def SCORP_SIZE_RAW(pct):
        """Size in % of full (100 = full, ~5 = the laser's smallest) -> raw manual zoom 0..127."""
        return int(round(max(0.0, min(127.0, (100.0 - float(pct)) / 95.0 * 127.0))))

    SCORP_BREATHE_TO = 40                   # % of full at the bottom of a breath (user, by eye)
    SCORP_THIN_TO = 20                      # Radar: breathes between smallest and this %

    # The colour vote: every lit light votes for the nearest of the six laser colours, by how
    # bright and saturated it is, weighted by how near it is to the laser on the Map. A clear
    # winner (SCORP_VOTE_WIN of the vote) is the colour; a split vote (Rainbow) is the laser's
    # own multi-colour. A new pick must last SCORP_COLOUR_HOLD_S before the laser changes.
    SCORP_HUES = (("red", 0.0), ("yellow", 1 / 6), ("green", 1 / 3), ("cyan", 0.5),
                  ("blue", 2 / 3), ("magenta", 5 / 6))
    SCORP_VOTE_WIN = 0.45
    SCORP_COLOUR_HOLD_S = 0.6
    SCORP_VOTE_EVERY_S = 0.2
    SCORP_NEAR = 0.6                        # vote weight halves every this far (Map units)

    def _scorp_cells(self):
        """[(x, y) per light index] on the Map, both -1..1 (x left -> right, y back -> front),
        or None with no map."""
        eng = self.engine
        lm = list(getattr(eng, "light_map", None) or [])
        if not lm or not hasattr(eng, "_cell"):
            return None
        try:
            cells = [eng._cell(i) for i in range(len(lm))]
        except Exception:
            return None
        xs = [c[0] for c in cells]
        ys = [c[1] for c in cells]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)

        def norm(v, a, b):
            return 0.0 if b <= a else 2.0 * (v - a) / (b - a) - 1.0
        return [(norm(c[0], x0, x1), norm(c[1], y0, y1)) for c in cells]

    def _scorp_team(self, dmx, cells=None):
        """{start: dict(x, y, side, label, k, n, kfb)} for each Scorpion from its Map spot.
        side -1 left / +1 right / 0 centre; k = order left to right, kfb = front to back. An
        unplaced laser sits in the centre."""
        eng = self.engine
        lm = list(getattr(eng, "light_map", None) or [])
        cells = self._scorp_cells() if cells is None else cells
        out = {}
        for st in dmx.scorp_starts:
            a = "dmx:%d" % st
            x = y = 0.0
            if cells and a in lm:
                x, y = cells[lm.index(a)]
            side = -1 if x < -self.SCORP_SIDE_X else 1 if x > self.SCORP_SIDE_X else 0
            out[st] = dict(x=x, y=y, side=side,
                           label={-1: "Left", 1: "Right", 0: "Centre"}[side])
        order = sorted(out, key=lambda s: (out[s]["x"], -out[s]["y"], s))
        order_fb = sorted(out, key=lambda s: (-out[s]["y"], out[s]["x"], s))
        for k, s in enumerate(order):
            out[s]["k"] = k
            out[s]["n"] = len(order)
            out[s]["kfb"] = order_fb.index(s)
        return out

    def _scorp_vote(self, here=None, cells=None, area=None):
        """(SCORP_COLOUR key or None, lit share 0..1) the lights vote for: weighted toward
        `here` (x, y) when given; with `area` (side -1/0/+1) only that part of the stage counts.
        None = nothing coloured lit (keep what's showing)."""
        try:
            lights = list(self.engine.virtual._lights)
        except AttributeError:
            return None, 0.0
        votes = {}
        total = 0.0
        lit = seen = 0
        for i, d in enumerate(lights):
            pos = cells[i] if cells and i < len(cells) else None
            if area is not None and pos is not None:
                x = pos[0]
                if (area < 0 and x >= 0.0) or (area > 0 and x <= 0.0) or \
                        (area == 0 and abs(x) > 1.0 / 3.0):
                    continue
            seen += 1
            if not d or not d.get("on"):
                continue
            h, sat, v = colorsys.rgb_to_hsv(d["r"] / 255.0, d["g"] / 255.0, d["b"] / 255.0)
            if v > 0.1:
                lit += 1
            w = sat * v
            if here is not None and pos is not None:
                dist = math.hypot(pos[0] - here[0], pos[1] - here[1])
                w *= 0.5 ** (dist / self.SCORP_NEAR)
            if w <= 0.01:
                continue
            key = min(self.SCORP_HUES, key=lambda kh: min(abs(h - kh[1]), 1.0 - abs(h - kh[1])))[0]
            votes[key] = votes.get(key, 0.0) + w
            total += w
        share = lit / seen if seen else 0.0
        if total <= 0.0:
            return None, share
        key, w = max(votes.items(), key=lambda kv: kv[1])
        return (key if w >= self.SCORP_VOTE_WIN * total else "multi"), share

    def _scorp_colour(self, st, now, pick):
        """The colour key laser `st` shows: `pick` once it has lasted SCORP_COLOUR_HOLD_S."""
        cols = self.__dict__.setdefault("_scorp_cols", {})
        want = self.__dict__.setdefault("_scorp_wants", {})
        cur = cols.get(st, "multi")
        if pick is None:
            return cur
        if want.get(st, (None, 0.0))[0] != pick:
            want[st] = (pick, now)
        if pick != cur and now - want[st][1] >= self.SCORP_COLOUR_HOLD_S:
            cols[st] = cur = pick
        return cur

    @staticmethod
    def _tri(f):
        """1 at f = 0, 0 at f = 0.5, 1 at f = 1: one steady trip there and back."""
        return abs(1.0 - 2.0 * (f % 1.0))

    def _scorp_random_f(self, st, t, base_s):
        """Random's phase for laser `st`: a seeded offset plus a speed that wanders smoothly
        (two slow incommensurate wobbles), so its trips run SCORP_RANDOM_TRIP_S long, scaled to
        base_s, and never line up with another laser's -- no stored state."""
        rng = self._rng("scorp-random", st)
        lo, hi = self.SCORP_RANDOM_TRIP_S
        mid = 0.5 * (lo + hi) / self.SCORP_GLIDE_S * base_s
        r0 = 1.0 / mid
        r1 = 0.5 * (1.0 / (lo / self.SCORP_GLIDE_S * base_s) - 1.0 / (hi / self.SCORP_GLIDE_S * base_s))
        w1, w2 = 41.0 * rng.uniform(0.8, 1.25), 67.0 * rng.uniform(0.8, 1.25)
        s1, s2 = rng.uniform(0, 2 * math.pi), rng.uniform(0, 2 * math.pi)
        f = (rng.random() + r0 * t
             - 0.5 * r1 * w1 / (2 * math.pi) * math.cos(2 * math.pi * t / w1 + s1)
             - 0.5 * r1 * w2 / (2 * math.pi) * math.cos(2 * math.pi * t / w2 + s2))
        return f % 1.0

    def scorp_limits_of(self, st):
        """(highest, lowest) -100..100 for laser `st` (Pointing > Lasers; default the whole range)."""
        v = (getattr(self, "scorp_limits", None) or {}).get(str(st))
        if not v:
            return 100.0, -100.0
        hi, lo = float(v[0]), float(v[1])
        return max(hi, lo), min(hi, lo)

    def scorp_straight_of(self, st):
        """Laser `st`'s "straight out" for this venue, -100..100 (default 0), set on its own in
        Pointing > Lasers -- NOT the middle of the limits (2026-11-05: "straight out is not
        overwritten by new max and min. Its not necessarily exactly in between them"). Kept
        inside the limits when used. Breathe, the pulses and Flat sit here."""
        v = (getattr(self, "scorp_limits", None) or {}).get(str(st))
        s = float(v[2]) if v and len(v) > 2 else 0.0
        hi, lo = self.scorp_limits_of(st)
        return max(lo, min(hi, s))

    def set_scorp_limit(self, st, which, value):
        """which: "hi" / "lo" (the glide's ends) or "straight"."""
        hi, lo = self.scorp_limits_of(st)
        v = (getattr(self, "scorp_limits", None) or {}).get(str(st))
        straight = float(v[2]) if v and len(v) > 2 else 0.0
        value = max(-100.0, min(100.0, float(value)))
        if which == "hi":
            hi = max(value, lo)
        elif which == "lo":
            lo = min(value, hi)
        else:
            straight = max(lo, min(hi, value))
        self.__dict__.setdefault("scorp_limits", {})[str(int(st))] = [
            round(hi, 1), round(lo, 1), round(straight, 1)]
        self._scorp_save_at = time.monotonic() + self.SCORP_LIMIT_SAVE_S
        return hi, lo

    def scorp_state(self, dmx):
        """For /state (Pointing > Lasers): each laser's place, its limits, and what's pointing."""
        team = self._scorp_team(dmx) if dmx is not None else {}
        return {"lasers": [{"start": s, "label": t["label"], "k": t["k"]}
                           for s, t in sorted(team.items(), key=lambda kv: kv[1]["k"])],
                "limits": {str(s): list(self.scorp_limits_of(s)) + [self.scorp_straight_of(s)]
                           for s in team},
                "point": self.scorp_point if self._scorp_pointing() else None}

    def _scorp_pointing(self):
        sp = getattr(self, "scorp_point", None)
        return (sp is not None
                and time.monotonic() - getattr(self, "scorp_point_t", 0.0) < self.SCORP_POINT_ALIVE_S)

    @staticmethod
    def _scorp_try_vals(tr, k):
        """One unit's raw channels from a scorp_try body (its "each" entry already merged in).
        "zoom_wave": s = our own grow-and-shrink at one steady speed, full size to "zoom_to"
        (raw 0..127, default 127 = smallest) and back every s seconds, the second unit half a
        wave behind. "up_wave": s = up to +100, down to -100 and back every s seconds at one
        steady speed (a triangle: a sine "moves through the middle fastest")."""
        vals = {key: int(tr.get(key, 64 if key in ("pan", "tilt") else 0))  # unsent pan/tilt: middle
                for key in DmxOutput.SCORP_CH if key != "mode"}
        vals["pattern"] = DmxOutput.SCORP_PAT_DMX(tr.get("pattern", 1))
        for key, ch in (("up", "tilt"), ("side", "pan")):     # our -100..100 aim wins
            if key in tr:
                vals[ch] = DmxOutput.SCORP_AIM_DMX(tr[key])
        up_wave = tr.get("up_wave")
        if up_wave:
            f = time.monotonic() / max(0.5, float(up_wave)) + 0.5 * (k % 2)
            vals["tilt"] = DmxOutput.SCORP_AIM_DMX(200.0 * HeadMotion._tri(f) - 100.0)
        wave = tr.get("zoom_wave")
        if wave:
            f = time.monotonic() / max(0.5, float(wave)) + 0.5 * (k % 2)
            vals["zoom"] = int(round(float(tr.get("zoom_to", 127)) * (1.0 - HeadMotion._tri(f))))
        return vals

    def _tick_scorp(self, dmx, now):
        eng = self.engine
        starts = dmx.scorp_starts
        if getattr(self, "_scorp_save_at", None) is not None and now >= self._scorp_save_at:
            self._scorp_save_at = None
            save_settings_keys(scorp_limits={k: list(v) for k, v in self.scorp_limits.items()})
        tr = getattr(self, "scorp_try", None)
        if tr is not None:              # the audition: these values, every scene
            self.scorp_lit = set()
            each = tr.get("each") or []
            for k, st in enumerate(starts):
                vals = self._scorp_try_vals(dict(tr, **(each[k] if k < len(each) else {})), k)
                if vals["colour"] >= 15:
                    self.scorp_lit.add(st)
                dmx.set_scorp(st, free_tilt=True, **vals)
            return
        name = getattr(eng, "current", None) or "off"
        if getattr(eng, "_mapping_active", False):
            # Remap: only the one being placed, a still multi-colour line
            placing = getattr(eng, "_mapping_scorp", None)
            self.scorp_lit = {placing} if placing in starts else set()
            for st in starts:
                dmx.set_scorp(st, colour=DmxOutput.SCORP_COLOUR["multi"] if st == placing else 0,
                              pattern=DmxOutput.SCORP_PAT_DMX(self.SCORP_SHAPES["longlines"]),
                              zoom=0, strobe=0, pan=DmxOutput.SCORP_AIM_MID,
                              tilt=DmxOutput.SCORP_AIM_MID, xroll=0, yroll=0, zroll=0)
            return
        look = self.SCORP_LOOK.get(name, self.SCORP_LOOK["off"])
        on_row, shape, move, colour_kind, sym = look
        held = bool(self.laser_held)    # the board's LASER button: every laser, these too
        # A finger on a Scorpion's Map spot lights it, in any scene (2026-11-02); a mic light
        # does the same while its mic is hot.
        touched = (set(getattr(eng, "_ui_highlight", ()) or ())
                   | set(getattr(eng, "_mic_held", ()) or ()))
        lm = list(getattr(eng, "light_map", None) or [])
        hand = {st for st in starts if "dmx:%d" % st in lm and lm.index("dmx:%d" % st) in touched}
        boost = (held or self.opening_now(now)) and on_row   # on + LASER (or an opening): multi, both, faster
        if boost:
            move = "both" if move in ("glide", "breathe") else move
            colour_kind = "multi"
        pointing = self.scorp_point if self._scorp_pointing() else None
        cells = self._scorp_cells()
        team = self._scorp_team(dmx, cells)
        speed = max(0, min(3, int(getattr(eng, "scene_speeds", {}).get(name, 1))))
        mul = self.SCORP_SPEED[speed] * (self.SCORP_BOOST if boost else 1.0)
        beat_s = max(0.25, min(2.0, eng.tap.beat_seconds))
        t = now                         # the head loop's monotonic clock
        vote_due = now - getattr(self, "_scorp_vote_t", -1e9) >= self.SCORP_VOTE_EVERY_S
        if vote_due:
            self._scorp_vote_t = now
        picks = self.__dict__.setdefault("_scorp_picks", {})
        self.scorp_lit = set()
        for st in starts:
            tm = team[st]
            hi, lo = self.scorp_limits_of(st)
            mid = self.scorp_straight_of(st)     # "straight out" for this venue
            if pointing and pointing.get("laser") == st:
                # Pointing > Lasers: this one held at the limit being set, the scene goes on
                up = {"hi": hi, "lo": lo}.get(pointing.get("limit"), mid)
                if vote_due:
                    picks[st] = self._scorp_vote((tm["x"], tm["y"]), cells)
                pick = picks.get(st, (None, 0.0))[0]
                col = (255 if pick is None      # nothing coloured lit: the multi program
                       else DmxOutput.SCORP_COLOUR[self._scorp_colour(st, now, pick)])
                self.scorp_lit.add(st)
                dmx.set_scorp(st, pattern=DmxOutput.SCORP_PAT_DMX(self.SCORP_SHAPES["longlines"]),
                              colour=col if dmx.scorp_lasers_on else 0,
                              strobe=self.SCORP_PROGRAM_SPEED if col == 255 else 0, zoom=0,
                              pan=DmxOutput.SCORP_AIM_MID, tilt=DmxOutput.SCORP_AIM_DMX(up),
                              xroll=0, yroll=0, zroll=0)
                continue
            # This laser's offset in the shared cycle, from where it sits
            n = tm["n"]
            off = 0.0
            if sym == "mirror":
                off = {-1: 0.0, 0: 0.25, 1: 0.5}[tm["side"]] if n > 1 else 0.0
            elif sym == "ripple":
                off = tm["k"] / float(n)
            elif sym == "ripple_soft":
                off = tm["k"] / (2.0 * n)
            elif sym == "ripple_fb":
                off = tm["kfb"] / float(n)
            on = on_row or held or st in hand
            if sym == "alternate" and n > 1 and st not in hand:
                on = on and (eng._beat_index(beat_s * 4.0) + tm["k"]) % 2 == 0
            area = tm["side"] if sym == "sides" else None
            if vote_due:
                picks[st] = self._scorp_vote((tm["x"], tm["y"]), cells, area)
            pick, share = picks.get(st, (None, 0.0))
            if sym == "sides" and not (held or st in hand) and share <= 0.0:
                on = False              # its part of the stage is dark
            shapes_on = not getattr(dmx, "scorp_linear_on", True)
            if shapes_on:           # Linear off: every shape breathes, slowly
                move = {"glide": "both", "flat": "both", "breathe": "both"}.get(move, move)
            glide_s = self.SCORP_GLIDE_S / mul
            breathe_s = (self.SCORP_SHAPES_BREATHE_S if shapes_on and move in ("breathe", "both")
                         else self.SCORP_BREATHE_S) / mul
            if sym == "random":
                fg = self._scorp_random_f(st, t, glide_s)
                fb = self._scorp_random_f(-st, t, breathe_s)
            else:
                fg = t / glide_s + off
                fb = t / breathe_s + off
            up, zoom = mid, 0
            to = self.SCORP_SIZE_RAW(self.SCORP_BREATHE_TO)
            if move in ("glide", "both", "thin"):
                up = lo + (hi - lo) * self._tri(fg)
            if move in ("breathe", "both"):
                zoom = int(round(to * (1.0 - self._tri(fb))))
            elif move == "thin":
                small = self.SCORP_SIZE_RAW(0)
                zoom = int(round(small - (small - self.SCORP_SIZE_RAW(self.SCORP_THIN_TO))
                                 * self._tri(fb)))
            elif move == "pulse_shrink":
                ph = getattr(eng, "_fw_phase", None)
                ph = (t / breathe_s) % 1.0 if ph is None or name != "fireworks" else ph
                zoom = int(round(to * min(1.0, ph / self.SCORP_PULSE_LIT)))
                on = on and ph < self.SCORP_PULSE_LIT
            elif move == "pulse_grow":
                stride = SceneEngine.HEARTBEAT_STRIDE_BEATS[speed] * beat_s
                split = self.TURNS.get(name)
                if split is not None and hasattr(eng, "_beat_frac"):
                    # On the swivel lasers' and the AMKI's own laser turn (TURNS), every Scorpion
                    # in the same frame ("The Scorpion lasers and the overhead lasers seem to be
                    # out of sync on heartbeat ... I want the laser aspect to all light up
                    # together", 2026-11-15). It used to light for the first 75% of the stride
                    # while they lit in the 55-95% turn, so it was lit when they were dark. The
                    # shape grows from its small start across the turn.
                    f = eng._beat_frac(stride)
                    ph = (f - split[1]) / max(1e-6, split[2] - split[1])
                    in_turn = 0.0 <= ph < 1.0
                    zoom = int(round(to * (1.0 - min(1.0, max(0.0, ph)))))
                    on = on and in_turn
                else:
                    ph = eng._beat_frac(stride) if hasattr(eng, "_beat_frac") else (t / stride) % 1.0
                    zoom = int(round(to * (1.0 - min(1.0, ph / self.SCORP_PULSE_LIT))))
                    on = on and ph < self.SCORP_PULSE_LIT
            elif move == "flat":
                up = mid
            if not getattr(dmx, "scorp_glide_on", True):
                up = mid                # Devices "Up/down" off: one plane, at straight out
            if not dmx.scorp_lasers_on:
                on = False
            strobe = 0
            if colour_kind == "multi":
                col = 255
                strobe = self.SCORP_PROGRAM_SPEED
            else:
                col = DmxOutput.SCORP_COLOUR[self._scorp_colour(st, now, pick)]
                if colour_kind == "strobe":
                    strobe = 5 + int(round(250 * self.SCORP_STROBE[speed]))
            if on:
                self.scorp_lit.add(st)
            pan = DmxOutput.SCORP_AIM_MID
            if shapes_on:
                # Shapes mode: the scene's one shape, turning slowly on the spot (pan = rotation,
                # seen by eye 2026-11-05).
                shape = self.SCORP_SHAPES_ALT.get(name, shape)
                pan = DmxOutput.SCORP_AIM_DMX(60.0 * (2.0 * self._tri(t / 17.0 + off) - 1.0))
            dmx.set_scorp(st, pattern=DmxOutput.SCORP_PAT_DMX(self.SCORP_SHAPES[shape]),
                          colour=col if on else 0, strobe=strobe, zoom=zoom,
                          pan=pan, tilt=DmxOutput.SCORP_AIM_DMX(up),
                          xroll=0, yroll=0, zroll=0)

    def _turn(self, name):
        """(laser on, light on) right now for a TURNS scene, or None for any other scene. The
        step is the scene's TURN_STEP_BEATS (its own flash clock), else the laser patterns' own
        (SPEED_BEATS / LASER_STEP_DIV beats), on the beat grid."""
        split = self.TURNS.get(name)
        if split is None:
            return None
        eng = self.engine
        beat_s = max(0.25, min(2.0, eng.tap.beat_seconds))
        speed = max(0, min(3, eng.scene_speeds.get(name, 1)))
        steps = self.TURN_STEP_BEATS.get(name)
        step_b = getattr(SceneEngine, steps)[speed] if steps else SceneEngine.SPEED_BEATS[speed] / self.LASER_STEP_DIV
        f = eng._beat_frac(beat_s * step_b)
        return split[1] <= f < split[2], f < split[0]

    def _laser(self, pattern, name, start, side, now):
        """Is head `start` (on side +1/-1) lasering right now under `pattern`?"""
        eng = self.engine
        if pattern in ("solid", "top"):    # top: gated on the final tilt in _tick
            return True
        beat_s = max(0.25, min(2.0, eng.tap.beat_seconds))
        if pattern == "twinkle":
            on, until = self._twinkle.get(start, (False, 0.0))
            if now >= until:
                on = random.random() < self.LASER_TWINKLE_ON.get(name, 0.5)
                until = now + max(self.LASER_MIN_S, random.uniform(0.3, 1.5) * beat_s)
                self._twinkle[start] = (on, until)
            return on
        if pattern == "follow":
            return self._lit(start) >= self.LASER_FOLLOW_AT.get(name, self.LASER_FOLLOW_V)
        if pattern == "recolor":
            rgb = self._rgb(start)
            last, t = self._recolor.get(start, (rgb, -1e9))
            if sum(abs(a - b) for a, b in zip(rgb, last)) >= self.LASER_RECOLOR_MIN:
                t = now
            self._recolor[start] = (rgb, t)
            return now - t < self.LASER_RECOLOR_S
        if pattern == "hit":                # with each launch of the scene's hit
            spec = self.HEAD_MOVES.get(name, {})
            if spec.get("block") != "hit":
                return False
            period = beat_s * spec["beats"] / self._pace(name)
            team = self._team(_DMX[0]) if _DMX[0] is not None else {}
            lag = self._sign_lag(spec, *team[start])[1] if start in team else 0.0
            return ((eng._beat_frac(period) - lag) % 1.0) * period < self.LASER_MIN_S
        speed = max(0, min(3, eng.scene_speeds.get(name, 1)))
        step_s = beat_s * SceneEngine.SPEED_BEATS[speed] / self.LASER_STEP_DIV
        k = eng._beat_index(step_s)
        if pattern == "blip":
            turn = self._turn(name)
            if turn is not None:
                return turn[0]
            return eng._beat_frac(step_s) < self.LASER_BLIP.get(name, self.LASER_BLIP_DEFAULT)
        if pattern == "pingpong":
            return (k % 2 == 0) == (side > 0)
        if pattern == "together":
            return k % 2 == 0
        return False

    def _loop(self):
        last = time.monotonic()
        while True:
            dmx = _DMX[0]
            heads = bool(dmx is not None and dmx.head_starts and dmx.enabled and dmx.any_heads_on)
            amki = bool(dmx is not None and dmx.amki_start and dmx.enabled)
            hexes = bool(dmx is not None and dmx.hex_starts and dmx.enabled)
            scorps = bool(dmx is not None and dmx.scorp_starts and dmx.enabled)
            if not scorps:
                self.scorp_lit = set()
            if not heads:
                self.pos = {}
                self.laser_on = False
                self.laser_starts = set()
            if not heads and not amki and not hexes and not scorps:
                time.sleep(1.0)
                last = time.monotonic()
                continue
            _loop_cpu("heads")
            now = time.monotonic()
            dt = min(0.2, now - last)
            last = now
            try:
                if heads:
                    self._tick(dmx, now, dt)
                if amki:
                    self._tick_amki(dmx, now, dt)
                if hexes:
                    self._tick_hex(dmx)
                if scorps:
                    self._tick_scorp(dmx, now)
            except Exception as e:      # noqa: BLE001 -- one bad tick must not stop the heads
                if not self._warned:
                    self._warned = True
                    _crash_log("HEADS tick failed: %r" % (e,))
                time.sleep(0.5)
            time.sleep(max(0.005, 1.0 / self.HZ - (time.monotonic() - now)))

    def _hit(self, spec, frac):
        """0..1 kick envelope at `frac` (0..1) through one hit period: up in 8% of it, then a
        slow fall. `double`: a second, smaller kick right after (lub-dub)."""
        def one(u):
            if u < 0.0:
                return 0.0
            if u < 0.08:
                return self._ease(u / 0.08)
            return (1.0 - min(1.0, (u - 0.08) / 0.92)) ** 2
        e = one(frac)
        if spec.get("double"):
            e = max(e, 0.7 * one(frac - 0.2))
        return e

    def _waypoint(self, spec, key, i):
        """Drift / hop: the i-th random spot (pan, tilt) for heads sharing `key`."""
        pc, ps = spec["pan"]
        lc, ls = self._low if "lows" in spec and self._low else spec["lean"]
        if spec.get("gather") and i % 2 == 1:   # all meet: the left half leans in, right mirrors
            return 90.0, lc
        r = self._rng(self.scene, key, i)
        return pc + r.uniform(-ps, ps), lc + r.uniform(-ls, ls)

    # Each pass of a repeating move leans a little differently -- higher, lower, back -- so a
    # scene evolves without changing what it is ("change a parameter on the next pass, such as
    # scanning higher or scanning lower ... not rotational changes, just angle up", 2026-10-16).
    # Degrees added to the lean, one entry per pass. A move near either end of the tilt range
    # only goes the way it has room for. Fixed-lean spins, the pendulum and orbits; not the
    # spins that already vary (rise / vary) nor the saved-spot scenes.
    LEAN_STEPS = (0.0, 10.0, 20.0, 10.0, 0.0, -10.0, -20.0, -10.0)

    def _lean_step(self, base, i):
        if self.scene in self.SPOT_SCENES:
            return 0.0
        o = self.LEAN_STEPS[i % len(self.LEAN_STEPS)]
        top = max(abs(x) for x in self.LEAN_STEPS)
        if base + top > self.MAX_TILT_DEG:
            return -abs(o)
        if base - top < 0.0:
            return abs(o)
        return o

    def _lean_drift(self, base, cyc):
        """_lean_step eased from one pass to the next (cyc = passes, fractional)."""
        j = int(math.floor(cyc))
        a, b = self._lean_step(base, j), self._lean_step(base, j + 1)
        return a + (b - a) * self._ease(cyc - j)

    def _opening_left(self, spec, now):
        """0 while a scene's opening (`opening` laps after its entry) is playing, then 0..1 over
        the lap after it, 1 once it is over. Lightsabers' heads swing together, then split."""
        open_s = self.ENTRY_S + float(spec["opening"]) * getattr(self, "_cycle_s", 4.0)
        return max(0.0, min(1.0, (now - self.glide_t0 - open_s) / getattr(self, "_cycle_s", 4.0)))

    def opening_now(self, now):
        """True while the current scene is in its opening (see _opening_left)."""
        spec = getattr(self, "spec", None) or {}
        return bool(spec.get("opening")) and \
            now - self.glide_t0 < self.ENTRY_S + float(spec["opening"]) * getattr(self, "_cycle_s", 4.0)

    def _spin_lean(self, spec, key, lap):
        lo, hi = spec["lean"]
        mode = spec.get("mode", "fixed")
        if mode == "rise":          # starts low (a big lean) and rises lap by lap, 4 laps a round
            return hi - (hi - lo) * (lap % 4) / 3.0
        if mode == "vary":
            return self._rng(self.scene, key, lap).uniform(lo, hi)
        return hi + self._lean_step(hi, lap)      # changes in the dark snap back

    def _min_cycle_s(self, spec):
        """The shortest a cycle of `spec` may take so its lit beam never travels faster than
        LIT_MAX_DEG_S (the peak speed of each block, worked out from its shape), and so a
        dark move still gets its fade, move and wait."""
        speed = max(0, min(3, getattr(self.engine, "scene_speeds", {}).get(self.scene, 1)))
        v = float(spec.get("lit_max", self.LIT_MAX_DEG_S)) * self.LIT_MAX_SPEED_MULT[speed]
        block = spec["block"]
        if block == "orbit":
            return 2.0 * math.pi * math.hypot(spec["pan"], spec["nod"] * spec.get("ratio", 1)) / v
        if block == "drift":
            return (3.0 * math.hypot(spec["pan"][1], spec["lean"][1])
                    + 2.0 * math.pi * math.hypot(*self.DRIFT_CIRCLE)) / v
        if block == "swing":
            return 2.0 * math.pi * spec["amp"] / v
        if block == "spiral":
            rp = spec["r"][1] / max(0.35, math.sin(math.radians(spec["lean"])))
            return 2.0 * math.pi * rp * (spec["turns"] + spec["back"]) / v
        if block == "liss":
            return 2.0 * math.pi * math.hypot(3.0 * spec["pan"], 2.0 * spec["nod"]) / v
        if block == "sway":
            return 2.0 * math.pi * spec["pan"] * self.SWAY_RATE[1] / v
        if block == "spin":
            if spec.get("kind") == "pendulum":
                return 6.0 * self._spin_r(spec) / v
            return max(4.0 * self._spin_r(spec) / v + self._dark_s("spin"),
                       self._dark_s("spin") / (1.0 - self.LIT_SHARE_MIN))
        if block in ("stroke", "hop"):
            share = self.LIT_SHARE_HOP if block == "hop" else self.LIT_SHARE_MIN
            return max(self.LIT_MIN_S + self._dark_s(block),
                       self._dark_s(block) / (1.0 - share))
        return 0.0                      # sweep: caps its own rate (_sweep)

    def _dark_s(self, block):
        """Seconds of a dark move's cycle that are dark: fade, the move, the still wait."""
        return self.DARK_FADE_S + self.DARK_MOVE_S[block] + self.DARK_WAIT_S

    def _lit_share(self, block):
        """Share of the current cycle (self._cycle_s) a dark-moving block spends lit."""
        return max(0.3, 1.0 - (self.DARK_MOVE_S[block] + self.DARK_WAIT_S) / self._cycle_s)

    def _spin_r(self, spec):
        """How far a spin swings either side of the audience: its row's `pan`, but no further
        than the travel left on the short side once the aim is added (the head turned furthest decides for all), so a mirrored pair turns
        opposite and equal round the audience line and neither reaches its end stop."""
        return min(float(spec["pan"]), self.MAX_PAN_DEG - self._aim_most)

    # Radar's sweep (2026-10-18, "make the swivels follow the radar in the spin. When not able to
    # keep spinning, turn off and reset to new position. Ideally one on at all times"). Shorter
    # than a spin's dark move so a head is lit more than half the time even at Fast; the motor
    # covers the ~350 degree jump back in SWEEP_MOVE_S. All GUESSES.
    SWEEP_FADE_S, SWEEP_MOVE_S, SWEEP_WAIT_S = 0.15, 0.6, 0.4

    def _sweep(self, spec, k, n, now, beat_s, eng):
        """(pan, beam) of Radar's sweep: lit, turning one way at the wedge's own rate (a turn
        every SPEED_BEATS * 2 beats, as _radar_loop), from one end of the travel to the other;
        then dark, a fast jump back, a still wait, and again. The heads are spread evenly
        through that cycle, so their jumps never land together and -- while a head is lit more
        than 1/n of the time -- one is always on. The rate is capped at the lit-speed limit, so
        at Ultra the heads turn a little slower than the wedge. Integrated once per tick, so a
        tempo or speed change bends the motion instead of jumping it."""
        R = self._spin_r(spec)
        speed = max(0, min(3, getattr(eng, "scene_speeds", {}).get(self.scene, 1)))
        v = float(spec.get("lit_max", self.LIT_MAX_DEG_S)) * self.LIT_MAX_SPEED_MULT[speed]
        turn_s = beat_s * SceneEngine.SPEED_BEATS[speed] * 2.0
        w = min(360.0 / max(0.1, turn_s), v)                 # degrees a second, lit
        dark_s = self.SWEEP_MOVE_S + self.SWEEP_WAIT_S
        lit_s = 2.0 * R / w
        cyc_s = lit_s + dark_s
        t_last = getattr(self, "_sweep_t", None)
        if t_last != now:
            if t_last is not None and 0.0 < now - t_last < 1.0:
                self._sweep_cyc = getattr(self, "_sweep_cyc", 0.0) + (now - t_last) / cyc_s
            self._sweep_t = now
        c = ((getattr(self, "_sweep_cyc", 0.0) + k / float(max(1, n))) % 1.0) * cyc_s
        if c < lit_s:
            return -R + w * c, (0.0 if c > lit_s - self.SWEEP_FADE_S else 1.0)
        f = self._ease(min(1.0, (c - lit_s) / self.SWEEP_MOVE_S))
        return R - 2.0 * R * f, 0.0

    def _spin(self, spec, k, n, sign, key, lag, now, beat_s):
        """(pan, tilt, beam, lap, u) of a spin; u = how far through its lap (0..1)."""
        R = self._spin_r(spec)
        if spec.get("kind") == "pendulum":
            u = (self.phase - lag) % 1.0
            f = self._ease(1.0 - abs(2.0 * u - 1.0))
            pan = sign * (-R + 2.0 * R * f)
            tilt = (spec["lean"] + (self._lean_drift(spec["lean"], self.phase - lag)
                                    if spec.get("steps", True) else 0.0)
                    + spec.get("nod", 0) * math.sin(4.0 * math.pi * u))
            if spec.get("steady"):
                return pan, tilt, 1.0, 0, u
            e = (1.0 - self.engine._beat_frac(beat_s)) ** 2
            return pan, tilt, self.DISCO_FLOOR + (1.0 - self.DISCO_FLOOR) * e, 0, u
        # heads take turns a lap apart; `sync` (Mirror): the same lap, reflected; `half`: every
        # other head half a lap on; `reverse`: each lit turn the other way round
        cyc = self.phase - (lag if spec.get("sync") else k / float(max(1, n)))
        if spec.get("half"):
            half = 0.5 * (k % 2)
            if spec.get("opening"):     # together first, then the offset eases in over a lap
                half *= self._ease(self._opening_left(spec, now))
            cyc -= half
        if spec.get("reverse"):
            sign = -sign
        lap = int(math.floor(cyc))
        u = cyc - lap
        S = self._lit_share("spin")
        lean = self._spin_lean(spec, key, lap)
        if u < S:
            f = u / S
            f -= 0.5 * math.sin(2.0 * math.pi * f) / (2.0 * math.pi)   # soft ends, never stopped
            pan = sign * (-R + 2.0 * R * f)
            # lit the whole turn, fading out (still turning) just before its end
            beam = 1.0 if u < S - self.DARK_FADE_S / self._cycle_s else 0.0
            return pan, lean, beam, lap, u
        # dark: a fast snap back, then a still wait so the motor arrives before the next lap
        f = self._ease((u - S) * self._cycle_s / self.DARK_MOVE_S["spin"])
        pan = sign * (R - 2.0 * R * f)
        tilt = lean + (self._spin_lean(spec, key, lap + 1) - lean) * f
        return pan, tilt, 0.0, lap, u

    def _station(self, spec, sign, d):
        """(pan, tilt, beam) of point-and-stay. The inner pair turns a little less than the outer, so four
        beams fan out instead of doubling up."""
        spots, w = spec["spots"], 1.0 if d else 0.65
        cyc = self.phase - self._station0
        i = 0 if spec.get("stay") else max(0, int(math.floor(cyc)))
        t = max(0.0, cyc - i) * self._cycle_s
        first = i == 0 or spec.get("again")

        def spot(j):
            pan, lean = spots[j % len(spots)]
            return pan * w, float(lean)

        def enter(j, f):
            """Place j's flourish, f = 0..1; it ends still, exactly on the place."""
            pan, lean = spot(j)
            e, left = self._ease(f), (1.0 - self._ease(f))
            kind = spec["intro"]
            if kind == "sweep":         # from the far side, up over the top and down into place
                far = -85.0 if pan >= 0.0 else 85.0
                return far + (pan - far) * e, lean - 35.0 * math.sin(math.pi * e)
            if kind == "fan":           # from upright, unfolding down and out
                return pan + (90.0 if pan <= 0.0 else -90.0) * left, lean - (lean - 8.0) * left
            r = 28.0 * left
            if kind == "spiral":        # circles winding in
                r = 45.0 * left
                a = 4.0 * math.pi * f
                return pan + r * math.sin(a), lean + r * (math.cos(a) - 1.0) / 2.0
            return pan - 2.2 * r * math.sin(3.0 * math.pi * f), lean - r     # settle: swings, smaller each time

        if t < self.STATION_IN_S and first:
            pan, tilt = enter(i, t / self.STATION_IN_S)
            return pan * sign, tilt, 1.0
        dark = t - (self._cycle_s - self._dark_s("spin"))
        if dark < 0.0 or spec.get("stay"):
            pan, tilt = spot(i)
            return pan * sign, tilt, 1.0
        a, b = spot(i), enter(i + 1, 0.0) if spec.get("again") else spot(i + 1)
        f = self._ease((dark - self.DARK_FADE_S) / self.DARK_MOVE_S["spin"])
        return (a[0] + (b[0] - a[0]) * f) * sign, a[1] + (b[1] - a[1]) * f, 0.0

    def _stroke(self, k, n, side, eng):
        """Everywhere: (pan, tilt, beam) of the arc through the zone being lit. The heads are
        1/n of a cycle apart so they don't all go dark at once."""
        cyc = self.phase - k / float(max(1, n))
        m = int(math.floor(cyc))
        u = cyc - m

        def centre(i):
            if i not in self._stroke_c:
                loc = getattr(eng, "_everywhere_loc", None)
                self._stroke_c[i] = self.AIM.get(loc, self.AIM["front"])
                for old in [j for j in self._stroke_c if j < i - 2]:
                    del self._stroke_c[old]
            return self._stroke_c[i]

        def arc(i, f):
            cp, ct = centre(i)
            return (cp + side * self.spec.get("width", self.STROKE_PAN) * (2.0 * f - 1.0),
                    ct - self.STROKE_LIFT * math.sin(math.pi * f))
        if self.spec.get("lit"):        # half the cycle over the zone, half crossing to the next, lit throughout
            if u < 0.5:
                pan, tilt = arc(m, 2.0 * u)
            else:
                f = self._ease(2.0 * u - 1.0)
                (p0, t0), (p1, t1) = arc(m, 1.0), arc(m + 1, 0.0)
                pan, tilt = p0 + (p1 - p0) * f, t0 + (t1 - t0) * f
            return pan, tilt, 1.0
        A = self._lit_share("stroke")
        if u < A:
            pan, tilt = arc(m, u / A)
            return pan, tilt, 1.0 if u < A - self.DARK_FADE_S / self._cycle_s else 0.0
        f = self._ease((u - A) * self._cycle_s / self.DARK_MOVE_S["stroke"])
        (p0, t0), (p1, t1) = arc(m, 1.0), arc(m + 1, 0.0)
        return p0 + (p1 - p0) * f, t0 + (t1 - t0) * f, 0.0

    def _posed(self, start, k, n, side, d, now, beat_s, eng):
        """_scene_pose turned into the head's real frame: the aim added, and a zone centre past
        the back taken the other way round."""
        spec = self.spec
        pan, tilt, want = self._scene_pose(start, k, n, side, d, now, beat_s, eng)
        aim = self.aim_of(start)
        pan += aim
        if "az" in spec and spec["block"] in ("orbit", "swing", "spiral", "liss"):
            # a zone centre turned past the back (Background: 180 + 45) is the same
            # direction the other way round, inside the travel
            c = spec["az"] * self._sign_lag(spec, k, n, side, d)[0] + aim
            pan += -360.0 if c > 180.0 else 360.0 if c < -180.0 else 0.0
        return pan, tilt, want

    RANGE_CYCLES, RANGE_STEPS = 4, 100      # how a limited head measures a scene's pan range
    FOLD_MIN_DEG = 5.0          # a lean this far past upright counts as facing the other way

    @classmethod
    def _faces_inside(cls, pan, lo, hi):
        """Is the direction `pan` (any turn of it) inside the limits [lo, hi]?"""
        return any(lo <= pan + m <= hi for m in (-720.0, -360.0, 0.0, 360.0, 720.0))

    def _pan_range(self, start, k, n, side, d, now, beat_s, eng, lim):
        """(lo, hi, fold): the pan the current scene's move sweeps on this head (real frame),
        and whether its leans past upright must fold back -- a lean past upright faces pan + 180,
        so fold when any of those, once squeezed, would face outside the limits `lim`. Measured once
        per scene by running the move ahead RANGE_CYCLES cycles with every bit of state put
        back afterwards, so the live move never notices. Random-waypoint moves (Drift) can wander
        a little past it; _squeeze's final clamp keeps those inside the limits anyway.

        The run happens on a throwaway copy (its dicts, sets and lists copied too), never on
        self: the HTTP threads write self (Pointing, Disco Ball, spots) at any moment, and a
        save-and-restore of self would undo a write that landed mid-measure."""
        key = (self.scene, start, self.aim_of(start), tuple(lim))
        cache = self.__dict__.setdefault("_range_cache", {})
        if key in cache:
            return cache[key]
        poses = self._probe_poses(start, k, n, side, d, now, beat_s, eng)
        a, b = min(p for p, _ in poses), max(p for p, _ in poses)
        sq = self._squeeze(a, b, lim[0], lim[1])
        fold = any(t < -self.FOLD_MIN_DEG and not self._faces_inside(sq(p) + 180.0, *lim)
                   for p, t in poses)
        cache[key] = (a, b, fold)
        return cache[key]

    def _tilt_range(self, start, k, n, side, d, now, beat_s, eng):
        """(least, most): how far from upright the current scene's move leans this head, measured the same way
        as _pan_range."""
        ts = [abs(t) for _, t in self._probe_poses(start, k, n, side, d, now, beat_s, eng)]
        return min(ts), max(ts)

    def _probe_poses(self, start, k, n, side, d, now, beat_s, eng):
        """[(pan, tilt)] along RANGE_CYCLES cycles of the scene's move on this head, cached per scene, head and aim."""
        key = ("poses", self.scene, start, self.aim_of(start), self._aim_most)
        cache = self.__dict__.setdefault("_range_cache", {})
        if key in cache:
            return cache[key]
        probe = object.__new__(type(self))
        probe.__dict__.update({kk: (v.copy() if isinstance(v, (dict, set, list)) else v)
                               for kk, v in list(self.__dict__.items())})
        phase0 = probe.phase
        cyc_s = float(getattr(probe, "_cycle_s", 0.0) or 4.0)
        poses = []
        for j in range(self.RANGE_CYCLES * self.RANGE_STEPS + 1):
            f = j / float(self.RANGE_STEPS)
            probe.phase = phase0 + f
            poses.append(probe._posed(start, k, n, side, d, now + f * cyc_s, beat_s, eng)[:2])
        cache[key] = poses
        return poses

    def _fold_tilt(self, tilt):
        """A lean past upright, folded back for a head whose limits forbid facing the other way.
        A pendulum (Shift, Rainbow: tilt = amp * sin) is stretched onto the allowed side -- 0 to
        amp, one smooth swing per cycle, so it goes out AND back. abs() bounced it off upright at
        double speed, which read as "swings up but not back" (2026-11-28). Other moves: abs()."""
        spec = self.spec
        if spec.get("block") == "swing":
            amp = float(spec["amp"])
            return (max(-amp, min(amp, tilt)) + amp) / 2.0
        return abs(tilt)

    def _scene_pose(self, start, k, n, side, d, now, beat_s, eng):
        """(pan, tilt, beam 0..1) the scene's move wants for one head right now."""
        spec = self.spec
        sign, lag, key = self._sign_lag(spec, k, n, side, d)
        block = spec["block"]
        self._lap = 0
        if block == "orbit":
            w = 2.0 * math.pi * (self.phase - lag)
            pan = spec["az"] + spec["pan"] * math.sin(w)
            ratio = spec.get("ratio", 1)     # 1: a circle; 2: a figure-8 (never both ends at once)
            tilt = spec["lean"] + spec["nod"] * (math.cos(w) if ratio == 1 else math.sin(ratio * w))
            if spec.get("steps", True):      # off: hold the lean (Layers' low fan)
                tilt += self._lean_drift(spec["lean"], self.phase - lag)
            return pan * sign, tilt, 1.0
        if block == "spiral":
            # Core (2026-10-18): from a small circle on the back wall, circles growing steadily
            # bigger over `turns`, then a quick dark collapse back to the small one, and again.
            # Mirrored, so the two sides of the stage turn opposite ways. Pan is stretched by
            # 1/sin(lean) so the circle lands round on the wall rather than squashed.
            turns, back = float(spec["turns"]), float(spec["back"])
            r0, r1 = spec["r"]
            cyc = (self.phase - lag) * (turns + back)      # circles so far
            m = cyc % (turns + back)
            if m < turns:
                r, beam = r0 + (r1 - r0) * (m / turns), 1.0
            else:
                r, beam = r1 + (r0 - r1) * self._ease((m - turns) / back), 0.0
            w = 2.0 * math.pi * cyc
            sq = max(0.35, math.sin(math.radians(spec["lean"])))
            return ((spec["az"] + (r / sq) * math.sin(w)) * sign,
                    spec["lean"] + r * math.cos(w), beam)
        if block == "liss":
            # Ghosts (2026-10-18): a Lissajous figure, pan 3 times round for every 2 of tilt, so
            # the beam traces a slow knotted loop that only repeats once a cycle.
            w = 2.0 * math.pi * (self.phase - lag)
            return ((spec["az"] + spec["pan"] * math.sin(3.0 * w)) * sign,
                    spec["lean"] + spec["nod"] * math.sin(2.0 * w + math.pi / 4.0), 1.0)
        if block == "sway":             # Stars: straight up, each head its own slow swing
            lo, hi = self.SWAY_RATE
            mult = self._rng("sway", key).uniform(lo, hi)
            w = 2.0 * math.pi * (self.phase * mult - lag)
            return spec["pan"] * math.sin(w), spec["lean"], 1.0
        if block == "swing":            # Rainbow: a pendulum arc in one upright plane
            w = 2.0 * math.pi * (self.phase - lag)
            pan = spec["az"]
            if spec.get("side"):        # Shift: the swing line drifts side to side
                pan += spec["side"] * math.sin(w / spec.get("side_swings", 4.0))
            return pan * sign, spec["amp"] * math.sin(w), 1.0
        if block == "drift":
            cyc = self.phase - lag
            j = int(math.floor(cyc))
            pts = [self._waypoint(spec, key, i) for i in range(j - 1, j + 3)]
            pan, tilt = self._catmull(*pts, cyc - j)
            # plus a small circle on top, so even where the curve turns round it never stops
            w = 2.0 * math.pi * cyc
            pan += self.DRIFT_CIRCLE[0] * math.sin(w)
            tilt += self.DRIFT_CIRCLE[1] * math.cos(w)
            return pan * sign, max(5.0, tilt), 1.0
        if block == "sweep":
            pan, beam = self._sweep(spec, k, n, now, beat_s, eng)
            return pan * sign, spec["lean"], beam
        if block == "spin":
            pan, tilt, beam, self._lap, u = self._spin(spec, k, n, sign, key, lag, now, beat_s)
            if spec.get("kind") != "pendulum":
                # Entering the scene: dark, waiting at the start of the first lap it may light,
                # until that lap begins -- so it never shows lit at the old lean ("Siren ... at
                # first it starts at the wrong angle", 2026-10-13) and never swings a whole
                # dark lap back to get there (2026-10-14).
                first = self._lit_from.get(start)
                if first is None:
                    nxt = self._lap + (1 if u > 0.02 else 0)
                    if now - self.glide_t0 >= self.ENTRY_GLIDE_S:
                        self._lit_from[start] = first = nxt
                else:
                    nxt = first
                if self._lap < nxt or first is None:
                    pan, tilt, beam = -self._spin_r(spec) * sign, self._spin_lean(spec, key, nxt), 0.0
            return pan, tilt, beam
        if block == "station":
            return self._station(spec, sign, d)
        if block == "stroke":
            return self._stroke(k, n, side, eng)
        if block == "hop":              # hold lit, fade dark, move dark, wait still, light up
            cyc = self.phase
            m = int(math.floor(cyc))
            u = cyc - m
            p0, p1 = self._waypoint(spec, key, m), self._waypoint(spec, key, m + 1)
            L = self._lit_share("hop") - self.DARK_FADE_S / self._cycle_s
            f = self._ease((u - L - self.DARK_FADE_S / self._cycle_s)
                           * self._cycle_s / self.DARK_MOVE_S["hop"])
            pan, tilt = p0[0] + (p1[0] - p0[0]) * f, p0[1] + (p1[1] - p0[1]) * f
            return pan * sign, tilt, 1.0 if u < L else 0.0
        if block == "hit":
            period = beat_s * spec["beats"] / self._pace(self.scene)
            frac = (eng._beat_frac(period) - lag) % 1.0
            e = self._hit(spec, frac)
            # the kick is the fast part: launch it dark, light it for the slow fall back
            return spec["az"] * sign, spec["lean"] + spec["kick"] * e, 0.0 if frac < 0.1 else 1.0
        if block == "follow":
            return spec["az"], self._follow_tilt(start, spec), 1.0
        if block == "ripple":
            # Ripple (2026-12-08, "move left to right, right to left, front to back during their
            # lit second"): while the wave's ripple is lit on this head it sweeps the beam the way
            # the wave runs, left / right by pan, front / back by lean; between ripples it waits.
            rip = getattr(eng, "_ripple_head", {}).get(start)
            last = self._rip_last.get(start, (spec["az"], spec["lean"]))
            if rip is not None and rip[2]:
                prog, way = rip[0], rip[1]
                u = 2.0 * self._ease(prog) - 1.0         # -1 .. +1 over the sweep
                if way == 0 or way == 1:
                    u = u if way == 0 else -u
                    want = spec["az"] + spec["pan"] * u, spec["lean"]
                else:
                    u = u if way == 2 else -u
                    want = spec["az"], spec["lean"] + spec["lean_sweep"] * u
            else:
                want = last
            # low-pass: the head chases the wanted pose with a ~0.7 s lag, so a sweep is a smooth
            # medium-fast travel and never a snap (2026-12-08)
            # 2026-12-08 again ("glitchy, needs to move like 4x slower"): two filters in a row,
            # each ~1.4 s, so the head eases in and out (about 2.8 s to settle) and never snaps.
            a_ = 1.0 / (self.HZ * 1.4)
            mids = self.__dict__.setdefault("_rip_mid", {})
            mid = mids.get(start, last)
            mid = mid[0] + (want[0] - mid[0]) * a_, mid[1] + (want[1] - mid[1]) * a_
            mids[start] = mid
            last = last[0] + (mid[0] - last[0]) * a_, last[1] + (mid[1] - last[1]) * a_
            self._rip_last[start] = last
            return last[0], last[1], 1.0
        return spec.get("pan", 0) * sign, spec.get("lean", 0), 1.0

    @staticmethod
    def _hue_name(rgb):
        """The ring colour nearest an (r, g, b): white, red, yellow, green, cyan, blue, magenta;
        None when it is (nearly) black."""
        mx, mn = max(rgb), min(rgb)
        if mx < 8:
            return None
        if mn / float(mx) > 0.55:
            return "white"
        h = colorsys.rgb_to_hsv(*(c / 255.0 for c in rgb))[0] * 360.0
        if h < 20 or h >= 330:
            return "red"
        if h < 70:
            return "yellow"
        if h < 160:
            return "green"
        if h < 200:
            return "cyan"
        if h < 260:
            return "blue"
        return "magenta"

    @classmethod
    def _single_name(cls, rgb):
        """_hue_name narrowed to the four growing rings (RING_SINGLE): cyan to green or blue,
        purple to blue, pink to red, whichever is nearer."""
        name = cls._hue_name(rgb)
        if name not in ("cyan", "magenta"):
            return name
        h = colorsys.rgb_to_hsv(*(c / 255.0 for c in rgb))[0] * 360.0
        if name == "cyan":
            return "green" if h < 180 else "blue"
        return "blue" if h < 295 else "red"

    def _ring_turn_s(self, speed):
        """Seconds one ring turn takes at ch12 `speed` (timed on the head, see RING_TURN_S)."""
        slow, flat = 1.0 / self.RING_TURN_S, self.RING_FLAT_SPEED
        v1, t1 = self.RING_TURN_FAST
        rate = slow + max(0.0, speed - flat) * (1.0 / t1 - slow) / (v1 - flat)
        return self.RING_TURN_HOLD / rate

    def _ring_pattern(self, name, start, dmx, now, speed, beat_s):
        """ch11 for every head's ring: the scene's one pattern (RING_BREATHE), or the colour the
        scene paints the lead head `start` (white for bright white) from its RING_MATCH family,
        held for a whole turn before it may change; then its counter-spinning twin every other
        RING_TWIN_BEATS."""
        fixed = self.RING_BREATHE.get(name)
        if isinstance(fixed, int):
            want = fixed
        else:
            fam = self.RING_MATCH.get(name, self.RING_COLOUR)
            if fixed == "pair":
                # Siren: its main hue, not the head's colour (that flips to the opposite)
                hs = getattr(self.engine, "_siren_hs", None)
                if hs is None:
                    rgb = tuple(c / 255.0 for c in getattr(self.engine, "live_color", (255, 0, 0)))
                    hs = colorsys.rgb_to_hsv(*rgb)[:2]
                hue = self._hue_name(SceneEngine._hue_rgb(hs[0], hs[1]))
                fam = self.RING_PAIR
            elif self.HEAD_FULL.get(name) in ("white", "full") or name in self.WHITE_LED:
                hue = "white"
            else:
                rgb = self._rgb(start)      # the scene's colour now; its last lit one if dark
                rgb = rgb if max(rgb) >= 8 else dmx._head_last.get(start, rgb)
                if fixed == "single":
                    hue, fam = self._single_name(rgb), self.RING_SINGLE
                else:
                    hue = self._hue_name(rgb)
            cur = self._ring
            if hue is None:
                want = cur[0] if cur else fam["green"]
            else:
                want = fam[hue]
            cur = self._ring
            hold = max(self._ring_turn_s(speed), self.RING_HOLD_MIN_S)
            if cur is None or (cur[0] != want and now - cur[1] >= hold):
                self._ring = cur = (want, now)
            want = cur[0]
        if want in self.RING_TWIN and name not in self.RING_NO_TWIN and (self.engine._beat_index(beat_s)
                                       // self.RING_TWIN_BEATS) % 2:
            want = self.RING_TWIN[want]
        return want

    def _ring_breathe(self, now, band=None):
        """ch12 for a RING_BREATHE scene: fastest at the scene's start, slowest half a
        RING_BREATHE_S later, back to fastest. `band` is (slowest, fastest)."""
        lo, hi = band or self.RING_BREATHE_RANGE
        c = 0.5 + 0.5 * math.cos(2.0 * math.pi * (now - self.glide_t0) / self.RING_BREATHE_S)
        return int(round(lo + (hi - lo) * c))

    def _follow_tilt(self, start, spec):
        """Split: how far head `start` leans toward the wipe front (+ = right), eased so a
        bulb-slow front stepping from light to light still reads as one smooth sweep."""
        eng = self.engine
        try:
            idx = eng.light_map.index("dmx:%d" % start)
            hx = eng._slot_xy[eng._dev_slot_list(idx)[0]][0]
            fx = eng._split_front_x
            span = eng._field_extents()[5]
        except (ValueError, IndexError, AttributeError, TypeError):
            return self._follow.get(start, 0.0)
        off = max(-1.0, min(1.0, (fx - hx) / float(span) * spec["gain"]))
        want = spec["reach"] * off
        cur = self._follow.get(start, want)
        cur += (want - cur) * min(1.0, 1.0 / (self.HZ * self.FOLLOW_S))
        self._follow[start] = cur
        return cur

    def _tick(self, dmx, now, dt):
        eng = self.engine
        name = getattr(eng, "current", None) or "off"     # None until the engine is built
        self._tick_now = now
        if name != self.scene:
            self._scene_changed(name, now, dmx)
        spec = self.spec
        block = spec["block"]
        beat_s = max(0.25, min(2.0, eng.tap.beat_seconds))
        self.beats += dt / beat_s
        # The tap chase (holding the playing scene): the same move, faster (HOLD_SPEED_MULT)
        hold = bool(getattr(eng, "_tapchase_active", False)) and name not in self.NO_X
        dmx.wheel_whip = hold and name == "rainbow"     # Color-Wheel swivels, see WHEEL_WHIP_S
        if name not in self.PATTERN_KEEP:
            dmx.wheel_pattern = self.PATTERNS.get(name, "plain")
        self._hold_w = self._approach(self._hold_w, hold, dt, self.HOLD_IN_S, self.HOLD_OUT_S)
        hold_mult = 1.0 + (self.HOLD_SPEED_MULT - 1.0) * self._ease(self._hold_w)
        if "lows" in spec:
            want = spec["lows"][max(0, min(3, eng.scene_speeds.get(name, 1)))]
            if self._low is None or now == self.glide_t0:
                self._low = want
            elif self._low != want:     # the knob moved: over a second or so
                k = min(1.0, dt / 0.6)
                self._low = tuple(w if abs(w - x) < 0.05 else x + (w - x) * k for x, w in zip(self._low, want))
                self.__dict__["_range_cache"] = {}
        if "beats" in spec:
            surge = spec.get("surge", self.SURGE if block in ("orbit", "drift") else 0.0)
            surge = 1.0 + surge * math.sin(2.0 * math.pi * self.beats / self.SURGE_BEATS)
            rate = self._pace(name) * surge * hold_mult / (spec["beats"] * beat_s)
            rate = min(rate, hold_mult / max(0.1, self._min_cycle_s(spec)))   # lit speed limit
            if "swing_s" in spec:
                rate = surge * hold_mult / spec["swing_s"][max(0, min(3, eng.scene_speeds.get(name, 1)))]
            self._cycle_s = 1.0 / rate
            self.phase += dt * rate
            if self._entry:
                # a reset spin just started: its first lap begins ENTRY_S from now
                self._entry = False
                entry_s = self.ENTRY_S
                if self._rollout is not None:       # the X first, then the first lit lap
                    entry_s += sum(self.ROLLOUT_STAGES)
                self.phase = math.floor(self.phase) + 1.0 - min(1.0, entry_s * rate)
        if block == "station":
            self._cycle_s = (self.STATION_IN_S + spec["hold"][max(0, min(3, eng.scene_speeds.get(name, 1)))] * beat_s / hold_mult
                             + self._dark_s("spin"))
            ro = self._rollout
            if ro is None or now - ro[1] >= sum(self.ROLLOUT_STAGES[:3]):   # (the wake-up X goes first)
                self.phase += dt / self._cycle_s
        if name in self.SPOT_SCENES and self._rollout is None:
            # Stage / Audience / Background (2026-10-18, "move to the desired direction very
            # quickly and in continuous motion to the motion it will be in after"): a short
            # ease-out, fastest at the start, whose speed relative to the moving sway is zero at
            # the end -- so the head carries straight on into the sway without a stop.
            x = min(1.0, max(0.0, (now - self.glide_t0) / self.SPOT_GLIDE_S))
            g = 1.0 - (1.0 - x) ** 3
        else:
            glide_s = self.ENTRY_GLIDE_S if (block == "spin" and spec.get("kind") == "reset") \
                else self.HOLD_GLIDE_S if "swing_s" in spec else self.GLIDE_S
            g = self._ease((now - self.glide_t0) / glide_s)
        # only the swivel rows that are switched on move (the loop runs while ANY row is on)
        team = {s: t for s, t in self._team(dmx).items() if dmx.head_is_on(s)}
        out_of_it = self._sitting_out(dmx, name, team)
        sides = {s: t[2] for s, t in team.items()}
        ring, lasers = self.effects(name, sides, now)
        if not dmx.lasers_on:           # Devices: lasers switched off (set_head enforces it too)
            lasers = {s: False for s in sides}
        laser_fade = self.LASER_FADE.get(name, self.LASER_FADE_S)
        if self.laser_held:
            laser_fade = self.LASER_HELD_FADE_S
        # Hands on: a finger on a head's dot.
        touched = set(getattr(eng, "_ui_highlight", ()) or ())
        lm = list(getattr(eng, "light_map", None) or [])
        hand = {s for s in sides if "dmx:%d" % s in lm and lm.index("dmx:%d" % s) in touched}
        for s in sides:
            self._hand_w[s] = self._approach(self._hand_w.get(s, 0.0), s in hand, dt,
                                             self.HAND_IN_S, self.HAND_OUT_S)
        self._lift_w = self._approach(self._lift_w, self.laser_held, dt,
                                      self.LASER_LIFT_IN_S, self.LASER_LIFT_OUT_S)
        lift = 1.0 - (1.0 - self.LASER_LIFT) * self._ease(self._lift_w)
        role = self.HEAD_ROLE.get(name, "light")
        if role in ("laser_ring", "laser_only") and not dmx.lasers_on:
            # Lasers switched off in Devices: a laser scene's beam lights instead of sitting dark
            # behind lasers that never come ("If swivels laser is disabled, it should replace
            # scenes that don't have any light (such as sparkle) with some light, not
            # necessarily a moving new animation", 2026-10-25). Same move, same ring.
            role = "ring" if role == "laser_ring" else "light"
        if self.held is not None and (self.held[0] != name
                                      or now - self.held[1] > self.HELD_MAX_S):
            self.held = None
        held = self.held is not None and name not in self.HELD_UNLIT
        self._mic_slots(eng, sides, now)
        disco, disco_lit_now = self._disco_reveal(name, team, now)
        self._ov_now = set()
        if self._spots_save_at is not None and now >= self._spots_save_at:
            self._spots_save_at = None
            save_settings_keys(head_spots={n: dict(v) for n, v in self.spots.items()})
    # (Beat Light used to blip both swivels' lasers for 0.15 s on every flash in the Crazy
    # scenes, wherever the heads pointed -- removed 2026-10-31: it fired off the beat clock, not
    # a real kick, and shone in people's eyes; "I'd like to remove this entirely, if its not
    # sophisticated enough". The heads take no part in Beat Light now.)
        # What the wire shows for colour: the white LED alone, the spin's own lighting
        # (the scene's dark moments ignored), Siren's alternating tints, a location scene's
        # full-brightness white or colour.
        dmx.white_only = name in self.WHITE_LED
        dmx.head_hold = block in ("spin", "station")
        waking = self._rollout is not None and self._rollout[0] == name    # the X: full colour too
        # The X's colour when nothing has painted yet (right after a restart a head has no last
        # colour, and the X came out pure white): the engine's live colour instead.
        lc = getattr(eng, "live_color", None)
        try:
            dmx.head_fallback = tuple(int(c) for c in lc) if lc and max(lc) > 0 else (255, 255, 255)
        except (TypeError, ValueError):
            dmx.head_fallback = (255, 255, 255)
        dmx.head_full = "colour" if (held or waking) and self.HEAD_FULL.get(name) not in ("white", "full") \
            else self.HEAD_FULL.get(name)
        # The lasers' scenes: the fog machine's lights go dark too, even after a puff ("so that the lasers can be
        # accentuated", 2026-12-27), while there is a laser swivel to carry the scene. Aurora too, for its rings,
        # and Jellyfish.
        fog_dark = (name in ("aurora", "jellyfish") or (name in self.WHEEL_OFF and dmx.lasers_on)) and any(
            not dmx.is_wheel(s) and "dmx:%d" % s in lm for s in team)
        dmx.fog_lit = self._approach(dmx.fog_lit, not fog_dark, dt, 1.0, 1.0)
        wheels = [s for s in sorted(team) if dmx.is_wheel(s) and "dmx:%d" % s in lm and s not in out_of_it]
        colour = self._colour_tick(dmx, name, now, lc, wheels)
        dmx.wheel_floor = 0.0 if name in self.WHEEL_BLINK else \
            self.WHEEL_FLOOR * float(getattr(eng, "bri_max_wheel", 1.0))
        dmx.rgb_floor = self.WHEEL_FLOOR * float(getattr(eng, "bri_max_head", 1.0)) if name in self.RGB_FLOOR else 0.0
        looks = (dmx.white_only, dmx.head_hold, dmx.head_full, dmx.wheel_slots, dmx.wheel_floor, dmx.rgb_floor)
        if looks != getattr(self, "_looks", None):
            # the colour rules changed under a colour already on the wire: repaint it once, so
            # leaving a location scene can't leave a head stuck at full white
            self._looks = looks
            repaint = True
        else:
            repaint = False
        dark_moves = (block in ("spin", "stroke", "hop", "spiral", "sweep", "station")
                      and spec.get("kind") != "pendulum" and not spec.get("lit"))
        # The real audience is aim_offset_deg from the scene's pan 0 (-45: the user saw +pan turn
        # counter-clockwise, 2026-10-14, confirmed with pose_try). Every pose is turned by it, in the
        # head's own frame, so glides and the rollout start where the head really is. Home
        # ("all", "off") is turned too: straight up, square to the audience ("When I go to all
        # ... I expected this to be 0 degrees", 2026-10-14). Spins are turned as well since
        # 2026-10-16: left at raw 0 they mirrored round a line 45 degrees off the audience
        # ("Mirror is not actually making the swivels rotate in opposite and equal ways");
        # _spin_r shortens their reach instead so the turn can't push them into the stop.
        self._aim = float(dmx.head.get("aim_offset_deg", 0.0) or 0.0)
        self._aim_most = max([abs(self.aim_of(s)) for s in team] or [0.0])
        tempo = 60.0 / beat_s / 120.0
        tints = {s: c for s, c in self._match_tints(dmx, name, colour, wheels, team).items() if s not in hand}
        if name == "siren":
            hs = getattr(eng, "_siren_hs", None)
            if hs is None:
                rgb = tuple(c / 255.0 for c in getattr(eng, "live_color", (255, 0, 0)))
                hs = colorsys.rgb_to_hsv(*rgb)[:2]
            siren = (SceneEngine._hue_rgb(hs[0], hs[1]), SceneEngine._hue_rgb(hue_add(hs[0], 0.5), hs[1]))
            pair = [c for v, *c in DmxOutput.WHEEL_SPLITS if wheels and v == dmx.wheel_slots.get(wheels[0])]
            if pair:
                siren = pair[0]         # flash between the two halves the Color-Wheel swivels show
            per = self.SIREN_FLIPS[max(0, min(3, eng.scene_speeds.get("siren", 1)))]
            flip = eng._beat_index(beat_s / per) % 2
        turn = self._turn(name)
        all_dark, lits = bool(team), []
        levels = {}
        for start, (k, n, side, d) in team.items():
            pan, tilt, want = self._posed(start, k, n, side, d, now, beat_s, eng)
            squeeze, fold, aimed = None, False, False
            if start in out_of_it and name in self.WHEEL_OFF:
                # Dark for the whole scene: straight up and still, as in Off ("Stars also seems to move the new
                # swivels even tho they are completely off", 2026-12-28)
                pan, tilt = self._HOME["pan"], self._HOME["lean"]
            elif name in self.SPOT_SCENES and str(start) in (self.spots.get(name) or {}):
                # a saved spot: the scene's own sway, centred there instead (aimed by hand, so
                # the swivel's limits don't apply)
                c = self._spot_default(name, side, start)
                sp = self.spot(name, start, side)
                pan, tilt = sp[0] + pan - c[0], sp[1] + tilt - c[1]
                aimed = True
            else:
                lim = None if name in self.FULL_TURN_SCENES else self._limits_of(start)
                if lim is not None:
                    # Left/right limits: the whole move squeezed inside them, and a lean past
                    # upright folded back (it would face the other way, toward the wall)
                    a, b, fold = self._pan_range(start, k, n, side, d, now, beat_s, eng, lim)
                    squeeze = self._squeeze(a, b, lim[0], lim[1])
                    pan, tilt = squeeze(pan), (self._fold_tilt(tilt) if fold else tilt)
                if self._tilt_limits_of(start) is not None:
                    tilt = self._guard(start, pan, tilt,
                                       self._tilt_range(start, k, n, side, d, now, beat_s, eng))
            if name == "siren":
                tints[start] = siren[(k + flip) % 2]
            elif name == "checkers":
                tints[start] = self._checker_tint(k, colour)
            if name in self.BEAM_TWINKLE:
                want = self._twinkle_beam(start, now, beat_s)
            if turn is not None:
                want = want if turn[1] else 0.0     # the light's own turn only
            if g < 1.0 and start in self.glide_from:
                p0, t0 = self.glide_from[start]
                pan, tilt = p0 + (pan - p0) * g, t0 + (tilt - t0) * g
            if role == "dark" or (role in ("ring_only", "laser_ring", "laser_only")
                                  and not dmx.is_wheel(start)):
                want = 0.0                  # the ring (and lasers) alone: beam dark
                # (a Color-Wheel swivel has no ring or laser to show instead: it keeps its beam)
            if dmx.head_full or repaint:    # full brightness even if the scene is dim
                dmx.set_rgb(start, *self._rgb(start))
            ro = self._rollout_pose(start, side, now)
            if ro is not None:
                (rp, rt), w, ro_lit = ro
                if squeeze is not None:     # the wake-up X keeps inside the limits too
                    rp, rt = squeeze(rp), (self._fold_tilt(rt) if fold else rt)
                pan, tilt = pan + (rp - pan) * w, tilt + (rt - tilt) * w
                if ro_lit:
                    want = 1.0
            hw = self._ease(self._hand_w.get(start, 0.0))
            if hw > 0.0:                    # held on the map: glide to the Stage spot
                sp = self.spot("stage", start, side)
                pan, tilt = pan + (sp[0] - pan) * hw, tilt + (sp[1] - tilt) * hw
            pan, tilt, ovr = self._apply_override(dmx, start, team[start][2], name, pan, tilt, dt)
            if held and not ovr:
                want = 1.0                  # a held button: lit at full the whole time
            # beam dark by design under a laser/ring: black colour, dimmer kept up (see
            # DmxOutput.head_blank)
            # Disco Ball: dark and travelling, or all on at once (no fade either way)
            snap = ovr and disco and disco_lit_now
            if ovr:
                want = 1.0                  # lit the whole trip (it used to go dark to travel)
                self._ov_now.add(start)
            if lift < 1.0 and not ovr and hw <= 0.0:
                tilt *= lift                # the LASER button: the same move, higher
            if self.pose_try is not None:       # pose audition: every head, scene frame
                pan, tilt = self.pose_try[0] + self.aim_of(start), self.pose_try[1]
                want = 1.0
            tilt = max(-self.MAX_LEAN_DEG, min(self.MAX_LEAN_DEG, tilt))
            pan = max(-self.MAX_PAN_DEG, min(self.MAX_PAN_DEG, pan))
            # The eye guard has the last word on every scene, whatever blended in above (a glide from the
            # last scene, the wake-up X). Only a beam on its way to, on, or back from a place aimed by hand
            # is let past it.
            if not (aimed or ovr or hw > 0.0 or self._ov_w.get(start, 0.0) > 0.0 or self.pose_try is not None):
                tilt = self._guard(start, pan, tilt)
            self.pos[start] = (pan, tilt)
            if start in hand:
                want = 1.0
            elif start in out_of_it and not ovr and self.pose_try is None:
                want = 0.0                  # (even held, or in the wake-up X)
            b = self.beam.get(start, 1.0)
            step = dt / self.BEAM_FADE.get(name, self.BEAM_FADE_S)
            b = want if snap else min(want, b + step) if want > b else max(want, b - step)
            self.beam[start] = b
            # Dark and travelling: ring and laser off too, whatever the scene wants ("When
            # things are supposed to be dark and spinning, turn off the ring light (and lasers
            # even if they are supposed to be on)", 2026-10-13).
            dark = dark_moves and b < 0.5 and start not in hand and not ovr and not held
            # ...but a held LASER button beats it: Checkers' dark hops cut the held laser out
            # every few beats ("Holding the laser button on scenes that turn laser on and off
            # seems to make it glitch ... Checkers is a good example", 2026-10-17).
            laser_dark = dark and not self.laser_held
            if (not self.laser_held and abs(tilt) > self.LASER_TOP_DEG
                    and self.LASER_PATTERNS.get(name) == "top"):
                lasers[start] = False           # Shift: only near straight up
            lv = self._laser_lv.get(start, 0.0)
            target = 1.0 if lasers[start] and not laser_dark else 0.0
            if name in self.LASER_WAVE and not self.laser_held:
                target *= self._laser_wave(name, team[start][2], team[start][3])
            fade = laser_fade if not laser_dark else min(laser_fade, self.LASER_HELD_FADE_S)
            if ovr or self._ov_w.get(start, 0.0) > 0.0 or self._hand_w.get(start, 0.0) > 0.0:
                # pointing / Disco Ball / a mic / a finger: lasers HARD off, whoever holds LASER
                # -- and still off while the head glides back out ("Make sure mic light on a
                # swivel always turns the laser off", 2026-10-16)
                target, fade = 0.0, 0.0
            lv = target if fade <= 0.0 else (
                min(target, lv + dt / fade) if target > lv else max(target, lv - dt / fade))
            self._laser_lv[start] = lv
            levels[start] = lv
            # Laser and light take turns: while a head's laser is on, its beam is dark
            # ("In scenes with both lights and lasers on the swivel, need to alternate lasers and
            # lights", 2026-10-16) -- the same blank as a laser/ring role, since the head's
            # dimmer gates its laser.
            blank = ((role in ("ring_only", "laser_ring", "laser_only") and not held
                      and start not in hand) or lv >= DmxOutput.LASER_OFF_LV) \
                and not ovr and self.pose_try is None and not dmx.is_wheel(start)
            # (self.beam stays the beam as seen -- dark -- so the next scene fades up from black)
            if blank != (start in dmx.head_blank):
                if blank:
                    dmx.head_blank.add(start)
                else:                   # the dimmer back down before the colour returns
                    dmx.set_head(start, dimmer=self.beam.get(start, 0.0))
                    dmx.head_blank.discard(start)
                dmx.set_rgb(start, *self._rgb(start))
            all_dark = all_dark and dark
            lits.append(1.0 if dmx.head_full else self._lit(start))
            h = dmx.profile(start)          # an RGB+Laser swivel's channels, or a Color-Wheel's
            if start in self.upside_down:   # hung from the truss: see to_hung
                pan, tilt = self.to_hung(start, pan, tilt, min(225.0, h["pan_deg"] / 2.0), h["tilt_deg"] / 2.0)
            dmx.set_head(start,
                         pan=h["home_pan"] + h["pan_sign"] * pan / float(h["pan_deg"]) * 255.0,
                         tilt=h["home_tilt"] + h["tilt_sign"] * tilt / float(h["tilt_deg"]) * 255.0,
                         laser=float(lv), dimmer=1.0 if blank else b)
        # The ring: one pattern, one speed, on and off together on every head ("I want the
        # head's rings to always be in sync", 2026-10-14). Its colour is the first head's, its
        # speed follows the scene's pace, the tempo and how lit the heads are on average. It
        # goes out once every head is dark and travelling (Siren's heads take turns, so "any
        # head dark" would leave its ring off for good).
        if team:
            lit = sum(lits) / len(lits)
            spd_want = (self.RING_SPEED_BASE * self._pace(name) * tempo * (0.5 + 0.8 * lit))
            lo, hi = self.RING_SPEED_RANGE
            spd_want = max(lo, min(hi, spd_want))
            spd = self._ring_spd if self._ring_spd is not None else spd_want
            spd += (spd_want - spd) * min(1.0, dt / self.RING_SPEED_EASE_S)
            self._ring_spd = spd
            if name in self.RING_BREATHE:
                ring_speed = self._ring_breathe(now)
            elif name in self.RING_MATCH:
                ring_speed = self._ring_breathe(now, self.RING_BREATHE_SOFT)
            else:
                ring_speed = int(round(spd))
            lead = min(team, key=lambda s: team[s][0])
            ring_val = self._ring_pattern(name, lead, dmx, now, ring_speed, beat_s) \
                if ring and not all_dark else 0
            if self.ring_cycle:
                # one whole turn per pattern, back to back; a short blank first so the
                # heads' own ring animations start the first turn with the clock
                ring_speed = self.ring_speed_try if self.ring_speed_try is not None else 30
                if self._cycle_t0 is None:
                    self._cycle_t0 = now + 0.15
                el = now - self._cycle_t0
                ring_val = 0 if el < 0.0 else self.ring_cycle[
                    int(el / self._ring_turn_s(ring_speed)) % len(self.ring_cycle)]
            elif self.ring_try is not None:
                ring_val, ring_speed = self.ring_try, self.ring_speed_try or 0
            elif self.ring_speed_try is not None:
                ring_speed = self.ring_speed_try
            for start in team:
                # a pointing head's ring is hard off; the rest stay in sync
                dmx.set_head(start, ring=0 if start in self._ov_now or start in out_of_it else ring_val)
                dmx.set_ring_speed(start, ring_speed)
        was, dmx.head_tint = dmx.head_tint, tints
        for start in set(was) | set(tints):
            if was.get(start) != tints.get(start):
                dmx.set_rgb(start, *self._rgb(start))       # the scene may not paint again for a while
        self.laser_starts = {s for s, lv in levels.items() if lv > 0.3 and not dmx.is_wheel(s)}
        self.laser_on = bool(self.laser_starts)


class FollowSpot:
    """Follow spot (2026-12-14, design: _private_notes/DESIGN_follow_spot.md): a swivel that follows ONE tagged person.

    The video app on the same Pi posts {"instrument", "x", "conf", "t"} several times a second (POST /api/follow/position);
    a swivel set to "Follow: <instrument>" turns toward that x along a saved x -> pan curve. All DMX stays in
    HeadMotion: this class only answers "where should head `start` point right now", and HeadMotion._override uses it
    exactly like a mic spot (the head's own override: white LED alone, ring and lasers hard off, a glide in and out).
    With no head set to follow, target() returns None before touching anything, so every scene is byte-for-byte as before.

    Behaviour: tracked (a fresh, confident position) -> pan eased toward the curve's pan, speed-limited (MAX_DEG_S);
    lost for more than LOST_S -> hold the last pan; lost for HOME_AFTER_S -> drift slowly home (the Stage spot's pan,
    HOME_DEG_S), and once home let go, so the scene takes the head back."""
    LOST_S = 1.5                # a position older than this is "lost"
    HOME_AFTER_S = 4.0          # lost this long: drift home
    HOME_DEG_S = 8.0            # ... slowly (a GUESS, tune by eye)
    MIN_CONF = 0.3              # a position less sure than this counts as nothing
    SMOOTH_S = 0.4              # low-pass time constant on the pan (a GUESS)
    MAX_DEG_S = 60.0            # default speed limit; setting follow_max_deg_s
    MAX_DEG_S_RANGE = (5.0, 180.0)
    DEFAULT_SPAN_DEG = 40.0     # an uncalibrated head: x 0..1 maps to Stage pan -40..+40 (a GUESS; calibrate)
    HOME_ARRIVED_DEG = 0.5
    WALL_SKEW_S = 0.0           # (a position older than LOST_S by its own stamp is dropped as it arrives)
    CURVE_MAX_POINTS = 16

    def __init__(self, heads):
        self.heads = heads
        self._lock = threading.Lock()
        self.targets = {}           # head start -> instrument (lower case)
        self.curves = {}            # str(head start) -> {angle: [[x, pan], ...]}  (x ascending)
        self.angle = ""             # the tracking angle the curves belong to
        self.max_deg_s = self.MAX_DEG_S
        self.video_url = "http://127.0.0.1:9200"
        self._seen = {}             # instrument -> (x, monotonic arrival)
        self._st = {}               # head start -> {"pan", "t", "phase"}
        self.posts = 0              # positions accepted (telemetry for the UI/tests)
        self.cal = None             # Calibrate follow's hold on one swivel: {head, pan, tilt, lit, until} (see 21e)

    # ---- settings -----------------------------------------------------------------------------------------------
    def load(self, settings):
        """Restore from settings.json; anything malformed is ignored (the head just doesn't follow)."""
        try:
            self.targets = {int(k): str(v).strip().lower() for k, v in (settings.get("follow_heads") or {}).items()
                            if str(v).strip()}
        except (TypeError, ValueError, AttributeError):
            self.targets = {}
        try:
            self.curves = {str(k): {str(a): self._clean_curve(c) for a, c in v.items()}
                           for k, v in (settings.get("follow_curves") or {}).items()}
        except (TypeError, ValueError, AttributeError):
            self.curves = {}
        self.angle = str(settings.get("follow_angle") or "")
        try:
            self.max_deg_s = self._clamp_speed(float(settings.get("follow_max_deg_s", self.MAX_DEG_S)))
        except (TypeError, ValueError):
            self.max_deg_s = self.MAX_DEG_S
        self.video_url = str(settings.get("follow_video_url") or self.video_url)

    def _clamp_speed(self, v):
        lo, hi = self.MAX_DEG_S_RANGE
        return max(lo, min(hi, float(v)))

    @classmethod
    def _clean_curve(cls, pts):
        """[[x, pan], ...] sorted by x, x in 0..1, pan finite, pans made monotone (a calibration's noise must not
        make the light swing back and forth), at most CURVE_MAX_POINTS."""
        out = sorted((max(0.0, min(1.0, float(x))), float(p)) for x, p in pts
                     if math.isfinite(float(x)) and math.isfinite(float(p)))[:cls.CURVE_MAX_POINTS]
        return [[x, p] for x, p in out]

    def set_head(self, start, instrument):
        """Follow: Off (None / "") or an instrument, for one swivel. Saved."""
        start = int(start)
        inst = str(instrument or "").strip().lower()
        with self._lock:
            if inst:
                self.targets[start] = inst
            else:
                self.targets.pop(start, None)
            self._st.pop(start, None)
            snap = {str(k): v for k, v in self.targets.items()}
        save_settings_keys(follow_heads=snap)

    def set_angle(self, angle):
        self.angle = str(angle or "")
        save_settings_keys(follow_angle=self.angle)

    def set_video_url(self, url):
        url = str(url or "").strip().rstrip("/")
        if url.startswith(("http://", "https://")):
            self.video_url = url
            save_settings_keys(follow_video_url=url)

    def set_max_deg_s(self, v):
        self.max_deg_s = self._clamp_speed(v)
        save_settings_keys(follow_max_deg_s=self.max_deg_s)

    def set_curve(self, start, angle, pts):
        """Save a head's x -> pan curve for one tracking angle (calibration's result), or clear it (pts None)."""
        with self._lock:
            per = self.curves.setdefault(str(int(start)), {})
            if pts:
                per[str(angle)] = self._clean_curve(pts)
            else:
                per.pop(str(angle), None)
            if not per:
                self.curves.pop(str(int(start)), None)
            snap = {k: {a: [list(p) for p in c] for a, c in v.items()} for k, v in self.curves.items()}
        save_settings_keys(follow_curves=snap)

    def curve_of(self, start, angle=None):
        return (self.curves.get(str(int(start))) or {}).get(self.angle if angle is None else str(angle))

    # ---- positions in --------------------------------------------------------------------------------------------
    def instruments(self):
        return sorted(set(self.targets.values()))

    def post(self, instrument, x, conf, t=None, now=None, wall=None):
        """One position from the video app. True when it was taken in; False when it was ignored (unknown / not followed
        instrument, too unsure, stale, or not numbers). Never raises: the route answers 200 either way."""
        try:
            inst = str(instrument or "").strip().lower()
            x, conf = float(x), float(conf)
        except (TypeError, ValueError):
            return False
        if not inst or not (math.isfinite(x) and math.isfinite(conf)):
            return False
        if inst not in self.targets.values():
            return False                        # a person no swivel follows: ignored quietly
        if conf < self.MIN_CONF:
            return False
        if t is not None:
            try:
                age = (time.time() if wall is None else wall) - float(t)
            except (TypeError, ValueError):
                age = 0.0
            if age > self.LOST_S:
                return False                    # relayed late: that is "lost", not "here"
        x = max(0.0, min(1.0, x))
        with self._lock:
            self._seen[inst] = (x, time.monotonic() if now is None else now)
            self.posts += 1
        return True

    # ---- where a head should point -----------------------------------------------------------------------------
    def _pan_for(self, start, x, home_pan):
        c = self.curve_of(start)
        if c and len(c) >= 2:
            if x <= c[0][0]:
                pan = c[0][1]
            elif x >= c[-1][0]:
                pan = c[-1][1]
            else:
                pan = c[-1][1]
                for (x0, p0), (x1, p1) in zip(c, c[1:]):
                    if x0 <= x <= x1:
                        pan = p0 + (p1 - p0) * ((x - x0) / (x1 - x0) if x1 > x0 else 0.0)
                        break
        else:
            pan = home_pan + (x - 0.5) * 2.0 * self.DEFAULT_SPAN_DEG
        lim = self.heads._limits_of(int(start))
        if lim is not None:
            pan = max(lim[0], min(lim[1], pan))
        return max(-self.heads.MAX_PAN_DEG, min(self.heads.MAX_PAN_DEG, pan))

    def active(self, start):
        return int(start) in self._st

    def phase(self, start):
        st = self._st.get(int(start))
        return st["phase"] if st else None

    def target(self, start, side, now):
        """(pan, tilt) head `start` should aim at right now, or None when it is not following (Off, nobody seen yet, or
        it has drifted home and let go). `now` is monotonic seconds."""
        start = int(start)
        inst = self.targets.get(start)
        if inst is None:
            if self._st:
                self._st.pop(start, None)
            return None
        home = self.heads.spot("stage", start, side)
        seen = self._seen.get(inst)
        age = (now - seen[1]) if seen else None
        st = self._st.get(start)
        if st is None:
            if seen is None or age > self.LOST_S:
                return None                     # nobody to follow: leave the head to its scene
            cur = self.heads.pos.get(start)
            st = self._st[start] = {"pan": float(cur[0]) if cur else float(home[0]), "t": now, "phase": "track"}
        dt = max(0.0, min(0.2, now - st["t"]))
        st["t"] = now
        if age <= self.LOST_S:
            st["phase"] = "track"
            want, speed = self._pan_for(start, seen[0], home[0]), self.max_deg_s
            alpha = 1.0 - math.exp(-dt / self.SMOOTH_S) if dt > 0.0 else 0.0
            goal = st["pan"] + (want - st["pan"]) * alpha
        elif age <= self.HOME_AFTER_S:
            st["phase"] = "hold"
            goal, speed = st["pan"], 0.0
        else:
            st["phase"] = "home"
            goal, speed = float(home[0]), self.HOME_DEG_S
            if abs(goal - st["pan"]) <= self.HOME_ARRIVED_DEG:
                self._st.pop(start, None)       # home: let go, the scene takes the head back
                return None
        step = speed * dt
        st["pan"] += max(-step, min(step, goal - st["pan"]))
        return (st["pan"], float(home[1]))

    def state(self):
        now = time.monotonic()
        return {"heads": {str(k): v for k, v in sorted(self.targets.items())},
                "angle": self.angle, "max_deg_s": self.max_deg_s, "video_url": self.video_url,
                "posts": self.posts,
                "following": sorted(int(k) for k in self._st),
                "seen": {i: {"x": round(x, 3), "age_s": round(now - t, 2)} for i, (x, t) in self._seen.items()},
                "calibrated": {k: sorted(v) for k, v in self.curves.items()}}


_PULSE_KEEP = object()
"""Sentinel for SceneEngine's strip pulse queue: "leave this field alone". Can't use None —
pulse_cap=None is itself a meaningful value (uncapped peak, Beat Light "hard" mode)."""



