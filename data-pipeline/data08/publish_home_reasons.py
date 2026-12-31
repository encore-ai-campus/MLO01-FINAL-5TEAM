"""Redis DB 0 publication of validated ML home explanations. No prompt or user state is stored."""
import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable
from uuid import uuid4



PUBLISH = """
local prior = redis.call('hget', KEYS[2], '_sha256')
if prior then
    if prior ~= ARGV[1] then return redis.error_reply('Conflicting approved reason edition') end
    return 0
end
if redis.call('exists', KEYS[2]) ~= 0 then return redis.error_reply('Incomplete edition') end
if redis.call('hget', KEYS[1], '_sha256') ~= ARGV[1] then return redis.error_reply('Staging expired') end
redis.call('zadd', KEYS[3], ARGV[2], ARGV[2])
redis.call('rename', KEYS[1], KEYS[2])
redis.call('persist', KEYS[2])
return 1
"""


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def prepare(day, rows, sources, generate):
    from dataclasses import replace
    from ml.llm.home_reasons import prepare_home_reasons

    products, behavior = {}, {}

    def lookup(stamp, product):
        row = sources.behavior(stamp, product)
        behavior[str(product)] = row
        return row

    rows = tuple(rows)
    result = prepare_home_reasons(day, rows, generate=generate,
                                  sources=replace(sources, behavior=lookup) if sources.behavior else sources)
    for kind, raw in rows:
        product = json.loads(raw)
        products[product['product_id'], kind] = product
    grouped = {}
    for sentence in result.approved:
        pid, kind = sentence.product_id, sentence.kind
        product = products[pid, kind]
        evidence = None
        if kind == 'viewed_brand':
            evidence, = (f['datum']['value'] for f in product['facts'] if f['label'] == sources.brand_label
                         and f['kind'] == 'attribute')
        elif kind == 'viewed_category':
            evidence = product['category_key']
        elif kind == 'co_purchase':
            evidence = [str(peer) for peer, _ in behavior[pid]['co_purchases']]
        grouped.setdefault(pid, {})[kind] = {'text': sentence.text, 'evidence': evidence}
    return result.metrics(), grouped


@dataclass(frozen=True)
class Batch:
    generate: Callable
    available_at: Callable


def publish(client, day, rows, *, sources, batch):
    if client.connection_pool.connection_kwargs.get('db', 0) != 0:
        raise ValueError('Replay DB 0 required')
    metrics, grouped = prepare(day, rows, sources, batch.generate)
    # Read the replay clock after generation, never backdate an unfinished batch.
    released = batch.available_at()
    if released.utcoffset() != timedelta(0) or released < day.cutoff_utc:
        raise ValueError('Invalid replay release instant')
    prefix = 'rec:home-reason:v1:' + hashlib.sha256(day.replay_run_id.encode()).hexdigest()
    cutoff = str(int(day.cutoff_utc.timestamp()))
    final = prefix + ':' + cutoff
    stage = final + ':stage:' + uuid4().hex
    fingerprint = hashlib.sha256(encode([metrics, grouped]).encode()).hexdigest()
    metadata = {**metrics, 'available_at': released.isoformat(), 'schema': 1}
    with client.pipeline(transaction=True) as pipe:
        pipe.hset(stage, mapping={'_meta': encode(metadata), '_sha256': fingerprint})
        pipe.expire(stage, 3600)
        pipe.execute()
    try:
        chunk = {}
        for product, reasons in grouped.items():
            chunk[product] = encode(reasons)
            if len(chunk) >= 500:
                client.hset(stage, mapping=chunk)
                chunk.clear()
        if chunk:
            client.hset(stage, mapping=chunk)
        created = client.eval(PUBLISH, 3, stage, final, prefix + ':index', fingerprint, cutoff)
        return {**json.loads(client.hget(final, '_meta')), 'published': bool(created)}
    finally:
        client.unlink(stage)
