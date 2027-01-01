# test_metrics.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/test_metrics.py](../../../../../../srcs/ansible/roles/hybrid_link/files/test_metrics.py) |
| 시그니처 | `class MetricsTest(unittest.TestCase)`, `def MetricsTest.test_requires_private_ipv4_sources(self)`, `def MetricsTest.fetch(self, path, state, allowed=True)`, `def MetricsTest.test_manual_stop_withdraws_target(self)`, `def MetricsTest.test_failure_keeps_target_down(self)`, `def MetricsTest.test_forwards_only_fixed_metrics_path(self)`, `def MetricsTest.test_invalid_upstream_never_returns_success(self)`, `def MetricsTest.test_allow_list_checks_actual_peer(self)` |
| 파라미터 | self, path, state, allowed |
| 호출 | metrics.sources, metrics.permitted, metrics.Relay, metrics.Handler, unittest.main, patch.object, Thread, http.client.HTTPConnection, MetricsTest.fetch |
| 기능 | 워커의 허용 주소와 경로, 터널 중지·실패, Exporter 오류에 따른 응답을 로컬에서 검증한다. |

<!-- routing-signature: def MetricsTest.fetch(self, path, state, allowed=...) -->
