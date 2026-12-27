"""Starting, asking and stopping QEMU, and the two helpers beside it: passt for
the network and virtiofsd for the shared folder."""

import contextlib
import functools
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

import fcntl

from . import config as cfg
from .config import GIB, Problem, say

QEMU = "qemu-system-x86_64"
DNS = "169.254.1.1"                     # where the guest sends DNS queries; passt passes them on
MEMORY = "artemis-memory"
NO_PASST = ("Install the package passt, in a version with the command pesto. Without it, --network user uses QEMU's own network, "
            "in which the guest can reach programs that listen only on this computer.")
HOSTMEM = 16 * GIB                      # address space, not memory, for GPU buffers that programs map


# What this computer has

@functools.cache
def output(*command):
    try:
        done = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=20)
        return done.stdout + done.stderr
    except (OSError, subprocess.SubprocessError):
        return ""


def find_program(name, *directories):
    for directory in directories:       # virtiofsd is often outside PATH
        if os.access(f"{directory}/{name}", os.X_OK):
            return f"{directory}/{name}"
    return shutil.which(name)


def virtiofsd():
    return find_program("virtiofsd", "/usr/lib", "/usr/libexec", "/usr/lib/qemu")


def has_passt():
    """passt, new enough to change its ports while it runs."""
    return bool(shutil.which("passt") and shutil.which("pesto")) and "--conf-path" in output("passt", "--help")


def render_nodes():
    """The host's GPUs: node, kernel driver, and whether it drives the screen."""
    found = []
    for path in sorted(Path("/sys/class/drm").glob("renderD*")):
        if not Path("/dev/dri", path.name).exists():        # a container is given only some of them
            continue
        device = path / "device"
        driver = (device / "driver").resolve().name
        try:
            boot = (device / "boot_vga").read_text().strip() == "1"
        except OSError:
            boot = False
        found.append({"node": f"/dev/dri/{path.name}", "driver": driver, "boot": boot})
    return sorted(found, key=lambda gpu: not gpu["boot"])


def supports_native(node):
    """Whether QEMU and the host's GPU offer DRM native contexts. The guest is
    checked after it has started."""
    driver = next((gpu["driver"] for gpu in render_nodes() if gpu["node"] == node), "")
    return driver == "amdgpu" and "drm_native_context" in output(QEMU, "-device", "virtio-gpu-gl-pci,help")


def sound_system():
    """How QEMU can play sound on this computer, or None."""
    known = output(QEMU, "-audiodev", "help").split()
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", "/nonexistent"))
    for name, connection in (("pipewire", "pipewire-0"), ("pa", "pulse/native")):
        if name in known and (runtime / connection).exists():
            return name
    return None


# The command line

def escape(path):
    """QEMU separates options with commas; a doubled comma is a plain one."""
    return str(path).replace(",", ",,")


def gpu_options(mode, node, resolution):
    """mode is venus, native, both or off."""
    width, height = resolution
    size = f"xres={width},yres={height}"
    if mode == "off":
        return ["-device", f"virtio-gpu-pci,{size}", "-display", "none"]
    kinds = {"venus": "venus=on", "native": "drm_native_context=on", "both": "venus=on,drm_native_context=on"}[mode]
    return ["-device", f"virtio-gpu-gl-pci,blob=on,{kinds},hostmem={HOSTMEM},{size}",
            "-display", f"egl-headless,rendernode={escape(node)}"]


def network_options(config, passt, runtime):
    if passt:
        # Packets go between the guest and passt directly, not through QEMU.
        return ["-chardev", f"socket,id=passt,path={escape(runtime / 'net.sock')}", "-netdev", "vhost-user,id=net,chardev=passt",
                "-device", f"virtio-net-pci,netdev=net,mac={config['mac']},romfile="]
    rules = [f"hostfwd=tcp:127.0.0.1:{config['ssh_port']}-:22"]
    rules += [f"hostfwd={entry['proto']}:127.0.0.1:{entry['host']}-:{entry['guest']}" for entry in config.get("forwards", [])]
    return ["-netdev", ",".join(["user,id=net", *rules]), "-device", f"virtio-net-pci,netdev=net,mac={config['mac']},romfile="]


def command(config, directory, runtime, memory, *, seed=False, passt=True, share=False, sound=None):
    """QEMU's arguments. memory is what holds the guest's memory, a path."""
    size = config["memory"] * GIB
    drive = "discard=unmap,detect-zeroes=unmap"
    if config["stage"] != "ready":      # quicker, and "create" starts over if the computer goes down meanwhile
        drive += ",cache=unsafe"
    return [
        QEMU, "-name", f"artemis-{config['name']},process=artemis-vm", "-nodefaults", "-no-user-config",
        "-machine", "q35,accel=kvm,smm=off,vmport=off,memory-backend=mem", "-cpu", "host",
        "-smp", f"{config['cpus']},sockets=1,cores={config['cpus']},threads=1",
        "-m", f"{size >> 20}M",
        "-object", f"memory-backend-file,id=mem,size={size},share=on,align=2M,mem-path={memory}",
        # virglrenderer starts a helper for Vulkan, and Venus fails with elevateprivileges=deny.
        "-sandbox", "on,obsolete=deny,spawn=allow,resourcecontrol=allow",
        "-vga", "none", *gpu_options(config["gpu_mode"], config["render_node"], config["resolution"]),
        "-drive", f"if=none,id=disk,format=qcow2,{drive},file={escape(directory / 'disk.qcow2')}",
        "-object", "iothread,id=io", "-device", "virtio-blk-pci,drive=disk,iothread=io,serial=artemis,bootindex=0",
        *(["-drive", f"if=none,id=seed,format=raw,readonly=on,file.driver=vvfat,file.label=cidata,file.dir={escape(directory / 'seed')}",
           "-device", "virtio-blk-pci,drive=seed,serial=seed"] if seed else []),
        *network_options(config, passt, runtime),
        *(["-chardev", f"socket,id=share,path={escape(runtime / 'share.sock')}",
           "-device", "vhost-user-fs-pci,chardev=share,tag=share"] if share else []),
        # One stream only plays. A second one would let the guest hear the microphone.
        *(["-audiodev", f"{sound},id=sound", "-device", "virtio-sound-pci,audiodev=sound,streams=1"] if sound else []),
        "-device", "virtio-balloon-pci,free-page-reporting=on,deflate-on-oom=on",
        "-device", "virtio-rng-pci",
        "-device", "qemu-xhci", "-device", "usb-tablet", "-device", "usb-kbd",
        "-device", "virtio-serial-pci",
        "-chardev", f"socket,id=agent,path={escape(runtime / 'agent.sock')},server=on,wait=off",
        "-device", "virtserialport,chardev=agent,name=org.qemu.guest_agent.0",
        "-chardev", f"file,id=console,path={escape(directory / 'console.log')}", "-serial", "chardev:console",
        "-qmp", f"unix:{escape(runtime / 'qmp.sock')},server=on,wait=off",
    ]


def environment():
    """What QEMU needs of this shell's variables. The rest, which may hold
    secrets, stays out of a program that runs untrusted code beside it."""
    keep = r"PATH|HOME|USER|LANG|LC_\w+|XDG_\w+|DBUS_SESSION_BUS_ADDRESS|(MESA|VK|RADV|AMD|LIBGL|EGL|GBM|VREND|VIRGL|VKR|PIPEWIRE|PULSE)_?\w*"
    return {name: value for name, value in os.environ.items() if re.fullmatch(keep, name)}


# Starting

def create_disk(image, path, scratch, gigabytes):
    """An empty disk on top of a distribution's image. It is made in memory and
    copied, because qemu-img waits for the drive, which takes long when it is busy."""
    new = scratch / "disk.new"
    new.unlink(missing_ok=True)
    done = subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(image), str(new), f"{gigabytes}G"],
                          capture_output=True, text=True)
    if done.returncode:
        raise Problem(f"Can't create the disk: {done.stderr.strip()}")
    shutil.copyfile(new, path)
    new.unlink()


def detached(argv, **options):
    """Start a program that outlives this command and the terminal's window."""
    if shutil.which("systemd-run") and Path(os.environ.get("XDG_RUNTIME_DIR", "/nonexistent"), "systemd/private").exists():
        argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", *argv]
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True, env=environment(), **options)


def create_memory(size):
    """A file in memory for the guest. QEMU can make one itself, but maps it
    where Linux can't use huge pages, which makes new memory much slower."""
    memory = os.memfd_create(MEMORY, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    os.ftruncate(memory, size)
    fcntl.fcntl(memory, fcntl.F_ADD_SEALS, fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK)
    return memory


def port_free(port, proto="tcp"):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM) as sock:
        with contextlib.suppress(OSError, OverflowError):
            sock.bind(("127.0.0.1", port))
            return True
    return False


def free_port(proto="tcp"):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def nameserver(text):
    """The first IPv4 server in resolv.conf. passt leaves out those that listen
    only on this computer, like systemd-resolved's, unless they are named."""
    match = re.search(r"^\s*nameserver\s+(\d+\.\d+\.\d+\.\d+)\s*$", text, re.M)
    return match[1] if match else None


def dns_options():
    try:
        server = nameserver(Path("/etc/resolv.conf").read_text())
    except OSError:
        server = None
    return ["--dns", DNS, "--dns-forward", DNS, "--dns-host", server] if server else []


def start_passt(config, runtime, log):
    """passt connects the guest without privileges. The guest can't reach what
    listens only on this computer, and nothing listens beyond 127.0.0.1."""
    command = ["passt", "--quiet", "--one-off", "--vhost-user", "--socket", str(runtime / "net.sock"), "--conf-path", str(runtime / "ports.sock"),
               "--pid", str(runtime / "passt.pid"),
               # Its default is the system log, and it stops working whenever that is held up.
               "--log-file", str(runtime / "passt.log"),
               "--address", "10.0.2.15", "--netmask", "24", "--gateway", "10.0.2.2", "--no-map-gw",
               *dns_options(), "--no-dhcp-search",
               "--tcp-ports", f"127.0.0.1/{config['ssh_port']}:22"]
    for entry in config.get("forwards", []):
        command += [f"--{entry['proto']}-ports", f"127.0.0.1/{entry['host']}:{entry['guest']}"]
    process = detached(command, stdout=log, stderr=log)     # returns when it is listening
    try:
        failed = process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()
        raise Problem("The network helper passt didn't start within 20 s. Try again.") from None
    if failed:
        raise Problem(f"The network helper passt didn't start: {last_line(log.name)}")


def start_virtiofsd(config, runtime, log):
    """Serve the shared folder. Whatever user writes in the guest, the files
    belong to you, and yours belong to the guest's account."""
    try:
        path = cfg.share_directory(config["share"], config.get("share_anyway"))
        if path != config["share"]:
            raise Problem(f"The shared folder {config['share']} now leads to {path}.")
    except Problem as problem:
        raise Problem(f"{problem}\nTo share another folder or none, run: artemis settings {config['name']} --share DIR, or --no-share") from None
    program = virtiofsd()
    if not program:
        raise Problem("Sharing a folder needs virtiofsd. Install the package virtiofsd, or turn sharing off with: "
                      f"artemis settings {config['name']} --no-share")
    # A container is a sandbox already, and doesn't give root these rights.
    sandbox = ["none", "--inode-file-handles=never", "--modcaps=-dac_read_search:-fowner:-fsetid:-mknod:-setfcap"] \
        if os.environ.get("ARTEMIS_CONTAINER") else ["namespace"]
    detached([program, "--shared-dir", path, "--socket-path", str(runtime / "share.sock"), "--sandbox", *sandbox,
              *ownership(os.getuid(), os.getgid(), config["uid"]), "--log-level", "warn"], stdout=log, stderr=log)
    for _ in range(100):
        if (runtime / "share.sock").exists():
            return
        time.sleep(0.05)
    raise Problem(f"The folder helper virtiofsd didn't start: {last_line(log.name)}")


def ownership(uid, gid, guest):
    rules = []
    for kind, own in (("uid", uid), ("gid", gid)):
        rules += [f"--translate-{kind}", f"squash-guest:0:{own}:4294967295", f"--translate-{kind}", f"host:{own}:{guest}:1"]
    return rules


def last_line(path):
    lines = [line for line in Path(path).read_text(errors="replace").splitlines() if line.strip()]
    return lines[-1] if lines else "it gave no reason"


def disk_in_use(path):
    """Whether some QEMU holds the disk, by QEMU's own lock on the file."""
    done = subprocess.run(["qemu-img", "info", str(path)], capture_output=True, text=True)
    return bool(done.returncode and "lock" in done.stderr)


def wait_disk(path, timeout=60):
    """Wait until no QEMU holds the disk. The kernel can let go of it seconds after
    the process has ended, when the drive is busy."""
    end = time.monotonic() + timeout
    while True:
        if not disk_in_use(path):
            return
        if time.monotonic() > end:
            raise Problem(f"Another program is using {path}. Close it and try again.")
        time.sleep(0.5)


def start(machine):
    """Start QEMU and return when it answers. The caller holds the lock."""
    runtime, config = machine.runtime, machine.config
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise Problem("This user can't use /dev/kvm. Run: artemis doctor")
    clean(machine)
    wait_disk(machine.dir / "disk.qcow2")
    changes = {}
    if not port_free(config.get("ssh_port", 0)) or not config.get("ssh_port"):
        changes["ssh_port"] = free_port()
    forwards = []
    for entry in config.get("forwards", []):
        if not port_free(entry["host"], entry["proto"]):
            entry = {**entry, "host": free_port(entry["proto"])}
            say(f"Port {entry['host']} is used instead of a taken one for the guest's {entry['proto']} port {entry['guest']}.")
        forwards.append(entry)
    if forwards != config.get("forwards", []):
        changes["forwards"] = forwards
    if changes:
        machine.save(**changes)
        config = machine.config
    passt = config.get("network", "passt") == "passt"
    if passt and not has_passt():
        raise Problem(f"This machine needs passt for its network. {NO_PASST}\nTo accept that, run: artemis settings {config['name']} --network user")
    memory = create_memory(config["memory"] * GIB)
    try:
        with open(machine.dir / "qemu.log", "w") as log:
            if passt:
                start_passt(config, runtime, log)
            if config.get("share"):
                start_virtiofsd(config, runtime, log)
            argv = command(config, machine.dir, runtime, f"/proc/self/fd/{memory}", seed=config["stage"] == "new", passt=passt,
                           share=bool(config.get("share")), sound=sound_system() if config.get("sound", True) else None)
            process = detached(argv, stdout=log, stderr=log, pass_fds=[memory], cwd="/")
            (runtime / "qemu.pid").write_text(f"{process.pid} {birth(process.pid)}")      # systemd-run becomes QEMU
    finally:
        os.close(memory)
    for _ in range(300):
        if process.poll() is not None:
            clean(machine)
            raise Problem(f"QEMU didn't start: {last_line(machine.dir / 'qemu.log')}")
        with contextlib.suppress(OSError, ValueError, Problem):
            qmp(machine, "query-status")
            machine.save(running={"passt": passt, **{key: config.get(key) for key in ("gpu_mode", "memory", "cpus", "resolution", "share", "sound", "network")}})
            return
        time.sleep(0.1)
    process.kill()
    raise Problem(f"QEMU gave no answer. See {machine.dir / 'qemu.log'}")


# A running machine

def birth(number):
    """When a process started, which tells it from a later one with its number,
    or None if it has ended. It lasts until its last thread has closed its files,
    which can take seconds after the process looks dead."""
    try:
        state, *fields = Path(f"/proc/{number}/stat").read_text().rpartition(")")[2].split()
        if state in "ZX" and len(os.listdir(f"/proc/{number}/task")) < 2:
            return None
        return fields[18]
    except (OSError, ValueError, IndexError):
        return None


def pid(machine):
    """QEMU's process ID, or None. It counts as running until it has closed the disk."""
    try:
        number, born = (machine.runtime / "qemu.pid").read_text().split()
    except (OSError, ValueError):
        return None
    return int(number) if birth(number) == born else None


def helper_pid(machine):
    """passt's process ID, or None. A stale file's number may belong to another program."""
    try:
        number = int((machine.runtime / "passt.pid").read_text())
        return number if os.fsencode(machine.runtime / "net.sock") in Path(f"/proc/{number}/cmdline").read_bytes() else None
    except (OSError, ValueError):
        return None


def converse(path, *requests, greeting=False, timeout=20):
    """Send JSON requests to one of QEMU's sockets and return the last answer."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        stream = sock.makefile("rw")
        if greeting:
            stream.readline()
        for request in requests:
            stream.write(json.dumps(request) + "\n")
            stream.flush()
            while True:
                line = stream.readline()
                if not line:
                    raise Problem("QEMU closed the connection.")
                reply = json.loads(line.lstrip("\xff"))
                if "error" in reply:
                    raise Problem(f"QEMU: {reply['error']['desc']}")
                if "return" in reply:
                    break               # anything else is an event
        return reply["return"]


def qmp(machine, name, **arguments):
    return converse(machine.runtime / "qmp.sock", {"execute": "qmp_capabilities"}, {"execute": name, "arguments": arguments}, greeting=True)


def monitor(machine, line):
    if answer := qmp(machine, "human-monitor-command", **{"command-line": line}).strip():
        raise Problem(f"QEMU: {answer}")


def change_forward(machine, entry, add):
    address = entry.get("address", "127.0.0.1")
    rule = f"{address}/{entry['host']}:{entry['guest']}"
    if machine.config.get("running", {}).get("passt"):
        done = subprocess.run(["pesto", "--add" if add else "--delete", f"--{entry['proto']}-ports", rule, str(machine.runtime / "ports.sock")],
                              capture_output=True, text=True, timeout=20)
        if done.returncode:
            raise Problem(f"Can't change the port {entry['host']}: {(done.stderr or done.stdout).strip().splitlines()[-1:]}")
    elif add:
        monitor(machine, f"hostfwd_add net {entry['proto']}:{address}:{entry['host']}-:{entry['guest']}")
    else:
        qmp(machine, "human-monitor-command", **{"command-line": f"hostfwd_remove net {entry['proto']}:{address}:{entry['host']}"})


def add_forward(machine, entry):
    if not port_free(entry["host"], entry["proto"]):
        raise Problem(f"Port {entry['host']} on this computer is already in use. Choose another.")
    change_forward(machine, entry, True)


def remove_forward(machine, entry):
    change_forward(machine, entry, False)


def memory_used(machine):
    """How much of this computer's memory the guest's memory takes now."""
    number = pid(machine)
    for file in Path(f"/proc/{number}/fd").glob("*") if number else ():
        with contextlib.suppress(OSError):      # QEMU closes files at any time
            if os.readlink(file).startswith(f"/memfd:{MEMORY} "):
                return file.stat().st_blocks * 512
    return None


def state(machine):
    """off, running, or paused when the host's drive is full."""
    if not pid(machine):
        return "off"
    try:
        found = qmp(machine, "query-status")["status"]
    except (OSError, ValueError, Problem):
        return "running" if pid(machine) else "off"
    return {"io-error": "paused", "paused": "paused"}.get(found, "running")


# Stopping

def wait_off(machine, timeout):
    end = time.monotonic() + timeout
    while pid(machine):
        if time.monotonic() > end:
            return False
        time.sleep(0.1)
    return True


def stop(machine, force=False, timeout=120):
    if not pid(machine):
        clean(machine)
        return
    if force:
        with contextlib.suppress(OSError, ValueError, Problem):
            qmp(machine, "quit")
        if not wait_off(machine, 5) and (number := pid(machine)):
            os.kill(number, signal.SIGKILL)
            if not wait_off(machine, 120):
                raise Problem(f"{machine.name} is off, but this computer's drive is too busy to close its disk. Try again in a minute.")
    else:
        if state(machine) == "paused":
            raise Problem(f"{machine.name} is paused, probably because this computer's drive is full. Free some space and run "
                          f"artemis start {machine.name}, or cut its power with: artemis stop {machine.name} --force")
        # A desktop may answer the power button with a question, so ask the agent first.
        # It gets both requests in one connection: one sent right after another
        # connection was closed can be lost.
        begin = time.monotonic()
        with contextlib.suppress(OSError, ValueError, Problem):         # it gives no answer to the second
            converse(machine.runtime / "agent.sock", {"execute": "guest-ping"}, {"execute": "guest-shutdown"}, timeout=2)
        if not wait_off(machine, 15):
            with contextlib.suppress(OSError, ValueError, Problem):
                qmp(machine, "system_powerdown")
        timeout = max(1, timeout - (time.monotonic() - begin))
        if not wait_off(machine, timeout):
            raise Problem(f"{machine.name} is still shutting down. Wait, or cut its power with: "
                          f"artemis stop {machine.name} --force")
    clean(machine)


def clean(machine):
    """Remove what a stopped machine, or one that crashed, leaves behind."""
    for _ in range(20):                 # passt and virtiofsd end by themselves right after QEMU
        if not helper_pid(machine):
            break
        time.sleep(0.1)
    else:
        os.kill(helper_pid(machine), signal.SIGTERM)
    for path in machine.runtime.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
