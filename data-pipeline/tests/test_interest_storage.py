import asyncio
import base64
import json
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'data06'), str(ROOT.parent)]
from data06.online_features import read_session_features
from data06.online_features.interest_storage import encode_items, decode_items, store_items
from data06.online_features.interest import split_interest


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

    def test_web_and_common_public_readers_accept_legacy_and_compressed_storage(self):
        import importlib.util
        path = ROOT.parent / 'web/recommendation_api/online_features/__init__.py'
        spec = importlib.util.spec_from_file_location('_readonly_web_interest_contract', path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
            values = [item('open')]
            observed = []
            for storage_format in ('legacy', 'compressed'):
                for reader in (read_session_features, module.read_session_features):
                    with self.subTest(storage_format=storage_format, reader=reader.__module__):
                        client = MagicMock()
                        client.connection_pool.connection_kwargs = {'db': 0}
                        pipe = MagicMock()
                        pipe.__aenter__ = AsyncMock(return_value=pipe)
                        pipe.__aexit__ = AsyncMock(return_value=False)
                        for command in ('hgetall', 'lrange', 'hmget', 'get'):
                            getattr(pipe, command).return_value = pipe
                        pipe.execute = AsyncMock(return_value=[
                            {}, [], [], {},
                            [None, '2019-11-17T00:00:00Z', '2019-11-18T00:00:00Z', 'g'],
                            [None] * 4,
                            json.dumps({'1': {'g': store_items(values, storage_format)}}),
                            {}, [None] * 3, [None] * 3,
                        ])
                        client.pipeline.return_value = pipe
                        result = asyncio.run(reader(client, 'open', '7', '1',
                            '2019-11-18T00:01:00Z', replay_run_id='storage-check'))
                        self.assertEqual(result['recent_interest']['features'], values)
                        interest, = result['interest_products']
                        self.assertEqual(interest['current_session']['views'], 2)
                        self.assertTrue(interest['current_session']['carted'])
                        self.assertIsNone(interest['previous_sessions'])
                        observed.append(result)
            self.assertTrue(all(result == observed[0] for result in observed[1:]))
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

    def test_invalid_compressed_bytes_raise_the_public_value_error_boundary(self):
        corrupt = {'encoding': 'zlib-json-v1', 'data': base64.b64encode(b'not a zlib stream').decode('ascii')}
        with self.assertRaises(ValueError):
            decode_items(corrupt)

    def test_many_products_are_not_truncated(self):
        values = [{**item('open'), 'product_id': str(i)} for i in range(30)]
        encoded = encode_items(values)
        self.assertEqual(decode_items(encoded), values)
        self.assertLess(len(json.dumps(encoded)), len(json.dumps(values)))


if __name__ == '__main__':
    unittest.main()
