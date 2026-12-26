"""Where machines live, their settings, locks, and what commands print."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

GIB = 1 << 30
RESERVED = {"images"}                   # directories beside the machines


class Problem(Exception):
    """Something the user can act on. The text says what to do next."""


def say(text):
    """Progress, on stderr so that stdout stays usable by scripts."""
    print(text, file=sys.stderr, flush=True)


def home():
    """The directory that holds every machine and the downloaded images."""
    if chosen := os.environ.get("ARTEMIS_HOME"):
        return Path(chosen).expanduser().absolute()
    data = os.environ.get("XDG_DATA_HOME")
    return (Path(data) if data else Path.home() / ".local/share") / "artemis"


def runtime_base():
    base = os.environ.get("XDG_RUNTIME_DIR")
    return Path(base) / "artemis" if base and os.path.isdir(base) else Path(f"/tmp/artemis-{os.getuid()}")


def runtime_dir(directory):
    """A short private directory for a machine's sockets, whose names can hold
    only about 100 characters. It is emptied when the computer restarts. The
    machine has the same one however its own directory was reached."""
    base = runtime_base()
    base.mkdir(mode=0o700, exist_ok=True)
    found = base.lstat()
    if found.st_uid != os.getuid() or found.st_mode & 0o077 or not base.is_dir() or base.is_symlink():
        raise Problem(f"{base} is not private to you, so Artemis won't use it. Remove it and try again.")
    path = base / hashlib.sha256(os.fsencode(os.path.realpath(directory))).hexdigest()[:12]
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def check_name(name):
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?", name) or name in RESERVED:
        raise Problem(f"\"{name}\" can't be a machine's name. Use up to 40 small letters, digits and hyphens.")
    return name


def names():
    """Every machine, finished or not."""
    try:
        return sorted(path.parent.name for path in home().glob("*/config.json"))
    except OSError:
        return []


def default_name():
    """The machine that commands mean when none is named."""
    known = names()
    if not known:
        raise Problem("There is no machine yet. Create one with: artemis create")
    chosen = read_json(home() / "settings.json").get("default")
    if chosen in known:
        return chosen
    if len(known) == 1:
        return known[0]
    raise Problem(f"There are several machines: {', '.join(known)}. Name one, or choose the default with: "
                  f"artemis settings {known[0]} --default")


def set_default(name):
    write_json(home() / "settings.json", {**read_json(home() / "settings.json"), "default": name})


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise Problem(f"Can't read {path}: {error}") from None


def write_json(path, value):
    """Replace a file as a whole, so that a crash leaves the old or the new one."""
    path = Path(path)
    new = path.with_name(f".{path.name}.{os.getpid()}")
    new.write_text(json.dumps(value, indent=2) + "\n")
    new.replace(path)


@contextlib.contextmanager
def lock(path, wait=0, busy="Another artemis command is working on this machine. Wait for it to finish."):
    """Hold a lock file. The kernel frees it if this command dies."""
    with open(path, "a") as file:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Problem(busy) from None
                time.sleep(0.1)
        yield


def overlap(one, other):
    """Whether two directories are the same or one contains the other, also
    through links and mounts. Either may not exist yet."""
    one, other = Path(os.path.realpath(one)), Path(os.path.realpath(other))
    if one.is_relative_to(other) or other.is_relative_to(one):
        return True
    for inner, outer in ((one, other), (other, one)):
        for parent in (inner, *inner.parents):
            with contextlib.suppress(OSError):
                if os.path.samefile(parent, outer):
                    return True
    return False


def share_directory(text, anyway=False):
    """The folder to share, if the guest may have it. It is asked for again at
    every start, because links and folders change."""
    path = Path(os.path.realpath(Path(text).expanduser()))
    if not path.is_dir():
        raise Problem(f"The folder {path} doesn't exist.")
    for private in (home(), runtime_base()):
        if overlap(path, private):
            raise Problem(f"{path} can't be shared, because Artemis keeps its machines and their keys in {private}. Choose another folder.")
    if not anyway and Path(os.path.realpath(Path.home())).is_relative_to(path):
        raise Problem(f"Sharing {path} gives the guest your personal files, keys and passwords. Choose a folder in it, or add --share-anyway.")
    return str(path)


def size(number):
    """1536000000 as 1.4 GB."""
    for unit in ("bytes", "KB", "MB"):
        if number < 1024:
            return f"{number:.0f} {unit}"
        number /= 1024
    return f"{number:.1f} GB"
