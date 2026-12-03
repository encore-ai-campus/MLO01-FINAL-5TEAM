"""Validate October purchase Parquet inputs or train an offline logistic candidate."""

import argparse
import json
import platform
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow
import sklearn
from threadpoolctl import threadpool_limits

from ml.conversion_model.data_prep.purchase_parquet import read_splits, require, source_table
from ml.conversion_model.models.logistic.model import LogisticModel, score_logistic
from ml.conversion_model.models.logistic.training.fit import fit_logistic
from ml.conversion_model.storage import digest, read_json, staging_directory, write_json
from ml.conversion_model.workflows.train_october import DEFAULT_CONFIG, PERIODS, october_periods, training_code, verify_scores


def run(config_path, sample_manifest, handoff_zip, prepared, *, version_manifest, check_only, output=None):
    require(check_only or output is not None, 'Training requires a new output directory')
    require(not check_only or output is None, 'Input checking writes no model or model directory')
    if output is not None and (output.exists() or output.is_symlink()):
        raise FileExistsError(output)
    preparation_path = prepared / 'preparation.json'
    receipts = {path: digest(path) for path in (config_path, sample_manifest, version_manifest, handoff_zip, preparation_path)}
    config = read_json(config_path)
    require(type(config['sample_bps']) is int and config['sample_bps'] == 200, 'Expected the official 2% input')
    require(type(config['logistic_c']) in (int, float) and np.isfinite(config['logistic_c'])
            and config['logistic_c'] > 0, 'Invalid logistic regularization')
    windows = october_periods(config)
    preparation = read_json(preparation_path)
    require(preparation['scope'] == 'offline_input_preparation_only', 'Unexpected preparation scope')
    code = training_code()
    if not check_only and (not isinstance(code.get('git_commit'), str)
                           or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', code['git_commit'])):
        raise ValueError('Official training requires tracked training sources matching the Git HEAD commit')
    source, identity = source_table(handoff_zip, sample_manifest, version_manifest, preparation)
    splits, counts = read_splits(source, prepared, preparation, windows)
    manifest = read_json(sample_manifest)
    version = read_json(version_manifest)
    receipts.update({sample_manifest.parent / manifest['user_file']['file']: manifest['user_file']['sha256'],
                     sample_manifest.parent / identity['october_source']['file']: identity['october_source']['sha256']})
    for tier in version['tiers']:
        receipts[version_manifest.parent / tier['users_file']] = digest(version_manifest.parent / tier['users_file'])
    for period in windows:
        record = preparation['purchase']['splits'][period]
        receipts[prepared / record['output']] = record['sha256']
    report = {'mode': 'input_check' if check_only else 'offline_training', 'model': 'logistic',
              'training_executed': False, 'sample': identity, 'sample_manifest_sha256': receipts[sample_manifest],
              'sample_identity_manifest_sha256': receipts[version_manifest], 'input_version': identity['input_version'],
              'label_version': identity['label_version'],
              'preparation_sha256': receipts[preparation_path], 'config': config, 'config_sha256': receipts[config_path],
              'handoff_sha256': receipts[handoff_zip],
              'training_code': code, 'splits': counts, 'train_cutoff_at': counts[PERIODS[0]]['max_event_time_utc'],
              'versions': {'python': platform.python_version(), 'numpy': np.__version__, 'pandas': pd.__version__,
                           'pyarrow': pyarrow.__version__, 'scikit-learn': sklearn.__version__}}
    if check_only:
        require(all(digest(p) == sha for p, sha in receipts.items()), 'An input manifest or config changed during checking')
        return report
    train_x, train_y = splits[PERIODS[0]]
    valid_x, valid_y = splits[PERIODS[1]]
    with staging_directory(output.parent) as stage, threadpool_limits(limits=2):
        result = stage / 'result'
        result.mkdir()
        model_path = result / 'logistic.json'
        fitted = fit_logistic(train_x, train_y, valid_x, valid_y, model_path, regularization=(config['logistic_c'],))
        LogisticModel.load(model_path)
        report['validation_predictions'] = verify_scores(score_logistic(fitted, valid_x),
                                                        score_logistic(read_json(model_path), valid_x), 'Logistic')
        report['files_sha256'] = {'logistic.json': digest(model_path)}
        report['training_executed'] = True
        require(all(digest(p) == sha for p, sha in receipts.items()) and training_code() == code,
                'An input manifest, config or training source changed before publishing the candidate')
        write_json(result / 'report.json', report)
        result.rename(output.resolve())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--sample', type=Path, required=True, help='Official sample manifest.json')
    parser.add_argument('--sample-identity', type=Path, required=True, help='Versioned user list manifest used by card 173')
    parser.add_argument('--handoff', type=Path, required=True, help='Original October purchase handoff ZIP')
    parser.add_argument('--prepared', type=Path, required=True, help='Directory containing preparation.json and three split Parquets')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check-only', action='store_true', help='Validate input and build the three model matrices')
    mode.add_argument('--out', type=Path, help='Fit and save to a new candidate directory')
    args = parser.parse_args()
    print(json.dumps(run(args.config, args.sample, args.handoff, args.prepared, version_manifest=args.sample_identity,
                         check_only=args.check_only, output=args.out),
                     ensure_ascii=True, allow_nan=False))
