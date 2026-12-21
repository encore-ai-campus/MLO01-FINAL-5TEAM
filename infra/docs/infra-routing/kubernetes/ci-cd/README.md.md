# kubernetes/ci-cd/README.md

| 항목 | 내용 |
|---|---|
| 경로 | [README.md](../../../../srcs/kubernetes/ci-cd/README.md) |
| 시그니처 | `배포 이력이 비어 있는 웹 서비스의 복구 원본 (11-34)` · `웹 ConfigMap 복구용 SSH와 권한 (11-33)` · `누락된 ConfigMap 자동 복구 (11-30)` · `배포 중 ConfigMap 보존과 복구 확인 (11-29)` · `프론트·백엔드 환경변수 충돌 검사 (11-28)` · `On-Premises CI/CD` · `배포 설정 검사` · `Jenkins 준비` · `Jenkins 잡과 이미지` · `서비스별 CD` |
| 파라미터 | CD_ARGOCD_REVIEWED_SHA256 · CD_GITOPS_ENABLED |
| 호출 | ci.py preflight · ci.py check-controls · `argocd/configmap_recovery.py` · `dispatcher/Jenkinsfile` · `config/README.md` · `config/versions.md` · `jenkins.yaml` · `frontend/Jenkinsfile` · `backend/Jenkinsfile` · `ml/Jenkinsfile` · `dispatcher/README.md#api와-학습-모델-호환성` |
| 기능 | GitOps 전환 전 배포 경로와 제어 설정 세 파일의 검토 지문을 확인하고 불일치 시 대기하는 절차를 안내한다. 배포 이력이 비었을 때 원본 선택 기준과 최초 해시 검증 범위를 설명한다. 복구 전용 SSH 계정과 권한을 구성할 때 필요한 제한 및 운영 전 확인 사항을 설명한다. 두 CD 잡이 사용하는 SSH 개인키 및 호스트 키 파일의 Jenkins ID, 유형과 연결 변수를 안내한다. 자동 복구에 필요한 배포 이력과 승인, 잠금, 생성 후 재확인 기준을 설명한다. ConfigMap의 보존 범위와 필수 참조 누락, 이력 경고, 복구 판정 기준을 설명한다. 환경변수 직접 지정과 ConfigMap 참조가 겹칠 때의 차단 기준과 기록 확인 방법을 설명한다. Discord 배포 승인 카드의 표시 항목을 설명한다. CD 중단 기간에 기록된 DAG 후보의 자동 재검사와 최초 기록 조건을 설명한다. 배포 전 실패 후 재등록과 수동 확인이 필요한 조건을 구분한다. 재생기와 일 배치의 외부 리소스 검사 및 CD_JOB_EVIDENCE 입력 범위를 설명한다. 구매 전환 전용 이미지와 API 배포 대상을 구분한다. On-Premises CI/CD · 배포 설정 검사의 절차와 설정을 설명하는 원문이다. |
