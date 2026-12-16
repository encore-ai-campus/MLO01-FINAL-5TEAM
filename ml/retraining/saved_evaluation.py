"""Prepare or score a pinned saved ranker; never train, register or publish a model."""

import argparse
from datetime import datetime, timezone
from hashlib import file_digest
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from time import perf_counter

from ml.retraining.evaluation_provenance import commit_value, saved_input_scope
from ml.retraining.recommendation_stages import RecommendationStages, verified_candidate


FORMAT = 'saved-recommendation-evaluation-v1'
CODE_FORMAT = 'ml-evaluation-code-v1'


def checksum(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def checked(ref):
    if (not isinstance(ref, dict) or set(ref) != {'path', 'sha256'}
            or not isinstance(ref['path'], str) or not Path(ref['path']).is_absolute()
            or checksum(ref['path']) != ref['sha256']):
        raise ValueError('Evaluation artifact checksum or absolute path differs')
    return Path(ref['path'])


def load(ref):
    return json.loads(checked(ref).read_bytes())


def write_new(path, value):
    path = Path(path)
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
    with path.open('xb') as stream:
        stream.write(raw)
    return {'path': str(path.resolve()), 'sha256': checksum(path)}


def source_snapshot(root):
    root = Path(root).resolve()
    paths = set()
    for relative in ('ml/retraining', 'ml/rec_model', 'data-pipeline/reco', 'libs/features'):
        paths.update(p for p in (root / relative).rglob('*.py')
                     if 'tests' not in p.relative_to(root).parts and '__pycache__' not in p.parts)
    paths.add(root / 'data-pipeline/audit_2pct.py')
    if not paths or any(not p.is_file() for p in paths):
        raise ValueError('Evaluation source tree is incomplete')
    return {p.relative_to(root).as_posix(): checksum(p) for p in sorted(paths)}


def code_receipt(root):
    """Only a real Git tree whose exact source bytes match HEAD can attest a release."""
    root = Path(root).resolve()
    git = ['git', '-c', 'safe.directory=' + str(root), '-C', str(root), '-c', 'core.quotepath=false']
    git_env = dict(os.environ)
    actual_root = Path(subprocess.check_output(git + ['rev-parse', '--show-toplevel'],
                       text=True, encoding='utf-8', env=git_env).strip()).resolve()
    if actual_root != root:
        raise ValueError('Expected the real Git checkout root')
    commit = commit_value(subprocess.check_output(git + ['rev-parse', 'HEAD'],
                          text=True, encoding='utf-8', env=git_env).strip())
    files = source_snapshot(root)
    archive = tarfile.open(fileobj=io.BytesIO(subprocess.check_output(git + ['archive', commit], env=git_env)))
    tracked = {m.name: archive.extractfile(m).read() for m in archive.getmembers() if m.isfile()}
    from hashlib import sha256
    if any(name not in tracked or sha256(tracked[name]).hexdigest() != value for name, value in files.items()):
        raise ValueError('Evaluation source is uncommitted or differs from Git HEAD')
    return {'format': CODE_FORMAT, 'git_commit': commit, 'files_sha256': files}


def verified_execution_code(spec, root):
    if 'evaluation_code_receipt' not in spec:
        raise ValueError('Bind a committed evaluation code receipt before execution')
    receipt = load(spec['evaluation_code_receipt'])
    if (receipt.get('format') != CODE_FORMAT or receipt.get('files_sha256') != spec['evaluation_sources']
            or source_snapshot(root) != receipt['files_sha256']):
        raise ValueError('Evaluation code bytes differ from the pinned committed source')
    from ml.retraining.steps import training_commit
    commit = training_commit({'code_version': commit_value(receipt.get('git_commit'))})
    # A checkout must prove HEAD, even if an image-version environment variable is set.
    if (Path(root) / '.git').exists():
        if code_receipt(root) != receipt:
            raise ValueError('Running Git checkout differs from the evaluation code receipt')
    elif not os.environ.get('ML_TRAINING_GIT_COMMIT'):
        raise ValueError('A runtime without Git requires the actual image Git commit')
    for name, module in tuple(sys.modules.items()):
        if (name == 'audit_2pct' or name.startswith(('ml.retraining.', 'ml.rec_model.', 'reco.', 'libs.features.'))):
            path = getattr(module, '__file__', None)
            if path and not Path(path).resolve().is_relative_to(Path(root).resolve()):
                raise ValueError('Loaded evaluation module is outside the verified checkout: ' + name)
    return commit


def origin_files(spec):
    if not Path(spec['origin_root']).is_absolute():
        raise ValueError('Expected an absolute original run directory')
    root = Path(spec['origin_root']).resolve()
    files = spec['origin_files']
    if not root.is_absolute() or not isinstance(files, dict):
        raise ValueError('Expected the pinned original run directory')
    for name, expected in files.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or checksum(path) != expected:
            raise ValueError('Original saved run artifact differs: ' + name)
    required = {'rec_model/' + name for name in ('request.json', 'selection.json', 'candidate-id.json',
                'candidate/training.json', 'candidate/ranker.txt', 'publication.json', 'relation.json')}
    if not required <= files.keys():
        raise ValueError('Saved evaluation lacks required pinned training artifacts')
    return root


def validate_spec(spec, root):
    if spec.get('format') != FORMAT or spec.get('task') != 'rec_model.compare':
        raise ValueError('Only recommendation comparison may resume')
    counts = spec.get('expected_counts', {})
    if (set(counts) != {'requests', 'requests_with_truth', 'request_id_order_sha256'}
            or type(counts['requests']) is not int or type(counts['requests_with_truth']) is not int
            or not 0 <= counts['requests_with_truth'] <= counts['requests']
            or not isinstance(counts['request_id_order_sha256'], str)
            or not re.fullmatch(r'[0-9a-f]{64}', counts['request_id_order_sha256'])):
        raise ValueError('Expected pinned evaluation request counts and order digest')
    origin = origin_files(spec)
    context = json.loads((origin / 'rec_model/request.json').read_bytes())
    candidate = json.loads((origin / 'rec_model/candidate-id.json').read_bytes())
    publication = json.loads((origin / 'rec_model/publication.json').read_bytes())
    from ml.rec_model.lineage import input_code_receipt
    from reco.core import FEATURES
    from ml.rec_model.price_policy import PRICE_POLICY
    if (context.get('model') != 'rec_model' or context.get('run_id') != spec['origin_run_id']
            or context.get('code_version') != spec['training_code_version']
            or publication['feature_version'] != spec['input_code_version']
            or input_code_receipt()['input_code_version'] != spec['input_code_version']
            or source_snapshot(root) != spec['evaluation_sources']):
        raise ValueError('Original identity or current candidate-input code differs')
    binding = {k: context[k] for k in ('run_id', 'current_version', 'sample_version', 'snapshot_id', 'delta_versions', 'cutoff_utc')}
    identity, training, _ = verified_candidate(origin / 'rec_model/candidate', FEATURES,
        {**binding, 'code_version': spec['training_code_version'], 'features': FEATURES,
         'price_policy': PRICE_POLICY, 'layout': 'dev', 'input_route': 'team',
         'reconstruction': 'prepare_team_training_request'})
    if (identity != spec['training_candidate_id'] or candidate['training_candidate_id'] != identity
            or training['ranker_sha256'] != spec['model_sha256']
            or candidate['deploy_version'] != spec['deploy_version']
            or publication['deploy_version'] != spec['deploy_version']):
        raise ValueError('Pinned saved candidate differs from the trained model')
    checked(spec['input_manifest'])
    if context.get('ml_input_binding', {}).get('manifest', spec['input_manifest']) != spec['input_manifest']:
        raise ValueError('Saved context refers to another input manifest')
    selected = json.loads((origin / 'rec_model/selection.json').read_bytes())
    from ml.retraining.recommendation_stages import digest_json
    if (training['selection_sha256'] != digest_json(selected)
            or training['sample_user_list_sha256'] != selected['sample_user_list_sha256']):
        raise ValueError('Saved training selection or sample differs')
    if spec.get('bootstrap') != {'repeats': 1000, 'seed': training['seed']}:
        raise ValueError('Preserve the original evaluation bootstrap settings')
    destination = Path(spec['output_directory'])
    base = origin / 'rec_model/evaluation-resume'
    if (not destination.is_absolute() or not destination.resolve().is_relative_to(base.resolve())
            or destination.resolve() == base.resolve() or destination.exists()):
        raise ValueError('Use a new evaluation-only output directory inside the original run')
    return origin, context, candidate, destination


def make_plan(origin, manifest, output, sources, *, model_sha256, training_record_sha256):
    """Pin independently checked origin hashes and source bytes without running evaluation."""
    origin = Path(origin).resolve()
    if (checksum(origin / 'rec_model/candidate/ranker.txt') != model_sha256
            or checksum(origin / 'rec_model/candidate/training.json') != training_record_sha256):
        raise ValueError('Original model or training record differs from the supplied evidence')
    context = json.loads((origin / 'rec_model/request.json').read_bytes())
    training = json.loads((origin / 'rec_model/candidate/training.json').read_bytes())
    candidate = json.loads((origin / 'rec_model/candidate-id.json').read_bytes())
    publication = json.loads((origin / 'rec_model/publication.json').read_bytes())
    checked(manifest)
    from ml.retraining.recommendation_inputs import FrozenRecommendationInputs
    inputs = FrozenRecommendationInputs(manifest['path'], manifest['sha256'], origin.parent)
    rows = [row for row in inputs.requests() if row['split'] == 'evaluation']
    from hashlib import sha256
    counts = {'requests': len(rows), 'requests_with_truth': sum(bool(row['eligible_purchase_ids']) for row in rows),
              'request_id_order_sha256': sha256(('\n'.join(row['request_id'] for row in rows)+'\n').encode()).hexdigest()}
    files = {}
    for path in sorted(origin.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(origin)
        if 'evaluation-resume' not in relative.parts and not any(p.startswith('tmp') for p in relative.parts):
            files[relative.as_posix()] = checksum(path)
    return {'format': FORMAT, 'task': 'rec_model.compare', 'origin_run_id': context['run_id'],
        'origin_root': str(origin), 'origin_files': files, 'training_code_version': commit_value(context['code_version']),
        'training_candidate_id': candidate['training_candidate_id'], 'deploy_version': candidate['deploy_version'],
        'model_sha256': model_sha256, 'input_code_version': publication['feature_version'],
        'input_manifest': manifest, 'output_directory': str(Path(output).resolve()),
        'evaluation_sources': sources, 'expected_counts': counts,
        'bootstrap': {'repeats': 1000, 'seed': training['seed']}}


def bind_code(spec, ref):
    receipt = load(ref)
    if receipt.get('format') != CODE_FORMAT or receipt.get('files_sha256') != spec['evaluation_sources']:
        raise ValueError('Committed code receipt differs from the prepared source snapshot')
    commit_value(receipt.get('git_commit'))
    if 'evaluation_code_receipt' in spec:
        raise ValueError('Do not overwrite an already bound evaluation code receipt')
    return {**spec, 'evaluation_code_receipt': ref}


def check_resume(spec, root):
    """No scoring or output directory creation; report release and resource prerequisites."""
    origin, context, _, destination = validate_spec(spec, root)
    from ml.retraining.resource_usage import snapshot
    memory = snapshot()
    result = {'origin_run_id': context['run_id'], 'model_sha256': spec['model_sha256'],
              'model_and_pinned_files_verified': True, 'evaluation_executed': False,
              'code_receipt_bound': 'evaluation_code_receipt' in spec,
              'full_input_gate_verified': False, 'output_exists': destination.exists(),
              'scheduling_review_required': True,
              'memory_limit_bytes': memory['cgroup_limit_bytes'],
              'memory_protection_ready': (type(memory['cgroup_limit_bytes']) is int
                                          and memory['cgroup_limit_bytes'] > 0 and not memory['errors'])}
    if result['code_receipt_bound']:
        commit = verified_execution_code(spec, root)
        from ml.retraining.recommendation_inputs import FrozenRecommendationInputs
        inputs = FrozenRecommendationInputs(spec['input_manifest']['path'], spec['input_manifest']['sha256'], origin.parent)
        with saved_input_scope(context, commit):
            if inputs._selected_input(context) != json.loads((origin/'rec_model/selection.json').read_bytes()):
                raise ValueError('Original frozen selection differs')
            inputs.verify_inputs(context)
            rows = [r for r in inputs.requests() if r['split']=='evaluation']
            from hashlib import sha256
            actual = {'requests':len(rows),'requests_with_truth':sum(bool(r['eligible_purchase_ids']) for r in rows),
                      'request_id_order_sha256':sha256(('\n'.join(r['request_id'] for r in rows)+'\n').encode()).hexdigest()}
            if actual != spec['expected_counts']:
                raise ValueError('Frozen evaluation request count/order differs')
        result.update(full_input_gate_verified=True, evaluation_code_version=commit,
                      training_code_version=context['code_version'], evaluation_counts=actual)
    result['ml_preflight_passed'] = bool(result['full_input_gate_verified'] and result['memory_protection_ready'])
    return result


def execute_saved(spec, root):
    """The only scoring entry: code proof and finite memory protection precede heavy reads."""
    evaluation_commit = verified_execution_code(spec, root)
    from ml.retraining.resource_usage import snapshot
    before = snapshot()
    if (type(before['cgroup_limit_bytes']) is not int or before['cgroup_limit_bytes'] <= 0
            or before.get('errors')):
        raise ValueError('A readable finite container memory limit is required before saved evaluation')
    origin, context, candidate, destination = validate_spec(spec, root)
    from ml.retraining.recommendation_inputs import FrozenRecommendationInputs
    from ml.retraining.recommendation_worker import PolicyInputs
    from ml.retraining.steps import recommendation_decision, validate_training_input
    from ml.retraining.recommendation_stages import digest_json
    manifest = spec['input_manifest']
    inputs = FrozenRecommendationInputs(manifest['path'], manifest['sha256'], origin.parent)
    selected = json.loads((origin / 'rec_model/selection.json').read_bytes())
    publication = json.loads((origin / 'rec_model/publication.json').read_bytes())
    destination.mkdir(parents=True, exist_ok=False)
    execution = {'format': FORMAT, 'origin_run_id': context['run_id'],
        'training_code_version': context['code_version'], 'evaluation_code_version': evaluation_commit,
        'evaluation_sources': spec['evaluation_sources'], 'input_code_version': spec['input_code_version'],
        'model_sha256': spec['model_sha256'], 'origin_files': spec['origin_files'],
        'input_manifest': manifest, 'started_at_utc': datetime.now(timezone.utc).isoformat(),
        'registration': False, 'service_switch': False, 'before': before, 'outcome': 'failed'}
    start = perf_counter()
    try:
        with saved_input_scope(context, evaluation_commit):
            if inputs._selected_input(context) != selected:
                raise ValueError('Original frozen selection differs')
            validate_training_input(context, selected)
            inputs.verify_inputs(context)
            stage = RecommendationStages(destination, PolicyInputs(inputs, publication['policy']),
                saved_candidate_directory=origin / 'rec_model/candidate',
                repeats=spec['bootstrap']['repeats'], seed=spec['bootstrap']['seed'])
            report = stage.compare(context, candidate['training_candidate_id'])
            report = {**report, 'training_candidate_id': candidate['training_candidate_id'],
                      'candidate_version': candidate['deploy_version']}
            if any(report['bundle']['ndcg'][key] != spec['expected_counts'][key]
                   for key in ('requests','requests_with_truth')):
                raise ValueError('Evaluated request counts differ from the pinned preparation')
            decision = recommendation_decision(report, context['targets'])
        origin_files(spec)
        verified_execution_code(spec, root)
        write_new(destination / 'comparison.json', report)
        execution.update(outcome='success', decision=decision,
                         report_sha256=digest_json(report), comparison_sha256=checksum(destination / 'comparison.json'))
        return report
    finally:
        execution.update(elapsed_seconds=perf_counter()-start, after=snapshot(),
                         finished_at_utc=datetime.now(timezone.utc).isoformat())
        write_new(destination / 'evaluation-execution.json', execution)


def configured_compare(context, candidate):
    """Used only by the existing compare callback; no DAG or publishing changes."""
    ref = {'path': os.environ['ML_RECOMMENDATION_EVALUATION_RESUME_SPEC'],
           'sha256': os.environ['ML_RECOMMENDATION_EVALUATION_RESUME_SHA256']}
    spec = load(ref)
    root = Path(__file__).resolve().parents[2]
    origin, saved, expected, _ = validate_spec(spec, root)
    if saved != context or candidate != expected['deploy_version']:
        raise ValueError('Airflow comparison differs from the pinned original request or candidate')
    return execute_saved(spec, root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    receipt = commands.add_parser('code-receipt')
    receipt.add_argument('--source-root', type=Path, required=True)
    receipt.add_argument('--output', type=Path, required=True)
    check = commands.add_parser('check')
    check.add_argument('--spec', type=Path, required=True)
    check.add_argument('--sha256', required=True)
    make = commands.add_parser('prepare')
    make.add_argument('--origin-root', type=Path, required=True)
    make.add_argument('--input-manifest', type=Path, required=True)
    make.add_argument('--manifest-sha256', required=True)
    make.add_argument('--model-sha256', required=True)
    make.add_argument('--training-record-sha256', required=True)
    make.add_argument('--output-directory', type=Path, required=True)
    make.add_argument('--plan', type=Path, required=True)
    bind = commands.add_parser('bind-code')
    for key in ('spec', 'code-receipt', 'output'):
        bind.add_argument('--' + key, type=Path, required=True)
    bind.add_argument('--spec-sha256', required=True)
    bind.add_argument('--code-receipt-sha256', required=True)
    args = parser.parse_args()
    if args.action == 'code-receipt':
        print(json.dumps(write_new(args.output, code_receipt(args.source_root))))
    elif args.action == 'prepare':
        root = Path(__file__).resolve().parents[2]
        spec = make_plan(args.origin_root, {'path': str(args.input_manifest.resolve()), 'sha256': args.manifest_sha256},
            args.output_directory, source_snapshot(root), model_sha256=args.model_sha256,
            training_record_sha256=args.training_record_sha256)
        validate_spec(spec, root)
        print(json.dumps(write_new(args.plan, spec)))
    elif args.action == 'bind-code':
        spec = load({'path': str(args.spec.resolve()), 'sha256': args.spec_sha256})
        ref = {'path': str(args.code_receipt.resolve()), 'sha256': args.code_receipt_sha256}
        print(json.dumps(write_new(args.output, bind_code(spec, ref))))
    else:
        spec = load({'path': str(args.spec.resolve()), 'sha256': args.sha256})
        print(json.dumps(check_resume(spec, Path(__file__).resolve().parents[2])))


if __name__ == '__main__':
    main()
