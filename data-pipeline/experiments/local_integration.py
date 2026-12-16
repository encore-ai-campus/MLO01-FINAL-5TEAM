"""Check the exported training contract against one real local serving request."""
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from reco.core import FEATURES, timestamp
from reco.store import checksum
from reco.team_replay import data_receipt, load_policy, recommend


def read_verified(folder, manifest, name):
    path = folder / name
    expected = manifest['files'][name]
    if checksum(path) != expected['sha256']:
        raise ValueError(f'Checksum differs for {name}')
    result = pq.read_table(path)
    if result.num_rows != expected['rows']:
        raise ValueError(f'Row count differs for {name}')
    return result


def ml_inputs(folder, manifest):
    visits = read_verified(folder, manifest, 'visit_outcomes.parquet').to_pylist()
    outcomes = {row['visit_id']: row for row in visits}
    assert len(outcomes) == len(visits)
    for visit in visits:
        if visit['is_closed']:
            assert visit['started_at'] <= visit['last_event_at'] <= visit['closed_at'] <= visit['watermark']
            assert visit['purchased'] == bool(visit['purchased_product_ids'])
        else:
            assert all(visit[key] is None for key in ('closed_at', 'purchased', 'purchased_product_ids'))
    features = read_verified(folder, manifest, 'training_features.parquet')
    assert [field.name for field in features.schema if field.type == pa.float32()] == FEATURES == manifest['feature_order']
    grouped = defaultdict(list)
    for row in features.to_pylist():
        visit = outcomes[row['visit_id']]
        assert visit['is_closed'] and visit['user_id'] == row['user_id']
        assert visit['started_at'] <= row['request_time'] <= visit['last_event_at']
        assert row['purchase_label'] in (0, 1)
        assert not row['purchase_label'] or row['candidate_product_id'] in visit['purchased_product_ids']
        grouped[row['request_event_id']].append(row)

    rows = [row for group in grouped.values() for row in group]
    for group in grouped.values():
        assert len({row['candidate_product_id'] for row in group}) == len(group)
        assert all(row['visit_id'] == group[0]['visit_id'] and row['request_time'] == group[0]['request_time']
                   for row in group)
    labels = [row['purchase_label'] for row in rows]
    matrix = np.asarray([[row[name] for name in FEATURES] for row in rows], dtype=np.float32)
    groups = [len(group) for group in grouped.values()]
    dataset = lgb.Dataset(matrix, label=labels, group=groups, feature_name=FEATURES,
                          params={'verbosity': -1, 'num_threads': 1}).construct()
    assert dataset.num_data() == len(rows) and dataset.num_feature() == len(FEATURES)
    np.testing.assert_array_equal(dataset.get_group(), groups)
    np.testing.assert_array_equal(dataset.get_label(), labels)

    selected = min((group for group in grouped.values() if any(row['purchase_label'] for row in group)),
                   key=lambda group: (group[0]['request_time'], group[0]['request_event_id']))
    summary = {'visit_rows': len(visits), 'closed_visits': sum(visit['is_closed'] for visit in visits),
               'pending_visits': sum(not visit['is_closed'] for visit in visits),
               'training_rows': dataset.num_data(), 'request_groups': len(groups),
               'feature_columns': dataset.num_feature(), 'positive_labels': sum(labels)}
    return selected, summary


def verify(tables, database, cache, *, on_features=None, user_context=None):
    manifest = json.loads((tables / 'manifest.json').read_text(encoding='utf-8'))
    receipt = data_receipt(database, 'local')
    assert receipt['manifest_sha256'] == manifest['manifest_sha256']
    selected, ml = ml_inputs(tables, manifest)
    first = selected[0]
    candidates = [row['candidate_product_id'] for row in selected]
    reference = np.asarray([[row[name] for name in FEATURES] for row in selected], dtype=np.float32)

    def compare(event, query):
        assert event.session == first['visit_id'] and event.user == first['user_id']
        assert event.ts == int(first['request_time'].timestamp())
        assert (event.source, event.row_no) == (first['request_source'], first['request_event_seq'])
        assert query['items'] == candidates
        assert query['features'].dtype == reference.dtype
        np.testing.assert_array_equal(query['features'], reference)
        if on_features is not None:
            on_features(event, query)

    # The training export uses the base candidate policy. Match it for this check.
    policy = {**load_policy(), 'demo_prior_visit_candidate_limit': 0}
    result = recommend(database, policy, cache, receipt, timestamp(manifest['retriever_cutoff']),
                       first['request_event_id'], ranking='hybrid', on_features=compare, user_context=user_context)
    assert result['relation_sha256'] == manifest['retriever_sha256']
    recommended = result['recommended_item_ids']
    assert len(recommended) == len(set(recommended)) == 10 and set(recommended) <= set(candidates)
    return {'ml_input': ml, 'serving': result, 'visit_id': first['visit_id'],
            'scope': 'Existing local serving replay and base candidate policy; no model training or team API call.',
            'candidate_order_matches': True, 'feature_values_compared': len(candidates) * len(FEATURES),
            'feature_mismatches': 0, 'purchased_candidates': [row['candidate_product_id'] for row in selected
                                                              if row['purchase_label']]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tables', type=Path, default=ROOT / 'data/week3-training-tables')
    parser.add_argument('--events', type=Path, default=ROOT / 'data/events-through-dec-2pct.sqlite')
    parser.add_argument('--cache', type=Path, default=ROOT / 'artifacts-team-replay-local')
    parser.add_argument('--output', type=Path, default=ROOT / 'data/week3-local-integration/verification.json')
    args = parser.parse_args()
    verification = verify(args.tables, args.events, args.cache)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(verification, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(verification, indent=2))
