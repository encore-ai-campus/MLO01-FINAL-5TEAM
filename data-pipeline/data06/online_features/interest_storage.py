"""Lossless internal interest storage; legacy JSON lists remain readable."""
import base64
import json
import zlib

ENCODING = 'zlib-json-v1'


def encode_items(items):
    compact = []
    for item in items:
        value = dict(item)
        portions = value.get('portions')
        # Only the closed-session bucket can use the reader's aggregate fallback.
        # An open session must retain its owner even if it is the only portion.
        if portions is not None and set(portions) == {''}:
            value.pop('portions')
        elif portions is not None:
            value['portions'] = {}
            for owner, contribution in portions.items():
                contribution = dict(contribution)
                order = contribution['order']
                if order[0] == contribution['event_time_utc']:
                    contribution['order'] = order[1:]
                value['portions'][owner] = contribution
        compact.append(value)
    payload = json.dumps(compact, separators=(',', ':'), sort_keys=True).encode('utf-8')
    return {'encoding': ENCODING, 'data': base64.b64encode(zlib.compress(payload)).decode('ascii')}


def decode_items(value):
    if isinstance(value, list):
        return value
    if not isinstance(value, dict) or value.get('encoding') != ENCODING:
        raise ValueError('Unsupported interest storage encoding')
    payload = zlib.decompress(base64.b64decode(value['data'], validate=True))
    items = json.loads(payload)
    if not isinstance(items, list):
        raise ValueError('Interest storage must contain a list')
    for item in items:
        for portion in item.get('portions', {}).values():
            if len(portion['order']) == 2:
                portion['order'] = [portion['event_time_utc'], *portion['order']]
    return items
