# 공용 Airflow 재생 자동 실행 (#303)

[재생 DAG](../../../infra/srcs/kubernetes/airflow/dags/replay_automation.py)의 `replay_automation`은 처음에는 일시 정지 상태다. 활성화 후 1분마다 Redis DB 0의 재생 시계를 확인한다. 재생 데이터 기준으로 하루가 끝나면 일 배치를 요청하고, 학습 마감에 도달하면 `common_model_retraining`을 호출한다. 두 DAG 모두 동시 활성 실행 수는 1이다.

## 적용 전에 확인할 설정

일 마감 실행기에 `--release-template` 지원이 포함된 뒤 SSH 요청을 만드는 프로세스에 `DAY_CLOSE_RELEASE_TEMPLATE=true`를 설정하면 새 작업이 배포된 이미지 digest를 읽는다. 기본값은 기존 실행 설정이다. [릴리스 조건과 재시도 정책](../../../infra/docs/kubernetes/release.md)

- [통합 CI의 이미지 선택 규칙](../../../infra/srcs/kubernetes/ci-cd/dispatcher/README.md#일-배치-제어-이미지)에 따라 일 배치 제어 파드와 학습 파드를 구분한다. `close_day`는 `airflow-task-release`의 전용 템플릿이 필요하다. 스케줄러에서 파일을 확인한 다음 새 DAG를 활성화한다.
- `trigger_training`과 재학습 태스크는 [worker-release.yaml](../../../infra/srcs/kubernetes/airflow/worker-release.yaml)의 학습 이미지와 전체 커밋을 사용한다. 학습 중에는 교체하지 않는다. [본체 이미지](../../../infra/srcs/kubernetes/airflow/Dockerfile.control)에는 DAG 구성과 품질 검사에 필요한 파일만 포함한다. 각 이미지의 digest를 확인하고 기존 태그를 덮어쓰지 않는다.
- 공용 [airflow-training](../../../infra/srcs/kubernetes/airflow/components.yaml)의 `ML_REQUIRE_CUTOFF_MANIFESTS`를 **자동화 환경에서는 1로 유지**한다. Git 기본값은 1이다. 재생 ID·첫 마감·간격은 **매 재생마다 명시**한다. 아래 값은 합성 시험 예시다.

```yaml
REPLAY_RUN_ID: "october-synthetic"
REPLAY_FIRST_CUTOFF_UTC: "2019-10-27T00:00:00Z"
REPLAY_INTERVAL_HOURS: "6"
ML_REQUIRE_CUTOFF_MANIFESTS: "1"
```

첫 마감은 ML 담당자가 정한 UTC 시각이다. 예를 들어 01시에 시작해 간격을 6으로 정하면 01시, 07시, 13시, 19시 순으로 확인한다. 현재 ML 정책 T-RET-07의 시연 최소 간격은 6시간이다. 간격을 지정해도 모델 평가 기간은 바뀌지 않는다. 새 재생에는 고유 ID를 사용한다. 기존 실행 중에는 마감 설정을 바꾸지 않는다.

- 재생 생산자는 `--remote-control`로 시작하고 날짜 경계에서 대기하게 둔다. `--no-day-pause`를 함께 사용하지 않는다. `frontend-env/REDIS_URL`이 가리키는 재생 Redis와 `MODEL_BUCKET`의 일 배치 품질 보고서 읽기 권한을 확인한다.
- [Argo CD 설정](../../../infra/srcs/kubernetes/ci-cd/argocd/apps/airflow.yaml)은 기존 재생 ID·첫 마감·간격을 보존한다. 마감 검증 여부는 [Git에서 관리](../../../infra/srcs/kubernetes/ci-cd/config/README.md#airflow-동기화-범위)하므로 `ML_REQUIRE_CUTOFF_MANIFESTS=1`이 적용됐는지 확인한다. 새 배포 시에는 [Kustomize 설정](../../../infra/srcs/kubernetes/airflow/kustomization.yaml)으로 `airflow-dag`를 생성하고 기존 단일 파일 마운트를 디렉터리 마운트로 전환한다. `.airflowignore`는 Kubernetes의 `..data`와 버전 디렉터리를 제외한다.
- VM의 286번 실행기와 SSH 연결을 준비하고 세 DAG의 파싱 결과를 확인한다. 공통 재학습 DAG를 먼저 활성화하고 재생 자동 실행 DAG를 마지막에 활성화한다.

## 일 배치와 재개

[286번 VM 서비스 원본](../day-close-286/README.md)은 11월 긴 재생의 동작을 검토할 때 참고한다. 그중 `boundary_entry.py`는 이전 재생 ID를 직접 검사하므로 새 재생의 실행 계획에 지정하지 않는다.

1. 컨트롤 플레인의 `control-plane` 계정에 [day_close_ssh.py](day_close_ssh.py)를 설치한다. 해당 계정의 `~/.config/airflow-286/<REPLAY_RUN_ID>/`에 286번의 같은 재생용 `launch-plan.json`과 `start-offsets.json`을 둔다. 두 파일의 `run_id`, 실행 명령의 `--run-id`와 토픽을 대조한다. 시작 오프셋은 `behavior`에서 읽는다. 이전 재생에 고정된 실행기나 오프셋을 재사용하면 안 된다.
2. Airflow 전용 SSH 공개키에 강제 명령을 설정한다. 예를 들어 `restrict,command="/usr/bin/python3 /home/control-plane/day_close_ssh.py"`를 공개키 앞에 둔다. 이 키는 `airflow-day-close` 요청만 받는다. 전용 개인키와 검증한 VM 호스트 키를 Kubernetes Secret `airflow-replay-ssh`의 `id_ed25519`, `known_hosts`로 제공한다. SSH 대상은 `control-plane@192.168.0.228`이다. 키와 웹훅 주소는 Git에 저장하지 않는다.
3. 같은 재생에 기존 상시 감시 실행기를 중복 가동하지 않는다. SSH 진입점은 VM에 준비한 `command_without_start_offsets`에서 `--watch`를 빼고 시작 오프셋을 붙여 한 번씩 호출한다. 기본 계획에 이번 날짜의 수동 재시도 옵션을 넣지 않는다. Airflow가 시도 번호를 관리한다.
4. VM 계정이 기존 Job과 그 Job의 파드를 조회할 수 있어야 한다. 처리 완료 파일은 실행 계획의 `--state-pod`와 `--state-container`가 가리키는 컨테이너에서 `kubectl exec`로 읽는다. 기본 대상은 `default` 네임스페이스의 `deployment/delta-loader`, `driver`다. `--receipt-root`의 기본 경로는 `/state/day-close-input`이다. 기존 권한과 볼륨 마운트를 먼저 확인한다. Airflow 파드에는 클러스터 권한을 추가하지 않는다.
5. `close_day`는 UTC 날짜 경계와 기존 Job을 20초마다 확인한다. 경계가 늦게 기록되거나 Job이 실행 중이면 태스크도 실행 중으로 유지한다. 한 태스크의 대기 한도는 60분이며, 마지막 조회와 알림을 위해 Airflow 실행 제한은 65분이다. 대기 중 워커 한 자리를 사용한다.
6. 처리 완료 파일 `<receipt-root>/<재생 ID>/<UTC 날짜>/processing-<경계 ID>.json`에서 재생 ID, 경계, Kafka 오프셋 범위와 `silver_behavior` 버전을 확인한다. 해당 버전은 0도 유효하다. Job이 성공하면 Redis의 관심 상품·인기 목록 게시 기록과 S3 품질 보고서의 해시·실행·날짜·시도·Delta 버전을 대조한다. 검사를 통과하면 같은 경계에 재개 신호를 한 번만 보내고 생산자 응답이 `resumed`일 때 성공으로 기록한다.

### 실패와 재시도

- 한 날짜 경계에 대해 **45초 간격으로 자동 재시도 최대 2회**를 허용한다. SSH·Kubernetes 조회의 일시적 통신 오류, S3 읽기 시간 초과나 연결 실패, HTTP 429·500·502·503·504는 같은 시도의 Job부터 다시 조회한다. Airflow 자체의 태스크 재시도는 0이다. 286번 Job 내부의 파드 재시도 설정은 그대로 유지한다.
- 이전 Job이 `Failed`이고 파드 기록에 노드 유실·축출·종료만 확인되며 애플리케이션 오류가 없을 때, 처리 완료 파일이 검증된 경우에 한해 새 Job을 요청한다. VM은 제출 직전에 같은 파일의 SHA-256, Silver 경로와 Delta 버전을 다시 확인하고 기존 실행기에 `--retry-day <UTC 날짜> --attempt <다음 번호>`를 넘긴다. 이미 해당 Job이 있으면 그 Job을 조회한다.
- 품질 실패, 증빙 누락·변경, 권한 오류, 원인이 불명확한 실패, 대기 시간 초과, 재시도 소진 시 새 재개 신호를 보내지 않는다. 최종 실패는 기존 `airflow-backup-discord/url`로 알린다. 다음 정기 실행에서는 해당 경계의 배치와 학습을 건너뛴다. 알림 전송에 실패한 경우에는 다음 확인 때 다시 전달한다.
- Airflow에서 `replay_automation` → 해당 실행 → `close_day` → 로그로 이동해 `day_close=`를 검색한다. `airflow_run_id`, `airflow_try_number`, `replay_run_id`, `day`, `job`, `attempt`(Job 번호), `retries`(자동 재시도 누계), `delta_version`, `status`를 확인한다. 처리 완료 파일을 확인하기 전에는 버전이 `null`일 수 있다. 성공한 태스크에는 `day_close` XCom도 남는다.
- 운영자는 원인을 조치한 후 **최초 실패 로그가 가리키는 실행의 `close_day`를 Clear**한다. 새로 생성한 DAG 실행은 차단을 풀지 않는다. 확인된 실패 Job은 동일한 처리 완료 파일로 다음 시도를 요청하고, 통신 장애는 같은 Job을 확인한다. 처리 완료 파일이 없으면 새 Job을 자동으로 만들지 않는다. 원래 입력 근거를 확인하고 데이터 담당자와 복구한다.
- Redis DB 0의 `rec:replay:daily_progress:<재생 ID>`에는 날짜 경계별 시도 번호, 재시도 횟수와 재시도 예정 시각, 고정한 입력, 최종 실패 정보가 남는다. 워커가 바뀌어도 이미 쓴 횟수를 유지한다. 재개 응답이 유실됐다면 `rec:replay:daily_results:<재생 ID>`와 `rec:replay:resume_ack:<재생 ID>`에서 같은 경계 ID를 먼저 확인한다. 재개 신호나 결과를 임의 삭제하지 않는다.

## 재학습 요청

일반 실행에서는 ML 담당자가 `$ML_RETRAINING_OUTPUT_ROOT/<run_id>/incoming/`에 공통 요청 `common-request.json`과 구매·추천의 원본 명세 `sources.json`을 둔다. 각 마감의 `run_id`는 폴더명과 같고 재생 전체의 `replay_run_id`와 구분된다. 두 파일을 완성한 뒤 원자적으로 게시한다.

- `trigger_training`은 가장 이른 미처리 마감부터 확인한다. 같은 재생·마감에 해당하는 입력 한 쌍이 없거나 중복되거나 검사에 실패하면 공통 DAG를 호출하지 않는다. 해당 마감에서 입력을 확인하고 다음 폴링 때 다시 검사한다.
- [prepare_cutoff_request](../../../ml/retraining/cutoff_inputs.py)가 실제 감사와 두 모델 입력을 검사하고 `inputs/request.json`을 고정한다. 명세 경로와 SHA-256은 태스크 로그에서 확인한다. 입력은 [ML 워커 안내](../../../ml/retraining/README.md)를 따른다.
- Redis의 `rec:replay:training:<REPLAY_RUN_ID>`에 UTC 마감별 실행 ID와 요청 해시를 먼저 기록한다. 호출 응답이 유실되면 같은 요청만 다시 보낸다. 이미 대기·실행 중인 학습이 있으면 기다린다. 이전 학습이 실패하면 기존 공통 DAG 실행에서 실패한 태스크를 복구한다. 새 실행 ID로 바꾸거나 기록을 지우지 않는다.

### 11월 시연 입력 자동 생성 (#494)

영주님의 #491과 [재생 자동화 연결 코드](../../replay_training.py)를 모두 포함한 학습 이미지가 필요하다.
새 `REPLAY_RUN_ID`를 발급하고 `REPLAY_FIRST_CUTOFF_UTC=2019-11-27T00:00:00Z`,
`REPLAY_INTERVAL_HOURS=6`, `ML_REQUIRE_CUTOFF_MANIFESTS=1`을 확인한다.

자동 생성 시 학습 워커의 `ML_REPLAY_MATERIALS_PATH`에 자료 목록 JSON의 절대 경로를 지정한다.
체크섬은 아래 두 방식 중 하나만 지정한다. 세 변수를 모두 생략하면 기존 준비된 입력을 읽는다.
설정이 불완전하거나 두 방식을 함께 지정하면 중단한다.

| 방식 | 워커 환경변수 | 값 |
| --- | --- | --- |
| 재생 중 생성·갱신 | `ML_REPLAY_MATERIALS_SHA256_PATH` | 목록과 함께 게시할 체크섬 파일의 절대 경로 |
| 기존 고정 목록 | `ML_REPLAY_MATERIALS_SHA256` | 인계 시 별도 검수한 JSON의 SHA-256 소문자 64자리 |

**마감별 폴더 선택**

아래 두 경로의 `<export_root>`는 공유 마운트 안의 인계 디렉터리 절대 경로로,
`<replay_run_id>`는 실제 `REPLAY_RUN_ID` 값으로 바꿔 재생 시작 전에 한 번 지정한다.

```text
ML_REPLAY_MATERIALS_PATH=<export_root>/_ml/<replay_run_id>/00/materials.json
ML_REPLAY_MATERIALS_SHA256_PATH=<export_root>/_ml/<replay_run_id>/00/materials.json.sha256
```

두 경로 모두 `00` 대신 문자 그대로 `HH`를 써도 된다. 워커는 2019년 11월 27일의 미처리 UTC 마감에
따라 `00` → `06` → `12` 순서로 폴더를 선택한다. 06시 자료가 준비되지 않으면 00시 자료를
재사용하거나 12시로 건너뛰지 않는다. 이 구조 외의 기존 단일 목록과 고정 해시 방식은 지정한 경로를 그대로 쓴다.

JSON에는 `export_root`(인계 디렉터리 절대 경로), `verified_hashes`(검수한 상대 경로별 SHA-256),
`settings`(새 재생 ID와 마감별 설정)을 넣는다. [ML 입력 규격](../../../ml/retraining/README.md)의
`ReplayMaterials`에 이 세 값을 전달한다. 시험 데이터와 실행별 설정은 저장소에 넣지 않는다.

**#498 자동 생성 작업을 연결할 때**

기본값은 기존 조회 방식이다. #498의 `ReplayCatalog.refresh`와 #494의 연결 코드를 모두 포함한 학습 이미지,
갱신된 DAG 및 아래 입력이 준비된 뒤에만 활성화한다. DAG를 읽는 프로세스와 학습 워커가 공유하는
`airflow-training` 설정에 `ML_REPLAY_CATALOG_ROOT=<export_root>`와 위의 두 경로를 함께 지정한다.
고정 해시 변수는 생략한다. 실행 도중 설정을 바꾸지 않는다.

1. 기존 `shared` 볼륨의 `/opt/airflow/shared/retraining/` 아래에 재생 전용 자료 디렉터리와
   그 안의 `_ml` 디렉터리를 미리 준비한다. 모델별 실행 출력 경로와 겹치지 않게 한다.
   `close_day`와 `trigger_training`은 이 자료 폴더를 읽기 전용으로 마운트한다.
   `refresh_materials`만 자료 폴더 중 `_ml`에 쓸 수 있다. 기존 로그와 학습 요청 출력 경로는 유지한다.
2. [ML 입력 규격](../../../ml/retraining/README.md)에 따라 검수한 원천 목록과 정책 파일을
   읽기 전용 자료 폴더 안에 둔다. 기본 경로는 `<export_root>/data.json`과 `<export_root>/policy.json`이다.
   다른 위치를 쓰면 워커 설정에 `ML_REPLAY_DATA_PATH`와 `ML_REPLAY_POLICY_PATH`를 절대 경로로 지정한다.
   예를 들어 `ML_REPLAY_DATA_PATH=<export_root>/HH/data.json`이면 UTC 마감에 따라
   `00/data.json`, `06/data.json`, `12/data.json`을 차례로 읽는다. 정책 파일은 재생 내내 고정한다.
   생성 결과인 `_ml` 아래 경로나 DAG 요청에 담긴 경로를 원천 입력으로 쓰지 않는다.
3. 신뢰하는 게시자가 각 원본 옆에 `data.json.sha256`, `policy.json.sha256`처럼 원본 이름에
   `.sha256`을 붙인 검수 파일을 둔다. 교체 시 기존 검수 파일을 먼저 내리고 원본 교체 후
   검수한 SHA-256 소문자 64자리와 LF를 마지막에 원자적으로 게시한다. 워커에는 검수 파일을
   쓸 권한을 주지 않는다. 이 경로 규칙은 #494의 기본값이며 실제 게시 주체와 경로는 활성화 전에 확인한다.
4. 일 마감 후 `refresh_materials`가 원본 해시와 재생 ID를 확인하고 두 `{path, sha256}` 참조를
   메모리에서 구성해 `ReplayCatalog.refresh`에 전달한다. 검수 파일 미도착·읽는 중 교체,
   원천 목록에 해당 마감이 없는 경우, 생성 결과가 `None`인 경우는 예약 없이 다음 주기에 재검사한다.
   게시 완료된 원본 누락, 해시 불일치, 다른 재생 ID, 정책의 마감 누락은 실패로 처리한다.
5. XCom에는 재생 ID와 UTC 마감만 전달한다. 둘 다 일치해야 `trigger_training`이 해당 목록을 읽는다.
   기존 예약은 목록을 다시 만들지 않고 원래 실행 ID와 요청 해시를 확인해 재전송한다.

기존에 두 참조를 직접 전달하는 게시자는 아래 형식의 `<export_root>/_refs/<replay_run_id>/<HH>.json`을
계속 쓸 수 있다. 이때 `data_ref`가 null이면 대기한다. 같은 마감에 자동 공급용 검수 파일과
직접 전달 파일이 동시에 있으면 어느 쪽도 선택하지 않고 중단한다.

```json
{
  "replay_run_id": "<replay_run_id>",
  "cutoff_utc": "2019-11-27T00:00:00Z",
  "data_ref": {"path": "<export_root>/data.json", "sha256": "<data_sha256>"},
  "policy_ref": {"path": "<export_root>/policy.json", "sha256": "<policy_sha256>"}
}
```

### #329 월말 원천 내보내기

기본값은 기존 #494 흐름이다. #514와 내보내기 어댑터를 포함한 ml-train 이미지를 먼저 준비한다.
[원천 명세](../../../data-pipeline/docs/export329.md)에 따라 같은 실행의 입력, 구매 감사, S3 읽기 권한,
Redis 시계와 하드링크 가능한 공유 PVC를 확인한다. 운영값은 외부 airflow-training에만 설정한다.
아래의 RUN은 실제 REPLAY_RUN_ID로 치환한다. 고정 해시나 별도 DATA·POLICY 경로는 함께 지정하지 않는다.

```text
ML_REPLAY_AUTO_EXPORT=1
ML_REQUIRE_CUTOFF_MANIFESTS=1
ML_REPLAY_CATALOG_ROOT=/opt/airflow/shared/retraining/exports/RUN
ML_REPLAY_MATERIALS_PATH=/opt/airflow/shared/retraining/exports/RUN/_ml/RUN/HH/materials.json
ML_REPLAY_MATERIALS_SHA256_PATH=/opt/airflow/shared/retraining/exports/RUN/_ml/RUN/HH/materials.json.sha256
```

기존 입력 모드에서 공유 retraining 아래 input/RUN은 읽기 전용이다. prepared/RUN과 exports/RUN, 그 안의 _ml 디렉터리와
검수된 policy.json 및 policy.json.sha256을 미리 준비한다. 내보내기는 이 실행의 두 출력 디렉터리만 쓰며
정책 파일과 _ml은 읽기 전용으로 덮어 마운트한다. 기존 목록 생성기만 _ml에 쓴다.
원천 고정본은 prepared/RUN/.work/RUN에 두고 sources.json을 prepared/RUN에도 하드링크한다.
다른 실행의 상위 경로에 쓰지 않도록 exports/RUN 내부에서 임시 검증하고 자료, data.json, data.json.sha256 순으로 확정한다.

재생 시계가 2019-12-01 00시 UTC에 도달하고 재생 중이며 미처리 마감이 있을 때만
close_day → export_retraining → refresh_materials → trigger_training 순으로 진행한다.
마감·재개 기록이 아직 없으면 건너뛴다. 입력 충돌이나 자료 손상은 실패로 남기고 학습을 요청하지 않는다.
이미 종료된 재생은 재기동하지 않는다.

**기존 외부 게시자가 직접 목록을 갱신하는 경우** (`ML_REPLAY_CATALOG_ROOT` 미설정)

1. 목록과 체크섬 파일은 ML 공유 마운트 안의 서로 다른 일반 파일로 둔다. 검수자만 체크섬을
   게시할 수 있도록 쓰기 권한을 분리한다. 워커는 두 파일을 읽기만 한다.
2. ML 게시자는 원본과 모델별 해시를 검수한다. 같은 폴더의 자료를 갱신할 때는 기존 체크섬을 먼저 내린다.
   해당 마감의 JSON을 임시 파일로 완성해 원자적으로 교체하고, 검수한 JSON 바이트의
   SHA-256 소문자 64자리와 줄바꿈(LF)을 담은 ASCII 파일을 마지막에 원자적으로 게시한다.
3. 목록이나 체크섬 파일이 아직 없거나 읽는 도중 체크섬이 교체되면 새 예약 없이 다음 주기에
   같은 마감의 두 파일을 다시 확인한다.
4. 체크섬이 안정된 상태에서 목록과 해시가 다르거나, 목록이 가리키는 원본 자료가 없거나
   검증에 실패하면 중단한다. 워커가 검사 대상에서 기준 해시를 만들거나 이전 목록으로 대체하지 않는다.

**모델 교체와 목록 갱신 사이의 대기**

이전 학습이 성공한 뒤 06시 또는 12시 마감에서 서비스가 먼저 새 모델로 전환될 수 있다.
갱신 방식에서는 목록 자체의 체크섬과 재생 ID를 확인하고, 구매·추천 양쪽의 등록 정보를 검사한다.
서비스에서 확인한 새 버전과 묶음 해시가 모두 아직 목록에 없으면 입력을 만들거나 예약하지 않고
다음 주기에 같은 마감을 다시 확인한다. 기존 버전의 해시 변경, 기존 해시의 버전·추천 관계 불일치,
잘못된 체크섬은 오류로 처리한다. 첫 마감과 고정 목록에서는 기존 검증을 유지한다.

새 마감이면 `next_training`이 `prepare_due` 직전에 `generate_demo_incoming`을 호출한다.
12월 1일 00시 UTC 일 배치 완료와 재개 확인을 기다리고 11월 27일 00시, 06시, 12시 UTC 순으로 요청한다.
생성기가 `None`을 반환하면 입력 조회와 새 예약을 건너뛴다. 이미 예약한 실행을 재전송할 때는
생성기를 거치지 않고 기존 요청의 실행 ID와 해시를 다시 검사한다.

**자동 재학습 시험의 재생 종료 시각**

[긴 재생 준비](../../../infra/docs/kubernetes/release.md)에서 `--long-job`과 함께 아래 옵션을 사용한다.
재생 종료 시각은 12월 1일 00시 UTC부터 중간 정지를 제외한 실제 7시간에 해당한다.
입력 Parquet이 해당 시각까지 이어지는지 별도로 확인한다. 입력이 먼저 소진되면 재생도 먼저 끝난다.

| 시험 옵션 | 재생 종료 시각(UTC, 미포함) | 일 배치 대상 마지막 날(포함) |
| --- | --- | --- |
| `--retraining-speed 10` | `2019-12-03T22:00:00Z` | `--end-date 2019-12-02` |
| `--retraining-speed 15` | `2019-12-05T09:00:00Z` | `--end-date 2019-12-04` |

검토와 시작에서 같은 옵션을 사용한다. `--retraining-speed`를 생략하면 기존 재생 설정을 유지한다.

## #283 시험 DAG와 #329 인계 폴더 준비

공용 DAG를 갱신해도 외부 `airflow-dag`의 시험 파일은 그대로 남는다.
[준비 도구](trial_283.py)는 검토한 기존 시험 설정과 게시가 확인된 이미지 정보를 받아
로컬 검토용 JSON 한 개를 만든다. 클러스터 접속, 폴더 생성, 권한 변경, 배포는 하지 않는다.
입력과 출력 파일은 저장소 밖의 접근 제한된 로컬 경로에서 관리한다. 비밀값은 제거하고 Secret 참조는 유지한다.

1. 기존 시험이 끝나고 두 시험 DAG와 관련 파드에 진행 중인 작업이 없는지 확인한다.
   기존 예약·마감·로그·출력 디렉터리가 없는 새 재생 ID를 배정한다. 예전 ID를 재사용하지 않는다.
2. 같은 대상 네임스페이스에서 별도 승인으로 확보한 `airflow-dag`와 `airflow-worker-release`의
   ConfigMap JSON을 사용한다. CI 성공 기록에서 #491·#498·#494 연동을 포함한 ML 커밋 40자리와
   `sha256:` digest를 별도로 대조한다. 일 마감은 `replay_daily`와 SSH를 제공하는
   검증된 `airflow-task-sha-<7자리>@sha256:<64자리>` 전체 이미지 주소를 사용한다.
   공용 제어부의 DAG 로딩 지원과 이 두 이미지가 같은 배포에 호환되는지 확인한다.

```sh
python -B -m mlops.deploy.airflow.trial_283 "$SNAPSHOT_JSON" "$WORKER_RELEASE_JSON" "$PLAN_JSON" \
  --commit "$ML_COMMIT" --digest "$ML_DIGEST" --daily-image "$TASK_IMAGE" \
  --run "$NEW_REPLAY_ID" --speed "$RETRAINING_SPEED"
```

3. `mergePatch`는 버전 조건이 있는 부분 변경안이다. 전체 ConfigMap으로 교체하지 않는다.
   `replay_automation_283_1218.py`의 시험 전용 Redis·버킷 검사와 실행 조회 어댑터를 유지하고
   [태스크 구성](trial_283_dag.py.in)을 연결한다. `training-worker-283.yaml`은 승인 이미지와
   `ML_TRAINING_GIT_COMMIT`을 함께 고정한다. 기존 `common_model_retraining_283_1218.py`의
   템플릿 참조를 확인하고 #279, 공용 DAG, 시험 학습 DAG, 무시 목록은 변경안에 넣지 않는다.
   기존 시험 구조 전용 최초 전환 도구이므로 원본 구조나 버전이 변경되면 재검토한다.
   기존 DAG가 이미 활성화돼 있다면 `is_paused_upon_creation`만으로 정지되지 않는다.
4. `storage`는 기존 `airflow-shared` PVC 기준 상대 경로다. 아래 권한은 준비안이며 실측값이 아니다.
   게시자는 워커 UID와 달라야 한다. 워커 UID·GID 1000, 상위 경로 탐색 권한, ACL, 하드 링크,
   읽기 전용 상위 마운트 안의 하위 마운트 지원을 확인한다. 기존 디렉터리에 재귀 권한 변경을 하지 않는다.

| PVC 경로 | 소유자와 모드 | 쓰기 범위 |
| --- | --- | --- |
| `retraining/exports/<재생 ID>` | 게시자 2750, 자료 파일 0640 | 검수한 원천과 정책 및 체크섬을 게시한다. |
| 같은 폴더의 `_ml` | 워커 2700 | 자료 목록 생성 태스크만 목록과 모델 증빙을 발행한다. |
| 같은 폴더의 `relations` | 게시자 0550, 기존 버전 폴더 0550 | 워커가 초기 관계표와 기존 목록의 관계표를 읽기만 한다. |
| `retraining/283-1218/runs/<재생 ID>` | 워커 2700 | 기존 시험 출력과 분리한다. 내부 `exports/<재생 ID>`는 빈 마운트 지점으로 미리 만든다. |

시험 전 [#505](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/505) 변경이 포함된 ML 이미지의 커밋과 digest를 확인한다.
교체된 모델의 새 관계표는 생성 태스크가 `_ml/relations/<버전>/neighbors.json`에 기록한다.
이전 이미지가 원천 `relations`에 쓰기를 시도하면 이미지 교체 전까지 시험을 보류한다.

공급 경로 기본안은 `/opt/airflow/shared/retraining/exports/<재생 ID>/` 아래
`data.json`, `policy.json`과 각각의 `.sha256`이다. 재원님 쪽 원천과 영주님 쪽 정책을
인계받는 게시 주체와 실제 경로는 반영 전에 확인한다. 기존 버전 자료는 게시자 소유로 유지한다.
학습 파드에서는 같은 PVC 하위 경로를 `ML_RETRAINING_OUTPUT_ROOT/exports/<재생 ID>`에
읽기 전용으로 연결해 입력 경로 검사를 유지한다. 이 별칭을 `ML_REPLAY_CATALOG_ROOT`로 사용한다.
`ML_REPLAY_DATA_PATH`, `ML_REPLAY_POLICY_PATH`와 두 목록 경로는 템플릿에 명시한다.
공용 환경변수에 고정 체크섬이나 다른 실행 경로가 남아 있으면 반영을 중단한다.

5. 별도 승인 후 반영한 경우 두 시험 파일을 다시 읽어 변경안과 비교한다. 등록된 흐름이
   `close_day → refresh_materials → trigger_training`이고 대상이 시험 학습 DAG인지 확인한다.
   12월 1일 00시 UTC 일 마감·재개 확인 후 11월 27일 00·06·12시 순서로만 진행한다.
   자료 목록과 요청의 재생 ID·마감이 다르면 새 예약을 만들지 않는다. 관측한 파드의
   `base.image`, `imageID`, 커밋, 볼륨 권한을 대조하고 기존 #279·#283 기록이 그대로인지 확인한다.
   이 확인 전에는 시험 환경 반영 완료로 기록하지 않는다.

## 로컬 검증

Linux 환경에서 저장소 루트를 기준으로 실행한다. Airflow 3.4.0, 워커 의존성, pytest, `fakeredis[lua]`, Kustomize를 지원하는 kubectl이 필요하다. 재생 수신기 재시작 시험은 `redis==7.4.1`과 `fakeredis[lua]==2.41.0` 조합으로 검증했다. 아래 명령은 클러스터와 통신하지 않는다.

```sh
export PYTHONPATH="$PWD:$PWD/data-pipeline"
python -m pytest -q mlops/checks/test_replay*.py mlops/test_model_version_auth.py \
  ml/retraining/tests/test_{cutoff_inputs,cutoff_claims,model_inputs,preparation_dependencies,steps,retry_policy}.py \
  data-pipeline/tests/test_replay_resume.py
python -m mlops.checks.check_replay_dag
kubectl kustomize infra/srcs/kubernetes/airflow
```

`check_replay_dag`는 Kustomize가 생성한 ConfigMap을 읽고 Kubernetes 볼륨의 심볼릭 링크를 재현한다. 세 DAG의 등록, 실행기별 인증 참조 범위와 태스크별 재시도 설정을 확인한다. 임시 SQLite에서 00시와 06시의 공통 학습 요청과 중복 방지를 검증한다. 일 배치는 대기 후 재시도 성공과 XCom, 실패 시 학습 차단, 다음 정기 실행의 건너뛰기를 확인한다. 첫 학습의 완료 상태, 배치 응답과 대기 시간은 모의 처리한다. 공용 VM 호출, 실제 모델 학습, 팀 Discord 발송은 수행하지 않는다.

## #329 월말 원천 수집 선택 절차

기본 동작은 기존 입력을 사용하는 #514 방식이다. #525와 인프라 변경을 포함한 ML 이미지를 검증한 뒤에만 수집 경로를 사용한다. RUN은 실제 REPLAY_RUN_ID로 치환한다.

1. 11/01 00시 UTC부터 12/01 00시 UTC 직전까지 공식 2% 표본의 같은 실행 ID를 유지한다. 예측 발행과 bronze_feedback 적재를 처음부터 확인한다. 다른 실행을 합치거나 ID를 변경하지 않는다.
2. 추천 요청 생성기의 기존 입력·인증·발행 옵션을 유지한다. --run-id RUN과 --retraining-root /opt/airflow/shared/retraining을 사용한다. 생성기에서도 동일 PVC를 마운트해야 한다. 이 모드에서는 --output-jsonl과 --summary-output을 추가하지 않는다. requests/RUN 디렉터리를 최초 한 번 생성하며 기존 기록은 덮어쓰지 않는다. 이미 있으면 중단하고 원인을 확인한다.
3. 엔코아 data-pipeline/docs/collect329.md를 따라 plans/RUN.json을 준비한다. responses와 summary는 각각 /opt/airflow/shared/retraining/requests/RUN/responses.jsonl 및 같은 폴더의 summary.json으로 지정한다. 월말 완료 기록, 원본 파티션 범위, 고정된 Delta 버전 또는 해시 검증 Parquet, 관심 배치, 표본 manifest 및 4개 감사 기록이 필요하다. 실제 키는 계획에 기록하지 않는다.
4. 기존 자동 게시 설정(ML_REPLAY_AUTO_EXPORT=1, ML_REQUIRE_CUTOFF_MANIFESTS=1, 실행별 카탈로그와 목록·체크섬 경로)에 외부 airflow-training의 ML_REPLAY_COLLECT_CONFIG=/opt/airflow/shared/retraining/plans/RUN.json을 추가한다. 워커와 스케줄러에 동일한 값을 제공한다. 하드링크와 충분한 공간을 지원하는 PVC에서 input/RUN, prepared/RUN, exports/RUN과 정책·목록 경로를 먼저 준비한다.
5. close_day 이후 월말 마감과 재개를 확인한 export_retraining만 input/RUN에 추가로 쓴다. 수집 결과 collection.json과 exports/RUN/data.json.sha256을 확인한다. 실패하면 후속 refresh_materials와 학습을 진행하지 않는다. 이 설정은 재생이나 외부 서비스 실행을 시작하지 않는다.

### #525 실행 중 월말 수집과 평가 전용 재생

기존 #279·#283의 계획 파일과 설정은 유지한다. 신규 실행에서만 위와 같은
`ML_REPLAY_COLLECT_CONFIG` 경로에 다음 JSON을 준비한다. RUN은 실제 신규 재생 ID로 바꾼다.

```json
{"replay_run_id":"RUN","start":"2019-11-26T23:50:00Z","auto_plan":true}
```

- 모든 시각은 UTC다. 전체 월간 수집은 시작값을 `2019-11-01T00:00:00Z`로 지정한다.
  기존 수동 계획은 계속 `summary.json`을 요구한다.
- 공유 루트 `/opt/airflow/shared/retraining` 기준 `RUN/` 아래에 #525의 completion.json,
  sample/manifest.json, interest_batches.json 및 감사 근거를 준비한다. 감사 조회에는
  ML_QUALITY_BUCKET, Delta에는 SILVER_BEHAVIOR_URI와 BRONZE_FEEDBACK_URI,
  표본에는 생성기와 같은 REPLAY_GENERATOR_PERMILLE을 사용한다.
  12월 1일 00시 마감과 재개 확인 후 requests/RUN/responses.jsonl의 완성된 11월 응답을
  대조한다. 누락이나 중복이 있으면 게시하지 않는다.

#### #529 학습·평가 분리 모드

- [두 재생의 자료 계약](../../../data-pipeline/docs/collect329-pair.md)에 따라 이전 학습·검증 자료를 준비한다.
  신규 재생에만 스케줄러에서 `TRAINING_SOURCE=/opt/airflow/shared/retraining/input/nov-full-20261212`를 설정한다.
  이 위치는 공유 PVC 아래의 읽기 전용 입력 경로로 정했다. 이전 시험 폴더나 산출물은 이동하거나 변경하지 않는다.
  전체 월간 수집에서는 이 변수를 비워 둔다.
- 게시 태스크에만 해당 변수를 전달하고 이전 입력 폴더를 읽기 전용으로 마운트한다.
  기존 실행과 같은 ID, 다른 경로, 시작 시각 불일치, 스케줄러와 워커 간 값 불일치는 차단한다.
  기존 세 마감별 스냅샷에 대한 새 학습 ID의 정식 감사와 신규 월말 감사가 필요하다.
- 수집기는 #525와 동일한 자동 계획을 태스크 임시 경로에 작성하고 #529의 분리 수집을 호출한다.
  exports/RUN/data.json에서 training_replay_run_id는 nov-full-20261212, replay_run_id는 RUN이며
  00·06·12시 마감별 학습·검증과 평가 자료를 구분한다. data.json.sha256과 verified_hashes를 확인한다.
  ML 입력 판정과 실제 학습에는 별도 검수가 필요하다.
