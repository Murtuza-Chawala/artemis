#!/usr/bin/env python3
"""Runs in the guest where xwayland-satellite isn't packaged: X11 programs get one
window of their own, with an X server and a small window manager in it.

Prints the display's name and stays in the background. The X server only starts
when a program connects, and ends with the Wayland connection.
"""

import ctypes
import os
import select
import shutil
import signal
import socket
import subprocess
import sys


def listen():
    """The first free display number, with its two sockets."""
    os.makedirs("/tmp/.X11-unix", mode=0o1777, exist_ok=True)
    for number in range(10, 100):
        path = f"/tmp/.X11-unix/X{number}"
        if os.path.exists(path):
            with socket.socket(socket.AF_UNIX) as test:
                try:
                    test.connect(path)
                    continue
                except ConnectionRefusedError:
                    os.unlink(path)     # left behind
                except OSError:
                    continue
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.bind(path)
        except OSError:
            continue
        sock.listen(8)
        return number, path, sock
    sys.exit("No X display is free.")


number, path, sock = listen()
print(f":{number}", flush=True)
owner = os.getppid()                    # becomes the program
if os.fork():
    os._exit(0)
os.setsid()
null = os.open(os.devnull, os.O_RDWR)
for stream in (0, 1, 2):
    os.dup2(null, stream)


def alive():
    try:
        os.kill(owner, 0)
        return True
    except OSError:
        return False


server = None
try:
    while alive():
        if select.select([sock], [], [], 1)[0]:
            server = subprocess.Popen(["Xwayland", f":{number}", "-rootful", "-geometry", "1280x800", "-noreset",
                                       "-listenfd", str(sock.fileno())], pass_fds=[sock.fileno()])
            manager = shutil.which("matchbox-window-manager")
            if manager:
                subprocess.Popen([manager, "-use_titlebar", "no"], env={**os.environ, "DISPLAY": f":{number}"},
                                 preexec_fn=lambda: ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0))
            while alive() and server.poll() is None:
                try:
                    server.wait(1)
                except subprocess.TimeoutExpired:
                    pass
            break
finally:
    if server and server.poll() is None:
        server.terminate()
    if os.path.exists(path):
        os.unlink(path)
