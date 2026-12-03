"""Read-only, per-state codec cost on a frozen Redis sample (no Spark needed)."""
import argparse
import json
import platform
import resource
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from redis import Redis
from user_state_storage import dump_user_state, load_user_state


def summary(values):
    ordered = sorted(values)
    return {'count': len(ordered), 'mean_ms': statistics.mean(ordered),
            'p50_ms': ordered[int((len(ordered)-1)*.50)],
            'p95_ms': ordered[int((len(ordered)-1)*.95)],
            'p99_ms': ordered[int((len(ordered)-1)*.99)], 'max_ms': ordered[-1]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--redis-url', required=True)
    p.add_argument('--pattern', required=True)
    p.add_argument('--report', type=Path, required=True)
    a = p.parse_args()
    c = Redis.from_url(a.redis_url, decode_responses=True)
    keys = sorted(c.scan_iter(match=a.pattern, count=500))
    if not keys:
        raise ValueError('No sample states')
    for raw in c.mget(keys[:100]):
        dump_user_state(load_user_state(raw), storage_format='compressed')
    enc, dec = [], []
    differences = raw_bytes = packed_bytes = events = 0
    started = time.perf_counter()
    for pos in range(0, len(keys), 500):
        for raw in c.mget(keys[pos:pos+500]):
            if raw is None:
                raise ValueError('Sample changed during benchmark')
            t = time.perf_counter_ns()
            state = load_user_state(raw)
            dec.append((time.perf_counter_ns()-t)/1e6)
            t = time.perf_counter_ns()
            packed = dump_user_state(state, storage_format='compressed')
            enc.append((time.perf_counter_ns()-t)/1e6)
            differences += load_user_state(packed) != state
            raw_bytes += len(json.dumps(state, sort_keys=True, separators=(',', ':')).encode())
            packed_bytes += len(packed.encode())
            events += len(state.get('history', []))
    c.close()
    result = {'scope': 'read-only complete frozen sample; per-state wall-clock codec, Redis I/O excluded',
              'python': platform.python_version(), 'platform': platform.platform(),
              'cpu_limit': '1 Docker CPU', 'memory_limit': '1 GiB',
              'states': len(keys), 'history_events': events, 'warmup_states': min(100, len(keys)),
              'encode': summary(enc), 'decode': summary(dec), 'logical_differences': differences,
              'legacy_json_bytes': raw_bytes, 'compressed_json_bytes': packed_bytes,
              'elapsed_seconds_including_readback': time.perf_counter()-started,
              'process_peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
              'end_to_end_latency_measured': False}
    a.report.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))
    if differences:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
