# Plan: minimal spawned strip workers

Goal: actually use the router's idle cores for strip output, with a memory cost that is
**fixed and predictable** instead of one that starts free and slowly kills the box.

Status when this was written (2026-09-08): rig healthy on `STRIP_WORKERS=0`, all of today's
fixes deployed, HEAD `ca69cbb`, 13 commits ahead of origin, nothing pushed.

## The idea, in one line

Stop *forking* the whole 15,000-line program into each worker (~28MB that grows) and instead
*spawn* a small standalone script that imports only what strip output needs (~6MB, flat).

## The measurements this rests on

All taken on the live router, 2026-09-08.

| | measured |
|---|---|
| MemTotal / swap | 118.7MB / none |
| MemAvailable, healthy w0 | 13.6MB |
| main process RSS | 28.2MB |
| audio capture child RSS | 17.3MB |
| **bare python3 + socket/struct/array/base64/json** | **6.0MB** |
| forked worker, marginal real cost at fork | ~1MB (0→2 workers cost 2MB total) |
| forked worker, apparent RSS | ~28MB, mostly shared *at first* |

Core usage today: main ~100% of one core, audio ~55% of another. Two cores idle. Four cores is
not reachable — CPython gives one core per process and there are only three separable jobs —
so the target is **three cores busy**, not four.

Performance already demonstrated with 1 forked worker, live: **flush 20Hz → 36.3Hz, late ticks
11/s → 2.8/s**, main CPU 102%, worker 49%, no audio shed. The win is real; only the memory
model needs replacing.

## Why forking failed (keep this, it is the whole reason for the change)

A forked child shares the parent's pages until it writes to them, and CPython refcounts every
object it touches — so a worker doing sustained independent work private-copies the interpreter
page by page. Cheap at fork, expensive ten minutes later. Live at 2 workers: ~35Hz for several
minutes, then load average 47, `/state` dead, SSH unable to finish a banner exchange, and
**nothing ever crashed**, so the death-counting give-up never fired. Healthy, then fatal, with
no event to trigger on.

A spawned minimal worker has no parent heap to diverge from. 6MB on the first tick and 6MB an
hour later.

## Budget

At 13.6MB available: **1 worker fits comfortably, 2 fit tightly, 3 do not** without also
shrinking the main process. Plan for 1, design for 2, do not promise 3.

## Work, in order

### 1. Extract the worker into a standalone module — `strip_worker.py`

It needs, and must import nothing beyond: `socket`, `struct`, `array`, `base64`, `json`,
`time`, `os`, `sys`, `collections.deque`, `queue`.

Contents: `StripDriver`'s wire path (`frame`, `frame_packet`, `_send_razer`, `rearm`,
`razer_exit`, the dedupe/keepalive logic), `_strip_worker_slew`, `_strip_worker_main`, and the
`_StripBus` reader half.

**Do not import `stage_lighting`.** The moment it does, this whole plan is void — that import
is the 28MB.

Verify the import cost before building on it:
`python3 -c "import strip_worker, os; print(open('/proc/self/status').read().split('VmRSS:')[1].split()[0])"`
on the router. If it is not under ~8MB, stop and find out what got pulled in.

### 2. Attach shared memory across a spawn, not a fork

This is the one genuinely new engineering problem. `multiprocessing.RawArray` handles inherit
through `fork` for free; through `spawn` they must be passed explicitly. Python 3.6 on the
router — no `shared_memory` module (3.8+), so that door is closed.

Options, in preference order:
1. `multiprocessing.set_start_method("spawn")` for these workers only and pass the arrays as
   `Process` args — but a spawned `multiprocessing.Process` re-imports `__main__`, which is
   `stage_lighting.py`, which is the 28MB again. **Check this first; it may sink the option.**
2. `os.posix_ipc` / `mmap` on a file in `/tmp` (tmpfs on this router — RAM-backed, no flash
   wear). Both sides `mmap` the same path and index it identically. This is the most likely
   answer: it is explicit, has no interpreter-inheritance semantics, and works with a plain
   `subprocess.Popen` of a bare script.
3. A UDP or unix-socket frame feed instead of shared memory — rejected unless 1 and 2 both
   fail; it puts the per-frame cost back on the main core, which defeats the point.

Whichever is chosen, the layout constants (`STRIP_MAX_DEVICES`, `STRIP_MAX_SEGS`,
`_STRIP_CTL_N`, `_STRIP_STAT_N`) must be defined in exactly one place and imported by both
sides, or a silent index skew corrupts frames.

### 3. Launch, supervise, and hand back

Reuse what already exists and works: `_strip_workers_giveup` (the engine mirrors every strip
write into both `_strip_buf` and the bus, so falling back to the in-process loop is seamless),
`_strip_worker_watchdog`'s death counting, and the memory-pressure guard
(`STRIP_WORKER_MEM_FLOOR_MB` / `STRIP_WORKER_LOAD_CEILING`).

Replace `_strip_workers_fork` with a `subprocess.Popen` launch. Keep the pre-fork startup
memory check; retune `STRIP_WORKER_MEM_PER_FORK_MB` from 4.0 to the *measured* spawned cost —
probably ~7 with headroom, and now it is a real fixed number rather than an estimate.

### 4. State handoffs — where today's bug came from, and the real risk

The failure that cost us a live outage was **not** the math: it was razer streaming mode being
remembered per-process while the strip has only one real state. Mapping took strips out of
streaming mode, only the main process knew, and the worker streamed frames at strips that had
stopped listening — perfect mapping, black strips, nothing logged.

So enumerate every piece of per-strip state that lives in a driver and can be changed by the
main process, and make each one either owned by exactly one side or explicitly forwarded:

- razer armed/not (`_razer_t`) — forwarded now via `_strips_razer_exit` + worker rearm
- `_last_wire` / `_last_frame` / `_last_t` dedupe caches
- `_last_fill` whole-device colorwc cache
- mapping suppress set
- per-device delay, disabled segments, bridge set

Write the test *for the handoffs*, not just the arithmetic. `hil/test_strip_slew_parity.py`
passed all day while the strips were black.

### 5. Test before the rig

- `hil/test_strip_slew_parity.py` — must still pass (two copies of the slew, now in two files)
- `hil/test_process_guards.py` — must still pass
- new: a state-handoff test covering the list in §4
- `--sim 4x15,1x1` end to end, then SIGTERM, then assert zero surviving processes

### 6. Only then, the rig

One worker. Sample `mem_avail_mb` from `/metrics` for at least 10 minutes under a real scene.
**Success criterion: memory flat, not merely adequate.** A slow downward slope means the
divergence problem came back in a new form and the approach is finished.

Then, and only then, consider a second.

## Rules learned the hard way today

- `/etc/init.d/stage_lighting restart` used to orphan the audio child; fixed, but *always*
  check the process count 5s after any restart. Two processes at w0, three at w1.
- Never let a watchdog relaunch a child we killed on purpose (`_shutting_down`).
- Sim numbers do not transfer to the router. 3 workers held a perfect 40Hz in sim and killed
  the live box.
- Do not test on the live rig while the user is playing.
- Never run `python3 -m py_compile` on the router — it gets OOM-killed and looks like a crash.

## What this does not solve

100 × 15-segment strips. That wall is the per-segment slew cost itself, not the core count —
at 25 strips the box is memory-thrashing with CPU to spare, and more processes make it worse.
That is the visual-tradeoffs conversation, still owed, and still the only path that scales.
