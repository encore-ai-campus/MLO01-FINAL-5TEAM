import json, time
from datetime import datetime, timezone
from uuid import uuid4
import live_decision as live

def event(session, seq, at):
    stamp = lambda ms: datetime.fromtimestamp(ms/1000, timezone.utc).isoformat(timespec='milliseconds')
    return dict(schema_version='2', source='web', replay_run_id=None, event_id='web:'+str(uuid4()),
                raw_session_id=session, occurred_at=stamp(at), replay_clock_at=stamp(at),
                produced_at=stamp(at+31), sequence=seq, user_id=None, product_id='1004741',
                category_id='1', price=5.0, event_type='view')

class Record:
    def __init__(self, e, partition, offset, broker):
        self.value = lambda: json.dumps(e).encode()
        self.key = lambda: e['raw_session_id'].encode()
        self.partition = lambda: partition
        self.offset = lambda: offset
        self.timestamp = lambda: (1, broker)

def test_live_queue():
    t = 1798617804031
    s = 'web-'+str(uuid4())
    old = event(s, 3, t-1247)
    target = event(s, 4, t)
    for delay, advance, change, live_input, expected in [
        (73151, 72500, {}, True, 'accepted'),
        (73151, 72500, {}, False, 'late'),
        (73151, 72500, {'sequence': 2}, True, 'late'),
        (73151, 72500, {'sequence': 5}, True, 'late'),
        (73151, 72500, {'event_type':'cart'}, True, 'late'),
        (73151, 72500, {'produced_at':event(s, 4, t+70000)['produced_at']}, True, 'late'),
        (100, 72500, {}, True, 'late'),
        (600001, 599999, {}, True, 'late'),
        (600000, 600000, {}, True, 'accepted'),
        (73151, 600001, {}, True, 'late')]:
        state = {}
        def decide(e, offset, broker, prior):
            row = live.parse(Record(e, 3, offset, broker), 'live-late-2283')
            judge = live.judge_live if live_input else live.judge
            return judge(row, state, {}, prior, 10800000).status
        assert decide(old, 833, t-1184, 0)=='accepted'
        status = decide(dict(target, **change), 834, t+delay, t+advance)
        assert status == expected, (delay, advance, change, status, expected)
    print('10 checks passed')

if __name__=='__main__':
    test_live_queue()
