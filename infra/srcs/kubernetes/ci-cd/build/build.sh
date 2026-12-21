#!/bin/sh
# The Jenkins Docker sidecars only need a POSIX shell and Docker Buildx.
set -eu

usage() {
    echo 'usage: sh build.sh print|build FULL_GIT_SHA PIPELINE [PIPELINE ...]' >&2
    exit 2
}

[ "$#" -ge 3 ] || usage
case "$1" in
    print) mode=--print ;;
    build) mode=--load ;;
    *) usage ;;
esac
CI_REVISION=$2
[ "${#CI_REVISION}" -eq 40 ] || usage
case "$CI_REVISION" in *[!0-9a-f]*) usage ;; esac
export CI_REVISION
shift 2
for job do
    case "$job" in
        frontend|backend|conversion-worker|ml|airflow|airflow-task|redis-consumer|spark|day-close|spark-decision|mlflow) ;;
        *) usage ;;
    esac
done

cd "$(dirname "$0")/../../../../.."
exec docker buildx bake --file infra/srcs/kubernetes/ci-cd/build/docker-bake.hcl "$mode" "$@"
