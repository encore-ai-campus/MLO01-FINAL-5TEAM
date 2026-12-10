#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    echo 'Usage: deploy-image.sh <frontend|backend> <image>' >&2
    exit 2
fi

case "$1" in
    frontend) prefix=web ;;
    backend) prefix=api ;;
    *) echo "Unknown Argo CD application: $1" >&2; exit 2 ;;
esac

case "$2" in
    "seonghyeonjo2/final-project:$prefix-sha-"[a-f0-9][a-f0-9][a-f0-9][a-f0-9][a-f0-9][a-f0-9][a-f0-9]) ;;
    *) echo "Unexpected image for $1." >&2; exit 2 ;;
esac

ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
    -o IdentitiesOnly=yes -o ForwardAgent=no -o "UserKnownHostsFile=$ARGO_SSH_HOST_KEYS" \
    -i "$ARGO_SSH_KEY" "$ARGO_SSH_USER@192.168.0.228" \
    "argocd app set $1 --kustomize-image $2 && argocd app sync $1"
