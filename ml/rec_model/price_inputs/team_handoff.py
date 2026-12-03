"""Rebuild fixed handoff requests through the team candidate path without fitting."""

from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import numpy as np
import pyarrow as pa

from reco.core import DAY, Event, FEATURES, timestamp
from ml.rec_model.candidates.team_prior_interest import is_utc_seconds
from ml.rec_model.input_contract import require_closed as require_closed_event_db
from ml.rec_model.input_contract import checksum
from ml.rec_model.price_policy import PriceState
from .team_training import InterestBatch, prepare_team_training_context


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_batches(path):
    raw = path.read_bytes()
    records = json.loads(raw)
    require(isinstance(records, list) and bool(records), 'An explicit interest batch history is required')
    batches = tuple(InterestBatch(**row) for row in records)
    require(len({b.cutoff for b in batches}) == len(batches), 'Duplicate interest batch cutoff')
    require(all(type(b.cutoff) is int and b.cutoff % DAY == 0 and is_utc_seconds(b.available_at)
                and b.available_at >= b.cutoff for b in batches), 'Invalid interest batch time')
    return batches, sha256(raw).hexdigest()


def historical_events(connection, gap):
    """Keep the handoff's first-event session IDs, using only previous events."""
    previous = {}
    query = ('SELECT event_id,ts,row_no,source,user_id,item_id,action,category,brand,price,raw_session '
             'FROM events WHERE ts>=? AND ts<? ORDER BY ts,source,row_no')
    for order, row in enumerate(connection.execute(query, (timestamp('2019-10-01T00:00:00Z'),
                                                          timestamp('2019-11-01T00:00:00Z')))):
        event = Event(*row, order=order)
        last = previous.get(event.user)
        event.session = event.event_id if last is None or event.ts-last.ts > gap else last.session
        previous[event.user] = event
        yield event


def rebuild_table(archive, metadata, table, rows, requests, policy, database, batches_path, manifest_sha):
    """Use future purchases solely for labels, never for candidate selection."""
    batches, batches_sha = read_batches(batches_path)
    require_closed_event_db(database)
    db_manifest = database.with_suffix('.manifest.json')
    manifest_content = db_manifest.read_bytes()
    manifest_digest = sha256(manifest_content).hexdigest()
    record = json.loads(manifest_content)
    db_sha = checksum(database)
    require(record.get('complete') is True and record['event_db_sha256'] == db_sha
            and record['source_bundle']['manifest_sha256'] == manifest_sha,
            'Team reconstruction event index differs from the official sample')
    require(policy['session_gap_boundary'] == 'over', 'Expected the agreed session boundary')
    selected = requests.set_index('request_event_id').to_dict('index')
    sessions = set(requests.session_id)
    uri = database.resolve().as_uri() + '?mode=ro'
    purchases = defaultdict(dict)
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        for event in historical_events(connection, policy['session_gap_seconds']):
            if event.session in sessions and event.action == 2:
                purchases[event.session][event.item] = event.order

    original_indices = {key: group.sort_values('candidate_position').index.to_numpy()
                        for key, group in rows.groupby('request_event_id', sort=False)}
    original_items = rows.candidate_product_id.astype('int64').to_numpy()
    original_labels = rows.purchase_label.to_numpy()
    original_features = table.select(FEATURES).to_pandas().to_numpy(dtype=np.float32)
    state, history = PriceState(policy), defaultdict(list)
    requested_users = {int(user) for user in requests.user_id}
    snapshots = {timestamp(row['cutoff']): row for row in metadata['snapshots']}
    loaded, neighbors = None, {}
    chunks, found = [], set()
    counts = dict(requests=0, same_candidates=0, same_order=0, exact_inputs=0,
                  changed_labels_or_candidates=0)
    sources_digest = sha256()
    inputs_digest = sha256()
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        for event in historical_events(connection, policy['session_gap_seconds']):
            state.observe(event)
            if event.user in requested_users:
                history[event.user].append(event)
            info = selected.get(event.event_id)
            if info is None:
                continue
            require(event.event_id not in found and str(event.user) == info['user_id']
                    and event.session == info['session_id']
                    and event.ts == int(info['request_time_utc'].timestamp()), 'Rebuilt request identity differs')
            cutoff = max(t for t in snapshots if t < event.ts)
            require(cutoff == int(info['cf_cutoff_utc'].timestamp()), 'Rebuilt relation cutoff differs')
            if loaded != cutoff:
                spec = snapshots[cutoff]
                payload = archive.read(spec['file'])
                require(sha256(payload).hexdigest() == spec['sha256'] == info['cf_sha256'],
                        'Rebuilt relation snapshot checksum differs')
                neighbors = {int(item): values for item, values in json.loads(payload).items()}
                loaded = cutoff
            _, query = prepare_team_training_context(state, history[event.user], event, neighbors,
                interest_batches=batches, browser_purchases=())
            items = np.asarray(query['items'], dtype=np.int64)
            matrix = query['features']
            require(len(items) == len(set(items)) == 100 and matrix.shape == (100, len(FEATURES))
                    and matrix.dtype == np.float32 and np.isfinite(matrix).all(),
                    'Expected 100 unique candidates and finite float32 inputs')
            future = {item for item, order in purchases[event.session].items() if order > event.order}
            labels = np.array([item in future for item in items], dtype=np.int8)
            inputs_digest.update(event.event_id.encode() + b'\0')
            inputs_digest.update(items.astype('<i8').tobytes())
            inputs_digest.update(matrix.astype('<f4', copy=False).tobytes(order='C'))
            inputs_digest.update(labels.tobytes())
            positions = original_indices[event.event_id]
            old_items = original_items[positions]
            same_order = np.array_equal(items, old_items)
            counts['requests'] += 1
            counts['same_candidates'] += int(set(items) == set(old_items))
            counts['same_order'] += int(same_order)
            counts['exact_inputs'] += int(same_order and np.array_equal(matrix, original_features[positions]))
            counts['changed_labels_or_candidates'] += int(not same_order or not np.array_equal(labels, original_labels[positions]))
            sources_digest.update(json.dumps([event.event_id, query['sources']], sort_keys=True).encode())
            columns = {key: [value]*100 for key, value in info.items() if key in table.column_names}
            columns.update(request_event_id=[event.event_id]*100,
                           candidate_product_id=items.astype(str).tolist(),
                           candidate_position=np.arange(1, 101), purchase_label=labels)
            columns.update({name: matrix[:, i] for i, name in enumerate(FEATURES)})
            chunks.append(pa.Table.from_pydict(columns, schema=table.schema))
            found.add(event.event_id)
    require(found == set(selected), 'Missing rebuilt requests')
    require(checksum(database) == db_sha and checksum(batches_path) == batches_sha
            and checksum(db_manifest) == manifest_digest,
            'Reconstruction inputs changed during the run')
    rebuilt = pa.concat_tables(chunks)
    require(rebuilt.num_rows == table.num_rows, 'Rebuilt candidate row count differs')
    return rebuilt, {
        **counts, 'event_db_sha256': db_sha, 'event_manifest_sha256': manifest_digest,
        'interest_batches_sha256': batches_sha,
        'source_candidates_sha256': sha256(archive.read('october_recommendation_features_18.parquet')).hexdigest(),
        'candidate_sources_sha256': sources_digest.hexdigest(),
        'decoded_inputs_sha256': inputs_digest.hexdigest(),
        'batch_history': 'explicit supplied history; team publication timing not independently verified',
        'browser_purchases': 'empty; historical replay has no separate browser feed',
        'team_api': 'unverified', 'training_executed': False,
    }
