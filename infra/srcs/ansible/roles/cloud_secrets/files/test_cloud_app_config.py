"""Cloud Secret contracts and write boundaries without a real kubeconfig."""

import base64
import json
import secrets
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit


def sample():
    passwords = {name: secrets.token_urlsafe() + "/:@%+?# 한" for name in
                 ("rec_web", "rec_api", "rec_writer", "airflow_svc", "mlflow")}
    app = {name: secrets.token_urlsafe() for name in (
        "dockerhub_username", "dockerhub_read_token", "django_secret_key", "recommendation_token",
        "airflow_jwt_secret", "airflow_api_secret_key", "airflow_admin_password", "grafana_admin_password")}
    app["airflow_fernet_key"] = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    return dict(hosts=["192.0.2.1", "192.0.2.2", "192.0.2.3"], port=5010, db=passwords, app=app,
                redis_host="192.0.2.1", redis_port=6380, redis_password=secrets.token_urlsafe() + ":/ @#",
                kafka_hosts=["192.0.2.11", "192.0.2.12", "192.0.2.13"])


def decode(obj):
    return {key: base64.b64decode(value).decode() for key, value in obj["data"].items()}


class CloudSecretTest(unittest.TestCase):
    def setUp(self):
        import cloud_app_config as db
        self.db = db
        self.config = sample()
        self.hosts = self.config["hosts"]
        self.password = self.config["db"]["rec_writer"]
        self.batch = db.manifests(self.config)
        self.by_name = {obj["metadata"]["name"]: obj for obj in self.batch}
        self.secret = self.by_name["airflow-model-db"]

    def test_only_approved_objects_and_keys(self):
        expected_keys = {
            "team5-dockerhub": {".dockerconfigjson"},
            "frontend-env": {
                "DJANGO_SECRET_KEY", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER",
                "POSTGRES_PASSWORD", "POSTGRES_DB", "POSTGRES_TARGET_SESSION_ATTRS",
                "REDIS_URL", "KAFKA_BOOTSTRAP_SERVERS",
            },
            "backend-env": {
                "REC_FEATURE_REDIS_URL", "KAFKA_BOOTSTRAP_SERVERS", "REC_CURRENT_KEY",
                "REC_RELATION_DSN", "CONVERSION_DATABASE_DSN",
            },
            "recommendation-token": {"recommendation_token"},
            "mlflow-env": {"MLFLOW_BACKEND_STORE_URI"},
            "airflow-metadata": {
                "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN", "AIRFLOW__CORE__FERNET_KEY",
                "AIRFLOW__API_AUTH__JWT_SECRET", "AIRFLOW__API__SECRET_KEY",
            },
            "airflow-login": {"passwords.json"},
            "airflow-model-db": {"REC_POSTGRES_DSN"},
            "grafana-admin": {"admin-password"},
        }
        self.assertEqual(len(self.batch), len(expected_keys))
        self.assertEqual(self.by_name.keys(), expected_keys.keys())
        for name, obj in self.by_name.items():
            namespace = "kube-system" if name == "grafana-admin" else "default"
            kind = "kubernetes.io/dockerconfigjson" if name == "team5-dockerhub" else "Opaque"
            self.assertEqual((obj["metadata"]["namespace"], obj["type"]), (namespace, kind))
            self.assertSetEqual(set(obj["data"]), expected_keys[name], name)

    def test_web_and_backend_use_their_own_accounts(self):
        front = decode(self.by_name["frontend-env"])
        self.assertEqual(front["POSTGRES_HOST"], ",".join(self.hosts))
        self.assertEqual((front["POSTGRES_USER"], front["POSTGRES_DB"]), ("rec_web", "team5_shop"))
        self.assertEqual((front["POSTGRES_PORT"], front["POSTGRES_TARGET_SESSION_ATTRS"]), ("5010", "read-write"))
        self.assertTrue(front["POSTGRES_PASSWORD"] == self.config["db"]["rec_web"])
        api = decode(self.by_name["backend-env"])
        self.assertEqual(api["REC_CURRENT_KEY"], "models/retraining/rec_model/current.json")
        for key in ("CONVERSION_DATABASE_DSN", "REC_RELATION_DSN"):
            uri = urlsplit(api[key])
            self.assertEqual((uri.username, uri.path), ("rec_api", "/team5_shop"))
            self.assertTrue(unquote(uri.password) == self.config["db"]["rec_api"])
            self.assertEqual(uri.netloc.split("@")[1], ",".join(h + ":5010" for h in self.hosts))

    def test_single_redis_and_three_kafka_addresses(self):
        front, api = (decode(self.by_name[n]) for n in ("frontend-env", "backend-env"))
        self.assertTrue(front["REDIS_URL"] == api["REC_FEATURE_REDIS_URL"])
        uri = urlsplit(front["REDIS_URL"])
        self.assertEqual((uri.hostname, uri.port, uri.path), (self.hosts[0], 6380, "/0"))
        self.assertTrue(unquote(uri.password) == self.config["redis_password"])
        for item in (front, api):
            self.assertEqual(item["KAFKA_BOOTSTRAP_SERVERS"], ",".join(h + ":9092" for h in self.config["kafka_hosts"]))

    def test_sqlalchemy_uses_driver_and_repeated_write_hosts(self):
        for name, field, driver, user, db in (
            ("airflow-metadata", "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN", "psycopg2", "airflow_svc", "airflow"),
            ("mlflow-env", "MLFLOW_BACKEND_STORE_URI", "psycopg", "mlflow", "mlflow"),
        ):
            uri = urlsplit(decode(self.by_name[name])[field])
            self.assertEqual((uri.scheme, uri.username, uri.path), ("postgresql+" + driver, user, "/" + db))
            self.assertTrue(unquote(uri.password) == self.config["db"][user])
            self.assertEqual(parse_qs(uri.query), {"host": [h + ":5010" for h in self.hosts],
                                                   "target_session_attrs": ["read-write"]})

    def test_registry_and_admin_formats(self):
        app = self.config["app"]
        registry = json.loads(decode(self.by_name["team5-dockerhub"])[".dockerconfigjson"])
        auth = registry["auths"]["https://index.docker.io/v1/"]["auth"]
        self.assertTrue(base64.b64decode(auth).decode() == app["dockerhub_username"] + ":" + app["dockerhub_read_token"])
        admin = json.loads(decode(self.by_name["airflow-login"])["passwords.json"])
        self.assertTrue(admin == {"admin": app["airflow_admin_password"]})
        self.assertTrue(decode(self.by_name["grafana-admin"])["admin-password"] == app["grafana_admin_password"])
        self.assertTrue(decode(self.by_name["recommendation-token"])["recommendation_token"] == app["recommendation_token"])

    def test_invalid_credentials_fail_before_kubectl(self):
        for group, key, bad in (("app", "airflow_fernet_key", "invalid"), ("db", "rec_web", " "),
                                ("app", "recommendation_token", "한글"), ("app", "dockerhub_username", ":"),
                                ("app", "airflow_api_secret_key", self.config["app"]["airflow_jwt_secret"])):
            with patch.dict(self.config[group], {key: bad}), self.assertRaises(ValueError):
                self.db.manifests(self.config)

    def test_late_foreign_secret_blocks_all_writes(self):
        results = [None] * (len(self.batch) - 1) + [dict(self.batch[-1], metadata={})]
        with patch.object(self.db, "kubectl", side_effect=results) as kube:
            with self.assertRaises(ValueError):
                self.db.reconcile("apply", self.batch)
            self.assertTrue(all(call.args[0] == "get" for call in kube.call_args_list))

    def test_dsn_uses_only_writer_and_all_inventory_write_endpoints(self):
        self.assertEqual(self.secret["metadata"]["name"], "airflow-model-db")
        self.assertEqual(self.secret["metadata"]["namespace"], "default")
        self.assertEqual(self.secret["type"], "Opaque")
        self.assertEqual(list(self.secret["data"]), ["REC_POSTGRES_DSN"])
        uri = urlsplit(base64.b64decode(self.secret["data"]["REC_POSTGRES_DSN"]).decode())
        self.assertEqual(uri.username, "rec_writer")
        self.assertTrue(unquote(uri.password) == self.password)
        self.assertEqual(uri.netloc.split("@")[1], ",".join(h + ":5010" for h in self.hosts))
        self.assertEqual((uri.path, uri.query), ("/team5_shop", "target_session_attrs=read-write"))

    def test_create_via_stdin_and_read_back(self):
        with patch.object(self.db.subprocess, "run") as run:
            empty = CompletedProcess([], 0, stdout="")
            run.side_effect = [empty, empty, CompletedProcess([], 0, stdout=json.dumps(self.secret))]
            self.assertEqual(self.db.reconcile("apply", [self.secret]), "changed")
            write = run.call_args_list[1]
            self.assertIn("create", write.args[0])
            self.assertEqual(json.loads(write.kwargs["input"]), self.secret)
            self.assertNotIn(self.secret["data"]["REC_POSTGRES_DSN"], str(write.args[0]))

    def test_same_secret_does_not_write(self):
        with patch.object(self.db, "kubectl", return_value=self.secret) as kube:
            self.assertEqual(self.db.reconcile("apply", [self.secret]), "unchanged")
            self.assertEqual(kube.call_count, 1)

    def test_reject_foreign_owner_and_extra_keys(self):
        for foreign in (dict(self.secret, metadata={}),
                        dict(self.secret, data={**self.secret["data"], "other": ""})):
            with patch.object(self.db, "kubectl", return_value=foreign) as kube:
                with self.assertRaises(ValueError):
                    self.db.reconcile("apply", [self.secret])
                self.assertEqual(kube.call_count, 1)

    def test_verify_detects_drift_without_writing(self):
        changed = dict(self.secret, data={"REC_POSTGRES_DSN": ""})
        with patch.object(self.db, "kubectl", return_value=changed) as kube:
            with self.assertRaises(ValueError):
                self.db.reconcile("verify", [self.secret])
            self.assertEqual(kube.call_count, 1)

    def test_missing_preflight_does_not_create(self):
        with patch.object(self.db, "kubectl", return_value=None) as kube:
            self.assertEqual(self.db.reconcile("preflight", [self.secret]), "pending")
            self.assertEqual(kube.call_count, 1)

    def test_no_replace_of_immutable_secret(self):
        old = dict(self.secret, data={"REC_POSTGRES_DSN": ""})
        with patch.object(self.db, "kubectl", return_value=dict(old, immutable=True)) as kube:
            with self.assertRaises(ValueError):
                self.db.reconcile("apply", [self.secret])
            self.assertEqual(kube.call_count, 1)

    def test_update_requires_observed_resource_version(self):
        old = dict(self.secret, data={"REC_POSTGRES_DSN": ""})
        old["metadata"]["resourceVersion"] = "42"
        with patch.object(self.db, "kubectl", side_effect=[old, None, self.secret]) as kube:
            self.assertEqual(self.db.reconcile("apply", [self.secret]), "changed")
            write = kube.call_args_list[1].args
            self.assertEqual(write[0], "replace")
            self.assertEqual(write[1]["metadata"]["resourceVersion"], "42")

    def test_failed_readback_is_not_success(self):
        with patch.object(self.db, "kubectl", side_effect=[None, None, None]):
            with self.assertRaises(ValueError):
                self.db.reconcile("apply", [self.secret])


if __name__ == "__main__":
    unittest.main()
