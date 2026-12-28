#!/usr/bin/env python3
"""Give the app's copy of Python its own LC_UUID (used by make_app.sh, before signing).

macOS's Local Network permission tells programs apart by the LC_UUID inside the executable. The app's `python` is a
straight copy of Steezy Studio's, so both carried the same one, and macOS dropped the app's connections to the Pi
(kernel log: "tcp drop outgoing ... reason: NECP", error 65) while the same code run from Terminal got through
(2026-12-28). The new UUID is made from the bundle id, so it is the same after every rebuild.

    python3 own_uuid.py <executable> <bundle id>
"""
import struct
import sys
import uuid

MH_MAGIC_64, LC_UUID = 0xFEEDFACF, 0x1B


def set_uuid(path: str, bundle_id: str) -> uuid.UUID:
    new = uuid.uuid5(uuid.NAMESPACE_DNS, bundle_id)
    with open(path, "r+b") as f:
        magic, _cpu, _sub, _type, ncmds, _size, _flags, _res = struct.unpack("<8I", f.read(32))
        if magic != MH_MAGIC_64:
            raise ValueError("not a single-architecture 64-bit program")
        for _ in range(ncmds):
            at = f.tell()
            cmd, size = struct.unpack("<2I", f.read(8))
            if cmd == LC_UUID:
                f.write(new.bytes)
                return new
            f.seek(at + size)
    raise ValueError("no LC_UUID in it")


if __name__ == "__main__":
    print("Own network identity: %s" % set_uuid(sys.argv[1], sys.argv[2]))
