# HIL — hardware-in-the-loop testing

The repo had no runbook. What existed was a set of genuinely good probes in `scratchpad/`
whose scenarios and pass criteria lived only inside the scripts, plus protocols written in
prose in `scratchpad/findings_*.md`. This directory is the missing definition. It does not
replace those probes — the tempo/audio ones remain the authority for what they cover, and are
indexed below.

## The one rule

**Do not run a mutation harness against the live rig while somebody is at it.**
`hil/run.py` POSTs scenes and holds; it would take over the stage mid-set. Read-only
`/state`, `/diag` and `/metrics` are always safe.

This is enforced, not just written down: `run.py` refuses to start unless the target reports
`sim_devices: true`, or you pass `--i-am-not-at-the-rig`.

## Quick start (no hardware needed)

```bash
# terminal 1 — a full rig with no lights plugged in
python3 stage_lighting.py --sim 4x15,1x1 --port 9099

# terminal 2
hil/run.py --list
hil/run.py --host 127.0.0.1:9099              # the suite, minus soak
hil/run.py hold-4-sparkle --host 127.0.0.1:9099
```

`--sim 4x15,1x1` matches the real rig: four 15-segment strips plus one bulb. Everything is
real except the final `sendto` — same drivers, same packet building, same 40Hz flush loop,
same locks. See "What the simulator can and cannot prove" below.

## On the router

```bash
# stress it for real, on top of nothing
ssh root@<router> '/etc/init.d/stage_lighting stop'
# ... or leave the rig running and add simulated load at runtime:
curl -X POST http://<router>:9000/sim -H "X-Auth-Token: $TOKEN" -d '{"spec":"8x15,2x1"}'
hil/run.py --host <router>:9000 --i-am-not-at-the-rig
curl -X POST http://<router>:9000/sim -H "X-Auth-Token: $TOKEN" -d '{"off":true}'
```

`/sim` is auth-gated precisely because it can replace the light map.

## Order to run things

1. **`wire-check` first, on any kernel you haven't tested before.** It asks whether loopback
   sim traffic provokes ICMP port-unreachable and therefore a TXFAIL storm. If it fails,
   re-run everything with `--sim-wire drop`; otherwise every later measurement is polluted.
2. **`quiet`.** This is the baseline every other scenario is compared against. If `quiet`
   fails, nothing after it means anything — fix that first.
3. `scene-cycle`, `hold-1`, `hold-4` — increasing load, each isolating one thing.
4. `hold-4-sparkle`, `multi-finger` — the reported worst cases.
5. `mash` — burst behaviour.
6. `soak` (30 min) — leaks and slow decay. Run this before a real event, not during.

## Multi-finger testing

A script cannot generate touches. It does not need to, because the browser's entire
contribution is `POST /highlight {"indices": [...]}` plus a 1.5s keepalive, and
`/tapchase/start|stop`. Two consequences shape the stimulus, and getting them wrong would make
the tests lie:

- **Multiple fingers on strips do NOT multiply requests.** The UI sends the *union* of every
  finger's cells under one dedupe key, so five fingers cost the same request rate as one.
  `hold-4` is therefore ONE union POST plus the heartbeat — modelling it as four concurrent
  streams would overstate HTTP cost and understate the roll-pump cost, which is the one that
  actually hurts.
- **Strips + scene button IS genuine concurrency.** Those drive two separate server loops (the
  roll pump and the tapchase loop), so `multi-finger` runs them as two threads.

Every scenario also runs an emulated iPad polling `/state` at 30Hz. The observer is part of
the load; leaving it out makes every result optimistic by one 30Hz JSON rebuild.

**What this cannot cover:** the browser's own per-finger cost. `_hitIndices` does a
`querySelectorAll` over every light plus `getBoundingClientRect` on each, *per pointermove,
per pointer* — a forced synchronous layout that scales with fingers and is completely
invisible from the server. That remains a manual iPad check, and it is a real candidate for
part of what "feels laggy" during a multi-finger sweep.

## How scoring works

The harness **does not sample**. It drives stimulus, then reads `/metrics`, which the server
has been recording at 1Hz the whole time. This matters: every probe in `scratchpad/` runs its
own polling loop and so perturbs what it measures, and none can see a second in which the
probe itself was descheduled. The server's record has no such blind spot.

Thresholds live in `thresholds.py`, each with its reasoning attached — a threshold with no
stated reason gets tuned until it passes, which makes it worthless. The two to read first:

- **`sample_slip_ms` is the master fail.** If the 1Hz sampler couldn't get scheduled, the box
  was wedged and every other number in that run is suspect. Check it before believing anything.
- **`strip_fps_drop_pct`** is the reported lag expressed as a number: how much less often the
  strips update while holding versus idle. It measured **47–48%** on the simulator before any
  fix, which is what "it lags when I touch the strips" actually is.

Raw `/metrics` for every run is written to `scratchpad/hil_<scenario>_<timestamp>.json`.

## What the simulator can and cannot prove

**Can:** anything CPU-, lock-, thread- or GIL-bound inside Python — which is where every lag
cause in the hold/comet report lives. `_set_slot`, the per-segment `_strip_lock` cycles, the
roll pump's forced writes, per-tap thread creation, Sparkle's `colorsys` work, packet
building, the dedupe, and the `sendto` syscall itself all run exactly as they do for real.

**Cannot:** anything about the radio. No wifi airtime contention, no AP queueing, no retries,
no firmware backpressure, no real TXFAIL rates, no perceived light latency. A simulated run
says nothing about the strip-freeze class of bug.

Do not carry a conclusion across that line.

## Existing probes (still the authority for audio/tempo)

These are unchanged and complementary; they cover the audio chain, which `hil/` does not.

| script | what it proves |
|---|---|
| `scratchpad/rig_loop_test.py` | closed-loop tempo: the Mac plays a known-BPM file into the rig and scores what the rig does. Headline metric is `excursions`. |
| `scratchpad/rig_rt_probe.py` | four-phase real-time stress (quiet/scene/mash/lowfps). `hil/run.py`'s `mash` reproduces its mash phase. |
| `scratchpad/rig_lag_probe.py` | transport delay, via steady band-limited noise and half-amplitude crossings. |
| `scratchpad/rig_offtime_probe.py` | separates Mac teardown from transport lag from detector hold. |
| `scratchpad/rig_soak.py` | long observation, one line per transition, colour-excursion "blink" fingerprint. |
| `scratchpad/rig_watch.py` | live-drummer watch; level percentiles per phase. |
| `scratchpad/tempo_lab.py` | the honest offline model of the shipping detector; everything offline imports it. |

Audio testing needs the aux injection path (Mac output → cable → router dongle → `/dev/dsp`);
see the `party_machine` skill and `scratchpad/findings_*.md` for that setup.
