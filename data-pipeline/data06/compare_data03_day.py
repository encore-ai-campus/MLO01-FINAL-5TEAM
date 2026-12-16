"""Compare Spark triggers and Kafka direct Redis on the same 10x replay."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from zipfile import ZIP_DEFLATED, ZipFile
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import redis
from confluent_kafka.admin import AdminClient, NewTopic

from benchmark_refined import ROOT, Workload, read_window
from compare_cluster_modes import BROKERS, LOCAL_SPARK
from run_cluster_check import BOOTSTRAP, ENV, KAFKA
from run_direct_day_check import inputs, prevent_idle_sleep, save
from run_load_failure_check import compare_sinks
from tool_kafka import acknowledged_producer, create_topics, read_snapshot, send_record, topic_metadata
from verify_refined import markers, percentiles
from host_metrics import host_memory


MODES = {'spark-500ms': '500 milliseconds', 'spark-1s': '1 second', 'direct': None}
DELTA_TRIGGER = '30 seconds'
DECISION_TRIGGER = '500 milliseconds'
REDIS_DIRECT = Path(__file__).with_name('compose.redis-direct.yaml')
CODE = Path(__file__).resolve().parent
ISOLATED_BOOTSTRAP = '127.0.0.1:39451,127.0.0.1:39452,127.0.0.1:39453'
LABELS = {'spark-500ms': 'Spark 0.5초', 'spark-1s': 'Spark 1초', 'direct': 'Kafka 직접 읽기'}
REDIS_LATENCY_TARGET_MS = {'p95_ms': 3000, 'p99_ms': 5000}
INLINE_GC = re.compile(r'(?<=\S)\[\d+(?:\.\d+)?s\]\[\w+\]\[(?:gc|gc,[^\]]+)\] GC\(\d+\)[^\r\n]*\r?\n')
LOCAL_SPARK_LIMITS = {
    'DATA06_LOCAL_SPARK_DRIVER_MEMORY': '2g',
    'DATA06_LOCAL_SPARK_UI_ENABLED': 'false',
    'DATA06_LOCAL_SPARK_RETAINED_JOBS': '40',
    'DATA06_LOCAL_SPARK_RETAINED_STAGES': '100',
    'DATA06_LOCAL_SPARK_RETAINED_EXECUTIONS': '30',
    'DATA06_LOCAL_SPARK_DRIVER_JAVA_OPTIONS': '-Xlog:gc=info:file=/tmp/data03-gc.log:uptime,level,tags',
}
DELTA_ENVIRONMENT = {'delta': {'DATA06_LOCAL_SPARK_DRIVER_MEMORY':
                               os.environ.get('DATA06_DELTA_BENCHMARK_HEAP', '4g')}}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_with_key(bootstrap, topic):
    return [(r.partition(), r.offset(), r.timestamp()[1], r.key().decode(), json.loads(r.value()))
            for r in read_snapshot(bootstrap, topic, timeout=240)]


def audit_event_ids(raw, refined):
    keys = {(p, o): key for p, o, _, key, _ in raw}
    passed = defaultdict(set)
    counts = Counter()
    for _, _, _, _, row in refined:
        if row['status'] == 'accepted':
            origin = (row['origin_partition'], row['origin_offset'])
            event_id = row['event_id']
            passed[event_id].add(keys[origin])
            counts[event_id] += 1
    violations = {eid: sorted(key_set) for eid, key_set in passed.items() if len(key_set) > 1}
    return {'accepted_distinct_event_ids': len(passed),
            'accepted_duplicate_event_ids': sum(count > 1 for count in counts.values()),
            'accepted_cross_key_event_ids': len(violations),
            'examples': dict(list(violations.items())[:10])}


def read_latency(test, raw, refined):
    measured = set(pq.read_table(test.folder / 'workload.parquet', columns=['event_id'])['event_id'].to_pylist())
    stamps = {(p, o): stamp for p, o, stamp, _, row in raw if row['event_id'] in measured}
    by_origin = {(row['origin_partition'], row['origin_offset']): (p, o, stamp)
                 for p, o, stamp, _, row in refined if row['event_id'] in measured}
    if stamps.keys() != by_origin.keys():
        raise ValueError('Raw and refined positions differ')
    path = test.folder / f'{test.run_id}-live-redis.log'
    # Older combined logs can contain JVM GC output in the middle of a Python line.
    logged = INLINE_GC.sub('', path.read_text(encoding='utf-8', errors='replace'))
    first = min(stamps.values())
    points = [point for point in markers(logged, 'DATA06_LATENCY ') if point[0] >= first]
    if len(points) != test.size or len(stamps) != test.size:
        raise ValueError(f'Expected {test.size} measured inputs and writes, got {len(stamps)} and {len(points)}')
    metrics = {label: percentiles(points, start, end) for label, start, end in (
        ('action_to_decision', 0, 1), ('decision_to_refined', 1, 2),
        ('refined_to_redis', 2, 3), ('action_to_redis', 0, 3))}
    metrics['redis_latency_targets'] = {name: {'threshold_ms': target,
                                              'measured_ms': metrics['action_to_redis'][name],
                                              'passed': metrics['action_to_redis'][name] <= target}
                                        for name, target in REDIS_LATENCY_TARGET_MS.items()}
    cutoff = max(stamps.values())
    metrics['freshness'] = {
        'events': len(stamps), 'end_of_input_ms': cutoff,
        'unapplied_at_end_of_input': sum(point[3] > cutoff for point in points),
        'by_threshold': {f'{seconds}s': {
            'full_drain': sum(point[3] - point[0] <= seconds * 1000 for point in points),
            'end_of_input': sum(point[3] <= cutoff and point[3] - point[0] <= seconds * 1000 for point in points)
        } for seconds in (3, 5, 10, 30, 60)},
    }
    return metrics


def resume_interrupted(folder):
    """Recover the first case using its original Kafka topics and Spark checkpoints."""
    folder = folder.resolve()
    previous = json.loads((folder / 'verification.json').read_text(encoding='utf-8'))
    mode = previous['running']['mode']
    if not previous['isolated_kafka'] or mode != 'spark-500ms' or previous['complete']:
        raise ValueError('Expected the interrupted isolated Spark 0.5-second run')
    compose = LOCAL_SPARK.copy()
    compose[compose.index('-p') + 1] = 'mlo-data03-day-isolated'
    compose += ['-f', str(folder / 'compose.json'), '-f', str(CODE / 'compose.data03-isolated.yaml')]
    environment = {**ENV, **previous['local_spark_settings'], 'DATA06_REDIS_PORT': '36651'}
    test = Workload(folder, mode, previous['delta_trigger'], previous['warmup'], previous['events'],
                    decision_trigger=previous['decision_trigger'], redis_trigger=MODES[mode], compose=compose,
                    bootstrap=previous['bootstrap'], kafka=KAFKA, environment=environment,
                    decision_publisher='driver', redis_batch_writes=True, create_topics=False)
    path = folder / 'recovery-verification.json'
    report = {'run_id': test.run_id, 'complete': False, 'phase': 'checking_kafka',
              'delta_heap': DELTA_ENVIRONMENT['delta']['DATA06_LOCAL_SPARK_DRIVER_MEMORY'],
              'comparison_eligible': False}
    save(path, report)
    try:
        raw = read_with_key(test.bootstrap, test.actions)
        from reco.replay_parquet import events_in_order

        accepted_ids = Counter(row[-1]['event_id'] for row in raw)
        warm_ids = Counter(row['event_id'] for row in events_in_order(folder / 'warm.parquet'))
        workload = pq.read_table(folder / 'workload.parquet')
        ordered_ids = workload['event_id'].to_pylist()
        prefix = len(raw) - test.warm
        if not 0 <= prefix <= test.size or accepted_ids != warm_ids + Counter(ordered_ids[:prefix]):
            raise ValueError('Kafka records do not match a unique, contiguous prefix of the original input')
        remaining = workload.slice(prefix)
        report.update(phase='replaying_after_restart', previously_published=prefix,
                      remaining=remaining.num_rows,
                      resume_event_time_utc=remaining['event_time'][0].as_py().isoformat() if len(remaining) else None)
        save(path, report)
        options = {'delta': ('--batch-size', str(previous['delta_batch_size'])),
                   'decision': ('--decision-state-partitions', '2')}
        if remaining.num_rows:
            pq.write_table(remaining, folder / 'recovery-tail.parquet')
        with test.workers('live', stage_options=options, stage_environment=DELTA_ENVIRONMENT,
                          append_logs=True) as (workers, _):
            def supervise():
                for name, process in workers.items():
                    if process.poll() is not None:
                        raise RuntimeError(f'{name} stopped during recovery')

            if remaining.num_rows:
                test.publish('recovery-tail', previous['speed'], timeout=9600, supervise=supervise)
            report['phase'] = 'draining_after_restart'
            save(path, report)
            test.wait(workers, 'live', test.warm + test.size, timeout=1800)
        raw, refined = [read_with_key(test.bootstrap, name) for name in (test.actions, test.refined)]
        report['event_id_audit'] = audit_event_ids(raw, refined)
        report['sink_integrity'] = compare_sinks(test, timeout=900, raw=[(*row[:3], row[4]) for row in raw],
                                                refined=[(*row[:3], row[4]) for row in refined])
        report['complete'] = True
        report['phase'] = 'complete'
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        save(path, report)


def mount_decision_checkpoint(test, storage):
    if storage == 'docker-volume':
        return
    host_checkpoint = test.folder / 'checkpoints' / test.run_id
    host_checkpoint.mkdir(parents=True)
    mount = test.folder / f'{test.run_id}-checkpoint-mount.json'
    mount.write_text(json.dumps({'services': {'spark': {'volumes': [{
        'type': 'bind', 'source': host_checkpoint.as_posix(),
        'target': f'/state/split/{test.run_id}/decision-spark-checkpoint',
    }]}}}), encoding='utf-8')
    test.decision_compose = test.compose + ['-f', str(mount)]


def cross_key_probe(folder, compose, bootstrap, environment, *, kafka=KAFKA, replication=3,
                    decision_changelog=False, decision_collection='rows', checkpoint_storage='docker-volume',
                    trim_shuffle_payload=False, cache_last_order=False, expect_cross_key_guard=True,
                    owner_buckets=1024):
    test = Workload(folder, 'cross-key', DELTA_TRIGGER, 0, 5, compose=compose, bootstrap=bootstrap,
                    kafka=kafka, environment=environment, replication=replication, decision_publisher='driver')
    mount_decision_checkpoint(test, checkpoint_storage)
    event_id = 'web:13a9d759-6acd-4d3e-9a23-492da94f49a9'
    first, second = 'web-' + str(uuid4()), 'web-' + str(uuid4())
    followup = 'web:' + str(uuid4())
    base = {'source': 'web', 'replay_run_id': test.run_id, 'event_id': event_id, 'event_type': 'view',
            'event_time_utc': '2019-11-17T12:37:00Z', 'replay_time_utc': '2019-11-17T12:37:00Z',
            'produced_at_utc': '2019-11-17T12:37:00Z', 'schema_version': '1',
            'category_id': None, 'category_code': None, 'brand': None, 'price': None,
            'user_id': None, 'product_id': '55', 'sequence': 1}
    def send(producer, partition, key, **overrides):
        record = send_record(producer, test.actions, key=key.encode(), partition=partition, timeout=15,
                             value=json.dumps({**base, 'raw_session_id': key, **overrides}).encode())
        return partition, record.offset()

    def drain(phase, count):
        options = {'decision': ('--decision-collection', decision_collection)
                   + (('--decision-owner-buckets', str(owner_buckets)) if owner_buckets != 1024 else ())
                   + (('--decision-changelog',) if decision_changelog else ())
                   + (('--decision-trim-shuffle-payload',) if trim_shuffle_payload else ())
                   + (('--decision-cache-last-order',) if cache_last_order else ())}
        with test.workers(phase, stages=('decision',), stage_options=options) as (workers, _):
            start = time.monotonic()
            while time.monotonic() - start < 260:
                if workers['decision'].poll() is not None:
                    raise RuntimeError(f'Cross-key decision worker stopped during {phase}')
                batches = test.progress('decision', phase)
                if batches and sum(json.loads(batches[-1]['end_offsets'])[test.actions].values()) == count:
                    return
                time.sleep(.5)
            raise TimeoutError(f'Cross-key audit did not drain during {phase}')

    with acknowledged_producer(bootstrap) as producer:
        original = send(producer, 0, first)
        same_key = send(producer, 0, first)
        other_key = send(producer, 1, second)
        drain('audit', 3)
        after_restart = send(producer, 1, second)
        next_action = send(producer, 1, second, event_id=followup, sequence=2)
        drain('audit-restart', 5)
    raw, refined = [read_with_key(bootstrap, name) for name in (test.actions, test.refined)]
    assert len(raw) == len(refined) == 5
    actual = {(row['origin_partition'], row['origin_offset']): (row['status'], row['session_id'])
              for *_, row in refined}
    assert actual == {original: ('accepted', event_id), same_key: ('duplicate', None),
                      other_key: ('duplicate', None) if expect_cross_key_guard else ('accepted', event_id),
                      after_restart: ('duplicate', None),
                      next_action: ('accepted', followup if expect_cross_key_guard else event_id)}, actual
    return {'run_id': test.run_id, 'input_records': len(raw), 'checkpoint_reused': True,
            'duplicate_did_not_open_second_session': expect_cross_key_guard,
            'statuses': dict(Counter(row['status'] for *_, row in refined)), **audit_event_ids(raw, refined)}


def check_brokers(bootstrap, prefix):
    topic = f'{prefix}-preflight'
    create_topics(bootstrap, [NewTopic(topic, 3, 3, config={'min.insync.replicas': '2',
                                                           'message.timestamp.type': 'LogAppendTime'})])
    client = AdminClient({'bootstrap.servers': bootstrap})
    with acknowledged_producer(bootstrap) as producer:
        started = time.monotonic()
        while time.monotonic() - started < 90:
            metadata = topic_metadata(client, topic)
            if all(len(p.isrs) == 3 and p.leader >= 0 for p in metadata.partitions.values()):
                break
            time.sleep(1)
        else:
            raise RuntimeError('Kafka preflight did not reach three in-sync replicas')
        leaders = sorted({p.leader for p in metadata.partitions.values()})
        if len(leaders) != 3:
            raise RuntimeError(f'Kafka preflight expected three leaders, got {leaders}')
        for partition in range(3):
            for index in range(5):
                send_record(producer, topic, key=b'data03-preflight', value=str(index).encode(),
                            partition=partition, timeout=15)
    if sum(1 for _ in read_snapshot(bootstrap, topic, timeout=20)) != 15:
        raise RuntimeError('Kafka preflight readback mismatch')
    return {'leaders': leaders, 'isr_per_partition': 3, 'acknowledged_and_read_back': 15}


def write_pm_evidence(folder, report, destination, *, filename='19_하루치_10배속_세조건_비교', card=19):
    title = '완료' if report['complete'] else '중단' if report.get('error') else '진행 중'
    rows = []
    for mode, label in LABELS.items():
        case = report['cases'].get(mode)
        if case is None:
            phase = report.get('running', {})
            status = ('중단' if mode in report.get('case_errors', {}) else
                      title if phase.get('mode') == mode else '미실측')
            rows.append(f'| {label} | {status} | — | — | — | — | — | — |')
            continue
        latency = case['latency']
        segments = [f"{latency[k]['p95_ms']/1000:.3f} / {latency[k]['p99_ms']/1000:.3f}"
                    for k in ('action_to_decision', 'decision_to_refined', 'refined_to_redis', 'action_to_redis')]
        frs = latency['freshness']
        fresh = frs['by_threshold']['5s']['end_of_input']
        integrity = case['sink_integrity']
        sinks = (f"{integrity['missing_or_extra_origin_positions']} / "
                 f"{integrity['duplicate_delta_origin_positions']} / {integrity['redis_double_applications']}")
        targets = latency['redis_latency_targets']
        result = ' / '.join('통과' if row['passed'] else '초과' for row in targets.values())
        rows.append(f"| {label} | {' | '.join(segments)} | {result} | {fresh:,}/{frs['events']:,} "
                    f"({100*fresh/frs['events']:.2f}%), 종료 미반영 {frs['unapplied_at_end_of_input']:,} | {sinks} |")
    task = '3주-데이터-01' if card == 167 else '2주-데이터-03'
    lines = [
        f'# {task} 하루치 10배속 Kafka → Redis 비교', '',
        f"- 실행 상태 **{title}**, 입력 {report['events']:,}건, 워밍업 {report['warmup']}건.",
        '- Kafka 3브로커·복제 3·최소 ISR 2·LogAppendTime·acks=all, 판정 0.5초 및 Delta 30초를 공통으로 사용.',
        f"- Delta JVM 힙 {report['delta_worker_settings']['DATA06_LOCAL_SPARK_DRIVER_MEMORY']}, Redis·판정 JVM 설정은 공통.",
        '- 조건마다 빈 Redis 논리 DB, 새 Kafka 토픽, 새 Spark 체크포인트에서 시작.',
        '- 재시도는 프로젝트·포트·볼륨을 분리한 Kafka에서 수행. 브로커 JVM 힙 및 장애 감지 여유를 늘리고 발행 사전 점검을 적용.', '',
        '| Redis 방식 | 행동→판정 | 판정→정제 Kafka | 정제 Kafka→Redis | 전체 | p95 3초 / p99 5초 | 5초 이내 반영 | 위치 차이 / Delta 중복 / Redis 중복 |',
        '| --- | --- | --- | --- | --- | --- | --- | --- |', *rows, '',
        '지연 단위는 초이며 각 구간은 p95 / p99 순서다. 신선도는 마지막 입력 시점에 미처리인 건을 실패로 센다.',
        'T-FRS-01의 99%는 요구사항에서 확인했다. 표의 5초는 비교용이다. 공식 제한 시간·관측 창은 미확인이다.',
        '다른 시간 임계값별 신선도와 정상 재생의 교차 키 감사는 verification.json에 있다.',
        'T-SYNC-01 기존 별도 시험은 556/556 일치, 최대 49.403초였다. 이 시험은 최종 저장소를 대조한다.', '',
        '## PM 댓글', '',
    ]
    if report.get('error'):
        lines += [f"중단 사유 — {report['error']}", '']
    if report.get('excluded_modes'):
        for mode, reason in report['excluded_modes'].items():
            lines += [f'비교 제외 — {LABELS[mode]}: {reason}', '']
    if card == 167:
        lines += [
            '11/30 PM 결정에 따라 #19에서 #167로 넘어온 자료다. 측정은 이 실행에 고정한 판정 코드로 진행했다.',
            '3주-데이터-07의 교차 키 중복 수정 전 실행이다. 예측 요청 Kafka 쓰기 확인을 포함한 새 순서의 T-LAT-02 측정은 남아 있다.',
            '',
        ]
    if report['complete']:
        lines += [f'@ducks9372 #{card} 동일한 11월 하루치 표본 {report["events"]:,}건을 10배속으로 비교했습니다. '
                  'Kafka 수신부터 Redis 반영까지 p95 3초·p99 5초 기준으로 대조했습니다.', '']
        for mode, case in report['cases'].items():
            latency = case['latency']
            overall = latency['action_to_redis']
            results = latency['redis_latency_targets']
            p95 = '통과' if results['p95_ms']['passed'] else '초과'
            p99 = '통과' if results['p99_ms']['passed'] else '초과'
            sinks = case['sink_integrity']
            lines.append(f"- {LABELS[mode]} p95 {overall['p95_ms']/1000:.3f}초({p95}), "
                         f"p99 {overall['p99_ms']/1000:.3f}초({p99}), "
                         f"원본 위치 누락·추가 {sinks['missing_or_extra_origin_positions']}건, "
                         f"Delta 중복 {sinks['duplicate_delta_origin_positions']}건, "
                         f"Redis 중복 반영 {sinks['redis_double_applications']}건")
        lines += ['', 'ZIP에 구간별 지연, 신선도, 이벤트 ID·Redis·Delta 대조 결과를 첨부했습니다.']
        if card == 167:
            lines += [
                'Spark 0.5초는 Kafka 발행 타임아웃으로 중단돼 두 완료 조건을 비교했습니다.',
                '예측 요청 쓰기 확인을 포함한 새 순서의 팀 목표 검증은 남아 있습니다.',
            ]
    elif report.get('error'):
        lines += ['@ducks9372 #19 하루치 비교 중단 상태를 공유드립니다. '
                  '첨부 자료에 중단 원인과 완료된 조건의 실측값을 기록했습니다.']
    else:
        lines += [f'@ducks9372 #19 격리된 로컬 Kafka에서 하루치 비교를 {title} 상태로 기록했습니다. '
                  '첨부 자료에 완료된 조건의 실측값과 현재 실행 상태를 정리했습니다.']
    body = '\n'.join(lines) + '\n'
    (destination / f'{filename}.md').write_text(body, encoding='utf-8')
    target = destination / f'{filename}.zip'
    temporary = target.with_suffix('.zip.tmp')
    with ZipFile(temporary, 'w', compression=ZIP_DEFLATED) as archive:
        archive.writestr('README.md', body)
        archive.writestr('verification.json', json.dumps(report, indent=2, ensure_ascii=False) + '\n')
        for path in sorted(folder.glob('*.log')):
            if path.name.endswith(('-warm.log', '-workload.log')) or (
                    report['complete'] and '-live-' in path.name
                    and any(f'-{mode}-live-' in path.name for mode in report['cases'])):
                archive.write(path, f'logs/{path.name}')
    temporary.replace(target)


def unused_redis_db(environment, assigned, *, dedicated_replay=False):
    # Replay features now use DB 0 by contract. Isolate runs with a dedicated
    # Redis service instead of silently writing DB 0 and verifying another DB.
    for db in ((0,) if dedicated_replay else range(1, 16)):
        if db in assigned:
            continue
        with redis.Redis(host='127.0.0.1', port=int(environment['DATA06_REDIS_PORT']), db=db,
                         socket_timeout=5) as client:
            if client.dbsize() == 0:
                return db
    raise RuntimeError('Use a fresh dedicated Redis service: replay feature DB 0 is not empty')


def compare_case(mode, folder, compose, bootstrap, environment, warm, size, report, checkpoint_report, pilot, redis_db):
    trigger = MODES[mode]
    direct = trigger is None
    test = Workload(folder, mode, DELTA_TRIGGER, warm, size, decision_trigger=DECISION_TRIGGER,
                    redis_trigger=trigger or '1 second', compose=compose,
                    bootstrap=bootstrap, environment=environment, replication=3, kafka=KAFKA,
                    decision_publisher='driver', redis_direct=direct, redis_batch_writes=not direct,
                    redis_compose=compose + ['-f', str(REDIS_DIRECT)] if direct else None, redis_db=redis_db)
    mount_decision_checkpoint(test, report['decision_checkpoint_storage'])
    report['running'] = {'mode': mode, 'run_id': test.run_id, 'phase': 'warming', 'redis_db': redis_db}
    checkpoint_report()
    test.publish('warm', 1_000_000)
    decision_options = ('--decision-state-partitions', '2', '--decision-collection', report['decision_collection'])
    if report.get('decision_owner_buckets', 1024) != 1024:
        decision_options += ('--decision-owner-buckets', str(report['decision_owner_buckets']))
    if report['decision_changelog']:
        decision_options += ('--decision-changelog',)
    if report['profile_decision_state']:
        decision_options += ('--profile-decision-state',)
    if report['decision_trim_shuffle_payload']:
        decision_options += ('--decision-trim-shuffle-payload',)
    if report['decision_cache_last_order']:
        decision_options += ('--decision-cache-last-order',)
    options = {'delta': ('--batch-size', '4000'), 'decision': decision_options}
    if direct:
        options['redis'] = ('--redis-direct-offsets', 'kafka')
        if report['redis_test_service']:
            options['redis'] += ('--redis-url', f"redis://{report['redis_test_service']}:6379/{redis_db}")
    with test.workers('live', stage_options=options, stage_environment=DELTA_ENVIRONMENT) as (workers, _):
        test.wait(workers, 'live', warm, timeout=330)
        report['running']['phase'] = 'replaying'
        report['running']['host_memory_before_replay'] = host_memory()
        checkpoint_report()

        def supervise():
            for name, process in workers.items():
                if process.poll() is not None:
                    raise RuntimeError(f'{name} stopped while replaying {mode}')

        test.publish('workload', 10, timeout=180 if pilot else 9600, supervise=supervise)
        report['running']['phase'] = 'draining'
        checkpoint_report()
        test.wait(workers, 'live', warm + size, timeout=1200)
        report['running']['host_memory_after_drain'] = host_memory()
    raw, refined = [read_with_key(bootstrap, name) for name in (test.actions, test.refined)]
    if report['profile_decision_state']:
        with (folder / f'{test.run_id}-spark-events.jsonl').open('wb') as event_log:
            subprocess.run(compose + ['run', '--no-deps', '--rm', '--entrypoint', '/bin/sh', 'spark',
                                      '-ec', 'find "$1" -type f -name "events_*" -exec cat {} +',
                                      'event-log', f'/state/split/{test.run_id}/decision-events'],
                           cwd=ROOT, env=environment, stdout=event_log, check=True, timeout=90)
    return {
        'run_id': test.run_id, 'redis_trigger': trigger, 'redis_db': redis_db,
        'host_memory_before_replay': report['running'].get('host_memory_before_replay'),
        'host_memory_after_drain': report['running'].get('host_memory_after_drain'),
        'latency': read_latency(test, raw, refined),
        'event_id_audit': audit_event_ids(raw, refined),
        'sink_integrity': compare_sinks(test, timeout=900, raw=[(*row[:3], row[4]) for row in raw],
                                        refined=[(*row[:3], row[4]) for row in refined]),
    }


def run(source, output, *, pilot=False, modes=MODES, isolated=False, pm_dir=None, decision_changelog=False,
        decision_collection='rows', checkpoint_storage='docker-volume', profile_decision_state=False,
        trim_shuffle_payload=False, cache_last_order=False, pre_cross_key_source=None,
        redis_test_service=None, redis_test_port=None, owner_buckets=1024, worker_source=None,
        skip_cross_key_probe=False, broker_health_interval=None):
    limits = {name: os.environ.get(name, default) for name, default in LOCAL_SPARK_LIMITS.items()}
    environment = {**ENV, **limits}
    folder = output.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    snapshot = folder / 'code'
    snapshot.mkdir()
    code_source = worker_source.resolve() if worker_source is not None else CODE
    for path in sorted(code_source.glob('*.py')) + [code_source / 'ivy.xml']:
        (snapshot / path.name).write_bytes(path.read_bytes())
    if pre_cross_key_source:
        # Adapt the call site in the benchmark copy; keep the historical module byte-identical.
        (snapshot / 'spark_decision.py').write_bytes(pre_cross_key_source.read_bytes())
        caller = snapshot / 'refined.py'
        source_text = caller.read_text(encoding='utf-8')
        current_args = ('seen_retention_ms=args.decision_id_retention_seconds * 1000,\n'
                        '                           trim_shuffle_payload=args.decision_trim_shuffle_payload,\n'
                        '                           cache_last_order=args.decision_cache_last_order)')
        if source_text.count(current_args) != 1:
            raise ValueError('Historical decision snapshot adapter no longer matches the call site')
        caller.write_text(source_text.replace(current_args,
                          'seen_retention_ms=args.decision_id_retention_seconds * 1000)'), encoding='utf-8')
    package = snapshot / 'online_features'
    package.mkdir()
    for path in sorted((code_source / 'online_features').glob('*.py')):
        (package / path.name).write_bytes(path.read_bytes())
    # The worker snapshot masks /opt/data06, so include the shared feature library.
    import shutil
    shutil.copytree(CODE.parents[1] / 'libs', snapshot / 'libs',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    override = folder / 'compose.json'
    override.write_text(json.dumps({'services': {'spark': {'volumes': [
        {'type': 'bind', 'source': snapshot.as_posix(), 'target': '/opt/data06', 'read_only': True}
    ]}}}), encoding='utf-8')
    compose = LOCAL_SPARK + ['-f', str(override)]
    bootstrap = BOOTSTRAP
    if isolated:
        compose[compose.index('-p') + 1] = 'mlo-data03-day-isolated'
        compose += ['-f', str(CODE / 'compose.data03-isolated.yaml')]
        environment['DATA06_REDIS_PORT'] = '36651'
        bootstrap = ISOLATED_BOOTSTRAP
    if broker_health_interval:
        if not isolated:
            raise ValueError('Health interval experiment requires isolated Kafka')
        health = folder / 'health-compose.json'
        health.write_text(json.dumps({'services': {broker: {'healthcheck': {'interval': broker_health_interval}}
                                                   for broker in BROKERS}}), encoding='utf-8')
        compose += ['-f', str(health)]
    if pilot:
        window, warm, size = read_window(source, folder)
    else:
        from datetime import datetime, timedelta, timezone

        start = datetime.combine(date(2019, 11, 17), datetime.min.time(), tzinfo=timezone.utc)
        end = start + timedelta(days=1)
        counts = inputs(source, folder, start, start + timedelta(hours=12), end)
        pq.write_table(pa.concat_tables([pq.read_table(folder / f'{p}.parquet') for p in ('before', 'after')]),
                       folder / 'workload.parquet')
        window, warm, size = [start.isoformat(), end.isoformat()], counts['warm'], counts['before'] + counts['after']
    report = {'complete': False, 'pilot': pilot, 'folder': str(folder), 'window_utc': window, 'events': size,
              'warmup': warm, 'speed': 10, 'replication': 3, 'min_insync_replicas': 2,
              'message_timestamp_type': 'LogAppendTime', 'producer_acks': 'all',
              'decision_trigger': DECISION_TRIGGER, 'delta_trigger': DELTA_TRIGGER, 'delta_batch_size': 4000,
              'decision_changelog': decision_changelog,
              'decision_owner_buckets': owner_buckets,
              'cross_key_probe_skipped': skip_cross_key_probe,
              'worker_source': str(code_source),
              'host_memory_at_start': host_memory(),
              'spark_image': environment.get('DATA06_SPARK_IMAGE'),
              'broker_health_interval': broker_health_interval,
              'decision_collection': decision_collection,
              'decision_checkpoint_storage': checkpoint_storage,
              'profile_decision_state': profile_decision_state,
              'decision_trim_shuffle_payload': trim_shuffle_payload,
              'decision_cache_last_order': cache_last_order,
              'pre_cross_key_source': str(pre_cross_key_source) if pre_cross_key_source else None,
              'redis_test_service': redis_test_service, 'redis_test_port': redis_test_port,
              'delta_worker_settings': DELTA_ENVIRONMENT['delta'],
              'local_spark_settings': limits, 'isolated_kafka': isolated, 'bootstrap': bootstrap,
              'inputs_sha256': {name: digest(folder / name) for name in ('warm.parquet', 'workload.parquet')},
              'worker_sha256': {path.relative_to(snapshot).as_posix(): digest(path)
                                for path in sorted(snapshot.rglob('*')) if path.is_file()},
              'cases': {}, 'case_errors': {}}
    manifest = folder / 'verification.json'
    def checkpoint_report():
        save(manifest, report)
        if pm_dir is not None and report['complete'] and set(report['cases']) == set(MODES):
            write_pm_evidence(folder, report, pm_dir)

    checkpoint_report()
    print(folder, flush=True)
    try:
        subprocess.run(compose + ['up', '-d', '--wait', '--wait-timeout', '120', 'redis', *BROKERS],
                       cwd=ROOT, env=environment, check=True, timeout=140)
        if isolated:
            report['kafka_preflight'] = check_brokers(bootstrap, folder.name)
            checkpoint_report()
        if pilot and not skip_cross_key_probe:
            report['injected_cross_key_audit'] = cross_key_probe(folder, compose, bootstrap, environment,
                                                                 decision_changelog=decision_changelog,
                                                                 decision_collection=decision_collection,
                                                                 checkpoint_storage=checkpoint_storage,
                                                                 trim_shuffle_payload=trim_shuffle_payload,
                                                                 cache_last_order=cache_last_order,
                                                                 expect_cross_key_guard=pre_cross_key_source is None,
                                                                 owner_buckets=owner_buckets)
            save(manifest, report)
        assigned = set()
        case_environment = {**environment, 'DATA06_REDIS_PORT': str(redis_test_port)} if redis_test_port else environment
        for mode in modes:
            try:
                db = unused_redis_db(case_environment, assigned, dedicated_replay=bool(redis_test_service))
                assigned.add(db)
                report['cases'][mode] = compare_case(mode, folder, compose, bootstrap, case_environment,
                                                     warm, size, report, checkpoint_report, pilot, db)
                print(f'Completed {mode}', flush=True)
            except Exception as error:
                report['case_errors'][mode] = str(error)
                print(f'{mode}: {error}', flush=True)
                if pilot:
                    raise
            report.pop('running', None)
            checkpoint_report()
        if report['case_errors']:
            raise RuntimeError('; '.join(f'{mode}: {reason}' for mode, reason in report['case_errors'].items()))
        report['complete'] = True
    except Exception as exc:
        report['error'] = str(exc)
        raise
    finally:
        checkpoint_report()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'data/data-04-user-sample-2pct/2019-Nov-sample.parquet')
    parser.add_argument('--output', type=Path, default=ROOT / 'data/data03-day' / f'd03-{uuid4().hex[:7]}')
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--isolated', action='store_true', help='Use dedicated Kafka/Redis ports and storage')
    parser.add_argument('--pm-dir', type=Path, help='Refresh the PM report and ZIP as measurements finish')
    parser.add_argument('--resume-interrupted', type=Path, help='Recover the first run without mixing its latency into comparisons')
    parser.add_argument('--modes', nargs='+', choices=MODES, default=list(MODES))
    parser.add_argument('--decision-changelog', action='store_true',
                        help='Enable RocksDB changelog checkpointing in the decision query')
    parser.add_argument('--decision-collection', choices=('rows', 'arrow'), default='rows')
    parser.add_argument('--decision-checkpoint-storage', choices=('docker-volume', 'windows-bind'),
                        default='docker-volume', help='Where to mount the Spark decision checkpoint')
    parser.add_argument('--profile-decision-state', action='store_true')
    parser.add_argument('--decision-trim-shuffle-payload', action='store_true')
    parser.add_argument('--decision-cache-last-order', action='store_true')
    parser.add_argument('--decision-owner-buckets', type=int, default=1024)
    parser.add_argument('--worker-source', type=Path, help='Saved complete worker snapshot for a controlled historical replay')
    parser.add_argument('--broker-health-interval', choices=('5s', '30s'),
                        help='Local isolated Kafka healthcheck interval; API check and Kafka durability unchanged')
    parser.add_argument('--skip-cross-key-probe', action='store_true',
                        help='Skip only the separately reported correctness probe on a repeat baseline')
    parser.add_argument('--pre-cross-key-source', type=Path, help='Historical spark_decision.py for a pilot A/B run')
    parser.add_argument('--redis-test-service', help='Name of an isolated Redis on the benchmark Docker network')
    parser.add_argument('--redis-test-port', type=int, help='Host port of the isolated Redis')
    args = parser.parse_args()
    if args.pre_cross_key_source and (not args.pilot or args.decision_trim_shuffle_payload or args.decision_cache_last_order):
        parser.error('Historical source requires a pilot run without the experimental decision options')
    if bool(args.redis_test_service) != bool(args.redis_test_port) or (
            args.redis_test_port and (not args.isolated or args.modes != ['direct'])):
        parser.error('Custom Redis requires both service and port, plus --isolated --modes direct')
    with prevent_idle_sleep():
        if args.resume_interrupted:
            resume_interrupted(args.resume_interrupted)
        else:
            run(args.source, args.output, pilot=args.pilot, modes=args.modes, isolated=args.isolated,
                pm_dir=args.pm_dir, decision_changelog=args.decision_changelog,
                decision_collection=args.decision_collection, checkpoint_storage=args.decision_checkpoint_storage,
                profile_decision_state=args.profile_decision_state,
                trim_shuffle_payload=args.decision_trim_shuffle_payload,
                cache_last_order=args.decision_cache_last_order, pre_cross_key_source=args.pre_cross_key_source,
                redis_test_service=args.redis_test_service, redis_test_port=args.redis_test_port,
                owner_buckets=args.decision_owner_buckets, worker_source=args.worker_source,
                skip_cross_key_probe=args.skip_cross_key_probe,
                broker_health_interval=args.broker_health_interval)
