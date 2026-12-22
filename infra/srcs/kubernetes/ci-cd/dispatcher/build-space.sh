#!/bin/sh
# Run only inside the batch DinD container, outside registry credential scopes.
set -eu
fail() { echo "Jenkins build disk: $*" >&2; exit 1; }

case "${1:-}" in
    start) required=$((24 * 1024 * 1024)) ;;
    next)  required=$((10 * 1024 * 1024)) ;;
    *) fail "expected start or next" ;;
esac

root=/var/lib/docker
[ -f "$root/.team5-jenkins-build" ] || fail "missing disk marker"
awk '$5 == "/var/lib/docker" && $4 == "/docker-data" { ok=1 } END { exit !ok }' \
    /proc/self/mountinfo || fail "expected dedicated docker-data mount"

# Do not inherit a remote daemon, context or builder.
unset DOCKER_CONTEXT DOCKER_HOST DOCKER_TLS_VERIFY DOCKER_CERT_PATH BUILDX_BUILDER BUILDKIT_HOST
local_docker() { docker --host=unix:///var/run/docker.sock "$@"; }

measure() {
    usage=$(df -Pk "$root") || fail "df failed"
    available=$(printf '%s\n' "$usage" | awk '
        $6 == "/var/lib/docker" && $2 ~ /^[0-9]+$/ && $2 >= 52428800 &&
        $4 ~ /^[0-9]+$/ && $4 <= $2 {print $4}
    ')
    case "$available" in ''|*[!0-9]*) fail "invalid capacity or free space" ;; esac
    echo "Jenkins build disk: phase=$1 availableKiB=$available requiredKiB=$required"
}

measure "$1"
attempt=0
until daemon_root=$(local_docker info --format '{{.DockerRootDir}}' 2>/dev/null); do
    attempt=$((attempt + 1))
    [ "$attempt" -lt 45 ] || fail "local Docker daemon unavailable"
    sleep 2
done
[ "$daemon_root" = "$root" ] || fail "unexpected Docker data root"

if [ "$1" = start ]; then
    local_docker builder prune --force --filter until=24h
    measure after-maintenance
fi
if [ "$available" -lt "$required" ]; then
    local_docker builder prune --all --force
    measure after-pressure
fi
[ "$available" -ge "$required" ] || fail "insufficient space after unused build cache cleanup"
