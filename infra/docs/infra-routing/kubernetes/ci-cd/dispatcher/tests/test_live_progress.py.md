# kubernetes/ci-cd/dispatcher/tests/test_live_progress.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_live_progress.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_live_progress.py) |
| 시그니처 | `def setUp(self)` · `def activate(self)` · `def verify(self, previous=None)` · `def test_node_owner(self)` · `def test_progress_only_for_activation(self)` · `def test_invalid_progress(self)` |
| 파라미터 | self, previous |
| 호출 | unittest → LiveProgress → live_guard.activation, live_guard.verify |
| 기능 | 합성 증빙으로 단일 파드와 노드의 주소, 인계 후 정상 전진, 역행, 처리 지연, 보존 범위와 복구 기준을 검사한다. |
