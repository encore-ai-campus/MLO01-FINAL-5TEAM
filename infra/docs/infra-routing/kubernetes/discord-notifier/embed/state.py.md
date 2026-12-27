# kubernetes/discord-notifier/embed/state.py

| 항목 | 내용 |
|---|---|
| 경로 | [state.py](../../../../../srcs/kubernetes/discord-notifier/embed/state.py) |
| 시그니처 | `<module>` · `class NoRedirect(HTTPRedirectHandler)` · `def NoRedirect.redirect_request(self, *args)` · `class ConfigMap` · `def ConfigMap.__init__(self)` · `def ConfigMap.request(self, patch=...)` · `def ConfigMap.read(self)` · `def ConfigMap.write(self, version, value)` |
| 파라미터 | 전용 서비스 계정 토큰, Kubernetes CA, state.json |
| 호출 | Kubernetes API의 obs273-discord-state 조회와 패치 |
| 기능 | 브리지 재기동 시 그룹별 메시지 번호와 처리 상태를 복구한다. |
