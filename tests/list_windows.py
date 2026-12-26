#!/usr/bin/env python3
"""Prints the windows of a wlroots compositor, one "app ID<tab>title" per line,
by speaking its zwlr_foreign_toplevel_manager_v1 protocol. For e2e-apps.sh."""

import os
import socket
import struct
import sys

sock = socket.socket(socket.AF_UNIX)
sock.settimeout(5)
sock.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"]))
MANAGER = "zwlr_foreign_toplevel_manager_v1"


def text(value):
    data = value.encode() + b"\0"
    return struct.pack("<I", len(data)) + data + b"\0" * (-len(data) % 4)


def send(target, code, payload):
    sock.sendall(struct.pack("<II", target, (8 + len(payload)) << 16 | code) + payload)


def read_text(data, at=0):
    size, = struct.unpack_from("<I", data, at)
    return data[at + 4:at + 3 + size].decode(errors="replace")


def events(until):
    """Events until the compositor has answered the given sync."""
    buffer = b""
    while True:
        while len(buffer) >= 8 and len(buffer) >= struct.unpack_from("<I", buffer, 4)[0] >> 16:
            target, head = struct.unpack_from("<II", buffer)
            data, buffer = buffer[8:head >> 16], buffer[head >> 16:]
            if target == until:
                return
            yield target, head & 0xFFFF, data
        buffer += sock.recv(65536) or sys.exit("The compositor closed the connection.")


send(1, 1, struct.pack("<I", 2))                        # wl_display.get_registry: object 2
send(1, 0, struct.pack("<I", 3))                        # wl_display.sync: object 3
number = None
for target, code, data in events(3):
    if (target, code) == (2, 0) and read_text(data, 4) == MANAGER:
        number, = struct.unpack_from("<I", data)
if number is None:
    sys.exit("This compositor doesn't list its windows.")
send(2, 0, struct.pack("<I", number) + text(MANAGER) + struct.pack("<II", 1, 4))     # bind as object 4
send(1, 0, struct.pack("<I", 5))
windows = {}
for target, code, data in events(5):
    if (target, code) == (4, 0):                        # a new window
        windows[struct.unpack_from("<I", data)[0]] = ["", ""]
    elif target in windows and code in (0, 1):          # its title, its app ID
        windows[target][1 - code] = read_text(data)
for title in windows.values():
    print("\t".join(title))
