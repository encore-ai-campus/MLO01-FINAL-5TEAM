# 서비스 배포 검증과 실패 복구

## 활성화 전 점검

[CD 잡](../../srcs/kubernetes/ci-cd/argocd/Jenkinsfile)의 일괄 배포 경로에 적용한다. 단일 이미지 명령과 직접 실행한 동기화는 이 보호 범위에 들지 않는다. 초기 설치는 별도로 한다. 실제 클러스터 검증 전에는 CD_APPLY_ENABLED와 CD_STREAM_ENABLED를 켜지 않는다.

1. 각 앱의 자동 동기화를 끈다. 마지막 배포 이력과 현재 Argo CD source가 일치하고 기존 서비스도 검사에 통과해야 한다. 실행 중인 컨테이너와 초기화 컨테이너 모두 digest가 필요하다. 런타임이 이미지 인덱스 대신 다른 digest를 보고하면 중단한다.
2. [잠금 정책](../../srcs/kubernetes/ci-cd/argocd/release-lock.yaml)은 admissionregistration.k8s.io/v1 ValidatingAdmissionPolicy 지원과 별도 관리자 설치가 필요하다. CD에는 default의 team5-release-lock 조회·패치, Job·Pod 생성의 서버 dry-run, 대상 조회와 파드 exec 권한이 필요하다. 잠금 초기화 명세를 진행 중에 다시 적용하지 않는다.
3. 배포 실행은 소유자와 resourceVersion을 대조해 잠금을 획득한다. 두 dry-run 요청이 정책의 지정된 사유로 거부되는지 확인한다. 진행 중인 재생·일 마감·Redis 복구 Job, Airflow 태스크 파드, 재학습이 있으면 진행하지 않는다.
4. 잠금은 default에서 정책에 지정된 이름·라벨의 신규 Job과 app=airflow-task 파드 생성을 거부한다. 요청을 대기열에 넣지 않는다. 정기 실행의 실패·재시도 가능성을 고려해 배포 시간을 조율한다. 다른 이름이나 외부 실행기, 이미 통과한 요청까지 차단하는 전역 잠금은 아니다.

## 배포 결과 판정

[배포 제어기](../../srcs/kubernetes/ci-cd/argocd/rollout.py)는 모든 앱의 기준 상태를 먼저 읽는다. 변경 직전에 복구 순서를 기록한다. 각 동기화 결과와 실제 파드 수, 준비 상태, 실행 이미지 digest를 검사한다. [서비스 검사](../../srcs/kubernetes/ci-cd/argocd/service_probe.py)는 파드 내부에서 실행한다.

| 대상 | 확인할 결과 |
|---|---|
| 프론트와 API | 최소 2개, 상품 목록·CSS·상품 상세 응답, 대체 추천 없는 응답, 두 모델의 버전과 묶음 해시 유지 |
| 구매 전환 | 예측 요청은 저장될 수 있다. 기본은 CI에서만 예측한다. 격리된 시험 환경에서만 /run/cd-check/conversion.json을 제공해 확률과 모델을 대조한다. |
| 장바구니와 구매 전환 워커 | Redis 응답과 5분 넘게 밀린 장바구니 대기 건, Kafka 지연 조회 가능 여부와 오류 카운터 |
| 스트리밍 | [실행 보호 조건](../../srcs/kubernetes/ci-cd/README.md#스트리밍-배포-보호)에 따라 처리 위치 후퇴와 실행 변경을 검사한다. 신규 이벤트가 실제 저장소에 반영되는지는 별도 시험한다. |
| Airflow와 ML | API와 스케줄러 응답, 학습 파드 템플릿의 이미지와 커밋 일치 |
| MLflow | 상태 응답과 실험 목록 조회 |

웹과 API는 RollingUpdate 중 maxUnavailable 0, maxSurge 1, minReadySeconds 10을 적용한다. 추가 파드 한 개를 수용할 자원이 필요하다. 종료 유예는 60초다. Nginx는 10초 뒤 정상 종료를 요청하고 앱은 종료 전 15초 대기한다. 실제 무중단 여부는 별도 환경에서 교체 내내 연속 요청으로 확인한다.

## 실패와 복구

- Jenkins 산출물 `.ci-results/deployment.jsonl`에서 후보 커밋, 잠금 소유자, 앱별 기준 이미지와 검증·복구 결과를 확인한다. 원본 source와 복구 순서는 실행 중 임시 디렉터리에만 보관한다. 에이전트가 강제 종료되면 자동 복구를 보장하지 않는다.
- 실패한 앱부터 변경 역순으로 기존 source와 이전 커밋을 적용한다. 앱 소유권·대상·설정이 달라지거나 동기화가 진행 중이면 덮어쓰지 않는다. 일반 서비스와 다음 실행용 템플릿은 자동 복구 대상이다.
- 스트리밍·Airflow(학습 포함)·MLflow는 CD_RECOVERY_PAIRS에 앱별 호환성을 사전 검토한 경우만 복구한다. 형식은 `{"delta":["신규 커밋 전체 SHA","이전 커밋 전체 SHA"]}`다. 스트리밍은 처리 위치와 실행 정보가 기준과 완전히 같아야 한다. Airflow의 공유 교체 표시가 남아 있어도 복구를 중단한다. 데이터베이스와 체크포인트는 복원하지 않는다.
- 이전 커밋 동기화 성공과 Healthy, 기존 이미지·응답을 재검사한다. dev가 앞서 있으면 OutOfSync가 남을 수 있다. 복구에 성공해도 해당 배포는 실패로 기록한다.
- manual-recovery 또는 lock-retained가 남거나 실행이 끊기면 새 배포를 중단한다. Jenkins 실행과 소유자, Argo CD 이력, 파드 이미지, 실행 ID와 처리 위치를 대조한다. 작업이 종료되고 서비스와 데이터가 정상임을 확인한 뒤 담당자가 같은 소유자와 resourceVersion을 확인해 owner만 빈 문자열로 바꾼다. 잠금 객체를 삭제하거나 공유 표시를 임의로 지우지 않는다.

## 다음 Job의 이미지 선택

- 신규 재생은 [실행기](../../srcs/kubernetes/replay/start.py)에 실행 ID와 관리자가 확인한 현재 서빙 정책 사본을 전달해 준비한다. 아래 두 명령은 새 검토용 JSON만 생성한다. 기존 파일은 덮어쓰지 않는다.

  ```bash
  python3 infra/srcs/kubernetes/replay/start.py "$RUN_ID" --policy "$CURRENT_POLICY" --version "$LIST_VERSION" --output "$RUN_ID-review.json"
  python3 infra/srcs/kubernetes/replay/start.py "$RUN_ID" --policy "$CURRENT_POLICY" --long-job "$JOB_YAML" --start-date 2019-11-01 --end-date 2019-11-30 --output "$RUN_ID-daily-review.json"
  ```

  독립 게시는 `--version`별 목록·체크섬과 manifest를 포함한다. 일 마감은 UTC 대상일 양 끝을 포함하며 다음 날 00시 기준 목록·체크섬만 생성한다. 기본 판본은 r1이고 다른 판본에는 `--revision`을 지정한다. 긴 재생은 검토된 `event-replay-<실행 ID>` Job과 `<실행 ID>-run` ConfigMap 참조를 확인한다.

  [권한 검토 및 적용](../support/rustfs/README.md#추천-api의-실행별-대체-인기-목록)은 관리자가 별도로 진행한다. 실제 시작은 권한 적용과 재생 승인을 받은 뒤에만 `--output` 대신 `--start`를 쓰고 `--policy`에 적용 후 다시 조회한 정책 사본을 지정한다. 실행기는 사본만 검사하며 RustFS에 접속하지 않는다. 일반 재생은 `replay-template`과 `redis-consumer-run`을 사용한다. 기존 Job은 교체하지 않는다. Job을 직접 생성하면 이 준비 절차를 거치지 않는다.
- [일 마감 실행기](../../../mlops/deploy/day-close-286/boundary_runner.py)의 default 자동 모드에서 --release-template을 사용한다. Airflow의 SSH 요청 생성 환경에서는 DAY_CLOSE_RELEASE_TEMPLATE=true로 선택한다. day-close-template에서 세 단계에 공통인 이미지만 받아 기존 명령과 마운트를 유지한다. 같은 날짜 재시도는 직전 Job의 이미지를 사용하며 이력이 없으면 멈춘다.
