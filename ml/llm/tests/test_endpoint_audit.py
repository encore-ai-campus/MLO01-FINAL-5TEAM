"""No real HTTP, keys, or worker allocation."""
from unittest import TestCase
from unittest.mock import Mock, patch
import json


def listing(count):
    summary = dict(running=count, idle=0, initializing=0, unhealthy=0, throttled=0, total=count)
    row = dict(version=4, isStale=False, gpuCount=1, gpuTypeId="NVIDIA GeForce RTX 4090", image="image")
    return dict(summary=summary, endpointVersion=4, workers=[row] * count)


class AuditTests(TestCase):
    def setUp(self):
        from ml.llm import endpoint_audit
        self.audit = endpoint_audit
        self.config = dict(image="image", env={"PORT": "8000"}, cmd=["model"], entrypoint=["vllm"],
                           workers=dict(min=0, max=1), gpu=dict(count=1))
        self.actual = dict(self.config, id="test")

    def test_pinned_config(self):
        row = self.actual.copy()
        args = {k: row.pop(k) for k in ("cmd", "entrypoint")}
        self.audit.verify(row | {"args": json.dumps(args)}, self.config, "test")

    def test_mismatch_prevents_call(self):
        for edit in [dict(workers=dict(min=1, max=1)), dict(id="other"), dict(cmd=["other"]),
                     dict(env={}), dict(image="changed"), dict(gpu={"count": True})]:
            with self.assertRaises(ValueError):
                self.audit.verify(self.actual | edit, self.config, "test")

    def test_reject_partial_or_conflicting_observations(self):
        for obj in [listing(1) | {"workers": []}, listing(0) | {"pagination": {"nextCursor": "more"}},
                    listing(1) | {"endpointVersion": 5}, listing(0) | {"summary": {"total": 0}}]:
            with self.assertRaises(ValueError):
                self.audit.observe(obj, "image")

    def test_zero_is_not_startup_proof(self):
        self.assertEqual(self.audit.observe(listing(0), "image")["total"], 0)
        self.assertNotIn("gpu", self.audit.observe(listing(0), "image"))

    def test_worker_type_required(self):
        row = listing(1)
        row["workers"][0]["gpuTypeId"] = "other"
        with self.assertRaises(ValueError):
            self.audit.observe(row, "image")

    def test_no_redirect_or_retry(self):
        with patch.object(self.audit, "HTTPSConnection") as connect:
            conn = connect.return_value
            conn.getresponse.return_value.status = 307
            with self.assertRaises(RuntimeError):
                self.audit.exchange("test.api.runpod.ai", "/v1/chat/completions", "synthetic", b"{}")
            conn.request.assert_called_once()
            conn.close.assert_called_once()

    def test_idle_still_active(self):
        read = Mock(return_value=listing(1))
        with self.assertRaises(TimeoutError):
            self.audit.wait_idle(read, "image", [], Mock())
        self.assertLessEqual(read.call_count, 20)

    def test_idle_waits_for_quiet_interval(self):
        sleep = Mock()
        read = Mock(side_effect=[listing(1), listing(0)])
        history = []
        self.audit.wait_idle(read, "image", history, sleep)
        self.assertGreaterEqual(sleep.call_args_list[0].args[0], 60)
        self.assertEqual([v["total"] for v in history], [1, 0])
