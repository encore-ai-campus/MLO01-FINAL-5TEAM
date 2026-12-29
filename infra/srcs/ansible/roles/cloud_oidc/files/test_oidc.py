"""Offline contract and rollback checks. No AWS or cluster access."""

import base64
import json
import secrets
import unittest
from unittest.mock import Mock, call, patch


def example():
    account = "0" * 12
    domain = "d432example.cloudfront.net"
    issuer = "https://" + domain + "/oidc"
    return dict(
        issuer=issuer,
        domain=domain,
        region="ap-northeast-2",
        account_id=account,
        bucket="example-data",
        distribution_id="E432",
        distribution_arn=f"arn:aws:cloudfront::{account}:distribution/E432",
        cache_seconds=60,
        jwks_uri=issuer + "/keys.json",
        discovery_url=issuer + "/.well-known/openid-configuration",
        jwks_key="oidc/keys.json",
        discovery_key="oidc/.well-known/openid-configuration",
    )


def documents():
    ctx = example()
    return {
        "discovery": dict(
            issuer=ctx["issuer"], jwks_uri=ctx["jwks_uri"],
            id_token_signing_alg_values_supported=["RS256"],
            subject_types_supported=["public"], response_types_supported=["id_token"],
        ),
        "jwks": {"keys": [dict(kty="RSA", alg="RS256", use="sig", kid=secrets.token_urlsafe(32),
                                n=secrets.token_urlsafe(256), e="AQAB")]},
    }


class Issuer(unittest.TestCase):
    def test_terraform_contract(self):
        import issuer

        self.assertEqual(issuer.contract(example()), example())

    def test_reject_other_origin_or_object(self):
        import issuer

        for field in ("issuer", "domain", "jwks_uri", "discovery_url", "distribution_arn",
                      "account_id", "region", "bucket", "jwks_key", "discovery_key"):
            with self.subTest(field), self.assertRaises(ValueError):
                issuer.contract(example() | {field: "../other"})

    def test_discovery_must_be_exact(self):
        import issuer

        for field in ("issuer", "jwks_uri", "id_token_signing_alg_values_supported", "unexpected"):
            docs = documents()
            docs["discovery"][field] = "other"
            with self.subTest(field), self.assertRaises(ValueError):
                issuer.validate(example(), docs)

    def test_public_key_only(self):
        import issuer

        for field in ("d", "p", "q", "k", "oth", "unexpected", "use", "alg", "kty", "n", "e"):
            docs = documents()
            docs["jwks"]["keys"][0][field] = "!"
            with self.subTest(field), self.assertRaises(ValueError):
                issuer.validate(example(), docs)

    def test_no_old_signers(self):
        import issuer

        docs = documents()
        docs["jwks"]["keys"].extend(documents()["jwks"]["keys"])
        with self.assertRaises(ValueError):
            issuer.validate(example(), docs)

    def test_wrong_active_kid(self):
        import issuer

        header = {"alg": "RS256", "kid": secrets.token_urlsafe(32)}
        encoded = base64.urlsafe_b64encode(json.dumps(header).encode()).decode()
        with self.assertRaises(ValueError):
            issuer.check_signer(encoded + ".unused.unused", documents(), "sts.amazonaws.com")

    def test_api_must_reject_sts_audience(self):
        import issuer

        with patch.object(issuer, "review", return_value=True), self.assertRaises(ValueError):
            issuer.check_access("internal", "external")

    def test_token_review_sends_token_only_on_stdin(self):
        import issuer

        value = secrets.token_urlsafe(32)
        with patch.object(issuer, "kubectl", return_value='{"status":{"authenticated":false}}') as api:
            self.assertFalse(issuer.review(value))
        self.assertNotIn(value, str(api.call_args.args))
        self.assertEqual(json.loads(api.call_args.kwargs["body"])["spec"]["token"], value)

    def test_default_and_sts_audiences_are_checked_separately(self):
        import issuer

        with patch.object(issuer, "review", side_effect=[True, True, False]) as review:
            issuer.check_access("internal", "external")
        self.assertEqual(review.call_args_list, [
            call("internal"), call("external", "sts.amazonaws.com"), call("external")
        ])


class Publication(unittest.TestCase):
    def test_wrong_management_account_stops_before_publication(self):
        import publication

        with patch.object(publication, "aws", return_value={"Account": "other"}) as aws:
            with self.assertRaises(ValueError):
                publication.run(example(), documents(), "publish")
            aws.assert_called_once_with("sts", "get-caller-identity")

    def test_verify_never_uses_aws_credentials(self):
        import publication

        docs = documents()
        with patch.object(publication, "aws") as aws, patch.object(publication, "fetch") as fetch:
            fetch.side_effect = [docs["jwks"], docs["discovery"]]
            self.assertFalse(publication.run(example(), docs, "verify"))
            aws.assert_not_called()

    def test_only_create_missing_objects_in_order(self):
        import publication

        docs = documents()
        store = Mock()
        store.read.return_value = (None, None)
        self.assertTrue(publication.reconcile(store, docs, "publish"))
        self.assertEqual(store.create.call_args_list, [
            call("jwks", docs["jwks"]), call("discovery", docs["discovery"])
        ])
        store.remove.assert_not_called()

    def test_idempotent_when_already_current(self):
        import publication

        store = Mock()
        docs = documents()
        store.read.side_effect = lambda name: (docs[name], "etag")
        self.assertFalse(publication.reconcile(store, docs, "publish"))
        store.create.assert_not_called()
        store.remove.assert_not_called()

    def test_conflicts_block_all_writes(self):
        import publication

        for action in ("publish", "withdraw"):
            for name in ("jwks", "discovery"):
                store = Mock()
                store.read.side_effect = lambda key: ({"other": True}, "etag") if key == name else (None, None)
                with self.subTest(action=action, name=name), self.assertRaises(ValueError):
                    publication.reconcile(store, documents(), action)
                store.create.assert_not_called()
                store.remove.assert_not_called()

    def test_withdraw_only_matching_keys_using_etag(self):
        import publication

        store = Mock()
        docs = documents()
        store.read.side_effect = lambda key: (docs[key], "current")
        self.assertTrue(publication.reconcile(store, docs, "withdraw"))
        store.remove.assert_called_once_with("jwks", "current")
        store.create.assert_not_called()

    def test_cdn_must_serve_same_key_material(self):
        import publication

        docs = documents()
        stale = documents()
        stale["jwks"]["keys"][0]["kid"] = docs["jwks"]["keys"][0]["kid"]
        read = Mock(side_effect=lambda url: stale["jwks"] if url.endswith(".json") else docs["discovery"])
        self.assertFalse(publication.visible(example(), docs, "verify", read))

    def test_withdraw_requires_unavailable_jwks(self):
        import publication

        docs = documents()
        self.assertFalse(publication.visible(example(), docs, "withdraw", Mock(return_value=docs["jwks"])))
        self.assertTrue(publication.visible(example(), docs, "withdraw", Mock(return_value=None)))
