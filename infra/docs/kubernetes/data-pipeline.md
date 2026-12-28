# 행동 이벤트 처리와 일 마감

Kafka 토픽과 공유 저장소를 준비한 뒤 Spark 판정, Redis 반영, Delta 적재를 기동합니다. 같은 실행 ID로 이벤트를 재생하고 해당 범위의 적재가 끝나면 하루를 마감합니다. 배포 명령은 `infra/`에서 실행합니다. `NS`에 앱 네임스페이스를 지정하고 같은 곳에 [팀 이미지 다운로드용 Secret](serving.md#비공개-docker-hub-이미지-인증)을 준비합니다.

## 공통 설정과 실행 선택

기본 Spark·Delta·Redis 컨슈머·재생기는 [pipeline-config](../../srcs/kubernetes/onprem/pipeline-config.yaml)의 브로커 설정을 사용합니다. 새로 설치할 때에는 이 ConfigMap을 먼저 대상 네임스페이스에 준비합니다. `redis-consumer-run`은 새 샘플용이며 기존 실행에는 실행별 ConfigMap을 사용합니다. [실행별 검사 및 패치 생성](../../srcs/kubernetes/ci-cd/config/README.md)에서 토픽·배속·보존 시간·오프셋을 대조합니다. 아래 기본 설치 예시는 새 실행을 기준으로 합니다.

새 재생을 준비할 때 [추천 API의 실행별 대체 인기 목록 읽기 권한](../support/rustfs/README.md#추천-api의-실행별-대체-인기-목록)을 승인된 실행 ID와 UTC 시작일·종료일로 일괄 생성합니다. 기간 안의 기본 판본은 매일 권한을 바꿀 필요가 없습니다. 기간 연장이나 수정 판본은 해당 날짜만 추가 검토합니다.

[시험 재생 #283의 독립 배치와 NFS 복구](replay-283-1218.md)

## 실시간 웹 행동 판정

[Plane #216](https://explore-york-mask-involve.trycloudflare.com/team3/projects/81e08c8d-b01a-47e4-a7ab-8d97691bfccd/issues/4e5d131a-d881-4fd9-ad21-ddf02694dec3)의 `W4-216-infra-review-1219.zip`을 기준으로 [실시간 전용 원본](../../srcs/kubernetes/live-spark-decision/decision.yaml)을 관리합니다. 기존 `default/live-spark-decision` 한 개를 교체하는 구성입니다. 재생용 `spark-decision`, nov-full 오버레이, SparkApplication과 배포 경로가 다릅니다. CI는 이 경로를 검사만 하며 자동 배포하지 않습니다.

| 항목 | 실시간 판정 설정 |
|---|---|
| 입력 | `--live-action-clock`, 트리거 100ms, 최대 1,000건, 상태 파티션 2개 |
| 배치 | 드라이버 `k8s-02`, 실행기 `k8s-03`. 변경 불가 ConfigMap `live-decision-resources-216-k03-v1`을 참조합니다. |
| CPU 요청 | 드라이버 1코어, 실행기 1개에 2코어 |
| Spark | wholeStage 비활성화, factoryMode `NO_CODEGEN`, locality.wait 0s |
| RustFS | S3A keepalive 활성화, 연결 시작 제한 2s, idle 180s, TTL 900s |
| 이미지 | 드라이버와 실행기 모두 `spark-stream-sha-94cecde`의 동일한 다이제스트 사용. Kafka fetch 대기 50ms는 [#360](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/360)의 코드에 포함 |

**검증 범위** 12월 19일의 Kafka→Redis p95 2.369초는 데이터팀이 기존 이미지와 `live-decision-fetch50-1219` 코드 마운트로 측정한 값입니다. 새 원본은 Python 덮어쓰기를 제거했습니다. 이전 이미지만 복원하면 50ms 설정이 사라집니다.

저장소 루트에서 `kubectl kustomize infra/srcs/kubernetes/live-spark-decision`과 `python -B -m unittest infra.test.live_decision_test`로 로컬 검증합니다. 운영 전환에는 별도 승인이 필요합니다.

1. 기존 Service `live-decision-driver`, 계정 `decision-driver`, 노드 `k8s-02`, `team5-dockerhub`, `delta-storage`, `delta-rustfs-credentials`, PVC `delta-state`를 대조합니다. `live-web-20261214-run`의 토픽·오프셋·배속과 `nov-full-20261212-run`의 보존 시간을 확인합니다. 판단 ID, `live-inline-v2` 체크포인트, PVC 하위 경로가 다르면 중단합니다.
2. 기존 정의와 코드 마운트를 보관하고 중단 시간을 조율합니다. 승인 후 동일 이름의 Deployment만 Recreate로 교체합니다. 같은 토픽에 두 번째 판정기를 띄우지 않습니다. 전용 ConfigMap은 불변이므로 수정 시 새 이름과 참조를 함께 반영합니다.
3. 새 드라이버와 실행기의 이미지·CPU·JAR 마운트, 드라이버 인수와 체크포인트 재개, 정제 토픽 진행을 확인합니다. `live-cp-81e6d0ad1c`의 `manager.jar` SHA-256은 `81e6d0ad1ced17cee55729fcbe19cb57aac2d5e4f6b086c338f35640189b2ed2`입니다. 이미지 안의 `/opt/data06/{refined,replay_policy,redis_kafka}.py` 해시를 ZIP의 `vm-evidence.json` 중 `dev_files_sha256`과 대조합니다. 실패하면 이전 이미지·코드 마운트·자원 설정을 함께 복구하고 체크포인트는 보존합니다.

## Spark 행동 판정

> 2026-12-16 공용 `spark-decision`은 `nov-full-20261212-run`을 사용한다. 이 실행에는 아래 기본 설치 명령을 적용하지 않는다. [판정 이미지 전환 절차](../../srcs/kubernetes/overlays/spark-nov-full/README.md)에서 실행별 설정과 기존 코드 마운트 제거 방법을 확인한다.

`spark-decision`은 `dev`의 `stream.py --stage decision --continuous`로 원본 Kafka 토픽을 읽고 상태·거부 사유·원본 오프셋을 정제 토픽의 같은 파티션 번호에 발행합니다. `dev`의 기본 설정은 Spark 상태 저장, Kafka 트랜잭션 발행, 1초 트리거, 트리거당 최대 1,000개 오프셋입니다. 드라이버는 1.5 vCPU·3 GiB, 실행기 2개는 각각 2 vCPU·4 GiB를 요청합니다. 판정 작업 한 벌의 합계는 **5.5 vCPU·11 GiB**입니다. [판정 YAML](../../srcs/kubernetes/spark/decision.yaml) · [공통 Spark 자원](../../srcs/kubernetes/spark/resources.yaml) · [dev 판정 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/data-pipeline/data06/refined.py)

1. 아래 Delta 적재 절의 `seonghyeonjo2/final-project:spark-stream-v1` 이미지, `delta-state` 공유 PVC, `delta-rustfs-credentials` Secret을 준비합니다. 드라이버·실행기가 같은 PVC의 `/state`와 RustFS에 접근해야 합니다. [이미지와 저장소 준비](#kafka--delta-적재)
2. 같은 네임스페이스의 `redis-consumer-run` ConfigMap에 `RUN_ID`, `ACTION_TOPIC`, `REFINED_TOPIC`, `DATA06_REPLAY_SPEED`를 지정합니다. 실행 ID는 영문 소문자·숫자·하이픈으로 구성하고, 서로 다른 두 토픽을 같은 파티션 수로 미리 만듭니다. 하나의 정제 토픽에는 판정 드라이버를 하나만 실행합니다.
3. `NS`를 Redis 컨슈머와 같은 네임스페이스로 지정하고 `infra/`에서 아래 명령을 실행합니다. 실행기 2개가 뜨고 원본 이벤트가 들어온 뒤, 정제 토픽을 `read_committed`로 읽어 `run_id`, `status`, `origin_partition`, `origin_offset`을 확인합니다.

```sh
kubectl -n "$NS" apply -f srcs/kubernetes/spark/resources.yaml -f srcs/kubernetes/delta/storage.yaml -f srcs/kubernetes/spark/decision.yaml
kubectl -n "$NS" logs -f deployment/spark-decision
```

실행기는 `kubectl -n "$NS" get pods -l app=spark-decision-executor`로 확인합니다. 처리 위치와 판정 상태는 `s3a://team5-shop-test/checkpoints/data08-crossvm/split/<RUN_ID>/decision-spark-checkpoint/`에, 판정 규칙과 체크포인트 위치를 기록한 파일은 PVC의 `/state/split/<RUN_ID>/`에 보관합니다. 재시작할 때는 같은 실행 ID·토픽·저장 경로·판정 규칙을 사용합니다. 이전 환경에서 이어갈 때는 해당 실행의 체크포인트와 PVC 상태 파일을 함께 준비합니다. [dev 드라이버 재시작 기록](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/data-pipeline/docs/week3-08-rustfs-crossvm-20261203/driver-restart.json)

## Kafka → Redis 피처 컨슈머

[컨슈머 Deployment](../../srcs/kubernetes/redis-consumer/deployment.yaml)는 재생용 정제 토픽을 읽어 단일 Redis VM의 DB0에 기록합니다. 이미지는 `dev`의 `data-pipeline/data06/Dockerfile`에서 빌드한 `seonghyeonjo2/final-project:data06-v1`입니다. 같은 네임스페이스의 `frontend-env` Secret에서 인증 정보가 포함된 Redis 접속 주소(`REDIS_URL`, 대상 `192.168.0.233:6379`)만 읽습니다. 컨슈머는 `--redis-direct`로 동작하며 사용자 상태와 관심 피처의 저장 형식을 모두 `compressed`로 지정합니다. 이 Deployment에는 CPU·메모리 요청값이 명시되어 있지 않습니다. Spark의 드라이버·실행기는 행동 판정과 Delta 적재에 각각 배정됩니다.

**압축 호환성 확인.** 현재 매니페스트는 관심 피처를 압축해서 쓰지만, 기준 커밋 `0331c73`의 FastAPI 관심 목록 판독 코드는 기존 리스트를 읽습니다. 재생을 시작하기 전에 배포할 `api-v1`이 압축된 관심 목록을 가진 사용자에게 추천을 반환하는지 확인합니다. 이미 압축한 실행을 기존 형식으로 돌릴 때는 저장된 세대도 변환해야 합니다. [웹 판독 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/web/recommendation_api/online_features/__init__.py) · [팀의 형식 전환·복구 기록](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/docs/week3-04-review-20261203/README.md)

배포 전에 같은 네임스페이스에 `redis-consumer-run` ConfigMap을 준비합니다. `RUN_ID`는 판정 작업과 같은 재생 ID, `ACTION_TOPIC`과 `REFINED_TOPIC`은 해당 실행에 사용할 원본·정제 토픽입니다. `DATA06_REPLAY_SPEED`는 재생·복구 작업과 같은 배속을 지정합니다. Redis 복구 완료 표시를 확인한 뒤 피처 쓰기를 시작합니다. 컨슈머 교체 시 기존 writer의 처리를 종료하고, 기존 오프셋 저장 방식이 SQLite라면 Kafka 그룹의 재시작 위치를 먼저 맞춥니다.

`infra/`에서 `kubectl -n "$NS" apply -f srcs/kubernetes/redis-consumer/`로 배포합니다. 재시작 후 같은 그룹의 Kafka 오프셋을 이어받으려면 같은 재생 ID를 유지합니다. 초기 복제 수는 1개이며 최대 배속 시험에서 소비 지연과 CPU·메모리를 측정해 조정합니다.

## Kafka → Delta 적재

같은 재생의 원본·정제 Kafka 토픽을 읽어 내부 RustFS 버킷 `team5-shop-test`에 저장합니다. `dev` 커밋 `0331c73`의 `stream.py --stage delta --continuous`와 기존 Delta 병합 로직을 사용합니다. Kubernetes 이미지에서는 테이블 이름에 따라 아래 세 경로를 선택합니다. [dev 적재 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/data-pipeline/data06/refined.py#L998) · [저장 경로 설정](../../srcs/kubernetes/delta/storage.yaml)

| 버킷 안의 경로 | 이 작업이 저장하는 테이블 |
|---|---|
| `bronze/shop_events/<실행ID>/` | 원본 행동 `bronze_behavior`, 기존 도구용 `raw` |
| `silver/shop_events/<실행ID>/` | 정제 행동 `silver_behavior`, 호환용 `refined`, 거부 기록 `rejected` |
| `gold/session_features/<실행ID>/` | 학습용 세션 피처 `gold_session_feature` |
| `checkpoints/data08-crossvm/layered-delta-v1/split/<실행ID>/delta-checkpoint/` | 두 Kafka 토픽의 처리 위치와 Spark 커밋 기록 |

**배포 준비**

1. `DEV_ROOT`를 커밋 `0331c7317a2eeb65b13cafcff90fe4b991eaf3aa`의 팀 저장소 체크아웃 경로로 지정합니다. 아래 명령은 현재 인프라 브랜치의 `infra/`에서 실행합니다. 판정·Delta 적재·재생기는 `seonghyeonjo2/final-project:spark-stream-v1`을 공유합니다. 로컬 태그 `team5/data06-delta:0331c73-medallion`은 일 마감 이미지의 빌드에 사용합니다.

   ```sh
   docker build -t team5/data06-dev:0331c73 -t seonghyeonjo2/final-project:data06-v1 -f "$DEV_ROOT/data-pipeline/data06/Dockerfile" "$DEV_ROOT"
   docker build -t team5/data06-delta:0331c73-medallion -t seonghyeonjo2/final-project:spark-stream-v1 srcs/kubernetes/delta
   ```

2. RustFS의 `team5-spark-delta` 계정에는 기존 Silver·체크포인트 정책과 **Bronze·Gold 경로 정책**이 필요합니다. 추가 정책 파일을 이 계정에 연결하고 드라이버와 실행기가 `192.168.0.83:9000`에 접근할 수 있게 합니다. 이 정책은 RustFS에서 관리합니다. [추가 권한](../../srcs/support/rustfs/delta-layer-access.json) · [기존 Spark 계정 정책](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/docs/week3-08-rustfs-crossvm-20261203/rustfs-policy-after.json)
3. 빌드한 `data06-v1`과 `spark-stream-v1`을 팀 레지스트리에 게시한 뒤 배포합니다. 배포할 네임스페이스에 `redis-consumer-run` ConfigMap의 `RUN_ID`, `ACTION_TOPIC`, `REFINED_TOPIC`을 준비합니다. `delta-state`는 드라이버·실행기가 함께 마운트할 수 있는 ReadWriteMany PVC입니다. 이미지 사용자 UID 185가 `/state/split/<실행ID>`에 피처 정의와 체크포인트 위치 확인 파일을 기록할 수 있어야 합니다. `delta-rustfs-credentials` Secret에는 팀 Spark 계정의 JCEKS를 `rustfs-spark.jceks` 키로 넣습니다. 파일의 자격 증명 별칭은 `fs.s3a.access.key`, `fs.s3a.secret.key`입니다.

**실행과 확인** — 배포 네임스페이스를 `NS`로 지정한 뒤 다음을 실행합니다. 드라이버 1개가 실행기 2개를 생성합니다. 요청량은 드라이버 1.5 vCPU·3 GiB, 실행기당 2 vCPU·4 GiB입니다. 트리거는 30초, 한 번에 읽는 두 토픽의 오프셋은 합산 최대 4,000개입니다.

```sh
kubectl -n "$NS" apply -f srcs/kubernetes/spark/resources.yaml
kubectl -n "$NS" apply -f srcs/kubernetes/delta/storage.yaml
kubectl -n "$NS" apply -f srcs/kubernetes/delta/deployment.yaml
kubectl -n "$NS" logs -f deployment/delta-loader
```

새 실행은 그 실행의 원본·정제 토픽으로 시작합니다. 첫 데이터가 들어오면 로그의 `DATA06_CHECKPOINT`와 `DATA06_S3_MERGE`를 확인하고, 각 테이블 경로의 `_delta_log/`에 커밋이 생겼는지 확인합니다. 재시작할 때는 실행 ID·토픽·테이블 경로·체크포인트·PVC를 함께 유지합니다. 기존 단일 경로의 테이블을 옮길 때는 새 실행으로 처음부터 적재하거나, 기존 테이블과 체크포인트를 함께 이관합니다. 복구·후속 배치가 테이블을 읽을 때도 위 표의 실행별 경로를 사용합니다.

## 이벤트 재생 수동 실행

`event-replay` Job을 생성하면 기존 이미지의 `reco.replay_parquet`가 Parquet 한 파일을 끝까지 읽어 원본 Kafka 토픽에 발행하고 종료합니다. Kafka 키는 Spark 행동 판정과 같은 사용자 ID입니다. Job은 CPU 1 vCPU와 메모리 256Mi를 요청합니다. [Job YAML](../../srcs/kubernetes/replay/job.yaml) · [dev 재생기](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c7317a2eeb65b13cafcff90fe4b991eaf3aa/data-pipeline/reco/replay_parquet.py)

1. Spark 판정과 같은 네임스페이스를 `NS`로 지정합니다. `redis-consumer-run`의 `RUN_ID`, `ACTION_TOPIC`, `DATA06_REPLAY_SPEED`가 실행할 재생과 일치하는지 확인하고 해당 원본 토픽을 준비합니다. 독립된 새 재생에는 새 실행 ID와 토픽을 사용합니다. 실행 중인 판정·Redis 컨슈머·Delta 파드는 시작할 때 ConfigMap을 읽으므로, 설정을 바꿨다면 새 설정으로 기동한 뒤 재생합니다.
2. `delta-state` PVC의 `releases/<RUN_ID>/workload.parquet`에 입력 파일을 준비합니다. 파드에서는 `/input/events.parquet`로 읽습니다. 다른 파일을 쓸 때는 Job 사본의 `subPathExpr`에 PVC 기준 상대 경로를 적습니다. 입력은 이벤트 시각·원본 파일명·원본 행 번호 순으로 정렬한 Parquet이어야 합니다.
3. 전체 파일을 발행하려면 `REPLAY_YAML=srcs/kubernetes/replay/job.yaml`로 지정합니다. 특정 시간대만 발행하려면 아래 211번 예시처럼 시작 시각(포함)과 종료 시각(제외)을 넣은 사본을 사용합니다. `infra/`에서 선택한 파일로 Job을 한 번 생성합니다.

```sh
kubectl -n "$NS" create -f "$REPLAY_YAML"
kubectl -n "$NS" logs -f job/event-replay
kubectl -n "$NS" get job event-replay
```

마지막 `kafka_acknowledged` 로그의 `emitted`를 예상 건수와 대조하고 Job의 `Complete` 상태를 확인합니다. 일 마감은 Spark 판정과 Delta 적재가 해당 범위의 오프셋까지 처리한 뒤 진행합니다.

Job 이름은 네임스페이스마다 `event-replay`로 고정합니다. 다음 입력을 재생할 때는 이전 Job의 종료 상태와 로그를 확인한 뒤 `kubectl -n "$NS" delete job event-replay`로 정리하고 새 Job을 생성합니다. 중간에 실패하면 이미 발행된 이벤트가 남을 수 있습니다. 재생기에는 파일 내 발행 위치를 복원하는 체크포인트가 없으므로 원본 토픽의 발행 범위를 확인하고 다음 입력 범위를 정합니다. 웹의 공용 Redis 재생 시계와 날짜 경계에서의 일시정지는 `dev` 재생기의 별도 대화형 모드에서 제공합니다.

### 211번 시험 · 11월 1일 10분 재생

2026년 12월 7일 `default`에서 `nov-sample-01`을 10배속으로 실행했습니다. `event-replay`는 10:52:47~10:53:42 KST에 원본 21건의 Kafka 발행을 확인하고 완료했습니다. 마지막 Gold 커밋은 10:54:13 KST였습니다. [실행 설정](../../srcs/kubernetes/onprem/redis-consumer-run.yaml) · [Job 로그·파티션별 건수·Delta 버전](211-nov-sample-01.json)

| 확인 대상 | 확인한 결과 |
|---|---|
| Kafka 원본 → 정제 | `nov-sample-01-actions` 21건, `nov-sample-01-refined` 21건. 두 토픽 모두 파티션 3개·복제 계수 3입니다. 정제 21건은 모두 `accepted`였고, 원본 파티션·오프셋이 1:1로 일치했습니다. |
| RustFS Delta | `team5-shop-test`의 해당 실행 경로에서 Bronze v3, Silver v2, Gold v2가 각각 21행이었습니다. 각 버전에서 유효한 데이터 파일을 기준으로 집계했습니다. |
| Spark 드라이버·실행기 | 검수 시 판정과 Delta 적재 앱에 각각 드라이버 1개·실행기 2개가 `Ready`였습니다. 서로 다른 워커의 파드 6개에서 UID 185로 같은 입력 파일, 상태 디렉터리 쓰기 권한, 각 앱의 RustFS 체크포인트 접근을 확인했습니다. |

**같은 10분 구간을 재현하는 방법.** 새 실행 ID와 전용 원본·정제 토픽을 준비하고 `DATA06_REPLAY_SPEED=10`으로 설정합니다. 같은 입력 파일을 새 실행의 PVC 경로에 둡니다. 두 Spark 앱이 새 설정으로 준비되면 `infra/`에서 아래 명령으로 시간 범위를 넣은 Job 사본을 만듭니다. 같은 셸에서 위의 `kubectl create` 명령에 이 사본을 사용합니다. [공유 PVC 정의](../../srcs/kubernetes/onprem/delta-state-nfs.yaml) · [재생 토픽 설정](../../srcs/ansible/playbooks/kafka-replay-topics.yml) · [내부망 운영 문서 05](http://192.168.0.101:8080/apps/files/files/2848?dir=/share/infra-cho/week3/%EC%BF%A0%EB%B2%84%EB%84%A4%ED%8B%B0%EC%8A%A4_%EC%9A%B4%EC%98%81&editing=false&openfile=true)

```sh
REPLAY_YAML=$(mktemp)
kubectl patch --local -f srcs/kubernetes/replay/job.yaml --type=json \
  --patch='[
    {"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--start"},
    {"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"2019-11-01T00:00:00Z"},
    {"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--end"},
    {"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"2019-11-01T00:10:00Z"}
  ]' -o yaml > "$REPLAY_YAML"
```

**저장 공간과 보관 기간.** `delta-state`는 `k8s-01`(`192.168.0.229`)의 `/srv/nfs/delta-state`를 NFSv4.1로 공유합니다. 전용 `/dev/sdb`는 10 GiB(ext4)이고, `ReadWriteMany` PVC는 9 GiB로 `Bound`였습니다.

| 보관 대상 | 이번 실행에서 확인한 크기 |
|---|---:|
| NFS 입력 `releases/nov-sample-01/workload.parquet` 전체 파일 | 55,048,089 B (52.50 MiB) |
| RustFS 판정 체크포인트 | 224,651 B |
| RustFS Delta 적재 체크포인트 | 4,678 B |

같은 크기의 입력 사본을 14개 보관하면 NFS 입력에 약 735 MiB가 필요합니다. RustFS 체크포인트 두 개는 이번 10분 구간에서 합계 229,329 B였습니다. 더 긴 재생의 체크포인트 용량은 해당 실행에서 다시 측정합니다.

입력 파일, PVC의 실행별 상태 파일, RustFS 체크포인트는 **검수 완료와 마지막 사용 중 늦은 시점부터 14일 더 보관**합니다. 여러 실행이 같은 파일을 참조하면 마지막으로 사용한 실행까지 계산합니다. 14일이 지난 뒤 실행 ID별로 정리 대상을 확인합니다. PV의 `Retain`은 PVC 해제 후에도 볼륨 데이터를 유지하는 설정입니다.

## 재생 하루 마감

UTC 하루치 재생이 끝나고 Kafka에서 Delta까지 처리된 시점에 [일 마감 Job](../../srcs/kubernetes/day-close/job.yaml)을 한 번 생성합니다. 품질 검사 → 대체 인기 목록 집계 → RustFS 게시 순서입니다. 입력은 앞의 Delta 적재 작업이 쓴 `silver/shop_events/<실행ID>/silver_behavior`입니다. 품질 검사와 집계는 완료 기록에 명시된 같은 Delta 버전을 읽습니다. [dev 품질 검사](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data09/daily_quality_batch.py) · [dev 목록 생성·게시 규칙](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data09/FALLBACK_POPULARITY.md)

| 단계 | 파드 안에서 수행하는 작업 | CPU·메모리 요청량 |
|---|---|---|
| `quality` | UTC 하루의 필수 검사 10개와 분포 검사 6개를 수행해 공유 볼륨에 감사 결과를 기록합니다. 차단 항목이 있으면 Job이 실패하고, 경고만 있으면 집계로 진행합니다. | 2 vCPU / 5 GiB |
| `rank` | 10월 Parquet와 고정 버전 Silver에서 최근 7일의 고유 구매자 수로 전체·카테고리별 상품 순위를 구합니다. 이 기간 중 11월 데이터는 같은 재생 실행의 Silver에 누적돼 있어야 합니다. 게시할 JSON과 SHA-256을 함께 보관합니다. | 2 vCPU / 4 GiB |
| `publish` | `team5-shop-test/fallback/<실행ID>/`에 목록과 체크섬을 올린 뒤 `manifest.json`을 갱신합니다. | 100m / 256Mi (매니페스트 요청값) |

세 단계는 한 파드에서 순차 실행합니다. Spark는 `local[2]`로 실행하므로 이 Job을 위해 예약하는 최대 요청량은 **2 vCPU / 5 GiB**입니다. 품질 검사 기준은 하루치 6,395,377행에서 기록한 최대 RSS 4.29 GiB입니다. [자원 산정 근거](../architecture/cost/AWS·홈서버_Kubernetes_비용_계산.md)

**이미지 준비.** 앞 절의 Delta 이미지를 먼저 빌드합니다. `infra/`에서 `DEV_ROOT`를 커밋 `0331c7317a2eeb65b13cafcff90fe4b991eaf3aa`의 팀 저장소 경로로 지정한 뒤 실행합니다. 일 마감 Job은 `seonghyeonjo2/final-project:daily-batch-v1`을 사용합니다.

```sh
docker buildx build --load --build-context "team-dev=$DEV_ROOT" -t seonghyeonjo2/final-project:daily-batch-v1 srcs/kubernetes/day-close
```

첫 배포라면 `docker push seonghyeonjo2/final-project:daily-batch-v1`로 위에서 빌드한 이미지를 워커가 받을 수 있게 합니다.

**실행 입력.** Job을 Delta 적재와 같은 네임스페이스에 생성합니다. 기존 `delta-state` RWX PVC, `delta-storage` ConfigMap, `delta-rustfs-credentials` Secret을 사용합니다. PVC에서 UID 185가 읽고 쓸 수 있어야 하며 파일 잠금과 같은 파일시스템 안의 원자적 이름 변경을 지원해야 합니다. 게시 컨테이너에는 별도의 `fallback-publisher` Secret으로 `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`를 제공합니다. 이 계정에는 `fallback/<실행ID>/` 객체의 조회·조건부 쓰기 및 없는 객체를 판별할 수 있는 목록 권한이 필요합니다.

`job.yaml`을 작업용 파일에 복사한 뒤 `spec.template.metadata.annotations`의 첫 네 값을 채웁니다. `run-id`는 Delta 적재 실행 ID, `utc-day`는 마감할 데이터 날짜(`YYYY-MM-DD`), `completion-file`은 공유 볼륨의 검증된 `/state/.../processing-complete.json`, `october-parquet`은 기존 10월 기준 Parquet의 `/state/...` 또는 Spark 계정이 읽을 수 있는 `s3a://...` 경로입니다. 완료 기록은 해당 실행의 원본·정제 오프셋 범위와 Silver 버전을 담고, `complete_before_utc`가 마감일 다음 날 00:00 UTC 이상이어야 합니다. [dev 완료 기록 생성 코드](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data06/session_outcomes.py#L131)

```sh
job=$(kubectl -n "$NS" create -f "$DAY_CLOSE_YAML" -o name)
kubectl -n "$NS" get "$job"
kubectl -n "$NS" logs "$job" -c quality
```

결과는 `/state/day-close/<실행ID>/<UTC날짜>/r<revision>/` 아래에 보관합니다. `quality/attempt-<attempt>/verification.json`에서 차단 원인을 확인하고, 원본 또는 적재 결과를 바로잡은 뒤 새 완료 기록과 증가시킨 `attempt`로 다시 제출합니다. 게시만 실패했으면 같은 입력·시도·수정 번호로 제출해 `staged/popular.json`과 체크섬을 재사용합니다. 이미 준비하거나 게시한 목록을 다른 입력으로 정정할 때는 `revision`을 올립니다. Job의 범위는 일 마감과 대체 목록 게시까지입니다. 원본 수정·재적재와 모델 학습 요청은 별도 작업입니다.

## Airflow 공통 재학습 DAG

Airflow 서버 한 파드가 `common_model_retraining`을 등록하고 KubernetesExecutor가 실행할 태스크마다 워커 파드를 하나씩 생성합니다. 현재 DAG는 호출 측의 학습 요청으로 시작합니다. 일 마감 Job과 재학습 DAG는 각각 실행합니다. [배포 준비·DAG 실행 방법](../airflow/README.md) · [Kubernetes 매니페스트](../../srcs/kubernetes/airflow/components.yaml)

## MLflow 추적 서버

학습 파드는 같은 네임스페이스의 `http://mlflow:5000`으로 실험과 모델 버전을 기록합니다. MLflow는 추적 정보를 외부 PostgreSQL에, 모델 파일을 RustFS의 `s3://team5-shop-test/rec/`에 저장합니다. [이미지·Secret 준비와 배포 방법](../mlflow/README.md) · [Kubernetes 매니페스트](../../srcs/kubernetes/mlflow/components.yaml)
