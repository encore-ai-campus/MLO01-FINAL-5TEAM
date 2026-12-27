"""Store only confirmed Discord delivery metadata in one namespaced ConfigMap."""

import json
import os
import ssl
from pathlib import Path
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class ConfigMap:
    root = Path("/var/run/secrets/kubernetes.io/serviceaccount")

    def __init__(self):
        host = os.environ["KUBERNETES_SERVICE_HOST"]
        port = os.environ["KUBERNETES_SERVICE_PORT"]
        self.url = (
            f"https://{host}:{port}/api/v1/namespaces/kube-system/"
            "configmaps/obs273-discord-state"
        )
        tls = ssl.create_default_context(cafile=str(self.root / "ca.crt"))
        self.http = build_opener(
            ProxyHandler({}), NoRedirect(), HTTPSHandler(context=tls)
        )

    def request(self, patch=None):
        token = (self.root / "token").read_text().strip()
        req = Request(self.url, headers={"Authorization": "Bearer " + token})
        if patch is not None:
            req.method = "PATCH"
            req.data = json.dumps(patch).encode()
            req.add_header("Content-Type", "application/merge-patch+json")
        with self.http.open(req, timeout=4) as response:
            return json.load(response)

    def read(self):
        obj = self.request()
        return obj["metadata"]["resourceVersion"], obj.get("data", {}).get(
            "state.json", "[]"
        )

    def write(self, version, value):
        result = self.request(
            {
                "metadata": {"resourceVersion": version},
                "data": {"state.json": value},
            }
        )
        if result["data"]["state.json"] != value:
            raise RuntimeError("failed to confirm state")
        return result["metadata"]["resourceVersion"]
