"""What a new guest is told at its first start: its account, its keys and its name.

cloud-init in the image reads this from a small drive labelled "cidata". QEMU
presents the directory as that drive, so no program is needed to build an image.
"""

import json
import subprocess

from .config import Problem
from .guest import USER


def keys(directory):
    """Make the machine's SSH keys once: "id" is ours, "host" is the guest's own,
    so that even the first connection is checked."""
    for name in ("id", "host"):
        path = directory / name
        if not path.with_suffix(".pub").exists():
            path.unlink(missing_ok=True)
            done = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "artemis", "-f", str(path)],
                                  capture_output=True, text=True, stdin=subprocess.DEVNULL)
            if done.returncode:
                raise Problem(f"Can't make an SSH key: {done.stderr.strip()}")
    (directory / "known_hosts").write_text(f"artemis {(directory / 'host.pub').read_text()}")


def documents(name, uid, public_key, host_key, host_public_key, mac):
    """The files for cloud-init. JSON is valid YAML."""
    user = {
        "name": USER, "uid": uid, "shell": "/bin/bash", "lock_passwd": True,
        "sudo": "ALL=(ALL) NOPASSWD:ALL", "ssh_authorized_keys": [public_key.strip()],
    }
    user_data = {
        "users": [user], "disable_root": True, "ssh_pwauth": False,
        "ssh_deletekeys": True, "ssh_genkeytypes": ["ed25519"],
        "ssh_keys": {"ed25519_private": host_key, "ed25519_public": host_public_key.strip()},
        "growpart": {"mode": "auto", "devices": ["/"]}, "resize_rootfs": True,
        # Arch waits for the time from the network before it starts SSH. The clock is
        # right already, and there may be no network.
        "bootcmd": [["systemctl", "mask", "--now", "systemd-time-wait-sync.service"]],
        "package_update": False, "package_upgrade": False,
    }
    network = {"version": 2, "ethernets": {"net0": {"match": {"macaddress": mac}, "dhcp4": True, "dhcp6": True}}}
    return {
        "user-data": "#cloud-config\n" + json.dumps(user_data, indent=1) + "\n",
        "meta-data": json.dumps({"instance-id": f"artemis-{name}", "local-hostname": name}) + "\n",
        "network-config": json.dumps(network, indent=1) + "\n",
    }


def write(machine):
    """Put the drive's files into the machine's "seed" directory."""
    keys(machine.dir)
    directory = machine.dir / "seed"
    directory.mkdir(mode=0o700, exist_ok=True)
    read = lambda name: (machine.dir / name).read_text()        # noqa: E731
    for name, text in documents(machine.name, machine.config["uid"], read("id.pub"), read("host"), read("host.pub"),
                                machine.config["mac"]).items():
        (directory / name).write_text(text)
