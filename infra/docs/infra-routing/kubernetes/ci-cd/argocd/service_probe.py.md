# 파드 응답 검사

| 항목 | 내용 |
|---|---|
| 경로 | [service_probe.py](../../../../../srcs/kubernetes/ci-cd/argocd/service_probe.py) |
| 시그니처 | `def payment_schema()` · `def legacy_payment_schema(connection)` · `def require(condition, code)` · `def request(port, path, payload=..., private=...)` · `def frontend()` · `def recommendation_products(result)` · `def check_recommendations(api, version)` · `def backend()` · `def backend.api(path, data=...)` · `def cart()` · `def conversion()` · `def airflow()` · `def mlflow()` |
| 파라미터 | `condition` · `code` · `port` · `path` · `payload` · `private` · `data` · `result` · `api` · `version` |
| 호출 | `check` · `json.dumps` · `print` · `sys.exit` · `type` · `ValueError` · `HTTPConnection` · `Path` · `conn.close` · `conn.getresponse` · `conn.request` · `require` · `response.read` · `str` · `uuid.uuid4` · `re.findall` · `request` · `any` · `api` · `body.get` · `dict` · `fixture.is_file` · `fixture.read_bytes` · `json.loads` · `re.fullmatch` · `CartAction.objects.filter` · `datetime.now` · `django.setup` · `os.environ.setdefault` · `redis_client` · `timedelta` · `all` · `float` · `len` · `re.search` · `yaml.safe_load` · `isinstance` · `int` · `ids.append` · `set` · `result.get` · `home.get` · `detail.get` · `recommendation_products` · `check_recommendations` |
| 기능 | 결제 쓰기 DB의 마이그레이션·권한·열을 확인한다. MLflow 상태와 실제 실험 ID가 있는 검색 결과를 확인한다. 서비스별 화면·모델·워커·스케줄러 응답을 검사한다. 워커의 작업 마무리 프로토콜 지원 여부도 확인한다. API 파드별로 신규 세션의 no_session 인기 상품과 상세의 현재 모델 이웃 추천을 함께 확인한다. 이웃이 없는 경우에만 다음 상품으로 넘어간다. |
