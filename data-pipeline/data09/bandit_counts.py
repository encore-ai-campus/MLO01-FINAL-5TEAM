"""Snapshot of explicitly marked exploration slots. No inferred rank or fallback."""
from collections import Counter
import json
from time import sleep, monotonic
from datetime import timezone
from recommendation_metrics import utc,unique,identifier

FIELDS=('source','replay_run_id','log_id','log_type','impression_id','request_id',
        'raw_session_id','session_id','product_id','position','rec_model_version',
        'is_fallback','is_exploration','replay_time_utc','produced_at_utc')

def aggregate(rows,*,run,cutoff,model,position=None):
    cutoff=utc(cutoff)
    if position is not None and (type(position)!=int or not 1<=position<=10):
        raise ValueError('Invalid slot')
    if not run or not model:raise ValueError('Missing scope')
    records=[r for r in rows if r.get('replay_run_id')==run and r.get('source')=='web'
             and r.get('log_type') in ('impression','click') and utc(r['replay_time_utc'])<cutoff]
    records,copies=unique(records,('log_id',),FIELDS)
    parents={}
    for r in records:
        if r['log_type']!='impression' or r.get('is_fallback') is not False or r.get('rec_model_version')!=model:continue
        if type(r.get('position'))!=int or not 1<=r['position']<=10:continue
        if position is not None and r['position']!=position:continue
        if r.get('is_exploration') is not True:continue
        for name in ('product_id','raw_session_id','request_id','log_id'):identifier(r[name])
        parents[r['log_id']]=r
    clicked=set()
    for r in records:
        if r['log_type']!='click' or r.get('is_exploration') is not True:continue
        parent=parents.get(r.get('impression_id'))
        if not parent or r.get('is_fallback') is True:continue
        identifier(r.get('log_id'))
        if any(r.get(k)!=parent[k] for k in ('raw_session_id','request_id','position')):continue
        if str(r.get('product_id'))!=str(parent['product_id']):continue
        if r.get('rec_model_version') not in (None,model):continue
        if r.get('session_id') and parent.get('session_id') and r['session_id']!=parent['session_id']:continue
        if any(utc(r[k])<utc(parent[k]) for k in ('produced_at_utc','replay_time_utc')):continue
        clicked.add(parent['log_id'])
    shows=Counter(str(x['product_id']) for x in parents.values())
    hits=Counter(str(parents[k]['product_id']) for k in clicked)
    return {'run':run,'model':model,'slot':position,'cutoff':cutoff.isoformat(timespec='microseconds'),
            'items':{k:[v,hits[k]] for k,v in sorted(shows.items())}},copies

def publish(client,key,snapshot):
    # One atomic replacement. A delayed older job cannot roll back the snapshot.
    return client.eval("""
    local old=redis.call('get',KEYS[1])
    local new=cjson.decode(ARGV[1])
    if old then
        local o=cjson.decode(old)
        if o.run~=new.run or o.model~=new.model or o.slot~=new.slot then return -2 end
        if o.cutoff>new.cutoff then return -1 end
        -- A cumulative tally must never reset an existing count on an empty read.
        if not next(new.items) and next(o.items) then return 0 end
        if old==ARGV[1] then return 0 end
    end
    redis.call('set',KEYS[1],ARGV[1])
    return 1
    """,1,key,json.dumps(snapshot,sort_keys=True,separators=(',',':')))

def periodic(fetch,client,key,*,run,model,position=None,interval=60,rounds=None,publish_empty=False):
    """fetch returns one consistent pair of (rows, complete-before UTC)."""
    if interval<=0:raise ValueError('Interval must be positive')
    i=0
    while rounds is None or i<rounds:
        started=monotonic()
        batch = fetch()
        result = None
        if batch is not None:
            rows, cutoff = batch
            snapshot, _ = aggregate(rows, run=run, model=model, position=position, cutoff=cutoff)
            if snapshot['items'] or publish_empty:
                result = publish(client, key, snapshot)
                if result < 0:
                    raise ValueError('Stale boundary or incompatible scope')
        i+=1
        yield result
        if rounds is None or i<rounds:sleep(max(0, interval-(monotonic()-started)))



def replay_key(run, model):
    if any(not isinstance(v, str) or not v.strip() or ':' in v for v in (run, model)):
        raise ValueError('Missing or ambiguous replay/model ID')
    return f'rec:bandit:exploration:{run}:{model}'


def demo_snapshots(fetch, client, *, run, model, clock, rounds=None):
    if client.connection_pool.connection_kwargs.get('db', 0) != 0:
        raise ValueError('Replay requires Redis DB 0')
    key = replay_key(run, model)

    def checked():
        rows, cutoff = fetch()
        lag = (utc(clock()) - utc(cutoff)).total_seconds()
        if not 0 <= lag <= 120:
            # The API also checks age when reading the previous value.
            return None
        return rows, cutoff

    yield from periodic(checked, client, key, run=run, model=model,
                        position=10, interval=60, rounds=rounds, publish_empty=True)


def delta_rows(spark, path, *, version, run, model, cutoff):
    # The supplied version and processing boundary must describe the same snapshot.
    from pyspark.sql import functions as F
    if type(version) is not int or version < 0:
        raise ValueError('Invalid Delta version')
    frame = spark.read.format('delta').option('versionAsOf', version).load(str(path))
    if 'is_exploration' not in frame.columns:
        raise ValueError('Exploration column is not ready')
    selected = frame.where(
        (F.col('schema_version') == '3') & (F.col('source') == 'web') &
        (F.col('replay_run_id') == run) & (F.col('rec_model_version') == model) &
        (F.col('position') == 10) & F.col('is_exploration') &
        F.col('log_type').isin('impression', 'click') &
        (F.col('replay_time_utc') < F.lit(utc(cutoff))))
    times = {'replay_time_utc', 'produced_at_utc'}
    selected = selected.select(*[F.unix_micros(c).alias(c) if c in times else c for c in FIELDS])
    from datetime import datetime, timedelta
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    rows = []
    for row in selected.toLocalIterator():
        value = row.asDict()
        for field in times:
            value[field] = epoch + timedelta(microseconds=value[field])
        rows.append(value)
    return rows
