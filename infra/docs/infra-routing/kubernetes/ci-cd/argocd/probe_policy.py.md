# CD 검사 코드 호환성

| 항목 | 내용 |
|---|---|
| 경로 | [probe_policy.py](../../../../../srcs/kubernetes/ci-cd/argocd/probe_policy.py) |
| 시그니처 | `<module>` · `def same_fields(actual, allowed)` · `def exact_template(raw, allowed)` · `def identity(name, obj, uid=...)` · `def owned_pod(fetch, pod, dep, container)` · `def refresh_guard(original, hashes)` · `def valid_hashes(hashes)` · `def render_guard(original, hashes)` · `def prepare(source, destination)` |
| 파라미터 | actual, allowed, container, dep, destination, fetch, hashes, name, obj, original, pod, raw, source, uid |
| 호출 | owned_pod, exact_template, render_guard, prepare, hashlib.sha256 |
| 기능 | 파드와 상위 컨트롤러의 이름, 네임스페이스, UID를 검증한다. 허용 필드 구성은 유지하고 순서 변경만 수용한다. 검토한 SSH 제한기에서 해시별 검사 파일과 명령 제한기를 생성한다. |

## 적용 순서

1. 운영자가 현재 제한기 사본과 검토한 브랜치의 코드로 `python3 -B probe_policy.py <dispatch.py 사본> <새 폴더>`를 실행한다. 원본을 바꾸지 않는다. 최초 적용은 12-43의 제한기만 허용한다. 이후에는 검토된 코드 해시 표 이외의 변경이 있으면 생성을 중단한다.
2. `manifest.json`과 기존 제한기 대비 변경 내용을 대조한다. 기존 파일을 백업하고 관리자가 서버의 기존 보호 경로에 해시 이름의 검사 파일을 먼저 설치한다. 기존 파일과 소유권을 보존하고 Jenkins에 쓰기 권한을 주지 않는다. 마지막으로 제한기를 원자적으로 교체한다.
3. 새 제한기의 `team5-probe-check`는 명령 본문과 파드 소유 관계만 검증한다. 서비스 검사 코드를 실행하지 않는다. 정상 요청, 변조 요청, 기존 CD 호환성을 배포 없는 잡에서 확인한 후 새 Jenkinsfile을 반영한다. 기존 서버에 새 Jenkins 코드만 먼저 적용하면 검사 요청이 거부된다.
4. 복구할 때는 기존 Jenkins 버전으로 되돌린 후 백업한 제한기를 복원한다. 이전 버전의 보호 파일과 성공 기록을 유지한다.

## 승인과 실패 처리

- `recovery-review.json`은 CD 성공 기록에 있는 서비스별 이전 digest와 빌드 번호, 기록 누락, 검토가 필요한 커밋 조합을 보여 준다. 설정 등록이나 승인 효력이 없다.
- 배포 전 묶음 검사에서 서로 독립적인 서비스만 분리한다. Airflow와 태스크, Spark와 Delta는 각각 같은 그룹으로 취급한다. 잠금 이후 공통 안전 검사 실패 시 전체 작업을 멈춘다.
- 환경변수 조회 순서가 달라도 허용된 이름 전체가 한 번씩 있어야 한다. 실제 값 검증과 재생 설정 보호는 기존 정책을 따른다.
