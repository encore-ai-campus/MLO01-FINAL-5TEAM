"""Exercise local feedback transport, Delta idempotence and cross-log joins."""
import argparse
import json
import subprocess
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path

from confluent_kafka import __version__ as kafka_client_version
from confluent_kafka.admin import NewTopic

from tool_kafka import acknowledged_producer, create_topics, open_consumer, send_record, topic_bounds

from benchmark_refined import BOOTSTRAP, COMPOSE, ENVIRONMENT, ROOT, event_topic_configs


def feedback_fixture():
    rows = []
    for source, replay_run in (('replay', 'visit-replay'), ('human_demo', 'visit-human_demo'),
                               ('load_test', 'visit-load_test'), ('human_demo', None)):
        common = {
            'request_id': 'request-01', 'source': source,
            'session_id': 'session-01', 'user_id': None if source == 'human_demo' else f'{source}:user-1',
            'event_time': '2026-11-20T00:00:00Z', 'replay_time': '2019-11-17T12:37:00Z',
            'feature_as_of': '2019-11-17T12:36:59Z', 'feature_revision': 'run-1:0:24',
        }
        if replay_run is not None:
            common['replay_run_id'] = replay_run
        rows.extend([
            {**common, 'log_id': 'click-1', 'log_type': 'click', 'model_version': 'reco-v1',
             'impression_id': 'impression-1', 'product_id': 102, 'position': 1},
            {**common, 'log_id': 'impression-1', 'log_type': 'impression', 'model_version': 'reco-v1',
             'product_id': 102, 'position': 1},
            {**common, 'log_id': 'impression-2', 'log_type': 'impression', 'model_version': 'reco-v1',
             'product_id': 103, 'position': 2},
            {**common, 'log_id': 'prediction-1', 'log_type': 'prediction', 'model_version': 'purchase-v1',
             'prediction_id': f'prediction-{replay_run or "live"}', 'prediction_probability': .42},
        ])
    return rows


def parse(output, marker):
    return [json.loads(line[len(marker):]) for line in output.splitlines() if line.startswith(marker)]


def verify(out, compose_override=None):
    run_id = 'feedback-' + uuid.uuid4().hex[:10]
    artifacts = out / run_id
    artifacts.mkdir(parents=True)

    def run(label, options, error=None):
        path = artifacts / f'{label}.log'
        print(f'Running {label}', flush=True)
        with path.open('wb') as log:
            compose = COMPOSE + (['-f', str(compose_override.resolve())] if compose_override else [])
            result = subprocess.run(compose + options, cwd=ROOT, env=ENVIRONMENT, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=360 if compose_override else 180)
        output = path.read_text(encoding='utf-8', errors='replace')
        if (error is None and result.returncode) or (error and (not result.returncode or error not in output)):
            raise RuntimeError(f'{label} returned {result.returncode}. {output[-5000:]}')
        return output

    def spark(label, stage, *args, error=None):
        return run(label, ['run', '--no-deps', '--rm', 'spark', '--feedback-stage', stage,
                           '--run-id', run_id, '--topic', run_id, *args], error)

    run('00-services', ['up', '-d', '--wait', 'kafka'])
    create_topics(BOOTSTRAP, [NewTopic(run_id, 2, 1, config=event_topic_configs(1))])
    expected = feedback_fixture()
    (artifacts / 'fixture.json').write_text(json.dumps(expected, indent=2) + '\n', encoding='utf-8')
    first = [row for row in expected if row['log_type'] == 'click']
    parents = [row for row in expected if row['log_type'] != 'click']
    with acknowledged_producer(BOOTSTRAP) as producer:
        def emit(rows):
            for row in rows:
                send_record(producer, run_id, key=row['log_id'].encode(),
                              value=json.dumps(row).encode(), timeout=15)

        emit(first + first)
        spark('01-crash-after-commit', 'ingest', '--fail-after-delta', error='INJECTED_FEEDBACK_FAILURE_AFTER_DELTA')
        live_click = next(row for row in first if 'replay_run_id' not in row)
        live_impression = next(row for row in parents
                              if 'replay_run_id' not in row and row['log_id'] == 'impression-1')
        emit(parents + expected + [{**live_click, 'replay_run_id': ' '}])
        spark('02-restart-and-resend', 'ingest')
        emit([{**live_impression, 'replay_run_id': None, 'position': 99}])
        spark('03-reject-conflicting-resend', 'ingest', error='Conflicting payload for the same feedback log ID')
    output = spark('04-delta-readback-and-joins', 'inspect')
    rows = parse(output, 'FEEDBACK_ROW ')
    joins = parse(output, 'FEEDBACK_JOIN ')
    keys = {(row['replay_run_id'], row['log_id']) for row in rows}
    expected_by_id = {(row.get('replay_run_id'), row['log_id']): row for row in expected}
    assert len(rows) == len(keys) and keys == set(expected_by_id)
    timestamps = {'event_time', 'replay_time', 'feature_as_of'}
    for row in rows:
        original = expected_by_id[row['replay_run_id'], row['log_id']]
        assert all(row[field] == value for field, value in original.items() if field not in timestamps)
        assert all(row[field].replace(' ', 'T') + 'Z' == original[field] for field in timestamps)
    assert len(joins) == 4
    assert all(link['matched_impression'] == 'impression-1'
               and link['prediction_id'] == f"prediction-{link['replay_run_id'] or 'live'}" for link in joins)
    counts = {source: dict(Counter(row['log_type'] for row in rows if row['source'] == source))
              for source in sorted({row['source'] for row in rows})}
    live = [row for row in rows if row['replay_run_id'] is None]
    assert len(live) == 4 and all(row['source'] == 'human_demo' for row in live)
    assert counts == {'replay': {'prediction': 1, 'impression': 2, 'click': 1},
                      'load_test': {'prediction': 1, 'impression': 2, 'click': 1},
                      'human_demo': {'prediction': 2, 'impression': 4, 'click': 2}}
    eligible = [row for row in rows if row['source'] == 'replay']
    assert len(eligible) == 4
    with closing(open_consumer(BOOTSTRAP)) as consumer:
        broker_records = sum(end for _, end in topic_bounds(consumer, run_id).values())
    assert broker_records == 38
    report = {'run_id': run_id, 'kafka_client_version': kafka_client_version,
              'kafka_records': broker_records, 'delta_rows': len(rows),
              'resent_matching_messages': 21, 'conflicting_resend_rejected': 1,
              'unique_delta_keys': len(keys), 'missing_delta_keys': 0, 'duplicate_delta_keys': 0,
              'by_source': counts, 'fully_linked_clicks': len(joins), 'links': joins,
              'default_replay_filter_rows': len(eligible), 'default_replay_filter_excluded': len(rows) - len(eligible),
              'restarted_after_delta_commit': True, 'guest_user_id_preserved_as_null': True,
              'null_run_rows': len(live), 'blank_run_resend_deduplicated': True,
              'same_log_id_in_live_and_replay_kept_separately': True}
    (artifacts / 'verification.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'data/week3-feedback')
    parser.add_argument('--compose-override', type=Path)
    options = parser.parse_args()
    verify(options.output, options.compose_override)
