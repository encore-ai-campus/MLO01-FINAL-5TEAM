import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
import unittest

from test_recommendation_metrics import ASOF, demo_fixture
from bandit_counts import demo_snapshots, replay_key


class DemoSlotTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.connection_pool = SimpleNamespace(connection_kwargs={'db': 0})
        self.client.eval.return_value = 1
        self.rows = [dict(d, is_exploration=True, position=10)
                     for d in demo_fixture() if d["position"] == 1]

    def tick(self, age):
        return next(demo_snapshots(lambda: (self.rows, ASOF), self.client,
                                   run='r', model='m', rounds=1,
                                   clock=lambda: ASOF + timedelta(seconds=age)))

    def test_cutoff_inclusive(self):
        self.assertEqual(self.tick(0), 1)
        self.assertEqual(self.tick(120), 1)
        self.assertEqual(self.client.eval.call_args.args[2], replay_key('r', 'm'))

    def test_stale_or_future(self):
        for age in (-0.001, 120.001):
            self.assertIsNone(self.tick(age))
        self.client.eval.assert_not_called()

    def test_no_live_writes(self):
        self.client.connection_pool.connection_kwargs['db'] = 1
        with self.assertRaises(ValueError):
            self.tick(0)
        self.client.eval.assert_not_called()


    def test_first_ready_empty(self):
        self.rows = []
        self.assertEqual(self.tick(0), 1)
        value = json.loads(self.client.eval.call_args.args[3])
        self.assertEqual(value, dict(run='r', model='m', slot=10,
                                     cutoff=ASOF.isoformat(timespec='microseconds'), items={}))

    def test_read_failure_does_not_initialize(self):
        with self.assertRaises(TimeoutError):
            next(demo_snapshots(Mock(side_effect=TimeoutError), self.client,
                                run='r', model='m', clock=lambda: ASOF, rounds=1))
        self.client.eval.assert_not_called()
