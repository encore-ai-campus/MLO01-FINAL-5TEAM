"""Cloud token projection without calling Kubernetes, AWS or STS."""

import unittest


class TokenTests(unittest.TestCase):
    def test_sts_projection_is_separate_from_kubernetes_api_token(self):
        from scripts.web_identity import bind_pod

        account = {
            "role_arn": "arn:aws:iam::123456789012:role/mlo430-cloud-day-close",
            "service_account": "team5-day-close",
            "region": "ap-northeast-2",
            "audience": "sts.amazonaws.com",
            "token_file": "/var/run/secrets/aws/token",
        }
        spec = {
            "initContainers": [{"name": "prepare"}],
            "containers": [{"name": "job"}],
        }
        bind_pod(spec, account)
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(spec["serviceAccountName"], account["service_account"])
        source = spec["volumes"][0]["projected"]["sources"][0]["serviceAccountToken"]
        self.assertEqual(source["audience"], account["audience"])
        self.assertEqual(source["path"], "token")
        for container in spec["containers"] + spec["initContainers"]:
            env = {v["name"]: v["value"] for v in container["env"]}
            self.assertEqual(env["AWS_ROLE_ARN"], account["role_arn"])
            self.assertEqual(env["AWS_WEB_IDENTITY_TOKEN_FILE"], account["token_file"])
            self.assertEqual(env["AWS_EC2_METADATA_DISABLED"], "true")
            self.assertTrue(container["volumeMounts"][0]["readOnly"])
