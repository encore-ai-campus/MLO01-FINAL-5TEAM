#!/bin/sh
# Pull only an unchanged, digest-pinned counterpart in the trusted dev job.
set +x
set -eu
repo=seonghyeonjo2/final-project
digest=${1##*@}
case "$digest" in sha256:*) ;; *) exit 2 ;; esac
hex=${digest#sha256:}
case "$hex" in *[!a-f0-9]*) exit 2 ;; esac
[ "${#hex}" = 64 ] || exit 2
tag=${1%@*}
case "$tag" in
    "$repo:api-sha-"*) length=7 ;;
    "$repo:ml-train-sha-"*) length=40 ;;
    *) exit 2 ;;
esac
commit=${tag#*-sha-}
case "$commit" in *[!a-f0-9]*) exit 2 ;; esac
[ "${#commit}" = "$length" ] || exit 2
DOCKER_CONFIG=$(mktemp -d)
export DOCKER_CONFIG
trap 'rm -rf -- "$DOCKER_CONFIG"' EXIT
printf '%s' "$PULL_TOKEN" | docker login --username "$PULL_USER" --password-stdin
unset PULL_TOKEN PULL_USER
docker pull "$repo@$digest"
