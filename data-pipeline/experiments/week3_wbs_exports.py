"""Export the October data handoff and a reproducible November replay result."""

import argparse
import json
import math
import sqlite3
from collections import Counter, deque, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from libs.features.purchase_sequence import FEATURE_NAMES, sequence_inputs
from ml.conversion_model.data_prep.labels import CURRENT_LABEL_VERSION, Window, label_candidate
from ml.conversion_model.data_prep.visits import INACTIVITY, Visit
from ml.rec_model.price_policy import PRICE_POLICY, PriceState, request_candidates
from ml.rec_model.price_inputs.team_training import InterestBatch, reconstruct_prior_interest
from ml.rec_model.inference import request_team_candidates
from reco import cf
from reco.core import FEATURES, Event, iso, session_for, targets, timestamp
from reco.evaluate_cumulative import read_month
from reco.pipeline import query_plan
from reco.store import checksum
from reco.team_replay import load_policy


OCT = datetime(2019, 10, 1, tzinfo=timezone.utc)
NOV = datetime(2019, 11, 1, tzinfo=timezone.utc)
DEC = datetime(2019, 12, 1, tzinfo=timezone.utc)
RELATION_DAYS = (8, 15, 22, 25)
UTC = pa.timestamp('ms', tz='UTC')
INPUT_VERSION = 'sequence-input-v1'


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def receipt(path, **fields):
    return {'file': path.name, 'sha256': checksum(path), **fields}


def month_receipt(folder, month):
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    matches = [row for row in manifest['months'] if row['file'] == f'2019-{month}-sample.parquet']
    row, = matches
    path = folder / row['file']
    if not manifest['complete'] or checksum(path) != row['sha256'] or pq.ParquetFile(path).metadata.num_rows != row['sample_rows']:
        raise ValueError(f'Invalid common Parquet receipt for {month}')
    return path, row


@dataclass(frozen=True)
class Action:
    event_id: str
    time: datetime
    event_type: str
    sequence: int
    user_id: str
    product_id: str
    price: float | None
    brand: str | None
    category_id: str | None


def actions(path):
    sort = [('user_id', 'ascending'), ('event_time', 'ascending'), ('source', 'ascending'), ('event_seq', 'ascending')]
    table = pq.read_table(path, columns=['event_id', *[name for name, _ in sort], 'event_type',
                                         'product_id', 'price', 'brand', 'category_id'])
    for batch in table.take(pc.sort_indices(table, sort_keys=sort)).to_batches(max_chunksize=8192):
        for row in batch.to_pylist():
            if row['event_type'] not in ('view', 'cart', 'purchase'):
                raise ValueError(f"Unexpected common event type {row['event_type']}")
            if row['event_id'] != f"{row['source']}:{row['event_seq']}":
                raise ValueError('Common event identity differs from original position')
            category = row['category_id']
            yield Action(row['event_id'], row['event_time'], row['event_type'], row['event_seq'],
                         str(row['user_id']), str(row['product_id']), row['price'], row['brand'],
                         None if category is None else str(category))


def ordered_visits(events, start, complete_before):
    current = []
    previous_key = None
    for event in events:
        key = event.user_id, event.time, event.event_id.rsplit(':', 1)[0], event.sequence
        # The input is sorted by numeric user ID; compare positions within each user.
        if previous_key is not None and key[0] == previous_key[0] and key[1:] <= previous_key[1:]:
            raise ValueError('Duplicate or nonmonotonic input position')
        previous_key = key
        if not start <= event.time < complete_before:
            continue
        if current and (current[-1].user_id != event.user_id or event.time - current[-1].time > INACTIVITY):
            yield Visit(tuple(current))
            current = []
        current.append(event)
    if current:
        yield Visit(tuple(current))


def visit_result(visit, run_id, complete_before):
    confirmed_at = visit.deadline + timedelta(seconds=1)
    closed = confirmed_at < complete_before
    return {
        'source': 'replay', 'replay_run_id': run_id, 'session_id': visit.visit_id,
        'user_id': visit.events[0].user_id, 'started_at_utc': visit.start,
        'last_event_at_utc': visit.events[-1].time, 'ended_at_utc': visit.deadline if closed else None,
        'first_purchase_at_utc': visit.first_purchase if closed else None,
        'confirmed_at_utc': confirmed_at if closed else None,
        'complete_before_utc': complete_before, 'event_count': len(visit.events),
        'purchased': visit.first_purchase is not None if closed else None,
    }


VISITS = pa.schema([
    ('source', pa.string()), ('replay_run_id', pa.string()), ('session_id', pa.string()),
    ('user_id', pa.string()), ('started_at_utc', UTC), ('last_event_at_utc', UTC),
    ('ended_at_utc', UTC), ('first_purchase_at_utc', UTC), ('confirmed_at_utc', UTC),
    ('complete_before_utc', UTC), ('event_count', pa.int32()), ('purchased', pa.bool_()),
])
INPUTS = pa.schema([
    ('event_id', pa.string()), ('session_id', pa.string()), ('user_id', pa.string()),
    ('product_id', pa.string()), ('event_time_utc', UTC), ('sequence', pa.int64()),
    ('sequence_actions', pa.int8()), ('same_product_view_run', pa.int8()),
    ('product_switch_rate', pa.float32()), ('returned_to_product', pa.int8()),
    ('last_pair', pa.string()), ('product_pattern', pa.string()),
    ('label_status', pa.string()), ('label_reason', pa.string()), ('label', pa.int8()),
    ('label_available_at_utc', UTC),
])


def input_rows(visit):
    recent = deque(maxlen=5)
    window = Window('october', OCT, NOV)
    purchase = visit.first_purchase
    for index, event in enumerate(visit.events):
        if event.event_type == 'purchase':
            break
        recent.append({'event_id': event.event_id, 'event_time_utc': event.time.isoformat(),
                       'sequence': event.sequence, 'seq': index + 1,
                       'event_type': event.event_type, 'product_id': event.product_id})
        features = sequence_inputs(list(recent), event_time=event.time.isoformat(),
                                   sequence=event.sequence, event_id=event.event_id)
        if tuple(features) != FEATURE_NAMES or not 1 <= features['sequence_actions'] <= 5:
            raise ValueError('Purchase input contract mismatch')
        label = label_candidate(visit, event.time, purchase, window, OCT, NOV)
        if label.status == 'confirmed' and (not event.time < label.available_at < NOV
                                             or label.value != int(purchase is not None)):
            raise ValueError('Unconfirmed or future purchase label')
        yield {
            'event_id': event.event_id, 'session_id': visit.visit_id, 'user_id': event.user_id,
            'product_id': event.product_id, 'event_time_utc': event.time, 'sequence': event.sequence,
            **features, 'returned_to_product': int(features['returned_to_product']),
            'label_status': label.status, 'label_reason': label.reason or None,
            'label': label.value, 'label_available_at_utc': label.available_at,
        }


def write_rows(path, schema, rows, counts, count_key):
    with pq.ParquetWriter(path, schema, compression='zstd') as writer:
        batch = []
        for row in rows:
            counts[count_key(row)] += 1
            batch.append(row)
            if len(batch) == 8192:
                writer.write_table(pa.Table.from_pylist(batch, schema=schema))
                batch.clear()
        if batch:
            writer.write_table(pa.Table.from_pylist(batch, schema=schema))
    restored = pq.ParquetFile(path)
    if restored.metadata.num_rows != sum(counts.values()) or not restored.schema_arrow.equals(schema):
        raise ValueError(f'{path.name} readback count or schema mismatch')


def purchase_exports(folder, output):
    october, oct_info = month_receipt(folder, 'Oct')
    november, nov_info = month_receipt(folder, 'Nov')
    input_path = output / 'october_purchase_inputs.parquet'
    visit_path = output / 'november_replay_visit_outcomes.parquet'
    counts = Counter()
    write_rows(input_path, INPUTS,
               (row for visit in ordered_visits(actions(october), OCT, NOV) for row in input_rows(visit)),
               counts, lambda row: row['label_reason'] or f"confirmed_{row['label']}")
    print(f'October purchase inputs {sum(counts.values()):,}', flush=True)
    outcomes = Counter()
    write_rows(visit_path, VISITS,
               (visit_result(visit, 'wbs-november-frozen', DEC) for visit in ordered_visits(actions(november), NOV, DEC)),
               outcomes, lambda row: str(row['purchased']))
    total = 0
    for batch in pq.ParquetFile(visit_path).iter_batches(columns=['event_count', 'purchased', 'confirmed_at_utc']):
        total += pc.sum(batch.column(0)).as_py()
        if batch.column(1).null_count != batch.column(2).null_count:
            raise ValueError('An open visit has a result')
    if total != nov_info['sample_rows']:
        raise ValueError('November replay missed common events')
    write_json(output / 'verification.json', {
        'common_input': {'october': oct_info, 'november': nov_info},
        'input_version': INPUT_VERSION, 'label_version': CURRENT_LABEL_VERSION,
        'purchase_feature_order': FEATURE_NAMES, 'october_label_counts': dict(counts),
        'november_visit_counts': dict(outcomes), 'november_events_covered': total,
        'replay_watermark': {'complete_before_utc': DEC.isoformat(), 'scope': 'frozen offline replay of common November Parquet'},
        'team_runtime_watermark_verified': False,
        'files': [receipt(input_path, rows=sum(counts.values())), receipt(visit_path, rows=sum(outcomes.values()))],
    })


class FourRelations:
    def __init__(self, database, config, output, relations_dir=None):
        self.database, self.config, self.output = database, config, output
        self.cutoffs = [timestamp(f'2019-10-{day:02d}T00:00:00Z') for day in RELATION_DAYS]
        self.current, self.relations = None, None
        self.receipts = {}
        self.relations_dir = relations_dir

    def for_request(self, ts):
        cutoff = max(day for day in self.cutoffs if day <= ts)
        if cutoff != self.current:
            existing = self.relations_dir / f'cf-{iso(cutoff)[:10]}.json' if self.relations_dir else None
            if existing:
                old = json.loads((self.relations_dir / 'verification.json').read_text(encoding='utf-8'))
                verified = next(row for row in old['snapshots'] if timestamp(row['cutoff']) == cutoff)
                if checksum(existing) != verified['sha256']:
                    raise ValueError('Reused CF snapshot checksum differs')
                values = {int(k): [(int(p), float(s)) for p, s in rows]
                          for k, rows in json.loads(existing.read_text(encoding='utf-8')).items()}
                info = verified['support']
            else:
                values, info = cf.fit_db(self.database, cutoff, tuple(self.config['cf_weights']), self.config)
            if info['newest_event_ts'] >= cutoff:
                raise ValueError('Relationship snapshot used an event at or after the cutoff')
            path = self.output / f'cf-{iso(cutoff)[:10]}.json'
            path.write_text(json.dumps(values, separators=(',', ':')), encoding='utf-8')
            self.receipts[cutoff] = receipt(path, cutoff=iso(cutoff), support=info)
            self.current, self.relations = cutoff, values
            print(f'CF ready {iso(cutoff)} from {info["events_considered"]:,} events', flush=True)
        return self.current, self.relations


RANKING = pa.schema([
    ('request_event_id', pa.string()), ('request_time_utc', UTC), ('request_source_file', pa.string()),
    ('request_source_row', pa.int64()), ('session_id', pa.string()), ('user_id', pa.string()),
    ('candidate_product_id', pa.string()), ('candidate_position', pa.int16()), ('split', pa.string()),
    ('cf_cutoff_utc', UTC), ('cf_sha256', pa.string()),
    *((name, pa.float32()) for name in FEATURES), ('purchase_label', pa.int8()),
])


def ranking_exports(folder, database, output, relations_dir=None):
    october, oct_info = month_receipt(folder, 'Oct')
    end = int(NOV.timestamp())
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        count, = conn.execute('SELECT COUNT(*) FROM events WHERE ts >= ? AND ts < ?', (int(OCT.timestamp()), end)).fetchone()
        if count != oct_info['sample_rows']:
            raise ValueError('Event index and common October receipt differ')
        previous = None
        indexed = conn.execute('SELECT event_id,ts,source,row_no,user_id,item_id,action FROM events WHERE ts >= ? AND ts < ? ORDER BY ts,source,row_no',
                               (int(OCT.timestamp()), end))
        columns = ['event_id', 'event_time', 'source', 'event_seq', 'user_id', 'product_id', 'event_type']
        common = pq.read_table(october, columns=columns).sort_by(
            [('event_time', 'ascending'), ('source', 'ascending'), ('event_seq', 'ascending')])
        for batch in common.to_batches(max_chunksize=8192):
            for row in batch.to_pylist():
                actual = next(indexed, None)
                expected = (row['event_id'], int(row['event_time'].timestamp()), row['source'],
                            row['event_seq'], row['user_id'], row['product_id'],
                            ('view', 'cart', 'purchase').index(row['event_type']))
                if actual != expected:
                    raise ValueError(f'Common Parquet event differs from index: {row["event_id"]}')
                previous = actual
        if previous is None or next(indexed, None) is not None:
            raise ValueError('Empty or incomplete common index check')
    del common
    config = {**load_policy(), 'rank_train': [iso(timestamp('2019-10-08T00:00:00Z')), '2019-10-25T00:00:00Z'],
              'validation': ['2019-10-25T00:00:00Z', NOV.isoformat()],
              'test': [NOV.isoformat()] * 2, 'future': [NOV.isoformat()] * 2, 'queries_per_session': 3,
              'query_limits': {'rank_train': 20000, 'validation': 6000, 'test': 0, 'future': 0}}
    timeline = FourRelations(database, config, output, relations_dir)
    config['cf_history_start'] = OCT.isoformat()
    start = timestamp(config['rank_train'][0])
    events, sessions = read_month(database, start, end, config['session_gap_seconds'], config['session_gap_boundary'])
    plan, plan_counts = query_plan(events, sessions, config)
    requests = {events[order].event_id: (events[order], split) for order, split in plan.items()}
    counts, requests_per_snapshot, positive_per_snapshot = Counter(), Counter(), Counter()
    path = output / 'october_recommendation_features_18.parquet'

    def rows():
        state = PriceState(config)
        previous = {}
        interest_history = defaultdict(deque)
        current_events = {}
        replayed = 0
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
            cursor = conn.execute('SELECT * FROM events WHERE ts >= ? AND ts <= ? ORDER BY ts,source,row_no',
                                  (int(OCT.timestamp()), max(event.ts for event, _ in requests.values())))
            for order, raw in enumerate(cursor):
                event = Event(*raw, order=order)
                prior = previous.get(event.user)
                event.session = (prior.session if prior and event.ts-prior.ts <= config['session_gap_seconds']
                                 else event.event_id)
                previous[event.user] = event
                state.observe(event)
                history = interest_history[event.user]
                history.append(event)
                while history and history[0].ts < event.ts - 8 * 86400 and history[0].session != event.session:
                    history.popleft()
                if not current_events.get(event.user) or current_events[event.user][-1].session != event.session:
                    current_events[event.user] = []
                current_events[event.user].append(event)
                if event.event_id not in requests:
                    continue
                planned, split = requests[event.event_id]
                cutoff, relations = timeline.for_request(event.ts)
                midnight = event.ts // 86400 * 86400
                batches = (InterestBatch(midnight, midnight), InterestBatch(midnight-86400, midnight-86400))
                prior_interest = reconstruct_prior_interest(history, event, interest_batches=batches)
                purchased = {item for at, item in state.purchases[event.user]
                             if at > event.ts - config['purchase_exclusion_days'] * 86400}
                result = request_team_candidates(state, event, relations, tuple(config['request_weights']),
                    prior_interest=prior_interest, current_events=current_events[event.user],
                    user_purchases=purchased, browser_purchases=())
                matrix, items = result['features'], result['items']
                if (matrix.shape != (len(items), len(FEATURES)) or matrix.dtype != np.float32
                        or len(set(items)) != len(items) or len(items) > 100 or not np.isfinite(matrix).all()):
                    raise ValueError(f'Invalid candidate inputs for {event.event_id}')
                truth, _ = targets(sessions[planned.session], planned, state.metadata.keys(), result['excluded'])
                stamp = datetime.fromtimestamp(event.ts, timezone.utc)
                cutoff_stamp = datetime.fromtimestamp(cutoff, timezone.utc)
                requests_per_snapshot[iso(cutoff)] += 1
                positive_per_snapshot[iso(cutoff)] += sum(item in truth for item in items)
                replayed += 1
                if replayed % 2000 == 0:
                    print(f'Ranking requests {replayed:,}/{len(requests):,}', flush=True)
                for rank, (item, values) in enumerate(zip(items, matrix, strict=True), 1):
                    yield {
                        'request_event_id': event.event_id, 'request_time_utc': stamp,
                        'request_source_file': event.source, 'request_source_row': event.row_no,
                        'session_id': event.session, 'user_id': str(event.user),
                        'candidate_product_id': str(item), 'candidate_position': rank, 'split': split,
                        'cf_cutoff_utc': cutoff_stamp, 'cf_sha256': timeline.receipts[cutoff]['sha256'],
                        **{name: float(value) for name, value in zip(FEATURES, values, strict=True)},
                        'purchase_label': int(item in truth),
                    }
        if replayed != len(requests):
            raise ValueError('Some planned October requests were not replayed')

    write_rows(path, RANKING, rows(), counts, lambda row: row['split'])
    for batch in pq.ParquetFile(path).iter_batches(columns=['request_time_utc', 'cf_cutoff_utc']):
        for request_time, used in zip(*[column.to_pylist() for column in batch.columns], strict=True):
            expected = max(day for day in RELATION_DAYS if day <= request_time.day)
            if used != OCT.replace(day=expected) or used > request_time:
                raise ValueError('On-disk row references the wrong relationship snapshot')
    if set(timeline.receipts) != set(timeline.cutoffs):
        raise ValueError('The export did not use all four relationship snapshots')
    write_json(output / 'verification.json', {
        'common_input': oct_info, 'indexed_event_comparison_count': count,
        'feature_order': FEATURES, 'feature_dtype': 'float32', 'price_policy': PRICE_POLICY,
        'interest_policy': 'shared-session-portions-v1; 20+10 daily plus live; no recut',
        'interest_publication_policy': 'UTC midnight; replay paused at the day boundary',
        'query_plan': plan_counts, 'requests_per_snapshot': dict(requests_per_snapshot),
        'positive_candidate_rows_per_snapshot': dict(positive_per_snapshot),
        'candidate_rows_per_split': dict(counts), 'snapshots': list(timeline.receipts.values()),
        'all_candidate_rows_cutoff_verified': True,
        'same_session_future_purchase_only': True,
        'files': [receipt(path, rows=sum(counts.values()))],
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('purchase', 'ranking'))
    parser.add_argument('--common', type=Path, required=True)
    parser.add_argument('--database', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--relations-dir', type=Path, help='Reuse verified October weekly CF artifacts')
    args = parser.parse_args()
    if args.kind == 'ranking' and args.database is None:
        parser.error('--database is required for ranking')
    args.output.mkdir(parents=True)
    if args.kind == 'purchase':
        purchase_exports(args.common, args.output)
    else:
        ranking_exports(args.common, args.database, args.output, args.relations_dir)


if __name__ == '__main__':
    main()
