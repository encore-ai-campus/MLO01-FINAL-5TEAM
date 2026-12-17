# Argo CD 동기화

| 항목 | 내용 |
|---|---|
| 경로 | [deploy-image.sh](../../../../../srcs/kubernetes/ci-cd/argocd/deploy-image.sh) |
| 시그니처 | `deploy-image.sh --release <candidate>` |
| 파라미터 | 후보 파일과 CD 자격 증명 |
| 호출 | 배포 제어기와 연동하며 기존 단일 이미지 명령을 유지한다. |
| 기능 | 대상 앱을 사전 검사하고 변경 전후에 검증 단계를 실행한다. |
