"""Publish only verified public documents, using the operator's AWS CLI on localhost."""

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener

from issuer import contract, require, validate


def aws(*args, missing_ok=False):
    cmd = ["aws", "--no-cli-pager", "--region", "ap-northeast-2", "--output", "json", *args]
    proc = subprocess.run(cmd, capture_output=True, timeout=60)
    if missing_ok and b"(NoSuchKey)" in proc.stderr and proc.returncode:
        return None
    require(proc.returncode == 0, f"AWS {args[1]} failed. Check permissions and conditional writes.")
    return json.loads(proc.stdout or b"{}")


def check_destination(ctx):
    caller = aws("sts", "get-caller-identity")
    require(caller["Account"] == ctx["account_id"], "AWS account mismatch")
    dist = aws("cloudfront", "get-distribution", "--id", ctx["distribution_id"])["Distribution"]
    config = dist["DistributionConfig"]
    require(dist["ARN"] == ctx["distribution_arn"] and dist["DomainName"] == ctx["domain"]
            and dist["Status"] == "Deployed" and config["Enabled"], "Check the dedicated distribution")
    origin, = config["Origins"]["Items"]
    require(origin["Id"] == "oidc" and origin["OriginAccessControlId"]
            and origin["DomainName"] == f"{ctx['bucket']}.s3.{ctx['region']}.amazonaws.com",
            "Unexpected OIDC origin or missing OAC")


class Store:
    def __init__(self, ctx, folder):
        self.ctx = ctx
        self.folder = Path(folder)

    def address(self, name):
        return ["--bucket", self.ctx["bucket"], "--key", self.ctx[name + "_key"],
                "--expected-bucket-owner", self.ctx["account_id"]]

    def read(self, name):
        path = self.folder / name
        meta = aws("s3api", "get-object", *self.address(name), str(path), missing_ok=True)
        if meta is None:
            return None, None
        require(meta["ContentType"] == "application/json" and meta["CacheControl"] == "public, max-age=60",
                "Unexpected existing object headers")
        return json.loads(path.read_bytes()), meta["ETag"]

    def create(self, name, value):
        path = self.folder / name
        path.write_text(json.dumps(value), encoding="utf-8")
        aws("s3api", "put-object", *self.address(name), "--body", str(path),
            "--if-none-match", "*", "--content-type", "application/json",
            "--cache-control", "public, max-age=60")

    def remove(self, name, etag):
        aws("s3api", "delete-object", *self.address(name), "--if-match", etag)


def reconcile(store, docs, action):
    current = {name: store.read(name) for name in ("jwks", "discovery")}
    for name, (data, etag) in current.items():
        require(etag is None or data == docs[name], "Conflicting OIDC object. Check the previous cluster.")
    if action == "withdraw":
        etag = current["jwks"][1]
        if etag is None:
            return False
        store.remove("jwks", etag)
        return True
    require(action == "publish", "Unsupported action")
    changed = False
    for name, (_, etag) in current.items():
        if etag is None:
            store.create(name, docs[name])
            changed = True
    return changed


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url):
    try:
        with build_opener(NoRedirect).open(url, timeout=10) as result:
            require(result.status == 200 and result.headers.get_content_type() == "application/json",
                    "Expected public JSON from the dedicated distribution")
            raw = result.read(262145)
            require(len(raw) <= 262144, "Oversized OIDC response")
            return json.loads(raw)
    except HTTPError as exc:
        if exc.code in (403, 404):
            return None
        raise


def visible(ctx, docs, action, read):
    keys = read(ctx["jwks_uri"])
    if action == "withdraw":
        return keys is None
    return keys == docs["jwks"] and read(ctx["discovery_url"]) == docs["discovery"]


def run(ctx, docs, action):
    require(action in ("verify", "publish", "withdraw"), "Unknown OIDC operation")
    validate(ctx, docs)
    changed = False
    if action != "verify":
        check_destination(ctx)
        with tempfile.TemporaryDirectory() as folder:
            store = Store(ctx, folder)
            changed = reconcile(store, docs, action)
            if action == "withdraw":
                require(store.read("jwks")[1] is None, "JWKS still present in S3")
    deadline = time.monotonic() + ctx["cache_seconds"] + 30
    while not visible(ctx, docs, action, fetch):
        require(time.monotonic() < deadline, "CloudFront verification failed. Check S3 and cache before retrying.")
        time.sleep(5)
    return changed


if __name__ == "__main__":
    try:
        data = json.load(sys.stdin)
        print("changed" if run(contract(data["ctx"]), data["docs"], sys.argv[1]) else "ok")
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit("OIDC publication failed: " + (str(exc) if type(exc) is ValueError else type(exc).__name__))
