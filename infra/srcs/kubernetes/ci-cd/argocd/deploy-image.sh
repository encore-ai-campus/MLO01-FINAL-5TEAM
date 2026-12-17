#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    echo 'Usage: deploy-image.sh <frontend|backend|airflow> <image>' >&2
    exit 2
fi

case "$1" in
    frontend) prefix=web ;;
    backend) prefix=api ;;
    airflow) prefix=ml-train ;;
    *) echo "Unknown Argo CD application: $1" >&2; exit 2 ;;
esac

image_prefix="seonghyeonjo2/final-project:$prefix-sha-"
commit=${2#"$image_prefix"}
case "$commit" in
    ''|*[!a-f0-9]*) echo "Unexpected image for $1." >&2; exit 2 ;;
esac
commit_length=7
if [ "$1" = airflow ]; then
    commit_length=40
fi
if [ "$2" != "$image_prefix$commit" ] || [ "${#commit}" -ne "$commit_length" ]; then
    echo "Unexpected image for $1." >&2
    exit 2
fi

remote() {
    ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
        -o IdentitiesOnly=yes -o ForwardAgent=no -o "UserKnownHostsFile=$ARGO_SSH_HOST_KEYS" \
        -i "$ARGO_SSH_KEY" "$ARGO_SSH_USER@192.168.0.228" "$1"
}

if [ "$1" = airflow ]; then
    current=$(remote "argocd app get airflow -o json")
    patch=$(printf '%s' "$current" | python3 "$(dirname "$0")/airflow_release.py" "$2")
    # A failed compare-and-swap must never lead to sync.
    remote "argocd app patch airflow --type json --patch '$patch' && argocd app sync airflow"
else
    remote "argocd app set $1 --kustomize-image $2 && argocd app sync $1"
fi
