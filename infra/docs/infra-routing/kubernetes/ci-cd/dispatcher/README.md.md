# kubernetes/ci-cd/dispatcher/README.md

| 항목 | 내용 |
|---|---|
| 경로 | [README.md](../../../../../srcs/kubernetes/ci-cd/dispatcher/README.md) |
| 시그니처 | `변경 파일로 CI와 배포 후보 구분하기` · `피드백 적재 서비스 (#343)` · `학습 워커와 일 배치 제어, Airflow 본체` · `일 배치 제어 이미지` · `통합 Jenkins CI` |
| 파라미터 | 선언된 입력 없음 |
| 호출 | `../../../../docs/kubernetes/ci-notice.md` · `../build/README.md` · `services.yaml` · `../argocd/release.py` · `../README.md#스트리밍-배포-보호` · `check_dags.py` · `ci.py` · `../../airflow/task/pod-template.yaml` |
| 기능 | 스트리밍 코드 대조와 불일치 시 차단 조건을 설명한다. 워커 단독 변경 시 검사와 빌드 범위를 구분한다. 변경 파일로 CI와 배포 후보 구분하기 · 피드백 적재 서비스 (#343)의 절차와 설정을 설명하는 원문이다. |
