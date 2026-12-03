"""Read the October purchase handoff and verify each selected row before encoding it."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from libs.features.purchase_sequence import FEATURE_NAMES
from ml.conversion_model.data_prep.labels import CURRENT_LABEL_VERSION
from ml.conversion_model.models.logistic.model import matrix, validate_input
from ml.conversion_model.storage import digest, read_json
from scripts.team_sample_manifest import load_samples


SOURCE = 'october_purchase_inputs.parquet'
ROW_COLUMNS = ['event_id', 'session_id', 'user_id', 'product_id', 'event_time_utc', 'sequence',
               *FEATURE_NAMES, 'label_status', 'label_reason', 'label', 'label_available_at_utc']


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sibling(parent, name):
    if not name or Path(name).name != name or name in ('.', '..'):
        raise ValueError('Expected a filename in the manifest directory')
    path = (parent / name).resolve()
    require(path.parent == parent.resolve(), 'Data file is outside its manifest directory')
    return path


def source_table(archive_path, manifest_path, version_manifest, preparation):
    manifest = read_json(manifest_path)
    require(manifest['complete'] is True and manifest['modulus'] == 50, 'Expected the complete 2% sample')
    roster = manifest['user_file']
    roster_path = sibling(manifest_path.parent, roster['file'])
    require(digest(roster_path) == roster['sha256'] == preparation['official_list_sha256'],
            'Official user list checksum mismatch')
    roster_ids = pq.read_table(roster_path, columns=['user_id']).column(0)
    users = set(map(str, roster_ids.to_pylist()))
    require(not roster_ids.null_count and len(users) == len(roster_ids) == manifest['sample_users'],
            'Invalid official user list')
    version = read_json(version_manifest)
    provenance = version['source_bundle']
    require(provenance['manifest_sha256'] == digest(manifest_path) and provenance['user_file_sha256'] == roster['sha256'],
            'Versioned sample points to a different official handoff')
    for tier in version['tiers']:
        sibling(version_manifest.parent, tier['users_file'])
    sample = load_samples(version_manifest).get(200)
    require(sample is not None and sample.users == users, 'Versioned and official sample membership differs')
    with ZipFile(archive_path) as archive:
        require(len(archive.namelist()) == len(set(archive.namelist())), 'Duplicate ZIP member')
        meta = json.loads(archive.read('verification.json'))
        require(meta['input_version'] == 'sequence-input-v1' and meta['label_version'] == CURRENT_LABEL_VERSION
                and meta['purchase_feature_order'] == list(FEATURE_NAMES), 'Purchase input or label contract differs')
        october = meta['common_input']['october']
        require(october in manifest['months'] and
                digest(sibling(manifest_path.parent, october['file'])) == october['sha256'],
                'October source does not match the official sample')
        receipts = [r for r in meta['files'] if r['file'] == SOURCE]
        require(len(receipts) == 1 and receipts == [r for r in preparation['parquet_receipts'] if r['file'] == SOURCE],
                'Purchase handoff receipts do not match')
        receipt = receipts[0]
        payload = archive.read(SOURCE)
    require(hashlib.sha256(payload).hexdigest() == receipt['sha256'], 'Handoff Parquet checksum mismatch')
    table = pq.read_table(pa.BufferReader(payload), columns=ROW_COLUMNS)
    require(table.num_rows == receipt['rows'] == preparation['purchase']['rows'], 'Handoff row count differs')
    require(pa.types.is_float32(table.schema.field('product_switch_rate').type), 'Expected the raw float32 rate')
    require(pa.types.is_integer(table.schema.field('sequence').type), 'Expected an integer source sequence')
    for name in ('event_id', 'session_id', 'user_id', 'product_id'):
        require(pa.types.is_string(table.schema.field(name).type) or pa.types.is_large_string(table.schema.field(name).type),
                'Expected string event, session, user and product IDs')
    for name in ('event_time_utc', 'label_available_at_utc'):
        dtype = table.schema.field(name).type
        require(pa.types.is_timestamp(dtype) and dtype.tz == 'UTC', 'Expected UTC event and label timestamps')
    source = table.to_pandas()
    keys = ['session_id', 'event_time_utc', 'sequence']
    require(not source[['event_id', 'product_id', 'user_id', *keys]].isna().any().any()
            and source.event_id.is_unique and not source.duplicated(keys).any() and source.sequence.ge(0).all(),
            'Missing or ambiguous event order')
    require(source.user_id.isin(users).all() and source.groupby('session_id').user_id.nunique().eq(1).all(),
            'Unknown user or multiple users for a session')
    confirmed = source.label_status.eq('confirmed')
    pending = source.label_status.eq('pending') & source.label_reason.eq('awaiting_visit_close')
    excluded = source.label_status.eq('excluded') & source.label_reason.eq('insufficient_history')
    require((confirmed | pending | excluded).all() and source.loc[confirmed, 'label_reason'].isna().all()
            and source.loc[~confirmed, 'label_available_at_utc'].isna().all(), 'Invalid purchase label status or reason')
    require(source.loc[confirmed, 'label'].isin([0, 1]).all() and source.loc[~confirmed, 'label'].isna().all()
            and source.loc[confirmed, 'label_available_at_utc'].gt(source.loc[confirmed, 'event_time_utc']).all()
            and source[confirmed].groupby('session_id').label.nunique().eq(1).all(), 'Invalid purchase truth')
    counts = {'confirmed_0': int((confirmed & source.label.eq(0)).sum()),
              'confirmed_1': int((confirmed & source.label.eq(1)).sum()),
              'awaiting_visit_close': int(pending.sum()), 'insufficient_history': int(excluded.sum())}
    require(counts == meta['october_label_counts'], 'Purchase truth counts differ from the handoff')
    identity = {**sample.identity(), 'official_user_list_sha256': roster['sha256'], 'official_user_count': len(users),
                'october_source': october, 'handoff': receipt, 'input_version': meta['input_version'],
                'label_version': meta['label_version']}
    return source, identity


def encode_rows(frame):
    features = frame[list(FEATURE_NAMES)]
    require(not features.isna().any().any(), 'Missing sequence feature')
    # Several hundred thousand rows share a small set of six-feature tuples.
    codes, distinct = pd.factorize(pd.MultiIndex.from_frame(features), sort=False)
    rows = [dict(zip(FEATURE_NAMES, values)) for values in distinct.tolist()]
    for row in rows:
        validate_input(row)
    return matrix(rows)[codes]


def read_splits(source, root, preparation, windows):
    first = source.sort_values(['event_time_utc', 'sequence']).drop_duplicates('session_id')
    require(first.event_id.eq(first.session_id).all(), 'Missing first action of a session')
    started = source.session_id.map(first.set_index('session_id').event_time_utc)
    splits = {}
    summaries = {}
    seen_sessions = set()
    for period, (start, end) in windows.items():
        record = preparation['purchase']['splits'][period]
        require(tuple(map(pd.Timestamp, record['utc'])) == (start, end), 'Prepared window and config differ')
        filename = period.removesuffix('_period_utc') + '.parquet'
        path = root / filename
        require(record['output'] == filename and digest(path) == record['sha256'], 'Prepared Parquet checksum mismatch')
        selected = source[source.event_time_utc.ge(start) & source.event_time_utc.lt(end)
                          & source.label_status.eq('confirmed') & source.label_available_at_utc.lt(end)
                          & started.ge(start)].reset_index(drop=True)
        frame = pq.read_table(path, columns=ROW_COLUMNS).to_pandas()
        require(len(frame) == len(selected) == record['selected'] and len(frame) > 0, 'Split row count differs')
        # All columns and the physical row order must agree. Preparation only recovered the
        # exact transition ratio from the original float32 representation.
        rate = 'product_switch_rate'
        transitions = selected.sequence_actions.to_numpy(dtype=np.int64) - 1
        raw = selected[rate].to_numpy(dtype=np.float64)
        exact = np.rint(raw * transitions) / np.maximum(1, transitions)
        require(frame[rate].dtype == np.float64 and np.array_equal(frame[rate], exact)
                and np.array_equal(exact.astype(np.float32), selected[rate]),
                'Prepared switch rates differ from original rows')
        try:
            pd.testing.assert_frame_equal(frame.drop(columns=rate), selected.drop(columns=rate),
                                          check_dtype=False, check_exact=True)
        except AssertionError as error:
            raise ValueError('Prepared rows or order differ from eligible original events') from error
        sessions = set(frame.session_id)
        require(not sessions & seen_sessions and len(sessions) == record['sessions'], 'Split session mismatch')
        seen_sessions.update(sessions)
        labels = frame.label.to_numpy(dtype=np.int8)
        require(set(labels) == {0, 1} and int(labels.sum()) == record['positive_rows'] and
                frame.loc[frame.label == 1, 'session_id'].nunique() == record['positive_sessions'],
                'Split purchase counts differ')
        values = encode_rows(frame)
        splits[period] = (values, labels)
        summaries[period] = {'utc': record['utc'], 'rows': len(frame), 'sessions': len(sessions),
                             'positive_rows': int(labels.sum()), 'positive_sessions': record['positive_sessions'],
                             'max_event_time_utc': frame.event_time_utc.max().isoformat(),
                             'input_sha256': record['sha256'], 'matrix_shape': list(values.shape),
                             'matrix_sha256': hashlib.sha256(values).hexdigest(),
                             'labels_sha256': hashlib.sha256(labels).hexdigest()}
    return splits, summaries
