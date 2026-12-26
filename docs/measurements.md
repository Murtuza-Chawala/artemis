# Measurements

Measured on 2026-12-26 on one computer: Radeon 8060S, Mesa 26.3.3, virglrenderer
1.3.0, QEMU 11.2.0, Linux 7.4. The guest was Arch Linux with the same Mesa, 6 to 8
virtual CPUs and 5 to 8 GB of memory.

> The computer was busy. Other VMs were using the CPU and this GPU during every run,
> and at times the host itself fell to a fifth of its speed. Use the numbers to compare
> the columns, not as exact speeds.

## Ways to share the GPU

Frames per second, median (lowest to highest), higher is better.

| Test | Host | Native context | Venus |
| --- | --- | --- | --- |
| Vulkan, heavy, 3840x2160 | 2691 (2433-3097) | 2527 (2029-2882) | 2070 (1717-2160) |
| Vulkan, vertex | 32435 (12466-44385) | 9159 (5757-14281) | 3695 (2185-4940) |
| Vulkan, shading | 23622 (13308-34113) | 10782 (6554-14124) | 4266 (2440-4658) |
| Vulkan, desktop | 18444 (15405-21172) | 9603 (5944-12868) | 4528 (2406-4721) |
| Vulkan, effect2d | 9873 (8479-11087) | 7267 (5379-8705) | 3921 (2084-4192) |
| OpenGL, terrain | 892 (526-1010) | 620 (598-993) | 454 (385-622) |
| OpenGL, buffer | 2424 (1434-2751) | 1967 (1681-1971) | 1441 (1084-1717) |
| OpenGL, build | 7226 (4677-7646) | 3739 (345-3866) | 3364 (2912-4098) |
| OpenGL, shading | 6321 (4139-8408) | 3455 (9-3784) | 3409 (2292-3854) |

Four runs on the host, five of Vulkan and three of OpenGL with native context, three
with Venus. OpenGL with Venus goes through VirGL. Zink on Venus was slower in two of
these OpenGL tests and about equal in the other two, so Artemis leaves Mesa's default.

- **When the GPU is the limit**, in the heavy test, native context reached 94% of the
  host and Venus 77%.
- **The light tests** draw thousands of small frames, so they mostly measure the way to
  the host and back. No game draws like that.
- **In shorter OpenGL runs**, 15 in each mode, the two were about equal: terrain 504 and
  440, buffer 1741 and 1522, build 3264 and 3615, shading 3006 and 3313 (native, Venus).
- **Native context had outliers.** One OpenGL run fell to 9 frames a second in one test,
  and one gave no result. 30 more short runs had none. The cause wasn't found. A busy
  GPU is likely, because the host slowed down in the same way, but it isn't proven.

**So `--gpu auto` uses native context where the guest has the driver, and Venus
otherwise.** Native context was faster in Vulkan and not slower overall in OpenGL, and
programs get AMD's own drivers, RADV and radeonsi.

| Guest | Mesa | Native context | Venus |
| --- | --- | --- | --- |
| Arch Linux, kernel 7.3.11 | 26.3.3 | works | works |
| Ubuntu 26.04.1, kernel 7.0.0 | 26.2.4 | Mesa has no driver for it | works |
| Fedora 45, kernel 7.2.11 | 26.3.2 | Mesa has no driver for it | works |
| Debian 13 with backports, kernel 7.3.4 | 26.1.6 | Mesa has no driver for it | works |

### Method

`vkmark --winsys headless` 2025.01 and `glmark2-wayland --off-screen` 2023.01 in a
headless Weston, at 1920x1080, 3 seconds a test. The heavy test is vkmark's `effect2d`
with a 9x9 kernel, for 4 seconds. The host ran the same program files as the guest, from
Arch's packages. Host, Venus and native context took turns.

`tests/e2e-core.sh` checks that results are correct: a Vulkan compute shader fills a
million numbers per run, the program checks each one, and the kernel's counters for
QEMU's own processes show that the host's GPU did the work.

Debian isn't offered by `artemis create`: its GPU worked, but installing the desktop
beside the newer Mesa from backports failed.

## Memory

A machine with a limit of 8 GB. The figures are what its memory takes from the host.

| When | Taken from the host |
| --- | --- |
| 13 s after its start | 614 MB |
| After 20 s without work | 594 MB |
| While a program used 5 GB | 5734 MB |
| 5 s after that program ended | 4734 MB |
| 15 s after | 2174 MB |
| 30 s after | 612 MB |

The guest reports free memory through virtio-balloon (`free-page-reporting`), and QEMU
gives it back. Nothing has to be installed or set. Files that the guest keeps cached
aren't free memory, so they stay until the guest needs the space. How much that is
wasn't measured. QEMU's own memory, about 0.1 GB, isn't included.
