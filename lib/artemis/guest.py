"""A machine as the rest of Artemis sees it: settings, power and commands in it."""

import shlex
import subprocess
import time
from pathlib import Path

from . import config as cfg
from .config import Problem

USER = "artemis"                        # the account in every guest


class Machine:
    """One VM. Its directory holds config.json, the disk, its SSH key and logs."""

    def __init__(self, name):
        self.name = cfg.check_name(name)
        self.dir = cfg.home() / name
        self.config = cfg.read_json(self.dir / "config.json")

    @classmethod
    def load(cls, name=None, finished=False):
        """An existing machine, or the default one. With finished, one that
        "artemis create" has completed."""
        machine = cls(name or cfg.default_name())
        if not machine.config:
            known = ", ".join(cfg.names())
            raise Problem(f"There is no machine named \"{machine.name}\". " +
                          (f"You have: {known}" if known else "Create one with: artemis create"))
        if finished and not machine.ready:
            raise Problem(f"\"{machine.name}\" isn't finished yet. Continue with: artemis create {machine.name}")
        return machine

    # Settings

    @property
    def ready(self):
        return self.config.get("stage") == "ready"

    @property
    def runtime(self):
        """The directory for sockets and process IDs."""
        return cfg.runtime_dir(self.dir)

    def save(self, **changes):
        """Change settings on disk. Other commands may have changed others."""
        with cfg.lock(self.dir / "config.lock", wait=10):
            self.config = {**cfg.read_json(self.dir / "config.json"), **changes}
            cfg.write_json(self.dir / "config.json", self.config)

    def lock(self, wait=0):
        """Hold this while changing the machine's power or files."""
        return cfg.lock(self.dir / "lock", wait)

    # Power

    @property
    def running(self):
        from . import qemu
        return qemu.pid(self) is not None

    def start(self, wait=True):
        """Turn it on if it is off and, unless told not to, wait for SSH."""
        from . import qemu
        with self.lock(wait=180):       # another command may be starting it too
            if not self.running:
                self.config = cfg.read_json(self.dir / "config.json")
                qemu.start(self)
        if wait:
            self.wait_reachable()

    def stop(self, force=False, timeout=120):     # systemd gives a stuck service 90 s
        """Shut it down and wait until it is off."""
        from . import qemu
        with self.lock(wait=10):
            qemu.stop(self, force, timeout)

    # Commands in the guest

    def ssh_argv(self, *extra, user=None, share=False):
        """The ssh command line up to and including the destination. Options in
        extra come before it; append the remote command yourself. With share,
        commands use one connection, which is quicker, but don't add tunnels to it."""
        if "ssh_port" not in self.config:
            raise Problem(f"\"{self.name}\" was never started. Start it with: artemis start {self.name}")
        control = ["-o", "ControlMaster=auto", "-o", f"ControlPath={self.runtime}/ssh-%r", "-o", "ControlPersist=60"] \
            if share else ["-o", "ControlPath=none"]
        return ["ssh", "-F", "none", "-p", str(self.config["ssh_port"]), "-i", str(self.dir / "id"),
                "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "HostKeyAlias=artemis", "-o", "StrictHostKeyChecking=yes",
                "-o", f"UserKnownHostsFile=\"{self.dir / 'known_hosts'}\"", "-o", "GlobalKnownHostsFile=/dev/null",
                "-o", "ServerAliveInterval=15", "-o", "LogLevel=ERROR", *control,
                *map(str, extra), f"{user or USER}@127.0.0.1"]

    def run(self, argv, input=None, check=True, user=None, timeout=None, capture=True):
        """Run a command in the guest. A list is passed on word for word, a string
        is run by sh. user="root" uses sudo. Returns a CompletedProcess whose
        output is text, or bytes if input is bytes."""
        words = ["sh", "-c", argv] if isinstance(argv, str) else [str(word) for word in argv]
        if user and user != USER:
            words = ["sudo", "-n", "-H", "-u", user, "--", *words]
        binary = isinstance(input, (bytes, bytearray))
        give = {"stdin": subprocess.DEVNULL} if input is None else {"input": input}
        take = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE} if capture else {}
        try:
            done = subprocess.run([*self.ssh_argv(share=True), shlex.join(words)], text=not binary, timeout=timeout,
                                  **({"errors": "replace"} if not binary else {}), **give, **take)
        except subprocess.TimeoutExpired:
            raise Problem(f"\"{words[0]}\" in {self.name} gave no answer within {timeout:.0f} s.") from None
        if check and done.returncode:
            text = (done.stderr or done.stdout or "") if capture else ""
            text = text.decode(errors="replace") if isinstance(text, bytes) else text
            last = "\n".join(text.strip().splitlines()[-5:])
            what = "Can't reach the machine" if done.returncode == 255 else f"\"{shlex.join(words)[:120]}\" failed ({done.returncode})"
            raise Problem(f"{what} in {self.name}{': ' + last if last else '.'}")
        return done

    def put(self, local, remote, mode=0o644, user=None):
        """Copy a file, or bytes, to an absolute path in the guest. Its directory
        is made if needed, and the file appears complete or not at all."""
        data = bytes(local) if isinstance(local, (bytes, bytearray)) else Path(local).read_bytes()
        script = ('set -e; mkdir -p "$(dirname "$1")"; new=$(mktemp "$1.XXXXXX"); trap \'rm -f "$new"\' EXIT; '
                  'cat > "$new"; chmod "$2" "$new"; mv -f "$new" "$1"')
        self.run(["sh", "-c", script, "sh", str(remote), f"{mode:o}"], input=data, user=user)

    def reachable(self, timeout=10):
        try:
            return self.run(["true"], check=False, timeout=timeout).returncode == 0
        except Problem:
            return False

    def wait_reachable(self, timeout=180):
        """Wait until the guest answers over SSH."""
        end = time.monotonic() + timeout
        while not self.reachable():
            if not self.running:
                raise Problem(f"{self.name} stopped while it was starting. See {self.dir / 'qemu.log'} and {self.dir / 'console.log'}")
            if time.monotonic() > end:
                raise Problem(f"{self.name} didn't answer within {timeout:.0f} s. Its messages are in {self.dir / 'console.log'}")
            time.sleep(0.3)

    def wait_ready(self, timeout=180):
        """Wait until the guest answers and "artemis create" has finished with it."""
        end = time.monotonic() + timeout
        self.wait_reachable(timeout)
        while not self.ready:
            if time.monotonic() > end:
                raise Problem(f"\"{self.name}\" isn't finished yet. Continue with: artemis create {self.name}")
            time.sleep(1)
            self.config = cfg.read_json(self.dir / "config.json")

    # Network

    def forward(self, guest_port, host_port=None, proto="tcp"):
        """Make a guest port reachable at 127.0.0.1 on the host, now and after
        every start. Returns the host's port, a free one if none is given."""
        from . import qemu
        if proto not in ("tcp", "udp"):
            raise ValueError(proto)
        known = self.config.get("forwards", [])
        for entry in known:
            if (entry["guest"], entry["proto"]) == (guest_port, proto) and host_port in (None, entry["host"]):
                return entry["host"]
        host_port = host_port or qemu.free_port(proto)
        entry = {"guest": guest_port, "host": host_port, "proto": proto}
        if self.running:
            qemu.add_forward(self, entry)
        self.save(forwards=[*known, entry])
        return host_port

    def unforward(self, host_port, proto="tcp"):
        """Undo forward()."""
        from . import qemu
        for entry in self.config.get("forwards", []):
            if (entry["host"], entry["proto"]) == (host_port, proto):
                if self.running:
                    qemu.remove_forward(self, entry)
                self.save(forwards=[other for other in self.config["forwards"] if other != entry])
