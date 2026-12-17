#!/bin/sh
set -eu

if [ "$#" -ne 2 ] && [ "$#" -ne 3 ]; then
    echo 'Usage: deploy-image.sh <frontend|backend|airflow> (<image@sha256:...> | --candidate <candidate.json>)' >&2
    exit 2
fi

# Resolve and validate before opening SSH. Never look up a digest by mutable tag.
helper=$(dirname "$0")/image_release.py
image=$(python3 -B "$helper" resolve "$@") || exit 2
app=$1

remote() {
    ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
        -o IdentitiesOnly=yes -o ForwardAgent=no -o "UserKnownHostsFile=$ARGO_SSH_HOST_KEYS" \
        -i "$ARGO_SSH_KEY" "$ARGO_SSH_USER@192.168.0.228" "$1"
}

# The scheduler already has the metadata connection. Keep its credentials there.
if [ "$app" = airflow ]; then
    guard=$(dirname "$0")/retraining_guard.py
    probe='timeout 30s kubectl -n default exec -i deployment/airflow -c scheduler -- python -B -'
    # Bound the wait and keep the original pinned candidate. Never retry a failed write.
    retries=${ML_RELEASE_RETRIES:-60}
    case "$retries" in
        ''|*[!0-9]*|????*|0?*) echo 'Expected ML_RELEASE_RETRIES between 0 and 999' >&2; exit 2 ;;
    esac
    while :; do
        state=$(remote "$probe" < "$guard") || exit 1
        case "$state" in
            IDLE) break ;;
            BUSY)
                echo 'ML release deferred: common_model_retraining or its trigger is active' >&2
                [ "$retries" -gt 0 ] || exit 75
                retries=$((retries - 1))
                sleep 30 ;;
            *) echo 'Unknown Airflow state, refusing ML release' >&2; exit 1 ;;
        esac
    done
fi

# Read after the wait so that the CAS does not use a stale resourceVersion.
current=$(remote "argocd app get $app -o json")
patch=$(printf '%s' "$current" | python3 -B "$helper" patch "$app" "$image")
# A failed compare-and-swap must never lead to sync.
apply="argocd app patch $app --type json --patch '$patch' && argocd app sync $app"
if [ "$app" = airflow ]; then
    # Keep the release gate closed until the scheduler actually reads both
    # values. On an uncertain write, do not automatically reopen admission.
    remote "set -eu
exec 9>>\"\$HOME/.team5-ml-release.lock\"
flock -n -E 75 9
program=\$(cat)
state=\$(printf '%s\\n' \"\$program\" | $probe begin '$image')
case \"\$state\" in
    IDLE) ;;
    BUSY) echo 'Training started during release, retry the same candidate' >&2; exit 75 ;;
    *) echo 'Unknown Airflow state, refusing ML release' >&2; exit 1 ;;
esac
$apply || { rc=\$?; echo 'ML sync failed, verify the shared release gate before recovery' >&2; exit \$rc; }
ready=\$(printf '%s\\n' \"\$program\" | timeout 210s kubectl -n default exec -i deployment/airflow -c scheduler -- python -B - finish '$image')
[ \"\$ready\" = READY ]" < "$guard"
else
    remote "$apply"
fi
