#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p .cache
tmp=$(mktemp -d .cache/test.XXXXXX)
tmp=$(cd "$tmp" && pwd)
cleanup() {
  rm -f "$tmp/scripts/power.py" "$tmp/scripts/pgbackrest.py" "$tmp/states/storage/terraform.tfstate" "$tmp/environments/storage/pgbackrest.json"
  rmdir "$tmp/environments/storage" "$tmp/environments"
  rm -f "$tmp/infra.sh" "$tmp/aws" "$tmp/terraform" "$tmp/log" "$tmp/scripts/verify_oidc.py" "$tmp/scripts/local_state.py"
  rm -f "$tmp/states/account_id" "$tmp/states/cloud/.terraform.tfstate.lock.info" "$tmp/states/"{cloud,identity}/terraform.tfstate
  rmdir "$tmp/scripts" "$tmp/states/"{bastion,cloud,hybrid,network,storage,oidc,identity} "$tmp/states" "$tmp"
}
trap cleanup EXIT
export PATH="$tmp:$PATH" AWS_PROFILE=fixture TF_VAR_account_id=123456789012 LOG="$tmp/log"
unset TF_VAR_data_bucket
cat > "$tmp/terraform" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$LOG"
case "$2" in
  output)
    [[ ${MISSING:-0} == 0 ]] || exit 1
    case "$1:$3:${4:-}" in
      *storage:-raw:data_bucket) echo fixture-shop ;;
      *storage:-json:pgbackrest)
        printf '{"bucket":"%s","region":"ap-northeast-2"}\n' "${BACKUP_NAME:-team5-shop-cloud-pgbackrest}" ;;
      *storage:-json:)
        if [[ ${BOUND:-0} == 1 ]]; then echo '{"oidc_binding":{"value":{}}}'; else echo '{}'; fi ;;
      *storage:-json:oidc_binding|*oidc:-json:oidc)
        echo '{"bucket":"fixture-shop","distribution_arn":"arn:aws:cloudfront::123456789012:distribution/E123ABC"}' ;;
      *) echo vpc-test ;;
    esac ;;
  plan|apply)
    if [[ $1 == *cloud || $1 == *hybrid ]]; then echo "$1 backup=${TF_VAR_pgbackrest_bucket:-unset}" >> "$LOG"; fi
    if [[ $1 == *storage ]]; then echo "binding=${TF_VAR_oidc_binding:-unset}" >> "$LOG"; fi ;;
  state) echo module.nodes.aws_instance.host ;;
esac
EOF
cat > "$tmp/aws" <<'EOF'
#!/usr/bin/env bash
[[ "$*" == *"sts get-caller-identity"* ]] || exit 90
echo "${CALLER:-123456789012}"
EOF
chmod +x "$tmp/terraform" "$tmp/aws"
[[ $(command -v terraform) == "$tmp/terraform" && $(command -v aws) == "$tmp/aws" ]] || exit 1
# No installed Terraform or real backend in the fixture directory.
cp infra.sh "$tmp/infra.sh"
mkdir "$tmp/scripts"
cp scripts/local_state.py scripts/power.py "$tmp/scripts/"
cp scripts/pgbackrest.py "$tmp/scripts/"
mkdir -p "$tmp/environments/storage"
cp environments/storage/pgbackrest.json "$tmp/environments/storage/"
mkdir -p "$tmp/states/"{bastion,cloud,hybrid,network,storage,oidc,identity}
managed='{"version":4,"resources":[{"mode":"managed","instances":[{}]}]}'
empty='{"version":4,"resources":[]}'
echo 'import os; assert os.environ["OIDC_BINDING"] != "null"' > "$tmp/scripts/verify_oidc.py"
run() { bash "$tmp/infra.sh" "$@"; }
if CALLER=000000000000 run plan; then exit 1; fi
[[ ! -f "$tmp/states/account_id" ]]
run plan
[[ $(cat "$tmp/states/account_id") == "$TF_VAR_account_id" ]]
grep -q 'environments/cloud plan' "$LOG"
for target in hybrid cloud bastion network oidc identity; do
  run init --mode "$target"
  grep -q "environments/$target init -input=false" "$LOG"
done
run apply --mode hybrid
grep -q 'environments/hybrid apply' "$LOG"
run destroy --mode bastion <<< bastion
grep -q 'environments/bastion destroy' "$LOG"
echo "$managed" > "$tmp/states/cloud/terraform.tfstate"
if run destroy --mode network <<< network; then exit 1; fi
echo '{' > "$tmp/states/cloud/terraform.tfstate"
if run destroy --mode network <<< network; then exit 1; fi
echo "$empty" > "$tmp/states/cloud/terraform.tfstate"
touch "$tmp/states/cloud/.terraform.tfstate.lock.info"
if run destroy --mode network <<< network; then exit 1; fi
rm -f "$tmp/states/cloud/.terraform.tfstate.lock.info"
if run destroy --mode storage <<< storage; then exit 1; fi
if TF_CLI_ARGS_apply=-auto-approve run apply; then exit 1; fi
if run destroy <<< hybrid; then exit 1; fi
if run apply --mode typo; then exit 1; fi
if MISSING=1 run apply; then exit 1; fi
! grep -Eq 'environments/(network destroy|cloud (destroy|apply))' "$LOG" || exit 1
run destroy --mode network <<< network
grep -q 'environments/network destroy' "$LOG"
echo "$managed" > "$tmp/states/identity/terraform.tfstate"
run destroy <<< cloud
unset TF_VAR_identity_scope TF_VAR_identity_services
if run plan --mode identity; then exit 1; fi
export TF_VAR_identity_services='["mlflow-artifact"]' TF_VAR_identity_scope='{"run":"fixture","trial":"fixture"}'
if MISSING=1 run plan --mode identity; then exit 1; fi
if run plan --mode identity 2>/dev/null; then exit 1; fi
BOUND=1 run plan --mode identity
grep -q 'environments/oidc output -json oidc' "$LOG"
grep -q 'environments/identity plan' "$LOG"
if run destroy --mode identity <<< identity; then exit 1; fi
if run destroy --mode oidc <<< oidc; then exit 1; fi
if run plan --mode cloud --oidc attach; then exit 1; fi
export TF_VAR_data_bucket=fixture-shop
if TF_VAR_data_bucket=other-shop run plan --mode storage --oidc attach; then exit 1; fi
if MISSING=1 run plan --mode storage --oidc attach; then exit 1; fi
TF_VAR_oidc_binding=forged run plan --mode storage
[[ $(tail -1 "$LOG") == binding=null ]]
run plan --mode storage --oidc attach
[[ $(tail -1 "$LOG") == *distribution/E123ABC* ]]
BOUND=1 run apply --mode storage
[[ $(tail -1 "$LOG") == *distribution/E123ABC* ]]
echo "$managed" > "$tmp/states/storage/terraform.tfstate"
TF_VAR_pgbackrest_bucket=forged run plan --mode cloud
[[ $(tail -1 "$LOG") == *"cloud backup=team5-shop-cloud-pgbackrest" ]]
if BACKUP_NAME=unmanaged run plan --mode cloud; then exit 1; fi
TF_VAR_pgbackrest_bucket=forged run plan --mode hybrid
[[ $(tail -1 "$LOG") == *"hybrid backup=unset" ]]
BOUND=1 run destroy <<< cloud
if run plan --mode storage --oidc detach; then exit 1; fi
echo "$empty" > "$tmp/states/identity/terraform.tfstate"
run plan --mode storage --oidc detach
[[ $(tail -1 "$LOG") == binding=null ]]
run destroy <<< cloud
grep -q 'environments/cloud destroy' "$LOG"
if grep -Eq 'auto-approve|backend-config=' "$LOG"; then exit 1; fi
echo 'CLI checks passed'
