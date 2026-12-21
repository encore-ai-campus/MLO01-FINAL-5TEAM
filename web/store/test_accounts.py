import json
from copy import deepcopy
from secrets import token_urlsafe
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import OperationalError, connection, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .accounts import LOGIN_COOKIE, LOGIN_ERROR, analysis_allowed, realtime_allowed, token_hash
from .models import CartAction, DeletedUser, LoginSession, UserPrivacy
from .purchase import publish_purchase
from .replay_clock import ReplayClock
from .screen_events import PIN_MESSAGE, SESSION_COOKIE
from .test_purchase_policy import _StatefulPurchaseRedis


class AccountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.credentials = {"login_id": token_urlsafe(12), "password": token_urlsafe()}
        cls.account = get_user_model().objects.create_user(
            username=cls.credentials["login_id"], password=cls.credentials["password"],
            email=token_urlsafe(10) + "@example.invalid",
        )
        UserPrivacy.objects.create(user=cls.account, is_analytics_consented=True, consented_at=timezone.now())

    def setUp(self):
        self.clock = ReplayClock("no_replay", None, timezone.now(), timezone.now())
        self.enterContext(patch("store.replay_clock._read_current_clock", return_value=self.clock))
        self.client = Client(enforce_csrf_checks=True)
        self.home = reverse("store-home")
        self.login = reverse("store-login")
        self.logout = reverse("store-logout")
        self.client.get(self.home)
        self.browser = self.client.cookies[SESSION_COOKIE].value

    def post(self, url, data=None, **kwargs):
        return self.client.post(url, data or {}, HTTP_X_CSRFTOKEN=self.client.cookies[settings.CSRF_COOKIE_NAME].value,
                                **kwargs)

    def sign_in(self, credentials=None):
        response = self.post(self.login, credentials or self.credentials)
        self.assertRedirects(response, self.home, fetch_redirect_response=False)
        self.cookie_name, = [name for name, cookie in response.cookies.items()
                             if name.startswith(LOGIN_COOKIE + "_") and cookie.value]
        return self.client.cookies[self.cookie_name].value

    def test_login_logout_preserves_then_rotates_visit_and_cart(self):
        self.assertContains(self.client.get(self.home), 'data-auth-state="anon"')
        cart = self.client.session["guest_id"]
        csrf = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        token = self.sign_in()
        self.assertTrue(self.client.cookies[self.cookie_name]["httponly"])
        self.assertNotEqual(csrf, self.client.cookies[settings.CSRF_COOKIE_NAME].value)
        self.account.refresh_from_db()
        self.assertEqual(self.account.login_session.token_hash, token_hash(token))
        page = self.client.get(self.home)
        self.assertContains(page, 'data-auth-state="auth"')
        self.assertEqual(self.client.session["guest_id"], cart)
        self.assertEqual(self.client.cookies[SESSION_COOKIE].value, self.browser)
        surface = page.content.decode() + str(self.client.cookies) + str(dict(self.client.session))
        for value in [*self.credentials.values(), self.account.password, self.account.email, self.account.login_session.token_hash]:
            self.assertNotIn(value, surface)
        self.assertEqual(self.client.get(self.logout).status_code, 405)
        self.assertEqual(self.client.post(self.logout).status_code, 403)
        self.assertRedirects(self.post(self.logout), self.home)
        self.assertFalse(self.client.cookies[self.cookie_name].value)
        self.assertNotEqual(self.client.cookies[SESSION_COOKIE].value, self.browser)
        self.assertNotEqual(self.client.session["guest_id"], cart)
        self.client.cookies[LOGIN_COOKIE] = token
        self.assertContains(self.client.get(self.home), 'data-auth-state="anon"')

    def test_anonymous_recommendations_never_imply_consent(self):
        request = self.client.get(self.home).wsgi_request
        self.assertTrue(realtime_allowed(request))
        self.assertFalse(analysis_allowed(request))
        self.client.cookies[LOGIN_COOKIE] = token_urlsafe()
        request = self.client.get(self.home).wsgi_request
        self.assertFalse(realtime_allowed(request))
        self.assertFalse(analysis_allowed(request))
        self.sign_in()
        request = self.client.get(self.home).wsgi_request
        self.assertTrue(realtime_allowed(request))
        self.assertTrue(analysis_allowed(request))

    def test_expired_login_reload_keeps_personalized_home_and_anonymous_click(self):
        self.sign_in()
        self.assertContains(self.client.get(self.home), 'data-auth-state="auth"')
        cart = self.client.session["guest_id"]
        LoginSession.objects.filter(user=self.account).update(expires_at=timezone.now())

        page = self.client.get(self.home)
        self.assertContains(page, 'data-auth-state="anon"')
        self.assertContains(page, 'data-analysis-disabled="false"')
        self.assertNotContains(page, "data-login-scope=")
        self.assertEqual(page.cookies[self.cookie_name]["max-age"], 0)
        self.assertEqual(self.client.cookies[SESSION_COOKIE].value, self.browser)
        self.assertEqual(self.client.session["guest_id"], cart)
        self.assertFalse(analysis_allowed(page.wsgi_request))

        # The Django test client keeps empty cookies. Apply the deletion like a browser.
        del self.client.cookies[self.cookie_name]
        raw = f"web-{self.browser}"
        position = {"run_id": None, "partition": 0, "offset": 3}

        def recommend(path, request_id, context, **kwargs):
            self.assertEqual(context["raw_session_id"], raw)
            self.assertEqual(context["last_action_position"], position)
            self.assertNotIn("user_id", context)
            self.assertFalse(context.get("popular_only"))
            return {"request_id": request_id, "is_fallback": False, "recommendation_basis": "personalized",
                    "recommendations": ["1005115"]}

        with patch("store.recommendations.internal_request", side_effect=recommend), \
                patch("store.recommendations.cards_for_product_ids", return_value={}):
            response = self.client.get(
                reverse("recommendations"), HTTP_X_RECOMMENDATION_CONTEXT=page.context["recommendation_context"],
                HTTP_X_ACTION_CHECKPOINT=json.dumps({"pending": False, "last_action_position": position}),
            )
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertFalse(result["is_fallback"])
        self.assertEqual(result["recommendation_basis"], "personalized")
        self.assert_anonymous_click(result["request_id"], result["recommendations"][0])

    def assert_anonymous_click(self, request_id, product_id):
        raw = f"web-{self.browser}"
        click = {"raw_session_id": raw, "product_id": product_id, "log_id": str(uuid4()),
                 "request_id": request_id, "impression_id": str(uuid4()), "position": 1}
        with patch("store.screen_feedback.redis_client") as redis, \
                patch("store.screen_feedback.behavior_producer") as producer:
            redis.return_value.hmget.return_value = (None, None)
            redis.return_value.eval.side_effect = lambda script, count, key, wire, arg: (
                (wire, None) if script == PIN_MESSAGE else arg
            )
            producer.return_value.send.return_value.get.return_value = SimpleNamespace(
                topic="rec_feedback", partition=0, offset=1)
            result = self.post(reverse("screen-click"), click, content_type="application/json")
            self.assertEqual(result.status_code, 200)
            message = json.loads(producer.return_value.send.call_args.kwargs["value"])
        self.assertEqual(message["raw_session_id"], raw)
        self.assertEqual(message["request_id"], request_id)
        self.assertEqual(message["product_id"], product_id)
        self.assertIsNone(message["user_id"])
        return result

    def test_click_can_be_the_first_request_after_expiry(self):
        self.sign_in()
        LoginSession.objects.filter(user=self.account).update(expires_at=timezone.now())
        result = self.assert_anonymous_click(str(uuid4()), "1005115")
        self.assertEqual(result.cookies[self.cookie_name]["max-age"], 0)

    def test_old_view_and_delayed_expiry_after_second_login_before_home(self):
        credentials = {"login_id": token_urlsafe(12), "password": token_urlsafe()}
        second = get_user_model().objects.create_user(username=credentials["login_id"], password=credentials["password"])
        UserPrivacy.objects.create(user=second, is_analytics_consented=True, consented_at=timezone.now())
        self.sign_in()
        old_name = self.cookie_name
        old_scope = self.client.get(self.home).context["login_scope"]
        old_csrf = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        event = {"raw_session_id": f"web-{self.browser}", "event_id": f"web:{uuid4()}",
                 "sequence": 1, "product_id": "1004856"}
        url = reverse("screen-view")

        def view(**headers):
            return self.post(url, event, content_type="application/json", HTTP_ORIGIN="http://testserver", **headers)

        producer = self.enterContext(patch("store.screen_events.behavior_producer"))
        with patch("store.screen_events._slots.acquire", return_value=False):
            self.assertEqual(view(HTTP_X_LOGIN_SCOPE=old_scope).status_code, 503)
        LoginSession.objects.filter(user=self.account).update(expires_at=timezone.now())
        peer = Client(enforce_csrf_checks=True)
        peer.cookies = deepcopy(self.client.cookies)
        delayed = peer.get(self.login)
        self.assertEqual(delayed.cookies[old_name]["max-age"], 0)
        self.client.get(self.login)
        del self.client.cookies[old_name]
        new_token = self.sign_in(credentials)
        self.assertNotEqual(self.client.cookies[settings.CSRF_COOKIE_NAME].value, old_csrf)
        for headers in ({"HTTP_X_LOGIN_SCOPE": old_scope}, {}):
            retry = view(**headers)
            self.assertEqual(retry.status_code, 403)
            self.assertEqual(retry.json()["code"], "login_scope_mismatch")
        producer.assert_not_called()

        self.assertNotIn(self.cookie_name, delayed.cookies)
        self.client.cookies.update(delayed.cookies)
        self.assertEqual(self.client.cookies[self.cookie_name].value, new_token)
        page = self.client.get(self.home)
        self.assertEqual(page.wsgi_request.user.pk, second.pk)
        self.assertEqual(self.client.cookies[SESSION_COOKIE].value, self.browser)
        event.update(event_id=f"web:{uuid4()}", sequence=2)
        store = Mock()
        store.hmget.return_value = (None, None)
        store.eval.side_effect = lambda script, count, key, wire, arg: (wire, None) if script == PIN_MESSAGE else arg
        producer.return_value.send.return_value.get.return_value = SimpleNamespace(topic="rec_behavior_live", partition=0, offset=1)
        card = {"id": "1004856", "category_id": "1", "source_price": 10, "category_code": "", "brand": ""}
        with patch("store.screen_events.redis_client", return_value=store), \
                patch("store.screen_events.cards_for_product_ids", return_value={"1004856": card}):
            self.assertEqual(view(HTTP_X_LOGIN_SCOPE=page.context["login_scope"]).status_code, 200)
        producer.return_value.send.assert_called_once()
        message = json.loads(producer.return_value.send.call_args.kwargs["value"])
        self.assertEqual(message["event_id"], event["event_id"])
        self.assertEqual(message["user_id"], f"web-{second.pk}")

    def test_legacy_cookie_is_recognized_and_only_its_name_expires(self):
        self.client.cookies[LOGIN_COOKIE] = self.sign_in()
        del self.client.cookies[self.cookie_name]
        self.assertEqual(self.client.get(self.home).wsgi_request.user.pk, self.account.pk)
        LoginSession.objects.update(expires_at=timezone.now())
        self.assertEqual(self.client.get(self.home).cookies[LOGIN_COOKIE]["max-age"], 0)

    def test_ambiguous_login_does_not_choose_an_account_or_revoke_a_forged_name(self):
        token = self.sign_in()
        first_name = self.cookie_name
        forged = LOGIN_COOKIE + "_" + "0" * 64
        self.client.cookies[forged] = token
        self.assertEqual(self.client.get(self.home).wsgi_request.user.pk, self.account.pk)
        self.client.cookies[LOGIN_COOKIE] = token_urlsafe()
        self.assertFalse(realtime_allowed(self.client.get(self.home).wsgi_request))
        self.sign_in()
        self.assertNotEqual(self.cookie_name, first_name)
        self.assertFalse(self.client.cookies[first_name].value)
        self.assertFalse(self.client.cookies[LOGIN_COOKIE].value)
        self.assertEqual(self.client.cookies[forged].value, token)
        self.assertEqual(self.client.get(self.home).wsgi_request.user.pk, self.account.pk)

    def test_login_with_expired_cookie_preserves_new_login(self):
        original = self.sign_in()
        page = self.client.get(self.home)
        scope = page.context["login_scope"]
        self.assertTrue(scope)
        self.assertContains(page, f'data-login-scope="{scope}"')
        self.assertNotContains(page, original)
        self.assertEqual(self.client.get(self.home).context["login_scope"], scope)
        LoginSession.objects.filter(user=self.account).update(expires_at=timezone.now())
        fresh = self.sign_in()
        self.assertTrue(fresh and fresh != original)
        page = self.client.get(self.home)
        self.assertContains(page, 'data-auth-state="auth"')
        self.assertTrue(page.context["login_scope"])
        self.assertNotEqual(page.context["login_scope"], scope)
        self.assertEqual(self.client.cookies[SESSION_COOKIE].value, self.browser)

    def test_expiry_does_not_override_deletion_or_inactive_account(self):
        self.sign_in()
        LoginSession.objects.filter(user=self.account).update(expires_at=timezone.now())
        get_user_model().objects.filter(pk=self.account.pk).update(is_active=False)
        page = self.client.get(self.home)
        self.assertNotIn(self.cookie_name, page.cookies)
        self.assertFalse(realtime_allowed(page.wsgi_request))
        get_user_model().objects.filter(pk=self.account.pk).update(is_active=True)
        UserPrivacy.objects.filter(user=self.account).update(deletion_requested_at=timezone.now())
        page = self.client.get(self.home)
        self.assertNotIn(self.cookie_name, page.cookies)
        self.assertFalse(realtime_allowed(page.wsgi_request))

    def test_failed_login_and_csrf(self):
        self.assertEqual(self.client.post(self.login, self.credentials).status_code, 403)
        for change in ({"password": "incorrect"}, {"login_id": "missing"}, {"password": ""},
                       {"login_id": "x" * 81}, {"password": "x" * 257}):
            result = self.post(self.login, {**self.credentials, **change})
            self.assertContains(result, LOGIN_ERROR, status_code=400)
            self.assertFalse(any(key.startswith(LOGIN_COOKIE) for key in result.cookies))
        self.sign_in()

    def test_account_database_failure_and_recovery(self):
        with patch("store.accounts.active_accounts", side_effect=OperationalError()):
            self.assertEqual(self.post(self.login, self.credentials).status_code, 503)
        self.sign_in()
        with patch("store.accounts.active_accounts", side_effect=OperationalError()):
            page = self.client.get(self.home)
            self.assertNotContains(page, "data-auth-state=")
            self.assertContains(page, 'data-analysis-disabled="true"')
            event = {"raw_session_id": f"web-{self.browser}", "event_id": f"web:{uuid4()}",
                     "sequence": 1, "product_id": "1004856"}
            result = self.post(reverse("screen-view"), event, content_type="application/json")
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result["Retry-After"], "1")
            self.assertEqual(self.client.cookies[SESSION_COOKIE].value, self.browser)
        self.assertContains(self.client.get(self.home), 'data-auth-state="auth"')

    def test_logout_storage_error_keeps_retry_available(self):
        original = self.sign_in()
        with patch("store.accounts.LoginSession.objects.filter", side_effect=OperationalError()):
            result = self.post(self.logout)
        self.assertContains(result, "로그아웃 다시 시도", status_code=503)
        self.assertEqual(self.client.cookies[self.cookie_name].value, original)
        self.assertRedirects(self.post(self.logout), self.home)
        self.account.refresh_from_db()
        self.assertFalse(LoginSession.objects.filter(user=self.account).exists())

    def test_new_login_supersedes_old_cookie_and_stale_logout_cannot_revoke_it(self):
        first = self.sign_in()
        previous = self.client
        self.client = Client(enforce_csrf_checks=True)
        self.client.get(self.login)
        self.assertNotEqual(self.sign_in(), first)
        self.assertContains(previous.get(self.home), 'data-auth-state="anon"')
        previous.post(self.logout, HTTP_X_CSRFTOKEN=previous.cookies[settings.CSRF_COOKIE_NAME].value)
        self.assertContains(self.client.get(self.home), 'data-auth-state="auth"')
        LoginSession.objects.update(expires_at=timezone.now())
        self.assertContains(self.client.get(self.home), 'data-auth-state="anon"')

    def test_consent_and_exclusions_checked_again_on_every_request(self):
        self.sign_in()
        raw = f"web-{self.browser}"
        event = {"raw_session_id": raw, "event_id": f"web:{uuid4()}", "sequence": 1, "product_id": "1004856"}
        log_id = str(uuid4())
        click = {"raw_session_id": raw, "product_id": "1004856", "log_id": log_id,
                 "request_id": str(uuid4()), "impression_id": str(uuid4()), "position": 1}
        impression = {**click, "impression_id": log_id, "is_fallback": False}
        cases = [("screen-view", event), ("screen-cart", event), ("screen-impression", impression),
                 ("screen-click", click)]
        behavior = self.enterContext(patch("store.screen_events.admit_behavior"))
        feedback = self.enterContext(patch("store.screen_feedback.admit_feedback"))
        for field in ("inactive", "deletion_requested"):
            with self.subTest(field=field):
                if field == "inactive":
                    get_user_model().objects.update(is_active=False)
                else:
                    UserPrivacy.objects.update(deletion_requested_at=timezone.now())
                for name, payload in cases:
                    self.assertEqual(self.post(reverse(name), payload, content_type="application/json").status_code, 409)
                self.assertEqual(self.post(self.login, self.credentials).status_code, 400)
                get_user_model().objects.update(is_active=True)
                UserPrivacy.objects.update(deletion_requested_at=None)
        behavior.assert_not_called()
        feedback.assert_not_called()

    def test_recommendation_context_follows_current_consent(self):
        self.sign_in()
        for consent in (True, False):
            UserPrivacy.objects.update(is_analytics_consented=consent, consented_at=timezone.now() if consent else None)
            page = self.client.get(self.home)
            with patch("store.recommendations.internal_request", side_effect=OSError) as upstream:
                self.client.get(reverse("recommendations"),
                                HTTP_X_RECOMMENDATION_CONTEXT=page.context["recommendation_context"],
                                HTTP_X_ACTION_CHECKPOINT=json.dumps({"pending": False, "last_action_position": None}))
            context = upstream.call_args.args[2]
            self.assertEqual(context.get("user_id"), f"web-{self.account.pk}" if consent else None)
            self.assertFalse(context.get("popular_only"))
            for value in self.credentials.values():
                self.assertNotIn(value, str(context))

    def test_consent_only_sends_internal_id_with_original_visit(self):
        store = Mock()
        store.hmget.return_value = (None, None)
        store.eval.side_effect = lambda script, count, key, wire, arg: (wire, None) if script == PIN_MESSAGE else arg
        producer = Mock()
        producer.send.return_value.get.return_value = SimpleNamespace(topic="rec_behavior_live", partition=0, offset=2)
        for module in ("screen_events", "screen_feedback"):
            self.enterContext(patch(f"store.{module}.redis_client", return_value=store))
            self.enterContext(patch(f"store.{module}.behavior_producer", return_value=producer))
        card = {"id": "1004856", "category_id": "1", "source_price": 10, "category_code": "", "brand": ""}
        self.enterContext(patch("store.screen_events.cards_for_product_ids", return_value={"1004856": card}))
        raw = f"web-{self.browser}"
        for state in ("anonymous", "consented", "withdrawn_consent", "team", "missing"):
            expected = f"web-{self.account.pk}" if state == "consented" else None
            if state == "consented":
                self.sign_in()
            elif state == "withdrawn_consent":
                UserPrivacy.objects.update(is_analytics_consented=False, consented_at=None)
            elif state == "team":
                UserPrivacy.objects.update(is_analytics_consented=True, is_test_account=True, consented_at=timezone.now())
            elif state == "missing":
                UserPrivacy.objects.all().delete()
            page = self.client.get(self.home)
            self.assertContains(page, 'data-analysis-disabled="false"')
            self.assertContains(page, 'data-impression-url=')
            event = {"raw_session_id": raw, "event_id": f"web:{uuid4()}", "sequence": 1, "product_id": "1004856"}
            click = {"raw_session_id": raw, "product_id": "1004856", "log_id": str(uuid4()),
                     "request_id": str(uuid4()), "impression_id": str(uuid4()), "position": 1}
            impression = {**click, "log_id": click["impression_id"], "is_fallback": False}
            for name, payload in (("screen-view", event), ("screen-impression", impression), ("screen-click", click)):
                result = self.post(reverse(name), payload, content_type="application/json",
                                   HTTP_ORIGIN="http://testserver", HTTP_X_LOGIN_SCOPE=page.context["login_scope"])
                self.assertEqual(result.status_code, 200)
                outgoing = producer.send.call_args.kwargs
                self.assertEqual(outgoing["key"], raw.encode())
                self.assertEqual(json.loads(outgoing["value"])["user_id"], expected)
        self.account.refresh_from_db()
        transmitted = str(store.mock_calls) + str(producer.mock_calls)
        for value in [*self.credentials.values(), self.account.password, self.account.email, self.account.login_session.token_hash,
                      self.client.cookies[self.cookie_name].value]:
            self.assertNotIn(value, transmitted)

    def test_nonconsenting_view_keeps_personalized_home_and_anonymous_checkpoint(self):
        UserPrivacy.objects.update(is_analytics_consented=False, consented_at=None)
        self.sign_in()
        page = self.client.get(self.home)
        raw = f"web-{self.browser}"
        event = {"raw_session_id": raw, "event_id": f"web:{uuid4()}", "sequence": 1, "product_id": "1004856"}
        store = Mock()
        store.hmget.return_value = (None, None)
        store.eval.side_effect = lambda script, count, key, wire, arg: (wire, None) if script == PIN_MESSAGE else arg
        card = {"id": "1004856", "category_id": "1", "source_price": 10, "category_code": "", "brand": ""}
        with patch("store.screen_events.redis_client", return_value=store), \
                patch("store.screen_events.cards_for_product_ids", return_value={"1004856": card}), \
                patch("store.screen_events.behavior_producer") as producer:
            producer.return_value.send.return_value.get.return_value = SimpleNamespace(
                topic="rec_behavior_live", partition=0, offset=3)
            result = self.post(reverse("screen-view"), event, content_type="application/json")
            self.assertEqual(result.status_code, 200)
            message = json.loads(producer.return_value.send.call_args.kwargs["value"])
            self.assertIsNone(message["user_id"])
        ack = result.json()
        position = {"run_id": None, "partition": ack["partition"], "offset": ack["offset"]}

        def recommend(path, request_id, context, **kwargs):
            self.assertEqual(context["raw_session_id"], message["raw_session_id"])
            self.assertEqual(context["last_action_position"], position)
            self.assertIsNone(context.get("user_id"))
            self.assertFalse(context.get("popular_only"))
            return {"request_id": request_id, "is_fallback": False, "recommendations": ["1005115"]}

        with patch("store.recommendations.internal_request", side_effect=recommend), \
                patch("store.recommendations.cards_for_product_ids", return_value={}):
            response = self.client.get(
                reverse("recommendations"), HTTP_X_RECOMMENDATION_CONTEXT=page.context["recommendation_context"],
                HTTP_X_ACTION_CHECKPOINT=json.dumps({"pending": False, "last_action_position": position}),
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_fallback"])
        self.assertEqual(response.json()["recommendations"], ["1005115"])

    def test_account_schema_and_reader_permissions(self):
        tables = ("auth_user", "user_privacy", "deleted_user", "login_session")
        with connection.cursor() as cursor:
            for table in tables:
                cursor.execute("SELECT to_regclass(%s) = to_regclass(%s)", [table, "web." + table])
                self.assertTrue(cursor.fetchone()[0], table)
            cursor.execute("SELECT to_regclass('web.user_account')")
            self.assertIsNone(cursor.fetchone()[0])
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'rec_pipeline_reader'")
            if cursor.fetchone():
                for table in (*tables, "analysis_excluded_users"):
                    cursor.execute(
                        "SELECT has_table_privilege('rec_pipeline_reader', %s, 'SELECT')",
                        ["web." + table],
                    )
                    self.assertEqual(cursor.fetchone()[0], table == "analysis_excluded_users", table)

    def test_exclusion_view_and_durable_deletion(self):
        def excluded():
            with connection.cursor() as cursor:
                cursor.execute("SELECT * FROM web.analysis_excluded_users")
                self.assertEqual([c.name for c in cursor.description], ["event_user_id"])
                return {value for value, in cursor.fetchall()}

        account_ids = set()
        for flags in (None, {}, {"is_analytics_consented": True, "is_test_account": True},
                      {"is_analytics_consented": True, "deletion_requested_at": timezone.now()}):
            user = get_user_model().objects.create_user(username=token_urlsafe(10))
            if flags is not None:
                UserPrivacy.objects.create(user=user, **flags)
            account_ids.add(f"web-{user.pk}")
        self.assertEqual(excluded(), account_ids)
        pk = self.account.pk
        self.sign_in()
        with transaction.atomic():
            get_user_model().objects.filter(pk=pk).delete()
            self.assertTrue(DeletedUser.objects.filter(pk=pk).exists())
            transaction.set_rollback(True)
        self.assertFalse(DeletedUser.objects.filter(pk=pk).exists())
        self.assertEqual(excluded(), account_ids)
        with self.assertLogs("store.models", level="INFO") as logs, self.captureOnCommitCallbacks(execute=True):
            get_user_model().objects.filter(pk=pk).delete()
        self.assertEqual(logs.output, [f"INFO:store.models:account_deleted account_id={pk}"])
        self.assertFalse(LoginSession.objects.filter(user_id=pk).exists())
        self.assertTrue(DeletedUser.objects.filter(pk=pk, deleted_at__isnull=False).exists())
        self.assertEqual(excluded(), account_ids | {f"web-{pk}"})
        self.assertContains(self.client.get(self.home), 'data-auth-state="anon"')

    def test_purchase_without_analysis_is_idempotent_even_after_consent(self):
        store = _StatefulPurchaseRedis()
        guest = uuid4()
        payload = {"checkout_id": str(uuid4()), "raw_session_id": f"web-{self.browser}", "mode": "direct",
                   "cart_revision": None, "items": [{"product_id": "1004856", "event_id": f"web:{uuid4()}",
                                                     "sequence": 1, "quantity": 1}]}
        card = {"id": "1004856", "historical": True, "category_id": "1", "source_price": 10}
        self.enterContext(patch("store.purchase.cards_for_product_ids", return_value={"1004856": card}))
        producer = self.enterContext(patch("store.screen_events.behavior_producer"))
        for topic in (None, "rec_behavior_live"):
            result = publish_purchase(payload, None, guest, self.clock, topic, store, monotonic() + 20)
            self.assertEqual(json.loads(result.content)["code"], "purchase_completed")
        self.assertEqual(CartAction.objects.filter(cart_id=guest, action_type="purchase").count(), 1)
        producer.assert_not_called()
