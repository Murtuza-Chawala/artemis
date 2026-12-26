"""The guest's programs, and what the guest needs so that they feel local."""

import base64
import hashlib
import json
import sys
import textwrap
import time
from pathlib import Path

from . import config as cfg
from .config import Problem, say
from .export import check_id, check_png, clean

FILES = Path(__file__).resolve().parents[2] / "guest"
GUEST = "/usr/local/lib/artemis"        # where those files are in the guest
PROGRAMS = 5000                         # more than this isn't a program list


# Files in the guest

def install_files(machine):
    """Copy Artemis' files into the guest, if it has other versions of them."""
    files = {path.name: path.read_bytes() for path in sorted(FILES.iterdir()) if path.is_file()}
    known = hashlib.sha256(b"".join(name.encode() + b"\0" + hashlib.sha256(data).digest() for name, data in files.items())).hexdigest()
    if machine.config.get("guest_files") == known:
        return False
    for name, data in files.items():
        machine.put(data, f"{GUEST}/{name}", 0o755 if data.startswith(b"#!") else 0o644, user="root")
    machine.save(guest_files=known)
    return True


def provision(machine):
    """Install what programs in windows, sound and the desktop need. It can run
    again at any time, and changes nothing that is already in place."""
    install_files(machine)
    say("Installing the desktop and window support. This downloads a few hundred MB.")
    for attempt in range(3):            # mirrors fail now and then
        done = machine.run(["sh", f"{GUEST}/provision.sh"], user="root", check=False, timeout=2400)
        if done.returncode == 0:
            break
        if attempt < 2:
            say("That didn't work. Trying again.")
            time.sleep(5)
    else:
        last = clean(" ".join((done.stderr or done.stdout).strip().splitlines()[-3:]), 400)
        raise Problem(f"Can't install the desktop in {machine.name}: {last}")
    look_again(machine)
    refresh(machine)


def look_again(machine):
    """Note which helpers the guest has, so that opening a program needn't ask."""
    done = machine.run(["sh", "-c", "for name in waypipe xwayland-satellite Xwayland gamescope labwc tailremote; do "
                        "command -v $name >/dev/null && echo $name; done; true"])
    machine.save(helpers=[word for word in done.stdout.split() if word.replace("-", "").isalnum()][:20])


# The list

def ask(machine, *words, input=None, timeout=60):
    """An answer in JSON from programs.py. The guest may send anything."""
    done = machine.run(["python3", f"{GUEST}/programs.py", *words], input=input, timeout=timeout)
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise Problem(f"{machine.name} sent a program list that Artemis can't read.") from None


def checked(found):
    """The usable programs of a list from the guest, each with known keys only."""
    programs = {}
    for one in found[:PROGRAMS] if isinstance(found, list) else ():
        try:
            ident = check_id(one["id"])
            name = clean(one["name"])
        except (Problem, KeyError, TypeError):
            continue
        groups, window = one.get("categories"), one.get("wmclass")
        programs[ident] = {
            "id": ident, "name": name or ident, "comment": clean(one.get("comment") or "", 160),
            "categories": [clean(group, 40) for group in groups[:20] if isinstance(group, str)] if isinstance(groups, list) else [],
            "wmclass": clean(window, 150) if isinstance(window, str) else "", "terminal": one.get("terminal") is True,
        }
    return sorted(programs.values(), key=lambda program: (program["name"].casefold(), program["id"]))


def refresh(machine):
    """Ask the guest for its programs and icons, and keep the answer."""
    programs = checked(ask(machine, "list"))
    pictures = ask(machine, "icons", input="\n".join(program["id"] for program in programs))
    directory = machine.dir / "icons"
    directory.mkdir(exist_ok=True)
    for program in programs:
        try:
            data = check_png(base64.b64decode(pictures.get(program["id"], ""), validate=True))
        except (ValueError, TypeError, AttributeError):
            data = None
        file = icon_path(machine, program["id"])
        if data:
            file.write_bytes(data)
        program["icon"] = str(file) if file.is_file() else None
    cfg.write_json(machine.dir / "programs.json", {"programs": programs})
    return programs


def icon_path(machine, ident):
    return Path(machine.dir) / "icons" / f"{check_id(ident).replace(' ', '_')}.png"


def icon(machine, ident):
    try:
        return icon_path(machine, ident).read_bytes()
    except OSError:
        return None


def programs(machine, again=False):
    """The list from last time, or from the guest."""
    known = cfg.read_json(machine.dir / "programs.json").get("programs")
    if known is None or again:
        ready(machine)
        known = refresh(machine)
    return known


def ready(machine):
    """Turn the machine on if it is off, and wait until it can open programs."""
    if not machine.running:
        say(f"Starting {machine.name}.")
        machine.start()
    machine.wait_ready()
    install_files(machine)


def match(known, wanted):
    """The program that a word means: its ID, its name, the last part of its ID,
    or the only one whose name begins like that."""
    word = wanted.casefold()
    for same in (lambda one: one["id"] == wanted, lambda one: one["id"].casefold() == word, lambda one: one["name"].casefold() == word,
                 lambda one: one["id"].casefold().rsplit(".", 1)[-1] == word, lambda one: one["name"].casefold().startswith(word)):
        found = [one for one in known if same(one)]
        if len(found) == 1:
            return found[0]
        if found:
            raise Problem(f"\"{wanted}\" could be {', '.join(one['id'] for one in found[:6])}. Use one of these.")
    return None


def find(machine, wanted):
    """A program of the list. One that was installed since then is found too."""
    if found := match(programs(machine), wanted) or match(programs(machine, again=True), wanted):
        return found
    raise Problem(f"{machine.name} has no program named \"{wanted}\" in its menu. See them with: artemis apps")


# Commands

def register(commands):
    from .cli import machine_option
    parser = commands.add_parser("apps", help="list the guest's programs")
    parser.add_argument("--refresh", action="store_true", help="look again, for example after installing a program")
    parser.add_argument("--json", action="store_true", help="for scripts")
    machine_option(parser)
    parser.set_defaults(handler=apps_command)


def apps_command(options):
    from .guest import Machine
    machine = Machine.load(options.machine, finished=True)
    known = programs(machine, options.refresh)
    if options.json:
        print(json.dumps(known, indent=2))
        return
    width = min(36, max((len(one["name"]) for one in known), default=0))
    for one in known:
        print(f"{textwrap.shorten(one['name'], 36, placeholder='…'):{width}}  {one['id']}")
    if not known:
        print("No programs with a menu entry were found.", file=sys.stderr)
