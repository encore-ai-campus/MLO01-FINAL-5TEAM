"""Validate #430 public outputs and probe Kubernetes without exporting a token."""

import base64
import json
import re
import subprocess
import sys

INTERNAL = "https://kubernetes.default.svc.cluster.local"
STS = "sts.amazonaws.com"
SUBJECT = "system:serviceaccount:default:default"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def contract(ctx):
    patterns = {
        "account_id": r"[0-9]{12}",
        "bucket": r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]",
        "domain": r"d[a-z0-9]+\.cloudfront\.net",
        "distribution_id": r"[A-Z0-9]+",
    }
    for field, pattern in patterns.items():
        require(re.fullmatch(pattern, ctx[field]), "Invalid Terraform " + field)
    issuer = "https://" + ctx["domain"] + "/oidc"
    expected = {
        "issuer": issuer,
        "jwks_uri": issuer + "/keys.json",
        "jwks_key": "oidc/keys.json",
        "discovery_url": issuer + "/.well-known/openid-configuration",
        "discovery_key": "oidc/.well-known/openid-configuration",
        "region": "ap-northeast-2",
        "cache_seconds": 60,
        "distribution_arn": f"arn:aws:cloudfront::{ctx['account_id']}:distribution/{ctx['distribution_id']}",
    }
    require(all(ctx[key] == value for key, value in expected.items()), "Inconsistent #430 OIDC output")
    return expected | {field: ctx[field] for field in patterns}


def validate(ctx, docs):
    expected = dict(
        issuer=ctx["issuer"], jwks_uri=ctx["jwks_uri"],
        id_token_signing_alg_values_supported=["RS256"],
        response_types_supported=["id_token"], subject_types_supported=["public"],
    )
    require(set(docs) == {"jwks", "discovery"} and docs["discovery"] == expected,
            "Kubernetes discovery differs from the dedicated issuer")
    keys = docs["jwks"]["keys"]
    require(set(docs["jwks"]) == {"keys"} and isinstance(keys, list) and len(keys) == 1,
            "Expected only this cluster's active signer")
    key = keys[0]
    require(key == dict(alg="RS256", kty="RSA", use="sig", kid=key["kid"], n=key["n"], e="AQAB"),
            "Unexpected or non-public JWKS fields")
    require(re.fullmatch(r"[\w-]{43}", key["kid"], re.ASCII) and
            re.fullmatch(r"[\w-]{342,683}", key["n"], re.ASCII), "Invalid public RSA key")
    return docs


def kubectl(*args, body=None):
    cmd = ["kubectl", "--kubeconfig=/etc/kubernetes/admin.conf", "--request-timeout=20s", *args]
    result = subprocess.run(cmd, text=True, input=body, capture_output=True, timeout=30, check=True)
    return result.stdout.strip()


def review(token, audience=None):
    spec = {"token": token}
    if audience:
        spec["audiences"] = [audience]
    body = dict(kind="TokenReview", apiVersion="authentication.k8s.io/v1", spec=spec)
    result = kubectl("create", "--raw", "/apis/authentication.k8s.io/v1/tokenreviews",
                     "-f", "-", body=json.dumps(body))
    status = json.loads(result)["status"]
    if not status.get("authenticated"):
        return False
    require(status["user"]["username"] == SUBJECT, "Unexpected authenticated subject")
    return True


def check_access(internal, external):
    require(review(internal), "Default ServiceAccount token cannot authenticate to Kubernetes")
    require(review(external, STS), "STS token is not valid for its requested audience")
    require(not review(external), "Kubernetes must not accept an STS-only token")


def decode(part):
    return json.loads(base64.urlsafe_b64decode(part + "=="))


def check_signer(token, docs, audience):
    header, claims, _ = token.split(".")
    header = decode(header)
    require(header["alg"] == "RS256" and header["kid"] == docs["jwks"]["keys"][0]["kid"],
            "Active signing key does not match JWKS")
    payload = decode(claims)
    require(payload["iss"] == docs["discovery"]["issuer"] and payload["aud"] == [audience]
            and payload["sub"] == SUBJECT, "Unexpected token issuer, subject or audience")


def probe(ctx, endpoint):
    actual = kubectl("config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}")
    require(actual == "https://" + endpoint, "Wrong control plane kubeconfig")
    require(kubectl("get", "--raw", "/readyz") == "ok", "API is not ready")
    docs = validate(ctx, {
        "discovery": json.loads(kubectl("get", "--raw", "/.well-known/openid-configuration")),
        "jwks": json.loads(kubectl("get", "--raw", "/openid/v1/jwks")),
    })
    request = ["-n", "default", "create", "token", "default", "--duration=10m"]
    internal = kubectl(*request)
    external = kubectl(*request, "--audience=" + STS)
    check_signer(internal, docs, INTERNAL)
    check_signer(external, docs, STS)
    check_access(internal, external)
    return docs


if __name__ == "__main__":
    try:
        if sys.argv[1] == "contract":
            with open(sys.argv[2], encoding="utf-8") as source:
                print(json.dumps(contract(json.load(source)["oidc"]["value"])))
        else:
            print(json.dumps(probe(contract(json.load(sys.stdin)), sys.argv[2])))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit("OIDC check failed: " + (str(exc) if type(exc) is ValueError else type(exc).__name__))
