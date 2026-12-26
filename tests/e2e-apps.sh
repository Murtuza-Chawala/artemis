#!/bin/bash
# Checks windows, clipboard, sound, menu entries and the browser desktop on a real
# machine made by "artemis create". Everything runs in a compositor and a sound
# server of its own, so nothing appears on your screen or your speakers.
#
#   tests/e2e-apps.sh MACHINE [DIRECTORY FOR PICTURES]
#
# Needs waypipe, labwc, grim, wtype, wlr-randr, wl-clipboard, PipeWire, WirePlumber,
# Node 22 and Chrome, or another Chromium named in BROWSER. The machine gets a few
# small test programs. It is left running.
set -u
name=${1:?usage: e2e-apps.sh MACHINE [DIRECTORY]}
here=$(cd "$(dirname "$0")" && pwd)
artemis=$here/../artemis
browser=${BROWSER:-google-chrome-stable}
work=$(mktemp -d /tmp/artemis-e2e.XXXXXX)
pictures=${2:-$work}
failed=0
declare -a children=()

ok() { echo "ok    $1"; }
bad() { echo "FAIL  $1"; failed=$((failed + 1)); }
check() { local what=$1; shift; if "$@"; then ok "$what"; else bad "$what"; fi; }
until_true() { local limit=$1; shift; for _ in $(seq $((limit * 5))); do "$@" && return 0; sleep 0.2; done; return 1; }
guest() { timeout 60 "$artemis" run "$name" -- "$@"; }
finish() {
    timeout 40 "$artemis" desktop -m "$name" --stop >/dev/null 2>&1
    for child in "${children[@]}"; do kill "$child" 2>/dev/null; done
    [ "$pictures" = "$work" ] || rm -rf "$work"
    rm -rf "$XDG_DATA_HOME"
    echo; [ "$failed" = 0 ] && echo "All checks passed." || echo "$failed checks failed."
    [ "$failed" = 0 ]
}

for tool in "${ARTEMIS_WAYPIPE:-waypipe}" labwc grim wtype wlr-randr wl-copy pipewire wireplumber pw-record node "$browser"; do
    command -v "$tool" >/dev/null || { echo "$tool is needed." >&2; exit 2; }
done

# A runtime directory of our own. A machine that runs keeps its sockets in another
# one, so it is started from here.
export XDG_RUNTIME_DIR=${E2E_RUNTIME:-$work/run} XDG_DATA_HOME=$work/data
export ARTEMIS_HOME=${ARTEMIS_HOME:-$HOME/.local/share/artemis}
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS
mkdir -p -m 700 "$XDG_RUNTIME_DIR" "$XDG_DATA_HOME"
trap 'finish; exit $?' EXIT

if [ ! -S "$XDG_RUNTIME_DIR/pipewire-0" ]; then
    cat > "$work/pipewire.conf" <<'X'
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }
context.modules = [ { name = libpipewire-module-protocol-native } { name = libpipewire-module-metadata }
  { name = libpipewire-module-spa-node-factory } { name = libpipewire-module-client-node } { name = libpipewire-module-access }
  { name = libpipewire-module-adapter } { name = libpipewire-module-link-factory } { name = libpipewire-module-session-manager } ]
context.objects = [
  { factory = spa-node-factory args = { factory.name = support.node.driver node.name = driver node.group = pipewire.dummy priority.driver = 20000 } }
  { factory = adapter args = { factory.name = support.null-audio-sink node.name = test-sink media.class = Audio/Sink object.linger = true audio.position = [ FL FR ] } } ]
context.exec = [ { path = "wireplumber" args = "-p policy" } ]
X
    pipewire -c "$work/pipewire.conf" >"$work/pipewire.log" 2>&1 & children+=($!)
fi
if [ ! -S "$XDG_RUNTIME_DIR/wayland-0" ]; then
    mkdir "$work/labwc"
    WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 labwc -C "$work/labwc" >"$work/labwc.log" 2>&1 & children+=($!)
    until_true 10 test -S "$XDG_RUNTIME_DIR/wayland-0"
fi
export WAYLAND_DISPLAY=wayland-0
wlr-randr --output HEADLESS-1 --custom-mode 1920x1080@60 || exit 2
wtype -s 2000000000 & children+=($!)     # a keyboard, which some programs insist on

timeout 200 "$artemis" start "$name" || exit 2
packages='if command -v pacman; then pacman -S --noconfirm --needed vulkan-tools mesa-utils xorg-xclock gtk4-demos
elif command -v dnf; then dnf install -y -q vulkan-tools mesa-demos xclock gtk4-devel-tools
else apt-get install -y -q vulkan-tools mesa-utils mesa-utils-bin x11-apps gtk-4-examples; fi'
timeout 280 "$artemis" run "$name" -- sudo sh -c "$packages" >"$work/packages.log" 2>&1 || bad "installing test programs"

echo "--- Programs"
timeout 90 "$artemis" apps -m "$name" --refresh --json > "$work/apps.json"
check "the list has programs with icons" python3 -c '
import json, os, sys
known = json.load(open(sys.argv[1])); sys.exit(not (len(known) > 2 and any(one["icon"] and os.path.exists(one["icon"]) for one in known)))' "$work/apps.json"

echo "--- Windows"
has_window() { "$here/list_windows.py" | grep -qiE "$1"; }
opens() { timeout 60 "$artemis" open -m "$name" "${@:3}" >/dev/null && until_true 15 has_window "$2" && ok "$1" || bad "$1"; }
opens "a GTK program opens in its own window" "Widget.?Factory" gtk4-widget-factory
# Where xwayland-satellite isn't packaged, X11 programs are in a window of the X server.
x11=xclock; guest sh -c 'command -v xwayland-satellite' >/dev/null || x11="Xwayland on"
opens "an X11 program opens in a window (\"$x11\")" "$x11" xclock
opens "a Vulkan program opens in its own window" "vkcube" vkcube --width 640 --height 480
grim "$pictures/e2e-windows.png"
log=$ARTEMIS_HOME/$name/logs/vkcube.log
device=$(sed -n 's/^Selected GPU [0-9]*: \(.*\), type.*/\1/p' "$log")
case $device in ''|*llvmpipe*) bad "vkcube uses the GPU ($device)" ;; *) ok "vkcube uses the GPU ($device)" ;; esac
guest pkill -f 'vkcube|xclock|widget-factory' >/dev/null 2>&1
check "windows close with their programs" until_true 10 eval '! has_window "vkcube|xclock|Xwayland on|widget"'

for size in 1280x720 1920x1080; do
    timeout 30 "$artemis" open -m "$name" --wait timeout 11.5 stdbuf -oL vkgears -size $size >/dev/null 2>&1
    rate=$(sed -n 's/.*= \([0-9]*\)\.[0-9]* FPS.*/\1/p' "$ARTEMIS_HOME/$name/logs/timeout.log" | tail -1)
    check "vkgears at $size: ${rate:-0} frames per second" test "${rate:-0}" -ge 25
done
check "a missing program is reported" eval '! timeout 30 "$artemis" open -m "$name" no-such-program 2>"$work/missing" && grep -q "no program named" "$work/missing"'

echo "--- Clipboard"
printf 'from the host é' | wl-copy
timeout 30 "$artemis" open -m "$name" --wait sh -c 'timeout 8 wl-paste -n > e2e-clip' >/dev/null 2>&1
check "host to guest" test "$(guest cat e2e-clip)" = 'from the host é'
timeout 30 "$artemis" open -m "$name" --wait sh -c 'printf "from the guest é" | timeout 8 wl-copy -f' >/dev/null 2>&1 &
check "guest to host" until_true 10 eval '[ "$(timeout 2 wl-paste -n 2>/dev/null)" = "from the guest é" ]'

echo "--- Sound"
guest python3 -c '
import math, struct, wave
with wave.open("e2e.wav", "wb") as file:
    file.setnchannels(1); file.setsampwidth(2); file.setframerate(48000)
    file.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 1000 * n / 48000))) for n in range(48000 * 3)))'
timeout 6 pw-record --target test-sink -P '{ stream.capture.sink = true }' "$work/heard.wav" 2>/dev/null & recorder=$!
sleep 0.7
guest timeout 5 pw-play e2e.wav >/dev/null 2>&1
wait $recorder
check "a 1000 Hz tone in the guest arrives on the host" python3 -c '
import struct, sys, wave
file = wave.open(sys.argv[1]); count, rate = file.getnchannels(), file.getframerate(); data = file.readframes(file.getnframes())
data = struct.unpack(f"<{len(data) // 2}h", data)[::count]
start = next((n for n, value in enumerate(data) if abs(value) > 2000), None)
part = data[start + rate // 2:start + rate * 3 // 2] if start is not None else ()
sys.exit(not 980 < sum(1 for a, b in zip(part, part[1:]) if a < 0 <= b) < 1020)' "$work/heard.wav"

echo "--- Menu"
id=$(python3 -c 'import json, sys; print(next(one["id"] for one in json.load(open(sys.argv[1])) if "WidgetFactory" in one["id"]))' "$work/apps.json")
check "export" timeout 60 "$artemis" export -m "$name" "$id"
file=$(ls "$XDG_DATA_HOME"/applications/artemis.*.desktop)
! command -v desktop-file-validate >/dev/null || check "the entry is valid" desktop-file-validate "$file"
gio launch "$file" >"$work/gio.log" 2>&1 & children+=($!)
check "the entry opens its program" until_true 30 has_window "Widget.?Factory"
guest pkill -f widget-factory >/dev/null 2>&1
check "unexport" eval 'timeout 60 "$artemis" unexport -m "$name" "$id" >/dev/null && [ ! -e "$file" ]'

echo "--- Desktop in the browser"
url=$(timeout 90 "$artemis" desktop -m "$name" --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["url"])')
guest sh -c 'rm -f typed.in.browser; export WAYLAND_DISPLAY=wayland-0 LANG=C.UTF-8
    setsid -f foot -W 90x26 </dev/null >/dev/null 2>&1; sleep 1; setsid -f vkgears </dev/null >/dev/null 2>&1; sleep 1'
video=$(node "$here/browser.mjs" "$browser" "$url" "$pictures/e2e-desktop.png" "touch typed.in.browser" "${E2E_CLICK:-200,250}")
echo "      $video"
rate=$(python3 -c 'import json, sys; print(json.loads(sys.argv[1] or "{}").get("fps", 0))' "$video")
check "moving video arrives: $rate frames per second" test "$rate" -ge 25
check "typing in the browser reaches the guest" guest test -e typed.in.browser
port=${url#http://127.0.0.1:}; port=${port%%/*}
check "only this computer can connect" eval '! ss -Hltn "sport = :$port" | awk "{print \$4}" | grep -qv "^127.0.0.1:"'
check "the page needs the access code" eval '[ "$(curl -s -o /dev/null -w "%{http_code}" -X POST "http://127.0.0.1:$port/api/offer" -d "{}")" != 200 ]'
guest sh -c 'rm -f typed.in.browser e2e-clip e2e.wav; pkill vkgears; pkill foot; true' >/dev/null 2>&1
