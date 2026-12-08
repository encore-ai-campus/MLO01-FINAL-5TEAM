"""Prepare ML features from supplied official events and authoritative session outcomes; never fit."""

import argparse
from collections import Counter, deque
from dataclasses import asdict
from itertools import groupby
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from ml.conversion_model.storage import digest, read_json, staging_directory
from ml.retraining.steps import development_window, utc


def require(condition, message):
    if not condition:
        raise ValueError(message)


def artifact(record):
    path = Path(record['path'])
    require(path.is_file() and digest(path) == record['sha256'], 'Official input checksum differs')
    return path


def periods(spec):
    windows = {key: development_window(*map(utc, spec[key + '_period_utc']))
               for key in ('training', 'validation', 'evaluation')}
    train, valid, evaluation = windows.values()
    require(train[1] <= valid[0] and valid[1] <= evaluation[0], 'Official periods overlap')
    return windows


def read_sources(spec):
    """No user resampling, truth regeneration, inferred confirmations or Delta identity."""
    from hashlib import sha256
    import pyarrow as pa
    import pyarrow.parquet as pq
    from ml.conversion_model.data_prep.team_data import load_samples
    from ml.conversion_model.data_prep.labels import CURRENT_LABEL_VERSION
    from libs.features.purchase_sequence import FEATURE_NAMES

    release_path = artifact(spec['official_release'])
    release = read_json(release_path)
    require(release.get('complete') is True and release.get('modulus') == 50, 'Expected the official complete 2% release')
    roster = release['user_file']
    require(Path(roster['file']).name == roster['file'] and roster['file'] not in ('.', '..'), 'Invalid roster filename')
    user_path = artifact({'path': str(release_path.parent / roster['file']), 'sha256': roster['sha256']})
    values = pq.read_table(user_path, columns=['user_id']).column(0).to_pylist()
    users = frozenset(map(str, values))
    require(None not in values and len(values) == len(users) == release['sample_users'], 'Invalid official roster')
    samples_path = artifact(spec['sample_manifest'])
    samples = read_json(samples_path)
    sample = load_samples(samples_path)[200]
    require(sample.users == users and samples['source_bundle']['manifest_sha256'] == digest(release_path)
            and samples['source_bundle']['user_file_sha256'] == digest(user_path), 'Official sample provenance differs')
    events_path = artifact(spec['events'])
    matches = [row for row in release['months'] if row['sha256'] == digest(events_path)]
    require(len(matches) == 1, 'Events are not a supplied official month')
    # Nullable int64 category IDs must never pass through float64 and lose bits.
    source = pq.read_table(events_path).to_pandas(integer_object_nulls=True)
    require(len(source) == matches[0]['sample_rows'], 'Official event row count differs')
    archive_path = artifact(spec['session_archive'])
    member = spec['session_member']
    with ZipFile(archive_path) as archive:
        require(len(set(archive.namelist())) == len(archive.namelist()), 'Duplicate ZIP members')
        verification = json.loads(archive.read('verification.json'))
        require(verification.get('label_version') == CURRENT_LABEL_VERSION
                and verification.get('input_version') == 'sequence-input-v1'
                and verification.get('purchase_feature_order') == list(FEATURE_NAMES), 'Supplied feature or truth definition differs')
        receipt, = [r for r in verification['files'] if r['file'] == member]
        payload = archive.read(member)
        require(sha256(payload).hexdigest() == receipt['sha256'] == spec['session_sha256'], 'Session truth checksum differs')
        require(matches[0] in verification['common_input'].values(), 'Session truth describes another event release')
        sessions = pq.read_table(pa.BufferReader(payload)).to_pandas()
    require(len(sessions) == receipt['rows'], 'Session row count differs')
    sessions = sessions.where(sessions.notna(), None)
    source['user_id'] = source.user_id.astype(str)
    require(source.user_id.isin(users).all() and sessions.user_id.isin(users).all(), 'Event or truth user outside the official roster')
    return source, sessions, sample.identity(), {str(path): digest(path) for path in
        (release_path, user_path, samples_path, events_path, archive_path)}


def join_sessions(source, sessions):
    """Recover only the supplied session membership and verify it against every source event."""
    from ml.conversion_model.data_prep.visits import INACTIVITY

    require(not source.event_id.isna().any() and source.event_id.is_unique, 'Duplicate or missing source event ID')
    require(source.event_type.isin(['view', 'cart', 'purchase']).all(), 'Unsupported source action')
    require(source.event_id.eq(source.source + ':' + source.event_seq.astype(str)).all(), 'Original source position differs')
    require(not sessions.session_id.isna().any() and sessions.session_id.is_unique, 'Duplicate or missing supplied session ID')
    require(sessions.source.eq('replay').all() and sessions.replay_run_id.notna().all()
            and sessions.replay_run_id.nunique() == 1, 'Mixed supplied session scope')
    require(source.event_time.notna().all() and source.event_seq.notna().all() and source.event_seq.ge(0).all(),
            'Missing source action order')
    for frame, names in ((source, ['event_time']), (sessions, ['started_at_utc', 'last_event_at_utc',
            'ended_at_utc', 'first_purchase_at_utc', 'confirmed_at_utc', 'complete_before_utc'])):
        for name in names:
            require(str(frame[name].dtype).endswith('UTC]'), 'Expected explicit UTC source times')
    ordered = source.sort_values(['user_id', 'event_time', 'source', 'event_seq'], kind='stable').copy()
    starts = ordered.user_id.ne(ordered.user_id.shift()) | ordered.event_time.diff().gt(INACTIVITY)
    ordered['session_id'] = ordered.event_id.where(starts).ffill()
    actual = ordered.groupby('session_id', sort=False).agg(user_id=('user_id', 'first'),
        started_at_utc=('event_time', 'first'), last_event_at_utc=('event_time', 'last'), event_count=('event_id', 'size'))
    expected = sessions.set_index('session_id')
    require(set(actual.index) == set(expected.index), 'Official events and supplied sessions differ')
    expected = expected.loc[actual.index]
    for name in actual.columns:
        require(actual[name].eq(expected[name]).all(), 'Supplied session differs from source ' + name)
    first = ordered[ordered.event_type.eq('purchase')].groupby('session_id').event_time.min().reindex(expected.index)
    confirmed = expected.confirmed_at_utc.notna()
    require((expected.purchased.notna() == confirmed).all(), 'Pending session has a supplied purchase label')
    require(expected.loc[confirmed, 'purchased'].isin([True, False]).all(), 'Invalid supplied purchase label')
    require(first[confirmed].eq(expected.loc[confirmed, 'first_purchase_at_utc']).fillna(False)
            .eq(first[confirmed].notna()).all(), 'Supplied first purchase differs')
    require(expected.loc[confirmed, 'purchased'].astype(bool).eq(first[confirmed].notna()).all(), 'Supplied purchase truth differs')
    require((expected.loc[confirmed, 'confirmed_at_utc'] > expected.loc[confirmed, 'ended_at_utc']).all(),
            'Confirmation must follow the supplied session close')
    require(expected.complete_before_utc.nunique() == 1
            and (expected.loc[confirmed, 'confirmed_at_utc'] < expected.loc[confirmed, 'complete_before_utc']).all(),
            'Session truth exceeds the provided completion boundary')
    require(expected.loc[confirmed, 'ended_at_utc'].eq(expected.loc[confirmed, 'last_event_at_utc'] + INACTIVITY).all(),
            'Supplied session close differs from the 30-minute contract')
    return ordered, expected


def purchase_rows(ordered, sessions, windows):
    """Calculate inputs using existing ML functions, joining only supplied confirmed truth."""
    from libs.features.purchase_sequence import sequence_inputs
    from ml.conversion_model.data_prep.builder import build_candidates
    from ml.conversion_model.data_prep.team_data import comparison_inputs
    from ml.conversion_model.data_prep.visits import Visit, INACTIVITY

    observation_start = ordered.event_time.min().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    supplied = sessions.to_dict('index')
    for session_id, group in groupby(ordered.itertuples(index=False), key=lambda row: row.session_id):
        truth = SimpleNamespace(**supplied[session_id])
        started, confirmed = truth.started_at_utc, truth.confirmed_at_utc
        split = next((key for key, (start, end) in windows.items()
                      if start <= started < end and confirmed is not None and start < confirmed < end), None)
        if split is None or started <= observation_start + INACTIVITY:
            continue
        events = tuple(SimpleNamespace(event_id=r.event_id, time=r.event_time.to_pydatetime(),
            event_type=r.event_type, user_id=r.user_id, product_id=str(r.product_id), sequence=int(r.event_seq),
            raw_price='' if r.price is None or r.price != r.price else str(r.price),
            brand=r.brand if isinstance(r.brand, str) and r.brand else None,
            category_id=str(int(r.category_id)) if r.category_id is not None and r.category_id == r.category_id else None)
            for r in group)
        history = deque(maxlen=5)
        for seq, candidate in enumerate(build_candidates(Visit(events)), 1):
            event = candidate.event
            if truth.first_purchase_at_utc is not None and event.time >= truth.first_purchase_at_utc:
                break
            history.append({'event_id': event.event_id, 'event_time_utc': event.time.isoformat(),
                            'sequence': event.sequence, 'seq': seq, 'event_type': event.event_type,
                            'product_id': event.product_id})
            inputs = sequence_inputs(list(history), event_time=event.time.isoformat(),
                                     sequence=event.sequence, event_id=event.event_id)
            raw = asdict(candidate.features)
            raw['current_product_repeat_view_count'] = candidate.repeat_view_count
            if raw['price'] is not None:
                raw['price'] = float(raw['price'])
            comparison_inputs(raw)
            yield split, {'event_id': event.event_id, 'session_id': session_id, 'user_id': event.user_id,
                'product_id': event.product_id, 'event_time_utc': event.time, 'sequence': event.sequence, 'seq': seq,
                **inputs, **raw, 'label_status': 'confirmed', 'label': int(truth.purchased),
                'label_available_at_utc': confirmed, 'source_replay_run_id': truth.replay_run_id}


def prepare(spec, output):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from ml.conversion_model.data_prep.purchase_parquet import encode_rows

    output = Path(output)
    require(not output.exists(), 'Preserve existing ML preparation output')
    windows = periods(spec)
    source, sessions, sample, hashes = read_sources(spec)
    ordered, truth = join_sessions(source, sessions)
    timestamp = pa.timestamp('us', tz='UTC')
    schema = pa.schema([
        *[(name, pa.string()) for name in ('event_id', 'session_id', 'user_id', 'product_id')],
        ('event_time_utc', timestamp), ('sequence', pa.int64()), ('seq', pa.int64()),
        *[(name, pa.int64()) for name in ('sequence_actions', 'same_product_view_run')],
        ('product_switch_rate', pa.float64()), ('returned_to_product', pa.int64()),
        *[(name, pa.string()) for name in ('last_pair', 'product_pattern')],
        *[(name, pa.int64()) for name in ('view_count', 'cart_count', 'distinct_product_count',
            'visit_elapsed_seconds', 'previous_event_gap_seconds', 'is_cart')],
        ('price', pa.float64()), ('price_missing', pa.int64()), ('brand', pa.string()), ('category_id', pa.string()),
        ('current_product_repeat_view_count', pa.int64()), ('label_status', pa.string()), ('label', pa.int64()),
        ('label_available_at_utc', timestamp), ('source_replay_run_id', pa.string())])
    with staging_directory(output.parent) as stage:
        buffers = {key: [] for key in windows}
        writers, counts = {}, Counter()
        try:
            for split, row in purchase_rows(ordered, truth, windows):
                buffers[split].append(row)
                counts[split] += 1
                if len(buffers[split]) >= 8192:
                    table = pa.Table.from_pylist(buffers[split], schema=schema)
                    writers.setdefault(split, None)
                    if writers[split] is None:
                        writers[split] = pq.ParquetWriter(stage / (split + '.parquet'), table.schema, compression='zstd')
                    writers[split].write_table(table)
                    buffers[split].clear()
            for split, buffer in buffers.items():
                if buffer:
                    table = pa.Table.from_pylist(buffer, schema=schema)
                    if split not in writers:
                        writers[split] = pq.ParquetWriter(stage / (split + '.parquet'), table.schema, compression='zstd')
                    writers[split].write_table(table)
        finally:
            for writer in writers.values():
                if writer is not None:
                    writer.close()
        splits = {}
        for split in windows:
            require(counts[split] > 0, 'No eligible official input rows in ' + split)
            path = stage / (split + '.parquet')
            frame = pq.read_table(path).to_pandas()
            matrix = encode_rows(frame)
            require(set(frame.label) == {0, 1}, 'Both supplied labels required in ' + split)
            require(not frame.event_id.duplicated().any(), 'Duplicate selected event')
            splits[split] = {'file': path.name, 'sha256': digest(path), 'rows': len(frame),
                'sessions': frame.session_id.nunique(), 'purchase_sessions': frame.loc[frame.label.eq(1), 'session_id'].nunique(),
                'nonpurchase_sessions': frame.loc[frame.label.eq(0), 'session_id'].nunique(), 'matrix_shape': list(matrix.shape)}
        normalized = source.copy()
        normalized['session_id'] = normalized.event_id.map(ordered.set_index('event_id').session_id)
        normalized = normalized.rename(columns={'source': 'source_file', 'event_seq': 'source_row',
                                      'event_time': 'event_time_utc', 'user_session': 'raw_session_id'})
        normalized['product_id'] = normalized.product_id.astype(str)
        normalized = normalized.sort_values(['event_time_utc', 'source_file', 'source_row'], kind='stable')
        pq.write_table(pa.Table.from_pandas(normalized, preserve_index=False), stage / 'events.parquet', compression='zstd')
        require(all(digest(Path(path)) == expected for path, expected in hashes.items()), 'Official sources changed during preparation')
        report = {'format': 'official-ml-feature-preparation-v1', 'sample': sample, 'source_sha256': hashes,
            'periods_utc': {key: [t.isoformat() for t in times] for key, times in windows.items()},
            'purchase': splits, 'normalized_events': {'file': 'events.parquet', 'sha256': digest(stage / 'events.parquet'),
                'rows': len(normalized), 'scope': 'source aliases and supplied session membership; not API request evidence'},
            'labels': 'Joined from supplied session outcomes; no new ground truth or confirmation time inferred',
            'ready_for_worker': False, 'quality_audit': None, 'trained': False,
            'remaining': ['Audited source binding for the selected historical files',
                          'Complete recommendation request/read/interest/relation provenance for selected periods',
                          'Worker run spec and shared-environment paths']}
        (stage / 'preparation.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        stage.rename(output)
    return report


def native_purchase_rows(spec, preparation):
    """Verify every prepared row against supplied sources, then expose the ML trial row schema.

    Event anchors are offline examples, never evidence that a prediction API was called.
    Exhaust this iterator before fitting; its final checks reject surplus rows and changed files.
    """
    import pyarrow.parquet as pq
    from ml.conversion_model.data_prep.team_data import visit_group_id

    report_path = artifact(preparation)
    report = read_json(report_path)
    require(report.get('format') == 'official-ml-feature-preparation-v1', 'Wrong ML preparation format')
    windows = periods(spec)
    require(report['periods_utc'] == {key: [t.isoformat() for t in times] for key, times in windows.items()},
            'Prepared purchase periods differ')
    source, sessions, sample, hashes = read_sources(spec)
    require(report['source_sha256'] == hashes and report['sample'] == sample, 'Prepared source or sample differs')
    ordered, truth = join_sessions(source, sessions)
    paths, readers = {}, {}
    def records(path):
        # Arrow's row-wise timezone conversion is expensive on a full month.
        # Pandas retains exact UTC timestamps and nullable integer values here.
        for batch in pq.ParquetFile(path).iter_batches(batch_size=8192):
            frame = batch.to_pandas(integer_object_nulls=True)
            for values in frame.itertuples(index=False, name=None):
                row = dict(zip(frame.columns, values))
                for name in ('price', 'brand', 'category_id'):
                    if row[name] is not None and row[name] != row[name]:
                        row[name] = None
                yield row
    for split in windows:
        record = report['purchase'][split]
        require(record['file'] == split + '.parquet', 'Invalid purchase split filename')
        paths[split] = artifact({'path': str(report_path.parent / record['file']), 'sha256': record['sha256']})
        readers[split] = records(paths[split])
    counts, selected, labels = Counter(), {}, {}
    for split, expected in purchase_rows(ordered, truth, windows):
        actual = next(readers[split], None)
        require(actual == expected, 'Prepared purchase row differs from authoritative source in ' + split)
        require(type(actual['label']) is int and type(actual['sequence']) is int and type(actual['seq']) is int,
                'Invalid native purchase label or ordering type')
        counts[split] += 1
        groups = selected.setdefault(split, set())
        groups.add(actual['session_id'])
        by_label = labels.setdefault(split, {0: set(), 1: set()})
        by_label[actual['label']].add(actual['session_id'])
        # Keep the exact supplied scope in the session metric grouping key; no prediction ID is invented.
        scope = {'source': 'replay', 'replay_run_id': actual['source_replay_run_id'],
                 'session_id': actual['session_id']}
        native = {**actual, 'visit_id': visit_group_id(scope), 'source_record': actual['sequence'],
                  'event_time_utc': actual['event_time_utc'].isoformat(),
                  'label_available_at_utc': actual['label_available_at_utc'].isoformat(),
                  'logistic_valid': True, 'lightgbm_valid': True,
                  'row_origin': 'official_event_anchor_with_supplied_session_truth'}
        yield split, native
    for split in windows:
        record = report['purchase'][split]
        require(next(readers[split], None) is None, 'Surplus prepared purchase rows in ' + split)
        require(counts[split] == record['rows'] and len(selected.get(split, ())) == record['sessions']
                and len(labels.get(split, {}).get(1, ())) == record['purchase_sessions']
                and len(labels.get(split, {}).get(0, ())) == record['nonpurchase_sessions'],
                'Prepared purchase counts differ in ' + split)
    groups = list(selected.values())
    require(all(not a & b for i, a in enumerate(groups) for b in groups[i + 1:]),
            'Prepared purchase splits share a session')
    require(digest(report_path) == preparation['sha256']
            and all(digest(path) == report['purchase'][key]['sha256'] for key, path in paths.items())
            and all(digest(Path(path)) == expected for path, expected in hashes.items()),
            'Inputs changed during native purchase verification')


def check_purchase(spec, preparation, *, quality=None):
    """Read every split through the trial schema, with no fit, score, audit or publishing call."""
    from hashlib import sha256
    counts, sessions, checksums = Counter(), {}, {}
    context, last_event, last_label = None, None, None
    if quality is not None:
        from ml.retraining.parquet_quality import FORMAT, verify_receipt
        from ml.retraining.steps import load_targets, run_inputs
        context = run_inputs(quality['request'], quality['audit'], load_targets())
        require(context.get('input_format') == FORMAT and context['model'] == 'conversion_model',
                'Expected the official Parquet purchase input gate')
        receipt = verify_receipt(context['quality_receipt'], context['source_files'])
        require(receipt['official_release']['sha256'] == spec['official_release']['sha256']
                and context['source_files'].get(Path(spec['events']['path']).name) == spec['events']['sha256'],
                'Purchase preparation differs from checked official sources')
        require(all(tuple(map(utc, context[key + '_period_utc'])) == window
                    for key, window in periods(spec).items()), 'Purchase quality periods differ')
    for split, row in native_purchase_rows(spec, preparation):
        counts[split] += 1
        if context is not None and split == 'training':
            event, label = utc(row['event_time_utc']), utc(row['label_available_at_utc'])
            last_event = event if last_event is None else max(last_event, event)
            last_label = label if last_label is None else max(last_label, label)
        sessions.setdefault(split, {0: set(), 1: set()})[row['label']].add(row['visit_id'])
        checksums.setdefault(split, sha256()).update(
            (json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False) + '\n').encode('utf-8'))
    evidence = None
    if context is not None:
        from ml.retraining.steps import validate_training_input
        require(last_event is not None and last_label is not None, 'No checked training rows')
        report = read_json(artifact(preparation))
        evidence = validate_training_input(context, {
            'snapshot_id': context['snapshot_id'], 'source_files': context['source_files'],
            'quality_receipt': context['quality_receipt'], 'sample_bps': report['sample']['basis_points'],
            'sample_version': report['sample']['version'], 'last_training_event_utc': last_event.isoformat(),
            'last_label_confirmed_at_utc': last_label.isoformat()})
    return {'format': 'official-purchase-native-check-v1', 'preparation_sha256': preparation['sha256'],
            'splits': {key: {'rows': counts[key], 'purchase_sessions': len(value[1]),
                            'nonpurchase_sessions': len(value[0]), 'native_rows_sha256': checksums[key].hexdigest()}
                       for key, value in sessions.items()},
            'row_origin': 'official_event_anchor_with_supplied_session_truth',
            'local_quality_gate_checked': context is not None, 'quality_selection': evidence,
            'worker_quality_gate_checked': False, 'ready_for_worker': False,
            'trained': False, 'published': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--output', type=Path)
    mode.add_argument('--check-purchase', type=Path, help='Existing preparation.json; native input verification only')
    parser.add_argument('--preparation-sha256', help='Expected preparation.json checksum for --check-purchase')
    parser.add_argument('--quality-request', type=Path, help='Pinned official Parquet input gate request')
    parser.add_argument('--quality-audit', type=Path, help='Gate summary verified against its real checker receipt')
    args = parser.parse_args()
    if bool(args.quality_request) != bool(args.quality_audit) or args.quality_request and not args.check_purchase:
        parser.error('Quality request and audit are both required and only used with --check-purchase')
    if args.check_purchase:
        if not args.preparation_sha256:
            parser.error('--preparation-sha256 is required with --check-purchase')
        quality = {'request': read_json(args.quality_request), 'audit': read_json(args.quality_audit)} if args.quality_request else None
        result = check_purchase(read_json(args.spec), {'path': str(args.check_purchase), 'sha256': args.preparation_sha256}, quality=quality)
    else:
        if args.preparation_sha256:
            parser.error('--preparation-sha256 is only used with --check-purchase')
        result = prepare(read_json(args.spec), args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
