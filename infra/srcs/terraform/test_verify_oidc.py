import unittest

from scripts.verify_oidc import verify


class Documents(unittest.TestCase):
    def setUp(self):
        self.issuer = "https://d123.cloudfront.net/oidc"
        self.binding = {"bucket": "fixture", "distribution_arn": "fixture"}
        self.ctx = {
            **self.binding,
            "issuer": self.issuer,
            "domain": "d123.cloudfront.net",
        }
        self.discovery = {
            "issuer": self.issuer,
            "jwks_uri": self.issuer + "/keys.json",
            "id_token_signing_alg_values_supported": ["RS256"],
        }
        self.key = {"kid": "current", "kty": "RSA", "n": "fixture", "e": "AQAB"}

    def read(self, url):
        return {
            self.issuer + "/.well-known/openid-configuration": self.discovery,
            self.issuer + "/keys.json": {"keys": [self.key]},
        }[url]

    def test_valid(self):
        verify(self.ctx, self.binding, self.read)

    def test_other_distribution(self):
        with self.assertRaises(ValueError):
            verify(self.ctx, {}, self.read)

    def test_wrong_jwks(self):
        self.discovery["jwks_uri"] = "https://wrong.example.org"
        with self.assertRaises(ValueError):
            verify(self.ctx, self.binding, self.read)

    def test_reject_private(self):
        self.key["d"] = "fixture"
        with self.assertRaises(ValueError):
            verify(self.ctx, self.binding, self.read)
