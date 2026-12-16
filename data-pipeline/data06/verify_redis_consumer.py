"""Compare the Spark Redis sink and Kafka group consumer with a post-write crash."""
import argparse
import json
import subprocess
import time
from contextlib import ExitStack, closing, contextmanager, nullcontext
from pathlib import Path
from uuid import uuid4

import pyarrow.parquet as pq
from confluent_kafka import Consumer, TopicPartition

from benchmark_refined import (BOOTSTRAP, COMPOSE, ENVIRONMENT, ROOT, Workload, offsets,
                               read_topic, read_window)
from run_load_failure_check import compare_sinks
from verify_refined import markers, percentiles


UPSTREAM = ('decision', 'delta')
CRASH = 'INJECTED_REDIS_AFTER_WRITE '
GROUP_EVENT = 'DATA06_REDIS_GROUP '


def stage_log(test, phase, stage):
    return (test.folder / f'{test.run_id}-{phase}-{stage}.log').read_text(encoding='utf-8', errors='replace')


def reached(test, processes, phase, expected, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for stage, process in processes.items():
            if process.poll() is not None:
                raise RuntimeError(f'{stage} stopped: {stage_log(test, phase, stage)[-4000:]}')
        progress = {stage: test.progress(stage, phase) for stage in expected}
        if all(rows and all(sum(offsets(rows[-1]).get(topic, {}).values()) == count
                            for topic, count in expected[stage].items()) for stage, rows in progress.items()):
            return progress
        time.sleep(.25)
    raise TimeoutError(f'{test.run_id} did not reach {expected}')


def broker_offsets(test):
    config = {'bootstrap.servers': test.bootstrap, 'group.id': f'{test.run_id}-redis-group',
              'enable.auto.commit': False}
    with closing(Consumer(config)) as consumer:
        committed = consumer.committed([TopicPartition(test.refined, n) for n in (0, 1)], timeout=10)
        return {str(item.partition): item.offset for item in committed}


def direct_options(direct, *extra):
    return {'redis': [*(['--redis-direct-offsets', 'kafka'] if direct else []), *extra]}


def decision_breakdown(log, first_ms):
    progress = {row['batch']: row for row in markers(log, 'DATA07_SPLIT ')}
    points = []
    for batch in markers(log, 'DATA06_KEYED_TIMING '):
        if not any(arrival >= first_ms for arrival, _, _ in batch['rows']):
            continue
        completed = progress[batch['batch']]
        batch_started = completed['committed_ms'] - completed['trigger_ms']
        last_classified = max(row[1] for row in batch['rows'])
        for arrival, classified, cpu_us in batch['rows']:
            if arrival >= first_ms:
                points.append((arrival, batch_started, batch['collect_started_ms'], classified, cpu_us / 1000,
                               last_classified, batch['collected_ms'], batch['acked_ms']))
    return {
        'rows': len(points),
        'kafka_to_batch_start': percentiles(points, 0, 1),
        'batch_start_to_classified': percentiles(points, 1, 3),
        'batch_start_to_collect_call': percentiles(points, 1, 2),
        'collect_call_to_classified': percentiles(points, 2, 3),
        'classification_function': percentiles([(0, row[4]) for row in points], 0, 1),
        'last_classified_to_collected': percentiles(points, 5, 6),
        'collected_to_kafka_ack': percentiles(points, 6, 7),
    }


CPU_SAMPLE = """while true; do
    printf 'sample '
    date +%s%3N
    printf 'capacity '
    cat /sys/fs/cgroup/cpu.max
    printf 'cpuset '
    cat /sys/fs/cgroup/cpuset.cpus.effective
    cat /sys/fs/cgroup/cpu.stat /sys/fs/cgroup/cpu.pressure
    head -n 1 /proc/stat
    sleep 1
done
"""


@contextmanager
def sample_cpu(test):
    with ExitStack() as cleanup:
        for stage in ('decision', 'delta'):
            path = test.folder / f'{test.run_id}-cpu-{stage}.log'
            log = cleanup.enter_context(path.open('wb'))
            name = f'{test.run_id}-normal-{stage}'
            process = subprocess.Popen(['docker', 'exec', name, 'sh', '-ec', CPU_SAMPLE],
                                       stdout=log, stderr=subprocess.STDOUT, env=test.environment)
            cleanup.callback(stop_cpu_sampler, process)
        yield


def stop_cpu_sampler(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=10)


def cpu_usage(path, started, ended):
    samples = []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        key, _, value = line.partition(' ')
        if key == 'sample':
            samples.append({'sample': int(value)})
        elif samples and key in ('capacity', 'cpuset', 'usage_usec', 'nr_throttled',
                                  'throttled_usec', 'some', 'full', 'cpu'):
            samples[-1][key] = value
    required = {'capacity', 'cpuset', 'usage_usec', 'nr_throttled', 'throttled_usec', 'some', 'cpu'}
    samples = [row for row in samples if required <= row.keys()]
    windows = [(a, b) for a, b in zip(samples, samples[1:]) if a['sample'] <= ended and b['sample'] >= started]
    if not windows:
        raise RuntimeError(f'No CPU samples during replay: {path}')
    first, last = windows[0][0], windows[-1][1]

    def delta(a, b, field):
        return int(b[field]) - int(a[field])

    def host_busy(a, b):
        ticks = [int(end) - int(start) for start, end in zip(a['cpu'].split(), b['cpu'].split())]
        total = sum(ticks[:8])
        return (total - ticks[3] - ticks[4]) / max(1, total) * 100

    def pressure(row):
        return int(row['some'].rsplit('total=', 1)[1])

    duration_ms = last['sample'] - first['sample']
    return {
        'samples': len(windows), 'elapsed_ms': duration_ms, 'cpu_max': first['capacity'],
        'cpuset': first['cpuset'],
        'mean_cores': round(delta(first, last, 'usage_usec') / duration_ms / 1000, 3),
        'peak_sample_cores': round(max(delta(a, b, 'usage_usec') / (b['sample'] - a['sample']) / 1000
                                       for a, b in windows), 3),
        'throttled_periods': delta(first, last, 'nr_throttled'),
        'throttled_ms': round(delta(first, last, 'throttled_usec') / 1000, 3),
        'cpu_pressure_pct': round((pressure(last) - pressure(first)) / duration_ms / 10, 2),
        'vm_cpu_busy_pct': round(host_busy(first, last), 2),
        'vm_peak_sample_cpu_busy_pct': round(max(host_busy(a, b) for a, b in windows), 2),
    }


def run_normal(test, direct, *, decision_arguments=(), profile_cpu=False, profile_tasks=False):
    with test.workers('normal', stage_options={**direct_options(direct), 'decision': decision_arguments}) as (workers, _):
        test.publish('warm', 1_000_000)
        count = test.warm
        expected = {'decision': {test.actions: count}, 'redis': {test.refined: count},
                    'delta': {test.actions: count, test.refined: count}}
        reached(test, workers, 'normal', expected)
        with sample_cpu(test) if profile_cpu else nullcontext():
            test.publish('workload', 10)
            count += test.size
            expected = {'decision': {test.actions: count}, 'redis': {test.refined: count},
                        'delta': {test.actions: count, test.refined: count}}
            progress = reached(test, workers, 'normal', expected)
        group_state = {}
        if direct:
            log = stage_log(test, 'normal', 'redis')
            ready, = markers(log, 'DATA06_REDIS_READY ')
            assigned, = markers(log, GROUP_EVENT)
            assert assigned['event'] == 'assigned' and assigned['partitions'] == [0, 1]
            group_state = {'settings': ready['settings'], 'initial_assignments': 1, 'unplanned_rebalances': 0}
    summary = test.summarize(10, progress)
    rows = read_topic(test.actions, test.bootstrap)
    workload_ids = set(pq.read_table(
        test.folder / 'workload.parquet', columns=['event_id'])['event_id'].to_pylist())
    first_ms = min(row[2] for row in rows if row[3]['event_id'] in workload_ids)
    breakdown = decision_breakdown(stage_log(test, 'normal', 'decision'), first_ms)
    assert breakdown['rows'] == test.size
    cpu = {}
    if profile_cpu:
        writes = markers(stage_log(test, 'normal', 'redis'), 'DATA06_LATENCY ')
        last_write_ms = max(point[3] for point in writes if point[0] >= first_ms)
        cpu = {stage: cpu_usage(test.folder / f'{test.run_id}-cpu-{stage}.log', first_ms, last_write_ms)
               for stage in ('decision', 'delta')}
    task_profile = task_state_profile(test, first_ms) if profile_tasks else {}
    return {'cpu': cpu, 'task_state_profile': task_profile, 'decision_breakdown_ms': breakdown, 'ingress_eps': summary['ingress_eps'], 'redis_completion_eps': summary['stages']['redis']['effective_eps'],
            'latency_ms': test.redis_write_latency('normal', first_ms), 'sinks': compare_sinks(test),
            'consumer_group': group_state}


def run_fault(test, direct):
    size = test.warm + test.size
    expected_redis = {'redis': {test.refined: size}}
    with test.workers('upstream', stages=UPSTREAM) as (upstream, _):
        with test.workers('warm', stages=('redis',), stage_options=direct_options(direct)) as (redis, _):
            test.publish('warm', 1_000_000)
            progress = reached(test, redis, 'warm', {'redis': {test.refined: test.warm}})
            warm = offsets(progress['redis'][-1])[test.refined]
        test.publish('workload', 10)
        reached(test, upstream, 'upstream', {'decision': {test.actions: size},
                                            'delta': {test.actions: size, test.refined: size}})
        before = broker_offsets(test) if direct else None
        if direct:
            assert before == warm, (before, warm)
        with test.workers('crash', stages=('redis',),
                          stage_options=direct_options(direct, '--fail', 'redis-after-first')) as (crash, _):
            code = crash['redis'].wait(timeout=180)
            log = stage_log(test, 'crash', 'redis')
            assert code != 0
            assert len(markers(log, 'DATA06_LATENCY ')) == 1
            if direct:
                assert code == 91, log
                marker, = markers(log, CRASH)
                assert marker['applied'] == 1
                assert marker['offset'] == before[str(marker['partition'])]
            else:
                assert 'INJECTED_REDIS_AFTER_FIRST' in log
        after_crash = broker_offsets(test) if direct else None
        assert before == after_crash
        with test.workers('restart', stages=('redis',), stage_options=direct_options(direct)) as (redis, started):
            caught = reached(test, redis, 'restart', expected_redis)['redis'][-1]
            log = stage_log(test, 'restart', 'redis')
            writes = markers(log, 'DATA06_LATENCY ')
            stats = markers(log, 'DATA06_REDIS ')
            assert len(writes) == test.size - 1
            assert sum(row['skipped'] for row in stats) == 1
            final_offsets = broker_offsets(test) if direct else None
            assigned_after_restart = None
            if direct:
                assert final_offsets == offsets(caught)[test.refined]
                assigned, = markers(log, GROUP_EVENT)
                assert assigned['event'] == 'assigned' and assigned['partitions'] == [0, 1]
                assigned_after_restart = round((assigned['at_ms'] - started) / 1000, 3)
    return {'queued_at_failure': test.size, 'confirmed_write_before_crash': 1,
            'crash_exit_code': code, 'replayed_write_skipped': 1, 'writes_after_restart': len(writes),
            'restart_to_group_assignment_s': assigned_after_restart,
            'restart_to_first_write_s': round((min(row[3] for row in writes) - started) / 1000, 3),
            'restart_to_catchup_s': round((caught['committed_ms'] - started) / 1000, 3),
            'broker_offsets_before_crash': before, 'broker_offsets_after_crash': after_crash,
            'broker_offsets_after_recovery': final_offsets, 'sinks': compare_sinks(test)}


def compare_decision_parallelism(folder, compose, direct_compose, receipt, report, warm, count, repeats, *, isolate=False):
    # Change only the decision app's Spark slots and shuffle partitions.
    resolved = json.loads(subprocess.check_output(
        compose + ['--profile', 'worker', 'config', '--format', 'json'], env=ENVIRONMENT, encoding='utf-8'))
    entrypoint = resolved['services']['spark']['entrypoint']
    entrypoint[entrypoint.index('--master') + 1] = 'local[4]'
    override = folder / 'compose.decision-parallel.json'
    override.write_text(json.dumps({'services': {'spark': {'entrypoint': entrypoint}}}), encoding='utf-8')
    configs = {'baseline': (2, 2)}
    configs.update({'slots': (4, 2), 'partitions': (2, 4)} if isolate else {'parallel': (4, 4)})
    report['comparison'] = {name: {'slots': slots, 'partitions': partitions}
                            for name, (slots, partitions) in configs.items()}
    report['run_order'] = []
    for repeat in range(1, repeats + 1):
        modes = tuple(configs)
        if isolate:
            rotation = (repeat - 1) % len(modes)
            modes = modes[rotation:] + modes[:rotation]
        elif repeat % 2 == 0:
            modes = modes[::-1]
        for mode in modes:
            label = f'{mode}-{repeat}'
            slots, partitions = configs[mode]
            test = Workload(folder, label, '30 seconds', warm, count, decision_publisher='driver',
                            compose=compose, bootstrap=BOOTSTRAP, environment=ENVIRONMENT,
                            redis_direct=True, redis_compose=direct_compose,
                            decision_compose=compose + ['-f', str(override)] if slots == 4 else None)
            options = ('--decision-state-partitions', str(partitions)) if partitions != 2 else ()
            print(label, flush=True)
            report['runs'][label] = run_normal(test, True, decision_arguments=options, profile_cpu=isolate)
            report['run_order'].append(label)
            receipt.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
            print(json.dumps(report['runs'][label]), flush=True)
    print(receipt, flush=True)


def task_state_profile(test, first_ms):
    from collections import defaultdict

    output = test.folder / f'{test.run_id}-spark-events.jsonl'
    with output.open('wb') as stream:
        subprocess.run(test.compose + ['run', '--no-deps', '--rm', '--entrypoint', '/bin/sh', 'spark',
                                      '-ec', 'find "$1" -type f -name "events_*" -exec cat {} +',
                                      'event-log', f'/state/split/{test.run_id}/decision-events'],
                       cwd=ROOT, env=test.environment, stdout=stream, check=True, timeout=45)
    log = stage_log(test, 'normal', 'decision')
    keyed = {row['batch']: row for row in markers(log, 'DATA06_KEYED_TIMING ')
             if any(arrival >= first_ms for arrival, _, _ in row['rows'])}
    state = [op for row in markers(log, 'DATA07_STATE ') if row['batch'] in keyed for op in row['operators']]
    if len(state) != len(keyed) or not state:
        raise RuntimeError(f'Missing RocksDB progress metrics: {test.run_id}')
    stage_starts = {}
    tasks = defaultdict(list)
    for line in output.read_text(encoding='utf-8').splitlines():
        row = json.loads(line)
        if row['Event'] == 'SparkListenerStageSubmitted':
            info = row['Stage Info']
            stage_starts[info['Stage ID'], info['Stage Attempt ID']] = info['Submission Time']
        elif row['Event'] == 'SparkListenerTaskEnd' and row['Task End Reason']['Reason'] == 'Success':
            info = row['Task Info']
            launch = info['Launch Time']
            batch = next((b for b, v in keyed.items() if v['collect_started_ms'] <= launch <= v['collected_ms']), None)
            if batch is None:
                continue
            start = stage_starts[row['Stage ID'], row['Stage Attempt ID']]
            tasks[batch].append((launch - start, row['Task Metrics']['Executor Run Time']))
    if tasks.keys() != keyed.keys():
        raise RuntimeError(f'Missing Spark tasks for measured batches: {test.run_id}')
    points = [row for batch in tasks.values() for row in batch]
    metric_names = ('rocksdbGetLatency', 'rocksdbPutLatency', 'rocksdbCommitCheckpointLatency',
                    'rocksdbCommitFlushLatency',
                    'rocksdbCommitWriteBatchLatency', 'rocksdbCommitFileSyncLatencyMs',
                    'rocksdbChangeLogWriterCommitLatencyMs', 'rocksdbLoadLatencyMs')
    available = set.intersection(*(set(row['customMetrics']) for row in state))
    return {
        'batches': len(state), 'tasks': len(points),
        'stage_submit_to_task_launch_ms': percentiles([(0, row[0]) for row in points], 0, 1),
        'task_executor_runtime_ms': percentiles([(0, row[1]) for row in points], 0, 1),
        'rocksdb': {name: percentiles([(0, row['customMetrics'][name]) for row in state], 0, 1)
                    for name in metric_names if name in available},
        'state_operator_ms': {name: percentiles([(0, row[name]) for row in state], 0, 1)
                              for name in ('allUpdatesTimeMs', 'commitTimeMs')},
    }


def compare_task_state(folder, compose, direct_compose, receipt, report, warm, count, modes):
    for mode in modes:
        test = Workload(folder, mode, '30 seconds', warm, count, decision_publisher='driver',
                        compose=compose, bootstrap=BOOTSTRAP, environment=ENVIRONMENT,
                        redis_direct=True, redis_compose=direct_compose)
        options = ['--profile-decision-state']
        if mode.startswith('changelog'):
            options.append('--decision-changelog')
        print(mode, flush=True)
        report['runs'][mode] = run_normal(test, True, decision_arguments=options, profile_tasks=True)
        receipt.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(report['runs'][mode]), flush=True)
    print(receipt, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'data/data-redis-consumer-recovery')
    parser.add_argument('--direct-only', action='store_true', help='Retest the direct consumer against existing results')
    parser.add_argument('--normal-only', action='store_true', help='Run the normal replay without failure injection')
    parser.add_argument('--decision-trigger', default='1 second')
    parser.add_argument('--compare-decision-parallelism', action='store_true',
                        help='Alternate direct-consumer baselines with four-slot Spark decisions')
    parser.add_argument('--isolate-decision-parallelism', action='store_true',
                        help='Compare baseline, four slots only, and four state partitions only')
    parser.add_argument('--profile-task-state', nargs='+', choices=('baseline','changelog-1','changelog-2','changelog-3'))
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    if (args.compare_decision_parallelism or args.isolate_decision_parallelism) and (args.repeats < 2 or args.decision_trigger != '1 second'):
        parser.error('Parallelism comparison requires the one-second trigger and at least two repeats')
    folder = (args.output / f"redis-recovery-{uuid4().hex[:8]}").resolve()
    folder.mkdir(parents=True)
    window, warm, count = read_window(args.source, folder)
    assert (warm, count) == (20, 556)
    override = folder / 'compose.bind.json'
    files = ('refined.py', 'redis_kafka.py', 'spark_decision.py', 'stream.py')
    override.write_text(json.dumps({'services': {'spark': {'volumes': [
        f"{(ROOT / 'data06' / file).as_posix()}:/opt/data06/{file}:ro" for file in files]}}}), encoding='utf-8')
    compose = COMPOSE + ['-f', str(override)]
    direct_compose = compose + ['-f', str(Path(__file__).with_name('compose.redis-direct.yaml'))]
    report = {'window_utc': window, 'warmup': warm, 'events': count, 'speed': 10,
              'decision_trigger': args.decision_trigger, 'delta_trigger': '30 seconds', 'runs': {}}
    receipt = folder / 'verification.json'
    print(f'Artifacts: {folder}', flush=True)
    if args.profile_task_state:
        compare_task_state(folder, compose, direct_compose, receipt, report, warm, count, args.profile_task_state)
        return
    if args.compare_decision_parallelism or args.isolate_decision_parallelism:
        compare_decision_parallelism(folder, compose, direct_compose, receipt, report, warm, count, args.repeats,
                                     isolate=args.isolate_decision_parallelism)
        return
    modes = [('direct', True)] if args.direct_only else [('spark', False), ('direct', True)]
    phases = [('normal', run_normal)] if args.normal_only else [('normal', run_normal), ('fault', run_fault)]
    for name, direct in modes:
        for phase, execute in phases:
            label = f'{name}-{phase}'
            test = Workload(folder, label, '30 seconds', warm, count, decision_publisher='driver',
                            decision_trigger=args.decision_trigger, compose=compose,
                            bootstrap=BOOTSTRAP, environment=ENVIRONMENT,
                            redis_direct=direct, redis_compose=direct_compose if direct else None)
            print(label, flush=True)
            report['runs'][label] = execute(test, direct)
            receipt.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
            print(json.dumps(report['runs'][label]), flush=True)
    print(receipt, flush=True)


if __name__ == '__main__':
    main()
