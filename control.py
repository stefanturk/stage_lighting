import socket
import json
import sys
import time

CONTROL_PORT = 4003

SCENES = {
    "blue": [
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
        time.sleep(0.05)
    print(f"Sent '{scene}' to {ip}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python3 control.py <bulb_ip> <scene>")
        print(f"Scenes: {list(SCENES.keys())}")
        sys.exit(1)
    control(sys.argv[1], sys.argv[2])
