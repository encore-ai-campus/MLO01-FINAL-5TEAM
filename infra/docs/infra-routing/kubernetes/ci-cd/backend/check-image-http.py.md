# kubernetes/ci-cd/backend/check-image-http.py

| 항목 | 내용 |
|---|---|
| 경로 | [check-image-http.py](../../../../../srcs/kubernetes/ci-cd/backend/check-image-http.py) |
| 시그니처 | `def request(method, path, *, body=None, headers=None)` · `def wait_for_api()` · `def main()` |
| 파라미터 | `method` · `path` · `body` · `headers` |
| 호출 | `HTTPConnection` · `Path` · `RuntimeError` · `any` · <code>conn.close</code> · <code>conn.getresponse</code> · <code>conn.request</code> · `find_spec` · `import_module` · <code>headers.get</code> · <code>json.loads</code> · `len` · `main` · `print` · <code>reply.get</code> · `request` · <code>response.read</code> · `str` · <code>time.monotonic</code> · <code>time.sleep</code> · `uuid4` · `wait_for_api` |
| 기능 | 실제 자료를 열지 않고 챗봇 라우터와 라이브러리 경로를 확인하고 ONNX Runtime, 토크나이저와 인코더 모듈을 불러온다. Probe the running CI image over loopback without binding a host port. |
