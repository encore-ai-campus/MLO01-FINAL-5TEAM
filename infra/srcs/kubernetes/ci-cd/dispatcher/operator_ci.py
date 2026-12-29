"""Check Operator manifests and prepare review-only Spark image patches. No cluster client."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from ci import REPO
from success import receipt

K8S = Path('infra/srcs/kubernetes')
OUT = Path('.ci-results')
APPS = {'spark-decision': ('decision', 'spark-decision-operator'),
        'spark-delta': ('delta', 'delta-loader-operator')}


def selected(plan):
    return ('spark' in plan['ci']['builds'] or 'spark-operator' in plan['ci']['checks']
            or any(p.startswith(K8S.as_posix() + '/ci-cd/argocd/apps/spark-')
                   for p in plan['files']))


def manifest(stage, root):
    return root / 'spark-operator/streaming' / (stage + '.yaml')


def inputs(root):
    import yaml
    records = {}
    for app, (stage, name) in APPS.items():
        raw = manifest(stage, root).read_bytes()
        doc = yaml.safe_load(raw)
        spec = doc['spec']
        if (doc['apiVersion'] != 'sparkoperator.k8s.io/v1beta2' or doc['kind'] != 'SparkApplication'
                or doc['metadata']['namespace'] != 'default' or doc['metadata']['name'] != name
                or spec['suspend'] is not True or spec['arguments'][:2] != ['--stage', stage]
                or spec['mainApplicationFile'] != 'local:///opt/data06/stream.py'
                or any('image' in spec[k] for k in ('driver', 'executor'))
                or any(k.endswith('.container.image') for k in spec.get('sparkConf', {}))
                or not re.fullmatch(re.escape(REPO) + r':spark-stream-sha-[0-9a-f]{7}@sha256:[0-9a-f]{64}', spec['image'])):
            raise ValueError('Unexpected SparkApplication or image override: ' + app)
        records[app] = {'previous': spec['image'], 'manifestSHA256': hashlib.sha256(raw).hexdigest()}
    return records


def verify(plan, root=K8S):
    if not selected(plan):
        return None
    subprocess.run([sys.executable, '-B', '-m', 'unittest', 'infra.test.spark_operator_test'], check=True)
    records = inputs(root)
    if 'spark' in plan['ci']['builds'] and not plan['review_required']:
        return {'commit': plan['head'], 'apps': records}
    return None


def release(checked, candidate, commit, digest, root=K8S):
    if (not re.fullmatch('[a-f0-9]{40}', commit) or checked['commit'] != commit
            or candidate['commit'] != commit or not re.fullmatch('sha256:[0-9a-f]{64}', digest)
            or set(checked['apps']) != set(APPS)):
        raise ValueError('Invalid Spark release inputs')
    image = f'{REPO}:spark-stream-sha-{commit[:7]}@{digest}'
    if candidate['images']['spark-stream']['image'] != image:
        raise ValueError('Spark digest or commit differs from publication receipt')
    apps = {}
    for app, (stage, name) in APPS.items():
        record = checked['apps'][app]
        raw = manifest(stage, root).read_bytes()
        if hashlib.sha256(raw).hexdigest() != record['manifestSHA256']:
            raise ValueError('Spark manifest changed after verification')
        apps[app] = {
            'kind': 'SparkApplication', 'namespace': 'default', 'name': name,
            'manifestSHA256': record['manifestSHA256'],
            'patch': [
                {'op': 'test', 'path': '/metadata/name', 'value': name},
                {'op': 'test', 'path': '/spec/suspend', 'value': True},
                {'op': 'test', 'path': '/spec/image', 'value': record['previous']},
                {'op': 'replace', 'path': '/spec/image', 'value': image},
            ]}
    return {'schema': 1, 'commit': commit, 'mode': 'review-only', 'applications': apps}


def spark_digest(plan):
    """Read the publication proof independently of the candidate being checked."""
    path = OUT / 'spark.digest'
    reused = plan.get('reused', {})
    if 'spark' not in reused:
        return path.read_text(encoding='ascii').strip()
    if path.exists() or path.is_symlink():
        raise ValueError('Duplicate Spark publication receipt')
    return receipt(plan['head'], reused['spark'], 'spark-stream')['digest']


def main(action, commit):
    plan = json.loads((OUT / 'plan.json').read_bytes())
    if plan['head'] != commit:
        raise ValueError('Spark plan and checkout differ')
    checked = OUT / 'operator-inputs.json'
    if action == 'verify':
        result = verify(plan)
        target = checked
    elif action == 'collect':
        if 'spark' not in plan['ci']['builds']:
            return
        if plan['review_required']:
            raise ValueError('Review-only builds cannot publish')
        result = release(json.loads(checked.read_bytes()), json.loads((OUT / 'candidate.json').read_bytes()),
                         commit, spark_digest(plan))
        target = OUT / 'spark-operator-release.json'
    else:
        raise ValueError('Unknown operation')
    if result:
        with target.open('x', encoding='utf8') as output:
            json.dump(result, output, indent=2)


if __name__ == '__main__':
    main(*sys.argv[1:])
