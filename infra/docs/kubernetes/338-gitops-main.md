# Jenkins에서 GitOps main으로 이미지 전달

기존 CD 잡의 선택 기능이다. 기본값은 기존 배포 경로다. GitOps main 전환 전에는 활성화하지 않는다.

전환 대상 14개는 [gitops-main.yaml](../../srcs/kubernetes/ci-cd/argocd/gitops-main.yaml)에 정의한다. Jenkins는 [gitops_main.py](../../srcs/kubernetes/ci-cd/argocd/gitops_main.py)로 전용 저장소의 main을 갱신한다. [gitops.py](../../srcs/kubernetes/ci-cd/argocd/gitops.py)는 기존 deploy 브랜치의 이미지 변경안을 비교하는 로컬 미리보기 도구다. Jenkins 배포 단계에서는 호출하지 않는다.

- GitOps 저장소의 main에 검증된 apps·migration 구성을 먼저 병합하고 Argo CD에 읽기 권한을 등록한다.
- 기존 직접 배포와 이미지 재정의를 중지하고 gitops-main.yaml의 Application 소스, 대상, 자동 동기화 정책과 실제 상태를 대조한다. 전환 자체로 동기화가 일어날 수 있다.
- Jenkins에 GitOps 저장소 하나의 Contents 쓰기 권한만 있는 Secret text를 team5-gitops-main-write로 등록한다. 보호 규칙에서 승인된 자동화 계정만 main에 쓰도록 한다. 자격 증명을 파일이나 URL에 넣지 않는다.
- CD_GITOPS_ENABLED, CD_APPLY_ENABLED, CD_RECHECK_ENABLED, CD_DISCORD_APPROVAL_ENABLED가 모두 true이고 CD_SPARK_PROFILE은 spark-nov-full이어야 한다. CI의 게시 및 CD 호출 설정은 별개다. 스트리밍은 기존 CD_STREAM_ENABLED와 실행 ID 검사를 유지한다.
- GitOps 모드에서는 dev와 승인 후보·계획을 재확인한다. 승인 후 검증용 복사본에서 변경을 준비하고 서비스 잠금 안에서 정책과 main을 다시 확인한다. 일반 fast-forward 쓰기 한 번으로 대상 이미지들을 반영한다. GitOps 모드로 바꾸면 기존 대기 정책 지문이 달라져 재확인 대상이 된다.
- 앱이 Synced / Healthy이고 정확한 GitOps SHA가 관측된 뒤 기존 서비스 검증과 성공 PVC 기록을 진행한다. GitOps SHA는 deployment.jsonl에서 추적한다. 쓰기 전 WAIT는 기존 예약 검사로 넘기고 쓰기 시도 후 결과가 불확실하면 잠금과 기록을 유지한다. 이 경우 main, 해당 앱, 워커 drain과 ML 게이트를 확인하기 전 재시도하지 않는다.

## Airflow 일 배치 제어 태스크

- 전용 앱 airflow-task-release는 GitOps main의 apps/airflow-task-release에서 ConfigMap 하나만 읽는다. 최초 전환 전 GitOps 저장소의 migration/airflow-task/seed.py에 승인된 CI 후보와 커밋을 입력해 실제 digest가 포함된 kustomization.yaml을 준비한다. 초기 파일 없이 전체 Application을 적용하지 않는다.
- 기존 airflow-executor와 별도로 스케줄러에서 /opt/airflow/executor/daily-task.yaml을 읽을 수 있어야 한다. 외부 airflow-dag의 close_day도 해당 경로를 사용해야 한다. 이전 대조본 c000d9e는 이 경로를 사용하지 않는다.
- 이미지 변경은 기존 승인과 재생·DAG 유휴 정책을 따른다. Jenkins는 엔코아 태스크 정의와 GitOps 템플릿의 일치를 확인하고, 교체 전후 및 복구 시 스케줄러에 투영된 파일을 확인한다. 학습 이미지와 day-close Job은 별도 대상이다.

## 이미지 배포 실패 시 복구

- 잠금 안에서 현재 main의 Synced / Healthy, Application UID, 실행 이미지 digest와 서비스 응답을 기록한다. 사전 검증 실패 시 쓰지 않는다.
- 배포 커밋 게시가 확인된 뒤 동기화 또는 서비스 검증이 실패하면 같은 배포의 전체 변경을 한 번에 되돌린다. 실패한 커밋의 유일한 부모가 기록한 기준 커밋이어야 한다. 부모의 Git 트리를 사용해 실패 커밋 바로 뒤에 복구 커밋을 추가한다. 강제 푸시는 사용하지 않는다.
- 프론트·백엔드, 장바구니·구매 전환 워커, Job 템플릿 외에는 CD_RECOVERY_PAIRS에 앱별 [후보 dev SHA, 이전 GitOps main SHA]가 명시돼야 한다. 워커는 다시 처리를 비우고, 스트림은 처리 위치가 그대로인지 확인한다. Airflow는 작업 유휴 상태와 게이트 소유권을 확인하고 이전 학습 템플릿이 반영된 뒤 게이트를 해제한다.
- main 선행 변경, 앱 교체, 진행 중인 동기화, 게시 결과 불명 또는 보호 조건 미충족 시 자동 복구를 중단한다. 잠금과 감사 기록을 유지하고 수동 점검한다. 데이터와 체크포인트는 되돌리지 않는다.
- 복구 커밋의 동기화와 전체 서비스 상태가 이전 기록과 같으면 gitops-restored를 남긴다. 워커 정리와 잠금 해제 후 후보를 review로 보존하고 승인을 지운다. 배포 자체는 실패로 종료하며 마지막 성공 기록을 갱신하지 않는다.

이미지 전용 후보만 지원한다. 일반 설정 변경이 섞인 후보, 별도 Operator 배포와 관리자 재배포는 거절한다. Cloudflare 이미지는 현행 CI의 빌드 대상이 아니다. 학습 DAG에 기존 게이트 검사가 없으면 ML 교체도 차단된다. 재생기·일 배치는 템플릿만 갱신한다.

## Redis 컨슈머 3개 배포 정책

- GitOps에서만 redis-consumer를 Recreate 3개로 관리한다. 기존 dev 직접 배포는 1개를 유지한다. Spark·Delta·피드백은 계속 단일 처리자이며 redis-recovery-watcher도 별도 이미지 교체 대상이다. 복제 수를 직접 조정하지 않는다.
- CD_STREAM_ENABLED와 CD_STREAM_RUN_ID, 작업 잠금, 재생 정지와 품질 조건을 유지한다. 처리 지연은 WAIT다. 누락된 증거, 복구용 또는 별도 그룹, 불안정한 할당은 차단한다. Recreate 동안 소비가 중단되므로 무중단 배포가 아니다.
- Kafka 그룹 조회 권한과 브로커에서 보이는 멤버 IP가 파드 IP와 일치하는 환경이 필요하다. 그룹은 <실행 ID>-redis-group이며 세 멤버가 각각 파티션을 보유하고 전체 파티션을 한 번씩 나눠 맡아야 한다. 구독이나 오프셋 쓰기 없이 조회한다. 재할당 후 그룹, 토픽, 실행 ID, 입력 설정과 파티션별 진행 위치를 비교한다. 진행 위치가 바뀌면 자동 복구를 거절한다.
- redis-consumer-run의 envFrom과 provide-prometheus-client 초기화 컨테이너를 구분한다. 컨슈머의 실행 코드 마운트가 CI 소스와 다르면 먼저 원본을 맞춰야 한다. 지표 복사 이미지는 매니페스트 digest와 종료 상태를 검사한다. 성공 기록은 컨슈머와 복구 감시자가 같은 data06 이미지를 사용하는 경우에만 남긴다.
