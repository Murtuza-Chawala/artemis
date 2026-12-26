"""Guest programs in the host's application menu.

Everything a guest says about its programs may be hostile. A menu entry's command
is therefore built here from three things only: the path of artemis, the machine's
name and the program's ID, both of which are checked. The guest's own command never
leaves the guest.
"""

import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unicodedata
import zlib
from pathlib import Path

from .config import Problem, check_name, home

MARKER = "X-Artemis-Machine"
PROGRAM = "X-Artemis-Program"
# The categories that menus know. Others are dropped.
CATEGORIES = {"AudioVideo", "Audio", "Video", "Development", "Education", "Game", "Graphics", "Network",
              "Office", "Science", "Settings", "System", "Utility"}
ICON_LIMIT = 256 << 10
ICON_PIXELS = 1024


# Checking what a guest says

def check_id(program):
    """A program's ID, which becomes part of a file name and a command line."""
    if not isinstance(program, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+@ -]{0,149}", program) or program != program.strip():
        raise Problem(f"{ascii(program)[:80]} can't be a program's ID, so Artemis won't use it.")
    return program


def clean(text, limit=80):
    """One line of ordinary text: no control characters, and none that change
    the direction of the text or can't be seen."""
    text = str(text).encode("utf-8", "replace").decode()
    text = "".join(" " if unicodedata.category(char) in ("Zl", "Zp", "Zs") or char in "\t\r\n" else char for char in text)
    text = "".join(char for char in text if unicodedata.category(char)[0] != "C")
    return " ".join(text.split())[:limit].strip()


def check_png(data):
    """The PNG with only the parts that make up its picture, or None. Text and
    colour profiles, which programs parse too, are left out."""
    if not isinstance(data, bytes) or not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > ICON_LIMIT:
        return None
    at, kept, kinds = 8, [data[:8]], []
    while at + 12 <= len(data):
        length, kind = struct.unpack(">I4s", data[at:at + 8])
        end = at + 12 + length
        if end > len(data) or zlib.crc32(data[at + 4:end - 4]) != struct.unpack(">I", data[end - 4:end])[0]:
            return None
        if not kinds:
            if kind != b"IHDR" or length != 13:
                return None
            width, height = struct.unpack(">II", data[at + 8:at + 16])
            if not (0 < width <= ICON_PIXELS and 0 < height <= ICON_PIXELS):
                return None
        if kind in (b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"):
            kept.append(data[at:end])
        kinds.append(kind)
        at = end
        if kind == b"IEND":
            return b"".join(kept) if b"IDAT" in kinds else None
    return None


# Writing desktop files

def string(text):
    """A string value, with the format's escapes."""
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


def quote(word):
    """One word of an Exec line. The quoting of Exec is applied first, and then
    the escaping that every string value has."""
    if re.search(r"[\x00-\x1f\x7f]", word):
        raise Problem(f"{ascii(word)} can't be part of a menu entry.")
    word = word.replace("%", "%%")
    if not re.fullmatch(r"[A-Za-z0-9_./:@%+=,-]+", word):
        word = '"' + re.sub(r'(["`$\\])', r"\\\1", word) + '"'
    return string(word)


def launcher():
    """The artemis command that menu entries start."""
    return str(Path(sys.argv[0]).resolve()) if Path(sys.argv[0]).name == "artemis" else \
        str(Path(__file__).resolve().parents[2] / "artemis")


def entry(machine, program, icon=None):
    """The text of a menu entry. program is one item of the guest's list."""
    name, ident = check_name(machine), check_id(program["id"])
    title = clean(program.get("name", "")) or ident
    words = [launcher(), "open", "--machine", name, "--from-menu", ident]
    if os.environ.get("ARTEMIS_HOME"):
        words = ["env", f"ARTEMIS_HOME={home()}", *words]
    lines = ["[Desktop Entry]", "Type=Application", f"Name={string(f'{title} ({name})')}"]
    if comment := clean(program.get("comment", ""), 160):
        lines.append(f"Comment={string(comment)}")
    lines += [f"Exec={' '.join(quote(word) for word in words)}", f"TryExec={string(launcher())}",
              f"Icon={string(str(icon)) if icon else 'application-x-executable'}", "Terminal=false", "StartupNotify=true"]
    groups = [group for group in program.get("categories", []) if group in CATEGORIES]
    if set(groups) & {"Audio", "Video"} and "AudioVideo" not in groups:
        groups.insert(0, "AudioVideo")
    if groups:
        lines.append(f"Categories={';'.join(dict.fromkeys(groups))};")
    window = program.get("wmclass") or ident
    if isinstance(window, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+@ -]{0,149}", window):
        lines.append(f"StartupWMClass={string(window)}")
    lines += [f"{MARKER}={name}", f"{PROGRAM}={string(ident)}"]
    return "\n".join(lines) + "\n"


# Files in the user's data directory

def menu():
    data = os.environ.get("XDG_DATA_HOME")
    return (Path(data) if data and data.startswith("/") else Path.home() / ".local/share") / "applications"


def file_name(machine, ident):
    return f"artemis.{machine}.{ident.replace(' ', '_')}.desktop"


def owner(path):
    """The machine and program an entry belongs to, or None if the file isn't
    ours. Links are never ours: writing through one could change another file."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    values = dict(line.split("=", 1) for line in lines if "=" in line)
    if MARKER in values and PROGRAM in values:
        return values[MARKER], values[PROGRAM]
    return None


def write(path, data, mode=0o644):
    """Replace or create a file as a whole."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, new = tempfile.mkstemp(prefix=".artemis-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.chmod(new, mode)
        os.replace(new, path)
    except BaseException:
        os.unlink(new)
        raise


def exported(machine=None):
    """Our menu entries, sorted by name."""
    found = []
    for path in sorted(menu().glob("artemis.*.desktop")):
        if (known := owner(path)) and machine in (None, known[0]):
            found.append({"machine": known[0], "id": known[1], "file": str(path)})
    return found


def refresh():
    """Tell menus that only look when asked. Most notice by themselves."""
    if tool := shutil.which("update-desktop-database"):
        subprocess.run([tool, "-q", str(menu())], stdin=subprocess.DEVNULL, capture_output=True, timeout=20)


def add(machine, program, icon=None):
    """Write the entry for one program and return its path."""
    ident = check_id(program["id"])
    path = menu() / file_name(machine.name, ident)
    if os.path.lexists(path) and owner(path) != (machine.name, ident):
        raise Problem(f"{path} isn't from Artemis, so it was left alone. Move it away to export {ident}.")
    picture = None
    if icon and (data := check_png(icon)):
        picture = Path(machine.dir) / "icons" / f"{ident.replace(' ', '_')}.png"
        write(picture, data)
    write(path, entry(machine.name, program, picture).encode())
    refresh()
    return path


def forget(machine, ident=None):
    """Remove one program's entry, or all of a machine's. Returns their IDs."""
    gone = []
    for known in exported(machine):
        if ident in (None, known["id"]):
            Path(known["file"]).unlink(missing_ok=True)
            gone.append(known["id"])
    if gone:
        refresh()
    return gone


# Commands

def register(commands):
    from .cli import machine_option
    parser = commands.add_parser("export", help="add a guest program to this computer's application menu")
    parser.add_argument("program", nargs="?", metavar="PROGRAM", help="its name or ID, as shown by: artemis apps")
    parser.add_argument("--list", action="store_true", help="show what is in the menu")
    parser.add_argument("--json", action="store_true", help="for scripts")
    machine_option(parser)
    parser.set_defaults(handler=export_command)

    parser = commands.add_parser("unexport", help="take a guest program out of the application menu")
    parser.add_argument("program", nargs="?", metavar="PROGRAM")
    parser.add_argument("--all", action="store_true", help="all programs of the machine")
    machine_option(parser)
    parser.set_defaults(handler=unexport_command)


def export_command(options):
    if options.list:
        found = exported(options.machine)
        if options.json:
            print(json.dumps(found, indent=2))
        else:
            for known in found:
                print(f"{known['id']}  ({known['machine']})")
            if not found:
                print("Nothing is in the menu. Add a program with: artemis export PROGRAM")
        return
    if not options.program:
        raise Problem("Which program? See them with: artemis apps")
    from . import apps
    from .guest import Machine
    machine = Machine.load(options.machine, finished=True)
    program = apps.find(machine, options.program)
    path = add(machine, program, apps.icon(machine, program["id"]))
    if options.json:
        print(json.dumps({"id": program["id"], "machine": machine.name, "file": str(path)}))
    else:
        print(f"{clean(program['name'])} is in your application menu now.")


def unexport_command(options):
    from . import config as cfg
    if bool(options.program) == options.all:
        raise Problem("Name one program, or use --all.")
    name = options.machine or cfg.default_name()        # its entries can outlive a machine
    known = exported(name)
    if options.all:
        wanted = known
    else:
        word = options.program.casefold()
        wanted = [one for one in known if one["id"].casefold() == word] or \
                 [one for one in known if clean(title(one["file"])).casefold() == f"{word} ({name})"]
        if not wanted:
            raise Problem(f"{options.program} isn't in the menu. See what is with: artemis export --list")
    for one in wanted:
        forget(name, one["id"])
        print(f"{one['id']} is no longer in your application menu.")


def title(file):
    match = re.search(r"^Name=(.*)$", Path(file).read_text(encoding="utf-8"), re.M)
    return match[1] if match else ""
