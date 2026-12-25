from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.core import signing
from django.middleware.csrf import get_token
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from redis.exceptions import ConnectionError as RedisConnectionError

from .recommendations import UpstreamRejected, recommendation_screen_token
from .replay_clock import ReplayClock, ReplayClockUnavailable
from .screen_events import SESSION_COOKIE


class ScreenReflectionAndCouponTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.reflection_url = reverse("screen-reflection")
        self.coupon_url = reverse("screen-coupon")
        csrf_req = RequestFactory().get("/")
        self.csrf_token = get_token(csrf_req)
        self.client.cookies[settings.CSRF_COOKIE_NAME] = csrf_req.META["CSRF_COOKIE"]

        self.guest = uuid4()
        self.browser = str(uuid4())
        self.client.cookies[SESSION_COOKIE] = self.browser

        fake_req = SimpleNamespace(web_session_id=self.browser, GET={})
        self.rec_context = recommendation_screen_token(fake_req, self.guest, "home")
        self.checkpoint = json.dumps({
            "pending": False,
            "last_action_position": {"run_id": "run-183", "partition": 0, "offset": 5},
        })
        self.at = datetime(2019, 11, 3, 14, 20, 0, tzinfo=timezone.utc)
        self.clock = ReplayClock("replaying", "run-183", self.at)

    def _headers(self, *, context=None, checkpoint=None, coupon_ctx=None):
        headers = {
            "HTTP_X_RECOMMENDATION_CONTEXT": self.rec_context if context is None else context,
            "HTTP_X_ACTION_CHECKPOINT": self.checkpoint if checkpoint is None else checkpoint,
        }
        if coupon_ctx is not None:
            headers["HTTP_X_COUPON_CONTEXT"] = coupon_ctx
        return headers

    def test_reflection_validates_context_and_checkpoint(self):
        with patch("store.recommendations.guest_id", return_value=self.guest):
            bad_sig = self.client.get(self.reflection_url, **self._headers(context="tampered"))
            self.assertEqual(bad_sig.status_code, 403)

            bad_chk = self.client.get(self.reflection_url, **self._headers(checkpoint="{"))
            self.assertEqual(bad_chk.status_code, 400)

        with patch("store.recommendations.guest_id", return_value=None):
            no_guest = self.client.get(self.reflection_url, **self._headers())
            self.assertEqual(no_guest.status_code, 403)

    def test_detail_can_confirm_action_application_without_coupon_permission(self):
        context = recommendation_screen_token(
            SimpleNamespace(web_session_id=self.browser, GET={}), self.guest, "detail",
            {"id": "1005160", "category": "electronics.smartphone"},
        )
        for status in ("pending", "applied"):
            with self.subTest(status=status), \
                 patch("store.recommendations.guest_id", return_value=self.guest), \
                 patch("store.screen_reflection.read_clock", return_value=self.clock), \
                 patch("store.screen_reflection.internal_request", return_value={
                     "status": status, "session_id": "web:s1", "writer_run_id": "run-183",
                     "can_check_coupon": True,
                 }) as upstream, \
                 patch("store.screen_reflection.redis_client", side_effect=AssertionError("No coupon lookup on detail")):
                response = self.client.get(self.reflection_url, **self._headers(context=context))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], status)
            self.assertIsNotNone(response.json()["session_scope"])
            self.assertIsNone(response.json()["coupon_token"])
            self.assertEqual(upstream.call_args.args[0], "/internal/screen/reflection")
            self.assertEqual(upstream.call_args.args[2]["last_action_position"], json.loads(self.checkpoint)["last_action_position"])
        with patch("store.recommendations.guest_id", return_value=self.guest), \
             patch("store.screen_reflection.internal_request") as upstream:
            response = self.client.post(self.coupon_url, HTTP_X_CSRFTOKEN=self.csrf_token,
                                       **self._headers(context=context, coupon_ctx="unused"))
        self.assertEqual(response.status_code, 403)
        upstream.assert_not_called()

    def test_reflection_issues_coupon_token_only_when_marker_clear_and_handles_failures(self):
        upstream_ok = {
            "status": "applied",
            "session_id": "web:s1",
            "writer_run_id": "run-183",
            "can_check_coupon": True,
        }
        redis_mock = SimpleNamespace(get=lambda key: None)
        with patch("store.recommendations.guest_id", return_value=self.guest), \
             patch("store.screen_reflection.read_clock", return_value=self.clock), \
             patch("store.screen_reflection.internal_request", return_value=upstream_ok), \
             patch("store.screen_reflection.redis_client", return_value=redis_mock):
            res = self.client.get(self.reflection_url, **self._headers())
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["status"], "applied")
        self.assertIsNotNone(body["session_scope"])
        self.assertIsNotNone(body["coupon_token"])

        # Present purchase marker suppresses coupon_token
        redis_marked = SimpleNamespace(get=lambda key: "1")
        with patch("store.recommendations.guest_id", return_value=self.guest), \
             patch("store.screen_reflection.read_clock", return_value=self.clock), \
             patch("store.screen_reflection.internal_request", return_value=upstream_ok), \
             patch("store.screen_reflection.redis_client", return_value=redis_marked):
            res_marked = self.client.get(self.reflection_url, **self._headers())
        self.assertEqual(res_marked.status_code, 200)
        self.assertIsNone(res_marked.json()["coupon_token"])

        # Clock / upstream / Redis failures degrade to unavailable
        for exc in (ReplayClockUnavailable(), UpstreamRejected(503), RedisConnectionError()):
            with self.subTest(exc=exc), \
                 patch("store.recommendations.guest_id", return_value=self.guest), \
                 patch("store.screen_reflection.read_clock", side_effect=exc):
                res_err = self.client.get(self.reflection_url, **self._headers())
            self.assertEqual(res_err.status_code, 200)
            self.assertEqual(res_err.json(), {"status": "unavailable", "session_scope": None, "coupon_token": None})

    def test_unbound_action_id_cannot_end_wait_for_the_requested_position(self):
        other_id = "web:" + str(uuid4())
        headers = {**self._headers(), "HTTP_X_ACTION_EVENT_ID": other_id}
        missing = {"status": "pending", "reason": "session_missing", "session_id": None,
                   "writer_run_id": None, "can_check_coupon": False}
        # The header names an unrelated receipt, or no receipt at all. Neither
        # proves that the requested Kafka offset 5 has been processed.
        for receipt in (None, {"event_id": other_id, "replay_run_id": "run-183",
                               "topic": "behavior", "partition": 0, "offset": 4}):
            store = SimpleNamespace(get=lambda key: None, exists=lambda key: receipt is not None,
                                    hmget=lambda *args: [None, json.dumps(receipt) if receipt else None])
            with self.subTest(receipt=receipt), \
                 patch("store.recommendations.guest_id", return_value=self.guest), \
                 patch("store.screen_reflection.read_clock", return_value=self.clock), \
                 patch("store.screen_reflection.internal_request", return_value=missing) as upstream, \
                 patch("store.screen_reflection.redis_client", return_value=store):
                result = self.client.get(self.reflection_url, **headers)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json(), {"status": "pending", "session_scope": None, "coupon_token": None})
            self.assertEqual(upstream.call_args.args[2]["last_action_position"],
                             {"run_id": "run-183", "partition": 0, "offset": 5})

    def test_expired_receipt_keeps_pending_until_server_confirms_checkpoint(self):
        headers = {**self._headers(), "HTTP_X_ACTION_EVENT_ID": "web:" + str(uuid4())}
        delayed_clock = ReplayClock("replaying", "run-183", self.at + timedelta(seconds=601))
        store = SimpleNamespace(get=lambda key: None, exists=lambda key: False,
                                hmget=lambda *args: [None, None])
        # The receipt has expired while reflection is still pending. Once the
        # actual server position applies, the same page may obtain its proof.
        replies = [
            {"status": "pending", "reason": "session_missing", "session_id": None,
             "writer_run_id": None, "can_check_coupon": False},
            {"status": "applied", "session_id": "web:s1", "writer_run_id": "run-183",
             "can_check_coupon": True},
            {"status": "no_session", "session_id": None, "writer_run_id": None,
             "can_check_coupon": False},
        ]
        with patch("store.recommendations.guest_id", return_value=self.guest), \
             patch("store.screen_reflection.read_clock", return_value=delayed_clock), \
             patch("store.screen_reflection.internal_request", side_effect=replies), \
             patch("store.screen_reflection.redis_client", return_value=store):
            pending = self.client.get(self.reflection_url, **headers).json()
            applied = self.client.get(self.reflection_url, **headers).json()
            expired = self.client.get(self.reflection_url, **headers).json()
        self.assertEqual(pending, {"status": "pending", "session_scope": None, "coupon_token": None})
        self.assertEqual(applied["status"], "applied")
        self.assertIsNotNone(applied["session_scope"])
        self.assertIsNotNone(applied["coupon_token"])
        self.assertEqual(expired, {"status": "no_session", "session_scope": None, "coupon_token": None})

    def test_coupon_rejects_bad_token_respects_marker_and_run_change_and_claims_once(self):
        with patch("store.recommendations.guest_id", return_value=self.guest):
            missing = self.client.post(
                self.coupon_url, HTTP_X_CSRFTOKEN=self.csrf_token, **self._headers(coupon_ctx="bad-token")
            )
            self.assertEqual(missing.status_code, 403)

        redis_clear = SimpleNamespace(get=lambda key: None)
        with patch("store.recommendations.guest_id", return_value=self.guest), \
             patch("store.screen_reflection.read_clock", return_value=self.clock), \
             patch("store.screen_reflection.internal_request", return_value={
                 "status": "applied", "session_id": "web:s1", "writer_run_id": "run-183", "can_check_coupon": True,
             }), \
             patch("store.screen_reflection.redis_client", return_value=redis_clear):
            ref_res = self.client.get(self.reflection_url, **self._headers())
        token = ref_res.json()["coupon_token"]

        # Tampered token with a different replay_run_id in clock skips upstream call
        changed_clock = ReplayClock("replaying", "run-other", self.at)
        with patch("store.recommendations.guest_id", return_value=self.guest), \
             patch("store.screen_reflection.read_clock", return_value=changed_clock), \
             patch("store.screen_reflection.redis_client", return_value=redis_clear), \
             patch("store.screen_reflection.internal_request", side_effect=AssertionError("should not call")) as req_mock:
            res_run = self.client.post(
                self.coupon_url, HTTP_X_CSRFTOKEN=self.csrf_token, **self._headers(coupon_ctx=token)
            )
        self.assertEqual(res_run.status_code, 200)
        self.assertIsNone(res_run.json()["prediction_id"])
        req_mock.assert_not_called()

        # Present purchase marker skips upstream call
        redis_marked = SimpleNamespace(get=lambda key: "1")
        with patch("store.recommendations.guest_id", return_value=self.guest), \
             patch("store.screen_reflection.read_clock", return_value=self.clock), \
             patch("store.screen_reflection.redis_client", return_value=redis_marked), \
             patch("store.screen_reflection.internal_request", side_effect=AssertionError("should not call")) as req_mock2:
            res_marked = self.client.post(
                self.coupon_url, HTTP_X_CSRFTOKEN=self.csrf_token, **self._headers(coupon_ctx=token)
            )
        self.assertEqual(res_marked.status_code, 200)
        self.assertIsNone(res_marked.json()["prediction_id"])
        req_mock2.assert_not_called()

        # Valid claim calls /internal/screen/coupon and returns prediction_id
        with patch("store.recommendations.guest_id", return_value=self.guest), \
             patch("store.screen_reflection.read_clock", return_value=self.clock), \
             patch("store.screen_reflection.redis_client", return_value=redis_clear), \
             patch("store.screen_reflection.internal_request", return_value={"prediction_id": "pred-999"}) as req_ok:
            res_ok = self.client.post(
                self.coupon_url, HTTP_X_CSRFTOKEN=self.csrf_token, **self._headers(coupon_ctx=token)
            )
        self.assertEqual(res_ok.status_code, 200)
        self.assertEqual(res_ok.json(), {"prediction_id": "pred-999"})
        self.assertEqual(req_ok.call_args.args[0], "/internal/screen/coupon")
        from .models import CouponGrant
        grant = CouponGrant.objects.get(prediction_id="pred-999")
        self.assertEqual(grant.session_id, "web:s1")
        self.assertEqual(grant.owner, "browser:web-" + self.browser)
