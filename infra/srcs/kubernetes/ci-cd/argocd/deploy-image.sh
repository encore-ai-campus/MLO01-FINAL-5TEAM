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

current=$(remote "argocd app get $app -o json")
patch=$(printf '%s' "$current" | python3 -B "$helper" patch "$app" "$image")
# A failed compare-and-swap must never lead to sync.
remote "argocd app patch $app --type json --patch '$patch' && argocd app sync $app"
