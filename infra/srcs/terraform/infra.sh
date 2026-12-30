#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
umask 077

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
# Keep Linux binaries and provider data separate from Windows .terraform directories.
export CHECKPOINT_DISABLE=1
if [[ $(uname -s) == Linux && -x $PWD/.cache/linux-amd64/terraform ]]; then
  export PATH="$PWD/.cache/linux-amd64:$PATH"
fi
usage='bash infra.sh setup [--mode cloud|hybrid] [--identity] [--preview]
bash infra.sh up [--mode cloud|hybrid] [--preview] [--no-bastion] [--identity] [--size small]
bash infra.sh down [--mode cloud|hybrid] [--preview]
  Default: KEEP EBS, OIDC, IAM and S3. Retained EBS is billed and not automatically reattached.
bash infra.sh record-ebs [--preview]
  Save attached Cloud volume IDs locally before stopping monitoring pods. No AWS changes.
bash infra.sh down|destroy --mode ebs|cloud-all|iam|oidc|s3|all [--preview]
  ebs: recorded, detached volumes. cloud-all: this Cloud trial and its disks only.
  iam (identity): service roles, policies and IAM OIDC Provider.
  oidc: issuer CloudFront and OAC. s3 (storage): BOTH buckets including backups and versions.
  all: every managed local stack, including Hybrid and standalone stacks, plus recorded EBS.
  Preview first. Permanent deletion requires separate confirmations.
bash infra.sh verify-oidc
bash infra.sh doctor [--mode MODE] [--suggest] [--no-bastion] [--size small]
  --size small: Cloud deployment test only. Omit for normal sizes. Existing nodes are never resized by up.
  --identity: Cloud setup or up only.
bash infra.sh init|validate|plan|apply|destroy|output|inventory|render [--mode cloud|network|hybrid|bastion|storage|oidc|identity] [--oidc attach|detach]
  After destroy --mode bastion, use apply --mode bastion for an independent replacement.
  down keeps that replacement and its network. A bastion created by up belongs to that trial.'
action=${1:-help}
mode=cloud
case "$action" in
  help|-h|--help) echo "$usage"; exit 0 ;;
  verify-oidc|setup|up|down|record-ebs|inspect|doctor|init|validate|plan|apply|destroy|output|inventory|render) ;;
  *) die "$usage" ;;
esac
shift
if [[ ${1:-} == --mode ]]; then
  [[ $# -ge 2 && $1 == --mode ]] || die "$usage"
  mode=$2
  shift 2
fi
if [[ $action == doctor ]]; then
  command -v python3 >/dev/null || die 'Install python3 for doctor'
  exec python3 -B -m scripts.doctor --mode "$mode" "$@"
fi
# Serialize independent commands and trial children in this worktree.
trial_child=false
if [[ $action != validate && $(uname -s) == Linux ]]; then
  if [[ /proc/self/fd/9 -ef infra.sh ]]; then
    trial_child=true
  else
    exec 9<infra.sh
  fi
  flock -n 9 || die 'Another infrastructure operation is running'
fi
case "$action:$mode" in
  record-ebs:cloud)
    [[ $(uname -s) == Linux ]] || die 'Use WSL/Linux for EBS identification'
    exec python3 -B -m scripts.retire record-ebs "$@" ;;
  record-ebs:*) die "$usage" ;;
  down:ebs|down:cloud-all|down:iam|down:identity|down:oidc|down:s3|down:storage|down:all|\
  destroy:ebs|destroy:cloud-all|destroy:iam|destroy:identity|destroy:oidc|destroy:s3|destroy:storage|destroy:all)
    [[ $(uname -s) == Linux ]] || die 'Use WSL/Linux for teardown'
    [[ ${TF_WORKSPACE:-default} == default && -z ${TF_DATA_DIR:-} && -z ${!TF_CLI_ARGS*} ]] ||
      die 'Use default workspace and unset TF_DATA_DIR and TF_CLI_ARGS*'
    exec python3 -B -m scripts.retire "$mode" "$@" ;;
  setup:*|up:*|down:*)
    [[ $(uname -s) == Linux ]] || die 'Use WSL/Linux for trial commands'
    exec python3 -B -m scripts.trial "$action" --mode "$mode" "$@" ;;
esac
oidc=keep
if (( $# )); then
  [[ $# == 2 && $1 == --oidc && $mode == storage && ( $action == plan || $action == apply ) &&
     ( $2 == attach || $2 == detach ) ]] || die "$usage"
  oidc=$2
fi
# Never accept an arbitrary distribution ARN from the shell.
unset TF_VAR_oidc_binding TF_VAR_oidc_context TF_VAR_pgbackrest_bucket
case "$mode" in
  network|cloud|hybrid|bastion|storage|oidc|identity) ;;
  *) die "$usage" ;;
esac
case "$action:$mode" in
  inventory:cloud|inventory:hybrid|render:cloud) ;;
  render:*|inventory:*) die "Unsupported operation: $action $mode" ;;
esac
[[ ${TF_WORKSPACE:-default} == default ]] || die 'Only the default workspace is supported'
[[ -z ${TF_DATA_DIR:-} && -z ${!TF_CLI_ARGS*} ]] || die 'Unset TF_DATA_DIR and TF_CLI_ARGS*'
export TF_WORKSPACE=default
export TF_VAR_region=ap-northeast-2
for file in environments/"$mode"/{terraform.tfvars,terraform.tfvars.json,*.auto.tfvars,*.auto.tfvars.json}; do
  [[ ! -f $file ]] || die "Use .env to prevent local tfvars overriding the selected account or data bucket"
done
tf() {
  local stack=$1
  shift
  if [[ $(uname -s) == Linux && -x $PWD/.cache/linux-amd64/terraform ]]; then
    bash scripts/linux-tf.sh "$stack" "$@"
  else
    terraform "-chdir=environments/$stack" "$@"
  fi
}
if [[ $action == validate ]]; then
  tf "$mode" init -backend=false -input=false
  tf "$mode" validate
  exit
fi

account=${TF_VAR_account_id:?Set TF_VAR_account_id}
[[ $account =~ ^[0-9]{12}$ ]] || die 'Expected a 12 digit AWS account'
profile=${AWS_PROFILE:?Set AWS_PROFILE}
caller=$(aws --profile "$profile" --region "$TF_VAR_region" sts get-caller-identity --query Account --output text --no-cli-pager)
[[ $caller == "$account" ]] || die 'AWS account mismatch. Local state untouched.'
if [[ $mode == storage ]]; then
  export TF_VAR_bucket_name=${TF_VAR_data_bucket:?Set TF_VAR_data_bucket}
fi

# Backend paths are fixed relative to environments/<stack> in settings.tf.
initialize() {
  local stack=$1
  local -a flags=()
  case "$action" in
    init|plan|apply) flags+=(--create) ;;
  esac
  python3 -B -m scripts.local_state "$account" "$stack" "${flags[@]}"
  tf "$stack" init -input=false -lockfile=readonly
}

# Root outputs with null values are absent in Terraform JSON, including pre-OAC states.
storage_binding() {
  local outputs
  outputs=$(tf storage output -json) || die 'Cannot read storage outputs'
  [[ $outputs == *'{'* && $outputs == *'}'* ]] || die 'Invalid storage outputs'
  if [[ $outputs =~ \"oidc_binding\"[[:space:]]*: ]]; then
    tf storage output -json oidc_binding || die 'Cannot read OIDC binding'
  else
    echo null
  fi
}

# Terraform locks one file. Also check consumers of the shared network or issuer.
guard_dependents() {
  python3 -B -m scripts.local_state "$account" "$mode" --guard "$@"
}

verify_issuer() {
  initialize oidc
  initialize storage
  TF_VAR_oidc_context=$(tf oidc output -json oidc) || die 'Run Cloud setup first'
  export TF_VAR_oidc_context
  local binding
  binding=$(storage_binding)
  OIDC_BINDING="$binding" python3 -B scripts/verify_oidc.py
}
if [[ $action == verify-oidc ]]; then
  verify_issuer
  exit
fi
echo "Account $account | $TF_VAR_region | $mode | $action" >&2
initialize "$mode" >&2
case "$action" in
  init) exit 0 ;;
  inspect)
    resources=$(tf "$mode" state list)
    if [[ -n $resources ]]; then tf "$mode" output -json; else echo null; fi
    exit ;;
  output) tf "$mode" output -json; exit ;;
  render) tf cloud output -json | python3 -B -m scripts.render; exit ;;
  inventory)
    initialize bastion >&2
    jump=$(tf bastion output -json bastion)
    if [[ $mode == cloud ]]; then
      tf cloud output -json | python3 -B scripts/inventory.py cloud "$jump" --outputs
    else
      tf hybrid output -json instances | python3 -B scripts/inventory.py hybrid "$jump"
    fi
    exit ;;
esac
case "$mode" in
  storage)
    if [[ $oidc == keep ]]; then
      TF_VAR_oidc_binding=$(storage_binding)
    else
      managed=$(tf storage output -raw data_bucket) || die 'Apply managed storage first. Never take over an external bucket.'
      [[ $managed == "$TF_VAR_bucket_name" ]] || die 'Storage state belongs to a different bucket'
      if [[ $oidc == attach ]]; then
        initialize oidc
        TF_VAR_oidc_binding=$(tf oidc output -json oidc) || die 'Apply oidc with the managed bucket first'
        [[ $TF_VAR_oidc_binding == *'"distribution_arn"'* ]] || die 'Missing dedicated OIDC origin'
      else
        guard_dependents identity
        TF_VAR_oidc_binding=null
      fi
    fi
    export TF_VAR_oidc_binding ;;
  oidc)
    initialize storage
    managed=$(tf storage output -raw data_bucket) || die 'Apply managed storage first'
    [[ $managed == "${TF_VAR_data_bucket:?Set TF_VAR_data_bucket}" ]] || die 'Storage bucket mismatch' ;;
  identity)
    : "${TF_VAR_identity_services:?Select identity services in .env}"
    : "${TF_VAR_identity_scope:?Supply approved identity scope in .env}"
    verify_issuer ;;
  cloud|hybrid|bastion)
    if [[ $action == plan || $action == apply ]]; then
      python3 -B -m scripts.power "$mode" "$account"
    fi
    if [[ $mode == cloud && $action != destroy ]]; then
      if [[ -f states/storage/terraform.tfstate ]]; then
        initialize storage
        TF_VAR_pgbackrest_bucket=$(tf storage output -json pgbackrest | python3 -B -m scripts.pgbackrest "$TF_VAR_region") ||
          die 'Check pgBackRest storage. Run Cloud setup before attaching the PostgreSQL profile.'
        export TF_VAR_pgbackrest_bucket
      else
        echo 'Standalone Cloud without managed storage: pgBackRest profile disabled.' >&2
      fi
    fi
    initialize network
    TF_VAR_network=$(tf network output -json network) || die 'Apply network first'
    [[ -n $TF_VAR_network && $TF_VAR_network != null ]] || die 'Missing network outputs'
    export TF_VAR_network ;;
esac
bastion_owner=
if [[ $action == destroy ]]; then
  case "$mode" in
    network) guard_dependents cloud hybrid bastion ;;
    bastion)
      # Trial.change already updates its own record for an integrated down.
      if [[ $trial_child == false ]]; then
        bastion_owner=$(python3 -B -m scripts.local_state "$account" bastion --check-bastion-destroy)
      fi ;;
  esac
  printf 'Destroy %s and KEEP EBS. Type %s to review the destroy plan: ' "$mode" "$mode" >&2
  read -r confirmation || die 'Cancelled'
  [[ $confirmation == "$mode" ]] || die 'Cancelled'
  case "$mode" in
    cloud|hybrid|bastion) python3 -B -m scripts.local_state "$account" "$mode" --retain-ebs ;;
  esac
fi
# Terraform displays the actual diff and asks for its own approval.
tf "$mode" "$action" -lock-timeout=60s
if [[ -n $bastion_owner ]]; then
  python3 -B -m scripts.local_state "$account" bastion --release-bastion "$bastion_owner"
fi
if [[ $trial_child == false && $mode == bastion && $action == apply ]]; then
  echo 'Refresh ProxyJump for each active mode with bash infra.sh inventory --mode cloud or --mode hybrid.' >&2
fi
