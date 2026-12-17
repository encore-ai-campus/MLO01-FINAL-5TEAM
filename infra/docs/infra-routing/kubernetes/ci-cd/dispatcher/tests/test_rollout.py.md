# 배포 복구 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_rollout.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_rollout.py) |
| 시그니처 | `infra/srcs/kubernetes/ci-cd/dispatcher/tests/test_rollout.py::Release` |
| 파라미터 | 모의 앱, 잠금, 파드와 검증 결과 |
| 호출 | 로컬 단위 테스트에서 실행한다. |
| 기능 | 부분 실패, 역순 복구, 소유권 보호, 재생 명세를 검사한다. |
