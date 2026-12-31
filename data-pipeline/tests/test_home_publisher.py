"""Publication contract without external Redis or model calls."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


class HomePublisherTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.client.connection_pool.connection_kwargs = {"db": 0}
        self.day = SimpleNamespace(replay_run_id="sample", cutoff_utc=datetime(2019, 11, 27, tzinfo=timezone.utc))

    def test_live_db_is_rejected_before_generation(self):
        from data08 import publish_home_reasons as pub
        self.client.connection_pool.connection_kwargs["db"] = 1
        with self.assertRaisesRegex(ValueError, "DB 0"):
            pub.publish(self.client, self.day, [], sources=None, batch=None)
        self.client.pipeline.assert_not_called()

    def test_no_publication_before_cutoff(self):
        from data08 import publish_home_reasons as pub
        batch = pub.Batch(None, lambda: self.day.cutoff_utc - timedelta(seconds=1))
        with patch.object(pub, "prepare", return_value=({}, {})), self.assertRaises(ValueError):
            pub.publish(self.client, self.day, [], sources=None, batch=batch)
        self.client.pipeline.assert_not_called()

    def test_retry_returns_original_release_and_cleans_stage(self):
        from data08 import publish_home_reasons as pub
        self.client.eval.return_value = 0
        self.client.hget.return_value = '{"available_at":"2019-11-27T00:01:00+00:00"}'
        batch = pub.Batch(None, lambda: self.day.cutoff_utc + timedelta(minutes=5))
        with patch.object(pub, "prepare", return_value=({}, {"11": {}})):
            result = pub.publish(self.client, self.day, [], sources=None, batch=batch)
        self.assertFalse(result["published"])
        self.assertEqual(result["available_at"], "2019-11-27T00:01:00+00:00")
        self.client.unlink.assert_called_once_with(self.client.eval.call_args.args[2])

    def test_conflict_cleans_only_staging_key(self):
        from data08 import publish_home_reasons as pub
        self.client.eval.side_effect = RuntimeError("conflict")
        batch = pub.Batch(None, lambda: self.day.cutoff_utc)
        with patch.object(pub, "prepare", return_value=({}, {})), self.assertRaises(RuntimeError):
            pub.publish(self.client, self.day, [], sources=None, batch=batch)
        stage = self.client.eval.call_args.args[2]
        self.assertIn(":stage:", stage)
        self.client.unlink.assert_called_once_with(stage)

