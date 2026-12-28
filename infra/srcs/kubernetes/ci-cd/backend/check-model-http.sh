#!/bin/sh
# All three containers share just the loopback interface of this disposable PostgreSQL.
set -eu
here=$(dirname "$0")
api=$1
cases=$2
# Docker Hub postgres:18 and redis:8.2-alpine. Never use a cluster or a host port.
postgres=postgres@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328
redis=redis@sha256:da23c2478319ceb4903857d77a2fd7aa5137d9e9d4c8165dafbacedac6403e95
test -s "$here/check-model-http.py"
tmp=$(mktemp -d)
pg=
cache=
server=
cleanup() {
    result=$?
    trap - EXIT
    if [ "$result" != 0 ] && [ -n "$server" ]; then docker logs --tail 40 "$server" >&2 || true; fi
    for id in "$server" "$cache" "$pg"; do
        [ -n "$id" ] || continue
        docker stop --timeout 5 "$id" >/dev/null || result=1
        docker rm -v "$id" >/dev/null || result=1
    done
    rm -rf -- "$tmp"
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

pg=$(docker create --network none -e POSTGRES_PASSWORD=ci-only -e POSTGRES_DB=model_ci "$postgres")
docker start "$pg" >/dev/null
cache=$(docker create --network "container:$pg" "$redis" redis-server --bind 127.0.0.1 --save "" --appendonly no)
docker start "$cache" >/dev/null
for n in $(seq 1 45); do
    if docker exec "$pg" pg_isready -q -h 127.0.0.1 -U postgres -d model_ci &&
        docker exec "$cache" redis-cli ping | grep -q PONG; then break; fi
    if [ "$n" = 45 ]; then echo 'Model CI database startup timed out.' >&2; exit 1; fi
    sleep 1
done
for sql in "$here/../../../../../web/recommendation_api/sql/conversion_predictions.sql" "$here/model-http.sql"; do
    docker exec -i "$pg" psql -Xq -v ON_ERROR_STOP=1 -U postgres -d model_ci < "$sql"
done

dsn=postgresql://postgres:ci-only@127.0.0.1:5432/model_ci
server=$(docker create --network "container:$pg" --pull never \
    -e WEB_CONCURRENCY=1 -e AWS_EC2_METADATA_DISABLED=true \
    -e AWS_ACCESS_KEY_ID=fixture -e AWS_SECRET_ACCESS_KEY=fixture -e AWS_DEFAULT_REGION=us-east-1 \
    -e REC_S3_ENDPOINT_URL=http://127.0.0.1:9000 -e REC_BUNDLE_BUCKET=ci-models \
    -e REC_CURRENT_KEY=rec/current.json -e CONVERSION_CURRENT_KEY=conversion/current.json \
    -e REC_BUNDLE_REFRESH_SECONDS=0.3 -e CONVERSION_BUNDLE_REFRESH_SECONDS=0.3 \
    -e REC_RELATION_DSN="$dsn" -e CONVERSION_DATABASE_DSN="$dsn" \
    -e REC_FEATURE_REDIS_URL=redis://127.0.0.1:6379 "$api")
# Copy only test inputs. The default image command, app and installed packages stay intact.
mkdir "$tmp/secrets"
printf '%s\n' 'ci-model-probe' > "$tmp/secrets/recommendation_token"
cp "$here/check-model-http.py" "$tmp/probe.py"
chmod 755 "$tmp/secrets"
chmod 644 "$tmp/secrets/recommendation_token" "$tmp/probe.py"
(cd "$tmp" && docker cp secrets "$server:/run/" && docker cp probe.py "$server:/tmp/")
docker start "$server" >/dev/null
docker exec -i "$server" python3 -B /tmp/probe.py < "$cases"
# A failed read or a skipped refresh must not pass for a rejected selection.
docker logs "$server" > "$tmp/server.log" 2>&1
grep -Fq 'ranking_selection_rejected reason=selection_model_mismatch' "$tmp/server.log"
grep -Fq 'ranking_selection_loaded' "$tmp/server.log"
echo 'Model HTTP verification passed.'
