"""Probe the running CI image over loopback without binding a host port."""

from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import time
from uuid import uuid4


def request(method, path, *, body=None, headers=None):
    conn = HTTPConnection("127.0.0.1", 8000, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.headers, response.read()
    finally:
        conn.close()


def wait_for_api():
    deadline = time.monotonic() + 45
    last_error = None
    while time.monotonic() < deadline:
        try:
            status, headers, _ = request("GET", "/metrics")
            if status == 200 and "text/plain" in headers.get("Content-Type", ""):
                return
            last_error = RuntimeError(f"/metrics returned {status} with {headers.get('Content-Type')}")
        except (OSError, HTTPException) as error:
            last_error = error
        time.sleep(1)
    raise RuntimeError("The API did not serve Prometheus metrics on port 8000.") from last_error


def main():
    # Verify the published layer without opening live data or enabling the route.
    from importlib import import_module
    from importlib.util import find_spec
    from chat_route import router

    assert any(route.path == "/internal/chat" for route in router.routes)
    for package in ("onnxruntime", "tokenizers", "jsonschema", "httpx", "data08.name_vectors"):
        import_module(package)
    for module in ("libs.llm.evidence_check", "libs.llm.wording",
                   "resources323", "daily323", "session323", "shopping", "history323", "search323"):
        assert find_spec(module) is not None, module
    wait_for_api()
    print("GET /metrics → 200")

    request_id = str(uuid4())
    headers = {"Content-Type": "application/json", "X-Request-ID": request_id}
    endpoint = "/internal/recommendations"
    status, reply, _ = request("POST", endpoint, body=b"{}", headers=headers)
    assert status == 401 and reply.get("WWW-Authenticate") == "Bearer", (status, reply)
    print("POST /internal/recommendations without authorization → 401")

    token = Path("/run/secrets/recommendation_token").read_text(encoding="utf-8").strip()
    headers["Authorization"] = f"Bearer {token}"
    status, reply, body = request("POST", endpoint, body=b'{"limit": 2}', headers=headers)
    assert status == 200, (status, body)
    result = json.loads(body)
    assert reply.get("X-Request-ID") == result["request_id"] == request_id, result
    assert result["status"] == "fallback" and result["is_fallback"] is True, result
    # The isolated image has no model store, so it must serve its packaged fallback.
    assert result["fallback_reason"] == "bundle_unavailable", result
    assert 0 < len(result["recommendations"]) <= 2, result
    assert result["recommendations"] == [item["product_id"] for item in result["items"]], result
    print("POST /internal/recommendations with authorization → 200 with packaged fallback cards")

    for path in ("/internal/conversion-predictions", "/internal/screen/coupon"):
        status, _, body = request("POST", path, body=b"{}", headers=headers)
        assert status == 422, (path, status, body)
        print(f"POST {path} with an invalid body → 422")

    status, _, body = request("GET", "/metrics")
    assert status == 200 and b"rec_api_recommendations_total" in body, (status, body)
    print("GET /metrics → recommendation metrics recorded after the request")


if __name__ == "__main__":
    main()
