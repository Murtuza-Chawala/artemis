"""What this computer lacks, and which package has it."""

import os
import re
import shutil
from pathlib import Path

from . import qemu
from .config import Problem

# Package names for Arch, Debian and Ubuntu, and Fedora. Only Arch's were tried.
INSTALLERS = {"arch": "sudo pacman -S --needed", "debian": "sudo apt install", "fedora": "sudo dnf install"}
NEEDS = {
    "qemu": ("qemu-base", "qemu-system-x86", "qemu-system-x86-core"),
    "qemu-img": ("qemu-img", "qemu-utils", "qemu-img"),
    "qemu-gpu": ("qemu-hw-display-virtio-gpu-pci-gl qemu-hw-display-virtio-gpu-gl qemu-ui-egl-headless", "qemu-system-modules-opengl",
                 "qemu-device-display-virtio-gpu-pci-gl qemu-ui-egl-headless"),
    "virgl": ("virglrenderer", "virgl-server", "virglrenderer"),
    "ssh": ("openssh", "openssh-client", "openssh-clients"),
    "passt": ("passt", "passt", "passt"),
    "virtiofsd": ("virtiofsd", "virtiofsd", "virtiofsd"),
    "gpgv": ("gnupg", "gpgv", "gnupg2"),
}


def family(text=None):
    """arch, debian, fedora or None, from os-release."""
    if text is None:
        try:
            text = Path("/etc/os-release").read_text()
        except OSError:
            return None
    ids = " ".join(re.findall(r"^ID(?:_LIKE)?=\"?([^\"\n]*)", text, re.M)).split()
    return next((name for name in ids if name in INSTALLERS), "debian" if "ubuntu" in ids else None)


def package(need, host=None):
    host = host or family()
    return NEEDS[need][list(INSTALLERS).index(host)] if host else NEEDS[need][0]


def render_server():
    return qemu.find_program("virgl_render_server", "/usr/lib", "/usr/libexec", "/usr/lib/virglrenderer",
                             "/usr/lib/x86_64-linux-gnu", "/usr/lib64")


def checks():
    """(name, ok, is it required, what to do, package it is in)"""
    found = []

    def check(name, ok, required, advice, need=None):
        found.append({"name": name, "ok": bool(ok), "required": required, "advice": None if ok else advice, "package": None if ok or not need else package(need)})

    kvm = Path("/dev/kvm")
    check("KVM", os.access(kvm, os.R_OK | os.W_OK), True,
          "Turn on virtualization (AMD-V or VT-x) in this computer's firmware." if not kvm.exists()
          else "Your user can't use /dev/kvm. Run \"sudo usermod -aG kvm $USER\" and log in again.")
    have = bool(shutil.which(qemu.QEMU))
    check("QEMU", have, True, "Install QEMU.", "qemu")
    check("qemu-img", shutil.which("qemu-img"), True, "Install qemu-img.", "qemu-img")
    check("SSH client", shutil.which("ssh") and shutil.which("ssh-keygen"), True, "Install OpenSSH.", "ssh")
    device = qemu.output(qemu.QEMU, "-device", "virtio-gpu-gl-pci,help") if have else ""
    check("QEMU's shared GPU", "venus=" in device and "egl-headless" in qemu.output(qemu.QEMU, "-display", "help"), "gpu",
          "Install QEMU's OpenGL parts. QEMU must be 9.2 or newer.", "qemu-gpu")
    check("virglrenderer with Vulkan", render_server(), "gpu", "Install virglrenderer with its render server.", "virgl")
    nodes = qemu.render_nodes()
    check("GPU", any(os.access(gpu["node"], os.R_OK | os.W_OK) for gpu in nodes), "gpu",
          "Your user can't use the GPU. Run \"sudo usermod -aG render $USER\" and log in again." if nodes
          else "No GPU with a working driver was found (/dev/dri/renderD*).")
    check("Folder sharing", qemu.virtiofsd(), "share", "Install virtiofsd to use --share.", "virtiofsd")
    check("Network through passt", qemu.has_passt(), False,
          "Install passt from late 2026 or newer. Without it, QEMU's slower network is used, and the guest can reach "
          "programs that listen only on this computer.", "passt")
    check("Signature checks", shutil.which("gpgv"), False, "Install GnuPG to check the images' signatures.", "gpgv")
    return found


def install_command(found):
    """One command for every missing package, or None."""
    host = family()
    names = [name for item in found if item["package"] for name in item["package"].split()]
    return f"{INSTALLERS[host]} {' '.join(dict.fromkeys(names))}" if names and host else None


def require(gpu=True, share=False):
    """Stop with one message that lists everything a new machine lacks."""
    wanted = {True, *(["gpu"] if gpu else []), *(["share"] if share else [])}
    missing = [item for item in checks() if not item["ok"] and item["required"] in wanted]
    if missing:
        command = install_command(missing)
        raise Problem("\n  ".join(["This computer isn't ready:", *(f"{item['name']}: {item['advice']}" for item in missing)]) +
                      (f"\nInstall what is missing with: {command}" if command else ""))
