"""Register and verify trial bundles using a dedicated or shared MLflow registry and a trial S3 prefix."""
import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from hashlib import sha256
from importlib.util import find_spec
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import os

from ml.official_sample import read_training_report, validate_official_training
from ml.rec_model.relation_provenance import read_generation_report, relation_times, utc_time
from ml.conversion_model.models.logistic.bundle_registry import (
    ServingBundle, encode, object_bytes, purchase_payload, ready_model_version, submit_model_version,
)

VERSIONS = {'conversion_model': 'conversion', 'rec_model': 'rec'}
FEATURE_TRIAL_PREFIX = 'ml279-trial-'
FEATURE_TRIAL_RUN = os.environ.get('ML_FEATURE_TRIAL_RUN_ID')
REGISTRY_NAMES = {'conversion_model': 'rec_conversion', 'rec_model': 'rec_recommendation'}
if FEATURE_TRIAL_RUN is not None:
    # The publisher imports both maps. Never retarget them from DAG input or during a task.
    if not re.fullmatch(FEATURE_TRIAL_PREFIX + r'[A-Za-z0-9][A-Za-z0-9_-]*', FEATURE_TRIAL_RUN):
        raise ValueError('Invalid isolated feature trial run ID')
    REGISTRY_NAMES = {key: name + '_test_279' for key, name in REGISTRY_NAMES.items()}
MODEL_KEYS = {registered: key for key, registered in REGISTRY_NAMES.items()}
REQUIRED_TAGS = ('deploy_version', 'feature_version', 'dataset_version', 'train_cutoff_at', 'code_version')


def registry_metrics(metrics):
    """Keep source metric names in receipts; use explicit MLflow-compatible names on the wire."""
    aliases = {'recall@10': 'recall_at_10', 'ndcg@10': 'ndcg_at_10'}
    result = {}
    for original, value in metrics.items():
        name = aliases.get(original, original)
        if not isinstance(name, str) or not re.fullmatch(r'[\w.\- /:]+', name):
            raise ValueError('Unsupported MLflow metric name')
        if name in result:
            raise ValueError('Conflicting MLflow metric names')
        result[name] = value
    return result


def time_field(record, current, previous):
    if current in record and previous in record:
        if utc_time(record[current]) != utc_time(record[previous]):
            raise ValueError(f'Conflicting timestamps for {current}')
    return record.get(current, record.get(previous))


def training_cutoff(record):
    return time_field(record, 'train_cutoff_at', 'train_cutoff_time_utc')


def digest(data):
    return sha256(data).hexdigest()


def tags_for(name, receipt):
    name = MODEL_KEYS.get(name, name)
    tags = {key: receipt.get(key) for key in REQUIRED_TAGS}
    tags['train_cutoff_at'] = training_cutoff(receipt)
    tags['dataset_version'] = receipt.get('dataset_version', receipt.get('train_data_version'))
    if 'train_data_version' in receipt and tags['dataset_version'] != receipt['train_data_version']:
        raise ValueError('Conflicting dataset versions')
    if any(not isinstance(value, str) or not value.strip() for value in tags.values()):
        raise ValueError('Missing required MLflow tag')
    if not re.fullmatch(VERSIONS[name] + r'-\d{4}\.\d{2}\.\d{2}-[1-9]\d*', tags['deploy_version']):
        raise ValueError('Invalid deployment version')
    datetime.strptime(tags['deploy_version'].split('-')[1], '%Y.%m.%d')
    if not re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}', tags['code_version']):
        raise ValueError('code_version must be a full training Git commit')
    if datetime.fromisoformat(tags['train_cutoff_at']).utcoffset() != timedelta(0):
        raise ValueError('Training cutoff must be an actual UTC action timestamp')
    tables = receipt.get('input_tables')
    if not isinstance(tables, dict) or not tables:
        raise ValueError('Missing training input table versions')
    for table, version in tables.items():
        if not table or not (type(version) is int and version >= 0 or
                             isinstance(version, str) and re.fullmatch(r'[0-9a-f]{64}', version)):
            raise ValueError('Expected actual Delta versions or local snapshot checksums')
    metrics = receipt.get('metrics')
    if not isinstance(metrics, dict) or not metrics or any(type(v) not in (int, float) or not math.isfinite(v)
                                                           for v in metrics.values()):
        raise ValueError('Missing finite evaluation metrics')
    registry_metrics(metrics)
    return tags


def recommendation_contract():
    if find_spec('ml.rec_model.contracts') is not None:
        from ml.rec_model.contracts import FEATURES
        from ml.rec_model.price_inputs import PRICE_POLICY
    else:
        from reco.core import FEATURES
        from ml.rec_model.price_policy import PRICE_POLICY
    return FEATURES, PRICE_POLICY


def read_ranker(content, features):
    from scripts.lightgbm_artifact import load_booster_bytes
    ranker = load_booster_bytes(content, Path('ranker.txt'))
    if ranker.feature_name() != features:
        raise ValueError('Ranker feature order mismatch')
    return ranker


def recommendation_files(folder, receipt, relation, report_bytes):
    features, price_policy = recommendation_contract()
    report = json.loads(report_bytes)
    if report['features'] != features or report['price_policy'] != price_policy:
        raise ValueError('Unsupported recommendation inputs or price policy')
    contents = {key: (folder / key).read_bytes() for key in ('ranker.txt', 'policy.json')}
    contents['price-model.json'] = report_bytes
    for key in ('ranker.txt', 'policy.json'):
        if report['checksums'][key] != digest(contents[key]):
            raise ValueError(f'Recommendation checksum mismatch for {key}')
    read_ranker(contents['ranker.txt'], features)
    identity = report['training_input']['team_sample']['version']
    if receipt.get('sample_version') != identity or receipt['feature_version'] != report['input_code_version']:
        raise ValueError('Recommendation receipt differs from the training inputs')
    schema = {'features': features, 'dtype': 'float32', 'price_policy': price_policy,
              'input_code_version': report['input_code_version']}
    contents['feature_schema.json'] = encode(schema)
    settings = {'ranker_version': digest(contents['ranker.txt']), 'policy_version': digest(contents['policy.json']),
                'feature_schema_version': receipt['feature_version'], 'retriever_version': relation['retriever_version']}
    from ml.retraining.ranking_selection import SELECTION_FILES, validate_selection_artifacts
    present = {key for key in SELECTION_FILES if (folder / key).exists()}
    if present:
        if present != SELECTION_FILES:
            raise ValueError('Incomplete bundled ranking selection')
        contents.update({key: (folder / key).read_bytes() for key in sorted(present)})
        selection = validate_selection_artifacts(contents, settings['retriever_version'])
        if selection['rec_model_version'] != receipt['deploy_version']:
            raise ValueError('Ranking selection refers to another deployment version')
    return contents, settings


def training_files(name, folder, receipt, relation, *, report_bytes=None):
    if report_bytes is None:
        report_bytes = read_training_report(name, folder)
    if name == 'conversion_model':
        report = json.loads(report_bytes)
        if receipt['feature_version'] != report['input_version'] or receipt.get('sample_version') != report['sample']['version']:
            raise ValueError('Purchase receipt differs from the training inputs')
        training_commit = report.get('training_code', {}).get('git_commit')
        if training_commit and training_commit != receipt['code_version']:
            raise ValueError('Purchase receipt and training Git commits differ')
        cutoff = training_cutoff(report)
        if cutoff and utc_time(cutoff) != utc_time(training_cutoff(receipt)):
            raise ValueError('Purchase receipt and last training action differ')
        raw, bundle = purchase_payload(folder / 'logistic.json', report)
        files = {'purchase.json': raw}
        settings = {'input_version': bundle.input_version, 'coupon': [.1, .3]}
        actual = bundle.model.artifact_sha256
    else:
        files, settings = recommendation_files(folder, receipt, relation, report_bytes)
        actual = digest(files['ranker.txt'])
    if receipt.get('model_sha256') != actual:
        raise ValueError('Evaluation receipt does not match the trained model')
    return files, settings


class ExistingObjectConflict(ValueError):
    """A conditional write conflicted and the stored bytes differ."""


def put_once(s3, bucket, key, data):
    """Verify immutable bytes and return whether this call created the object."""
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=data, IfNoneMatch='*')
        created = True
    except s3.exceptions.ClientError as exc:
        if exc.response['ResponseMetadata']['HTTPStatusCode'] not in (409, 412):
            raise
        created = False
    if object_bytes(s3, bucket, key)[0] != data:
        if created:
            raise ValueError(f'S3 readback differs after write: {key}')
        raise ExistingObjectConflict(f'Existing S3 object differs: {key}')
    return created


def read_trial(s3, bucket, pointer, relation_status=None):
    """Exercise the service boundary without using MLflow or its local filesystem."""
    name = pointer.get('mlflow_model')
    name = MODEL_KEYS.get(name, name)
    if name not in VERSIONS or not re.fullmatch(VERSIONS[name] + r'-\d{4}\.\d{2}\.\d{2}-[1-9]\d*',
                                                pointer.get(f'{name}_version') or ''):
        raise ValueError('Missing model deployment version')
    raw, _ = object_bytes(s3, bucket, pointer['bundle_key'])
    if digest(raw) != pointer['bundle_sha256']:
        raise ValueError('S3 bundle checksum mismatch')
    if name == 'conversion_model':
        bundle = ServingBundle(raw)
        if pointer['settings'] != {'coupon': [.1, .3], 'input_version': bundle.input_version}:
            raise ValueError('Purchase settings mismatch')
        bundle.deploy_version = pointer['conversion_model_version']
        return bundle
    meta = json.loads(raw)
    if (pointer['settings'] != meta['settings']
            or meta['relation']['retriever_version'] != meta['settings']['retriever_version']):
        raise ValueError('Recommendation settings mismatch')
    if not relation_status or relation_status(meta['relation']) is not True:
        raise ValueError('Matching verified recommendation relation is required')
    prefix = pointer['bundle_key'].rsplit('/', 1)[0]
    required = {'ranker.txt', 'policy.json', 'price-model.json', 'feature_schema.json'}
    from ml.retraining.ranking_selection import SELECTION_FILES, validate_selection_artifacts
    declared = set(meta['checksums'])
    if declared not in (required, required | SELECTION_FILES):
        raise ValueError('Incomplete recommendation manifest')
    required = declared
    files = {}
    for key in required:
        files[key], _ = object_bytes(s3, bucket, f'{prefix}/{key}')
        if digest(files[key]) != meta['checksums'][key]:
            raise ValueError(f'Recommendation S3 checksum mismatch for {key}')
    features, price_policy = recommendation_contract()
    schema = json.loads(files['feature_schema.json'])
    report = json.loads(files['price-model.json'])
    if (schema != {'features': features, 'price_policy': price_policy, 'dtype': 'float32',
                   'input_code_version': meta['settings']['feature_schema_version']}
            or report['features'] != features or report['price_policy'] != price_policy
            or report['input_code_version'] != schema['input_code_version']
            or meta['settings']['ranker_version'] != digest(files['ranker.txt'])
            or meta['settings']['policy_version'] != digest(files['policy.json'])):
        raise ValueError('Incompatible recommendation policy or input schema')
    if SELECTION_FILES <= files.keys():
        selection = validate_selection_artifacts(files, meta['settings']['retriever_version'])
        if selection['rec_model_version'] != pointer['rec_model_version']:
            raise ValueError('Ranking selection refers to another deployment version')
    return read_ranker(files['ranker.txt'], features)


def verify_relation(export, verification, generation):
    boundary, last_action = relation_times(export, generation)
    if verification.get('status', 'passed') != 'passed' or ('result' in verification and 'status' not in verification):
        raise ValueError('Relation verification did not pass')
    if 'result' in verification:
        result = verification['result']
    else:
        result = verification  # stdout from the 49 importer
    checks = (verification.get('json_batch_matches') is True,
              verification.get('source_json_sha256') == export['checksums']['neighbors.json'],
              result['state'] == 'ready', result['retriever_version'] == export['retriever_version'],
              result['relation_rows'] == generation['support']['relations'],
              result['relation_csv_sha256'] == export['checksums']['item_neighbors.csv'],
              utc_time(time_field(result, 'data_cutoff_at', 'data_cutoff_utc')) == boundary,
              utc_time(training_cutoff(result)) == last_action)
    if not all(checks):
        raise ValueError('Relation readiness or timestamps do not match this export')
    return {**{key: result[key] for key in ('retriever_version', 'relation_rows', 'relation_csv_sha256')},
            'data_cutoff_at': boundary.isoformat(), 'train_cutoff_at': last_action.isoformat()}


def check_relation_cutoff(relation, receipt):
    if not isinstance(relation, dict):
        raise ValueError('Verified recommendation relation required')
    last = utc_time(training_cutoff(relation))
    if last >= utc_time(time_field(relation, 'data_cutoff_at', 'data_cutoff_utc')):
        raise ValueError('Last relation action must precede its exclusive cutoff')
    if last != utc_time(training_cutoff(receipt)):
        raise ValueError('Relation DB and rec_model MLflow training action times differ')


def probe_score(name, model):
    if name == 'conversion_model':
        features = {'sequence_actions': 2, 'same_product_view_run': 2, 'product_switch_rate': 0,
                    'returned_to_product': 0, 'last_pair': 'view_view_same', 'product_pattern': 'AA'}
        return model.predict(features)['purchase_probability']
    import numpy as np
    return float(model.predict(np.zeros((1, len(recommendation_contract()[0]))), num_threads=1)[0])


def check_registered_artifacts(client, uri, name, expected_files):
    from mlflow.artifacts import download_artifacts
    with TemporaryDirectory() as directory:
        path = Path(download_artifacts(artifact_uri=uri, dst_path=directory, tracking_uri=client.tracking_uri,
                                       registry_uri=client.tracking_uri))
        for filename, expected in expected_files.items():
            if (path / filename).read_bytes() != expected:
                raise ValueError(f'Registered artifact differs: {filename}')
        if name == 'conversion_model':
            model = ServingBundle((path / 'purchase.json').read_bytes())
        else:
            model = read_ranker((path / 'ranker.txt').read_bytes(), recommendation_contract()[0])
        return probe_score(name, model)


def alias_versions(registered):
    return {name: str(version) for name, version in registered.aliases.items()}


@contextmanager
def candidate_lock(bucket, registry_name, trial_id):
    """Session-scoped lock shared by registration, publication and candidate cleanup."""
    import psycopg
    with psycopg.connect(os.environ['REC_POSTGRES_DSN'], autocommit=True,
                         application_name=f'publish:{trial_id}'[:63],
                         keepalives_idle=20, keepalives_interval=5, keepalives_count=3) as db:
        db.execute("SET lock_timeout = '30s'")
        db.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))",
                   (f'model-publication/{bucket}/{registry_name}',))
        yield


def optional_object(s3, bucket, key):
    try:
        return object_bytes(s3, bucket, key)[0]
    except s3.exceptions.ClientError as exc:
        if exc.response['Error']['Code'] not in ('NoSuchKey', '404', 'NotFound'):
            raise
        return None


def _run_reservation(experiment_id, tags):
    return encode({'experiment_id': experiment_id, 'tags': tags})


def registration_run(s3, bucket, prefix, client, experiment_id, tags, metrics):
    """Reuse an interrupted run. An uncertain create must never issue another create."""
    from mlflow.entities import ViewType

    query = f"tags.trial_id = '{tags['trial_id']}' AND tags.deploy_version = '{tags['deploy_version']}'"
    runs = client.search_runs([experiment_id], query, run_view_type=ViewType.ALL, max_results=2)
    if len(runs) > 1 or getattr(runs, 'token', None):
        raise ValueError('Ambiguous MLflow registration runs')
    key = f'{prefix}/registration/run.json'
    reservation = _run_reservation(experiment_id, tags)
    if runs:
        run = runs[0]
        if (run.info.experiment_id != experiment_id or run.info.lifecycle_stage != 'active'
                or run.info.status not in ('RUNNING', 'FAILED')
                or any(run.data.tags.get(k) != v for k, v in tags.items())
                or any(metrics.get(k) != v for k, v in run.data.metrics.items())):
            raise ValueError('Interrupted registration run differs from the supplied evidence')
        # The original run must already own the reservation. Never adopt a similar run.
        if optional_object(s3, bucket, key) != reservation:
            raise ValueError('MLflow run reservation differs from the supplied evidence')
        return run
    if not put_once(s3, bucket, key, reservation):
        raise RuntimeError('MLflow run creation is unresolved. Check the reservation and MLflow before retrying.')
    return client.create_run(experiment_id, tags=tags)


def register_trial(s3, bucket, trial_id, client, experiment_id, name, folder, receipt, *, relation=None,
                   relation_status=None, shared=False, report_bytes=None, experiment_name=None):
    """Publish a verified trial pointer and candidate under the selected registry ownership policy."""
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', trial_id):
        raise ValueError('Invalid trial ID')
    if (FEATURE_TRIAL_RUN is not None or trial_id.startswith(FEATURE_TRIAL_PREFIX)
            or 'ML_FEATURE_TRIAL_RUN_ID' in os.environ or 'feature_trial' in receipt):
        from ml.retraining.feature_trial import isolated_run
        if not isolated_run(trial_id) or not shared or bucket != os.environ['MODEL_BUCKET']:
            raise ValueError('Feature trial requires the isolated shared worker')
        if MODEL_KEYS.get(name, name) == 'rec_model':
            from ml.retraining.feature_trial import definition
            expected = definition()
            if receipt.get('feature_trial') != expected or receipt.get('feature_version') != expected['version']:
                raise ValueError('Missing fitted trial feature definition')
    if experiment_id is None and (not isinstance(experiment_name, str) or not experiment_name.strip()):
        raise ValueError('An experiment ID or name is required')
    name = MODEL_KEYS.get(name, name)
    registry_name = REGISTRY_NAMES[name]
    tags = tags_for(name, receipt)
    if name == 'rec_model':
        check_relation_cutoff(relation, tags)
        if not relation_status or relation_status(relation) is not True:
            raise ValueError('Matching verified recommendation relation is required')
    import mlflow
    from mlflow.exceptions import MlflowException
    # MLflow 3.18 also consults the process registry URI when it resolves models:/.
    if client.tracking_uri != mlflow.get_registry_uri() or client.tracking_uri != mlflow.get_tracking_uri():
        raise ValueError('Trial requires matching client, tracking and registry URIs')
    files, settings = training_files(name, folder, receipt, relation, report_bytes=report_bytes)
    root = f'trials/{trial_id}/{name}'
    prefix = f'{root}/bundles/{tags["deploy_version"]}'
    entry = 'purchase.json'
    if name == 'rec_model':
        entry = 'manifest.json'
        files[entry] = encode({'checksums': {key: digest(data) for key, data in files.items()},
                               'settings': settings, 'relation': relation})
    # Include immutable provenance in the reservation. A conflicting retry never reuses another assessment.
    try:
        client.create_registered_model(registry_name, tags={} if shared else {'isolated_trial': trial_id})
    except MlflowException as exc:
        if exc.error_code != 'RESOURCE_ALREADY_EXISTS':
            raise
    registered = client.get_registered_model(registry_name)
    owner = registered.tags.get('isolated_trial')
    if (shared and owner is not None) or (not shared and owner != trial_id):
        raise ValueError('Use a separate test registry; another registry owner or trial uses this name')
    scope = {'trial_id': trial_id, 'registration_mode': 'shared_trial'} if shared else {}
    original_aliases = alias_versions(registered)
    production_before = original_aliases.get('production')
    put_once(s3, bucket, f'{prefix}/training-receipt.json', encode(receipt))
    for key, data in files.items():
        put_once(s3, bucket, f'{prefix}/{key}', data)
    manifest = {'mlflow_model': registry_name, f'{name}_version': tags['deploy_version'],
                'bundle_key': f'{prefix}/{entry}', 'bundle_sha256': digest(files[entry]), 'settings': settings}
    stored = read_trial(s3, bucket, manifest, relation_status)
    expected_files = {**files, 'training-receipt.json': encode(receipt), 'MLmodel': encode({'flavors': {
        'team_service_bundle': {'model': registry_name, 'entrypoint': entry, 'sha256': manifest['bundle_sha256']}}})}
    version = ready_model_version(client, registry_name, manifest['bundle_sha256'], match_tags=scope)
    metrics = registry_metrics(receipt['metrics'])
    run_tags = {**tags, 'trial_id': trial_id, 'bundle_sha256': manifest['bundle_sha256'],
                'receipt_sha256': digest(expected_files['training-receipt.json'])}
    candidate = original_aliases.get('candidate')
    if candidate is not None and (version is None or candidate != str(version.version)):
        raise ValueError('A different candidate already awaits review')
    if version is None:
        if optional_object(s3, bucket, f'{prefix}/registration/{registry_name}.json') is not None:
            raise RuntimeError('MLflow registration is unresolved. Check the version reservation before retrying.')
        # Resolve the experiment only after immutable writes and candidate checks.
        # A conflicting conditional S3 write must not leave an empty experiment.
        if experiment_id is None:
            try:
                experiment_id = client.create_experiment(experiment_name)
            except MlflowException as exc:
                if exc.error_code != 'RESOURCE_ALREADY_EXISTS':
                    raise
                experiment_id = client.get_experiment_by_name(experiment_name).experiment_id
        run = registration_run(s3, bucket, prefix, client, experiment_id, run_tags, metrics)
        run_id = run.info.run_id
        try:
            for key, value in metrics.items():
                if key not in run.data.metrics:
                    client.log_metric(run_id, key, value)
            with TemporaryDirectory() as folder:
                out = Path(folder)
                for key, data in expected_files.items():
                    (out / key).write_bytes(data)
                client.log_artifacts(run_id, str(out), 'model')
            source = client.get_run(run_id).info.artifact_uri.rstrip('/') + '/model'
            version = submit_model_version(s3, bucket, manifest, client, registry_name, source,
                                           tags={**tags, **scope}, run_id=run_id, match_tags=scope)
            if version.run_id != run_id:
                raise ValueError('Registered version belongs to another MLflow run')
        except Exception as error:
            try:
                client.set_terminated(run_id, status='FAILED')
            except Exception as termination_error:
                raise error from termination_error
            raise
    elif experiment_id is None:
        # A ready version must belong to the named experiment. Never create one on this path.
        experiment = client.get_experiment_by_name(experiment_name)
        if experiment is None:
            raise ValueError('Registered trial experiment not found')
        experiment_id = experiment.experiment_id
    recorded = client.get_run(version.run_id)
    reservation = optional_object(s3, bucket, f'{prefix}/registration/run.json')
    # Before run reservations, completed runs carried only the common tags and trial ID.
    if (recorded.info.status == 'FINISHED'
            and not {'bundle_sha256', 'receipt_sha256'}.intersection(recorded.data.tags)
            and reservation is None):
        run_tags = {**tags, 'trial_id': trial_id}
    elif reservation != _run_reservation(experiment_id, run_tags):
        raise ValueError('Registered trial provenance differs from the run reservation')
    if (recorded.info.experiment_id != experiment_id or recorded.info.lifecycle_stage != 'active'
            or recorded.data.metrics != metrics
            or any(version.tags.get(k) != v for k, v in tags.items())
            or any(recorded.data.tags.get(k) != v for k, v in run_tags.items())):
        raise ValueError('Registered trial provenance differs from the supplied evidence')
    manifest['mlflow_version'] = str(version.version)
    manifest['transition_id'] = digest(encode(manifest))
    key = f'{root}/current.json'
    uri = f"models:/{registry_name}/{version.version}"
    score = check_registered_artifacts(client, uri, name, expected_files)
    if not math.isfinite(score) or score != probe_score(name, stored):
        raise ValueError('Registered model prediction differs from the trial bundle')
    if recorded.info.status != 'FINISHED':
        # The server may have registered a READY version before the worker lost the reply.
        if recorded.info.status not in ('RUNNING', 'FAILED'):
            raise ValueError('Cannot resume an unrelated MLflow registration run')
        client.set_terminated(version.run_id)
    guard = candidate_lock(bucket, registry_name, trial_id) if shared else nullcontext()
    with guard:
        aliases = alias_versions(client.get_registered_model(registry_name))
        if (aliases.get('candidate') not in (candidate, manifest['mlflow_version'])
                or aliases.get('production') != production_before):
            raise RuntimeError('Registry aliases changed during verification')
        completion_key = f'{root}/candidate-verified.json'
        completion = encode({'models_uri': uri, 'transition_id': manifest['transition_id']})
        previous = optional_object(s3, bucket, completion_key)
        if previous is not None:
            if previous != completion or aliases.get('candidate') != manifest['mlflow_version']:
                raise ValueError('Completed trial candidate was changed or released')
        if production_before == manifest['mlflow_version']:
            raise ValueError('This trial version is already in production')
        put_once(s3, bucket, key, encode(manifest))
        if aliases.get('candidate') != manifest['mlflow_version']:
            client.set_registered_model_alias(registry_name, 'candidate', manifest['mlflow_version'])
        alias = client.get_model_version_by_alias(registry_name, 'candidate')
        current = json.loads(object_bytes(s3, bucket, key)[0])
        if str(alias.version) != current['mlflow_version'] or alias.tags['deploy_version'] != current[f'{name}_version']:
            raise ValueError('S3 pointer and trial MLflow alias differ')
        read_trial(s3, bucket, current, relation_status)
        production_after = alias_versions(client.get_registered_model(registry_name)).get('production')
        if production_after != production_before:
            raise RuntimeError('Production changed during candidate registration')
        put_once(s3, bucket, completion_key, completion)
    return {**current, 'current_key': key, 'run_id': version.run_id, 'tags': tags,
            'metrics': dict(receipt['metrics']), 'mlflow_metrics': recorded.data.metrics,
            'alias': 'candidate', 'models_uri': uri, 'probe_score': score,
            'production_before': production_before, 'production_after': production_after}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-name', required=True, choices=(*MODEL_KEYS, *VERSIONS))
    parser.add_argument('--training-folder', required=True, type=Path)
    parser.add_argument('--receipt', required=True, type=Path)
    parser.add_argument('--trial-id', required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--trial-tracking-uri', help='Dedicated registry owned by this isolated trial; verify then set candidate')
    mode.add_argument('--shared-tracking-uri', help='Shared team registry; verify the version, then set candidate')
    parser.add_argument('--bucket', required=True)
    parser.add_argument('--relation-export', type=Path)
    parser.add_argument('--relation-check', type=Path)
    args = parser.parse_args()
    args.model_name = MODEL_KEYS.get(args.model_name, args.model_name)
    if args.model_name == 'rec_model' and not (args.relation_export and args.relation_check):
        parser.error('Recommendation needs the matching relation export manifest and its ready check')
    if args.model_name == 'conversion_model' and (args.relation_export or args.relation_check):
        parser.error('Relation evidence belongs to the recommendation model')
    def checked_relation():
        generation = read_generation_report(args.relation_export.parent)
        return verify_relation(json.loads(args.relation_export.read_bytes()),
                               json.loads(args.relation_check.read_bytes()), generation)

    receipt = json.loads(args.receipt.read_bytes())
    report_bytes = read_training_report(args.model_name, args.training_folder)
    validate_official_training(args.model_name, args.training_folder, receipt, report_bytes=report_bytes)
    tags = tags_for(args.model_name, receipt)
    relation = checked_relation() if args.model_name == 'rec_model' else None
    if relation is not None:
        check_relation_cutoff(relation, tags)

    training_files(args.model_name, args.training_folder, receipt, relation, report_bytes=report_bytes)
    import boto3
    import mlflow
    uri = args.shared_tracking_uri or args.trial_tracking_uri
    mlflow.set_tracking_uri(uri)
    mlflow.set_registry_uri(uri)
    client = mlflow.MlflowClient(tracking_uri=uri, registry_uri=uri)
    experiment = 'bundle-verification-' + args.trial_id
    result = register_trial(boto3.client('s3'), args.bucket, args.trial_id, client, None,
                            args.model_name, args.training_folder, receipt,
                            relation=relation, relation_status=lambda expected: checked_relation() == expected,
                            shared=bool(args.shared_tracking_uri), report_bytes=report_bytes,
                            experiment_name=experiment)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
