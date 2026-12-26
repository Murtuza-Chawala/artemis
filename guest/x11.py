#!/usr/bin/env python3
"""Runs in the guest: gives X11 programs a display on the host's Wayland desktop.

With xwayland-satellite, every X11 window becomes a window on the host. Where a
distribution doesn't package it, X11 programs share one window, with an X server
and a small window manager in it.

Prints the display's name and stays in the background. The X server only starts
when a program connects, and stops after the last one is gone.
"""

import os
import select
import shutil
import socket
import subprocess
import sys


def listen():
    """The first free display, with a socket that programs can connect to at once."""
    os.makedirs("/tmp/.X11-unix", mode=0o1777, exist_ok=True)
    for number in range(10, 200):
        path = f"/tmp/.X11-unix/X{number}"
        with socket.socket(socket.AF_UNIX) as test:
            try:
                test.connect(path)
                continue
            except FileNotFoundError:
                pass
            except ConnectionRefusedError:
                os.unlink(path)         # left behind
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


def parent(process):
    try:
        with open(f"/proc/{process}/stat") as file:
            return int(file.read().rsplit(")", 1)[1].split()[1])
    except OSError:
        return 0


def alive(process):
    return os.path.exists(f"/proc/{process}")


def connections(path):
    with open("/proc/net/unix") as file:
        return sum(1 for line in file if line.rstrip().endswith(f" {path}") and line.split()[5] == "03")


def start(number, sock):
    """The X server, and what it needs beside it."""
    listening = ["-listenfd", str(sock.fileno())]
    if shutil.which("xwayland-satellite"):
        return [subprocess.Popen(["xwayland-satellite", f":{number}", *listening], pass_fds=[sock.fileno()])]
    running = [subprocess.Popen(["Xwayland", f":{number}", "-geometry", "1280x800", "-decorate", "-noreset", *listening],
                                pass_fds=[sock.fileno()])]
    if manager := shutil.which("matchbox-window-manager"):
        running.append(subprocess.Popen([manager, "-use_titlebar", "no"], env={**os.environ, "DISPLAY": f":{number}"}))
    return running


def main():
    number, path, sock = listen()
    program = os.getppid()              # it becomes the program
    waypipe = parent(program)
    print(f":{number}", flush=True)
    if os.fork():
        os._exit(0)
    os.setsid()
    null = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1, 2):
        os.dup2(null, stream)
    running, idle = [], 0
    try:
        while alive(waypipe):
            if not running:
                if select.select([sock], [], [], 1)[0]:
                    running = start(number, sock)
                    own = len(running) - 1              # the window manager is a program, too
                elif not alive(program):
                    break
                continue
            try:
                running[0].wait(1)
                break
            except subprocess.TimeoutExpired:
                idle = idle + 1 if not alive(program) and connections(path) <= own else 0
                if idle > 2:
                    break
    finally:
        for process in reversed(running):
            process.terminate()
        if os.path.exists(path):
            os.unlink(path)


if __name__ == "__main__":
    main()
