#!/bin/sh
set -eu

here=$(dirname "$0")
helper=$here/image_release.py
guard=$here/retraining_guard.py
probe='timeout 30s kubectl -n default exec -i deployment/airflow -c scheduler -- python -B -'

remote() {
    ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
        -o IdentitiesOnly=yes -o ForwardAgent=no -o "UserKnownHostsFile=$ARGO_SSH_HOST_KEYS" \
        -i "$ARGO_SSH_KEY" "$ARGO_SSH_USER@192.168.0.228" "$1"
}

wait_idle() {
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
}

# Fixed names only. Probes run in the existing worker and return no credential values.
stream_target() {
    resources=
    case "$app" in
        spark|spark-nov-full) writer=spark-decision; container=driver ;;
        delta) writer=delta-loader; container=driver ;;
        feedback-bronze-1216) writer=feedback-bronze-1216; container=feedback ;;
        redis-consumer) writer=redis-consumer; container=redis-consumer
            resources='--resource apps:Deployment:redis-recovery-watcher' ;;
        *) return 1 ;;
    esac
    resources="--resource apps:Deployment:$writer $resources"
}

stream_check() {
    [ "${CD_STREAM_ENABLED:-false}" = true ] || exit 2
    remote "argocd app manifests $app --revision $revision" > "$work/rendered"
    remote "kubectl -n default get deployment $writer -o json" > "$work/live"
    remote "timeout 90s kubectl -n default exec -i deployment/$writer -c $container -- python3 -B - $app" \
        < "$here/stream_probe.py" > "$work/probe"
    remote "kubectl -n default get configmap pipeline-config redis-consumer-run nov-full-20261212-run delta-storage --ignore-not-found -o json" > "$work/maps"
    remote "kubectl -n default get jobs -o json" > "$work/jobs"
    python3 -B "$here/stream_guard.py" "$work" "$app" "$writer" "$1"
}

sync_stream() {
    [ "$patch" != '[]' ] || exit 2
    remote "argocd app patch $app --type json --patch '$patch'"
    # An override is not a rollout. Automatic sync must remain disabled.
    stream_check ready
    case "$app" in spark|spark-nov-full|delta) checkpoint pre-sync ;; esac
    remote "argocd app sync $app --revision $revision $resources --timeout 300 && argocd app wait $app --operation --sync --health --timeout 300"
    stream_check after
}

sync_app() {
    apply=$sync
    if [ "$patch" != '[]' ]; then
        apply="argocd app patch $app --type json --patch '$patch' && $sync"
    fi
    if [ "$app" != airflow ]; then
        remote "$apply"
        return
    fi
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
}

if [ "$#" = 2 ] && [ "$1" = --release ]; then
    [ "${CD_APPLY_ENABLED:-false}" = true ] || { echo 'CD is disabled.' >&2; exit 2; }
    candidate=$2
    if [ -z "${CD_RECORD:-}" ]; then
        exec python3 -B "$here/rollout.py" "$candidate"
    fi
    [ "${CD_GITOPS_ENABLED:-false}" != true ] || { echo 'Direct sync disabled for GitOps.' >&2; exit 2; }
    checkpoint() { python3 -B "$here/rollout.py" "$1" "$app" "$work"; }
    release() { python3 -B "$here/release.py" "$candidate" --action "$@"; }
    queue=$(release queue)
    # Only the validated commit and fixed Application names can reach the remote command.
    set -- $queue
    revision=$1
    shift
    if [ "$#" = 0 ]; then echo 'No eligible application in this candidate.'; exit 0; fi
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    release plan > "$work/stream-plan"
    for app in "$@"; do
        if [ "$app" = airflow ]; then wait_idle; fi
    done
    # A single invalid Application must stop the entire batch before its first write.
    for app in "$@"; do
        remote "argocd app get $app --refresh -o json" > "$work/$app.json"
        release patch --app "$app" < "$work/$app.json" > "$work/$app.patch"
        if stream_target; then stream_check before; fi
        if [ "$app" = airflow ]; then
            remote "timeout 30s kubectl -n default get configmap airflow-worker-release -o json" > "$work/worker.json"
            image=$(release worker --app "$app" --worker-file "$work/worker.json" < "$work/$app.json")
        fi
        checkpoint save
    done
    # Pause workers before replacing the web or API services that they may call.
    for app in "$@"; do
        case "$app" in cart-worker|conversion-request-worker) checkpoint drain ;; esac
    done
    for app in "$@"; do
        checkpoint start
        echo "Sync $app at $revision"
        patch=$(cat "$work/$app.patch")
        sync="argocd app sync $app --revision $revision --timeout 300 && argocd app wait $app --operation --sync --health --timeout 300"
        if stream_target; then
            sync_stream
        else
            sync_app
        fi
        remote "argocd app get $app --refresh -o json" > "$work/$app.after"
        release verify --app "$app" < "$work/$app.after"
        checkpoint check
        echo "Verified $app Synced / Healthy at $revision"
    done
    exit 0
fi

# Original single-image interface, including explicit rollback to a known good digest.
[ "${CD_GITOPS_ENABLED:-false}" != true ] || { echo 'Direct sync disabled for GitOps.' >&2; exit 2; }
if [ "$#" -ne 2 ] && [ "$#" -ne 3 ]; then
    echo 'Usage: deploy-image.sh --release candidate.json | <frontend|backend|airflow> (<image@sha256:...> | --candidate <candidate.json>)' >&2
    exit 2
fi
image=$(python3 -B "$helper" resolve "$@") || exit 2
app=$1
if [ "$app" = airflow ]; then wait_idle; fi
current=$(remote "argocd app get $app -o json")
patch=$(printf '%s' "$current" | python3 -B "$helper" patch "$app" "$image")
sync="argocd app sync $app"
sync_app
