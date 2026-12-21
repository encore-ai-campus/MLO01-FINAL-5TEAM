#!/bin/sh
set -eu
target=$1
revision=$2
tag=$3
ci=infra/srcs/kubernetes/ci-cd
for attempt in $(seq 1 45); do
    if docker info >/dev/null 2>&1; then break; fi
    if [ "$attempt" -eq 45 ]; then echo 'Docker daemon is unavailable.' >&2; exit 1; fi
    sleep 2
done

case "$target" in
    frontend)
        STOREFRONT_COMMIT="$revision" STOREFRONT_PUBLISH_IMAGE="$tag" sh "$ci/frontend/browser/run.sh"
        ;;
    backend)
        API_COMMIT="$revision" API_PUBLISH_IMAGE="$tag" sh "$ci/backend/build-and-check-image.sh"
        ;;
    *)
        # The November replay image is based on a pinned private Docker Hub artifact.
        if [ "$target" = spark-decision ]; then
            set +x
            DOCKER_CONFIG=$(mktemp -d)
            export DOCKER_CONFIG
            trap 'rm -rf -- "$DOCKER_CONFIG"' EXIT
            printf '%s' "$PULL_TOKEN" | docker login --username "$PULL_USER" --password-stdin
            unset PULL_TOKEN PULL_USER
        fi
        export CI_IMAGE_REPO=team5-ci-local
        sh "$ci/build/build.sh" build "$revision" "$target"
        docker tag "$CI_IMAGE_REPO:${tag##*:}" "$tag"
        ;;
esac
sh "$ci/dispatcher/smoke.sh" "$target" "$tag" "$revision"
