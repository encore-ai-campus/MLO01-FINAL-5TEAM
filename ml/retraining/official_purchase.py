"""Connect verified official event-anchor inputs to the purchase trial, without fabricating API logs."""

from pathlib import Path
from types import SimpleNamespace

from ml.conversion_model.data_prep.labels import CURRENT_LABEL_VERSION
from ml.conversion_model.data_prep.team_data import load_samples
from ml.conversion_model.storage import digest, read_json
from ml.retraining.official_inputs import artifact, native_purchase_rows, periods, require
from ml.retraining.steps import utc, validate_training_input
from ml.retraining.frozen_input import input_binding


class PreparedPurchaseSource(SimpleNamespace):
    def verify(self):
        require(all(digest(Path(path)) == expected for path, expected in self.input_hashes.items()),
                'Official purchase files changed during the trial')


def prepare_official_trial(spec, context, snapshot, samples, targets):
    """Called only inside the separately audited frozen-input branch of conversion_trial.prepare."""
    from ml.retraining.conversion_trial import TrialInputs

    config = spec['official_preparation']
    require(set(config) == {'source_spec', 'preparation'}, 'Expected pinned source spec and preparation references')
    source_spec_path = artifact(config['source_spec'])
    prep_path = artifact(config['preparation'])
    require(prep_path.parent.resolve() == Path(snapshot).resolve(), 'Purchase preparation folder differs from snapshot argument')
    source_spec = read_json(source_spec_path)
    report = read_json(prep_path)
    if context.get('input_format') is not None:
        from ml.retraining.parquet_quality import verify_receipt
        receipt = verify_receipt(context['quality_receipt'], context['source_files'])
        require(receipt['official_release']['sha256'] == source_spec['official_release']['sha256']
                and context['source_files'].get(Path(source_spec['events']['path']).name) == source_spec['events']['sha256'],
                'Purchase source differs from checked official Parquet')
        require(all(tuple(map(utc, context[key + '_period_utc'])) == value
                    for key, value in periods(source_spec).items()), 'Parquet quality periods differ from purchase preparation')
    require(artifact(source_spec['sample_manifest']).resolve() == Path(samples).resolve(), 'Purchase sample manifest differs')
    windows = periods(source_spec)
    train, valid, evaluation = windows.values()
    require(spec['training']['training_bps'] == {'logistic': 200} and spec['training']['validation_bps'] == 200,
            'Official purchase trial requires the official 2% sample')
    require(tuple(map(utc, spec['training']['training_period_utc'])) == train
            and tuple(map(utc, spec['training']['validation_period_utc'])) == valid
            and tuple(map(utc, spec['evaluation_period_utc'])) == evaluation
            and tuple(map(utc, context['evaluation_period_utc'])) == evaluation
            and valid[1] <= utc(context['cutoff_utc']) <= evaluation[0], 'Purchase trial periods differ from preparation')
    splits = {key: [] for key in windows}
    for split, row in native_purchase_rows(source_spec, config['preparation']):
        require(row['source_replay_run_id'] == context.get('replay_run_id'), 'Supplied session scope differs from source context')
        splits[split].append(row)
    require(all({r['label'] for r in rows} == {0, 1} for rows in splits.values()), 'Both labels required in each official split')
    sample = load_samples(samples)[200]
    require(sample.identity() == report['sample'] and sample.version == context['sample_version'], 'Trial sample differs')
    fingerprints = {'preparation.json': config['preparation']['sha256'],
                    'source_spec': config['source_spec']['sha256'],
                    **{value['file']: value['sha256'] for value in report['purchase'].values()}}
    inputs = {str(source_spec_path): config['source_spec']['sha256'], str(prep_path): config['preparation']['sha256'],
              **report['source_sha256'],
              **{str(prep_path.parent / value['file']): value['sha256'] for value in report['purchase'].values()}}
    source = PreparedPurchaseSource(input_version='sequence-input-v1', label_version=CURRENT_LABEL_VERSION,
        origin='official_event_anchor_with_supplied_session_truth', input_hashes=inputs)
    evidence = validate_training_input(context, {
        **input_binding(context),
        'replay_run_id': context['replay_run_id'], 'sample_bps': sample.basis_points, 'sample_version': sample.version,
        'last_training_event_utc': max(utc(r['event_time_utc']) for r in splits['training']).isoformat(),
        'last_label_confirmed_at_utc': max(utc(r['label_available_at_utc']) for r in splits['training']).isoformat(),
        'official_preparation_sha256': config['preparation']['sha256'], 'row_origin': source.origin,
        'source_sha256': report['source_sha256'],
        'model_input_issues': {key: {} for key in windows}})
    source.verify()
    return TrialInputs(spec, context, Path(snapshot), Path(samples), fingerprints, source, sample,
                       splits['training'], splits['validation'], splits['evaluation'], evidence,
                       {key: {'confirmed': len(rows)} for key, rows in splits.items()})
