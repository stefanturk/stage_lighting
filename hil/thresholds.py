"""Pass/fail thresholds, with the reasoning attached to each one.

A threshold with no stated reason gets tuned until it passes, which makes it worthless. Every
number here says what it is derived from — physics of the box, or a documented incident.

All of these are read from the server's own /metrics record, not sampled by the harness. That
matters: every previous probe in scratchpad/ ran its own polling loop and therefore perturbed
the thing it was measuring, and none of them could see a second in which the harness itself was
descheduled. The server's 1Hz record has no such gap.
"""

# metric -> (statistic, limit, direction, why)
#   statistic: "p95" | "max" | "mean" | "delta" | "count"
#   direction: "<=" (must stay under) or ">=" (must stay over)
THRESHOLDS = {
    "audio_shed_rate": ("max", 0.0, "<=",
        "Shed IS dropped audio — the user's stated primary concern. Any shed at all in a "
        "non-worst-case scenario is a hard fail, not a warning."),
    "audio_backlog_s": ("p95", 0.5, "<=",
        "Steady state on the real rig measures 0.128s. Half a second is already four times "
        "that and audible as late beat lights."),
    "audio_backlog_s_max": ("max", 2.0, "<=",
        "Beyond ~2s the detector is reacting to music the room finished making."),
    "frame_late_flush": ("p95", 2.0, "<=",
        "The 40Hz strip flush loop missing more than ~5%% of its ticks. Zero is unrealistic "
        "on a MIPS core; sustained lateness is exactly the reported lag."),
    "late_ms_max": ("max", 100.0, "<=",
        "Past ~100ms a beat visibly slips against the music."),
    "scene_switch_ms": ("max", 600.0, "<=",
        "Historical switch cost is 300-500ms, so 600 means 'no worse than it has ever been'."),
    "cpu_load1": ("mean", 3.0, "<=",
        "Four cores, and the rig idles at ~3.0 already. 4.0 is saturation. The load-23 "
        "incident is what unbounded looks like on this box."),
    "proc_cpu_pct": ("p95", 90.0, "<=",
        "This process against one core. Past ~90%% it cannot keep a 40Hz loop fed. Use THIS "
        "for anything short — cpu_load1 is a 1-minute average and cannot respond inside a "
        "90s scenario, let alone a phase of one."),
    "mem_avail_mb": ("min", 15.0, ">=",
        "Measured 12-14MB free on the live rig with no swap. Under 15MB the OOM killer is "
        "a live risk, and it has taken the audio child before."),
    "sample_slip_ms": ("p95", 200.0, "<=",
        "MASTER FAIL. If the 1Hz sampler itself cannot get scheduled, the box is wedged and "
        "every other number in the run is suspect. Check this before believing anything."),
    "strip_fps_drop_pct": ("max", 25.0, "<=",
        "How much less often strips update while holding vs idle. This is the reported lag "
        "expressed as a number. Measured 47-48%% on the simulator before any fix."),
}

# Events that fail a run outright, regardless of series.
FATAL_EVENTS = {
    "STALL": "a scene stopped sending frames and had to be auto-restarted",
    "AUDIO-RESTART": "the audio capture child died and was relaunched",
    "AUDIO-ERR": "the audio capture path errored",
}
