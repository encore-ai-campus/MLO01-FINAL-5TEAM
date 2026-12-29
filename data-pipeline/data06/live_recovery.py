"""Single-owner live consumer recovery. Requires a read_committed consumer
with partition EOF enabled, a single compacted state journal and contiguous
input offsets starting at zero. Advance ends in place after each decision.
On timeout discard the consumer and retry with a fresh state.
"""
import json


def restore_state(c, journal, partitions, TP, KafkaError, time):
    state = {}
    start, high = c.get_watermark_offsets(TP(journal, 0), timeout=10)
    c.assign([TP(journal, 0, start)])
    batch = clock = 0
    ends = {str(i): 0 for i in range(partitions)}
    deleted = 0
    deadline = time.monotonic() + 20
    while True:
        m = c.poll(1)
        # Kafka tombstones may be falsey. Only None means no record.
        if m is None:
            if time.monotonic() >= deadline:
                raise TimeoutError('Incomplete state journal')
            continue
        deadline = time.monotonic() + 20
        if m.error():
            if m.error().code() == KafkaError._PARTITION_EOF:
                if m.offset() < high:
                    raise TimeoutError('Incomplete state journal')
                break
            raise RuntimeError(m.error())
        if m.key() == b'cursor':
            batch, clock, ends = json.loads(m.value())
            continue
        scope, name, k = json.loads(m.key())
        table = state.setdefault((scope, name), {})
        if m.value() is None:
            table.pop(tuple(k), None)
            deleted += 1
        else:
            table[tuple(k)] = tuple(json.loads(m.value()))
    if high and (set(ends) != set(map(str, range(partitions))) or any((type(v) is not int or v < 0 for v in ends.values())) or batch < 1 or (sum(ends.values()) != batch)):
        raise ValueError('Invalid restored cursor')
    return (state, batch, clock, ends, deleted)



def ordered_records(c, ends, src, TP, KafkaError):
    # Only compare partition heads. Preserve FIFO even for timestamp inversions.
    from collections import deque
    queues = {i: deque() for i in map(int, ends)}
    eof = set()
    paused = set()
    while True:
        for i, q in queues.items():
            if i in paused and len(q) < 128:
                c.resume([TP(src, i)])
                paused.remove(i)
        ready = [i for i, q in queues.items() if q]
        if ready and len(set(ready) | eof) == len(queues):
            i = min(ready, key=lambda k: (queues[k][0].timestamp()[1], k))
            m = queues[i].popleft()
            if m.offset() != ends[str(i)]:
                raise ValueError('Non-contiguous live input')
            yield m
            continue
        m = c.poll(0.5)
        if m is None:
            continue
        i = m.partition()
        if m.error():
            if m.error().code() == KafkaError._PARTITION_EOF:
                eof.add(i)
                continue
            raise RuntimeError(m.error())
        eof.discard(i)
        queues[i].append(m)
        if len(queues[i]) >= 256 and i not in paused:
            c.pause([TP(src, i)])
            paused.add(i)
