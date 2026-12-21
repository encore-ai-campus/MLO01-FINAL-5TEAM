# kubernetes/ci-cd/README.md

| 항목 | 내용 |
|---|---|
| 경로 | [README.md](../../../../srcs/kubernetes/ci-cd/README.md) |
| 시그니처 | `ML 학습·재학습과 Airflow 소스 테스트` · `프론트·백엔드 소스 테스트` · `기존 5개 앱 전환 전 설정 대조 (#379-14-4)` · `최초 CD 이미지 기준 등록` · `On-Premises CI/CD` · `배포 설정 검사` · `Jenkins 준비` · `Jenkins 잡과 이미지` · `서비스별 CD` · `Jenkins 자격 증명 등록` · `Jenkins와 Argo CD의 배포 방식 구분 (#379)` · `Argo CD 전용 저장소 연결과 앱별 전환 (#379-10)` · `기존 앱의 재정의 충돌 처리 (#379-10-1)` |
| 파라미터 | compare · --live · --rendered · BASELINE_CD · --reviewed · --app, --repo, --revision · CD_ARGOCD_REVIEWED_SHA256 · CD_GITOPS_ENABLED |
| 호출 | `ml/run-tests.sh` · `frontend/run-tests.sh` · `backend/run-tests.sh` · compare · environment · resources · argocd/baseline.py · argocd/gitops_cutover.py, argocd repo get, kubectl get applications · ci.py check-controls · `dispatcher/Jenkinsfile` · `config/README.md` · `config/versions.md` · `jenkins.yaml` · `frontend/Jenkinsfile` · `backend/Jenkinsfile` · `ml/Jenkinsfile` · `dispatcher/README.md#api와-학습-모델-호환성` |
| 기능 | ML·Airflow 그룹 선택과 전용 DB 검사 분리를 안내한다. 프론트·백엔드의 일반 CI 범위와 격리 시험에 필요한 조건을 구분한다. 전환 직전 다섯 앱의 배포 명세와 ConfigMap을 메모리에서 비교하는 절차를 안내한다. 최초 CD 기록의 미리보기와 재검증 절차를 안내한다. 기존 네 앱의 설정 보존 항목과 고정 커밋을 통한 수동 비교 순서를 설명한다. 저장소 연결, 앱별 수동 비교와 승인 후 자동 동기화 전환 순서를 설명한다. Secret text로 GitOps를 읽는 절차 및 Discord 승인·거절과 재검사 시 적용할 조건을 기록한다. GitOps 읽기와 쓰기 권한, 기존 배포 SSH 키와 호스트 키 파일의 Jenkins 등록 유형을 설명한다. 기존 dev 직접 동기화와 전용 main 자동 동기화의 조건, 배포 전 확인 순서와 전환 시 주의점을 안내한다. Argo CD 자체 설정 검토값 등록과 불일치 시 대기 조건을 설명한다. Discord 배포 승인 카드의 표시 항목을 설명한다. CD 중단 기간에 기록된 DAG 후보의 자동 재검사와 최초 기록 조건을 설명한다. 배포 전 실패 후 재등록과 수동 확인이 필요한 조건을 구분한다. 재생기와 일 배치의 외부 리소스 검사 및 CD_JOB_EVIDENCE 입력 범위를 설명한다. 구매 전환 전용 이미지와 API 배포 대상을 구분한다. On-Premises CI/CD · 배포 설정 검사의 절차와 설정을 설명하는 원문이다. |
