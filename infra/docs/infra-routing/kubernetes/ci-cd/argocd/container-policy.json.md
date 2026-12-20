# 웹 요청 경로 컨테이너 이미지 검증 정책

| 항목 | 내용 |
|---|---|
| 경로 | [container-policy.json](../../../../../srcs/kubernetes/ci-cd/argocd/container-policy.json) |
| 시그니처 | `json` |
| 파라미터 | image, verify, optional |
| 호출 | rollout.py, success.py |
| 기능 | 배포 후보 이미지 또는 Argo CD가 렌더링한 이미지에 맞춰 컨테이너 이미지와 실행 상태를 검증한다. Redis 소비자와 지표 복사 컨테이너의 이미지 공급원과 완료 조건을 구분한다. |
