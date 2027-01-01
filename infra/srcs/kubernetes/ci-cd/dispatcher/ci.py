"""Prepare one pinned checkout and collect image receipts. No deployment access."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import NamedTuple
import re
import subprocess


ROOT = Path(__file__).resolve().parents[5]
OUT = Path('.ci-results')
REPO = 'seonghyeonjo2/final-project'
PIPELINES = {'conversion-worker', 'frontend', 'backend', 'ml', 'redis-consumer', 'spark',
             'spark-decision', 'day-close', 'airflow', 'airflow-task', 'mlflow'}
CONTROL_FILES = ('infra/srcs/kubernetes/ci-cd/argocd/gitops-main.yaml',
                 'infra/srcs/kubernetes/ci-cd/argocd/release-lock.yaml',
                 'infra/srcs/kubernetes/ci-cd/argocd/recovery-access.yaml',
                 'infra/srcs/kubernetes/ci-cd/argocd/gitops-source-guard.yaml')


def control_review(root):
    """Bind the separate infrastructure review to all exact files, including their names."""
    hashes = {}
    for name in CONTROL_FILES:
        file = root / name
        if file.is_symlink() or not file.is_file() or not file.stat().st_size:
            raise ValueError('Missing or invalid control manifest: ' + name)
        # Git stores LF. A Windows review must match a Linux Jenkins checkout.
        hashes[name] = hashlib.sha256(file.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
    fingerprint = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(files=hashes, sha256=fingerprint)


def check_control_review():
    # The trusted CD job owns this value. Never accept it from an incoming CI candidate.
    review = control_review(ROOT)
    print('Argo CD control manifests SHA-256:', review['sha256'])
    if os.environ.get('CD_ARGOCD_REVIEWED_SHA256') != review['sha256']:
        raise SystemExit(3)


def read_carry(path):
    carry = json.loads(path.read_bytes())
    if (set(carry) != {'commit', 'images', 'manifests', 'published'}
            or not re.fullmatch('[a-f0-9]{40}', carry['commit'])
            or not isinstance(carry['images'], dict) or not isinstance(carry['published'], dict)
            or not isinstance(carry['manifests'], list)
            or any(not isinstance(names, list) for names in carry['images'].values())):
        raise ValueError('Invalid pending CD rebuild request')
    return carry


def reuse_receipts(plan, carry):
    if carry is None or carry['commit'] != plan['head']:
        return {}
    tags = plan['tags']
    result = {}
    for job, role in plan['ci']['builds'].items():
        image = carry['published'].get(role)
        if image is None:
            continue
        ref, _, checksum = image.partition('@')
        if ref != tags[job] or not re.fullmatch('sha256:[a-f0-9]{64}', checksum):
            raise ValueError(f'Unexpected verified receipt for {job}')
        result[job] = image
    return result


def requested_targets(carry, unpublished):
    # Combine targets, not receipts. The detector rechecks optional targets against HEAD.
    requested = carry
    if unpublished:
        images = {role: set(names) for role, names in (carry or {}).get('images', {}).items()}
        for target, item in unpublished.items():
            images.setdefault(item['role'], set()).add(target)
        requested = dict(images={role: sorted(names) for role, names in images.items()},
                         manifests=(carry or {}).get('manifests', []))
    return requested


def assign_images(plan, head, request):
    plan['tags'] = {}
    for job, role in sorted(plan['ci']['builds'].items()):
        if not re.fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*', role):
            raise ValueError('Invalid image role')
        sha = head if job == 'ml' else head[:7]
        plan['tags'][job] = f'{REPO}:{role}-sha-{sha}'
    if request.carry is not None and not request.full:
        plan['reused'] = reuse_receipts(plan, request.carry)
        # A deferred role needs a fresh check and publication, even on a CD retry.
        pending = {item['role'] for item in (request.unpublished or {}).values()}
        for job, role in plan['ci']['builds'].items():
            if role in pending:
                plan['reused'].pop(job, None)


class BuildRequest(NamedTuple):
    full: bool = False
    carry: dict | None = None
    unpublished: dict | None = None


def prepare(repo, base, head, *args, gitops_root=None, **options):
    from detect_changes import detect, load_rules
    request = BuildRequest(*args, **options)
    if not re.fullmatch('[a-f0-9]{40}', head) or (base and not re.fullmatch('[a-f0-9]{40}', base)):
        raise ValueError('Use the full checkout and previous successful commit IDs')
    current = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
    if head != current:
        raise ValueError('The checkout changed before planning')
    rules = load_rules()
    if set(rules['pipelines']) != PIPELINES:
        raise ValueError('Update CI tests and image checks for the new pipeline list')
    requested = requested_targets(request.carry, request.unpublished)
    registered = None
    if gitops_root:
        _, registered = _validated_gitops_checkout(gitops_root)
    plan = detect(repo, base or None, head, rules, full=request.full, carry=requested, gitops_apps=registered)
    if request.unpublished:
        plan['resumed_publications'] = request.unpublished
    plan['full'] = request.full
    assign_images(plan, head, request)
    return plan


GITOPS_URL = 'https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps.git'
APPLICATIONS = {'live-decision', 'frontend', 'backend', 'cart-worker', 'conversion-request-worker', 'cloudflared',
                'airflow', 'airflow-task-release', 'mlflow', 'redis-consumer', 'spark-nov-full',
                'delta', 'feedback-bronze-1216', 'replay', 'day-close'}
REGISTERED_APPLICATIONS = APPLICATIONS | {'live-redis-consumer'}


def valid_registration_policy(app):
    spec = app['spec']
    policy = spec.get('syncPolicy')
    if app['metadata']['name'] == 'live-redis-consumer':
        return (policy == {'syncOptions': ['FailOnSharedResource=true']}
                and 'operation' not in app and 'ignoreDifferences' not in spec)
    auto = policy.get('automated') if isinstance(policy, dict) else None
    return (isinstance(auto, dict) and auto.get('enabled', True) is True
            and auto.get('prune', False) is False and auto.get('selfHeal', False) is False
            and policy.get('syncOptions') == ['FailOnSharedResource=true'])


def validate_app_mapping(checkout, apps, expected):
    # Accept older GitOps checkouts only when the corresponding app directories are absent.
    required = expected.copy()
    for name in ('live-redis-consumer', 'live-decision'):
        path = checkout / expected[name]
        if name in apps or path.exists() or path.is_symlink():
            break
        del required[name]
    if apps != required:
        raise ValueError('GitOps source mapping differs from Argo CD')


def ownership_map(checkout):
    import yaml
    mapping = checkout / 'migration/ownership/sources.yaml'
    if not mapping.is_file() or mapping.resolve() != checkout.resolve() / 'migration/ownership/sources.yaml':
        raise ValueError('Missing or redirected GitOps ownership mapping')
    apps = yaml.safe_load(mapping.read_bytes())['applications']
    if not isinstance(apps, dict) or not apps:
        raise ValueError('Missing GitOps application mapping')
    return apps


def expected_paths():
    paths = {'spark-nov-full': 'spark', 'feedback-bronze-1216': 'feedback'}
    return {name: 'apps/' + paths.get(name, name) for name in REGISTERED_APPLICATIONS}


def build_sources(checkout):
    # A source may exist before the corresponding Argo CD Application is registered.
    apps = ownership_map(checkout)
    expected = expected_paths()
    paths = {}
    for name, path in expected.items():
        if name not in apps:
            continue
        if apps[name] != path or list(apps.values()).count(path) != 1:
            raise ValueError('Unexpected or ambiguous GitOps mapping: ' + name)
        file = checkout / path / 'kustomization.yaml'
        if file.resolve() != checkout.resolve() / path / file.name:
            raise ValueError('Redirected GitOps mapping: ' + name)
        if file.is_file():
            paths[name] = path
    return paths


def validate_cutover(checkout):
    # Strict inventory audit for explicit cutover checks only.
    import yaml
    apps = ownership_map(checkout)
    expected = expected_paths()
    validate_app_mapping(checkout, apps, expected)
    seen = set()
    for app in yaml.safe_load_all((ROOT / CONTROL_FILES[0]).read_bytes()):
        meta, spec = app['metadata'], app['spec']
        name = meta['name']
        if (name not in expected or name in seen or meta.get('namespace') != 'argocd'
                or app.get('apiVersion') != 'argoproj.io/v1alpha1' or app.get('kind') != 'Application'
                or spec.get('project') != 'default' or 'sources' in spec
                or spec.get('source') != dict(repoURL=GITOPS_URL, targetRevision='main', path=expected[name])
                or spec.get('destination') != dict(server='https://kubernetes.default.svc', namespace='default')
                or not valid_registration_policy(app)):
            raise ValueError('Unsafe or duplicate GitOps Application: ' + name)
        seen.add(name)
        if name not in apps:
            continue
        file = checkout / apps[name] / 'kustomization.yaml'
        if not file.is_file() or file.resolve() != checkout.resolve() / apps[name] / file.name:
            raise ValueError('Missing or redirected Kustomize entry: ' + name)
    if seen != REGISTERED_APPLICATIONS:
        raise ValueError('Incomplete GitOps applications')
    return apps


def fetch_gitops(action):
    """Read only the expected refs. Keep the token out of URLs, arguments and logs."""
    token = os.environ.pop('GITOPS_READ_TOKEN', '')
    if not token or any(c.isspace() for c in token):
        raise ValueError('Invalid GitOps read credential')
    commands = {
        'main-head': ['ls-remote', '--exit-code', GITOPS_URL, 'refs/heads/main'],
        'read-main': ['clone', '--no-tags', '--single-branch', '--branch', 'main', GITOPS_URL, '.ci-gitops'],
        'read-review': ['-C', '.review.git', 'fetch', '--no-tags', GITOPS_URL,
                        '+refs/heads/main:refs/remotes/origin/main',
                        '+refs/heads/config-review:refs/remotes/origin/config-review'],
    }
    helper = ('!f() { if [ "$1" = get ]; then '
              'printf "username=x-access-token\\npassword=%s\\n" "$GITOPS_READ_TOKEN"; fi; }; f')
    env = dict(PATH=os.environ['PATH'], GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT='0', GITOPS_READ_TOKEN=token)
    result = subprocess.run(['git', '-c', 'credential.helper=', '-c', 'credential.helper=' + helper,
                             '-c', 'http.followRedirects=false', '-c', 'core.hooksPath=' + os.devnull,
                             *commands[action]], env=env, capture_output=True, timeout=180)
    if result.returncode:
        raise ValueError('GitOps read failed; check repository access and branch names')
    if action == 'main-head':
        sha, ref = result.stdout.decode('ascii').split()
        if not re.fullmatch('[0-9a-f]{40}', sha) or ref != 'refs/heads/main':
            raise ValueError('Unexpected GitOps main ref')
        return sha


def checkout_revision(checkout):
    git = ['git', '-C', str(checkout)]
    revision = subprocess.check_output(git + ['rev-parse', 'HEAD'], text=True).strip()
    if (not (checkout / '.git').is_dir() or checkout.is_symlink()
            or subprocess.check_output(git + ['remote', 'get-url', 'origin'], text=True).strip() != GITOPS_URL
            or subprocess.check_output(git + ['rev-parse', 'refs/remotes/origin/main'], text=True).strip() != revision
            or subprocess.check_output(git + ['status', '--porcelain'])):
        raise ValueError('Expected a clean GitOps main checkout')
    return revision


def _validated_gitops_checkout(checkout):
    revision = checkout_revision(checkout)
    return revision, build_sources(checkout)


def split_monitoring(plan, changed, apps):
    """Keep known monitoring inputs in the archived plan, outside the service release."""
    from detect_changes import K8S, load_rules, matches
    rules = load_rules()
    separate = {}
    remaining = {}
    for name in plan['ci']['validate_manifests']:
        patterns = rules['manifests'][name]
        files = sorted(f for f in changed if f.startswith(K8S) and matches(f[len(K8S):], patterns))
        allowed = {K8S + path for path in rules.get('gitops_separate_review', {}).get(name, [])}
        if name in apps or not files or not set(files) <= allowed:
            remaining[name] = files
            continue
        for path in files:
            file = ROOT / path
            if not file.is_file() or file.resolve() != file or not file.stat().st_size:
                raise ValueError('Missing or invalid monitoring input: ' + path)
        separate[name] = files
    plan['gitops_separate_review'] = separate
    if separate:
        print('Separate monitoring review. Not deployed by service CD:', separate)
    return remaining


def gitops_plan(plan, checkout, carry=None):
    revision, apps = _validated_gitops_checkout(checkout)
    targets = plan['cd_candidates']
    from detect_changes import K8S
    import dag_bundle
    pending = set(carry['manifests']) if carry else set()
    if pending - {'airflow'}:
        raise ValueError('Review pending manifest targets before GitOps release')
    changed = set(plan['files']) - set(plan['ignored'])
    review = control_review(ROOT)
    review['changed'] = sorted(changed.intersection(CONTROL_FILES))
    plan['gitops_control_review'] = review
    if review['changed']:
        print('Separate Argo CD review:', review)
    validation = {}
    manual = []
    for name, files in split_monitoring(plan, changed, apps).items():
        # Only the reviewed infrastructure files are independent of service CI.
        # A carried manifest or any other input must still pass the existing checks.
        if name == 'argocd' and files and set(files) <= set(CONTROL_FILES):
            continue
        # The CLI is checked by replay-policy and is never rendered as a manifest.
        if name == 'replay' and files == [K8S + 'replay/start.py'] and 'replay-policy' in plan['ci']['checks']:
            continue
        if name == 'airflow':
            prefix = K8S + 'airflow/dags/'
            dag_files = [f for f in files if f.startswith(prefix)]
            if dag_files or name in pending:
                if set(dag_files) - {prefix + n for n in dag_bundle.NAMES}:
                    if name in pending:
                        raise ValueError('Review pending Airflow DAG changes')
                    manual.append(name)
                    continue
                dag_bundle.bundle(checkout / 'apps/airflow/dags')
                plan['dags'] = dag_bundle.hashes(ROOT / prefix)
                plan['ci']['checks'] = sorted(set(plan['ci']['checks']) | {'airflow'})
                files = sorted(set(files) - set(dag_files))
                if not files:
                    continue
        # Directory rules also match executable inputs (DAGs, launchers, etc.).
        if name in apps and files and all(Path(f).suffix.lower() in ('.yaml', '.yml') for f in files):
            validation[name] = files
        else:
            manual.append(name)
    if manual and (plan['tags'] or plan.get('dags')) and not plan['review_required']:
        raise ValueError('Separate unmanaged or executable manifest changes: ' + ', '.join(manual))
    plan['gitops_revision'] = revision
    plan['gitops_missing_sources'] = sorted(APPLICATIONS - apps.keys())
    plan['gitops_validation_only'] = sorted(validation)
    plan['gitops_validation_files'] = validation
    plan['gitops_manual_review'] = manual
    targets['manifests'] = ['airflow'] if plan.get('dags') and not plan['review_required'] else []
    if validation:
        print('Validation only. Change deployment settings in GitOps main:', sorted(validation))
    if manual:
        print('Manual review required. No GitOps deployment:', manual)
    return checkout / 'apps'


def model_pair(tags, root=ROOT, *, apps=None):
    """Pair changed images with one another, or use the unchanged Git release."""
    if not {'backend', 'ml'}.intersection(tags):
        return {}
    import yaml
    k8s = apps if apps is not None else root / 'infra/srcs/kubernetes'
    pair = {job: tags[job] for job in ('backend', 'ml') if job in tags}
    if 'backend' not in pair:
        deployment = yaml.safe_load((k8s / 'backend/deployment.yaml').read_bytes())
        containers = deployment['spec']['template']['spec']['containers']
        image, = [c['image'] for c in containers if c['name'] == 'fastapi']
        if not re.fullmatch(re.escape(REPO) + r':api-sha-[0-9a-f]{7}@sha256:[0-9a-f]{64}', image):
            raise ValueError('Expected a pinned API reference for model compatibility')
        pair['backend'] = image
    if 'ml' not in pair:
        release = yaml.safe_load((k8s / 'airflow/worker-release.yaml').read_bytes())['data']
        commit = release['gitCommit']
        if not re.fullmatch('[0-9a-f]{40}', commit) or not re.fullmatch(
                re.escape(f'{REPO}:ml-train-sha-{commit}') + r'@sha256:[0-9a-f]{64}', release['image']):
            raise ValueError('Expected a pinned ML reference for model compatibility')
        pair['ml'] = release['image']
    return pair


def image_leaders(builds, pair):
    """Schedule one shared API/ML check even when neither image needs a build."""
    leaders = list(builds)
    models = {'backend', 'ml'}
    if pair and (set(pair) != models or not all(pair.values())):
        raise ValueError('Incomplete model compatibility pair')
    if models.intersection(builds) and not pair:
        raise ValueError('Missing model compatibility pair')
    if pair:
        if not models.intersection(builds):
            leaders.insert(0, 'backend')
        elif models.issubset(builds):
            leaders.remove('ml')
    return leaders


def candidate(plan, receipts, publish):
    """Only a fully checked, published set can be consumed by a separate CD job."""
    if not publish or plan['review_required']:
        raise ValueError('An unpublished or review-only plan has no release')
    if 'gitops_revision' in plan and (plan['cd_candidates']['manifests'] != (['airflow'] if plan.get('dags') else [])
                                      or (plan['tags'] and plan['gitops_manual_review'])):
        raise ValueError('Unexpected GitOps manifest candidate')
    if set(receipts) != set(plan['tags']):
        raise ValueError('Missing or unexpected publication receipt')
    images = {}
    for job, tag in plan['tags'].items():
        digest = receipts[job]
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
            raise ValueError(f'Invalid digest for {job}')
        role = plan['ci']['builds'][job]
        images[role] = {'image': f'{tag}@{digest}', 'targets': plan['cd_candidates']['images'][role]}
    result = {'schema': 1, 'commit': plan['head'], 'base': plan['base'], 'images': images,
              'manifests': plan['cd_candidates']['manifests'], 'checks': plan['ci']['checks']}
    if 'gitops_revision' in plan:
        revision = plan['gitops_revision']
        if not isinstance(revision, str) or not re.fullmatch('[a-f0-9]{40}', revision):
            raise ValueError('Invalid GitOps baseline')
        result['gitops_revision'] = revision
        result.update({key: plan[key] for key in ('gitops_missing_sources', 'dags') if plan.get(key)})
    return result


def task_release(result, frozen=None):
    """Create an offline ConfigMap artifact only from the matching verified receipt."""
    image = result['images']['airflow-task']
    revision = result['commit']
    if (image['targets'] != ['airflow-task-release'] or not re.fullmatch('[0-9a-f]{40}', revision)
            or not re.fullmatch(re.escape(f'{REPO}:airflow-task-sha-{revision[:7]}') + r'@sha256:[0-9a-f]{64}',
                                image['image'])):
        raise ValueError('Invalid daily task image or target')
    if 'gitops_revision' in result:
        import pinned_inputs as inputs
        pod = inputs.daily(inputs.read(OUT / 'inputs', frozen, inputs.DAILY,
                                       result['gitops_revision']).decode())
    else:
        template = ROOT / 'infra/srcs/kubernetes/airflow/task/pod-template.yaml'
        pod = template.read_text(encoding='utf8')
    if pod.count('__TASK_IMAGE__') != 1:
        raise ValueError('Expected one daily worker image')
    return {'apiVersion': 'v1', 'kind': 'ConfigMap',
            'metadata': {'name': 'airflow-task-release', 'namespace': 'default'},
            'data': {'daily-task.yaml': pod.replace('__TASK_IMAGE__', image['image'])}}


def refresh_reuse(plan, ledger):
    """A queued CD request can predate the previous CI publication."""
    import success
    if plan['full'] or plan['review_required'] or plan['unmapped']:
        return
    deferred = {v['role'] for v in plan.get('resumed_publications', {}).values()}
    images = {role: names for role, names in plan['cd_candidates']['images'].items()
              if role not in deferred}
    published = {role: plan['reused'][job] for job, role in plan['ci']['builds'].items()
                 if job in plan.get('reused', {}) and role in images}
    payload = dict(commit=plan['head'], images=images, published=published)
    success.add_matching_receipts(payload, ledger)
    plan['reused'] = reuse_receipts(plan, payload)


def write_baselines(plan, apps):
    if apps is not None and {'backend', 'ml'} <= plan['tags'].keys():
        for job, other in (('backend', 'ml'), ('ml', 'backend')):
            try:
                pin = model_pair({other: plan['tags'][other]}, apps=apps)[job]
            except (OSError, KeyError, ValueError, TypeError):
                print(f'No validated {job} fallback. Independent model release unavailable.')
            else:
                (OUT / ('baseline-' + job)).write_text(pin, encoding='ascii')


def write_plan(args):
    carry = read_carry(args.carry) if args.carry is not None else None
    unpublished = {}
    if args.resume_unpublished:
        import success
        success.require_mount()
        ledger = success.read(success.ROOT / 'success.json', 'ci')
        unpublished = ledger.get('unpublished', {})
    plan = prepare(ROOT, args.base, args.head, args.full, carry, unpublished, gitops_root=args.gitops_root)
    if args.resume_unpublished:
        refresh_reuse(plan, ledger)
    reused = plan.get('reused', {})
    apps = gitops_plan(plan, args.gitops_root, carry) if args.gitops_root else None
    plan['model_pair'] = model_pair(plan['tags'], apps=apps)
    plan['model_pair'].update({job: reused[job] for job in plan['model_pair'] if job in reused})
    OUT.mkdir(exist_ok=False)
    for job, ref in reused.items():
        (OUT / ('reuse-' + job)).write_text(ref.split('@')[1], encoding='ascii')
    write_baselines(plan, apps)
    for job, ref in plan['model_pair'].items():
        (OUT / ('compat-' + job)).write_text(ref, encoding='ascii')
    (OUT / 'plan.json').write_text(json.dumps(plan, indent=2) + '\n', encoding='utf8')
    # Only validated service names and tags cross into the Jenkins pipeline.
    (OUT / 'checks').write_text(' '.join(plan['ci']['checks']), encoding='ascii')
    builds = sorted(plan['tags'].keys() - reused.keys())
    (OUT / 'builds').write_text(' '.join(builds), encoding='ascii')
    (OUT / 'leaders').write_text(' '.join(image_leaders(builds, plan['model_pair'])), encoding='ascii')
    (OUT / 'reused').write_text(' '.join(reused), encoding='ascii')
    (OUT / 'mode').write_text('unmapped' if plan['unmapped'] else
                              'bootstrap' if plan['review_required'] else 'normal', encoding='ascii')
    for job, tag in plan['tags'].items():
        (OUT / (job + '.tag')).write_text(tag, encoding='ascii')
    print(json.dumps({key: plan[key] for key in ('base', 'head', 'ci', 'review_required', 'unmapped')}))


def publication_plan(plan, blocked, model_proof):
    """Narrow only explicitly failed units. Never infer success from a missing file."""
    if not blocked:
        return plan
    jobs = set(plan['tags'])
    checks = set(plan['ci']['checks'])
    if not blocked <= PIPELINES & (jobs | checks):
        raise ValueError('Unknown failed service')
    models = {'backend', 'ml'}
    kept = jobs - blocked
    if models <= jobs and len(models & kept) == 1:
        survivor, = models & kept
        if not plan.get('gitops_revision') or model_proof != survivor:
            raise ValueError('Missing pinned model recheck')
    targets = plan['cd_candidates']
    if 'gitops_revision' not in plan and targets['manifests']:
        raise ValueError('Cannot split legacy manifest publication')
    filtered = dict(plan, ci=dict(plan['ci'], checks=sorted(checks - blocked)),
                    tags={k: v for k, v in plan['tags'].items() if k in kept},
                    reused={k: v for k, v in plan.get('reused', {}).items() if k in kept})
    if blocked & {'airflow', 'ml', 'airflow-task', 'day-close'} and plan.get('dags'):
        filtered.pop('dags')
        filtered['cd_candidates'] = dict(targets, manifests=[])
    return filtered


def collect_receipts(args):
    plan = json.loads((OUT / 'plan.json').read_text(encoding='utf8'))
    if args.head != plan['head']:
        raise ValueError('Commit differs from plan')
    plan = publication_plan(plan, set(getattr(args, 'blocked', ())), getattr(args, 'model_proof', None))
    receipts = {p.stem: p.read_text(encoding='ascii').strip() for p in OUT.glob('*.digest')}
    reused = plan.get('reused', {})
    if receipts.keys() & reused.keys():
        raise ValueError('New receipts cannot replace a carried digest')
    receipts.update({job: image.split('@')[1] for job, image in reused.items()})
    result = candidate(plan, receipts, args.publish)
    if 'airflow-task' in result['images']:
        (OUT / 'airflow-task-release.json').write_text(
            json.dumps(task_release(result, plan.get("inputs")), indent=2) + '\n', encoding='utf8')
    if result['images'] or result['manifests']:
        (OUT / 'candidate.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'collect', 'check-controls', 'read-main', 'read-review', 'preflight'])
    parser.add_argument('--head')
    parser.add_argument('--base')
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--carry', type=Path)
    parser.add_argument('--resume-unpublished', action='store_true')
    parser.add_argument('--gitops-root', type=Path)
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--blocked', nargs='*', choices=sorted(PIPELINES), default=[])
    parser.add_argument('--model-proof', choices=['backend', 'ml'])
    args = parser.parse_args()
    if args.action in ('read-main', 'read-review'):
        return fetch_gitops(args.action)
    if args.action == 'check-controls':
        check_control_review()
        return
    if args.action == 'preflight':
        if not args.gitops_root:
            parser.error('--gitops-root is required for preflight')
        apps = validate_cutover(args.gitops_root)
        print('Offline GitOps layout verified:', len(apps), 'applications')
        return
    if not args.head:
        parser.error('--head is required for plan and collect')
    if args.action == 'plan':
        write_plan(args)
    else:
        collect_receipts(args)


if __name__ == '__main__':
    main()
