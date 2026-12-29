# kubernetes/ci-cd/argocd/prepare_probe_bundle.py

| 항목 | 내용 |
|---|---|
| 경로 | [prepare_probe_bundle.py](../../../../../srcs/kubernetes/ci-cd/argocd/prepare_probe_bundle.py) |
| 시그니처 | def render(original) · def prepare(source, destination) |
| 파라미터 | original, source, destination |
| 호출 | hashlib.sha256 · render · compile · Path.open · prepare |
| 기능 | 제한기의 기존 해시를 확인하고 Redis 컨슈머와 감시기의 파일 조회 분기와 검사 코드 세 개를 새 로컬 경로에만 출력한다. |
