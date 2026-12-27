# kubernetes/prometheus/data-alerts/dispatch.py

| 항목 | 내용 |
|---|---|
| 경로 | [dispatch.py](../../../../../srcs/kubernetes/prometheus/data-alerts/dispatch.py) |
| 시그니처 | `<module>` · `class NoRedirect(HTTPRedirectHandler)` · `def NoRedirect.redirect_request(self, *args)` · `def identity(report)` · `def read_quality(report, root=BASE)` · `def signals(area, result, policy)` · `def make_alert(labels, alertname, signal)` · `def evaluate(report, rows, *, test)` · `def assess(report, *, test)` · `def deliver(batch)` · `def parse_event(event)` · `def dispatch(previous, current)` · `def dispatch.key(alert)` · `def watch()` |
| 파라미터 | /published/report.json, /reports, --preview |
| 호출 | alert_policy, verification.json, obs273-alertmanager.kube-system.svc:9093/api/v2/alerts |
| 기능 | 게시된 날짜와 실제 검증 파일을 대조한다. 품질·입력 드리프트·측정 불가 신호를 전달하며 미리보기에서는 발송하지 않는다. |
