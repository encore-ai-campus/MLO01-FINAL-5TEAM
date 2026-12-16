"""Actual disposable Redis conversion, TTL and old-reader compatibility."""
import json
import os
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'data06')]
from redis import Redis
from online_features.interest_storage import encode_items
from rewrite_storage_legacy import rewrite
from user_state_storage import dump_user_state


@unittest.skipUnless(os.getenv('DATA04_TEST_REDIS_URL'), 'Dedicated disposable Redis only')
class StorageRollbackTests(unittest.TestCase):
    def setUp(self):
        self.client=Redis.from_url(os.environ['DATA04_TEST_REDIS_URL'],db=14,decode_responses=True)
        self.client.flushdb()
        self.addCleanup(self.client.close)
        self.state={'origin_partition':0,'origin_offset':'9007199254740995',
                    'history':[{'event_id':'e','product_id':'100'}]*2,'purchases':{'100':1}}
        self.key='data06:test:user:7'
        self.interest='rec:feat:user:7:interest7d'
        self.client.set(self.key,dump_user_state(self.state,storage_format='compressed'),ex=120)
        self.items=[{'product_id':'100','views':2,'carted':True}]
        self.client.set(self.interest,json.dumps({'1':{'current':encode_items(self.items),
            'previous':self.items},'2':{'current':encode_items(self.items)}}),ex=240)
        self.client.hset('rec:feat:interest:v1',mapping={'_generation':'current','_available_at':'2019-11-18T00:00:00Z'})
        self.client.set('data06:other:user:7','unrelated')

    def test_dry_run_never_writes(self):
        before=self.client.get(self.key)
        result=rewrite(self.client,'test')
        self.assertFalse(result['applied'])
        self.assertEqual(result['redis_writes'],0)
        self.assertEqual(self.client.get(self.key),before)

    def test_apply_requires_stopped_writers(self):
        with self.assertRaisesRegex(ValueError,'Stop all writers'):
            rewrite(self.client,'test',apply=True)

    def test_apply_retains_logical_values_ttl_pointers_and_unrelated_keys(self):
        state_ttl=self.client.pttl(self.key)
        interest_ttl=self.client.pttl(self.interest)
        result=rewrite(self.client,'test',apply=True,writers_stopped=True)
        self.assertEqual(result['keys'],2)
        self.assertEqual(result['changed'],2)
        self.assertEqual(result['logical_sha256'],result['readback_sha256'])
        self.assertEqual(json.loads(self.client.get(self.key)),self.state)
        interest=json.loads(self.client.get(self.interest))
        for slots in interest.values():
            for value in slots.values():self.assertEqual(value,self.items)
        self.assertGreater(self.client.pttl(self.key),0)
        self.assertLessEqual(self.client.pttl(self.key),state_ttl)
        self.assertLessEqual(self.client.pttl(self.interest),interest_ttl)
        self.assertEqual(self.client.hget('rec:feat:interest:v1','_generation'),'current')
        self.assertEqual(self.client.get('data06:other:user:7'),'unrelated')

    def test_retry_is_idempotent_and_persistent_keys_remain_persistent(self):
        self.client.persist(self.key)
        first=rewrite(self.client,'test',apply=True,writers_stopped=True)
        second=rewrite(self.client,'test',apply=True,writers_stopped=True)
        self.assertEqual(second['changed'],0)
        self.assertEqual(first['readback_sha256'],second['readback_sha256'])
        self.assertEqual(self.client.pttl(self.key),-1)

    def test_unknown_encoding_fails_preflight_without_partial_writes(self):
        old=self.client.get(self.key)
        self.client.set('rec:feat:user:bad:interest7d',json.dumps({'1':{'g':{'encoding':'invalid'}}}))
        with self.assertRaises(ValueError):rewrite(self.client,'test',apply=True,writers_stopped=True)
        self.assertEqual(self.client.get(self.key),old)


if __name__=='__main__':unittest.main()
