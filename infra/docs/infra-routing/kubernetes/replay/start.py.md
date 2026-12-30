# 재생 Job 생성

| 항목 | 내용 |
|---|---|
| 경로 | [start.py](../../../../srcs/kubernetes/replay/start.py) |
| 시그니처 | `def retraining_end(speed)` · `def _set_producer_end(producer, end)` · `def configure_retraining(job, speed)` · `def prepare(data, run, expected)` · `def long_job(path, run_id)` · `def _write_review(candidate, path)` · `def _review_job(options)` · `def launch(options)` · `def launch.managed_keys(policy)` · `def review_link(options, run_id)` · `def workload(root, run_id)` · `def checked_template(kube, run, run_id, root)` · `def checked_template.get(kind, name)` · `def valid_offsets(shared)` · `def bindings(run_id, run, speed)` · `def consumer_patch(run_id)` · `def read_object(kube, kind, name)` · `def idle(kube, owner, run_id)` · `def check_airflow(kube, training)` · `def new_plan(kube, run_id, speed)` · `def guarded_patch(kube, name, obj, values)` · `def sync_new(kube, run_id, speed, owner)` · `def check_transition(context)` · `def apply_link(context, objects, values)` · `def verify_values(obj, expected)` · `def verify_link(kube, run_id, run, speed)` · `def submit(run_id, job, retraining_speed=..., *, delta_root=..., linked=...)` · `def submit.read(name)` · `def parse_args(argv)` |
| 파라미터 | 실행 ID, 현재 정책 사본, 게시 판본 또는 UTC 대상일 범위, 긴 재생용 Job 경로, 선택 사항인 재학습 시험 배속(10·15) |
| 호출 | `launch`는 `_review_job`으로 긴 재생 설정을 검사한다. 시험 배속을 지정하면 `configure_retraining`에서 `retraining_end`와 `_set_producer_end`로 종료 시각을 넣는다. `_write_review`로 권한안을 출력하거나 시작 조건을 확인한 뒤 `submit`으로 Job을 제출한다. |
| 기능 | 일반 재생 시작 전에 --delta-state-root 아래 입력과 실행 설정을 확인하고, verify-replay-input이 실제 마운트를 검사한다. [일반·긴 재생 준비](../../../kubernetes/release.md)에서 RustFS 읽기 권한안을 생성한다. 별도 적용 뒤 명시적인 `--start`에서만 새 Job을 요청한다. 재학습 시험은 실행별 배속이 일치해야 하며 12월 1일 경계 이후 5시간 분량을 지정한다. |

## 신규 11월 재학습 재생 연결

기존 실행을 이어가면 기존 옵션을 유지한다. 아래의 신규 모드는 10·15배속 장기 재생 전용이다. 기본 실행이나 권한안 출력만으로는 클러스터에 쓰지 않는다.

1. 신규 ID의 변경 불가 ConfigMap `<ID>-run`에 실행 ID, 두 토픽, 배속, 결정 보존 시간과 두 토픽의 시작 오프셋을 준비한다. 이전 오프셋을 복사하지 않는다. 원천 자료, RustFS 권한과 재생 이력도 확인한다.
2. 기존 `--long-job`, `--retraining-speed`, 날짜 범위, 정책 사본 인자에 `--new-run --output <경로>`를 더하면 권한안과 `<경로>.redis-patch.json`이 생성된다. Redis Deployment의 여섯 참조를 공용 설정으로 바꾸고 파드 템플릿에 실행 ID를 표시하는 Kustomize 패치다. 실제 GitOps 반영은 기존 승인 절차를 거친다.
3. 배포 승인, 재생·배치·학습 유휴 확인, pipeline·redis·airflow 잠금 확보와 기존 컨슈머의 안전한 처리 종료가 선행 조건이다. 이 도구는 잠금을 획득하거나 컨슈머를 중단하지 않는다. 컨슈머가 0개일 때 승인된 정책 사본으로 `--output` 대신 `--new-run --sync-owner <잠금소유자>`를 사용한다. 중복 방지용 `replay-link-<ID>`를 만들고 공유 설정과 airflow-training을 순차 갱신한다. 재생은 시작하지 않는다.
4. Airflow에는 같은 ID, 첫 마감 2019-11-27T00:00:00Z와 간격 6시간을 사용한다. 공유 설정 외의 실행별 원본과 #279·#283은 보존한다. 두 ConfigMap 갱신은 단일 트랜잭션이 아니다. 두 번째 쓰기 실패 후 미반영과 잠금 유지가 확인되면 첫 번째 변경을 복원한다. 불확실하면 예약을 유지하고 변경 이력과 두 설정을 다시 대조한다.
5. 승인된 GitOps 패치 반영과 컨슈머 3개 교체, Airflow 신규 태스크 설정 확인 후 잠금을 해제한다. 기존 정책 검사를 통과한 `--new-run --start`에서 세 설정, 컨슈머 참조와 Ready, 잠금 해제 여부를 다시 확인한다. 이미 실행 중인 태스크의 환경변수는 변경하지 않는다.
