# Windows and the desktop: how they reach you

## Programs in their own windows

`artemis open` runs [waypipe](https://gitlab.freedesktop.org/mstoeckl/waypipe) over
the machine's SSH connection. Windows, clipboard and input are handled by your own
desktop. waypipe asks your desktop to treat them as sandboxed, so they can't take
screenshots of your other windows where the desktop supports that.

- **Pictures aren't shared without copying.** The guest's GPU draws, the picture is
  read back once, compressed without loss and drawn again on the host. Sharing
  it directly would need a device that stock QEMU doesn't offer to these programs.
- **`artemis play`** sends H.264 made by the GPU instead, if the guest has the GPU's
  native driver, and runs the program full-screen in gamescope. Gamepads aren't
  passed on.
- **OpenGL uses Vulkan** (Mesa's Zink) for programs in windows. waypipe refuses the
  buffers of the usual OpenGL driver, and X11 windows stayed black.
- **X11 programs** get their windows through xwayland-satellite. Ubuntu and Debian
  don't package it. There, an X11 program runs in a window of the X server instead.
- **Sound** doesn't use this connection. The machine's sound card plays on the host.

### Measured

Radeon 8060S, Arch guest with the native driver, 1920x1080. The computer ran about
nine other virtual machines meanwhile, and the frame rates of `open` followed its load.

| | Key to picture (median of 20) | vkgears |
| --- | --- | --- |
| A program on the host itself | 16 ms | not measured |
| `artemis open` | 17 ms | 15 to 61 frames per second |
| `artemis play` | 33 ms | 52 to 62 |
| `artemis desktop`, in Chrome | 56 ms, up to the page | 46 to 61, whole desktop |

Taking one look at the screen took 16 ms itself, so shorter delays can't be told
apart. The browser's delay was measured in the page, without its last step to the
screen. `open` is quickest to react, and `play` keeps its frame rate better at large sizes.

Tested in labwc and in KWin 6.8, both running hidden, with Arch and Ubuntu 26.04 guests.
Not tested: Fedora and Debian guests, other desktops, NVIDIA and Intel GPUs, and games.

## The desktop in the browser

`artemis desktop` shows labwc with XFCE's panel through
[TailRemote](https://github.com/LewisOrton/tailremote) 2.5.0, unmodified and checked
against a fixed checksum. It runs in the guest only.

TailRemote's page is HTTP, but its video comes over UDP from an address that exists
only inside the machine. A small proxy on the host passes the page on, opens that
one UDP port on 127.0.0.1 and puts this address into TailRemote's answer.

**What listens on your computer while the desktop is in use**

| | Address | Who can use it |
| --- | --- | --- |
| The page | 127.0.0.1, one TCP port | Whoever has the access code |
| Video and input | 127.0.0.1, one UDP port for each viewer | Whoever has the session's WebRTC password |
| Only while Firefox watches | This computer's own network address, one UDP port for each viewer | The same, and only from this computer |

**Why the exception for Firefox:** it never sends media to 127.0.0.1. We tested
Firefox 162 with UDP and with TCP, and it tried neither. The port drops every packet
whose sender isn't this computer's own address, and Linux discards packets from the
network that claim to come from it. Other browsers never cause this port to open.

The browser is started with an address that works once, because other users of the
computer can read the arguments of programs. `--no-open` prints the lasting address.

**Browsers tried:** Chrome 159, Helium (Chromium 159) and Firefox 162 work. Arch's
own Chromium 159 package didn't connect on our test computer: it offers no WebRTC
address on any page there.

TailRemote asks `updates.tailremote.com` for new versions from inside the machine.
