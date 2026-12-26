#!/bin/sh
# Puts "artemis" into ~/.local/bin as a link to this checkout, without sudo.
# ./install.sh --uninstall removes the link. Machines stay in both cases.
set -eu

here=$(cd "$(dirname "$0")" && pwd -P)
bin=${XDG_BIN_HOME:-$HOME/.local/bin}
link=$bin/artemis

# Ours is a link to a file named "artemis" that is beside lib/artemis/cli.py, or
# one whose checkout was moved or deleted.
ours() {
    [ -L "$link" ] || return 1
    target=$(readlink "$link")
    [ "$target" = "$here/artemis" ] && return 0
    [ "${target##*/}" = artemis ] && [ -f "${target%/*}/lib/artemis/cli.py" ]
}

case ${1:-} in
    "")
        if [ -e "$link" ] || [ -L "$link" ]; then
            ours || { echo "install.sh: $link is not from Artemis, so it was left alone. Move it away and try again." >&2; exit 1; }
        fi
        command -v python3 >/dev/null || { echo "install.sh: Install Python 3.10 or newer first." >&2; exit 1; }
        python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "install.sh: Python 3.10 or newer is needed." >&2; exit 1; }
        mkdir -p "$bin"
        ln -sfn "$here/artemis" "$link"
        echo "Installed $link"
        case ":$PATH:" in
            *":$bin:"*) ;;
            *) echo "$bin is not in your PATH. Add it, or run $link" ;;
        esac
        "$link" doctor || true
        ;;
    --uninstall)
        if ours; then
            rm "$link"
            echo "Removed $link. Your machines are still there; \"$here/artemis remove\" deletes them."
        elif [ -e "$link" ] || [ -L "$link" ]; then
            echo "install.sh: $link is not from Artemis, so it was left alone." >&2
            exit 1
        else
            echo "Artemis is not installed in $bin."
        fi
        ;;
    *)
        echo "Usage: ./install.sh [--uninstall]" >&2
        exit 2
        ;;
esac
