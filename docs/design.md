# Artemis design

Artemis runs a Linux VM with QEMU that shares the host's GPU, without
passthrough. It is to Linux guests what Selene is to Windows guests, and the
QEMU variant of cemu: a real VM with its own kernel, where cemu is a container.

## Rules

- Clean room: written from scratch. No code from dockur, qemus, WinBoat, Helios,
  quickemu or TailRemote is copied or read. Public documentation is fine. Selene
  is by the same author, and its lessons may be used.
- Stock QEMU, virglrenderer and guest Mesa. No sudo and no changes to the host.
- Listens on 127.0.0.1 or vsock only, unless the user asks.
- Downloads are checked against the distribution's published checksums.

## Layout

| Path | Owner | What it is |
| --- | --- | --- |
| `artemis` | core | Executable launcher, Python 3 standard library only |
| `lib/artemis/` | core | `cli.py`, `config.py`, `images.py`, `seed.py`, `qemu.py`, `guest.py` |
| `lib/artemis/apps.py`, `windows.py`, `remote.py`, `export.py` | apps | Program list, windows on the host, desktop in the browser, menu entries |
| `guest/` | apps | Files and scripts installed in the guest |
| `tests/` | both | `test_core_*.py`, `test_apps_*.py`, and end-to-end scripts |

## Contract between core and apps

`guest.py` provides, and `apps` uses:

- `Machine.load(name)`: `name`, `dir`, `config` (dict), `running`, `start()`, `stop()`
- `machine.run(argv, input=None, check=True, user=None)`: runs in the guest over SSH
- `machine.ssh_argv(*extra)`: the full ssh command line, for tunnels and waypipe
- `machine.put(local, remote, mode)`: copies a file in
- `machine.wait_ready(timeout)`: returns when provisioning is finished
- `machine.forward(guest_port, host_port, proto)`: adds a loopback forward

`apps` provides `register(subparsers)` in each of its modules, which `cli.py`
calls, and `provision(machine)` in `apps.py`, which `create` calls once the guest
answers. A machine's files are in `~/.local/share/artemis/<name>/`.

Commands: `create`, `start`, `stop`, `status`, `list`, `settings`, `remove`,
`shell`, `run`, `doctor` (core), and `open`, `apps`, `desktop`, `play`, `export`,
`unexport` (apps). All accept `--json` where output is useful to scripts.
