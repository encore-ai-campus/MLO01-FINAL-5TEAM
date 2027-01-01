"""Prepare the plan agent and run offline checks before the first image build."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter

import yaml

CI = Path('infra/srcs/kubernetes/ci-cd')
KUBECTL_VERSION = 'v1.36.1'
# From https://dl.k8s.io/release/<version>/bin/linux/<arch>/kubectl.sha256
KUBECTL_SHA256 = {
    'amd64': '629d3f410e09bf49b64ae7079f7f0bda1191efed311f7d37fdbab0ad5b0ec2b7',
    'arm64': '59f7ee8e477fae658447607dc3c8790ac17a1b016c01c622c12070e969e2d4e7',
}


def install_kubectl(directory):
    """Install only in the private checks directory, never in the shared workspace."""
    machine = platform.machine()
    arch = {'x86_64': 'amd64', 'aarch64': 'arm64'}.get(machine)
    if sys.platform != 'linux' or not arch:
        raise SystemExit(f'Unsupported kubectl platform: {sys.platform}/{machine}')
    binary = Path(directory) / 'kubectl'
    url = f'https://dl.k8s.io/release/{KUBECTL_VERSION}/bin/linux/{arch}/kubectl'
    subprocess.run(['curl', '--fail', '--silent', '--show-error', '--location', '--proto', '=https',
                    '--retry', '2', '--connect-timeout', '10', '--max-time', '120',
                    '--output', binary, url], check=True)
    with binary.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != KUBECTL_SHA256[arch]:
            raise SystemExit(f'kubectl {KUBECTL_VERSION} linux/{arch} SHA-256 mismatch')
    binary.chmod(0o700)


def test_environment():
    return {k: v for k, v in os.environ.items() if not k.startswith('CD_') and k != 'REDEPLOY_SERVICE'}


def python(*args, suite=None):
    env = None
    if args[:2] == ('-m', 'unittest'):
        # Fixtures exercise both modes. A job's live CD settings must not select one for them.
        env = test_environment()
        if suite:
            paths = [str((CI / suite / 'tests').resolve()), env.get('PYTHONPATH')]
            env['PYTHONPATH'] = os.pathsep.join(filter(None, paths))
    subprocess.run([sys.executable, '-B', *args], check=True, env=env)


def validate_files(paths):
    # Files are paths from git diff, never interpolated into shell commands.
    for path in paths:
        file = Path(path)
        if not file.is_file() or file.is_symlink():
            continue
        if file.suffix == '.py':
            compile(file.read_bytes(), path, 'exec')
        elif file.suffix in ('.yaml', '.yml'):
            list(yaml.safe_load_all(file.read_text(encoding='utf8')))
        elif file.name == 'ruff.toml':
            tomllib.loads(file.read_text(encoding='utf-8-sig'))
        elif file.suffix == '.json':
            json.loads(file.read_text(encoding='utf-8-sig'))
        elif file.suffix == '.sh':
            subprocess.run(['bash', '-n', '--', path], check=True)


QUESTIONS = Path('verification/llm-questions')
KINDS = ('situation', 'filter', 'follow_up', 'compare')
QUESTION_COUNTS = {
    'model_selection': dict.fromkeys(KINDS, 10),
    'final_evaluation': dict.fromkeys(KINDS, 20),
    'training': {'situation': 30},
}


def require_file(path):
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(f'Expected regular file: {path}')
    return path


def question_rows(folder, purpose):
    path = require_file(folder / f'{purpose}.json')
    data = json.loads(path.read_text(encoding='utf8'))
    if data.get('purpose') != purpose or data.get('schema_version') != 'llm-questions.v1':
        raise ValueError(f'Unexpected LLM question file: {path}')
    rows = data.get('questions')
    if not isinstance(rows, list) or Counter(row.get('kind') for row in rows) != QUESTION_COUNTS[purpose]:
        raise ValueError(f'Unexpected question counts: {path}')
    return rows


def validate_question(row, purpose, validator):
    if purpose != 'training' and row.get('human_checked') is not True:
        raise ValueError(f"Unchecked LLM question: {row['id']}")
    if row.get('source') not in ('llm_draft', 'llm_draft_edited', 'human'):
        raise ValueError(f"Unknown question source: {row['id']}")
    if row['kind'] in ('follow_up', 'compare') and not row.get('previous_question', '').strip():
        raise ValueError(f"Missing previous question: {row['id']}")
    if row['kind'] == 'situation' and not all(isinstance(row.get(k), list) for k in ('required', 'optional')):
        raise ValueError(f"Missing scoring categories: {row['id']}")
    answer = row.get('expected')
    if not validator.is_valid(answer) or row['kind'] != answer['intent']:
        raise ValueError(f"Invalid or mismatched LLM answer: {row['id']}")


def validate_llm_questions(folder=QUESTIONS):
    """Validate all three inputs offline, without running the separate catalog scorer."""
    from jsonschema import Draft202012Validator

    validate_files([require_file(folder / 'check.py')])
    schema = require_file(Path('libs/llm/interpretation.schema.json'))
    validator = Draft202012Validator(json.loads(schema.read_text(encoding='utf8')))
    ids, texts = set(), set()
    for purpose in QUESTION_COUNTS:
        for row in question_rows(folder, purpose):
            key = row.get('id', '').strip()
            text = ''.join(row.get('question', '').split())
            if not key or not text or key in ids or text in texts:
                raise ValueError(f'Empty or duplicate LLM question in {purpose}: {key}')
            ids.add(key)
            texts.add(text)
            validate_question(row, purpose, validator)
    print(f'LLM question files: {len(ids)} rows checked offline, catalog scoring excluded')


def run_verification_checks(checks):
    if 'llm-questions' in checks:
        validate_llm_questions()
    if 'coupon-bandit' not in checks:
        return
    folder = Path('verification/coupon-bandit')
    require_file(folder / 'simulation.py')
    test = require_file(folder / 'test_simulation.py')
    python('-m', 'pip', 'install', '--disable-pip-version-check', '--quiet', 'numpy==2.3.5')
    python('-m', 'unittest', 'discover', '-s', folder, '-p', test.name)


def validate_monitoring(client, changed, separate=None):
    """Render affected configurations locally. Never execute notification scripts."""
    directories = {Path(path).parent for path in changed}
    renders = {CI.parent / 'prometheus' / name for name in ('data-alerts', 'purchase')}
    renders.intersection_update(directories)
    for files in (separate or {}).values():
        for path in files:
            source = Path(path).relative_to(CI.parent)
            if source.parts[0] in ('grafana', 'prometheus', 'discord-notifier'):
                renders.add(CI.parent / source.parts[0])
            # Prometheus imports the embed generator. The notifier also packages cards.py.
            if source.parts[:2] == ('discord-notifier', 'embed'):
                renders.add(CI.parent / 'prometheus')
    for directory in sorted(renders):
        subprocess.run([client, 'kustomize', directory], check=True, stdout=subprocess.DEVNULL)


def run_profile(args, checks, plan):
    if args.core:
        if plan.get('review_required') or plan.get('unmapped'):
            checks = checks | {'unclassified'}
        run_suites(checks, gitops='gitops_revision' in plan, core=True, data_checked=args.data_checked)
    elif 'gitops_revision' in plan:
        run_suites(checks, gitops=True)
    else:
        run_suites(checks)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--install-kubectl', action='store_true',
                        help='Fetch the pinned Linux client for the Jenkins plan agent')
    parser.add_argument('--core', action='store_true')
    parser.add_argument('--data-checked', action='store_true')
    args = parser.parse_args()
    plan = json.loads(Path('.ci-results/plan.json').read_text(encoding='utf8'))
    checks = set(plan['ci']['checks'])
    changed = set(plan['files']) - set(plan['ignored'])
    validate_files(changed | set(plan.get('validate_carried_manifests', ())))
    if (not checks and not plan['ci']['validate_manifests'] and 'gitops_revision' not in plan
            and not plan.get('review_required') and not plan.get('unmapped')):
        if args.core:
            Path('.ci-results/failed-services').write_text('', encoding='ascii')
        return
    with tempfile.TemporaryDirectory(prefix='plan-tools-') as tools:
        if args.install_kubectl:
            install_kubectl(tools)
            os.environ['PATH'] = tools + os.pathsep + os.environ['PATH']
        # A non-executable temporary mount must not silently select a different client.
        client = shutil.which('kubectl', path=tools if args.install_kubectl else None)
        if not client:
            raise SystemExit('kubectl not found on PATH: required for kubectl kustomize')
        print(f'kubectl: {client}', flush=True)
        subprocess.run([client, 'version', '--client'], check=True)
        separate = plan.get('gitops_separate_review')
        if 'monitoring' in checks or separate:
            validate_monitoring(client, changed, separate)
        if 'gitops_revision' in plan:
            python(CI / 'config/gitops_check.py', '--plan', '.ci-results/plan.json', '.ci-gitops')
        run_profile(args, checks, plan)


def run_replay_and_decision_checks(checks):
    if 'replay-policy' in checks:
        python('-m', 'unittest', 'infra.test.replay_policy_prepare_test')
        python('-m', 'unittest', 'infra.test.airflow_replay_test')
        python('-m', 'unittest', 'infra.test.replay_grants_test')
    if 'replay-decision-283' in checks:
        python('-m', 'unittest', 'infra.test.replay_decision_283_test')
    if 'live-spark-decision' in checks:
        python('-m', 'unittest', 'infra.test.live_decision_test')


def install_data_dependencies():
    python('-m', 'pip', 'install', '--disable-pip-version-check', '--quiet',
           'duckdb==2.0.0', 'pyarrow==26.0.1', 'redis==7.4.1', 'fakeredis[lua]==2.41.0', 'lupa==2.9',
           'botocore==1.44.23', 'confluent-kafka==2.16.1', 'prometheus-client==0.24.1',
           'numpy==2.3.5', 'lightgbm==4.7.0', 'pandas==2.2.3', 'scipy==1.16.3', 'psutil==7.2.2')


def core_services(checks):
    failed = set()

    def check(owners, action):
        selected = checks & owners
        if selected:
            try:
                action()
            except subprocess.CalledProcessError:
                print('Service check failed:', sorted(selected), flush=True)
                failed.update(selected)

    check({'day-close'}, lambda: python('-m', 'unittest', 'infra.test.day_close_boundary_test'))
    check({'airflow', 'airflow-task', 'day-close'}, lambda: subprocess.run(
        ['sh', CI / 'ml/run-tests.sh', '--airflow-core'], check=True, env=test_environment()))
    check({'redis-consumer'}, lambda: python('-m', 'unittest', 'infra.test.redis_lag_test'))
    return sorted(failed)


def service_suites(checks, core, data_checks):
    if core:
        # Reused offline results do not install the full data toolchain in this new agent.
        if checks & {'monitoring', 'redis-consumer'} and importlib.util.find_spec('confluent_kafka') is None:
            python('-m', 'pip', 'install', '--disable-pip-version-check', '--quiet',
                   'confluent-kafka==2.16.1')
        failures = core_services(checks)
        if 'monitoring' in checks and 'redis-consumer' not in checks:
            python('-m', 'unittest', 'infra.test.redis_lag_test')
        Path('.ci-results/failed-services').write_text(' '.join(failures), encoding='ascii')
        return
    if 'day-close' in checks:
        python('-m', 'unittest', 'infra.test.day_close_boundary_test')
    # The ML service stage runs this same suite before image builds.
    if 'ml' not in checks and checks & {'airflow', 'airflow-task', 'day-close'}:
        subprocess.run(['sh', CI / 'ml/run-tests.sh', '--airflow-only'],
                       check=True, env=test_environment())
    if 'monitoring' in checks and not data_checks:
        python('-m', 'pip', 'install', '--disable-pip-version-check', '--quiet',
               'confluent-kafka==2.16.1')
    if checks & {'monitoring', 'redis-consumer'}:
        python('-m', 'unittest', 'infra.test.redis_lag_test')


# Automatic runs use explicit cases. A missing or renamed case fails unittest loading.
COMMON_CASES = (
    'test_ci.PlanTools.test_all_control_files_are_bound_to_the_trusted_job_review',
    'test_ci.PlanTools.test_control_review_precedes_approval_and_gitops_write',
    'test_success.Success.test_wrong_digest_or_commit',
    'test_success.Success.test_incomplete_or_rolled_back_never_promoted',
    'test_discord_approval.ApprovalReceipt.test_only_matching_approved_plan_and_build',
)
CI_CASES = (
    'test_partial_ci.PartialRelease.test_failed_model_requires_exact_recheck',
    'test_partial_ci.PartialRelease.test_collect_excludes_failed_reuse_and_exactly_preserves_web_targets',
    'test_data_gate.CommitGateTests.test_complete_batch_and_bad_reports',
    'test_detect_changes.HistoryTests.test_no_baseline_and_repeated_head',
)
CD_CASES = (
    'test_deployment_policy.Decisions.test_complete_coverage_and_strict_evidence',
    'test_job_guard.SuspendedJobs.test_all_four_suspended_jobs_are_idle_only_with_resume_protection',
    'test_release_baseline.ReleaseBaseline.test_lost_reply_never_replays_the_whole_probe',
    'test_service_isolation.Isolation.test_scoped_recovery_and_final_receipt',
    'test_scoped_registration.ScopedRegistration.test_unsafe_selected_app_never_syncs',
)


def regression_cases(checks):
    shared = checks & {'dispatcher', 'jenkins', 'unclassified'}
    if not shared and not checks & {'configuration', 'build', 'argocd'}:
        return {}
    cases = list(COMMON_CASES)
    suites = {'dispatcher': cases}
    if shared or 'build' in checks:
        cases.extend(CI_CASES)
        suites['build'] = ('test_build.BuildSelectionTests.test_uncertain_diff_is_preview_only',
                           'test_build.BuildSelectionTests.test_arguments_cannot_enable_push_or_build_internal_targets')
    if shared or checks & {'configuration', 'argocd'}:
        cases.extend(CD_CASES)
    if shared or 'configuration' in checks:
        suites['config'] = ('test_config.ContractTests.test_missing_secret_key',
                            'test_config.ContractTests.test_secret_cannot_be_replaced_by_literal')
    return suites


def regression(checks, core):
    if not core:
        for suite in ('config', 'dispatcher', 'build'):
            python('-m', 'unittest', 'discover', '-s', CI / suite / 'tests')
        return
    for suite, cases in regression_cases(checks).items():
        print('Representative checks:', suite, *cases, flush=True)
        python('-m', 'unittest', *cases, suite=suite)


def run_suites(checks, *, gitops=False, core=False, data_checked=False):
    run_verification_checks(checks)
    if not gitops:
        python(CI / 'config/versions.py')
    regression(checks, core)
    run_replay_and_decision_checks(checks)
    data_checks = checks & {'spark', 'spark-decision', 'live-spark-decision', 'redis-consumer',
                            'day-close', 'data-pipeline'}
    if data_checks and not data_checked:
        install_data_dependencies()
        env = test_environment()
        env.update(AWS_EC2_METADATA_DISABLED='true', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')
        subprocess.run([sys.executable, '-B', CI / 'dispatcher/data_checks.py', 'offline'],
                       check=True, env=env)
    service_suites(checks, core, data_checks)


if __name__ == '__main__':
    main()
