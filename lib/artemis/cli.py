"""The artemis command."""

import argparse
import importlib
import subprocess
import sys

from . import VERSION
from .config import Problem

APP_MODULES = ("apps", "windows", "remote", "export")


def machine_option(parser):
    """For commands whose own words come first, like "open PROGRAM"."""
    parser.add_argument("-m", "--machine", metavar="NAME", help="which machine, if you have several")


def parser():
    top = argparse.ArgumentParser(prog="artemis", description="Linux VMs that share this computer's GPU.")
    top.add_argument("--version", action="version", version=f"artemis {VERSION}")
    commands = top.add_subparsers(dest="command", metavar="COMMAND", required=True)
    for name in APP_MODULES:
        if module := app_module(name):
            module.register(commands)
    return top


def app_module(name):
    """A module of the other half of Artemis, or None if it isn't there."""
    full = f"{__package__}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as error:
        if error.name != full:
            raise
        return None


def main(argv=None):
    """Handlers get the parsed options and return an exit code or None. What
    follows "--" is in options.rest."""
    argv = list(sys.argv[1:] if argv is None else argv)
    rest = []
    if "--" in argv:
        split = argv.index("--")
        argv, rest = argv[:split], argv[split + 1:]
    options = parser().parse_args(argv)
    options.rest = rest
    try:
        return options.handler(options) or 0
    except Problem as problem:
        print(f"artemis: {problem}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("artemis: Stopped.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        sys.stderr.close()
        return 1
    except (OSError, subprocess.SubprocessError) as error:
        print(f"artemis: {error}", file=sys.stderr)
        return 1
