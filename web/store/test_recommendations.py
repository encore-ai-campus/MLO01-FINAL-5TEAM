import io
import json
import os
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import UUID

from django.test import SimpleTestCase, override_settings

from .replay_clock import ReplayClock, ReplayClockUnavailable


@override_settings(RECOMMENDATION_API_HOST="recommendation-api:8000", REC_REQUEST_TIMEOUT_S=4.5)
class RecommendationProxyTests(SimpleTestCase):
    def setUp(self):
        no_clock = patch.dict(os.environ, {"REDIS_URL": ""})
        no_clock.start()
        self.addCleanup(no_clock.stop)
        token = patch("store.recommendations.Path.read_text", return_value="unit-token\n")
        self.token = token.start()
        self.addCleanup(token.stop)
        connection = patch("store.recommendations.HTTPConnection")
        self.connect = connection.start()
        self.addCleanup(connection.stop)
        self.client_socket = self.connect.return_value

    def reply(self, status, payload):
        upstream = io.BytesIO(json.dumps(payload).encode())
        upstream.status = status
        self.client_socket.getresponse.return_value = upstream

    def test_success_forwards_token_and_returns_correlated_response(self):
        request_id = UUID("c1000000-0000-4000-8000-000000000001")
        payload = {"request_id": str(request_id), "status": "fallback", "is_fallback": True,
                   "recommendations": ["1004856"]}
        self.reply(200, payload)
        with patch("store.recommendations.uuid4", return_value=request_id):
            response = self.client.get("/api/recommendations/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), payload)
        self.connect.assert_called_once_with("recommendation-api:8000", timeout=2)
        self.client_socket.request.assert_called_once_with(
            "POST", "/internal/recommendations",
            headers={"Authorization": "Bearer unit-token", "X-Request-ID": str(request_id)},
        )
        self.client_socket.sock.settimeout.assert_called_once_with(5.5)
        self.client_socket.close.assert_called_once()

    def test_configured_clock_sends_replay_context_to_the_api(self):
        at = datetime(2019, 11, 2, tzinfo=timezone.utc)
        request_id = UUID("c1000000-0000-4000-8000-000000000002")
        outcomes = [
            ReplayClock("replaying", "A", at), ReplayClock("operator_paused", "A", at),
            ReplayClock("waiting_daily_batch", "A", at), ReplayClock("no_replay", None, at),
            ReplayClockUnavailable(),
        ]
        with patch.dict(os.environ, {"REDIS_URL": "redis://clock"}), patch(
            "store.recommendations.uuid4", return_value=request_id
        ):
            for clock in outcomes:
                with self.subTest(clock=clock), patch("store.recommendations.read_clock", side_effect=[clock]):
                    self.reply(200, {"request_id": str(request_id), "is_fallback": True})
                    response = self.client.get("/api/recommendations/")
                    self.assertEqual(response.status_code, 200)
                    options = self.client_socket.request.call_args.kwargs
                    self.assertEqual(options["headers"]["Content-Type"], "application/json")
                    expected = {"replay_status": "clock_unavailable"}
                    if isinstance(clock, ReplayClock):
                        expected = {"replay_status": clock.status}
                        if clock.run_id:
                            expected.update(replay_run_id="A", replay_at=at.isoformat())
                    self.assertEqual(json.loads(options["body"]), expected)

    def test_upstream_rejection_becomes_502(self):
        for status in (401, 503):
            with self.subTest(status=status):
                self.reply(status, {"detail": "private upstream response"})
                response = self.client.get("/api/recommendations/")
                self.assertEqual(response.status_code, 502)
                self.assertNotIn(b"private upstream", response.content)

    def test_mismatched_request_id_becomes_503(self):
        self.reply(200, {"request_id": "different"})
        response = self.client.get("/api/recommendations/")
        self.assertEqual(response.status_code, 503)
        self.assertNotEqual(response.json()["request_id"], "different")

    def test_missing_secret_becomes_503_without_upstream_call(self):
        self.token.side_effect = FileNotFoundError()
        response = self.client.get("/api/recommendations/")
        self.assertEqual(response.status_code, 503)
        self.connect.assert_not_called()
