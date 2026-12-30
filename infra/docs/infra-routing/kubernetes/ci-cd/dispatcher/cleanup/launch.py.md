# 정리 가능 여부 확인

| 항목 | 내용 |
|---|---|
| 경로 | [launch.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/cleanup/launch.py) |
| 시그니처 | `def api(method, path, payload=None)` · `def busy(pods)` · `def protected(root)` · `def launch(now, root=Path('/ledger'))` |
| 파라미터 | now, root, pods, method, path, payload |
| 호출 | api, busy, protected, launch, HTTPSConnection |
| 기능 | CI 실행 여부를 두 번 확인하고 보호할 digest를 지정해 날짜별 작업을 요청한다. |
