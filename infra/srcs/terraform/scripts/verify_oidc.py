"""Check the two public documents before establishing persistent IAM trust."""

import json
import os
import re
from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url):
    with build_opener(NoRedirect).open(url, timeout=10) as response:
        if response.status != 200 or response.headers.get_content_type() not in (
            "application/json",
            "application/jwk-set+json",
        ):
            raise ValueError("Expected public JSON over HTTPS")
        raw = response.read(262145)
        if len(raw) > 262144:
            raise ValueError("Document too large")
        return json.loads(raw)


def verify(ctx, binding, read=fetch):
    domain = ctx["domain"]
    issuer = f"https://{domain}/oidc"
    if (
        not re.fullmatch(r"d[a-z0-9]+\.cloudfront\.net", domain)
        or ctx["issuer"] != issuer
    ):
        raise ValueError("Invalid issuer")
    if not binding or any(
        not ctx.get(k) or binding.get(k) != ctx[k]
        for k in ("bucket", "distribution_arn")
    ):
        raise ValueError("Attach the dedicated OAC first")
    discovery = read(issuer + "/.well-known/openid-configuration")
    uri = issuer + "/keys.json"
    if (
        discovery["issuer"] != issuer
        or discovery["jwks_uri"] != uri
        or "RS256" not in discovery["id_token_signing_alg_values_supported"]
    ):
        raise ValueError("Discovery issuer, JWKS or signing algorithm mismatch")
    keys = read(uri)["keys"]
    if not isinstance(keys, list) or not 1 <= len(keys) <= 100:
        raise ValueError("Expected 1..100 public signing keys")
    seen = set()
    for k in keys:
        if (
            k["kty"] != "RSA"
            or k.get("use", "sig") != "sig"
            or k.get("alg", "RS256") != "RS256"
            or not k["kid"]
            or k["kid"] in seen
            or not k["n"]
            or not k["e"]
            or set(k).intersection({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})
        ):
            raise ValueError("Invalid public RSA key set")
        seen.add(k["kid"])


if __name__ == "__main__":
    try:
        verify(
            json.loads(os.environ["TF_VAR_oidc_context"]),
            json.loads(os.environ["OIDC_BINDING"]),
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SystemExit(
            "OIDC verification failed. Check the dedicated OAC, discovery and public RSA JWKS. "
            + type(exc).__name__
        ) from None
    print(
        "OIDC publication checks passed. Verify current cluster key IDs and run STS smoke tests with #432."
    )
