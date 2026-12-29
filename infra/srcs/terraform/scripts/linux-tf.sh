#!/usr/bin/env bash
# Called from infra.sh in the Terraform root. Keep provider sockets off DrvFS.
set -euo pipefail
stack=$1
shift
export TF_PLUGIN_CACHE_DIR="$PWD/.cache/linux-providers"
export TF_DATA_DIR="$PWD/.cache/linux-data/$stack"
export TMPDIR="$PWD/.cache/s"
root=environments/$stack
if [[ $stack =~ ^retire-(identity|oidc|storage)-[a-z0-9_]+$ ]]; then
  root=.cache/$stack
  export TF_DATA_DIR="$PWD/$root/.terraform"
fi
mkdir -p "$TF_PLUGIN_CACHE_DIR" "$TF_DATA_DIR" "$TMPDIR"
[[ ! -L $TMPDIR ]] || exit 1
args=("$PWD/.cache/linux-amd64/terraform" "-chdir=$root" "$@")
case $(stat -f -c %T "$TMPDIR") in
  9p|v9fs|drvfs)
    # Map only the invoking user. No host sudo or persistent mounts.
    exec unshare --user --map-root-user --mount --propagation private bash -ec '
      mount -t tmpfs -o size=1g,mode=700,nosuid,nodev tmpfs "$TMPDIR"
      exec setpriv --bounding-set=-all --no-new-privs "$@"
    ' linux-tf "${args[@]}" ;;
  *) exec "${args[@]}" ;;
esac
