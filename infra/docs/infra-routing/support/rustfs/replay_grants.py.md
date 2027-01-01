# 신규 재생에 부족한 RustFS 권한 추가

| 항목 | 내용 |
|---|---|
| 경로 | [replay_grants.py](../../../../srcs/support/rustfs/replay_grants.py) |
| 시그니처 | `class MissingGrants(RuntimeError)` · `def MissingGrants.__init__(self, pending)` · `def delta(run, end, role, denied)` · `def _request(auth, path, method=..., body=...)` · `def _bindings(auth, user)` · `def _canonical(value)` · `def _check_policy(policies, name, desired)` · `def _plan(auth, user, role, desired)` · `def _attach(auth, plan)` · `def apply_missing(run, end, pending, manager)` |
| 파라미터 | 신규 실행 ID, 종료 시각, 각 작업의 거부된 경로와 동작, 관리 Secret 데이터 |
| 호출 | [start.py](../../kubernetes/replay/start.py.md)의 `ensure_airflow_access`에서 두 작업 계정을 확인하고 호출한다. |
| 기능 | 기존 연결을 유지한 채 신규 실행에 필요한 정책만 별도로 생성·연결하고 결과를 대조한다. |

## 최초 준비

관리 담당자가 승인한 관리 전용 계정을 `ci-cd/rustfs-replay-grant` Secret으로 별도 준비한다. 실행기는 Secret을 생성하거나 갱신하지 않는다. 이 Secret의 조회 권한을 관리 담당자에게만 한정한다. 재생 Job이나 Airflow 작업 파드에 연결하지 않는다.

| Secret 키 | 용도 |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | RustFS 정책 목록 및 사용자 정보 조회, 신규 정책 생성, 정책 추가 연결용 관리 계정 |
| `AIRFLOW_ACCESS_KEY_ID` | `default/airflow-model-access`의 승인된 대상 식별자 |
| `MLFLOW_ACCESS_KEY_ID` | `default/mlflow-env`의 승인된 대상 식별자 |

세 계정은 달라야 한다. 작업 계정 교체 시 관리 담당자가 대상 식별자를 먼저 검토한다. 인증값을 명령 인자, 정책 파일, Job에 넣지 않는다. 기존 내부망 RustFS 주소를 사용하므로 신뢰할 수 있는 관리 환경에서만 실행한다.

## 적용 범위

- `--new-run --start`에서만 불변 실행 설정과 예약, 잠금 해제, 유휴 상태를 대조한 뒤 적용한다. [작업 계정 검사](airflow_replay.py.md)에서 접근 거부가 없으면 관리자 계정은 사용하지 않는다.
- `airflow-model-access`는 이번 실행의 `day-close/<재생 ID>/*` 읽기와 후보 읽기·쓰기, `mlflow-env`는 후보 읽기·쓰기만 대상이다. 후보는 `trials/<재생 ID>-<UTC 마감 시각>/<모델>/*`이며 추천과 구매 전환만 포함한다. 계정별로 거부된 경로와 동작만 추가한다.
- `delta`는 해당 일정으로 허용 범위를 재계산한다. `_plan`은 기존 정책 이름과 내용을 점검한다. `_attach`는 신규 정책이 필요할 때만 생성하고 RustFS의 [추가 연결 API](https://docs.rs/rustfs/latest/src/rustfs/admin/handlers/policies.rs.html)를 사용한다. 기존 정책 교체·해제·삭제는 하지 않는다.
- 양쪽 계정 처리는 단일 트랜잭션이 아니다. 이름 충돌, 연결 변경, 시간 초과, 지원하지 않는 API, 최종 검사 실패 시 Job 제출을 중단한다. 이미 추가된 정책은 그대로 둔다. 시작된 Job이 없는지 확인하고 같은 실행 조건으로 다시 시도하면 동일 내용의 정책을 재사용한다. 정책이 이미 연결됐는데도 거부되면 기존 접근 제한을 확인한다.
