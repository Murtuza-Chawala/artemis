#!/bin/bash
# Installs a machine with compose.yaml and the image that is already here, without a GPU,
# and asks its desktop for an answer. Needs Docker and KVM; takes about ten minutes.
# Everything it creates is named artemis-test and removed at the end.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
export ARTEMIS_PORT=${ARTEMIS_PORT:-7450}
compose() { docker compose -p artemis-test -f "$work/compose.yaml" "$@"; }
finish() { compose down --volumes >/dev/null 2>&1 || true; rm -rf "$work"; }
trap finish EXIT

grep -v -- '- /dev/dri' "$here/compose.yaml" >"$work/compose.yaml"
compose up -d --no-build --pull never
end=$((SECONDS + 1500))
until address=$(compose logs --no-log-prefix | grep -oE 'http://127\.0\.0\.1:[0-9]+/t/\S+' | tail -n 1) && [ -n "$address" ]; do
    if [ -z "$(compose ps -q --status running)" ] || ((SECONDS > end)); then
        compose logs --no-log-prefix | tail -n 40
        echo "FAIL  the machine wasn't installed"
        exit 1
    fi
    sleep 5
done
echo "ok    installed after $SECONDS s"
code=$(curl -sL -c "$work/cookies" -o /dev/null -w '%{http_code}' "$address")
[ "$code" = 200 ] || { echo "FAIL  the desktop answers $code"; exit 1; }
echo "ok    the desktop answers"
begin=$SECONDS
compose stop
[ "$(docker inspect -f '{{.State.ExitCode}}' "$(compose ps -aq)")" = 0 ] || { echo "FAIL  it didn't stop cleanly"; exit 1; }
echo "ok    stopped after $((SECONDS - begin)) s"
