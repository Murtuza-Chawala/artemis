#!/bin/sh
# Runs in the guest as root: installs what windows, sound and the desktop need.
# It can run again at any time.
set -eu
here=/usr/local/lib/artemis
user=${SUDO_USER:-artemis}
[ "$user" != root ] || user=artemis
version=2.5.0                           # of TailRemote, with checksums in tailremote.sums
. /etc/os-release

# Only the packages that this distribution has: some helpers aren't in all of them.
available() {
    for name in "$@"; do
        case $kind in
            arch) pacman -Si "$name" ;;
            debian) apt-cache policy "$name" | grep 'Candidate: [^(]' ;;
            fedora) dnf -q list --available "$name" || rpm -q "$name" ;;
        esac >/dev/null 2>&1 && echo "$name" || echo "Not in $NAME: $name" >&2
    done
}

# Download TailRemote unmodified and accept only the known file.
tailremote() {
    [ "$(cat "$here/state/tailremote" 2>/dev/null)" != "$version $1" ] || return 0
    work=$(mktemp -d)
    (cd "$work"
     curl -fsSL --retry 3 -o "$1" "https://github.com/LewisOrton/tailremote/releases/download/v$version/$1"
     grep " $1\$" "$here/tailremote.sums" | sha256sum -c --quiet -)
    file=$work/$1
    case $kind in
        arch) pacman -U --noconfirm "$file" ;;
        debian) chmod 755 "$work"; apt-get install -y "$file" ;;
        fedora) dpkg-deb -x "$file" "$work/files"
                cp -r "$work/files/usr/bin" "$work/files/usr/share" /usr/ ;;
    esac
    rm -rf "$work"
    mkdir -p "$here/state"
    echo "$version $1" > "$here/state/tailremote"
}

case " $ID ${ID_LIKE:-} " in
    *" arch "*) kind=arch ;;
    *" debian "*) kind=debian ;;
    *" fedora "*) kind=fedora ;;
    *) echo "Artemis can't set up windows and the desktop in $NAME." >&2; exit 1 ;;
esac

desktop="labwc xfce4-panel thunar foot gamescope wlr-randr waypipe wl-clipboard pipewire wireplumber"
case $kind in
    arch)
        # Arch supports only full updates. A file already downloaded is kept.
        pacman -Syu --noconfirm --needed --disable-download-timeout $desktop \
            xwayland-satellite xorg-xwayland xfdesktop pipewire-pulse pipewire-alsa librsvg noto-fonts adwaita-icon-theme \
            mesa vulkan-radeon vulkan-virtio x264 curl
        tailremote "tailremote-$version-1-x86_64.pkg.tar.zst"
        ;;
    debian)
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -q
        apt-get install -y -q --no-install-recommends $(available $desktop \
            xwayland-satellite xwayland matchbox-window-manager xfdesktop4 pipewire-pulse pipewire-alsa librsvg2-bin librsvg2-common \
            fonts-noto-core adwaita-icon-theme dbus-user-session mesa-vulkan-drivers libgl1-mesa-dri libegl-mesa0 mesa-va-drivers \
            libva2 libva-drm2 libx264-165 libx264-164 curl)
        tailremote "tailremote_${version}_$(dpkg --print-architecture).deb"
        ;;
    fedora)
        dnf install -y -q --setopt=install_weak_deps=False $(available $desktop \
            xwayland-satellite xorg-x11-server-Xwayland xfdesktop pipewire-pulseaudio pipewire-alsa librsvg2-tools \
            google-noto-sans-fonts adwaita-icon-theme mesa-vulkan-drivers mesa-dri-drivers mesa-libEGL mesa-libgbm mesa-va-drivers \
            libva libei cairo pango openh264 dpkg curl)
        tailremote "tailremote_${version}_amd64.deb"
        ;;
esac

# Devices normally belong to whoever sits at the screen, and nobody does here.
for group in audio video render; do
    ! getent group $group >/dev/null || usermod -aG $group "$user"
done
# Lets PipeWire run before other programs. Otherwise sound breaks up while they are busy.
mkdir -p /etc/systemd/system/user@.service.d
printf '[Service]\nLimitRTPRIO=88\nLimitNICE=-11\nLimitMEMLOCK=infinity\n' > /etc/systemd/system/user@.service.d/artemis.conf
systemctl daemon-reload
# The user's services, like sound, also run without a login on a screen.
loginctl enable-linger "$user"
mkdir -p /usr/local/lib/systemd/user /etc/wireplumber/wireplumber.conf.d
cp "$here/wireplumber.conf" /etc/wireplumber/wireplumber.conf.d/artemis.conf
cp "$here/artemis-desktop.service" /usr/local/lib/systemd/user/
runuser -u "$user" -- env XDG_RUNTIME_DIR="/run/user/$(id -u "$user")" sh -c '
    systemctl --user daemon-reload
    systemctl --user disable --now tailremote-host.service
    systemctl --user enable --now pipewire.socket pipewire-pulse.socket wireplumber.service' >/dev/null 2>&1 || true
