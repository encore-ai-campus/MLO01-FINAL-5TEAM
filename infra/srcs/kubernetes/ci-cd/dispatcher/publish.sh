#!/bin/sh
# stdout is reserved for the receipt. Use a fresh Docker daemon for each job.
set +x
set -eu
ref=$1
revision=$2
repo=seonghyeonjo2/final-project
case "$revision" in *[!0-9a-f]*) exit 2 ;; esac
[ "${#revision}" = 40 ] || exit 2
short=$(printf '%.7s' "$revision")
case "$ref" in
    "$repo:ml-train-sha-$revision") ;;
    "$repo:"*"-sha-$short")
        role=${ref#*:}
        case "${role%-sha-*}" in
            web|api|data06|spark-stream|spark-decision|daily-batch|airflow-control|airflow-task|mlflow) ;;
            *) exit 2 ;;
        esac ;;
    *) exit 2 ;;
esac
id=$(docker image inspect --format '{{.Id}}' "$ref")
actual=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$id")
[ "$actual" = "$revision" ] || exit 1
DOCKER_CONFIG=$(mktemp -d)
export DOCKER_CONFIG
trap 'rm -rf -- "$DOCKER_CONFIG"' EXIT
printf '%s' "$DOCKERHUB_TOKEN" | docker login --username "$DOCKERHUB_USERNAME" --password-stdin >&2
unset DOCKERHUB_USERNAME DOCKERHUB_TOKEN

# Refuse to overwrite a different artifact, even for a matching short SHA.
if ! result=$(docker pull "$ref" 2>&1); then
    if ! printf '%s\n' "$result" | grep -Eqi 'manifest unknown|no such manifest|: not found$'; then
        printf '%s\n' "$result" >&2
        exit 1
    fi
    docker push "$ref" >&2
    docker pull "$ref" >&2
fi
if [ "$(docker image inspect --format '{{.Id}}' "$ref")" != "$id" ]; then
    echo 'Registry image differs from the verified image. Refusing to replace the tag.' >&2
    exit 1
fi
digest=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$ref" |
    awk -F@ -v repo="$repo" '$1==repo || $1=="docker.io/"repo {print $2}')
[ "${#digest}" = 71 ] && printf '%s\n' "$digest" | grep -Eq '^sha256:[a-f0-9]{64}$' || exit 1
printf '%s\n' "$digest"
