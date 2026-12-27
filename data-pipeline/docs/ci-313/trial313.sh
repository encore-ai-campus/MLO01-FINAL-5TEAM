#!/usr/bin/env bash
# Install only inside a disposable local repository. No network publish/deploy commands.
set -euo pipefail
here=$(pwd)
base=$1
evidence=$(mktemp -d "$here/../gate-XXXXXX")
echo "$evidence"
repo=$(mktemp -d)
tar -xf "$base" -C "$repo"
cd "$repo"
git init -qb dev
git config user.name fixture
git config user.email fixture@example.invalid
git add -f .
git commit -qm baseline
cp "$here/data-pipeline/tests/ci_commit_gate.py" data-pipeline/tests/
export EVIDENCE="$evidence"
cat > .git/hooks/post-commit <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE
sha=$(git rev-parse HEAD)
base=$(git rev-parse HEAD^)
dst="$EVIDENCE/$sha"
mkdir "$dst"
d=infra/srcs/kubernetes/ci-cd/dispatcher
python "$d/ci.py" plan --base "$base" --head "$sha" > "$dst/plan.log"
mv .ci-results "$dst/plan"
cat "$dst/plan/builds"
test -s "$dst/plan/builds"
if python data-pipeline/tests/ci_commit_gate.py --base "$base" --head "$sha" --out "$dst/check"; then
    printf '%s\n' CHECK_PASS BUILD_STUB PUBLISH_STUB DEPLOY_STUB > "$dst/stages"
else
    printf '%s\n' CHECK_FAIL BUILD_SKIPPED PUBLISH_SKIPPED DEPLOY_SKIPPED > "$dst/stages"
fi
cat "$dst/stages"
HOOK
chmod +x .git/hooks/post-commit
f=data-pipeline/data06/delta_paths.py
echo '# Isolated CI regression fixture' >> "$f"
git add -f "$f" data-pipeline/tests/ci_commit_gate.py
git commit -qm good
good=$(git rev-parse HEAD)
sed -i 's/else root \/ name$/else root \/ "wrong-table"/' "$f"
git commit -qam broken
bad=$(git rev-parse HEAD)
git restore --source="$good" -- "$f"
git commit -qam fixed
fixed=$(git rev-parse HEAD)
printf 'good %s\nbad %s\nfixed %s\n' "$good" "$bad" "$fixed" > "$evidence/revisions"
grep -q DEPLOY_STUB "$evidence/$good/stages"
grep -q PUBLISH_SKIPPED "$evidence/$bad/stages"
grep -q DEPLOY_SKIPPED "$evidence/$bad/stages"
grep -q test_local_path_remains_a_path "$evidence/$bad/check/$bad.log"
grep -q DEPLOY_STUB "$evidence/$fixed/stages"
if python data-pipeline/tests/ci_commit_gate.py --base "$good" --head "$fixed" --out "$evidence/batch"; then exit 1; fi
python - "$evidence/batch/result.json" "$bad" "$fixed" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert [(i['sha'],i['passed']) for i in d['commits']]==[(sys.argv[2],False),(sys.argv[3],True)] and not d['passed']
print('PASS')
PY
