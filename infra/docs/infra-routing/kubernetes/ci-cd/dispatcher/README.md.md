# kubernetes/ci-cd/dispatcher/README.md

| 항목 | 내용 |
|---|---|
| 경로 | [README.md](../../../../../srcs/kubernetes/ci-cd/dispatcher/README.md) |
| 시그니처 | `장바구니·구매 전환 워커 첫 교체` · `교체 전 오프라인 대조` · `승인과 첫 교체` · `자동 동기화 전환 검사` · `변경 파일로 CI와 배포 후보 구분하기` · `모니터링·Discord 알림 변경과 서비스 이미지 배포` · `피드백 적재 서비스 (#343)` · `학습 워커와 일 배치 제어, Airflow 본체` · `일 배치 제어 이미지` · `통합 Jenkins CI` · `Spark Operator 이미지 검토` |
| 파라미터 | CI_PUBLISH_ENABLED · FULL_REBUILD · `--install-kubectl` · `PATH` |
| 호출 | build-space.sh · build-storage.yaml · batch-agent.yaml · plan-ledger-agent.yaml · success.py ci-defer · `Jenkinsfile` · `checks.py` · `../../../../docs/kubernetes/ci-notice.md` · `../build/README.md` · `services.yaml` · `../argocd/release.py` · `../README.md#스트리밍-배포-보호` · `check_dags.py` · `ci.py` · `../../airflow/task/pod-template.yaml` · `operator_ci.py` |
| 기능 | 두 워커의 이미지 검증과 단독 교체 전후에 필요한 관측값, 승인 및 복구 절차를 설명한다. GitOps 별도 검토 목록, 설정만 변경할 때의 동작과 서비스 이미지 보호 조건을 설명한다. 빌드 단계별 여유 공간 기록과 캐시 정리 범위를 안내한다. 일괄 빌드 전용 로컬 디스크 준비와 PVC 전환 조건을 안내한다. 미게시 서비스의 보존과 게시 재개 시 최신 dev로 다시 검사하는 기준을 설명한다. 로컬 및 Jenkins 공통 검사의 kubectl 준비 조건과 검증 절차를 안내한다. 스트리밍 코드 대조와 불일치 시 차단 조건을 설명한다. 워커 단독 변경 시 검사와 빌드 범위를 구분한다. 변경 파일로 CI와 배포 후보 구분하기 · 피드백 적재 서비스 (#343)의 절차와 설정을 설명하는 원문이다. Spark 신규 게시와 같은 커밋의 이미지 재사용에서 각각 확인할 기록과 검토용 산출물 생성 조건을 안내한다. |
