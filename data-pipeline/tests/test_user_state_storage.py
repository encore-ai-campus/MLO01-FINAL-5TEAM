import json
import base64
import zlib
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'data06')]
from user_state_storage import dump_user_state, load_user_state


def state():
    return {'origin_partition': 1, 'origin_offset': '9007199254740995', 'refined_offset': '8',
            'event_time': '2019-11-18T00:00:00Z', 'purchases': {'100': 1574035200.125},
            'features': {'session_start_event_id': '2019-Nov.csv.gz:42', 'event_count': 4},
            'session_purchased': True, 'recent_action_seq': 3,
            'history': [{'event_id': '2019-Nov.csv.gz:42', 'event_type': 'view',
                         'product_id': 100, 'session_start_event_id': '2019-Nov.csv.gz:42',
                         'raw_session_id': None} for _ in range(30)]}


class UserStateStorageTests(unittest.TestCase):
    def test_legacy_writer_switch_remains_readable_by_original_json_reader(self):
        value = state()
        with patch.dict('os.environ', {'DATA06_USER_STATE_STORAGE_FORMAT': 'legacy'}):
            self.assertEqual(json.loads(dump_user_state(value)), value)
            self.assertNotIn('_state_encoding', json.loads(dump_user_state(value)))

    def test_invalid_writer_format_fails_closed(self):
        with self.assertRaises(ValueError):
            dump_user_state(state(), storage_format='invalid')

    def test_complete_state_roundtrip_retains_every_field_and_repeat(self):
        value = state()
        self.assertEqual(load_user_state(dump_user_state(value)), value)
        self.assertEqual(len(load_user_state(dump_user_state(value))['history']), 30)

    def test_lua_positions_remain_readable_and_exact(self):
        value = state()
        envelope = json.loads(dump_user_state(value))
        self.assertEqual(envelope['origin_partition'], 1)
        self.assertEqual(envelope['origin_offset'], '9007199254740995')
        self.assertNotIn('history', envelope)

    def test_bootstrap_null_positions_remain_null(self):
        value = {**state(), 'origin_partition': None, 'origin_offset': None}
        self.assertEqual(load_user_state(dump_user_state(value)), value)

    def test_existing_plain_json_and_mapping_are_accepted(self):
        value = state()
        self.assertEqual(load_user_state(json.dumps(value)), value)
        self.assertEqual(load_user_state(value), value)
        self.assertEqual(load_user_state(None), {})

    def test_previous_compressed_encoding_is_accepted(self):
        value = state()
        body = {key: item for key, item in value.items() if key not in ('origin_partition', 'origin_offset')}
        envelope = {'origin_partition': value['origin_partition'], 'origin_offset': value['origin_offset'],
                    '_state_encoding': 'zlib-json-v1',
                    '_state_data': base64.b64encode(zlib.compress(json.dumps(body).encode())).decode()}
        self.assertEqual(load_user_state(json.dumps(envelope)), value)

    def test_deterministic_serialization_does_not_modify_input(self):
        value = state(); before = json.dumps(value)
        self.assertEqual(dump_user_state(value), dump_user_state(dict(reversed(list(value.items())))))
        self.assertEqual(json.dumps(value), before)

    def test_unknown_encoding_and_corrupt_payload_fail_closed(self):
        with self.assertRaises(ValueError):
            load_user_state({'_state_encoding': 'other'})
        packed = json.loads(dump_user_state(state())); packed['_state_data'] = 'broken'
        with self.assertRaises(Exception):
            load_user_state(packed)


if __name__ == '__main__':
    unittest.main()
