# 파드 응답 검사

| 항목 | 내용 |
|---|---|
| 경로 | [service_probe.py](../../../../../srcs/kubernetes/ci-cd/argocd/service_probe.py) |
| 시그니처 | `def require(condition, code)` · `def request(port, path, payload=..., private=...)` · `def frontend()` · `def backend()` · `def backend.api(path, data=...)` · `def cart()` · `def conversion()` · `def airflow()` · `def mlflow()` |
| 파라미터 | `condition` · `code` · `port` · `path` · `payload` · `private` · `data` |
| 호출 | `check` · `json.dumps` · `print` · `sys.exit` · `type` · `ValueError` · `HTTPConnection` · `Path` · `conn.close` · `conn.getresponse` · `conn.request` · `require` · `response.read` · `str` · `uuid.uuid4` · `re.findall` · `request` · `any` · `api` · `body.get` · `dict` · `fixture.is_file` · `fixture.read_bytes` · `json.loads` · `re.fullmatch` · `CartAction.objects.filter` · `datetime.now` · `django.setup` · `os.environ.setdefault` · `redis_client` · `timedelta` · `all` · `float` · `len` · `re.search` · `yaml.safe_load` · `isinstance` |
| 기능 | 서비스별 화면·모델·워커·스케줄러 응답을 검사한다. 워커의 작업 마무리 프로토콜 지원 여부도 확인한다. |
