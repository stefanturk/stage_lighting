# Claude Code Instructions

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

## Deploying

See the `party_machine` skill for router SSH/HTTP-deploy details, IPs, and the
interrupted-deploy hang gotcha.
