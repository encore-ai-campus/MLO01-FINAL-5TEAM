"""Run inside ml-train. Emit only a small synthetic model exchange on stdout."""
from contextlib import redirect_stdout
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np

from ml.conversion_model.models.logistic.bundle_registry import encode, purchase_payload
from ml.conversion_model.models.logistic.calibration import fit_calibration
from ml.conversion_model.models.logistic.model import LogisticModel, matrix
from ml.conversion_model.models.logistic.training.fit import fit_logistic
from ml.conversion_model.tests.test_small_logistic import small_rows
from ml.rec_model.lineage import input_code_receipt
from ml.rec_model.price_policy import PRICE_POLICY
from ml.rec_model.ranking_training import fit_ranker
from ml.retraining.ranking_selection import selection_artifacts
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import recommendation_report
from ml.trial_registry import REGISTRY_NAMES, recommendation_files
from reco.core import FEATURES
from reco.team_replay import load_policy


def digest(data):
    return sha256(data).hexdigest()


def recommendation(root, generation):
    # A learnable pair in each group. Use the real ranker and registration schema.
    probe = np.zeros((2, len(FEATURES)), dtype=np.float32)
    # For the same catalog, the old model favors rank 1, the new one ranks it last.
    probe[:, FEATURES.index('cf_rank')] = [2, 1] if generation == 2 else [1, 2]
    query = {'items': [10, 20], 'truth': {20}, 'features': probe}
    ranker, _, _ = fit_ranker([query] * 64, [query] * 8, {'seed': 42, 'threads': 1})
    model = ranker.model_to_string().encode()
    policy = encode(load_policy())
    context = {'run_id': 'ci', 'candidate_version': f'rec-2026.01.01-{generation}',
               'current_version': f'rec-2026.01.01-{generation - 1}', 'targets': load_targets()}
    # The comparison is synthetic. Only the model packaging contract is under test.
    comparison = {**recommendation_report(), **{k: context[k] for k in
                  ('run_id', 'candidate_version', 'current_version')}}
    relation = {'retriever_version': 'ci-relation'}
    parts = {'ranker.txt': model, 'policy.json': policy}
    parts.update(selection_artifacts(context, comparison, model, policy, relation['retriever_version']))
    for name, value in parts.items():
        (root / name).write_bytes(value)
    lineage = input_code_receipt()['input_code_version']
    receipt = {'deploy_version': context['candidate_version'], 'feature_version': lineage, 'sample_version': 'ci'}
    report = {'features': FEATURES, 'price_policy': PRICE_POLICY, 'input_code_version': lineage,
              'training_input': {'team_sample': {'version': 'ci'}},
              'checksums': {name: digest(data) for name, data in parts.items()}}
    files, settings = recommendation_files(root, receipt, relation, encode(report))
    manifest = encode({'settings': settings, 'checksums': {k: digest(v) for k, v in files.items()}})
    current = {'mlflow_model': REGISTRY_NAMES['rec_model'], 'rec_model_version': receipt['deploy_version'],
               'bundle_key': 'rec/manifest.json', 'bundle_sha256': digest(manifest), 'settings': settings}
    objects = {'rec/' + k: v.decode() for k, v in files.items()}
    objects.update({'rec/manifest.json': manifest.decode(), 'rec/current.json': encode(current).decode()})
    return {'objects': objects, 'probe': probe.tolist(),
            'scores': ranker.predict(probe, num_threads=1).tolist()}


def conversion(root, generation):
    train, labels, validation, truths = small_rows()
    rows = [row for _, row in validation]
    path = root / 'logistic.json'
    fit_logistic(matrix(train), np.asarray(labels), matrix(rows), np.asarray(truths),
                 path, regularization=(.1 if generation == 2 else .5,))
    model = LogisticModel.load(path)
    raw = [model.predict(row)['purchase_probability'] for row in rows]
    cal = root / 'calibration.json'
    cal.write_bytes(encode(fit_calibration(raw, truths, digest(path.read_bytes()))))
    metadata = {'input_version': 'sequence-input-v1', 'files_sha256': {path.name: digest(path.read_bytes())}}
    payload, bundle = purchase_payload(path, metadata, cal)
    current = {'mlflow_model': REGISTRY_NAMES['conversion_model'],
               'conversion_model_version': f'conversion-2026.01.01-{generation}',
               'bundle_key': 'conversion/purchase.json', 'bundle_sha256': digest(payload),
               'settings': {'input_version': bundle.input_version, 'coupon': json.loads(payload)['coupon']}}
    return {'objects': {'conversion/current.json': encode(current).decode(),
                        'conversion/purchase.json': payload.decode()},
            'requests': [request for request, _ in validation], 'rows': rows, 'raw': raw,
            'expected': [bundle.predict(row) for row in rows]}


def train_pair(generation):
    with TemporaryDirectory() as tmp, redirect_stdout(sys.stderr):
        return {'recommendation': recommendation(Path(tmp), generation),
                'conversion': conversion(Path(tmp), generation)}


if __name__ == '__main__':
    result = train_pair(2)
    if sys.argv[1:] == ['--http']:
        result['next'] = train_pair(3)
    json.dump(result, sys.stdout, allow_nan=False)
