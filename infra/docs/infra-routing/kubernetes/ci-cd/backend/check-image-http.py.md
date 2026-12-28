# kubernetes/ci-cd/backend/check-image-http.py

| 항목 | 내용 |
|---|---|
| 경로 | [check-image-http.py](../../../../../srcs/kubernetes/ci-cd/backend/check-image-http.py) |
| 시그니처 | `def request(method, path, *, body=..., headers=...)` · `def wait_for_api()` · `def main()` |
| 파라미터 | `method` · `path` · `body` · `headers` |
| 호출 | `main` · `HTTPConnection` · `conn.close` · `conn.getresponse` · `conn.request` · `response.read` · `RuntimeError` · `headers.get` · `request` · `time.monotonic` · `time.sleep` · `Path` · `json.loads` · `len` · `print` · `reply.get` · `str` · `uuid4` · `wait_for_api` |
| 기능 | Probe the running CI image over loopback without binding a host port. |
