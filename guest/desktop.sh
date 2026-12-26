#!/bin/sh
# The guest's desktop for the browser: labwc on a screen that exists only in
# memory, with XFCE's panel and file manager, sent by TailRemote.
#
#   desktop.sh start WIDTHxHEIGHT   start it if needed; prints TailRemote's access code
#   desktop.sh stop
#   desktop.sh session, inside      used by the service
set -eu
here=/usr/local/lib/artemis
runtime=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
export XDG_RUNTIME_DIR="$runtime"
state=$runtime/artemis-desktop
port=7442

case $1 in
start)
    mkdir -p -m 700 "$state"
    echo "$2" > "$state/size"
    systemctl --user is-active -q artemis-desktop || rm -f "$state/ready"
    systemctl --user start artemis-desktop
    for _ in $(seq 150); do
        [ ! -e "$state/ready" ] || exec cat "$state/code"
        sleep 0.1
    done
    journalctl --user -u artemis-desktop -n 5 --no-pager -o cat >&2
    exit 1
    ;;
stop)
    systemctl --user stop artemis-desktop
    ;;
session)
    mkdir -p -m 700 "$state"
    rm -f "$state/ready"
    (umask 077; head -c 24 /dev/urandom | base64 | tr -d '+/=\n' > "$state/code")
    export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=labwc:wlroots
    export LANG="${LANG:-C.UTF-8}"
    # The first layout. What you change yourself is kept in ~/.config.
    mkdir -p "$state/xdg/xfce4/panel" "$state/xdg/labwc"
    echo '<labwc_config><placement><policy>automatic</policy></placement></labwc_config>' > "$state/xdg/labwc/rc.xml"
    cp "$here/xfce4-panel.xml" "$state/xdg/xfce4/panel/default.xml"
    export XDG_CONFIG_DIRS="$state/xdg:${XDG_CONFIG_DIRS:-/etc/xdg}"
    unset DISPLAY WAYLAND_DISPLAY
    # Its own message bus, so that programs in windows on the host stay apart.
    exec dbus-run-session -- labwc -s "$here/desktop.sh inside"
    ;;
inside)
    output=$(wlr-randr | sed -n '1s/ .*//p')
    wlr-randr --output "$output" --custom-mode "$(cat "$state/size" 2>/dev/null || echo 1920x1080)@60" || true
    xfdesktop >/dev/null 2>&1 &
    xfce4-panel >/dev/null 2>&1 &
    tailremote up --direct --no-serve --port $port --token "$(cat "$state/code")" >"$state/log" 2>&1 &
    sender=$!
    for _ in $(seq 100); do
        ! curl -s -o /dev/null "http://127.0.0.1:$port/" || { : > "$state/ready"; break; }
        sleep 0.1
    done
    wait $sender || true
    rm -f "$state/ready"
    kill "$LABWC_PID"                   # the service then starts again
    ;;
esac
