# 서비스 배포 검증과 실패 복구

## 활성화 전 점검

[CD 잡](../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile)의 일괄 배포 경로에 적용한다. 단일 이미지 명령과 직접 실행한 동기화는 이 보호 범위에 들지 않는다. 초기 설치는 별도로 한다. 실제 클러스터 검증 전에는 CD_APPLY_ENABLED와 CD_STREAM_ENABLED를 켜지 않는다.

1. 각 앱의 자동 동기화를 끈다. 마지막 배포 이력과 현재 Argo CD source가 일치하고 기존 서비스도 검사에 통과해야 한다. 실행 중인 컨테이너와 초기화 컨테이너 모두 digest가 필요하다. 런타임이 이미지 인덱스 대신 다른 digest를 보고하면 중단한다.
2. [잠금 정책](../../srcs/kubernetes/ci-cd/argocd/release-lock.yaml)은 admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy 지원과 별도 관리자 설치가 필요하다. CD에는 default의 team5-release-lock 조회·패치, Job·Pod 생성의 서버 dry-run, 대상 조회와 파드 exec 권한이 필요하다. 잠금 초기화 명세를 진행 중에 다시 적용하지 않는다.
3. 배포 실행은 서비스에 필요한 슬롯만 점유하고 해당 범위의 작업 상태를 검사한다.
4. 잠금은 default에서 정책에 지정된 이름·라벨의 신규 Job과 app=airflow-task 파드 생성을 거부한다. 요청을 대기열에 넣지 않는다. 정기 실행의 실패·재시도 가능성을 고려해 배포 시간을 조율한다. 다른 이름이나 외부 실행기, 이미 통과한 요청까지 차단하는 전역 잠금은 아니다.

## 서비스별 배포 허용·대기·차단 (10-4)

[배포 정책](../../srcs/kubernetes/ci-cd/argocd/deployment_policy.py)은 검증된 배포 계획에서 대상을 고른다. [상태 검사](../../srcs/kubernetes/ci-cd/argocd/policy_checks.py)는 잠금을 잡기 전에 전체 후보를 검사하고, 각 앱의 변경 직전에 해당 앱을 다시 검사한다. Jenkins에서 `.ci-results/deployment.jsonl`의 `policy`와 `policy-result`를 보면 서비스별 판정과 묶음 판정을 구분할 수 있다.

| 판정 | 기준과 동작 |
|---|---|
| ALLOW 허용 | 실제 동기화 대상 전부와 해당 잠금 범위의 조건이 통과하면 기존 검증·배포 절차로 진행한다. |
| WAIT 대기 | 진행 중인 작업, 처리 지연, 추가 파드 자원 부족이 확인됐다. 첫 변경 전에는 종료 코드 75로 종료하고 Jenkins에 ABORTED로 남긴다. 배포 성공 이력은 갱신하지 않는다. 자동 재검사를 활성화하면 저장된 후보를 예약 실행에서 다시 검사한다. |
| BLOCK 차단 | 필수 안전 조건 실패, 관측값 누락·형식 오류, 조회 실패, 필수 승인 부재 중 하나라도 있으면 차단한다. 차단 사유가 대기 사유보다 우선한다. |

- 동기화 대상 중 하나가 대기 또는 차단이면 잠금 획득 전에 전체를 중단한다. 이미 변경을 시작한 뒤 조건이 깨지면 후속 배포를 중단하고 기존 복구 절차를 따른다. 워커를 복구하기 전에도 해당 워커의 처리 상태를 다시 검사한다.
- 수동 관리 리소스, 비활성 Spark 프로필, 스트리밍 비활성 또는 이미지 미지정, 일 배치 제어 이미지 미지정은 `excluded`로 기록하고 동기화 대상에서 뺀다. 다른 대상의 판정에는 영향을 주지 않는다. 남은 대상이 없으면 SKIP으로 기록하고 잠금을 잡지 않는다.

| 대상 | 변경 전 요구 조건 |
|---|---|
| 프론트·백엔드 | 현재 Ready와 Available이 각각 2개 이상이어야 한다. 배포할 HPA의 최소 수는 2개 이상이어야 하며 Deployment에서 복제 수를 고정하지 않는다. RollingUpdate의 최대 중단 0개, 추가 1개, 준비 유지 10초 이상, 종료 유예 60초 이상과 추가 파드의 CPU·메모리 요청량을 확인한다. |
| Cloudflare 터널 | 승인과 함께 가용 복제본 2개 이상 및 2개 이상을 유지하는 롤링 구성이 필요하다. 이 조건을 충족하지 못하면 해당 커밋의 점검 시간 안에서만 승인된 변경을 허용한다. |
| 장바구니·구매 전환 워커 | 각 워커가 1개이며 작업 마무리를 지원해야 한다. Redis 응답 또는 Kafka 파티션별 지연 지표를 확인한 뒤 기존 작업의 완료 신호를 기다린다. |
| Redis 컨슈머·Spark·Delta·피드백 적재 | 단일 Recreate 작성자, 실행 ID와 유효한 처리 위치, 재생 종료, 일 마감 차단 기록 없음, 미커밋 배치와 Kafka 지연 없음을 확인한다. 재생 실행은 `CD_STREAM_RUN_ID`를 사용하고 피드백은 `feedback-bronze-1216`을 사용한다. 기존 스트리밍 보호 검사도 유지한다. |
| Spark Operator | 각 SparkApplication이 이미 일시정지 상태이고 관련 파드가 실행 중이지 않아야 한다. 재생 종료와 승인을 확인하고 일시정지를 유지한다. |
| Airflow·학습 이미지 | 재생 종료, 일 마감 차단 기록 없음, DAG와 태스크 및 재학습 종료를 확인한다. 학습 이미지 변경도 Airflow 앱 전체가 동기화되므로 같은 검사를 거친다. |
| 재생기·일 배치·제어 태스크 | 재생 종료와 일 마감 차단 기록 없음을 확인한다. 일 배치와 제어 태스크는 DAG 종료도 확인한다. 다음 실행의 템플릿만 갱신한다. |
| MLflow | 재학습과 실행 중이거나 예약된 추적 실험이 없어야 한다. 실험 목록을 전부 확인할 수 없으면 차단한다. |

Cloudflare와 Spark Operator의 승인은 `CD_DISCORD_APPROVAL_ENABLED=true`일 때 같은 Jenkins 빌드, 커밋, 후보 및 계획에 대해 기록한 승인만 인정한다. 승인 유효 시간은 6시간이다. 터널 점검 시간은 관리자가 `CD_TUNNEL_WINDOW` 환경변수에 JSON 객체로 지정한다. `commit`에는 전체 커밋 SHA, `start`와 `end`에는 시간대를 포함한 ISO 8601 시각을 넣는다. 시작 시각을 포함하고 종료 시각은 제외한다.

[작업 상태 조회](../../srcs/kubernetes/ci-cd/argocd/activity_probe.py)는 기존 컨테이너에서 읽기 전용으로 실행한다. 재생 시계가 없거나 읽는 도중 실행이 바뀌면 차단한다. 수동 정지와 일 마감 대기도 재생 진행 중으로 본다. 웹 자원 산정에는 노드와 모든 네임스페이스의 파드 목록 조회 권한이 필요하다. 요청량 비교만으로 실제 스케줄링을 보장할 수 없다. 워커의 새 입력 유입 차단과 신규 이벤트의 최종 저장 확인은 별도 검증이 필요하다.

## 서비스별 잠금 (10-5)

| 대상 | 잠금 범위 | 대기 조건 |
|---|---|---|
| 프론트·백엔드·Cloudflare | 각 서비스 전용 | 해당 서비스의 배포 조건과 잠금 점유를 확인한다. |
| 장바구니 워커 | 장바구니와 Redis | 기존 처리와 Redis 복구가 끝나야 한다. |
| 구매 전환 워커 | 구매 전환 | 미처리 요청과 Kafka 지연이 없어야 한다. |
| 재생기·일 배치·Redis 컨슈머·Spark·Delta·피드백 적재·Spark Operator | 파이프라인과 Redis, Airflow | 공유 작업의 Job·태스크·재학습 종료와 서비스별 조건을 확인한다. |
| Airflow·일 배치 제어 이미지 | 파이프라인과 Redis, Airflow | 스케줄러와 작업 입력에 영향을 주는 공유 작업의 종료를 확인한다. |
| ML 학습 이미지 | Airflow | 학습 이미지 변경도 Airflow 앱 전체를 동기화하므로 해당 앱의 잠금 세 개를 함께 잡는다. |
| MLflow | MLflow와 Airflow | 추적 실험과 재학습, 기본 Airflow 태스크가 종료돼야 한다. |

프론트와 백엔드 이미지가 워커 이미지도 교체하는 후보라면 워커 잠금을 함께 잡는다. 재생이나 재학습만 진행 중이면 웹·API 교체 자체는 허용된다. 장바구니 워커의 처리 중인 작업이 끝나지 않거나 Redis 복구가 진행 중이면 해당 웹 후보는 대기한다.

후보의 잠금 슬롯은 하나의 JSON Patch에서 획득한다. 패치는 ConfigMap UID, 잠금 형식 및 대상 슬롯의 기존 소유자를 원자적으로 대조한다. 잠금이 이미 사용 중이면 후보를 대기 처리한다. 쓰기 직전 각 앱이 해당 슬롯을 여전히 소유하는지 확인한다. 다른 슬롯에 잠금이 걸려 있어도 서로의 소유자를 덮어쓰지 않는다. 현재 Jenkins 잡은 후보 실행을 순차 처리한다.

운영 반영 시 기존 CD 실행과 유지된 잠금이 모두 끝난 상태에서 기존 CD 진입을 중지하고 `owner`가 비어 있는지 확인한 뒤 새 잠금 매니페스트를 설치한다. 그다음 새 코드의 CD를 활성화한다. `owner: scoped-v1`은 형식 표시로 유지하며 슬롯 소유자는 개별 필드에만 기록한다. 작업 생성용 정책은 `default`에 적용된다. Jenkins는 차지한 작업 범위마다 해당 Job 또는 Pod의 서버 dry-run이 지정된 정책 사유로 거부되는지 확인한다.

## 대기 후보 자동 재검사 (10-6)

- `team5-cd`의 Jenkins 잡 환경에서 `CD_APPLY_ENABLED=true`와 `CD_RECHECK_ENABLED=true`를 함께 사용한다. 두 설정이 잡 시작 시점에 보여야 한다. Jenkinsfile이 처음 이 설정으로 실행되면 5분 주기 예약을 등록한다. 기본값은 비활성이다. 예약 실행은 후보가 없으면 체크아웃 전에 끝난다. 활성화 중 Jenkins 실행 기록은 최대 7일과 2,400건을 적용한다.
- 클러스터 설정이나 워크로드를 바꾸기 전에 배포가 대기하면 기존 CD 볼륨의 `pending-cd.json`에 후보 하나를 저장한다. 원본 CI 빌드, 후보, 계획 해시, 설정 해시, 최초 대기 시각과 재검사 횟수·사유가 남는다. 수동 재배포, 정책 차단, 변경이 시작된 뒤의 실패는 자동 재검사 대상에서 제외한다.
- 예약 실행은 잡에 전달된 후보 인자 없이 PVC에서 읽는다. 보관한 후보, 재생성한 계획, 배포 설정, 체크아웃 및 GitHub `dev` 최신 커밋을 대조한 뒤 서비스별 정책을 다시 검사한다. 새 `dev` 커밋이나 배포 설정 변경이 확인된 후보와 최초 저장 이후 24시간이 지난 후보는 폐기한다. 해당 변경 배포가 여전히 필요하면 최신 `dev`에서 CI로 대상과 이미지를 다시 검증한다.
- 동일한 후보·계획에 승인된 Discord 결정은 최초 승인 시각부터 6시간 동안 재사용한다. 만료 후에는 같은 후보에 새 승인이 필요하다. 예약 실행이 다시 대기하면 후보를 저장하고 대기 알림은 반복하지 않는다. 최종 성공은 실제 검증 후에만 배포 성공 이력에 기록한다.
- 잡은 후보를 읽을 때 저장소에서 꺼내고, 새로 기록된 변경 전 대기 결과만 다시 저장한다. 실패하거나 중단된 배포가 무한 반복되는 것을 막기 위한 동작이다. 실행 중 에이전트가 끊기면 Jenkins 결과와 배포 잠금을 확인한 뒤 재배포 여부를 판단한다.

## 워커 교체 전 작업 마무리 (10-7)

장바구니와 구매 전환 워커는 배포할 파드 설정과 현재 파드의 단일 복제본을 확인하고, 배포 시작 전에 기존 워커의 작업 수신을 멈춘다. 각 워커는 현재 파드 안의 신호 파일을 읽는다. CD는 파드 및 컨테이너 식별자와 같은 요청의 완료 응답을 대조한다. 프론트·API가 해당 워커와 같은 후보에 있으면 그 서비스를 교체하기 직전에도 워커의 응답을 다시 확인한다.

| 대상 | 작업 수신을 멈춘 뒤 확인하는 것 |
|---|---|
| 장바구니 워커 | 처리 중인 DB 트랜잭션이 종료될 때까지 기다린다. 이후 요청은 DB의 대기 목록에서 새 워커가 처리한다. |
| 구매 전환 워커 | 이미 가져온 작업의 API 처리, 실패 토픽 발행 확인과 Kafka 오프셋 커밋을 마친다. 이후 메시지는 Kafka에 남긴다. 교체가 취소되면 내부에서 앞서 받은 미수락 메시지 위치부터 다시 읽는다. |

각 워커의 대기 한도는 60초다. 교체 전까지 완료 응답을 못 받으면 동기화를 시작하지 않는다. 안전하게 요청을 해제한 경우 워커는 작업을 다시 받고, CD는 10-6의 대기 후보 정책을 따른다. 작업 처리 중 파티션 소유권이 바뀌어 미커밋 작업이 생기면 해당 요청은 완료로 인정하지 않는다.

쿠버네티스의 두 Deployment는 `Recreate`, 단일 복제본, 종료 유예 90초를 사용한다. 복구로 새 워커를 교체할 때도 같은 작업 마무리를 거친다. 동기화나 복구 결과가 불명확하면 관련 잠금과 요청을 유지한다. 이 경우 감사 기록의 `drain-requested`에 적힌 파드 UID와 요청, 현재 동기화 상태를 대조해 복구한다. CD 에이전트가 강제로 종료되면 수동 확인이 필요할 수 있다.

기존 이미지가 작업 마무리 신호를 지원하지 않으면 자동 교체를 차단한다. 첫 전환은 별도 점검 시간에 입력을 통제하고 기존 워커의 처리가 끝난 것을 확인한 뒤 지원 이미지를 설치한다. 이후에는 같은 보호 절차로 배포한다.

## 배포 결과 판정

[배포 제어기](../../srcs/kubernetes/ci-cd/argocd/rollout.py)는 모든 앱의 기준 상태를 먼저 읽는다. 변경 직전에 복구 순서를 기록한다. 각 동기화 결과와 실제 파드 수, 준비 상태, 실행 이미지 digest를 검사한다. [서비스 검사](../../srcs/kubernetes/ci-cd/argocd/service_probe.py)는 파드 내부에서 실행한다.

| 대상 | 확인할 결과 |
|---|---|
| 프론트 | 최소 2개 파드에서 상품 목록·CSS·상품 상세 응답 확인 |
| API | 최소 2개 파드에서 각각 신규 세션 홈과 상품 상세 추천을 검사하고 추천·구매 전환 모델의 버전과 묶음 해시가 유지되는지 확인한다. |
| 구매 전환 | 예측 요청은 저장될 수 있다. 기본은 CI에서만 예측한다. 격리된 시험 환경에서만 /run/cd-check/conversion.json을 제공해 확률과 모델을 대조한다. |
| 장바구니와 구매 전환 워커 | Redis 응답과 5분 넘게 밀린 장바구니 대기 건, Kafka 지연 조회 가능 여부와 오류 카운터 |
| 스트리밍 | [실행 보호 조건](../../srcs/kubernetes/ci-cd/README.md#스트리밍-배포-보호)에 따라 처리 위치 후퇴와 실행 변경을 검사한다. 신규 이벤트가 실제 저장소에 반영되는지는 별도 시험한다. |
| Airflow와 ML | API와 스케줄러 응답, 학습 파드 템플릿의 이미지와 커밋 일치 |
| MLflow | 상태 응답과 실험 목록 조회 |

신규 웹 세션의 홈에서는 `no_session`으로 인기 상품 1~3개와 `pop-…` 버전이 반환돼야 한다. 같은 세션으로 홈 상품을 차례로 조회한다. 해당 상품에 이웃이 없는 경우(`detail_no_neighbors`)에만 다음 상품을 시도한다. 최소 한 상품에서 현재 추천 모델 버전의 `item_neighbors` 결과가 나와야 하며, 대체 추천이거나 조회한 상품 자체가 결과에 포함되면 성공으로 인정하지 않는다. 모든 상품에 이웃이 없거나 저장소·모델 오류가 나면 배포 검사를 중단한다. 이 검사는 행동 이력이 있는 사용자의 홈 개인화 순위까지 검증하지 않는다.

배포용 SSH가 허용한 `service_probe.py` 본문과 Jenkins가 전달하는 본문이 다르면 같은 파일을 쓰는 다른 서비스 검사도 거절된다. 검사 파일 변경 시 진행 중인 배포가 끝난 뒤 신규 배포를 보류하고, 제어 서버의 검토된 검사 파일과 Jenkins에서 보낼 파일의 내용(LF 기준)이 일치하는지 확인한 후 재개한다.

웹과 API는 RollingUpdate 중 maxUnavailable 0, maxSurge 1, minReadySeconds 10을 적용한다. 추가 파드 한 개를 수용할 자원이 필요하다. 종료 유예는 60초다. Nginx는 10초 뒤 정상 종료를 요청하고 앱은 종료 전 15초 대기한다. 실제 무중단 여부는 별도 환경에서 교체 내내 연속 요청으로 확인한다.

## 배포 후 스트리밍 적재 검증 (10-8)

[로컬 Compose 구성](../../srcs/support/stream-release/compose.yaml)에서 Kafka, Redis와 Spark 실행 컨테이너를 분리한다. 내부 네트워크만 사용하고 호스트 포트를 공개하지 않는다. 저장소를 읽기 전용으로 연결하고, 전용 볼륨에 테스트 Delta 테이블과 체크포인트를 둔다. 이미 PC에 있는 Kafka·Redis·Spark 이미지를 사용한다.

[검증 스크립트](../../srcs/support/stream-release/verify_resume.py)는 두 실행에서 실제 팀 파이프라인의 행동 판정, Delta 적재, 피드백 적재와 Redis 소비자를 실행한다.

1. 빈 Delta 스냅샷과 Kafka의 시작 위치를 기준으로 Redis 준비 상태를 확인한 뒤 워커를 기동한다. 새 행동과 피드백을 Kafka에 1건씩 보낸다. 저장된 행과 Redis 상태, 커밋된 처리 위치를 기록한다.
2. 기존 실행 컨테이너를 끝내고 같은 볼륨을 연결한 새 컨테이너에서 워커를 시작한다. 기존 Spark 체크포인트와 Redis 상태를 확인한 뒤 새 행동과 새 피드백을 1건씩 보낸다.
3. 기존 행이 그대로 있고 새 이벤트가 `bronze_behavior`, `silver_behavior`, `bronze_feedback`에 정확히 한 번 들어갔는지 확인한다. Spark 체크포인트의 쿼리 ID가 유지되며 커밋과 Delta 버전이 증가해야 한다. Redis에는 같은 사용자의 두 이벤트와 조회 상품이 저장되고 Kafka 소비 그룹이 다음 처리 위치를 기록해야 한다. Redis가 커밋한 데이터 위치와 Spark가 기록한 토픽 끝 위치는 별도로 확인한다. Kafka 트랜잭션 제어 레코드는 소비자에게 이벤트로 전달되지 않아 두 위치가 다를 수 있다.

리포지터리 루트에서 다음 PowerShell 명령으로 실행한다. Spark 실행 이미지에는 Spark·Delta·Kafka 커넥터와 런타임 Python 패키지가 있어야 한다. 각 실행은 로컬의 새 Compose 프로젝트에서 시작한다.

```powershell
$env:STREAM_SMOKE_IMAGE = 'team5-ci343-local:spark-stream-sha-86d27e4'
$streamProject = 'team5-stream-smoke-' + [Guid]::NewGuid().ToString('N').Substring(0, 10)
$streamCompose = @('--context', 'desktop-linux', 'compose', '-p', $streamProject, '-f', 'infra/srcs/support/stream-release/compose.yaml')
docker @streamCompose up -d --wait kafka redis
if ($LASTEXITCODE -ne 0) { throw '로컬 스트리밍 검증 실패' }
docker @streamCompose run --rm --no-deps -T smoke baseline
if ($LASTEXITCODE -ne 0) { throw '로컬 스트리밍 검증 실패' }
docker @streamCompose run --rm --no-deps -T smoke replacement
if ($LASTEXITCODE -ne 0) { throw '로컬 스트리밍 검증 실패' }
docker @streamCompose --profile verify down --volumes
```

두 실행에 각각 `STREAM_SMOKE_VERIFIED`가 있어야 통과다. 결과에는 이벤트 ID, Delta 버전, Spark 쿼리 ID와 커밋 배치, Redis 이벤트 이력과 소비 위치가 남는다. 이 시험의 저장소는 로컬 볼륨이다. 실제 Argo CD 동기화와 RustFS의 S3A 체크포인트는 별도 검증 범위다.

로컬 검증 실행 `cd-stream-3b43433a5607`에서 세 Delta 테이블은 각각 1행에서 2행, 버전 1에서 2가 됐다. Spark 쿼리 ID 세 개가 유지됐고 Redis에는 기존 이벤트와 새 이벤트가 각각 한 번씩 반영됐다.

같은 시험에서 정제 토픽의 끝 위치는 4였고, Redis가 마지막 데이터 레코드를 저장한 뒤 기록한 다음 소비 위치는 3이었다. 기존 CD 지연 검사를 이 값으로 직접 실행했을 때 적재가 완료된 상태도 대기로 판정했다. 트랜잭션 제어 위치만 남은 경우를 구분하는 기존 CD 검사 변경은 별도로 진행한다.

## 실패와 복구

- Jenkins 산출물 `.ci-results/deployment.jsonl`에서 후보 커밋, 잠금 소유자, 앱별 기준 이미지와 검증·복구 결과를 확인한다. 원본 source와 복구 순서는 실행 중 임시 디렉터리에만 보관한다. 에이전트가 강제 종료되면 자동 복구를 보장하지 않는다.
- 실패한 앱부터 변경 역순으로 기존 source와 이전 커밋을 적용한다. 앱 소유권·대상·설정이 달라지거나 동기화가 진행 중이면 덮어쓰지 않는다. 일반 서비스와 다음 실행용 템플릿은 자동 복구 대상이다.
- 스트리밍·Airflow(학습 포함)·MLflow는 CD_RECOVERY_PAIRS에 앱별 호환성을 사전 검토한 경우만 복구한다. 형식은 `{"delta":["신규 커밋 전체 SHA","이전 커밋 전체 SHA"]}`다. 스트리밍은 처리 위치와 실행 정보가 기준과 완전히 같아야 한다. Airflow의 공유 교체 표시가 남아 있어도 복구를 중단한다. 데이터베이스와 체크포인트는 복원하지 않는다.
- 이전 커밋 동기화 성공과 Healthy, 기존 이미지·응답을 재검사한다. dev가 앞서 있으면 OutOfSync가 남을 수 있다. 복구에 성공해도 해당 배포는 실패로 기록한다.
- 복구 실패 시 관련 슬롯만 유지한다. 잠금이 남으면 Jenkins의 소유자와 범위 기록, Argo CD 이력, 파드 이미지, 실행 ID 및 처리 위치를 확인한다. 작업 종료와 서비스·데이터 정상화를 확인한 뒤 잠금 객체 UID와 해당 슬롯 소유자를 대조해 필요한 슬롯만 비운다.
- 잠금 획득 이후 에이전트가 중단되면 후보가 차지한 모든 슬롯이 남을 수 있다. 감사 기록의 소유자와 현재 슬롯 값을 기준으로 복구한다.

## 다음 Job의 이미지 선택

- 신규 재생은 [실행기](../../srcs/kubernetes/replay/start.py)에 실행 ID와 관리자가 확인한 현재 서빙 정책 사본을 전달해 준비한다. 아래 두 명령은 새 검토용 JSON만 생성한다. 기존 파일은 덮어쓰지 않는다.

  ```bash
  python3 infra/srcs/kubernetes/replay/start.py "$RUN_ID" --policy "$CURRENT_POLICY" --version "$LIST_VERSION" --output "$RUN_ID-review.json"
  python3 infra/srcs/kubernetes/replay/start.py "$RUN_ID" --policy "$CURRENT_POLICY" --long-job "$JOB_YAML" --start-date 2019-11-01 --end-date 2019-11-30 --output "$RUN_ID-daily-review.json"
  ```

  독립 게시는 `--version`별 목록·체크섬과 manifest를 포함한다. 일 마감은 UTC 대상일 양 끝을 포함하며 다음 날 00시 기준 목록·체크섬만 생성한다. 기본 판본은 r1이고 다른 판본에는 `--revision`을 지정한다. 긴 재생은 검토된 `event-replay-<실행 ID>` Job과 `<실행 ID>-run` ConfigMap 참조를 확인한다.

  **신규 재학습 시험**은 [신규 재생 연결 절차](../infra-routing/kubernetes/replay/start.py.md)대로 `--new-run`을 사용한다. `--backlog-report`로 전달한 해당 실행의 동시 배치 적체 점검이 통과하면 15배속, 미통과 또는 기록이 없으면 10배속이다. 배속과 마지막 대상일은 자동 계산한다. 별도 승인, 잠금, 유휴 검사와 Redis 전환은 그대로 필요하다.

  **기존 실행**은 아래 수동 지정 방식을 유지한다.

  [11월 자동 재학습 시험](../../../mlops/deploy/airflow/replay.md#11월-시연-입력-자동-생성-494)에서는 위 긴 재생 명령의 마지막 대상일을 바꾸고 배속을 지정한다. 10배속은 `--retraining-speed 10 --end-date 2019-12-02`, 15배속은 `--retraining-speed 15 --end-date 2019-12-04`를 쓴다. 일 배치 대상에 11월 30일을 포함한다. 이 옵션을 생략하면 기존 동작을 유지한다.

  시험용 Job은 `/opt/data06/scripts/start_rehearsal.sh`, `/opt/data06/scripts/start_replay.sh rehearsal` 또는 `python3 -u -m reco.replay_parquet`의 `--remote-control` 모드를 사용한다. 별도 배속·종료 인자는 제거한다. 실행기가 새 Job에만 배속과 종료 시각을 지정하고, 실행별 ConfigMap의 `DATA06_REPLAY_SPEED`가 다르면 생성을 중단한다. 검토용 JSON은 권한안만 담으므로 시작 시 같은 시험 옵션을 다시 지정한다.

  일반 재생의 실제 시작에는 --delta-state-root 옵션으로 delta-state PVC가 마운트된 절대 경로를 지정한다.
  실행기는 그 아래 releases/<실행 ID>/workload.parquet의 경로, 파일 크기와 Parquet 헤더·푸터를 확인한다.
  실행 ID가 두 재생 ConfigMap과 airflow-training에서 일치하고 토픽·배속·Kafka 주소 및 PVC 상태가
  유효해야 한다. Job에서는 같은 digest의 초기화 컨테이너가 실제 읽기 전용 마운트의 Parquet 메타데이터를
  열어 본 후에만 생산자를 시작한다. 전체 데이터의 정합성까지 보장하는 검사는 아니다.
  권한안 생성과 별도 --long-job은 이 옵션을 요구하지 않으며 긴 재생은 자체 입력 검증 절차를 유지한다.

  [추천 API 서빙 권한 검토 및 적용](../support/rustfs/README.md#추천-api의-실행별-대체-인기-목록)은 관리자가 별도로 진행한다. 실제 시작은 서빙 권한 적용과 재생 승인을 받은 뒤에만 `--output` 대신 `--start`를 쓰고 `--policy`에 적용 후 다시 조회한 서빙 정책 사본을 지정한다.

  재학습 재생은 Airflow 작업 계정으로 RustFS 접근을 확인한다. `--new-run --start`에서만 [신규 실행에 부족한 권한](../infra-routing/support/rustfs/replay_grants.py.md)을 추가하고 재검사한다. 신규 실행 준비 전에 관리용 Secret과 담당자의 조회 권한을 확인한다. 일반 재생은 `replay-template`과 `redis-consumer-run`을 사용한다. 기존 Job은 교체하지 않는다. Job을 직접 생성하면 이 준비 절차를 거치지 않는다.
- [일 마감 실행기](../../../mlops/deploy/day-close-286/boundary_runner.py)의 default 자동 모드에서 --release-template을 사용한다. Airflow의 SSH 요청 생성 환경에서는 DAY_CLOSE_RELEASE_TEMPLATE=true로 선택한다. day-close-template에서 세 단계에 공통인 이미지만 받아 기존 명령과 마운트를 유지한다. 같은 날짜 재시도는 직전 Job의 이미지를 사용하며 이력이 없으면 멈춘다.
