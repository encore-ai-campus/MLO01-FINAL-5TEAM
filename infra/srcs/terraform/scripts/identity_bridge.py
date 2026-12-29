"""Read public Cloud identity outputs under the caller's local state lock."""

import json
import re

from scripts.local_state import active, ensure_account, state_file

REGION = "ap-northeast-2"
SPARK = frozenset({"delta-loader", "spark-decision", "live-decision"})
CSI = "ebs-csi-controller"
SERVICES = SPARK | {
    CSI,
    "feedback-loader",
    "redis-rebuild",
    "day-close",
    "quality-read",
    "training-register",
    "model-promote",
    "mlflow-artifact",
    "backend-read",
}
PUBLIC_OUTPUTS = {
    "identity": ("binding", "provider_arn", "service_accounts"),
    "oidc": ("oidc",),
    "storage": ("data_bucket", "oidc_binding"),
}
SCOPE_DEFAULTS = {
    "feedback_run": "feedback-bronze-1216",
    "feedback_checkpoint": "feedback-6ac79500",
    "serving": {},
    "fallback_versions": [],
}
COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}")
POPULARITY = re.compile(r"pop-[0-9]{8}T000000Z-r[1-9][0-9]*")
INVALID = (KeyError, TypeError, ValueError, AttributeError, OSError)


def _require(valid, message):
    if not valid:
        raise SystemExit(message)


def _issuer(account, bucket, outputs):
    oidc = outputs["oidc"]["oidc"]
    storage = outputs["storage"]
    domain = oidc["domain"]
    _require(
        re.fullmatch(r"[0-9]{12}", account)
        and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket),
        "Invalid Cloud account or bucket",
    )
    _require(
        re.fullmatch(r"d[a-z0-9]+\.cloudfront\.net", domain), "Invalid issuer domain"
    )
    issuer = f"https://{domain}/oidc"
    context = {
        "account_id": account,
        "bucket": bucket,
        "region": REGION,
        "issuer": issuer,
    }
    iam = outputs["identity"]
    for source in (oidc, iam["binding"]):
        _require(
            all(source[k] == v for k, v in context.items()),
            "Issuer and IAM binding do not match Cloud",
        )
    provider = f"arn:aws:iam::{account}:oidc-provider/{domain}/oidc"
    _require(iam["provider_arn"] == provider, "Mismatched IAM OIDC Provider")
    distribution = oidc["distribution_id"]
    arn = f"arn:aws:cloudfront::{account}:distribution/{distribution}"
    _require(
        re.fullmatch(r"[A-Z0-9]+", distribution)
        and oidc["distribution_arn"] == arn
        and storage["data_bucket"] == bucket
        and storage["oidc_binding"] == {"bucket": bucket, "distribution_arn": arn},
        "Mismatched dedicated OAC binding",
    )
    return issuer


def _check_accounts(accounts, account, issuer):
    _require(
        isinstance(accounts, dict) and accounts and accounts.keys() <= SERVICES,
        "Invalid service selection",
    )
    for key, sa in accounts.items():
        # These names are the namespace and subject suffixes used by the IAM trust policy.
        expected = {
            "region": REGION,
            "issuer": issuer,
            "role_arn": f"arn:aws:iam::{account}:role/mlo430-cloud-{key}",
            "namespace": "kube-system" if key == CSI else "default",
            "service_account": "ebs-csi-controller-sa"
            if key == CSI
            else f"team5-{key}",
            "executor_service_account": f"team5-{key}-executor"
            if key in SPARK
            else None,
            "audience": "sts.amazonaws.com",
            "token_file": "/var/run/secrets/aws/token",
        }
        _require(sa == expected, "Invalid service identity. Review the identity stack.")


def _check_scope(scope, accounts):
    _require(
        isinstance(scope, dict)
        and scope.keys() == SCOPE_DEFAULTS.keys() | {"run", "trial"},
        "Incomplete identity scope",
    )
    for field in ("run", "trial", "feedback_run", "feedback_checkpoint"):
        _require(COMPONENT.fullmatch(scope[field]), "Invalid identity scope ID")
    _require(scope["run"] not in ("base", "current"), "Reserved run ID")
    serving = scope["serving"]
    _require(
        isinstance(serving, dict)
        and serving.keys() <= {"rec_model", "conversion_model"},
        "Invalid model scope",
    )
    for versions in serving.values():
        _require(isinstance(versions, list) and versions, "Empty model selection")
        for item in versions:
            _require(
                item.keys() == {"trial", "version"}
                and all(COMPONENT.fullmatch(v) for v in item.values()),
                "Invalid serving version",
            )
    fallback = scope["fallback_versions"]
    _require(
        isinstance(fallback, list) and all(POPULARITY.fullmatch(v) for v in fallback),
        "Invalid popularity scope",
    )
    _require(
        "backend-read" not in accounts or serving or fallback,
        "Backend has no approved versions",
    )


def _requested(cfg, accounts, scope):
    services = cfg.get("TF_VAR_identity_services")
    if services:
        names = json.loads(services)
        _require(
            isinstance(names, list) and set(names) == accounts.keys(),
            "Service selection changed. Review identity.",
        )
    requested = cfg.get("TF_VAR_identity_scope")
    if not requested:
        return
    fields = json.loads(requested)
    _require(
        isinstance(fields, dict) and fields and fields.keys() <= scope.keys(),
        "Invalid requested IAM scope",
    )
    for key, value in fields.items():
        if value is None:
            value = SCOPE_DEFAULTS[key]
        if key == "fallback_versions":
            same = isinstance(value, list) and set(value) == set(scope[key])
        else:
            same = value == scope[key]
        _require(same, "Approved IAM scope changed. Review identity.")


def validate_binding(account, bucket, cfg, outputs):
    """Validate Trial.outputs, returning only approved accounts and the applied scope."""
    try:
        issuer = _issuer(account, bucket, outputs)
        accounts = outputs["identity"]["service_accounts"]
        scope = outputs["identity"]["binding"]["scope"]
        _check_accounts(accounts, account, issuer)
        _check_scope(scope, accounts)
        _requested(cfg, accounts, scope)
    except INVALID:
        raise SystemExit(
            "Malformed public identity outputs or requested configuration"
        ) from None
    return accounts, scope


def _read_public(stack, keys):
    _require(active(stack), f"Missing managed {stack} state")
    outputs = json.loads(state_file(stack).read_bytes())["outputs"]
    public = {}
    for key in keys:
        item = outputs[key]
        _require(
            item.get("sensitive", False) is False, f"Refusing sensitive {stack} output"
        )
        public[key] = item["value"]
    return public


def load_binding(account, bucket, cfg):
    """An absent or destroyed identity means preview only. Never downgrade a partial deployment."""
    try:
        if not active("identity"):
            return None
        ensure_account(account)
        outputs = {
            stack: _read_public(stack, keys) for stack, keys in PUBLIC_OUTPUTS.items()
        }
    except INVALID:
        raise SystemExit("Cannot read public local identity outputs") from None
    return validate_binding(account, bucket, cfg, outputs)
