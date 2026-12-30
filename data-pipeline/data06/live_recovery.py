"""Single-owner live consumer recovery. Requires a read_committed consumer
with partition EOF enabled, a single compacted state journal and contiguous
input offsets from zero or a verified Spark handoff. Advance ends in place after each decision.
On timeout discard the consumer and retry with a fresh state.
"""
import json


def _entries(c, high, time, KafkaError):
    deadline = time.monotonic() + 20
    while True:
        m = c.poll(1)
        # Kafka tombstones may be falsey. Only None means no record.
        if m is None:
            if time.monotonic() >= deadline:
                raise TimeoutError('Incomplete state journal')
            continue
        deadline = time.monotonic() + 20
        if not m.error():
            yield m
            continue
        if m.error().code() != KafkaError._PARTITION_EOF:
            raise RuntimeError(m.error())
        if m.offset() < high:
            raise TimeoutError('Incomplete state journal')
        return


def apply_entry(state, m):
    scope, name, key = json.loads(m.key())
    table = state.setdefault((scope, name), {})
    if m.value() is None:
        table.pop(tuple(key), None)
        return 1
    table[tuple(key)] = tuple(json.loads(m.value()))
    return 0


def restore_state(c, journal, partitions, kafka, time):
    return restore_bound(c, journal, partitions, (kafka, time), None)


def restore_bound(c, journal, partitions, runtime, contract):
    kafka, time = runtime
    TP, KafkaError = kafka
    state = {}
    start, high = c.get_watermark_offsets(TP(journal, 0), timeout=10)
    c.assign([TP(journal, 0, start)])
    batch = clock = 0
    ends = {str(i): 0 for i in range(partitions)}
    deleted = 0
    bound = False
    cursor = False
    visible = False
    for m in _entries(c, high, time, KafkaError):
        visible = True
        if m.key() == b'contract':
            if json.loads(m.value()) != contract:
                raise ValueError('Journal belongs to another live stream')
            bound = True
            continue
        if m.key() == b'cursor':
            batch, clock, ends = json.loads(m.value())
            cursor = True
            continue
        deleted += apply_entry(state, m)
    # A failed first transaction leaves control markers but no visible rows.
    if contract is not None and not visible:
        return state, None, clock, ends, deleted
    if contract is not None and (not bound or not cursor):
        raise ValueError('Missing live stream binding')
    if visible or high:
        validate_cursor(ends, partitions, clock, batch, contract)
    return state, batch, clock, ends, deleted


def validate_cursor(ends, partitions, clock, batch, contract):
    if (
            set(ends) != set(map(str, range(partitions)))
            or any(type(v) is not int or v < 0 for v in ends.values())
            or type(clock) is not int or type(batch) is not int or batch < (1 if contract is None else 0)
            or sum(ends.values()) != batch):
        raise ValueError('Invalid restored cursor')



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
        _enqueue(c.poll(0.5), queues, eof, KafkaError)
        for i, queue in queues.items():
            if len(queue) >= 256 and i not in paused:
                c.pause([TP(src, i)])
                paused.add(i)


def _enqueue(m, queues, eof, KafkaError):
    if m is None:
        return
    i = m.partition()
    if m.error():
        if m.error().code() != KafkaError._PARTITION_EOF:
            raise RuntimeError(m.error())
        eof.add(i)
        return
    eof.discard(i)
    queues[i].append(m)
