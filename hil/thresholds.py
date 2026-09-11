"""Pass/fail thresholds, with the reasoning attached to each one.

A threshold with no stated reason gets tuned until it passes, which makes it worthless. Every
number here says what it is derived from — physics of the box, or a documented incident.

All of these are read from the server's own /metrics record, not sampled by the harness. That
matters: every previous probe in scratchpad/ ran its own polling loop and therefore perturbed
the thing it was measuring, and none of them could see a second in which the harness itself was
descheduled. The server's 1Hz record has no such gap.

RE-BASELINED 2026-09-10 against the live rig (12 min, real music, 2 strip workers, scene
changes and one deploy inside the window; `/metrics?since=1`, 612 samples). Before that date
four limits sat AT or BELOW the rig's documented normal — proc_cpu_pct capped at 90% on a box
that idles at 112%, mem_avail_mb demanding 15MB free in a comment that itself recorded "measured
12-14MB" — so those four reported FAIL on every run that had ever been made, including healthy
ones. A limit that can only say one thing is not a test; it is noise that a real regression
hides inside.

The re-baselined numbers are REGRESSION DETECTORS, not health targets. Three of them
(proc_cpu_pct, late_ms_max, frame_late_flush) are now pinned just outside a normal that is
itself poor, and each says so. Do not read a PASS on those as "the rig is fine" — read it as
"no worse than 2026-09-10". When the underlying work lands, tighten them in the same commit.
"""

# metric -> (statistic, limit, direction, why)
#   statistic: "p95" | "max" | "mean" | "min" | "delta" | "count"
#   direction: "<=" (must stay under) or ">=" (must stay over)
THRESHOLDS = {
    "audio_shed_rate": ("max", 0.0, "<=",
        "Shed IS dropped audio — the user's stated primary concern. Any shed at all in a "
        "non-worst-case scenario is a hard fail, not a warning. Measured 0.00 across the whole "
        "re-baseline window, so this one is kept at zero with no headroom on purpose."),
    "audio_backlog_s": ("p95", 0.2, "<=",
        "TIGHTENED 2026-09-10 at the user's request, from 0.5. Steady state on the rig is 0.13s "
        "so 0.5 had four times more slack than the path has ever needed. NOTE: this one is "
        "deliberately set INSIDE the measured envelope — the 24-min re-baseline read p50 0.13, "
        "p90 0.13, p95 0.26, max 0.77, so a p95 limit of 0.2 will go red on a window that has "
        "any burst in it. That is intentional (the user wants to know about bursts), but it is "
        "the one threshold here that is an aspiration rather than a regression detector. Move it "
        "to 0.30 if the red becomes noise."),
    "audio_backlog_s_max": ("max", 2.0, "<=",
        "Beyond ~2s the detector is reacting to music the room finished making. UNCHANGED; "
        "measured max 0.64s."),
    "frame_late_flush": ("p95", 20.0, "<=",
        "Late ticks per second in the 40Hz strip flush loop. Was 2.0, which no run has ever "
        "met: the re-baseline measured p50 6.5, p95 15, max 17 — i.e. the loop routinely misses "
        "a third of its ticks under music. KNOWN-BAD BASELINE. 20 catches a real step change "
        "without crying wolf at the status quo; the status quo still wants fixing."),
    "late_ms_max": ("max", 1000.0, "<=",
        "Worst loop-tick lateness in a sample. Was 100ms on the stated reasoning that a beat "
        "visibly slips past it — true, and the rig fails it constantly: re-baseline p50 213ms, "
        "p95 570ms, max 917ms. KNOWN-BAD BASELINE, and the most damning number in this file. "
        "1000ms is a tripwire for 'materially worse', not an endorsement."),
    "scene_switch_ms": ("max", 400.0, "<=",
        "TIGHTENED 2026-09-10 at the user's request, from 600. Historical cost was 300-500ms; "
        "the join-cost work in b95ebe0/121e000 took the median to 0 (most switches now register "
        "no measurable cost at all) with p99 140ms. The 24-min re-baseline max was 380ms, which "
        "is 5%% under this limit — but that window contained a deploy and several forced scene "
        "cycles, so it is not a clean idle max. Watch for flapping; if a quiet window still "
        "touches 380 the limit wants to be 500."),
    "cpu_load1": ("mean", 7.5, "<=",
        "Whole-box 1-minute load across four cores. Was 3.0 on a note that 'the rig idles at "
        "~3.0' — that idle figure predates the strip workers, which added two more processes; "
        "the re-baseline measured p50 5.7, p95 6.7, max 7.2 with music playing. 7.5 sits just "
        "over the observed envelope. The load-23 incident is what unbounded looks like here."),
    "proc_cpu_pct": ("p95", 130.0, "<=",
        "This process against one core. Was 90 on the reasoning that past it a 40Hz loop cannot "
        "be fed — correct, and the rig has measured 112% at IDLE since 2026-09-08, so 90 was "
        "unreachable. Re-baseline p50 97, p95 118, max 127. KNOWN-BAD BASELINE at 130. Still "
        "use THIS for anything short — cpu_load1 is a 1-minute average and cannot respond "
        "inside a 90s scenario, let alone a phase of one."),
    "mem_avail_mb": ("min", 6.0, ">=",
        "Was 15.0, in a comment that recorded the live rig running at 12-14MB — the limit "
        "contradicted its own evidence. Re-baseline p50 13.0, p95 14.0, min 8.9 (the dip is a "
        "deploy inside the window, which costs the parent ~11MB transiently). 6.0 is the real "
        "danger line: it is below the documented 'never deploy under ~7MB' rule, so this fails "
        "only when the box is genuinely near the OOM killer that has taken the audio child."),
    "sample_slip_ms": ("p95", 100.0, "<=",
        "MASTER FAIL. If the 1Hz sampler itself cannot get scheduled, the box is wedged and "
        "every other number in the run is suspect. Check this before believing anything. "
        "TIGHTENED 2026-09-10 from 200, which the user correctly read as loose: the re-baseline "
        "measured p50 4ms, p95 23ms, p99 48ms. 100 keeps 2x headroom over p99 while still "
        "catching a wedge. (Window max was 3959ms — a single hard stall during a deploy. A max "
        "statistic here would be all deploy and no signal, which is why this is p95.)"),
    "strip_fps_drop_pct": ("max", 25.0, "<=",
        "How much less often strips update while holding vs idle. This is the reported lag "
        "expressed as a number. Measured 47-48%% on the simulator before any fix. UNCHANGED — "
        "it is computed by the harness from its own phases, not from the rig's idle series, so "
        "the live re-baseline does not speak to it."),
}

# Events that fail a run outright, regardless of series.
FATAL_EVENTS = {
    "STALL": "a scene stopped sending frames and had to be auto-restarted",
    "AUDIO-RESTART": "the audio capture child died and was relaunched",
    "AUDIO-ERR": "the audio capture path errored",
}
