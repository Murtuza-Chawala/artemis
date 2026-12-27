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
| `lib/artemis/` | core | `cli.py`, `config.py`, `create.py`, `doctor.py`, `images.py`, `seed.py`, `qemu.py`, `guest.py` |
| `lib/artemis/apps.py`, `windows.py`, `remote.py`, `export.py` | apps | Program list, windows on the host, desktop in the browser, menu entries |
| `guest/` | apps | Files and scripts installed in the guest |
| `tests/` | both | `test_core_*.py`, `test_apps_*.py`, and end-to-end scripts |

## Contract between core and apps

`guest.py` provides, and `apps` uses:

- `Machine.load(name=None, finished=False)`: a machine, or the default one. `name`,
  `dir`, `config` (dict), `save(**changes)`, `runtime` (a short private directory for
  sockets), `ready`, `running`, `start(wait=True)`, `stop(force=False)`
- `machine.run(argv, input=None, check=True, user=None, timeout=None, capture=True)`: runs
  in the guest over SSH. A list is passed word for word, a string is run by `sh`.
  `user="root"` uses sudo. Returns a `CompletedProcess` with text, or bytes if `input` is
  bytes
- `machine.ssh_argv(*extra)`: the ssh command line up to the destination, for tunnels and
  waypipe. `extra` are ssh options; append the remote command yourself
- `machine.put(local, remote, mode=0o644, user=None)`: copies a file, or bytes, in
- `machine.wait_ready(timeout=180)`: returns when provisioning is finished. Don't call it in
  `provision()`, which is part of it
- `machine.forward(guest_port, host_port=None, proto="tcp")`: adds a loopback forward, now and
  after every start, and returns the host's port. `machine.unforward(host_port, proto)`
- The guest's account is `guest.USER` (`artemis`), with sudo without a password

`config.py` provides `Problem(text)` for one-line errors that say what to do next,
`say(text)` for progress on stderr, `home()`, `read_json` and `write_json`.

`apps` provides `register(subparsers)` in each of its modules, which `cli.py`
calls, and `provision(machine)` in `apps.py`, which `create` calls once the guest
answers and its GPU drivers are installed. It must be safe to run again. A command sets
`parser.set_defaults(handler=function)`. The function gets the options and returns an exit
code or None. Words after `--` are in `options.rest`. `cli.machine_option(parser)` adds
`-m NAME`; pass `options.machine` to `Machine.load`. A machine's files are in
`~/.local/share/artemis/<name>/`, or in `$ARTEMIS_HOME/<name>/`.

Commands: `create`, `start`, `stop`, `status`, `list`, `settings`, `remove`,
`shell`, `run`, `doctor` (core), and `open`, `apps`, `desktop`, `play`, `export`,
`unexport` (apps). All accept `--json` where output is useful to scripts.

## Decisions in the core

- **GPU:** `auto` starts a new guest with Venus and DRM native context, asks its Mesa
  which one works, and keeps one. [Measurements](measurements.md) has the reasons.
- **Creating is a list of steps** (`new`, `drivers`, `ready` in `config.json`), so it can
  continue. Until `ready` the disk doesn't wait for the drive (`cache=unsafe`). If the
  computer restarted meanwhile, creating starts over.
- **Network:** passt with vhost-user, without its mapping of the gateway to the host, so
  the guest can't reach what listens only on the host. QEMU's own network can't prevent
  that, so it needs `--network user`. passt logs to a file: with the system log as its
  target it stopped passing packets while that was held up.
- **QEMU's sandbox is on**, except that it may start programs and change privileges,
  because virglrenderer's helper for Venus needs that.
- **Shared folder:** virtiofsd, as your user. It may not overlap Artemis' own files, which
  is checked again at every start. Everything the guest writes belongs to you.
- **Sound only plays.** The guest gets no microphone.
- **A machine is found by its resolved path**, and QEMU counts as running until its last
  thread has ended and its lock on the disk is gone.

## In a container

`compose.yaml` uses an image with everything that Artemis needs from the host. GitHub
builds it after each change and every week, and publishes it when a machine could be
installed with it. `container/run.sh` in it creates the machine, starts it and stops it with the container.

- **QEMU runs as an ordinary user.** Docker starts the script as root, which takes over the
  shared folder's owner, or 1000. In rootless Podman root is you, so it stays.
- **The network is QEMU's own.** passt and virtiofsd's sandbox need namespaces, which
  Docker's seccomp rules forbid. The 127.0.0.1 that the guest can reach is the container's.
- **One port carries everything.** `artemis desktop --published PORT` listens for the page
  over TCP and for the newest viewer's video over UDP, at every address of the container.
  Docker publishes it under the same number at 127.0.0.1 only. TailRemote serves one viewer
  at a time, so a second port would have no use.
- **An installation that is interrupted starts over,** because packages may be half
  installed. The downloaded image is kept.
- **The `Containerfile` in the root is a link,** because podman-compose ignores `dockerfile`
  when it builds from a Git address.
