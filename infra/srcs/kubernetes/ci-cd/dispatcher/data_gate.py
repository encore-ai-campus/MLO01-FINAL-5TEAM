"""Run #313 on the read-only plan agent. Save only completed, archived batches on the CI writer."""
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

from success import COMMIT, OUT, ROOT, require, require_mount

REPORTS = OUT / 'data-commits'
STATE = ROOT / 'data-tested.json'
GATE = 'data-pipeline/tests/ci_commit_gate.py'


def base_for(path):
    if os.path.lexists(path):
        require(path.is_file() and not path.is_symlink(), 'Invalid data checkpoint file')
        record = json.loads(path.read_bytes())
        require(type(record.get('build')) is int and record['build'] > 0
                and type(record.get('passed')) is bool, 'Incomplete data checkpoint')
        base = record.get('head')
    else:
        base = os.environ.get('CI_DATA_INITIAL_BASE') or os.environ.get('CI_BASE')
    require(isinstance(base, str) and COMMIT.fullmatch(base), 'Set a full CI_DATA_INITIAL_BASE for first use')
    return base


def revisions(base, head):
    def git(*args):
        return subprocess.check_output(['git', *args], text=True).strip()

    require(COMMIT.fullmatch(head) and git('rev-parse', 'HEAD') == head, 'Unexpected CI checkout')
    require(git('rev-parse', '--is-shallow-repository') == 'false', 'Full dev history required')
    require(git('merge-base', base, head) == base, 'Data checkpoint is not an ancestor')
    if base == head:
        return [head]  # Explicit retry of the latest revision after a failed batch.
    return git('rev-list', '--reverse', '--topo-order', base + '..' + head).splitlines()


def require_runners(commits):
    # Older side branches can predate data_checks.py even after a recent successful dev build.
    runner = 'infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py'
    requests = ''.join(f'{sha}:{runner}\n' for sha in commits)
    types = subprocess.check_output(['git', 'cat-file', '--batch-check=%(objecttype)'],
                                    text=True, input=requests).splitlines()
    missing = [sha for sha, kind in zip(commits, types, strict=True) if kind != 'blob']
    require(not missing, f'Missing {runner} in {len(missing)} commits: {missing[:10]}. '
            'Review history and the initial CI_DATA_INITIAL_BASE. Checkpoint unchanged.')


def verify_log(row, folder):
    path = folder / (row['sha'] + '.log')
    require(path.is_file() and not path.is_symlink(), 'Missing data test log')
    text = path.read_text(encoding='utf8', errors='replace').rstrip()
    count = re.search(r'^Ran ([1-9]\d*) tests? in ', text, re.M)
    require(count and int(count[1]) == row['tests'], 'Incomplete or empty data test run')
    if row['passed']:
        require(row['exit_code'] == 0 and text.endswith('\nOK'), 'Inconsistent data success')
    else:
        # Historical offline runners append this SystemExit message after unittest's summary.
        summary = text.removesuffix('\nIncomplete data pipeline tests: offline')
        require(row['exit_code'] == 1 and re.search(r'\nFAILED \((?:errors|failures)=[1-9]\d*.*\)$', summary)
                and 'unittest.loader._FailedTest' not in text, 'Data runner did not complete')


def validate(batch, expected, folder, status):
    rows = batch['commits']
    require(expected and [row['sha'] for row in rows] == expected, 'Missing or reordered data revisions')
    for row in rows:
        require(type(row['passed']) is bool, 'Invalid test result')
        verify_log(row, folder)
    passed = all(row['passed'] for row in rows)
    require(batch['passed'] is passed and status == int(not passed), 'Inconsistent data gate exit status')
    return passed


def receipt(path, base, passed):
    require(base_for(path) == base, 'Changed data checkpoint')
    return dict(head=os.environ['CI_REVISION'], build=int(os.environ['BUILD_NUMBER']),
                base=base, passed=passed)


def reuse_receipt(path, head):
    # A configured initial base is not proof of a successful test.
    if not path.exists() or base_for(path) != head:
        return None
    previous = json.loads(path.read_bytes())
    if previous['head'] != head or previous['passed'] is not True:
        return None
    source = previous.get('tested_build', previous['build'])
    require(type(source) is int and 0 < source <= previous['build']
            and isinstance(previous.get('base'), str) and COMMIT.fullmatch(previous['base']), 'Invalid data test source')
    return dict(receipt(path, head, True), reused_from=previous['build'], tested_build=source)


def record_reuse(head):
    record = reuse_receipt(STATE, head)
    if record is None:
        return False
    require(record['build'] > record['reused_from'], 'Stale data receipt')
    REPORTS.mkdir(parents=True, exist_ok=False)
    # Never fabricate a fresh per-commit run or copy an earlier test count.
    summary = dict(record, commits=[], mode='reuse')
    (REPORTS / 'result.json').write_text(json.dumps(summary), encoding='utf8')
    (REPORTS / 'checked.json').write_text(json.dumps(record), encoding='utf8')
    print('Data tests already passed at', head, 'in CI build', record['tested_build'], flush=True)
    return True


def save(path, record):
    # The plan mount stays read-only. Serialize writers and reject delayed or replayed receipts.
    with (path.parent / '.data-tested.lock').open('a') as lock:
        if os.name == 'posix':
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        expected = (reuse_receipt(path, os.environ['CI_REVISION']) if 'reused_from' in record
                    else receipt(path, record['base'], record['passed']))
        require(COMMIT.fullmatch(record['head']) and type(record['passed']) is bool
                and record == expected, 'Wrong data receipt')
        previous = json.loads(path.read_bytes())['build'] if path.exists() else 0
        require(record['build'] > previous, 'Stale data receipt')
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            try:
                tmp.write(json.dumps(record, sort_keys=True).encode())
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def check():
    from checks import install_data_dependencies

    base, head = base_for(STATE), os.environ['CI_REVISION']
    commits = revisions(base, head)
    # Use the same selection rule as the isolated runner. Recheck its report before saving.
    plan = runpy.run_path(str(Path(__file__).resolve().parents[5] / GATE))['test_plan']
    expected, excluded = plan(commits, head)
    require_runners(expected)
    require(not os.path.lexists(REPORTS), 'Refusing to reuse an earlier data report')
    if base == head and os.getenv('FULL_REBUILD') != 'true' and record_reuse(head):
        return 0
    install_data_dependencies()
    env = {k: os.environ[k] for k in ('PATH', 'LANG', 'SYSTEMROOT', 'LD_LIBRARY_PATH') if k in os.environ}
    result = subprocess.run([sys.executable, '-B', GATE, '--base', base, '--head', head,
                             '--out', REPORTS], env=env)
    batch = json.loads((REPORTS / 'result.json').read_bytes())
    require(batch['base'] == base and batch['head'] == head, 'Wrong data report range')
    require(batch.get('excluded_legacy_infra', []) == excluded, 'Wrong data history exclusions')
    passed = validate(batch, expected, REPORTS, result.returncode)
    (REPORTS / 'checked.json').write_text(json.dumps(receipt(STATE, base, passed)), encoding='utf8')
    return int(not passed)


def main():
    require_mount()
    if sys.argv[1:] == ['check']:
        return check()
    if sys.argv[1:] == ['save']:
        record = json.loads((REPORTS / 'checked.json').read_bytes())
        require(os.environ['DATA_GATE_FAILED'] == str(not record['passed']).lower(), 'Wrong gate status')
        save(STATE, record)
        return 0
    raise SystemExit('Expected check or save')


if __name__ == '__main__':
    sys.exit(main())
