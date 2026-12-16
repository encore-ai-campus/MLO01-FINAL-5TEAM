"""Lossless internal user-state storage; Kafka CAS positions stay Lua-readable."""
import base64
import json
import os
import zlib

ENCODING = 'zlib-json-v2'
POSITIONS = ('origin_partition', 'origin_offset')
# Immutable preset for this encoding version; it contains schema/static prefixes,
# never user records. Changing it requires a new encoding identifier.
_EVENT = dict.fromkeys(('event_id', 'source', 'event_seq', 'event_time', 'event_type',
    'product_id', 'user_id', 'origin_type', 'raw_session_id', 'sequence',
    'behavior_partition', 'behavior_offset', 'session_start_event_id'), None)
_TEMPLATE = {'history': [_EVENT], 'purchases': {}, 'event_time': '', 'refined_offset': None,
    'session_purchased': False, 'recent_action_seq': 0,
    'features': dict.fromkeys(('event_count', 'last_event_id', 'last_event_time',
        'session_start_event_id', 'viewed_product_ids', 'carted_product_ids',
        'purchased_product_ids_30d'), None)}
PRESET = (json.dumps(_TEMPLATE, sort_keys=True, separators=(',', ':')) +
    '2019-Oct.csv.gz:2019-Nov.csv.gz:2019-Dec.csv.gz:2019-10-2019-11-2019-12-'
    'T00:00:00Z+00:00replayviewcartpurchasewebnullfalse"source":').encode('utf-8')


def dump_user_state(state, storage_format=None):
    selected = storage_format if storage_format is not None else os.getenv('DATA06_USER_STATE_STORAGE_FORMAT', 'compressed')
    if selected == 'legacy':
        return json.dumps(state, sort_keys=True, separators=(',', ':'))
    if selected != 'compressed':
        raise ValueError('User state storage format must be legacy or compressed')
    body = {key: value for key, value in state.items() if key not in POSITIONS}
    compressor = zlib.compressobj(level=9, zdict=PRESET)
    payload = json.dumps(body, sort_keys=True, separators=(',', ':')).encode('utf-8')
    packed = base64.b64encode(compressor.compress(payload) + compressor.flush()).decode('ascii')
    return json.dumps({**{key: state.get(key) for key in POSITIONS},
        '_state_encoding': ENCODING, '_state_data': packed}, separators=(',', ':'), sort_keys=True)


def load_user_state(raw):
    if raw is None:
        return {}
    value = json.loads(raw) if isinstance(raw, (str, bytes)) else dict(raw)
    if '_state_encoding' not in value:
        return value
    if value['_state_encoding'] not in (ENCODING, 'zlib-json-v1'):
        raise ValueError('Unsupported internal user-state encoding')
    packed = base64.b64decode(value['_state_data'], validate=True)
    if value['_state_encoding'] == 'zlib-json-v1':
        payload = zlib.decompress(packed)
    else:
        decoder = zlib.decompressobj(zdict=PRESET)
        payload = decoder.decompress(packed) + decoder.flush()
    body = json.loads(payload)
    if not isinstance(body, dict) or any(key in body for key in POSITIONS):
        raise ValueError('Invalid compressed user-state payload')
    return {**body, **{key: value[key] for key in POSITIONS}}
