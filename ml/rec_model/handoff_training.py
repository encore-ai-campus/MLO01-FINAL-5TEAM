"""Validate the official 170 handoff and fit through the existing ML ranking trainer."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import lightgbm as lgb
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from reco.core import FEATURES
from reco.pipeline import pack_rank_data
from reco.team_replay import load_policy
from scripts.team_sample_manifest import load_samples

from .input_contract import checksum
from .price_policy import PRICE_POLICY
from .price_inputs.team_handoff import rebuild_table
from .lineage import input_code_receipt, training_code_receipt, validate_bundle_lineage

TABLE = 'october_recommendation_features_18.parquet'
WINDOWS = {'rank_train': ['2019-10-08', '2019-10-25'], 'validation': ['2019-10-25', '2019-11-01']}
REQUEST = 'request_event_id'
POSITION = 'candidate_position'
ITEM = 'candidate_product_id'
SESSION = 'session_id'
TIME = 'request_time_utc'
LABEL = 'purchase_label'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verified_file(root, record):
    name = record['file']
    require(Path(name).name == name, 'Invalid official sample filename')
    path = root / name
    require(checksum(path) == record['sha256'], f'Official file checksum mismatch: {name}')
    return path


def read_official(manifest_path, identity_path, common_input):
    manifest_bytes = manifest_path.read_bytes()
    official = json.loads(manifest_bytes)
    require(official.get('complete') is True and official.get('modulus') == 50
            and official.get('seed') == 20261116, 'Expected the completed official 2% sample and seed')
    october, = [m for m in official['months'] if m['source'] == '2019-Oct.parquet']
    require(october == common_input, 'Handoff uses a different October sample')
    user_record = official['user_file']
    manifest_sha = sha256(manifest_bytes).hexdigest()
    provenance = json.loads(identity_path.read_bytes()).get('source_bundle')
    require(isinstance(provenance, dict) and provenance.get('manifest_sha256') == manifest_sha
            and provenance.get('user_file_sha256') == user_record['sha256'],
            'Versioned sample points to a different official handoff')
    users = pq.read_table(verified_file(manifest_path.parent, user_record), columns=['user_id'])['user_id']
    require(not users.null_count and users.num_chunks > 0, 'Missing official user IDs')
    members = set(map(str, users.to_pylist()))
    require(len(members) == len(users) == official['sample_users'], 'Official user count mismatch')
    team_sample = load_samples(identity_path).get(200)
    require(team_sample is not None and members == team_sample.users, 'Versioned 2% user IDs differ')
    events = pd.read_parquet(verified_file(manifest_path.parent, october))
    require(len(events) == october['sample_rows'] and events.user_id.nunique() == october['sample_users']
            and events.user_id.drop_duplicates().astype(str).isin(members).all(), 'Wrong October membership')
    return events, {
        'sample_manifest_sha256': manifest_sha, 'sample_users_sha256': user_record['sha256'],
        'sample_users_all_months': len(members), 'team_sample': team_sample.identity(),
        'sample_identity_manifest_sha256': checksum(identity_path), 'october': october,
    }


def validate_sources(archive, metadata):
    require(metadata['feature_order'] == FEATURES and metadata['feature_dtype'] == 'float32'
            and metadata['price_policy'] == PRICE_POLICY, 'Feature order, type or price policy differs')
    cutoffs = {}
    for entry in metadata['snapshots']:
        cutoff = pd.Timestamp(entry['cutoff'])
        require(cutoff.tz is not None and cutoff not in cutoffs
                and entry['support']['cutoff_ts'] == cutoff.timestamp()
                and entry['support']['newest_event_ts'] < cutoff.timestamp(), 'Invalid snapshot cutoff')
        require(sha256(archive.read(entry['file'])).hexdigest() == entry['sha256'], 'Snapshot checksum mismatch')
        cutoffs[cutoff] = entry['sha256']
    require(set(cutoffs) == {pd.Timestamp(f'2019-10-{d:02d}', tz='UTC') for d in (8, 15, 22, 25)},
            'Missing or unexpected weekly snapshot')
    return cutoffs


def validate_features(table):
    require(len(set(table.column_names)) == len(table.column_names)
            and [n for n in table.column_names if n in FEATURES] == FEATURES, 'Wrong Parquet feature order')
    for name in FEATURES:
        values = table[name]
        require(values.type == pa.float32() and not values.null_count and np.isfinite(values.to_numpy()).all(),
                f'Invalid feature values: {name}')
    missing = table['price_missing'].to_numpy()
    distance = table['price_distance'].to_numpy()
    require(np.isin(missing, [0, 1]).all() and (distance >= 0).all() and (distance[missing == 1] == 0).all(),
            'Invalid missing price flag or distance')
    for name in (TIME, 'cf_cutoff_utc'):
        dtype = table.schema.field(name).type
        require(pa.types.is_timestamp(dtype) and dtype.tz == 'UTC', f'Expected UTC timestamp: {name}')
    for name in (REQUEST, ITEM, SESSION, 'user_id', 'request_source_file', 'cf_sha256', 'split'):
        dtype = table.schema.field(name).type
        require(pa.types.is_string(dtype) or pa.types.is_large_string(dtype), f'Expected string ID or name: {name}')
    for name in (POSITION, LABEL, 'request_source_row'):
        require(pa.types.is_integer(table.schema.field(name).type), f'Expected integer: {name}')


def candidate_groups(table, metadata, cutoffs):
    validate_features(table)
    keys = [REQUEST, TIME, 'request_source_file', 'request_source_row', 'user_id', SESSION, 'split',
            'cf_cutoff_utc', 'cf_sha256', POSITION, ITEM, LABEL]
    rows = table.select(keys).to_pandas()
    require(not rows.isna().any().any() and rows[LABEL].isin([0, 1]).all(), 'Missing key or non-binary label')
    grouped = rows.groupby(REQUEST, sort=False)
    counts = grouped.size()
    require(counts.eq(100).all() and rows[POSITION].between(1, 100).all()
            and not rows.duplicated([REQUEST, POSITION]).any()
            and not rows.duplicated([REQUEST, ITEM]).any(), 'Invalid candidate position, count or product')
    require(grouped[keys[1:-3]].nunique().eq(1).all().all(), 'One request spans multiple contexts')
    requests = rows.drop_duplicates(REQUEST).copy()
    require(requests.groupby(SESSION)['split'].nunique().eq(1).all() and set(requests.split) == set(WINDOWS),
            'Session or split mismatch')
    dates = pd.DatetimeIndex(sorted(cutoffs))
    indices = dates.searchsorted(requests[TIME], side='left') - 1
    require((indices >= 0).all() and (dates.take(indices) == requests.cf_cutoff_utc).all()
            and requests.cf_cutoff_utc.map(cutoffs).eq(requests.cf_sha256).all(), 'Wrong request snapshot')
    for split, (start, end) in WINDOWS.items():
        times = requests.loc[requests.split == split, TIME]
        require(times.ge(pd.Timestamp(start, tz='UTC')).all() and times.lt(pd.Timestamp(end, tz='UTC')).all()
                and times.size == metadata['query_plan'][split]['selected_queries']
                and times.size * 100 == metadata['candidate_rows_per_split'][split], 'Split interval or count differs')
    return rows, requests


def check_labels(events, rows, requests, policy):
    """Rebuild closed sessions and compare each candidate's later same-session purchase."""
    source = 'source_file' if 'source_file' in events else 'source'
    seq = 'source_row' if 'source_row' in events else 'event_seq'
    gap = pd.Timedelta(seconds=policy['session_gap_seconds'])
    require(policy['session_gap_boundary'] == 'over', 'Expected strictly over 30 minutes for a new session')
    raw = events[['event_id', 'user_id', 'product_id', 'event_type', 'event_time', source, seq]]
    raw = raw.sort_values(['event_time', source, seq]).reset_index(drop=True)
    require(raw.event_id.is_unique and not raw.duplicated([source, seq]).any(), 'Ambiguous source event order')
    previous = raw.groupby('user_id', sort=False).event_time.diff()
    starts = previous.isna() | (previous > gap)
    raw[SESSION] = raw.event_id.where(starts).groupby(raw.user_id, sort=False).ffill()
    raw['order'] = raw.index
    observed = raw.set_index('event_id').reindex(requests[REQUEST])
    req = requests.set_index(REQUEST)
    require(observed.event_type.isin(['view', 'cart']).all() and observed[SESSION].eq(req[SESSION]).all()
            and observed.user_id.astype(str).eq(req.user_id).all() and observed.event_time.eq(req[TIME]).all()
            and observed[source].eq(req.request_source_file).all() and observed[seq].eq(req.request_source_row).all(),
            'Request differs from the official October event or reconstructed session')
    by_session = raw.groupby(SESSION, sort=False).event_time
    starts = req[SESSION].map(by_session.min())
    require(starts.ge(req.split.map({k: pd.Timestamp(v[0], tz='UTC') for k, v in WINDOWS.items()})).all(),
            'Session began before its split')
    ends = by_session.max()
    closed = req[SESSION].map(ends) + gap + pd.Timedelta(seconds=1)
    require(closed.le(req.split.map({k: pd.Timestamp(v[1], tz='UTC') for k, v in WINDOWS.items()})).all()
            and closed.le(raw.event_time.max()).all(), 'Request session not closed in its split')
    purchases = raw[raw.event_type == 'purchase'].copy()
    purchases[ITEM] = purchases.product_id.astype(str)
    last = purchases.groupby([SESSION, ITEM], sort=False)['order'].max()
    lookup = pd.MultiIndex.from_frame(rows[[SESSION, ITEM]])
    later = last.reindex(lookup).to_numpy() > rows[REQUEST].map(observed['order']).to_numpy()
    require(np.array_equal(later, rows[LABEL].to_numpy()), 'Candidate label differs from later session purchases')
    return ends


def rank_queries(table, rows, requests, session_ends):
    grouped = rows.groupby(REQUEST, sort=False)[LABEL].agg(['min', 'max'])
    retained = grouped.index[grouped['min'] != grouped['max']]
    data, stats, ids = {}, {}, {}
    for split in WINDOWS:
        mask = rows.split.eq(split)
        selected = requests.loc[requests.split.eq(split)].sort_values([TIME, 'request_source_file', 'request_source_row'])
        ids[split] = selected[REQUEST].tolist()
        fitting = selected.loc[selected[REQUEST].isin(retained)]
        require(not fitting.empty, f'No rankable {split} requests')
        chosen = rows.loc[mask & rows[REQUEST].isin(retained)].sort_values(
            [TIME, 'request_source_file', 'request_source_row', POSITION])
        features = table.select(FEATURES).take(pa.array(chosen.index.to_numpy())).to_pandas().to_numpy(
            dtype=np.float32, copy=False)
        labels = chosen[LABEL].to_numpy(dtype=np.int32)
        candidates = chosen[ITEM].to_numpy()
        queries = []
        for start in range(0, len(chosen), 100):
            group = slice(start, start + 100)
            products = candidates[group]
            queries.append({'items': products, 'truth': set(products[labels[group] == 1]), 'features': features[group]})
        # The existing trainer uses this same packer; both modes validate the actual arrays before fitting.
        matrix, packed_labels, sizes = pack_rank_data(queries)
        require(matrix.shape == (len(chosen), len(FEATURES)) and matrix.dtype == np.float32
                and sizes == [100] * len(fitting) and np.array_equal(packed_labels, labels), 'Rank matrix mismatch')
        data[split] = queries
        stats[split] = {'requests': len(selected), 'candidate_rows': int(mask.sum()), 'groups_for_fit': len(fitting),
                        'rows_for_fit': len(labels), 'positives_for_fit': int(labels.sum()),
                        'last_selected_request_time_utc': selected[TIME].max().isoformat(),
                        'last_fitted_request_time_utc': fitting[TIME].max().isoformat(),
                        'last_raw_session_event_for_rankable_groups_utc': fitting[SESSION].map(session_ends).max().isoformat(),
                        'selected_ids_sha256': sha256(('\n'.join(sorted(ids[split]))+'\n').encode()).hexdigest()}
    return data, stats, ids


def run_handoff(zip_path, sample_manifest, sample_identity, output=None, *,
                team_events=None, interest_batches=None):
    """Check without fitting by default. Training requires reconstructed team inputs."""
    from .ranking_training import fit_ranker
    require((team_events is None) == (interest_batches is None),
            'Team events and explicit interest batches must be supplied together')
    if output is not None:
        require(team_events is not None, 'Training requires team candidate reconstruction')
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
    policy = load_policy()
    code = input_code_receipt()
    training_code = training_code_receipt()
    if output is not None:
        require(training_code['git_commit'], 'Training requires sources matching a tracked Git commit')
    immutable = {path: checksum(path) for path in (zip_path, sample_manifest, sample_identity)}
    reconstruction = None
    handoff_parity = None
    with ZipFile(zip_path) as archive:
        require(len(archive.namelist()) == len(set(archive.namelist())), 'Duplicate ZIP member')
        verification = archive.read('verification.json')
        metadata = json.loads(verification)
        cutoffs = validate_sources(archive, metadata)
        events, receipt = read_official(sample_manifest, sample_identity, metadata['common_input'])
        producer_files = ('week3_wbs_exports.py', '공통_코드/reco/core.py')
        receipt['included_producer_sources_sha256'] = {
            name: sha256(archive.read(name)).hexdigest() for name in producer_files if name in archive.namelist()}
        record, = [rec for rec in metadata['files'] if rec['file'] == TABLE]
        payload = archive.read(TABLE)
        require(sha256(payload).hexdigest() == record['sha256'], 'Candidate Parquet checksum mismatch')
        table = pq.read_table(pa.BufferReader(payload))
        require(table.num_rows == record['rows'], 'Candidate Parquet row count mismatch')
        rows, requests = candidate_groups(table, metadata, cutoffs)
        session_ends = check_labels(events, rows, requests, policy)
        if team_events is not None:
            original_requests = len(requests)
            table, reconstruction = rebuild_table(archive, metadata, table, rows, requests, policy,
                team_events, interest_batches, receipt['sample_manifest_sha256'])
            rows, requests = candidate_groups(table, metadata, cutoffs)
            session_ends = check_labels(events, rows, requests, policy)
            handoff_parity = (0 < original_requests == len(requests)
                              == reconstruction['requests'] == reconstruction['same_candidates']
                              == reconstruction['same_order'] == reconstruction['exact_inputs']
                              and reconstruction['changed_labels_or_candidates'] == 0)
            if output is not None:
                require(handoff_parity, 'Reconstructed candidates, order, features or labels differ from the official handoff')
        data, stats, ids = rank_queries(table, rows, requests, session_ends)
    consumed_cutoffs = set(requests.cf_cutoff_utc)
    snapshot_last = [entry['support']['newest_event_ts'] for entry in metadata['snapshots']
                     if pd.Timestamp(entry['cutoff']) in consumed_cutoffs]
    raw_last = [pd.Timestamp(stat['last_raw_session_event_for_rankable_groups_utc']).timestamp()
                for stat in stats.values()]
    receipt.update(handoff_sha256=immutable[zip_path], verification_sha256=sha256(verification).hexdigest(),
                   candidate_table=record, snapshots={key.isoformat(): value for key, value in cutoffs.items()},
                   exporter_input_code_version=metadata.get('input_code_version'),
                   exporter_input_version_scheme=metadata.get('input_version_scheme'))
    report = {'training_input': receipt, 'training_code': training_code,
              'code_version': training_code['git_commit'], 'features': FEATURES, 'feature_dtype': 'float32',
              'price_policy': PRICE_POLICY, 'policy': policy, 'windows': WINDOWS,
              'requests': stats, 'training_executed': False, 'team_api': 'unverified',
              'official_handoff_parity': handoff_parity,
              'serving_loader_accepts_input_version': reconstruction is not None,
              'bundle_scope': 'team_candidate' if reconstruction is not None else 'input_validation_only',
              'train_cutoff_at': datetime.fromtimestamp(max(raw_last + snapshot_last), timezone.utc).isoformat(),
              'feature_request_cutoff_at': stats['rank_train']['last_fitted_request_time_utc'],
              'label_cutoff_at': pd.Timestamp(WINDOWS['rank_train'][1], tz='UTC').isoformat()}
    if reconstruction is not None:
        report.update(code)
        receipt['team_reconstruction'] = reconstruction
        immutable.update({team_events: reconstruction['event_db_sha256'],
                          team_events.with_suffix('.manifest.json'): checksum(team_events.with_suffix('.manifest.json')),
                          interest_batches: reconstruction['interest_batches_sha256']})

    def unchanged():
        require(all(checksum(path) == digest for path, digest in immutable.items()),
                'Handoff inputs changed during the run')
        _, checked = read_official(sample_manifest, sample_identity, metadata['common_input'])
        require(all(receipt[key] == value for key, value in checked.items()), 'Official sample changed during the run')
        require(input_code_receipt() == code and training_code_receipt() == training_code,
                'Training source changed before bundle publication')
        require(load_policy() == policy, 'Training policy changed before bundle publication')
    unchanged()
    if output is None:
        return report
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix='.handoff-') as tmp:
        staged = Path(tmp) / 'bundle'
        staged.mkdir()
        booster, validation_inputs, fit = fit_ranker(data['rank_train'], data['validation'], policy)
        (staged / 'ranker.txt').write_bytes(booster.model_to_string().encode('utf-8'))
        def write(name, value):
            (staged / name).write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        write('policy.json', policy)
        write('request-samples.json', {'requests': ids, 'windows': WINDOWS})
        manifest = {**report, 'training_executed': True, 'fit': fit,
                    'ranking_training_window': list(WINDOWS['rank_train']),
                    'early_stopping_window': list(WINDOWS['validation']),
                    'validation_end_utc': '2019-11-01T00:00:00Z',
                    'checksums': {name: checksum(staged / name)
                                  for name in ('ranker.txt', 'policy.json', 'request-samples.json')}}
        write('price-model.json', manifest)
        validate_bundle_lineage(manifest)
        restored = lgb.Booster(model_str=(staged / 'ranker.txt').read_text(encoding='utf-8'))
        probe = validation_inputs[:128]
        require(restored.feature_name() == FEATURES and np.array_equal(
            booster.predict(probe, num_threads=1), restored.predict(probe, num_threads=1)),
            'Saved ranker scores differ after reloading')
        unchanged()
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        staged.rename(output)
    return manifest
