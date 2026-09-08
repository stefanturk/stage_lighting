"""HIL scenarios as DATA, not as code buried in a script.

Each scenario is a list of timed stimulus streams plus the window to score. The point of
keeping them here is that adding a case is editing a table, and that `run.py` can print the
suite without executing it.

On multi-finger coverage — the thing that motivated this file:

A script cannot generate real touches. It does not need to. The browser's ENTIRE contribution
during a hold is `POST /highlight {"indices": [...]}` plus a 1.5s keepalive re-POST, and
`/tapchase/start|stop` for a scene-button hold (see _sendHighlight / _updateHeartbeat /
attachHoldBehavior in ui/index.html). Two facts follow, and both matter for building a
faithful stimulus:

  * Multi-touch does NOT multiply requests. The UI sends the UNION of every finger's cells
    under one dedupe key, so five fingers cost exactly as many requests as one. Modelling
    "5 fingers" as five concurrent request streams would overstate the HTTP cost and
    understate the roll-pump cost, which is the one that actually hurts.
  * A hold is therefore ONE union POST plus a 1.5s heartbeat, and that is exactly what
    HoldStream below produces.

What this cannot cover is the browser's own cost: _hitIndices does a querySelectorAll over
every light plus getBoundingClientRect on each, per pointermove, per pointer — a forced
synchronous layout that scales with fingers and is invisible from the server. That stays a
manual iPad check, and it is a genuine candidate for part of what "feels laggy".
"""

# Stream kinds:
#   ("hold",     cells, on_s, off_s)   union hold, released and re-held on a cycle
#   ("tapchase", on_s, off_s)          scene-button hold
#   ("scene",    [names], every_s)     scene switches
#   ("poll",     hz)                   emulated iPad /state polling
#   ("idle",)                          nothing
#
# The iPad poll stream is on EVERY scenario deliberately: the observer is part of the load, and
# leaving it out makes every result optimistic by one 30Hz JSON rebuild.

STRIP_CELLS = [0, 1, 3, 4]     # the four strips on the reference rig; cell 2 is the bulb
SIM_SPEC = "4x15,1x1"          # matches the real rig: 4x 15-segment strips + 1 bulb

SCENARIOS = [
    dict(
        name="wire-check",
        why="Does loopback sim traffic provoke ICMP port-unreachable, i.e. a TXFAIL storm "
            "that would poison every other measurement? Run this FIRST on any new kernel.",
        secs=60, scene="disco",
        streams=[("poll", 30)],
        must=dict(txfail_events=0),
    ),
    dict(
        name="quiet",
        why="The baseline every other scenario is compared against. Nothing should move.",
        secs=90, scene="off",
        streams=[("poll", 30)],
    ),
    dict(
        name="scene-cycle",
        why="Scene switching on its own — separates switch cost from hold cost.",
        secs=90, scene="disco",
        streams=[("poll", 30), ("scene", ["disco", "rainbow", "ocean", "sparkle"], 10)],
    ),
    dict(
        name="hold-1",
        why="One finger on one strip. The simplest form of the reported lag.",
        secs=90, scene="disco",
        streams=[("poll", 30), ("hold", STRIP_CELLS[:1], 20, 10)],
    ),
    dict(
        name="hold-4",
        why="Four strips held at once, as ONE union POST — what four fingers really send.",
        secs=90, scene="disco",
        streams=[("poll", 30), ("hold", STRIP_CELLS, 20, 10)],
    ),
    dict(
        name="hold-4-sparkle",
        why="The reported worst case. Sparkle repaints 100%% of live slots at 40Hz while the "
            "roll pump force-writes every held segment at 33Hz, both taking _strip_lock per "
            "segment.",
        secs=90, scene="sparkle",
        streams=[("poll", 30), ("hold", STRIP_CELLS, 20, 10)],
    ),
    dict(
        name="multi-finger",
        why="The true multi-finger case: strips held AND the scene button held. These drive "
            "two genuinely separate server loops (roll pump + tapchase), so they run as two "
            "concurrent streams — unlike multiple fingers on strips, which do not.",
        secs=90, scene="sparkle",
        streams=[("poll", 30), ("hold", STRIP_CELLS, 20, 10), ("tapchase", 12, 8)],
    ),
    dict(
        name="mash",
        why="Scene spam. Reproduces rig_rt_probe.py's 'mash' phase.",
        secs=45, scene="disco",
        streams=[("poll", 30), ("scene", ["disco", "sparkle", "rainbow", "off"], 0.4)],
    ),
    dict(
        name="soak",
        why="The worst case, sustained. Catches leaks and slow degradation that a 90s run "
            "cannot: watch mem_avail_mb drift and whether strip_fps decays over time.",
        secs=1800, scene="sparkle",
        streams=[("poll", 30), ("hold", STRIP_CELLS, 20, 10), ("tapchase", 12, 8)],
    ),
]


def by_name(name):
    for s in SCENARIOS:
        if s["name"] == name:
            return s
    return None
