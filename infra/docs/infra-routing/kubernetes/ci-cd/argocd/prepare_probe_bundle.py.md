# kubernetes/ci-cd/argocd/prepare_probe_bundle.py

| 항목 | 내용 |
|---|---|
| 경로 | [prepare_probe_bundle.py](../../../../../srcs/kubernetes/ci-cd/argocd/prepare_probe_bundle.py) |
| 시그니처 | def checkpoint_guard(source) · def reviewed_dev(directory) · def render(original, *, bridge=False) · def prepare(source, destination, *, dev=None) |
| 파라미터 | directory, dev, bridge · original, source, destination |
| 호출 | reviewed_dev · hashlib.sha256 · render · compile · Path.open · prepare |
| 기능 | 피드백은 전용 Deployment의 단일 명시 경로와 승인된 경로가 같은 경우만 허용한다. Delta 경로는 기존 ConfigMap을 유지한다. 설치된 호환 버전은 --dev로만 갱신한다. 전환 기간에는 --dev로 지정한 두 검사 파일의 고정 SHA-256과 SSH 입력 본문을 모두 확인한다. 제한기의 기존 해시를 확인하고 Redis 컨슈머와 감시기의 파일 조회 분기와 검사 코드 세 개를 새 로컬 경로에만 출력한다. |

검토용 번들에 live_probe.py와 판정기 파드 전용 명령 제한을 포함한다.
