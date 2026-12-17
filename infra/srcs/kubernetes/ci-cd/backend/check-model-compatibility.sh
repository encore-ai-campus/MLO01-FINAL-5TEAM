#!/bin/sh
# Both IDs must already exist on this agent. Never mount the checkout into either image.
set -eu
image_id() {
    ref=$1
    case "$ref" in
        seonghyeonjo2/final-project:*@sha256:*) ref="seonghyeonjo2/final-project@${ref##*@}" ;;
    esac
    docker image inspect --format '{{.Id}}' "$ref"
}
api=$(image_id "$1")
ml=$(image_id "$2")
shift 2
if [ "$#" -gt 1 ] || { [ "$#" = 1 ] && [ "$1" != --http ]; }; then exit 2; fi
here=$(dirname "$0")
test -s "$here/make_model_case.py"
test -s "$here/verify_model_case.py"
verifier=$(cat "$here/verify_model_case.py")
case_file=$(mktemp)
trap 'rm -f -- "$case_file"' EXIT
run() {
    id=$1
    shift
    docker run --pull never --rm -i --network none --entrypoint python3 \
        -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e AWS_EC2_METADATA_DISABLED=true \
        "$id" -B "$@"
}
printf 'Compatibility: API %s, ML %s\n' "$api" "$ml"
run "$ml" - "$@" < "$here/make_model_case.py" > "$case_file"
test -s "$case_file"
run "$api" -c "$verifier" < "$case_file"
if [ "$#" = 1 ]; then
    test -s "$here/check-model-http.sh"
    sh "$here/check-model-http.sh" "$api" "$case_file"
fi
