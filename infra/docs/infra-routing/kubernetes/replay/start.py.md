# 재생 Job 생성

| 항목 | 내용 |
|---|---|
| 경로 | [start.py](../../../../srcs/kubernetes/replay/start.py) |
| 시그니처 | `def ensure_airflow_access(kube, run_id, run, speed, linked)` · `def write_review_files(options, run_id, report, candidate)` · `def verify_airflow_access(kube, run_id, speed)` · `def split_settings(run_id)` · `def split_producer(job)` · `def check_split(kube, current, expected)` · `def validate_split_options(options)` · `def retraining_end(speed)` · `def _set_producer_end(producer, end)` · `def configure_retraining(job, speed)` · `def prepare(data, run, expected)` · `def long_job(path, run_id)` · `def _write_review(candidate, path)` · `def unique_fields(pairs)` · `def replay_speed(run_id, report)` · `def pinned_report(options, report)` · `def select_new_run(options)` · `def _review_job(options)` · `def launch(options)` · `def launch.managed_keys(policy)` · `def review_link(options, run_id, report)` · `def workload(root, run_id)` · `def checked_template(kube, run, run_id, root)` · `def checked_template.get(kind, name)` · `def valid_offsets(shared)` · `def bindings(run_id, run, speed)` · `def consumer_patch(run_id)` · `def read_object(kube, kind, name)` · `def idle(kube, owner, run_id)` · `def check_airflow(kube, training)` · `def new_plan(kube, run_id, speed)` · `def guarded_patch(kube, name, obj, values)` · `def sync_new(kube, run_id, speed, owner)` · `def check_transition(context)` · `def apply_link(context, objects, values)` · `def verify_values(obj, expected)` · `def verify_link(kube, run_id, run, speed)` · `def submit(run_id, job, retraining_speed=..., *, delta_root=..., linked=...)` · `def submit.read(name)` · `def parse_args(argv)` |
| 파라미터 | `--split-training` (신규 평가 전용), 실행 ID, 현재 정책 사본, 게시 판본 또는 UTC 대상일 범위, 긴 재생용 Job 경로, 신규 재생용 --backlog-report, 기존 재학습 시험 배속(10·15) |
| 호출 | `validate_split_options` · `split_settings` · `split_producer` · `check_split` · `launch`는 `select_new_run`에서 신규 시험의 배속과 날짜를 정하고 `_review_job`으로 긴 재생 설정을 검사한다. 시험 배속을 지정하면 `configure_retraining`에서 `retraining_end`와 `_set_producer_end`로 종료 시각을 넣는다. `_write_review`로 권한안을 출력하거나 시작 조건을 확인한 뒤 `submit`으로 Job을 제출한다. |
| 기능 | 일반 재생 시작 전에 --delta-state-root 아래 입력과 실행 설정을 확인하고, verify-replay-input이 실제 마운트를 검사한다. [일반·긴 재생 준비](../../../kubernetes/release.md)에서 RustFS 읽기 권한안을 생성한다. 별도 적용 뒤 명시적인 `--start`에서만 새 Job을 요청한다. 재학습 시험은 실행별 배속이 일치해야 하며 12월 1일 경계 이후 7시간 분량을 지정한다. |

## Airflow 권한 준비와 검사

1. `--new-run` 또는 `--retraining-speed` 검토 시 `--output <경로>`를 지정한다. 서빙 정책과 별도로 `<경로>.airflow-policy.json`이 생성된다. 두 파일은 서로 다른 계정용이다.
2. 추천 API 서빙 정책은 기존 승인·적용 절차를 유지한다. Airflow 검토 파일은 최대 허용 범위를 보여 주며 실행기는 파일 내용을 권한으로 직접 적용하지 않는다. `--output`과 `--sync-owner`는 RustFS 관리자 인증을 읽거나 정책을 변경하지 않는다.
3. 재학습 재생 `--start`에서 `def verify_airflow_access(kube, run_id, speed)`가 [계정별 접근 검사](../../support/rustfs/airflow_replay.py.md)를 수행한다. 관리 PC에는 AWS SigV4를 지원하는 curl과 default의 두 작업 Secret 읽기 권한이 필요하다. 10배속 28회, 15배속 34회 마감에 각각 225건, 273건을 검사한다.
4. `def ensure_airflow_access(kube, run_id, run, speed, linked)`는 `--new-run --start`에서만 [부족한 권한을 추가](../../support/rustfs/replay_grants.py.md)한다. 첫 사용 전에 관리 담당자가 `ci-cd/rustfs-replay-grant`를 별도로 준비한다. 권한이 충분하면 이 Secret을 읽지 않는다. 일 마감은 일반 작업의 읽기만, 두 모델의 후보는 해당 작업 계정에서 거부된 동작만 추가한다.
5. 추가 후 두 작업 Secret을 다시 읽고 전체 경로를 재검사한다. 기존 실행에서 권한이 부족하거나 판정이 불명확하면 Job을 제출하지 않는다. 앞서 동기화한 설정과 이미 추가한 정책은 자동 삭제하지 않는다. 기존 실행 ID로 새 Job을 만들지 않는다.

## 신규 11월 재학습 재생 연결

기존 실행을 이어가면 기존 옵션을 유지한다. 아래의 신규 모드는 10·15배속 장기 재생 전용이다. 기본 실행이나 권한안 출력만으로는 클러스터에 쓰지 않는다.

1. 기존 `--long-job`, `--start-date`, 정책 사본 인자에 `--new-run --output <경로>`를 더한다. 동시 배치 적체 점검 보고서가 있으면 `--backlog-report <JSON 경로>`를 지정한다. 보고서 필드는 `run_id`(신규 실행 ID), `check`(`simultaneous-batch-backlog`), `speed`(숫자 15), `passed`(불리언)다. 검토된 실제 측정 결과를 사용한다. 이 도구는 부하를 발생시키거나 보고서의 진위를 인증하지 않는다.
2. 통과 시 15배속, 미통과 또는 보고서 생략 시 10배속이다. 잘못된 형식, 다른 ID, 중복 키, 자동 선택과 다른 명시적 배속·종료일은 차단한다. 권한안과 함께 `<경로>.run-settings.json`과 `<경로>.redis-patch.json`을 생성한다. 첫 파일의 키를 신규 변경 불가 ConfigMap `<ID>-run`의 data에 반영하고 두 토픽, 판정 ID 보존 시간, 새 시작 오프셋을 준비한다. 보존 시간÷배속은 600초를 초과해야 한다. 기존 실행 설정을 수정하거나 오프셋을 복사하지 않는다. 두 번째 파일은 Redis Deployment의 여섯 참조와 실행 ID를 지정하는 승인용 GitOps 패치다.
3. 배포 승인, 재생·배치·학습 유휴 확인, pipeline·redis·airflow 잠금 확보와 기존 컨슈머의 안전한 처리 종료가 선행 조건이다. 이 도구는 잠금을 획득하거나 컨슈머를 중단하지 않는다. 컨슈머가 0개일 때 승인된 정책 사본으로 `--output` 대신 `--new-run --sync-owner <잠금소유자>`를 사용한다. 동기화와 시작은 변경 불가 실행 원본의 TEAM5_BATCH_BACKLOG_CHECK로 배속을 다시 결정한다. 원본 UID와 배속을 기록하는 중복 방지용 `replay-link-<ID>`를 만들고 공유 설정과 airflow-training을 순차 갱신한다. 재생은 시작하지 않는다.
4. Airflow에는 같은 ID, 첫 마감 2019-11-27T00:00:00Z와 간격 6시간을 사용한다. 공유 설정 외의 실행별 원본과 #279·#283은 보존한다. 두 ConfigMap 갱신은 단일 트랜잭션이 아니다. 두 번째 쓰기 실패 후 미반영과 잠금 유지가 확인되면 첫 번째 변경을 복원한다. 불확실하면 예약을 유지하고 변경 이력과 두 설정을 다시 대조한다.
5. 승인된 GitOps 패치 반영과 컨슈머 3개 교체, Airflow 신규 태스크 설정 확인 후 잠금을 해제한다. 기존 정책 검사를 통과한 `--new-run --start`에서 세 설정, 컨슈머 참조와 Ready, 잠금 해제 여부를 다시 확인한다. 이미 실행 중인 태스크의 환경변수는 변경하지 않는다.

## #529 신규 평가 재생

- 11월 26일 UTC부터 권한을 포함하고 위 검토·동기화·시작 단계에 모두 `--new-run --split-training`을 사용한다. 기존 재생에는 사용하지 않는다.
- 검토 시 `--output` 옆의 `.run-settings.json`에는 모드와 2019-11-26T23:50:00Z 시작 시각이 포함된다. 스크립트는 환경변수로, 직접 실행하는 생산자는 --start 인자로 받는다. 마감은 다음 날 00시부터 6시간 간격이다.
- `.airflow-settings.json`은 추가 설정 검토용이다. 전체 ConfigMap을 이 파일로 교체하지 않는다. 별도 승인 후 `.plan.json`을 공유 retraining/plans/<ID>.json에 신규 등록한다. input/<ID>, prepared/<ID>, exports/<ID>와 정책 파일을 준비한다. requests/<ID>는 요청 생성기가 만든다.
- 최초 적용 전 기존 학습 자료와 감사, ML 이미지의 분리 수집 지원, DAG 및 공용 출력 경로를 확인한다. 기존 출력 루트나 자료 경로가 충돌하면 동기화를 중단한다. 이 도구가 기존 실험 폴더를 이전하거나 이미지를 바꾸지는 않는다.
- Airflow의 envFrom은 기존 파드에 즉시 반영되지 않는다. 승인된 전환 후 스케줄러·DAG 처리기와 신규 태스크가 같은 설정을 사용하는지 확인한다.
