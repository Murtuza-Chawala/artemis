<h1 align="center">Artemis</h1>

<p align="center">Your Linux GPU inside a Linux VM, without giving the GPU away.</p>

<p align="center">
  <img alt="Status: early prototype" src="https://img.shields.io/badge/status-early%20prototype-orange">
  <a href="https://github.com/alimohammed1624/artemis/actions/workflows/checks.yml"><img alt="Checks" src="https://github.com/alimohammed1624/artemis/actions/workflows/checks.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
</p>

<p align="center">
  <img src="docs/assets/windows.png" width="800" alt="A file manager, a Vulkan cube, Vulkan gears, a clock and a calculator from the VM, each in its own window">
</p>

<p align="center"><sub>Programs from one Artemis VM, each in its own window, drawn by a Radeon 8060S. The background is a test desktop.</sub></p>

Artemis makes a Linux virtual machine in QEMU with one command. Programs in it use
the same GPU as your own desktop.

- **The GPU stays shared.** No passthrough and no second graphics card.
- **Programs from the VM open in their own windows**, with sound and a shared
  clipboard, and can be added to your application menu.
- **Or use its whole desktop in a browser**, through
  [TailRemote](https://github.com/LewisOrton/tailremote).
- **Stock QEMU, no sudo.** Everything lives in one folder.

It is the Linux sibling of [Selene](https://github.com/alimohammed1624/selene), which
does this for Windows. If you don't need a separate kernel,
[cemu](https://github.com/alimohammed1624/cemu) does it with a container, which is lighter.

> [!IMPORTANT]
> Artemis is an early prototype, tested on one computer.

## Try it

You need Linux with KVM, a GPU with a working Vulkan driver, QEMU, and a recent
[passt](https://passt.top) that has the command `pesto`. Arch Linux has all of it. Stable
distributions may have an older passt: `--network user` works without it, but then the
[machine is less isolated](#is-it-safe).

```sh
curl -fsSL https://raw.githubusercontent.com/alimohammed1624/artemis/main/install.sh | sh
artemis create        # downloads Arch Linux, checks it, installs it
```

The first line puts Artemis into `~/.local`, without sudo, and names the packages that are
missing. Run it again to update, or with `| sh -s -- --uninstall` to remove it.

`artemis create --distro ubuntu` makes an Ubuntu machine, and `fedora` a Fedora one. If it is interrupted, run it
again and it continues.

## Use it

```sh
artemis apps                    # the programs in the machine
artemis open thunar             # one of them, in its own window
artemis play vkcube             # full-screen, for games
artemis export thunar           # adds it to your application menu
artemis desktop                 # the whole desktop, in your browser
artemis shell                   # a terminal in the machine
artemis run -- uname -r         # one command
artemis settings --share ~/Projects   # appears as ~/Shared in the machine
artemis stop
```

`open` and `play` need [waypipe](https://gitlab.freedesktop.org/mstoeckl/waypipe) and a
Wayland desktop. `artemis --help` lists the rest.

## Or with a compose file

[compose.yaml](compose.yaml) is all you need, without the `artemis` command. It takes Docker 28
or newer, or rootless Podman with `podman-compose`, and KVM. Change it as you like:

```sh
curl -fsSLO https://raw.githubusercontent.com/alimohammed1624/artemis/main/compose.yaml
docker compose up -d
docker compose logs -f     # shows how far it is, then the address to open
```

The first start downloads the container and installs the machine, which takes a few minutes. You
get the whole desktop in a browser this way, not programs in their own windows. Firefox works
with Docker, but not with Podman.

<p align="center">
  <img src="docs/assets/desktop.png" width="800" alt="The VM's desktop in a browser, with a terminal that names the Radeon 8060S">
</p>

## How it works

```text
Linux VM       program  →  Mesa's own GPU driver, or Venus (Vulkan)
                                        │
                                virtio-gpu device
                                        │
Linux host     GPU  ←  GPU driver  ←  QEMU + virglrenderer
```

QEMU offers two ways to share a GPU, and `--gpu auto` picks one:

- **Native context:** the VM runs the real driver of your GPU, and only its commands
  cross over to the host. Artemis uses it when the drivers on both sides support it.
- **Venus:** the VM's Vulkan calls are repeated on the host. It works with more
  drivers.

| Share of the host's speed | Native context | Venus |
| --- | --- | --- |
| Vulkan, when the GPU is the limit | 94% | 77% |
| Vulkan, thousands of tiny frames | 28 to 74% | 11 to 40% |
| OpenGL | 52 to 81% | 47 to 59% |

These are medians from benchmarks on a busy computer, so take them as a rough guide.
[docs/measurements.md](docs/measurements.md) has the numbers and the method. Of the
distributions offered, only Arch Linux's Mesa has the native driver today. The others
use Venus.

**Unused memory goes back to your computer.** A machine with a limit of 8 GB took about
0.6 GB when idle, 5.7 GB while a program used 5 GB, and 0.6 GB again half a minute after
that program ended.

[docs/desktop.md](docs/desktop.md) explains how windows and the desktop reach you, with
delays and frame rates.

## Status

| Piece | State |
| --- | --- |
| Arch Linux and Ubuntu 26.04 machines | Tested |
| Fedora 45 machines | Creating one and its GPU are tested, the rest isn't |
| Your computer | Only tested on CachyOS, which is based on Arch Linux |
| AMD Radeon 8060S | Tested |
| Intel and NVIDIA | Untested |
| Programs in windows, clipboard, sound, menu entries | Tested in KWin 6.8 and labwc |
| The desktop in a browser | Tested in Chrome, Helium and Firefox. Arch's Chromium package didn't connect |
| Games | Untested |
| Gamepads | Not passed on yet |
| A window for managing machines, as in Selene | Not made yet |

## Is it safe?

The machine has its own kernel, so it separates programs better than a container
does. Sharing the GPU weakens that: programs in the machine can send commands to
graphics code on your host. Don't run software in it that you believe is hostile.

The machine can't reach programs that listen only on your computer (127.0.0.1), unless you
choose `--network user`. Nothing listens for other computers.

## Develop

In a clone, `./install.sh` links that clone instead of downloading a copy.

| Path | What it is |
| --- | --- |
| `artemis`, `lib/artemis` | The command, in Python without dependencies |
| `guest` | What is installed in the machine |
| `tests` | `python3 -m unittest discover -s tests` |
| `tests/e2e-core.sh`, `tests/e2e-apps.sh` | Check a real machine. They need KVM and a GPU |
| `tests/container.sh` | Installs a machine with `compose.yaml`. Needs KVM, but no GPU |
| [docs/design.md](docs/design.md) | Decisions and layout |

Artemis is written from scratch and contains no code from other VM managers. Please
keep it so.

## License

[MIT](LICENSE). Artemis downloads TailRemote (AGPL-3.0) into the machine, unmodified, and
runs it there as a separate program. It isn't affiliated with TailRemote. The container for
`compose.yaml` holds unmodified packages of Arch Linux, with their licences in
`/usr/share/licenses`.
