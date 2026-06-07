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
