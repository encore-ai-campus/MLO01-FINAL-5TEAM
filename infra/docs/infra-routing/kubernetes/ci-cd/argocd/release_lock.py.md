# 서비스별 배포 잠금 범위

| 항목 | 내용 |
|---|---|
| 경로 | [release_lock.py](../../../../../srcs/kubernetes/ci-cd/argocd/release_lock.py) |
| 시그니처 | `class Busy(RuntimeError)` · `def scopes_for(apps)` · `def activity_fields(scopes)` · `def check_owners(cm, scopes, expected)` · `def change_owners(cm, scopes, expected, new)` · `def dry_run_request(scope, owner)` |
| 파라미터 | `apps` · `scopes` · `cm` · `expected` · `new` · `scope` · `owner` |
| 호출 | `SCOPES.values` · `dict.fromkeys` · `sorted` · `tuple` · `ACTIVITY.get` · `Busy` · `RuntimeError` · `all` · `data.get` · `data.keys` · `isinstance` · `set` · `ValueError` · `check_owners` · `patch.append` · `dict` |
| 기능 | 배포 대상의 공유 잠금 범위를 정의한다. ConfigMap UID와 선택한 슬롯의 소유자만 비교하는 패치 및 작업 유형별 승인 거부 확인용 요청을 만든다. |

실시간 판정기에도 파이프라인 공용 잠금을 적용한다.
