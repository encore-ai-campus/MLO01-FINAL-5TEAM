"""Shared lineage checks for newly trained team-input rankers (177 and 220)."""

import ast
from hashlib import sha256
import importlib
import json
from pathlib import Path
import re
import subprocess
import sys

import lightgbm as lgb

from reco.core import FEATURES, timestamp
from .input_contract import checksum
from .price_policy import PRICE_POLICY

INPUT_VERSION_SCHEME = 'team-candidate-inputs-v1'
INPUT_MODULES = {
    'libs.features.recommendation_interest': (),
    'libs.features.product_category': (),
    'reco.core': ('Event', 'State', 'generate', 'starts_new_session'),
    'reco.prior_interest': (),
    'ml.rec_model.price_policy': ('PriceState', 'prior_visit_limit'),
    'ml.rec_model.data_prep.team_sessions': (),
    'ml.rec_model.candidates.team_context': (),
    'ml.rec_model.candidates.team_prior_interest': (),
    'ml.rec_model.price_inputs.team_training': (),
    'ml.rec_model.price_inputs.team_handoff': ('historical_events',),
    'ml.rec_model.inference': ('_RequestRelationRows', 'request_team_candidates'),
}


def input_code_receipt():
    """Fingerprint candidate/feature sources, independently of paths and CRLF."""
    sources = {}
    dump_options = {'include_attributes': False}
    if sys.version_info >= (3, 13):
        # Preserve Python 3.12's explicit empty-list fields in existing receipts.
        dump_options['show_empty'] = True
    for name, definitions in INPUT_MODULES.items():
        module = importlib.import_module(name)
        tree = ast.parse(Path(module.__file__).read_text(encoding='utf-8-sig'))
        if definitions:
            selected = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign))
                        or isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in definitions]
            found = {node.name for node in selected if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
            if found != set(definitions):
                raise ValueError(f'Missing candidate input definition in {name}')
            tree = ast.Module(body=selected, type_ignores=[])
        # Source formatting and comment changes do not alter the input contract.
        sources[name] = sha256(ast.dump(tree, **dump_options).encode()).hexdigest()
    digest = sha256(json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return {'input_route': 'team', 'input_version_scheme': INPUT_VERSION_SCHEME,
            'input_code_version': digest, 'input_code_sources': sources}


def training_code_receipt():
    """Record loaded project source files; report HEAD only when every file matches it."""
    root = Path(__file__).resolve().parents[2]
    paths = {Path(__file__).resolve()}
    external = []
    for name, module in sys.modules.copy().items():
        if (name in ('audit_2pct', 'reco', 'ml.rec_model', 'scripts', 'libs.features')
                or name.startswith(('reco.', 'ml.rec_model.', 'scripts.', 'libs.features.'))) and '.tests.' not in name:
            filename = getattr(module, '__file__', None)
            if filename and Path(filename).suffix == '.py':
                path = Path(filename).resolve()
                if path.is_relative_to(root):
                    paths.add(path)
                else:
                    external.append(name)
    files = {path.relative_to(root).as_posix(): checksum(path) for path in sorted(paths)}
    commit = None
    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.DEVNULL).decode().strip()
    try:
        if not external and Path(git('rev-parse', '--show-toplevel')).resolve() == root:
            head = git('rev-parse', '--verify', 'HEAD')
            git('ls-files', '--error-unmatch', '--', *files)
            git('diff', '--quiet', head, '--', *files)
            commit = head
    except (OSError, subprocess.CalledProcessError):
        pass
    return {'git_commit': commit, 'files_sha256': files,
            'source_sha256': sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}


def validate_label_cutoff(manifest):
    """Validate the recorded label upper bound, not an artifact signature."""
    from datetime import datetime, timedelta, timezone

    def instant(value):
        if not isinstance(value, str):
            raise ValueError('label_cutoff_at needs an explicit UTC timestamp')
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.utcoffset() != timedelta(0):
            raise ValueError('label_cutoff_at needs an explicit UTC timestamp')
        return parsed

    try:
        windows = manifest['windows']
        if windows != {'rank_train': ['2019-10-08', '2019-10-25'],
                       'validation': ['2019-10-25', '2019-11-01']}:
            raise ValueError('label_cutoff_at differs from the official 170 windows')
        end = datetime.fromisoformat(windows['rank_train'][1]).replace(tzinfo=timezone.utc)
        cutoff = instant(manifest['label_cutoff_at'])
        if cutoff != end:
            raise ValueError('label_cutoff_at differs from the training label upper bound')
        if 'label_cutoff_time_utc' in manifest and instant(manifest['label_cutoff_time_utc']) != cutoff:
            raise ValueError('Conflicting label_cutoff_at values')
        policy = manifest['policy']
        if type(policy['session_gap_seconds']) is not int or policy['session_gap_seconds'] != 1800 or policy['session_gap_boundary'] != 'over':
            raise ValueError('label_cutoff_at requires the agreed session closure rule')
        last = instant(manifest['requests']['rank_train']['last_raw_session_event_for_rankable_groups_utc'])
        start = datetime.fromisoformat(windows['rank_train'][0]).replace(tzinfo=timezone.utc)
        if last < start or last + timedelta(seconds=1801) > cutoff:
            raise ValueError('label_cutoff_at precedes the training label availability')
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError('Incomplete label_cutoff_at evidence') from exc
    return cutoff


def validate_bundle_lineage(manifest, *, expected_sample=None):
    """Reject wrong candidate routes; never relabel an exporter version as a consumer version."""
    validate_label_cutoff(manifest)
    current = input_code_receipt()
    if any(manifest.get(key) != value for key, value in current.items()):
        raise ValueError('Team ranker input contract differs from the current candidate/feature code')
    if (manifest.get('price_policy') != PRICE_POLICY or manifest.get('features') != FEATURES
            or manifest.get('feature_dtype') != 'float32'):
        raise ValueError('Team ranker feature or price contract differs')
    code = manifest.get('training_code', {})
    commit = code.get('git_commit')
    if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', commit):
        raise ValueError('Team ranker needs its actual training Git commit')
    if manifest.get('code_version') != commit or manifest.get('training_executed') is not True:
        raise ValueError('Team ranker training receipt is incomplete')
    identity = manifest.get('training_input', {}).get('team_sample')
    if not isinstance(identity, dict) or identity.get('basis_points') != 200:
        raise ValueError('Team ranker needs its official 2% sample identity')
    if expected_sample is not None and identity != expected_sample:
        raise ValueError('Team ranker and evaluation sample differ')
    return {'input_code_version': current['input_code_version'], 'code_version': commit,
            'team_sample': identity}


def load_team_ranker(folder, as_of, *, expected_sample=None):
    """Load a new team-input bundle; legacy replay models use their existing loader."""
    folder = Path(folder)
    manifest = json.loads((folder / 'price-model.json').read_bytes())
    validate_bundle_lineage(manifest, expected_sample=expected_sample)
    if timestamp(manifest['validation_end_utc']) >= as_of:
        raise ValueError('Ranker validation must end strictly before the request')
    for name in ('ranker.txt', 'policy.json', 'request-samples.json'):
        if checksum(folder / name) != manifest['checksums'][name]:
            raise ValueError(f'Team ranker checksum differs: {name}')
    policy = json.loads((folder / 'policy.json').read_bytes())
    if policy != manifest['policy']:
        raise ValueError('Team ranker policy differs from its receipt')
    booster = lgb.Booster(model_str=(folder / 'ranker.txt').read_text(encoding='utf-8'))
    if booster.feature_name() != FEATURES:
        raise ValueError('Team ranker feature order differs')
    return policy, booster, manifest
