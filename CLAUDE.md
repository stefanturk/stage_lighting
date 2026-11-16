# Claude Code Instructions

## Talking to me

Explain things like I'm five. This is the default for every answer, not something
I have to ask for.

- **Short first.** Give me the answer in a few sentences. Stop there.
- **Details only on request.** Don't dump everything you found. If there's more
  worth knowing, say so in one line and let me ask.
- **Plain words.** Avoid jargon. When a technical word is genuinely the only one
  that fits, teach it to me in a few words *before* you use it, then use it.
- **Comparisons help.** An everyday analogy beats a precise definition.
- **Be accurate anyway.** Simple is not the same as vague or wrong. Don't round
  off a real finding to make it sound tidy. If something is a guess, say it's a
  guess. If a test failed, say it failed.
- **Say what you'd do.** When there's a choice, recommend one instead of listing
  every option.

This is about how you talk to me in chat. Code comments and commit messages keep
their normal technical detail — see below.

## Git Commits

Structure commit messages in two parts:

1. **User-facing changes first**: Describe what the user experiences differently — features added, bugs fixed, behaviours changed. Write from the user's perspective (e.g. "Phones now go grey when the app is closed instead of disappearing entirely").

2. **Technical changes below**: Under that, list the implementation details — which files changed, what functions were modified, why.

Example format:
```
banana_phone: Release N — short summary

User-facing:
- Fixed: closing the app now shows a grey chip instead of removing it
- Fixed: vibration now repeats continuously when receiving a ring
- Added: declined callers clear when they come back online

Technical:
- BananaPresence.java: added 10s debounce on onLost to prevent spurious DELETEs
- service.py: gated UDP beacon TX on heartbeat file (stops beaconing when app closed)
- banana_phone.py: _declined_peers.pop() on re-appearing active peers
```

## Where the code lives

`stage_lighting.py` is a small **hub**. The program is in `parts/NN_name.py` (15 files), which the hub
`exec`s in order into ONE shared namespace — they are not importable modules. Edit the parts, not the hub.
To find code: `grep -n "def thing" parts/*.py`. Part order matters at import time (a part can only use
names defined above it at load). `scene_engine` (`13_`) is the big one (~16.6k lines).
Tests that assert on source text use `hil/_src.py: stage_source()` (hub + parts joined), never
`open("stage_lighting.py")`. `scripts/make_parts.py` made the split; `scripts/split_check.py` compares function
bodies against a reference copy.
Don't turn parts into real modules without fixing the `global` rebinds first (`_last_scan_devices`, `_TM`,
the audio child's `_diag_record`): importers would silently keep stale copies.

## Deploying

See the `party_machine` skill for router SSH/HTTP-deploy details, IPs, and the
interrupted-deploy hang gotcha.
