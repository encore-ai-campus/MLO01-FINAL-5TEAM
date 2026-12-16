#!/bin/sh
set -eu
umask 022

: "${API_COMMIT:?The tested commit is required}"
: "${API_PUBLISH_IMAGE:?The output image tag is required}"

ci_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo_root=$(CDPATH='' cd -- "$ci_dir/../../../../.." && pwd)
artifact_dir=$(mktemp -d "$repo_root/.api-image-ci-XXXXXX")
chmod 755 "$artifact_dir"
mkdir "$artifact_dir/results"
printf '%s\n' 'api-image-ci-only-token' > "$artifact_dir/recommendation_token"

container=
cleanup() {
    status=$?
    trap - EXIT
    if [ -n "$container" ]; then
        docker logs "$container" > "$artifact_dir/results/container.log" 2>&1 || true
        if ! docker stop --timeout 10 "$container" >/dev/null || ! docker rm "$container" >/dev/null; then
            printf 'Could not stop or remove test container %s\n' "$container" >&2
            if [ "$status" -eq 0 ]; then status=1; fi
        fi
    fi
    printf 'API image artifacts: %s\n' "$artifact_dir/results"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for attempt in $(seq 1 45); do
    if docker info >/dev/null 2>&1; then break; fi
    if [ "$attempt" -eq 45 ]; then
        printf '%s\n' 'Docker did not become ready.' >&2
        exit 1
    fi
    sleep 2
done

cd "$repo_root"
build_tag="team5-api-ci:$API_COMMIT-${artifact_dir##*-}"
docker build --platform linux/amd64 \
    --label "org.opencontainers.image.revision=$API_COMMIT" \
    --build-context feature_reader=./data-pipeline/data06 \
    --build-context recommendation_model=./ml/rec_model \
    --tag "$build_tag" ./web/recommendation_api
image_id=$(docker image inspect --format '{{.Id}}' "$build_tag")

container=$(docker run -d --network none \
    --mount "type=bind,source=$artifact_dir/recommendation_token,target=/run/secrets/recommendation_token,readonly" \
    "$image_id")
if docker exec -i "$container" python - < "$ci_dir/check-image-http.py" > "$artifact_dir/results/http.log" 2>&1; then
    cat "$artifact_dir/results/http.log"
else
    status=$?
    cat "$artifact_dir/results/http.log"
    exit "$status"
fi

docker tag "$image_id" "$API_PUBLISH_IMAGE"
printf 'Verified image %s tagged as %s\n' "$image_id" "$API_PUBLISH_IMAGE"
