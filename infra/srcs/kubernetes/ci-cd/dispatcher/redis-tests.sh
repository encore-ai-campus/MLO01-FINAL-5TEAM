#!/bin/sh
# Run destructive Redis fixtures only in a new network namespace with no external route.
set -eu
image=$1
suite=${2:-redis}
case "$suite" in redis|redis-ttl) ;; *) exit 2 ;; esac
redis=redis@sha256:da23c2478319ceb4903857d77a2fd7aa5137d9e9d4c8165dafbacedac6403e95
tmp=$(mktemp -d)
cache=
cleanup() {
    result=$?
    trap - EXIT
    if [ -n "$cache" ]; then
        docker rm -fv "$cache" >/dev/null || result=1
    fi
    rm -rf -- "$tmp"
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

tar -cf "$tmp/tests.tar" data-pipeline/tests infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py
cache=$(docker create --network none --tmpfs /data "$redis" \
    redis-server --bind 127.0.0.1 --save "" --appendonly no)
docker start "$cache" >/dev/null
for n in $(seq 1 30); do
    if docker exec "$cache" redis-cli ping | grep -q PONG; then break; fi
    if [ "$n" = 30 ]; then echo 'Disposable Redis did not start' >&2; exit 1; fi
    sleep 1
done
instance=$(docker exec "$cache" redis-cli --raw info server | sed -n 's/^run_id:\([a-f0-9]*\).*/\1/p')
[ "${#instance}" = 40 ] || { echo 'Missing Redis run ID' >&2; exit 1; }
docker run --rm -i --pull never --network "container:$cache" \
    -e "CI_REDIS_SUITE=$suite" -e "CI_DISPOSABLE_REDIS_ID=$instance" --entrypoint sh "$image" -ec '
        dir=$(mktemp -d)
        cd "$dir"
        tar -xf -
        python3 -B infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py "$CI_REDIS_SUITE"
    ' < "$tmp/tests.tar"
