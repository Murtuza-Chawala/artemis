"""Guest programs in their own windows on the host, with waypipe over SSH.

waypipe carries the Wayland protocol, so windows, the clipboard and the pointer are
handled by the host's own desktop. Frames that the guest's GPU drew are read back
once in the guest and sent as differences, or as video for games. Sound takes
another way: the VM's sound card plays through the host's.
"""

import functools
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

from . import apps
from .config import Problem, say

STARTED = "artemis: started"            # programs.py prints this right before the program runs
ENDED = re.compile(r"^artemis: ended (\d+)$", re.M)              # and this afterwards
NOISE = re.compile(r" waypipe-|^Error: \"src/main\.rs|^timeout: ")    # waypipe's own messages
INSTALL = "Install your distribution's package \"waypipe\": pacman -S waypipe, apt install waypipe or dnf install waypipe."


def waypipe():
    """The host's waypipe."""
    program = os.environ.get("ARTEMIS_WAYPIPE") or shutil.which("waypipe")
    if not program or not os.access(program, os.X_OK):
        raise Problem(f"Guest programs in their own windows need waypipe on this computer. {INSTALL}")
    return program


@functools.cache
def options_of(program):
    """The options that this version knows."""
    done = subprocess.run([program, "--help"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=20)
    return set(re.findall(r"--[a-z-]+", done.stdout + done.stderr))


def display():
    """Whether there is a Wayland session to open windows in."""
    name, runtime = os.environ.get("WAYLAND_DISPLAY"), os.environ.get("XDG_RUNTIME_DIR", "")
    if not name or not os.path.exists(os.path.join(runtime, name)):
        raise Problem("Opening windows needs a Wayland session on this computer. Without one, use: artemis desktop")


def hardware_video(machine):
    """Whether the guest reaches the GPU's video encoder, which needs a native context."""
    mode = (machine.config.get("running") or {}).get("gpu_mode") or machine.config.get("gpu_mode")
    return mode in ("native", "both")


def command(machine, program, arguments=(), play=False):
    """The command line that opens a program."""
    binary = waypipe()
    known = options_of(binary)
    argv = [binary]
    if "--remote-socket" in known:      # private directories instead of /tmp, on both sides
        argv += ["--socket", str(machine.runtime / "wp"), "--remote-socket", f"/run/user/{machine.config.get('uid', 1000)}/wp"]
    if "--secctx" in known:             # the host's desktop then treats it as sandboxed
        argv += ["--secctx", "io.github.artemis"]
    if play and hardware_video(machine):
        argv += ["--video", "h264,hw"]
    # The quickest cipher on processors with AES. ssh_argv() starts with "ssh".
    ssh = machine.ssh_argv("-c", "aes128-gcm@openssh.com,aes256-gcm@openssh.com,chacha20-poly1305@openssh.com")
    width, height = machine.config.get("resolution", (1920, 1080))
    how = ["play", f"{int(width)}x{int(height)}"] if play else ["run"]
    remote = ["python3", f"{apps.GUEST}/programs.py", *how, program, *arguments]
    # waypipe passes these words to ssh, which joins them for the guest's shell.
    return [*argv, "ssh", *ssh[1:], *(quote(word) for word in remote)]


def quote(word):
    """For the guest's shell."""
    return word if re.fullmatch(r"[A-Za-z0-9_./:=@%+,-]+", word) else "'" + word.replace("'", "'\\''") + "'"


def log_file(machine, program):
    directory = Path(machine.dir) / "logs"
    directory.mkdir(exist_ok=True)
    return directory / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', program)[:60]}.log"


def messages(path):
    """What a log says to the user: the program's last words, not waypipe's."""
    text = Path(path).read_text(errors="replace")
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("artemis: ") and not NOISE.search(line)]
    from .export import clean
    return clean(" ".join(lines[-3:]), 400)


def outcome(process, log):
    """The exit code of a program that has ended. Not every waypipe passes it on."""
    text = Path(log).read_text(errors="replace")
    if ended := ENDED.search(text):
        return int(ended[1])
    return process.returncode or (0 if STARTED in text else 127)


def launch(machine, program, arguments=(), play=False, timeout=30):
    """Open a program and return its process and log once it runs."""
    log = log_file(machine, program)
    with open(log, "wb") as file:
        process = subprocess.Popen(command(machine, program, arguments, play), stdin=subprocess.DEVNULL, stdout=file, stderr=file,
                                   start_new_session=True, cwd="/")
    end = time.monotonic() + timeout
    while STARTED not in log.read_text(errors="replace"):
        if process.poll() is not None:
            break
        if time.monotonic() > end:
            os.killpg(process.pid, signal.SIGTERM)
            raise Problem(f"{program} didn't start within {timeout} s. See {log}")
        time.sleep(0.05)
    settled = time.monotonic() + 1    # a program that can't start usually ends at once
    while process.poll() is None and time.monotonic() < settled:
        time.sleep(0.05)
    if process.poll() is not None and (code := outcome(process, log)):
        raise Problem(f"{program} closed again right away: {messages(log) or f'exit code {code}'}")
    return process, log


def choose(machine, wanted):
    """The ID of a program in the menu, or the word itself, which may be any
    command in the guest."""
    found = apps.match(apps.programs(machine), wanted) if "/" not in wanted else None
    return found["id"] if found else wanted


# Commands

def register(commands):
    from .cli import machine_option
    for name, text in (("open", "open a guest program in its own window"),
                       ("play", "open a guest program or game full-screen, with the shortest delay")):
        parser = commands.add_parser(name, help=text)
        machine_option(parser)
        parser.add_argument("--wait", action="store_true", help="return when the program has ended")
        parser.add_argument("--json", action="store_true", help="for scripts")
        parser.add_argument("--from-menu", action="store_true", help="show messages as notifications")
        parser.add_argument("program", metavar="PROGRAM", help="its name or ID, as shown by \"artemis apps\", or a command in the guest")
        parser.add_argument("arguments", metavar="ARGS", nargs="...", help="passed to the program")
        parser.set_defaults(handler=open_command, play=name == "play")


def open_command(options):
    try:
        return open_program(options)
    except Problem as problem:
        if options.from_menu:
            notify(str(problem))
        raise


def open_program(options):
    from .guest import Machine
    waypipe()                           # before starting a machine for nothing
    display()
    machine = Machine.load(options.machine, finished=True)
    if options.from_menu and not machine.running:
        notify(f"Starting {machine.name}. This takes a few seconds.")
    apps.ready(machine)
    if options.play and "gamescope" not in machine.config.get("helpers", []):
        raise Problem(f"Playing full-screen needs gamescope in {machine.name}, and its distribution doesn't have it. Use: artemis open")
    program = choose(machine, options.program)
    process, log = launch(machine, program, [*options.arguments, *options.rest], options.play)
    if options.json:
        print(json.dumps({"machine": machine.name, "program": program, "pid": process.pid, "log": str(log)}), flush=True)
    elif not options.from_menu:
        say(f"{program} is open.")
    if options.wait:
        process.wait()
        return outcome(process, log)
    return None


def notify(text):
    """For programs started from a menu, where nobody sees a terminal."""
    if tool := shutil.which("notify-send"):
        subprocess.run([tool, "--app-name=Artemis", "--", "Artemis", text], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
