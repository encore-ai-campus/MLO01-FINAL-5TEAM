"""Offline checks for the VM side of the training tunnel."""

import http.client
import json
import unittest
from threading import Thread
from unittest.mock import patch

import metrics


class MetricsTest(unittest.TestCase):
    def test_requires_private_ipv4_sources(self):
        for network in ("0.0.0.0/0", "8.8.8.8", "::", "127.0.0.1", "10.0.0.1/8", "10.0.0.1\n"):
            with self.subTest(network=network), self.assertRaises(ValueError):
                metrics.sources([network])
        with self.assertRaises(ValueError):
            metrics.sources([])
        self.assertEqual(len(metrics.sources(["10.244.0.0/16", "192.168.0.230"])), 2)

    def fetch(self, path, state, allowed=True):
        with metrics.Relay(("127.0.0.1", 0), metrics.Handler) as server:
            server.allowed = metrics.sources(["10.244.0.0/16"])
            client = http.client.HTTPConnection(*server.server_address, timeout=3)
            with patch.object(metrics, "tunnel_state", return_value=state), \
                    patch.object(metrics, "permitted", return_value=allowed):
                thread = Thread(target=server.handle_request, daemon=True)
                thread.start()
                client.request("GET", path)
                response = client.getresponse()
                data = response.read()
                client.close()
                thread.join(3)
                return response.status, data

    def test_manual_stop_withdraws_target(self):
        self.assertEqual(self.fetch("/targets", "inactive"), (200, b"[]"))

    def test_failure_keeps_target_down(self):
        for state in ("active", "failed"):
            code, data = self.fetch("/targets", state)
            self.assertEqual(code, 200)
            group, = json.loads(data)
            self.assertEqual(group["labels"], {"host": "training", "service": "training", "environment": "hybrid"})
            self.assertEqual(group["targets"], ["127.0.0.1:19101"])
        self.assertEqual(self.fetch("/metrics", "failed")[0], 503)

    def test_forwards_only_fixed_metrics_path(self):
        with patch.object(metrics, "read_metrics", return_value=b"node_memory_MemTotal_bytes 5\n") as read:
            self.assertEqual(self.fetch("/metrics", "active"), (200, read.return_value))
            self.assertEqual(self.fetch("/metrics?url=other", "active")[0], 404)
            self.assertEqual(self.fetch("/metrics", "inactive")[0], 503)
            self.assertEqual(self.fetch("/metrics", "active", False)[0], 403)
            read.assert_called_once_with()

    def test_invalid_upstream_never_returns_success(self):
        with patch.object(metrics, "read_metrics", side_effect=OSError):
            self.assertEqual(self.fetch("/metrics", "active")[0], 503)

    def test_allow_list_checks_actual_peer(self):
        allowed = metrics.sources(["10.244.0.0/16"])
        self.assertTrue(metrics.permitted("10.244.3.42", allowed))
        self.assertFalse(metrics.permitted("192.168.0.230", allowed))


if __name__ == "__main__":
    unittest.main()
