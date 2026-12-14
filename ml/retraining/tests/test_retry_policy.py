"""Use only local exceptions and fixtures. The shared DAG owns retry timing."""
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import PERMISSION_DENIED
from mlflow.utils.rest_utils import MlflowHostCreds, http_request
import psycopg
from requests.exceptions import ConnectTimeout, HTTPError, ReadTimeout, SSLError
from urllib3.exceptions import ConnectTimeoutError, MaxRetryError, ReadTimeoutError

from ml.retraining.retry_policy import (
    RetryableRelationError, load_verified_export, run_registration_task, run_relation_task,
    transient_relation_error,
)


class Stop(Exception):
    pass


class RetryPolicyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules, {"airflow.sdk.exceptions": SimpleNamespace(AirflowFailException=Stop)}))
        self.worker = Mock()

    def test_only_connection_failures_are_retried(self):
        e = psycopg.errors
        for phase, error, broken, expected in (
            ("connect", e.ConnectionTimeout(), False, True),
            ("load", e.ConnectionFailure(), True, True),
            ("commit", e.TransactionResolutionUnknown(), True, True),
            ("load", e.QueryCanceled(), True, False),
            ("load", e.InsufficientPrivilege(), True, False),
            ("load", e.ProtocolViolation(), True, False),
            ("load", e.SyntaxError(), True, False),
            ("connect", e.InvalidPassword(), False, False),
            ("load", psycopg.OperationalError("the connection is lost"), False, False),
            ("load", psycopg.OperationalError("the connection is closed"), True, False),
            ("quality", e.ConnectionFailure(), True, False),
        ):
            with self.subTest(phase=phase, error=error):
                self.assertIs(transient_relation_error(phase, error, broken), expected)

    def test_admin_shutdown_retries_relation_only_without_masking_bad_credentials(self):
        shutdown = psycopg.errors.AdminShutdown()
        self.assertEqual(shutdown.sqlstate, "57P01")
        for phase in ("connect", "load", "commit"):
            self.assertTrue(transient_relation_error(phase, shutdown, True))
        self.assertFalse(transient_relation_error("quality", shutdown, True))
        auth = psycopg.errors.InvalidPassword()
        self.assertEqual(auth.sqlstate, "28P01")
        self.assertFalse(transient_relation_error("connect", auth, False))
        shutdown.__context__ = auth
        self.assertFalse(transient_relation_error("load", shutdown, True))

    def test_last_timeout_must_not_hide_an_earlier_authentication_failure(self):
        # psycopg 3.3 raises the type of the last failed address for the whole group.
        timeout = "connection timeout expired"
        for first, expected in (("password authentication failed", False), ("unknown", False), (timeout, True)):
            with self.subTest(first=first):
                error = psycopg.errors.ConnectionTimeout(
                    f"{timeout}\nMultiple connection attempts failed. All failures were:\n"
                    f"- host: 'a', port: None, hostaddr: None: {first}\n"
                    f"- host: 'b', port: None, hostaddr: None: {timeout}")
                self.assertIs(transient_relation_error("connect", error, False), expected)

    def test_explicit_disconnect_cannot_hide_a_permission_failure(self):
        try:
            raise psycopg.errors.InsufficientPrivilege()
        except psycopg.errors.InsufficientPrivilege:
            try:
                raise psycopg.OperationalError("the connection is lost") from psycopg.errors.ConnectionFailure()
            except psycopg.OperationalError as error:
                self.assertFalse(transient_relation_error("load", error, True))
        cause = psycopg.errors.ConnectionFailure()
        loss = psycopg.OperationalError("the connection is lost")
        loss.__cause__ = loss.__context__ = cause
        self.assertTrue(transient_relation_error("commit", loss, True))

    def test_secondary_disconnect_does_not_hide_validation_or_sql_error(self):
        error = psycopg.OperationalError("the connection is lost")
        error.__context__ = psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly")
        self.assertTrue(transient_relation_error("load", error, True))
        for primary in (ValueError("checksum mismatch"), psycopg.errors.InvalidPassword(), error):
            error.__context__ = primary
            self.assertFalse(transient_relation_error("load", error, True))

    @patch.dict(os.environ, {"REC_POSTGRES_DSN": "local-test-only"})
    def test_transient_worker_failure_reaches_scheduler_once(self):
        with patch("psycopg.connect", side_effect=psycopg.errors.ConnectionTimeout()) as connect:
            self.worker.build_relations.side_effect = lambda *_: load_verified_export("unused")
            with self.assertRaises(RetryableRelationError):
                run_relation_task(self.worker, {}, {})
            connect.assert_called_once()
        self.worker.build_relations.side_effect = ValueError("bad input")
        with self.assertRaises(Stop):
            run_relation_task(self.worker, {}, {})

    def test_registration_retries_transient_failures_only(self):
        for code, expected in (("AccessDenied", Stop), ("InvalidAccessKeyId", Stop),
                               ("RequestTimeout", ClientError), ("SlowDown", ClientError)):
            with self.subTest(code=code):
                self.worker.register_candidate.side_effect = ClientError({"Error": {"Code": code}}, "PutObject")
                with self.assertRaises(expected):
                    run_registration_task(self.worker, {}, "candidate")
        self.worker.register_candidate.side_effect = ValueError("checksum mismatch")
        with self.assertRaises(Stop):
            run_registration_task(self.worker, {}, "candidate")

    def test_registration_retries_only_a_single_postgres_connect_timeout(self):
        from ml.trial_registry import candidate_lock

        def register(*_):
            with candidate_lock("fixture", "rec_recommendation", "trial"):
                self.fail("Unexpected lock acquisition")

        self.worker.register_candidate.side_effect = register
        with patch.dict(os.environ, {"REC_POSTGRES_DSN": "fixture"}), patch(
                "psycopg.connect", side_effect=psycopg.errors.ConnectionTimeout("private-host")) as connect:
            with self.assertRaisesRegex(RuntimeError, "Registration timeout") as outcome:
                run_registration_task(self.worker, {}, "candidate")
            connect.assert_called_once()
            self.assertNotIn("private-host", str(outcome.exception))
        mixed = psycopg.errors.ConnectionTimeout(
            "connection timeout expired\nMultiple connection attempts failed. All failures were:\n"
            "- host: 'a', port: None, hostaddr: None: password authentication failed\n"
            "- host: 'b', port: None, hostaddr: None: connection timeout expired")
        secondary = psycopg.errors.ConnectionTimeout()
        secondary.__context__ = ValueError("invalid input")
        for error in (mixed, secondary, psycopg.errors.QueryCanceled(), psycopg.errors.InvalidPassword(),
                      psycopg.errors.InsufficientPrivilege(), psycopg.OperationalError("connection timeout expired")):
            with self.subTest(error=error), self.assertRaises(Stop):
                self.worker.register_candidate.side_effect = error
                run_registration_task(self.worker, {}, "candidate")

    def test_registration_transport_checks_the_whole_chain(self):
        from botocore.exceptions import ReadTimeoutError as StorageTimeout

        for inner, expected in ((ReadTimeoutError(None, "/fixture", "timeout"), StorageTimeout),
                                (ValueError("bad data"), Stop), (PermissionError(), Stop)):
            outer = StorageTimeout(endpoint_url="https://fixture.invalid")
            outer.__context__ = inner
            self.worker.register_candidate.side_effect = outer
            with self.subTest(inner=type(inner)), self.assertRaises(expected):
                run_registration_task(self.worker, {}, "candidate")
        outer = TimeoutError()
        outer.__cause__ = outer
        self.worker.register_candidate.side_effect = outer
        with self.assertRaises(Stop):
            run_registration_task(self.worker, {}, "candidate")

    def test_mlflow_http_timeout_is_retryable_without_logging_the_endpoint(self):
        def register(*_):
            http_request(MlflowHostCreds(host="https://private.invalid"), "/fixture", "GET")

        connection = ConnectTimeoutError()
        exhausted = MaxRetryError(None, "/fixture", reason=connection)
        exhausted.__cause__ = connection
        connect, read = ConnectTimeout(), ReadTimeout()
        connect.__context__ = exhausted
        read.__context__ = ReadTimeoutError(None, "/fixture", "fixture")
        read.__context__.__cause__ = TimeoutError()
        self.worker.register_candidate.side_effect = register
        for error in (ConnectTimeout(), ReadTimeout(), connect, read):
            with self.subTest(error=type(error)), patch(
                    "mlflow.utils.rest_utils._get_http_response_with_retries", side_effect=error) as transport:
                with self.assertRaisesRegex(RuntimeError, "Registration timeout") as outcome:
                    run_registration_task(self.worker, {}, "candidate")
                transport.assert_called_once()
                self.assertNotIn("private.invalid", str(outcome.exception))

    def test_mlflow_registration_rejects_ambiguous_or_permanent_errors(self):
        secondary = ReadTimeout()
        secondary.__context__ = ValueError("quality check failed")
        unresolved = ConnectTimeout()
        unresolved.__context__ = MaxRetryError(None, "/fixture", reason=SSLError())
        circular = ReadTimeout()
        circular.__context__ = circular
        for code, cause in ((PERMISSION_DENIED, ReadTimeout()), (None, None), (None, HTTPError()),
                            (None, SSLError()), (None, secondary), (None, TimeoutError()),
                            (None, unresolved), (None, circular),
                            (None, ReadTimeout(response=Mock(status_code=403)))):
            error = MlflowException("connection timeout expired", **({"error_code": code} if code else {}))
            error.__cause__ = cause
            with self.subTest(cause=cause, code=code), self.assertRaises(Stop):
                self.worker.register_candidate.side_effect = error
                run_registration_task(self.worker, {}, "candidate")
