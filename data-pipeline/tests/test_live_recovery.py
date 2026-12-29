import unittest
from types import SimpleNamespace as NS
from data06.live_recovery import ordered_records, restore_bound, restore_state

def restore(e):
    state, batch, _, _, deleted = restore_state(e['c'], 'state', 1, (e['TP'], e['KafkaError']), e['time'])
    e.update(state=state, batch=batch, deleted=deleted)

class Msg:

    def __init__(self, idx, k=None, v=None, **metadata):
        self.offset = lambda: idx
        self.key = lambda: k
        self.value = lambda: v
        self.timestamp = lambda: (2, metadata.get("t", 0))
        self.partition = lambda: metadata.get("p", 0)
        self.error = lambda: NS(code=lambda: 1) if metadata.get("eof") else None

    def __bool__(self):
        return bool(self.value())

class C:

    def __init__(self, records):
        self.records = iter(records)

    def assign(self, _):
        pass

    def get_watermark_offsets(self, *a, **kw):
        return (0, 4)

    def poll(self, _):
        return next(self.records, None)

def env(rows):
    times = iter(range(200))
    return dict(c=C(rows), TP=lambda *a: a, src='src', journal='state', KafkaError=NS(_PARTITION_EOF=1), state={}, time=NS(monotonic=lambda: next(times), time=lambda: 0), os=NS(getenv=lambda k, v: v))

class Restore(unittest.TestCase):
    def test_bound_cursor(self):
        rows = [Msg(0, b'contract', b'["live"]'), Msg(1, b'cursor', b'[0,0,{"0":0}]'), Msg(4, eof=True)]
        e = env(rows)
        result = restore_bound(e['c'], 'state', 1, ((e['TP'], e['KafkaError']), e['time']), contract=['live'])
        self.assertEqual(result[1:4], (0, 0, {'0': 0}))

    def test_reject_other_stream_and_missing_cursor(self):
        for contract in (['other'], ['live']):
            e = env([Msg(0, b'contract', b'["live"]'), Msg(4, eof=True)])
            with self.assertRaises(ValueError):
                restore_bound(e['c'], 'state', 1, ((e['TP'], e['KafkaError']), e['time']), contract=contract)

    def test_no_visible_state_after_aborted_initialization(self):
        e = env([Msg(4, eof=True)])
        result = restore_bound(e['c'], 'state', 1, ((e['TP'], e['KafkaError']), e['time']), contract=['live'])
        self.assertIsNone(result[1])

    def test_tombstone(self):
        k = b'["a","b",[]]'
        e = env([Msg(0, k, b'[1]'), None, Msg(1, k, None), Msg(2, b'cursor', b'[1,1,{"0":1}]'), Msg(4, eof=True)])
        restore(e)
        self.assertEqual((e['batch'], e['deleted'], e['state']['a', 'b']), (1, 1, {}))

    def test_timeout(self):
        with self.assertRaises(TimeoutError):
            restore(env([]))

    def test_cursor_guard(self):
        with self.assertRaises(ValueError):
            restore(env([Msg(4, eof=True)]))

    def test_early_eof(self):
        with self.assertRaises(TimeoutError):
            restore(env([Msg(2, eof=True)]))

    def test_order(self):
        rows = [Msg(0, t=5, p=0), Msg(1, t=2, p=0), Msg(0, t=3, p=1)] + [Msg(0, p=i, eof=True) for i in range(6)]
        e = env(rows)
        ends = dict.fromkeys(map(str, range(6)), 0)
        gen = ordered_records(e['c'], ends, 'src', e['TP'], e['KafkaError'])
        for partition, offset in [(1, 0), (0, 0), (0, 1)]:
            m = next(gen)
            self.assertEqual((m.partition(), m.offset()), (partition, offset))
            ends[str(partition)] += 1
if __name__ == '__main__':
    unittest.main(verbosity=2)
