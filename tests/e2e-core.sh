#!/bin/bash
# Creates a real machine and repeats the important checks on it, then deletes it.
#
#   tests/e2e-core.sh [arch|ubuntu|fedora]      about 5 to 10 minutes
#
# It works in ARTEMIS_HOME, or in ~/.cache/artemis-test/e2e, and keeps the images
# downloaded there. MEMORY=GB changes the size of the machine (default: 4), and
# KEEP=1 keeps the machine. An existing test-core-e2e in that directory is continued.
set -uo pipefail

distro=${1:-arch}
here=$(cd "$(dirname "$0")/.." && pwd)
export ARTEMIS_HOME=${ARTEMIS_HOME:-$HOME/.cache/artemis-test/e2e} PYTHONDONTWRITEBYTECODE=1
name=test-core-e2e
work=$(mktemp -d)
mkdir -p "$work/share" "$ARTEMIS_HOME"
failed=0

artemis() { "$here/artemis" "$@"; }
in_guest() { artemis run $name -- "$@"; }
ok() { echo "ok    $1"; }
bad() { echo "FAIL  $1"; failed=1; }
check() { local what=$1; shift; if "$@" >"$work/out" 2>&1; then ok "$what"; else bad "$what"; sed 's/^/      /' "$work/out" | tail -5; fi; }
field() { artemis status $name --json | python3 -c "import json, sys; print(json.load(sys.stdin)['$1'])"; }

finish() {
    [ "${KEEP:-}" ] || artemis remove $name --yes >/dev/null 2>&1
    rm -rf "$work"
}
trap finish EXIT
runtime() { PYTHONPATH=$here/lib python3 -c "import sys; from artemis import config; print(config.runtime_dir(sys.argv[1]))" "$ARTEMIS_HOME/$name"; }

# GPU time that QEMU and its helpers have used, in milliseconds, from the kernel's
# counters for each process. Other programs on the GPU don't count.
gpu_time() {
    python3 - "$(cut -d' ' -f1 "$(runtime)/qemu.pid")" <<'PY'
import pathlib, re, sys
parents = {}
for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
    try: parents[int(stat.parent.name)] = int(stat.read_text().rpartition(")")[2].split()[1])
    except OSError: pass
wanted, clients = {int(sys.argv[1])}, {}
while more := {pid for pid, parent in parents.items() if parent in wanted} - wanted: wanted |= more
for pid in wanted:
    try: files = list(pathlib.Path(f"/proc/{pid}/fdinfo").iterdir())
    except OSError: continue
    for file in files:
        try: text = file.read_text()
        except OSError: continue
        if client := re.search(r"^drm-client-id:\s*(\d+)", text, re.M):
            clients[client[1]] = sum(int(time) for time in re.findall(r"^drm-engine-\w+:\s*(\d+) ns", text, re.M))
print(sum(clients.values()) // 1000000)
PY
}

echo "Interrupting and continuing the creation of $distro"
artemis create $name --distro "$distro" --memory "${MEMORY:-4}" --cpus 4 --disk 30 --share "$work/share" >"$work/create" 2>&1 & creating=$!
for _ in $(seq 900); do grep -q "Installing the GPU drivers" "$work/create" && break; kill -0 $creating 2>/dev/null || break; sleep 1; done
sleep 5
pkill -INT -P $creating python3 2>/dev/null; kill -INT $creating 2>/dev/null; sleep 1; pkill -KILL -P $creating 2>/dev/null; kill -KILL $creating 2>/dev/null; wait $creating 2>/dev/null
check "an interrupted machine is listed as not ready" test "$(field ready)" = False
check "create continues it" artemis create $name
sed 's/^/      /' "$work/out"

echo "The GPU"
check "Vulkan and OpenGL use the GPU" python3 -c "import sys; sys.exit(not all(value not in ('None', '') and 'llvmpipe' not in value for value in sys.argv[1:]))" "$(field gpu_vulkan)" "$(field gpu_opengl)"
case $distro in
    arch) tools="pacman -S --noconfirm --needed gcc glslang vulkan-headers" ;;
    fedora) tools="dnf -y install gcc glslang vulkan-loader-devel" ;;
    *) tools="env DEBIAN_FRONTEND=noninteractive apt-get -y install gcc libc6-dev glslang-tools libvulkan-dev" ;;
esac
check "the compiler for the test installs" in_guest sudo $tools
cp "$here"/tests/compute.{c,comp} "$work/share/"
check "the compute test builds" in_guest sh -c 'cd /tmp && cp ~/Shared/compute.* . && glslangValidator -V compute.comp -o compute.spv && gcc -O2 compute.c -o compute -lvulkan'
# The counters are read while the program runs: with Venus they belong to a helper of
# QEMU that ends with the program.
before=$(gpu_time) after=0
in_guest /tmp/compute /tmp/compute.spv 3000 >"$work/compute" 2>&1 & computing=$!
while kill -0 $computing 2>/dev/null; do
    now=$(gpu_time); [ "${now:-0}" -gt "$after" ] && after=$now
    sleep 0.2
done
check "compute results are correct" wait $computing
sed 's/^/      /' "$work/compute"
check "the host's GPU did the work (${before:-?} to $after ms)" test "$after" -gt $((${before:-0} + 100))

echo "The shared folder"
echo "from the host" >"$work/share/host.txt"
check "the guest reads the host's file" in_guest grep -q "from the host" Shared/host.txt
check "the guest writes" in_guest sh -c 'echo "from the guest" > Shared/guest.txt; sudo sh -c "echo root > /home/artemis/Shared/root.txt"'
check "the host reads it" grep -q "from the guest" "$work/share/guest.txt"
check "files belong to you on the host" test "$(stat -c %u "$work/share/guest.txt" "$work/share/root.txt" | sort -u)" = "$(id -u)"
check "and to the user in the guest" in_guest sh -c 'test "$(stat -c %U Shared/host.txt)" = artemis'

check "Artemis' own files can't be shared" test "$(artemis settings $name --share "$ARTEMIS_HOME/$name" 2>&1 | grep -c "can't be shared")" = 1

echo "What the guest can reach"
python3 - "$work/port" "$work/hit" <<'PY' &
import pathlib, socket, sys
socks = []
for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
    sock = socket.socket(family); sock.bind((address, socks[0].getsockname()[1] if socks else 0)); sock.listen(); sock.settimeout(120); socks.append(sock)
pathlib.Path(sys.argv[1]).write_text(str(socks[0].getsockname()[1]))
import select
while ready := select.select(socks, [], [], 120)[0]:
    for sock in ready:
        connection, peer = sock.accept(); connection.sendall(b"SECRET"); connection.close()
        with open(sys.argv[2], "a") as hits: hits.write(f"{peer}\n")
PY
listener=$!
sleep 1; port=$(cat "$work/port")
check "the test's listener works from the host" test "$(python3 -c "import socket; print(socket.create_connection(('127.0.0.1', $port)).recv(9).decode())")" = SECRET
cat >"$work/share/reach.sh" <<'SH'
targets="$(ip route show default | awk '{print $3}') $(ip -6 route show default | awk '{print $3 "%" $5}') $(ip route | grep -oE '([0-9]+\.){3}[0-9]+' | sort -u) 169.254.1.1 169.254.1.2 10.0.2.2 10.0.2.3 $2"
for target in $targets; do
    timeout 2 bash -c 'exec 3<>"/dev/tcp/$0/$1" && timeout 1 head -c 6 <&3' "$target" "$1" 2>/dev/null
done
true
SH
hits=$(wc -l <"$work/hit")
answer=$(in_guest bash Shared/reach.sh "$port" "$(ip -o addr show scope global | awk '{sub("/.*", "", $4); printf "%s ", $4}')")
check "the guest can't reach what listens only on the host" test "$answer" = "" -a "$(wc -l <"$work/hit")" = "$hits"
check "but it reaches the internet" in_guest getent hosts example.com
kill $listener

echo "Commands, power and settings"
in_guest sh -c 'exit 7'; check "exit codes are passed on" test $? = 7
check "words are passed on unchanged" test "$(in_guest printf '%s|' 'a b' '$HOME' "it's")" = "a b|\$HOME|it's|"
check "input is passed on" test "$(echo hello | in_guest cat)" = hello
port=$(field ssh_port)
check "SSH listens on 127.0.0.1 only" test "$(ss -ltnH "sport = :$port" | awk '{print $4}')" = "127.0.0.1:$port"
check "settings are saved" artemis settings $name --cpus 3 --resolution 1600x900 --no-share
check "stop" artemis stop $name
check "it is off" test "$(field state)" = off
check "start" artemis start $name
check "new settings apply" test "$(in_guest sh -c 'nproc; head -qn1 /sys/class/drm/card*-Virtual-1/modes; findmnt -n ~/Shared' | tr '\n' ' ')" = "3 1600x900 "
check "the clock agrees within a second" python3 -c "import sys, time; sys.exit(abs(float(sys.argv[1]) - time.time()) > 1)" "$(in_guest date +%s.%N)"

echo "A crash"
kill -9 "$(cut -d' ' -f1 "$(runtime)/qemu.pid")"; sleep 2
check "a killed machine counts as off" test "$(field state)" = off
check "and starts again" artemis start $name

echo "Removing it"
if [ -z "${KEEP:-}" ]; then
    artemis remove $name </dev/null >/dev/null 2>&1; check "remove needs an answer" test $? = 1
    check "remove" artemis remove $name --yes
    check "nothing is left" test ! -e "$ARTEMIS_HOME/$name"
fi
[ $failed = 0 ] && echo "All checks passed." || echo "Some checks failed."
exit $failed
