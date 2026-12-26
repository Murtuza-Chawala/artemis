#!/usr/bin/env python3
"""Runs in the guest: lists its programs, and starts them.

    programs.py list            JSON on stdout: every program that a menu would show
    programs.py icons           reads IDs on stdin, one per line; JSON of PNG icons
    programs.py run ID [ARG...] starts a program by its desktop file, or a command
    programs.py play WIDTHxHEIGHT ID [ARG...]   the same, full-screen

The host never sees or runs a desktop file's command. It sends the ID back, and
this script looks the command up again, here.
"""

import base64
import ctypes
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ICON_SIZE = 128
ICON_LIMIT = 256 << 10


def data_dirs():
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    dirs = [home, *system.split(":"), os.path.expanduser("~/.local/share/flatpak/exports/share"),
            "/var/lib/flatpak/exports/share", "/var/lib/snapd/desktop"]
    return [Path(path) for path in dict.fromkeys(dirs) if path.startswith("/")]


def read_entry(path):
    """The [Desktop Entry] group of a desktop file, as a dict of raw values."""
    values, inside = {}, False
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            for line in file.read(1 << 20).splitlines():
                line = line.strip()
                if line.startswith("["):
                    inside = line == "[Desktop Entry]"
                elif inside and "=" in line and not line.startswith("#"):
                    key, value = line.split("=", 1)
                    values.setdefault(key.strip(), value.strip())
    except OSError:
        pass
    return values


def unescape(value):
    """The desktop file format's escapes for strings."""
    return re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]), value)


def desktop_files():
    """ID to path. The first directory that has an ID wins, even to hide it."""
    found = {}
    for base in data_dirs():
        root = base / "applications"
        for path in sorted(root.glob("**/*.desktop")):
            found.setdefault(str(path.relative_to(root)).replace("/", "-")[:-len(".desktop")], path)
    return found


def shown(entry):
    if entry.get("Type", "Application") != "Application" or not entry.get("Exec") or not entry.get("Name"):
        return False
    if "true" in (entry.get("NoDisplay"), entry.get("Hidden")):
        return False
    test = unescape(entry.get("TryExec", ""))
    return not test or shutil.which(test) is not None


def command(entry, path, arguments=()):
    """The words of Exec with its field codes filled in."""
    words = []
    for word in shlex.split(unescape(entry["Exec"])):
        if word in ("%f", "%F", "%u", "%U"):
            words += arguments
        elif word == "%i":
            words += ["--icon", entry["Icon"]] if entry.get("Icon") else []
        elif word == "%c":
            words.append(unescape(entry["Name"]))
        elif word == "%k":
            words.append(str(path))
        else:
            joined = " ".join(arguments)
            words.append(re.sub(r"%(.)", lambda m: {"%": "%", "c": unescape(entry["Name"]), "k": str(path)}.get(
                m[1], joined if m[1] in "fFuU" else ""), word))
    if arguments and not re.search(r"%[fFuU]", entry["Exec"]):
        words += arguments
    return words


def programs():
    for name, path in desktop_files().items():
        entry = read_entry(path)
        if shown(entry):
            yield name, path, entry


def listing():
    return [{"id": name, "name": unescape(entry["Name"]), "comment": unescape(entry.get("Comment", "")),
             "categories": [part for part in entry.get("Categories", "").split(";") if part],
             "wmclass": unescape(entry.get("StartupWMClass", "")), "terminal": entry.get("Terminal") == "true"}
            for name, _, entry in programs()]


def icon_file(name):
    """The best file for an icon's name: about ICON_SIZE pixels, or scalable."""
    if name.startswith("/"):
        return Path(name) if os.path.isfile(name) else None
    name = re.sub(r"\.(png|svg|xpm)$", "", name)
    best = (0, None)
    for base in data_dirs():
        for theme in ("hicolor", "Adwaita", "breeze", "gnome", "Papirus", "Yaru"):
            for path in (base / "icons" / theme).glob(f"*/*/{name}.*"):
                size = re.match(r"(\d+)", path.parts[-3]) or re.match(r"(\d+)", path.parts[-2])
                if path.suffix == ".svg":
                    score = 900 if "symbolic" not in str(path) else 1
                elif path.suffix == ".png":
                    pixels = int(size[1]) if size else 48
                    score = 1000 - pixels if pixels >= ICON_SIZE else pixels
                else:
                    continue
                best = max(best, (score, path), key=lambda pair: pair[0])
        for suffix in (".png", ".svg"):
            path = base / "pixmaps" / (name + suffix)
            if path.is_file():
                best = max(best, (40, path), key=lambda pair: pair[0])
    return best[1]


def icon_png(path):
    if path is None:
        return None
    try:
        if path.suffix == ".svg":
            tool = shutil.which("rsvg-convert")
            if not tool:
                return None
            done = subprocess.run([tool, "-w", str(ICON_SIZE), "-h", str(ICON_SIZE), "-a", str(path)],
                                  capture_output=True, timeout=10)
            data = done.stdout if done.returncode == 0 else b""
        else:
            data = path.read_bytes()
    except (OSError, subprocess.SubprocessError):
        return None
    return data if data.startswith(b"\x89PNG") and len(data) <= ICON_LIMIT else None


def icons(names):
    files, found = desktop_files(), {}
    for name in names:
        if name in files and (icon := read_entry(files[name]).get("Icon")):
            if data := icon_png(icon_file(unescape(icon))):
                found[name] = base64.b64encode(data).decode()
    return found


TERMINALS = (["foot"], ["konsole", "-e"], ["gnome-terminal", "--wait", "--"], ["kgx", "--"], ["xterm", "-e"])


def end_with_parent():
    """Get SIGTERM when the parent process ends: waypipe, or this script."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)


def speaks_wayland(program):
    """Whether a program is linked with Wayland's library, directly or through a
    toolkit. Scripts and programs that load it later count as no."""
    done = subprocess.run(["ldd", shutil.which(program)], capture_output=True, text=True, errors="replace")
    return "libwayland-client.so" in done.stdout


def surroundings(program):
    """What programs look at to choose Wayland, falling back to X11."""
    os.environ.update(XDG_SESSION_TYPE="wayland", QT_QPA_PLATFORM="wayland;xcb", SDL_VIDEODRIVER="wayland,x11",
                      MOZ_ENABLE_WAYLAND="1", ELECTRON_OZONE_PLATFORM_HINT="auto", _JAVA_AWT_WM_NONREPARENTING="1")
    # waypipe reads pictures through Vulkan and refuses buffers from OpenGL's usual
    # driver on a shared GPU: X11 windows then stay black. So OpenGL uses Vulkan too.
    os.environ.setdefault("MESA_LOADER_DRIVER_OVERRIDE", "zink")
    if not os.environ.get("LANG"):
        os.environ["LANG"] = "C.UTF-8"
    end_with_parent()                   # some programs run on when their window is gone
    if not os.environ.get("DISPLAY") and os.environ.get("WAYLAND_DISPLAY") and shutil.which("Xwayland"):
        # Many programs only look whether there is an X server. Without
        # xwayland-satellite, that alone would open the X server's empty window.
        if shutil.which("xwayland-satellite") or not speaks_wayland(program):
            x11_display()


def x11_display():
    """Start the helper that gives X11 programs a display."""
    done = subprocess.run([sys.executable, str(Path(__file__).with_name("x11.py"))], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    if done.stdout.startswith(":"):
        os.environ["DISPLAY"] = done.stdout.strip()


def run(name, arguments, size=None):
    """Run the program and say on stderr when it started and how it ended: some
    versions of waypipe don't pass the exit code on."""
    files = desktop_files()
    if name in files:
        entry = read_entry(files[name])
        try:
            words = command(entry, files[name], arguments)
        except (KeyError, ValueError):
            sys.exit(f"{files[name]} has no usable command.")
        if entry.get("Terminal") == "true":
            words = next((terminal for terminal in TERMINALS if shutil.which(terminal[0])), []) + words
        if entry.get("Path"):
            try:
                os.chdir(unescape(entry["Path"]))
            except OSError:
                pass
    else:
        words = [name, *arguments]
    if shutil.which(words[0]) is None:
        print(f"There is no program named {words[0]}.", file=sys.stderr)
        sys.exit(127)
    surroundings(words[0])
    if size:
        width, height = size.split("x")
        words = ["gamescope", "-f", "-W", width, "-H", height, "-w", width, "-h", height, "--", *words]
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: sys.exit(143))         # and the program with it
    print("artemis: started", file=sys.stderr, flush=True)
    try:
        code = subprocess.Popen(words, preexec_fn=end_with_parent).wait()
    except OSError as error:
        print(f"{words[0]}: {error.strerror}", file=sys.stderr)
        code = 126
    code = 128 - code if code < 0 else code
    print(f"artemis: ended {code}", file=sys.stderr, flush=True)
    sys.exit(code)


if __name__ == "__main__":
    what = sys.argv[1]
    if what == "list":
        json.dump(listing(), sys.stdout)
    elif what == "icons":
        json.dump(icons(sys.stdin.read().splitlines()), sys.stdout)
    elif what == "run":
        run(sys.argv[2], sys.argv[3:])
    elif what == "play":
        run(sys.argv[3], sys.argv[4:], sys.argv[2])
