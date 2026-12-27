#!/bin/sh
set -eu

ci_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
root=$(CDPATH='' cd -- "$ci_dir/../../../../.." && pwd)
STOREFRONT_BROWSER_OUTPUT=$(mktemp -d "$root/.storefront-browser-XXXXXX")
export STOREFRONT_BROWSER_OUTPUT
chmod 755 "$STOREFRONT_BROWSER_OUTPUT"
mkdir "$STOREFRONT_BROWSER_OUTPUT/results"
# The Playwright image writes diagnostics as its unprivileged browser user.
chmod 777 "$STOREFRONT_BROWSER_OUTPUT/results"
project="storefront-ci-$(date +%s)-$$"
configuration="$ci_dir/browser/compose.yaml"
revision=${STOREFRONT_COMMIT:-$(git -C "$root" rev-parse HEAD)}
export CI_IMAGE_REPO="$project"
export STOREFRONT_TEST_IMAGE="$project:web-sha-$(printf '%.7s' "$revision")"

compose() {
    docker compose --project-name "$project" --file "$configuration" "$@"
}

cleanup() {
    status=$?
    trap - EXIT
    compose logs --no-color > "$STOREFRONT_BROWSER_OUTPUT/results/containers.log" 2>&1 || true
    compose down --volumes || {
        echo "Could not stop the browser test project $project" >&2
        if [ "$status" -eq 0 ]; then status=1; fi
    }
    echo "Browser artifacts: $STOREFRONT_BROWSER_OUTPUT/results"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ "${CD_GITOPS_ENABLED:-false}" = true ] || [ -n "${CI_NGINX_SHA256:-}" ]; then
    input="$root/.ci-results/inputs/default.conf"
    test -f "$input" && test ! -L "$input" || exit 1
    test -n "${CI_NGINX_SHA256:-}" && test "$(sha256sum "$input" | cut -d ' ' -f1)" = "$CI_NGINX_SHA256" || exit 1
    cp "$input" "$STOREFRONT_BROWSER_OUTPUT/default.conf"
else
awk '
    { sub(/\r$/, "") }
    /^  default[.]conf: \|$/ { printing = 1; next }
    printing && /^    / { sub(/^    /, ""); print; next }
    printing && /^$/ { print; next }
    printing { exit }
' "$root/infra/srcs/kubernetes/frontend/nginx-config.yaml" > "$STOREFRONT_BROWSER_OUTPUT/default.conf"
fi
test -s "$STOREFRONT_BROWSER_OUTPUT/default.conf"

for attempt in $(seq 1 45); do
    if docker info >/dev/null 2>&1; then break; fi
    if [ "$attempt" -eq 45 ]; then
        echo "Docker did not become ready." >&2
        exit 1
    fi
    sleep 2
done

docker run --rm \
    --volume "$root/web:/web:ro" \
    --workdir /web \
    node:24-bookworm-slim \
    sh -ec 'node --test tests/*.test.cjs'

sh "$ci_dir/../build/build.sh" build "$revision" frontend
compose build browser
compose up -d --wait --wait-timeout 75 db redis
compose run --rm --no-deps --user 0 web sh -ec \
    'python manage.py migrate --noinput && cp -R /app/static/. /browser-static/'
compose up -d --wait --wait-timeout 75 web nginx

if compose run --rm --no-deps browser > "$STOREFRONT_BROWSER_OUTPUT/results/browser.log" 2>&1; then
    cat "$STOREFRONT_BROWSER_OUTPUT/results/browser.log"
else
    status=$?
    cat "$STOREFRONT_BROWSER_OUTPUT/results/browser.log"
    exit "$status"
fi

if [ -n "${STOREFRONT_PUBLISH_IMAGE:-}" ]; then
    tested_image=$(docker inspect --format '{{.Image}}' "$(compose ps -q web)")
    docker tag "$tested_image" "$STOREFRONT_PUBLISH_IMAGE"
fi
