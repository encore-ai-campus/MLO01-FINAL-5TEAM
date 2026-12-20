# Jenkins에서 GitOps main으로 이미지 전달

기존 CD 잡의 선택 기능이다. 기본값은 기존 배포 경로다. GitOps main 전환 전에는 활성화하지 않는다.

- GitOps 저장소의 main에 검증된 apps·migration 구성을 먼저 병합하고 Argo CD에 읽기 권한을 등록한다.
- 기존 직접 배포와 이미지 재정의를 중지하고 gitops-main.yaml의 Application 소스, 대상, 자동 동기화 정책과 실제 상태를 대조한다. 전환 자체로 동기화가 일어날 수 있다.
- Jenkins에 GitOps 저장소 하나의 Contents 쓰기 권한만 있는 Secret text를 team5-gitops-main-write로 등록한다. 보호 규칙에서 승인된 자동화 계정만 main에 쓰도록 한다. 자격 증명을 파일이나 URL에 넣지 않는다.
- CD_GITOPS_ENABLED, CD_APPLY_ENABLED, CD_RECHECK_ENABLED, CD_DISCORD_APPROVAL_ENABLED가 모두 true이고 CD_SPARK_PROFILE은 spark-nov-full이어야 한다. CI의 게시 및 CD 호출 설정은 별개다. 스트리밍은 기존 CD_STREAM_ENABLED와 실행 ID 검사를 유지한다.
- GitOps 모드에서는 dev와 승인 후보·계획을 재확인한다. 승인 후 검증용 복사본에서 변경을 준비하고 서비스 잠금 안에서 정책과 main을 다시 확인한다. 일반 fast-forward 쓰기 한 번으로 대상 이미지들을 반영한다. GitOps 모드로 바꾸면 기존 대기 정책 지문이 달라져 재확인 대상이 된다.
- 앱이 Synced / Healthy이고 정확한 GitOps SHA가 관측된 뒤 기존 서비스 검증과 성공 PVC 기록을 진행한다. GitOps SHA는 deployment.jsonl에서 추적한다. 쓰기 전 WAIT는 기존 예약 검사로 넘기고 쓰기 시도 후 결과가 불확실하면 잠금과 기록을 유지한다. 이 경우 main, 해당 앱, 워커 drain과 ML 게이트를 확인하기 전 재시도하지 않는다. 자동 Git revert는 포함하지 않는다.

이미지 전용 후보만 지원한다. 일반 설정 변경이 섞인 후보, GitOps 앱이 없는 airflow-task-release, 별도 Operator 배포와 관리자 재배포는 거절한다. Cloudflare 이미지는 현행 CI의 빌드 대상이 아니다. Redis 3개 복제본은 기존 단일 writer 정책을 통과하지 못한다. 학습 DAG에 기존 게이트 검사가 없으면 ML 교체도 차단된다. 재생기·일 배치는 템플릿만 갱신한다.
