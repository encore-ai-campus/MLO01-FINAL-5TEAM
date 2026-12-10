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

if [ "$1" = airflow ]; then
    patch=$(printf '%s' \
        '{"spec":{"source":{"kustomize":{"patches":[{"target":{"kind":"ConfigMap","name":"airflow-worker-release"},"patch":"[{\"op\":\"replace\",\"path\":\"/data/image\",\"value\":\"' \
        "$2" \
        '\"},{\"op\":\"replace\",\"path\":\"/data/gitCommit\",\"value\":\"' \
        "$commit" \
        '\"}]"}]}}}}')
    update="argocd app patch airflow --type merge --patch '$patch'"
else
    update="argocd app set $1 --kustomize-image $2"
fi

ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes \
    -o IdentitiesOnly=yes -o ForwardAgent=no -o "UserKnownHostsFile=$ARGO_SSH_HOST_KEYS" \
    -i "$ARGO_SSH_KEY" "$ARGO_SSH_USER@192.168.0.228" \
    "$update && argocd app sync $1"
