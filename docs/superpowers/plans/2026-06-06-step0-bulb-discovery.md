# Step 0: Govee Bulb Discovery & Control

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Discover both Govee BR30 bulbs on the local Wi-Fi from the Mac and send them color/power commands — proving the Govee LAN API works before building anything else.

**Architecture:** Two standalone Python scripts using only the standard library. `discover.py` broadcasts a UDP scan packet and prints responding bulb IPs. `control.py` takes an IP and a scene name and sends the matching UDP command. No tests in the unit-test sense — success is the lights physically changing.

**Tech Stack:** Python 3, `socket`, `json` (stdlib only). No installs needed.

---

## File Map

- Create: `stage_lighting/discover.py` — UDP broadcast discovery, prints found bulb IPs
- Create: `stage_lighting/control.py` — sends a color/power command to a given IP

---

### Task 1: Write discover.py

**Files:**
- Create: `stage_lighting/discover.py`

How the Govee LAN API discovery works:
- Send a JSON scan message via UDP to multicast `239.255.255.250:4001` AND broadcast `255.255.255.255:4001`
- Bind a listener on port `4002` — bulbs respond there with their IP, SKU, and device ID
- Wait 3 seconds, collect all responses

- [ ] **Step 1: Create the file**

`stage_lighting/discover.py`:
```python
import socket
import json
import time

SCAN_MSG = json.dumps({"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}).encode()
TARGETS = [("239.255.255.250", 4001), ("255.255.255.255", 4001)]
TIMEOUT = 3


def discover():
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("", 4002))
    listener.settimeout(TIMEOUT)

    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    for addr in TARGETS:
        sender.sendto(SCAN_MSG, addr)
    sender.close()

    print(f"Scanning for {TIMEOUT}s...")
    found = []
    deadline = time.time() + TIMEOUT
    while time.time() < deadline:
        try:
            data, addr = listener.recvfrom(2048)
            msg = json.loads(data)
            ip = addr[0]
            sku = msg.get("msg", {}).get("data", {}).get("sku", "unknown")
            device = msg.get("msg", {}).get("data", {}).get("device", "unknown")
            print(f"  Bulb found: {ip}  SKU={sku}  device={device}")
            found.append(ip)
        except socket.timeout:
            break
        except Exception as e:
            print(f"  Parse error: {e} — raw: {data}")

    listener.close()
    return found


if __name__ == "__main__":
    bulbs = discover()
    if not bulbs:
        print("\nNo bulbs found. Check:")
        print("  1. Bulbs are powered on")
        print("  2. Govee app → device settings → 'LAN Control' is enabled")
        print("  3. Mac is on the same Wi-Fi as the bulbs")
    else:
        print(f"\nFound {len(bulbs)} bulb(s): {bulbs}")
```

- [ ] **Step 2: Run it with bulbs powered on**

```bash
cd /Users/the owner/Desktop/Python/stage_lighting
python3 discover.py
```

Expected output if working:
```
Scanning for 3s...
  Bulb found: 192.168.x.x  SKU=H6008  device=AA:BB:...
  Bulb found: 192.168.x.y  SKU=H6008  device=CC:DD:...

Found 2 bulb(s): ['192.168.x.x', '192.168.x.y']
```

If no bulbs found: open the Govee app on your phone → tap the bulb → gear icon → look for "LAN Control" toggle — enable it. Then retry.

- [ ] **Step 3: Note down both IPs**

Write the two IPs somewhere — you'll pass them to control.py in Task 2.

---

### Task 2: Write control.py

**Files:**
- Create: `stage_lighting/control.py`

Sends a UDP command to a specific bulb IP on port 4003. Fire-and-forget (no response needed).

Scenes supported: `blue`, `white`, `off`, `on`

- [ ] **Step 1: Create the file**

`stage_lighting/control.py`:
```python
import socket
import json
import sys

CONTROL_PORT = 4003

SCENES = {
    "blue":  [
        {"msg": {"cmd": "turn",       "data": {"value": 1}}},
        {"msg": {"cmd": "brightness", "data": {"value": 100}}},
        {"msg": {"cmd": "colorwc",    "data": {"color": {"r": 0, "g": 0, "b": 255}, "colorTemInKelvin": 0}}},
    ],
    "white": [
        {"msg": {"cmd": "turn",       "data": {"value": 1}}},
        {"msg": {"cmd": "brightness", "data": {"value": 100}}},
        {"msg": {"cmd": "colorwc",    "data": {"color": {"r": 255, "g": 255, "b": 255}, "colorTemInKelvin": 6500}}},
    ],
    "on":  [{"msg": {"cmd": "turn", "data": {"value": 1}}}],
    "off": [{"msg": {"cmd": "turn", "data": {"value": 0}}}],
}


def send_command(ip, cmd_dict):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    payload = json.dumps(cmd_dict).encode()
    sock.sendto(payload, (ip, CONTROL_PORT))
    sock.close()


def control(ip, scene):
    cmds = SCENES.get(scene)
    if not cmds:
        print(f"Unknown scene '{scene}'. Available: {list(SCENES.keys())}")
        sys.exit(1)
    for cmd in cmds:
        send_command(ip, cmd)
    print(f"Sent '{scene}' to {ip}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python3 control.py <bulb_ip> <scene>")
        print(f"Scenes: {list(SCENES.keys())}")
        sys.exit(1)
    control(sys.argv[1], sys.argv[2])
```

- [ ] **Step 2: Test blue on Bulb 1**

Replace `192.168.x.x` with the first IP from Task 1:
```bash
python3 control.py 192.168.x.x blue
```
Expected: bulb turns blue. Expected terminal output: `Sent 'blue' to 192.168.x.x`

- [ ] **Step 3: Test white on Bulb 1**

```bash
python3 control.py 192.168.x.x white
```
Expected: bulb turns white.

- [ ] **Step 4: Test off + on**

```bash
python3 control.py 192.168.x.x off
python3 control.py 192.168.x.x on
```
Expected: bulb turns off, then back on.

- [ ] **Step 5: Repeat Steps 2–4 for Bulb 2**

Replace IP with second bulb's IP from Task 1.

- [ ] **Step 6: If commands do nothing (but discovery worked)**

The bulb responded to discovery but ignores control commands — try sending the `turn` command first before color, and add a small delay:

```python
# Quick diagnostic — run this directly in python3:
import socket, json, time
ip = "192.168.x.x"  # your bulb IP

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for cmd in [
    {"msg": {"cmd": "turn", "data": {"value": 1}}},
    {"msg": {"cmd": "brightness", "data": {"value": 100}}},
    {"msg": {"cmd": "colorwc", "data": {"color": {"r": 0, "g": 0, "b": 255}, "colorTemInKelvin": 0}}},
]:
    sock.sendto(json.dumps(cmd).encode(), (ip, 4003))
    time.sleep(0.1)
sock.close()
```

---

### Task 3: Commit what works

- [ ] **Step 1: Commit**

```bash
cd /Users/the owner/Desktop/Python
git add stage_lighting/discover.py stage_lighting/control.py
git commit -m "$(cat <<'EOF'
stage_lighting: Step 0 — discover and control Govee bulbs over LAN

Proved Govee LAN API works locally: UDP broadcast discovers both BR30
bulbs, unicast commands control color/power. No cloud dependency.

- discover.py: broadcasts scan to 239.255.255.250:4001 + 255.255.255.255:4001, listens on :4002
- control.py: sends JSON commands to bulb_ip:4003 (blue/white/on/off)

Co-Authored-By: Claude Sonnet 4.6 <noreply@anthropic.com>
EOF
)"
```

---

## Troubleshooting

**Discovery finds nothing:**
1. Open Govee app → tap bulb → ⚙️ → enable "LAN Control" (if present)
2. Confirm Mac and bulbs are on the same subnet (not guest Wi-Fi)
3. Try: `python3 -c "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET,socket.SO_BROADCAST,1); s.sendto(b'{\"msg\":{\"cmd\":\"scan\",\"data\":{\"account_topic\":\"reserve\"}}}', ('255.255.255.255',4001)); print('sent')"` — if no error, packets are going out

**Control does nothing:**
- Verify LAN Control is enabled in Govee app (some models require this)
- Model B60131CS-US may use a slightly different command format — check `STAGEFLOW_PLAN.md` after this step

**Port 4002 already in use:**
```bash
lsof -i :4002
```
Kill the process using it, or change `listener.bind(("", 4002))` to `("", 4003)` and try again.
