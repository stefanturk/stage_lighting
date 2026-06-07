# Stage Lighting — Design Spec

**Date:** 2026-06-06  
**Status:** Step 0 in progress

## What this is

A local Wi-Fi stage lighting controller for 2 Govee BR30 bulbs (model B60131CS-US). No cloud. No internet dependency at runtime. iPad is the remote, GL.iNet GL-SFT1200 router is the brain.

## Why

The Govee app is a home lighting app. We want stage lighting — scenes that fire instantly, timing loops that don't care if the iPad sleeps, and a UI designed for a performer not a homeowner.

## Final architecture (when done)

```
iPad Safari (big buttons)
  → HTTP POST to GL.iNet router
  → Python controller on router (owns all timing)
  → UDP port 4003 → Govee Bulb 1
                  → Govee Bulb 2
```

During development, Mac browser replaces iPad and Mac Python replaces the router script. Same code either way.

---

## Development Roadmap

### Step 0 — Prove we can talk to the bulbs (NOW)

**Goal:** Discover both bulbs from the Mac over Wi-Fi and send a color command.

Two scripts:
- `discover.py` — broadcasts UDP to find bulbs, prints their IPs
- `control.py <ip> <scene>` — sends a color/power command to one bulb

Govee LAN API uses UDP port 4003. Discovery is a broadcast JSON packet; bulbs respond with their IP and device ID. Control is a unicast JSON packet to the bulb's IP.

**Success:** Both bulbs respond to discovery, one turns blue on command.

**2 bulbs, numbered left to right:** Bulb 1, Bulb 2.

### Step 1 — Router talks to bulbs

SSH into GL.iNet (192.168.8.1), install Python 3, run the Step 0 scripts from the router. If bulbs respond, the router can be the bridge.

### Step 2 — Build the controller

Python HTTP server on the router. 4 scenes: BLUE, WHITE, OFF, ALTERNATE. ALTERNATE runs a background thread — white/blue swap every 4 seconds, loop runs on router independent of iPad. HTML page with scene buttons. MockDriver for Mac dev (prints commands), GoveeDriver for production (UDP to real bulbs).

### Step 3 — Design the real GUI

Dedicated session. Full stage lighting aesthetic. Not a priority until Step 2 is working end-to-end.

---

## Govee LAN API (to be verified in Step 0)

Discovery broadcast → `255.255.255.255:4001`
```json
{"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}
```

Bulbs respond on port `4002` with their IP, SKU, device ID.

Control command → `<bulb_ip>:4003`
```json
{"msg": {"cmd": "colorwc", "data": {"color": {"r": 0, "g": 0, "b": 255}, "colorTemInKelvin": 0}}}
```

Power:
```json
{"msg": {"cmd": "turn", "data": {"value": 1}}}
```

Brightness:
```json
{"msg": {"cmd": "brightness", "data": {"value": 100}}}
```

These are based on community documentation. Step 0 validates whether B60131CS-US actually responds to them.

---

## What we're NOT building yet

- GUI design (Step 3, separate session)
- Scene library / beat-sync
- Router deployment
- Any cloud integration
