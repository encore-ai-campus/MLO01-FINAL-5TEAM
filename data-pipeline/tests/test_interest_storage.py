import json
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'data06'), str(ROOT.parent)]
from online_features.interest_storage import encode_items, decode_items, store_items
from online_features.interest import split_interest


def item(owner=''):
    contribution = {'views': 2, 'carted': True, 'event_type': 'cart',
                    'event_time_utc': '2019-11-17T23:59:00.000000+00:00',
                    'order': ['2019-11-17T23:59:00.000000+00:00', 1, '42']}
    return {'product_id': '100', **{k: v for k, v in contribution.items() if k != 'order'},
            'portions': {owner: contribution}}


class InterestStorageTests(unittest.TestCase):
    def test_rollout_default_retains_exact_legacy_list(self):
        values = [item('open')]
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(store_items(values), values)
            self.assertIsInstance(store_items(values), list)

    def test_compression_is_an_explicit_environment_choice(self):
        values = [item('open')]
        with patch.dict('os.environ', {'DATA06_INTEREST_STORAGE_FORMAT': 'compressed'}):
            self.assertEqual(decode_items(store_items(values)), values)

    def test_unknown_writer_format_is_rejected(self):
        with self.assertRaises(ValueError):
            store_items([], 'unrecognized')

    def test_actual_unmodified_web_interest_reader_accepts_legacy_payload(self):
        import importlib.util
        from datetime import datetime, timezone
        path = ROOT.parent / 'web/recommendation_api/online_features/__init__.py'
        spec = importlib.util.spec_from_file_location('_readonly_web_interest_contract', path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
            values = [item('open')]
            result = module._interest((json.dumps(store_items(values, 'legacy')),
                '2019-11-17T00:00:00Z', '2019-11-18T00:00:00Z', 'g'), '1',
                datetime(2019, 11, 18, 0, 1, tzinfo=timezone.utc))
            self.assertEqual(result['features'], values)
            self.assertIsInstance(result['features'], list)
        finally:
            sys.modules.pop(spec.name, None)

    def test_legacy_lists_remain_readable(self):
        original = [item('open')]
        self.assertEqual(decode_items(original), original)

    def test_closed_owner_omission_keeps_aggregate(self):
        original = item()
        decoded, = decode_items(encode_items([original]))
        self.assertNotIn('portions', decoded)
        self.assertEqual(decoded, {k: v for k, v in original.items() if k != 'portions'})

    def test_one_open_session_must_keep_owner(self):
        original = [item('open')]
        decoded = decode_items(encode_items(original))
        self.assertEqual(decoded, original)
        self.assertEqual(split_interest([{'100': decoded[0]['portions']}], 'open')[0]['previous_sessions'], None)

    def test_two_owners_and_tie_order_survive(self):
        original = item('open')
        original['portions']['other'] = {**original['portions']['open'], 'order': [original['event_time_utc'], 2, '43']}
        decoded = decode_items(encode_items([original]))
        self.assertEqual(decoded, [original])
        self.assertEqual(split_interest([{'100': decoded[0]['portions']}], 'open'),
                         split_interest([{'100': original['portions']}], 'open'))

    def test_unknown_storage_encoding_is_rejected(self):
        with self.assertRaises(ValueError):
            decode_items({'encoding': 'unknown', 'data': ''})

    def test_many_products_are_not_truncated(self):
        values = [{**item('open'), 'product_id': str(i)} for i in range(30)]
        encoded = encode_items(values)
        self.assertEqual(decode_items(encoded), values)
        self.assertLess(len(json.dumps(encoded)), len(json.dumps(values)))


if __name__ == '__main__':
    unittest.main()
