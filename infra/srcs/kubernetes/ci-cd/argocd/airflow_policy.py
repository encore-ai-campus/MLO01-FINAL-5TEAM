"""Airflow ConfigMap ownership shared by offline CI and the CD patch builder."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import PurePosixPath
import re


# GitOps imports these only from the external airflow-training ConfigMap.
# Keep them out of the legacy Argo patch and ignoreDifferences allowlist.
MATERIALS = 'ML_REPLAY_MATERIALS_PATH'
CHECKSUM = 'ML_REPLAY_MATERIALS_SHA256'
MARKER = 'ML_REPLAY_MATERIALS_SHA256_PATH'
EXPORT_KEYS = ('TRAINING_SOURCE', 'ML_REPLAY_COLLECT_CONFIG', 'ML_REPLAY_AUTO_EXPORT', 'ML_REPLAY_CATALOG_ROOT', 'ML_REPLAY_DATA_PATH', 'ML_REPLAY_POLICY_PATH')
MATERIAL_KEYS = (MATERIALS, CHECKSUM, MARKER, *EXPORT_KEYS)
SHARED = PurePosixPath('/opt/airflow/shared')
TRAINING_ROOT = SHARED / 'retraining'


# These fields follow the replay, storage volume or approved input, not the image.
RUNTIME_FIELDS = {
    'airflow-config': {'ML_RETRAINING_OUTPUT_ROOT'},
    'airflow-training': {
        'REPLAY_RUN_ID', 'REPLAY_FIRST_CUTOFF_UTC', 'REPLAY_INTERVAL_HOURS',
        'ML_RECOMMENDATION_INPUT_MANIFEST', 'ML_RECOMMENDATION_INPUT_SHA256',
        'ML_CONVERSION_RUN_SPEC', 'ML_CONVERSION_SAMPLES', 'ML_CONVERSION_SNAPSHOT',
        'ML_CONVERSION_SPEC_SHA256', 'MLFLOW_EXPERIMENT_ID',
    },
}


class PolicyError(ValueError):
    """Only fixed diagnostics, never Application values or the patch body."""


def material_file(value, root):
    """Check the container path lexically. Only the worker can inspect files on the PVC."""
    path = PurePosixPath(value)
    return (root in path.parents and '..' not in path.parts and '\\' not in value
            and value.isprintable() and str(path) == value == value.strip())


def material_root(data):
    # Mirror cutoff_inputs._mount without resolving any agent-local paths.
    fixed = [data.get(k) for k in ('ML_CONVERSION_RUN_SPEC', 'ML_RECOMMENDATION_INPUT_MANIFEST')]
    if not all(fixed):
        return TRAINING_ROOT
    if not all(material_file(p, SHARED) for p in fixed):
        return None
    return TRAINING_ROOT if all(material_file(p, TRAINING_ROOT) for p in fixed) else SHARED


def export_valid(data, run):
    if {'ML_EXPECTED_TRAINING_SOURCE', 'ML_EXPECTED_COLLECT_CONFIG'} & data.keys():
        return False
    history = data.get('TRAINING_SOURCE')
    if history and (history != str(TRAINING_ROOT / 'input/nov-full-20261212')
                    or run == 'nov-full-20261212' or not data.get('ML_REPLAY_COLLECT_CONFIG')):
        return False
    flag = data.get('ML_REPLAY_AUTO_EXPORT', '0')
    if 'ML_REPLAY_COLLECT_CONFIG' in data:
        plan = f'/opt/airflow/shared/retraining/plans/{run}.json'
        if flag != '1' or data['ML_REPLAY_COLLECT_CONFIG'] != plan:
            return False
    if flag == '0':
        return True
    root = f'/opt/airflow/shared/retraining/exports/{run}'
    paths = {f'{root}/_ml/{run}/{hour}/materials.json' for hour in ('00', 'HH')}
    source = data.get(MATERIALS)
    return (flag == '1' and data.get('ML_REPLAY_CATALOG_ROOT') == root
            and source in paths and data.get(MARKER) == source + '.sha256'
            and 'ML_REPLAY_DATA_PATH' not in data and 'ML_REPLAY_POLICY_PATH' not in data)


def materials_valid(data, schedule):
    if not export_valid(data, schedule.run):
        return False
    if not {MATERIALS, CHECKSUM, MARKER}.intersection(data):
        return True
    if (schedule.first != datetime(2019, 11, 27, tzinfo=timezone.utc)
            or schedule.interval != timedelta(hours=6) or (CHECKSUM in data) == (MARKER in data)):
        return False
    root = material_root(data)
    source = data.get(MATERIALS, '')
    if root is None or not material_file(source, root):
        return False
    if CHECKSUM in data:
        return bool(re.fullmatch('[0-9a-f]{64}', data[CHECKSUM]))
    marker = data[MARKER]
    return (material_file(marker, root) and source != marker
            and PurePosixPath(source) not in PurePosixPath(marker).parents
            and PurePosixPath(marker) not in PurePosixPath(source).parents)


def check_ignore_rules(rules, options):
    if (not isinstance(options, list) or
            [v for v in options if v.split('=', 1)[0] == 'RespectIgnoreDifferences']
            != ['RespectIgnoreDifferences=true']):
        raise PolicyError('Airflow requires RespectIgnoreDifferences=true')
    if not isinstance(rules, list) or len(rules) != len(RUNTIME_FIELDS):
        raise PolicyError('Unexpected Airflow ignoreDifferences scope')
    seen = set()
    for rule in rules:
        name = rule.get('name')
        if (name not in RUNTIME_FIELDS or name in seen or rule.get('namespace') != 'default'
                or rule.get('group', '') != '' or rule.get('kind') != 'ConfigMap'
                or set(rule) - {'group', 'kind', 'name', 'namespace', 'jsonPointers'}):
            raise PolicyError('Unexpected Airflow ignoreDifferences selector')
        seen.add(name)
        expected = {'/data/' + key for key in RUNTIME_FIELDS[name]}
        paths = rule.get('jsonPointers')
        if not isinstance(paths, list) or len(paths) != len(expected) or set(paths) != expected:
            raise PolicyError('Airflow ignoreDifferences must preserve only runtime inputs')


def protected_map(target):
    kind = target.get('kind', '')
    if kind and not re.fullmatch(r'[a-zA-Z0-9]+', kind):
        raise PolicyError('Use an explicit Airflow patch kind')
    if kind and kind != 'ConfigMap':
        return False
    name = target.get('name', '')
    if not re.fullmatch(r'[a-z0-9-]+', name):
        raise PolicyError('Use an explicit Airflow ConfigMap patch target')
    return name in RUNTIME_FIELDS or name == 'airflow-executor'


def check_paths(name, paths):
    allowed = {'/data/' + key for key in RUNTIME_FIELDS.get(name, ())}
    for path in paths:
        if path not in allowed and not path.startswith(('/metadata/labels/', '/metadata/annotations/')):
            raise PolicyError('Airflow ConfigMap patch overrides Git or the worker template')


def check_application(spec):
    check_ignore_rules(spec.get('ignoreDifferences'), spec.get('syncPolicy', {}).get('syncOptions'))
    # Argo CD applies Application overrides in addition to the files in Git.
    # The dedicated worker-release patch has its own image + commit validator.
    for entry in (spec['source'].get('kustomize') or {}).get('patches', []):
        target = entry.get('target') or {}
        if not protected_map(target):
            continue
        try:
            operations = json.loads(entry['patch'])
        except (ValueError, TypeError, KeyError):
            raise PolicyError('Expected JSON Patch for an Airflow configuration override') from None
        if not isinstance(operations, list) or any(
                not isinstance(op, dict) or op.get('op') not in ('add', 'replace', 'remove', 'test')
                or not isinstance(op.get('path'), str) for op in operations):
            raise PolicyError('Unsupported Airflow ConfigMap operation')
        check_paths(target['name'], [op['path'] for op in operations if op['op'] != 'test'])
