"""Making a machine, step by step. Each step is recorded, so that "artemis create"
can continue one that was interrupted."""

import json
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path

from . import config as cfg
from . import doctor, images, qemu, seed
from .cli import app_module
from .config import GIB, Problem, say
from .guest import USER, Machine

SHARE = f"/home/{USER}/Shared"

PACKAGES = {
    "arch": "mesa vulkan-virtio vulkan-radeon vulkan-icd-loader vulkan-tools mesa-utils qemu-guest-agent chrony",
    "ubuntu": "mesa-vulkan-drivers libgl1-mesa-dri libegl-mesa0 libglx-mesa0 vulkan-tools mesa-utils qemu-guest-agent chrony",
    "fedora": "mesa-vulkan-drivers mesa-dri-drivers mesa-libEGL mesa-libGL vulkan-tools egl-utils glx-utils qemu-guest-agent chrony",
}
PACKAGES["debian"] = PACKAGES["ubuntu"]

# Arch supports only complete upgrades. Debian's own Mesa is from early 2025, so take
# it from backports, where the image's kernel comes from too.
INSTALL = {
    "arch": """
systemctl is-enabled -q pacman-init.service && systemctl start pacman-init.service
pgrep -x pacman >/dev/null || rm -f /var/lib/pacman/db.lck
pacman -Syu --noconfirm --needed --disable-download-timeout {packages}
pacman -Scc --noconfirm >/dev/null""",
    "ubuntu": """
export DEBIAN_FRONTEND=noninteractive
dpkg --configure -a
apt-get -q -o DPkg::Lock::Timeout=600 update
apt-get -q -y -o DPkg::Lock::Timeout=600 install {packages}
apt-get clean""",
    "debian": """
export DEBIAN_FRONTEND=noninteractive
dpkg --configure -a
apt-get -q -o DPkg::Lock::Timeout=600 update
apt-get -q -y -o DPkg::Lock::Timeout=600 -t trixie-backports install {packages}
apt-get clean""",
    "fedora": """
dnf -y install {packages}
dnf clean all""",
}

SETUP = f"""
# Programs started over SSH have no seat, so the GPU needs group rights.
for group in render video audio input; do getent group $group >/dev/null && usermod -aG $group {USER}; done

# The host's clock is the guest's clock, also right after the host slept.
printf 'ptp_kvm\\nvirtiofs\\n' > /etc/modules-load.d/artemis.conf
modprobe -a ptp_kvm virtiofs 2>/dev/null || true
if [ -d /etc/chrony/conf.d ]; then conf=/etc/chrony/conf.d/artemis.conf; touch $conf; else conf=/etc/chrony.conf; fi
grep -q ptp_kvm $conf || printf '\\n# Artemis: follow the host\\nrefclock PHC /dev/ptp_kvm poll 2 prefer trust\\nmakestep 1 -1\\n' >> $conf
systemctl enable chrony.service 2>/dev/null || systemctl enable chronyd.service     # Debian and Ubuntu use the short name
systemctl enable qemu-guest-agent.service 2>/dev/null || true       # some start it by themselves

# The shared folder, if this start has one.
cat > "/etc/systemd/system/$(systemd-escape -p --suffix=mount {SHARE})" <<'UNIT'
[Unit]
Description=Folder shared with the host
After=systemd-modules-load.service
ConditionPathExistsGlob=/sys/fs/virtiofs/*/tag

[Mount]
What=share
Where={SHARE}
Type=virtiofs
Options=noatime,nosuid,nodev

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable "$(systemd-escape -p --suffix=mount {SHARE})"
sync
"""

PROBE = "vulkaninfo --summary 2>/dev/null | sed -n 's/^\\s*deviceName\\s*= //p'"


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def default_memory():
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // GIB
    return max(2, min(16, total // 2))


def default_cpus():
    return max(1, min(8, len(os.sched_getaffinity(0)) // 2))


def pick_render_node(wanted):
    nodes = [gpu["node"] for gpu in qemu.render_nodes()]
    if wanted:
        if not wanted.startswith("/dev/dri/") or not os.access(wanted, os.R_OK | os.W_OK):
            raise Problem(f"Can't use {wanted}. This computer has: {', '.join(nodes) or 'no GPU for this'}")
        return wanted
    if not nodes:
        raise Problem("This computer has no GPU that programs can share (/dev/dri/renderD*). --gpu off makes a machine without one.")
    return nodes[0]


def share_directory(text):
    path = Path(text).expanduser().resolve()
    if not path.is_dir():
        raise Problem(f"The folder {path} doesn't exist.")
    if path in (Path("/"), Path.home()) or cfg.home().resolve().is_relative_to(path):
        raise Problem(f"Sharing {path} would give the guest your keys, passwords or its own files. Choose a folder in it.")
    return str(path)


def mode_for(wanted, node, native_works=None):
    """The kind of GPU sharing to start with. native_works is None before the
    guest could be asked; "both" then lets it try."""
    if wanted == "off":
        return "off"
    if wanted == "venus" or native_works is False or not qemu.supports_native(node):
        return "venus"
    return "native" if native_works else "both"


def new_config(name, options):
    distro = options.distro or (name if name in images.DISTROS else "arch")
    node = None if options.gpu == "off" else pick_render_node(options.render_node)
    if options.gpu == "native" and not qemu.supports_native(node):
        raise Problem("Native GPU contexts need QEMU 11 and an AMD GPU on this computer. Use --gpu auto.")
    return {
        "name": name, "distro": distro, "stage": "new",
        "uid": os.getuid() if 1000 <= os.getuid() < 60000 else 1000,
        "memory": options.memory or default_memory(), "cpus": options.cpus or default_cpus(), "disk": options.disk or 100,
        "share": share_directory(options.share) if options.share else None, "sound": True,
        "gpu": options.gpu or "auto", "gpu_mode": mode_for(options.gpu, node), "render_node": node,
        "resolution": options.resolution or [1920, 1080],
        "mac": "52:54:00:" + ":".join(f"{byte:02x}" for byte in secrets.token_bytes(3)),
    }


def create(options):
    unfinished = [name for name in cfg.names() if not Machine(name).ready]
    name = options.name or options.distro or (unfinished[0] if len(unfinished) == 1 else "arch")
    machine = Machine(name)
    if machine.ready:
        raise Problem(f"\"{name}\" already exists. Start it with \"artemis start {name}\", or create another: artemis create NAME")
    doctor.require(gpu=options.gpu != "off", share=bool(options.share))
    begun = bool(machine.config)
    if not begun:
        cfg.home().mkdir(parents=True, exist_ok=True)
        config = new_config(name, options)
        machine.dir.mkdir(mode=0o700, exist_ok=True)
        machine.save(**config)
        say(f"Creating \"{name}\": {images.DISTROS[config['distro']].title}, up to {config['memory']} GB of memory, {config['cpus']} CPUs. "
            "This takes a few minutes.")
    elif options.distro and options.distro != machine.config["distro"]:
        raise Problem(f"\"{name}\" was begun with {machine.config['distro']}. Continue without --distro, or start over after: artemis remove {name}")
    with cfg.lock(machine.dir / "create.lock"):
        if begun:
            say(f"Continuing with \"{name}\" and the settings it was begun with.")
        machine.config = cfg.read_json(machine.dir / "config.json")
        steps(machine, options.skip_signature)
    say(f"\"{name}\" is ready. Try: artemis shell{'' if len(cfg.names()) == 1 else ' ' + name}")


def steps(machine, skip_signature):
    config = machine.config
    # Until it is finished, a machine's disk doesn't wait for the drive. If the computer
    # restarted meanwhile, the disk may be damaged.
    if config["stage"] != "new" and config.get("host_boot") != boot_id():
        say("This computer restarted since then, so the installation starts over.")
        machine.save(stage="new")
    if machine.config["stage"] == "new" and config.get("host_boot") != boot_id():
        image = images.get(config["distro"], skip_signature)
        with machine.lock(wait=10):
            qemu.create_disk(image, machine.dir / "disk.qcow2", machine.runtime, config["disk"])
            seed.write(machine)
        machine.save(image=image.name, host_boot=boot_id())
    if machine.config["stage"] == "new":
        say("Starting it for the first time")
        machine.start()
        machine.run("command -v cloud-init >/dev/null && cloud-init status --wait >/dev/null; true", user="root", timeout=600)
        say("Installing the GPU drivers")
        script = INSTALL[machine.config["distro"]].format(packages=PACKAGES[machine.config["distro"]])
        # flock: a command that was interrupted may still be installing
        logged(machine, "exec 9>/run/artemis-create.lock; flock 9; set -e\n" + script + "\n" + SETUP)
        machine.stop()
        machine.save(stage="drivers")
    if machine.config["stage"] == "drivers":
        machine.start()
        choose_gpu(machine)
        if apps := app_module("apps"):
            apps.provision(machine)
        machine.run("touch /etc/cloud/cloud-init.disabled; sync", user="root")
        machine.stop()
        machine.save(stage="ready")
        shutil.rmtree(machine.dir / "seed", ignore_errors=True)     # holds the guest's private key
        (machine.dir / "host").unlink(missing_ok=True)
    machine.start()
    check_gpu(machine)


def logged(machine, script):
    """Run a long script as root, with its output in create.log."""
    done = machine.run(script, user="root", check=False)
    with open(machine.dir / "create.log", "a") as log:
        log.write(done.stdout + done.stderr)
    if done.returncode:
        lines = [line for line in (done.stdout + "\n" + done.stderr).splitlines() if line.strip()]
        why = next((line for line in lines if re.match(r"(E:|error:|Error:)", line)), lines[-1] if lines else "no reason given")
        raise Problem(f"Installing in {machine.name} failed: {why}\nThe details are in {machine.dir / 'create.log'}. "
                      f"To try again, run: artemis create {machine.name}")


def devices(machine):
    return machine.run(PROBE, check=False, timeout=60).stdout.split("\n")


def is_native(names):
    """Whether the guest's own driver runs the GPU: neither Venus nor the CPU."""
    return any(name and "Venus" not in name and "llvmpipe" not in name for name in names)


def choose_gpu(machine):
    """Ask the guest whether its Mesa has the native driver, and settle on one way."""
    config = machine.config
    if config["gpu_mode"] != "both":
        return
    works = is_native(devices(machine))
    mode = mode_for(config["gpu"], config["render_node"], works)
    if config["gpu"] == "native" and not works:
        say(f"{images.DISTROS[config['distro']].title}'s Mesa has no native driver for a shared GPU, so this machine uses Venus.")
    machine.save(gpu_mode=mode, native_works=works)


def gpu_info(machine):
    """What programs in the guest get: names of the Vulkan device and OpenGL renderer."""
    names = [name for name in devices(machine) if name]
    vulkan = next((name for name in names if "llvmpipe" not in name), None)
    found = machine.run("eglinfo -B -p surfaceless 2>/dev/null | sed -n 's/^OpenGL core profile renderer: //p'", check=False, timeout=60).stdout.strip()
    return {"vulkan": vulkan, "opengl": found if found and "llvmpipe" not in found else None}


def check_gpu(machine):
    if machine.config["gpu_mode"] == "off":
        return
    info = gpu_info(machine)
    missing = [name for name, key in (("Vulkan", "vulkan"), ("OpenGL", "opengl")) if not info[key]]
    machine.save(gpu_info=info)
    if missing:
        raise Problem(f"{' and '.join(missing)} in {machine.name} doesn't use the GPU. See {machine.dir / 'qemu.log'}, or try: "
                      f"artemis settings {machine.name} --gpu venus")
    say(f"Vulkan: {info['vulkan']}\nOpenGL: {info['opengl']}")
