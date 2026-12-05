# FastAPI 백엔드 Service

| 항목 | 내용 |
|---|---|
| 경로 | [service.yaml](../../../../srcs/kubernetes/backend/service.yaml) |
| 시그니처 | `v1 Service` · `backend` |
| 파라미터 | `ClusterIP`, 선택 라벨 `app: backend`, TCP 포트 `80`, 대상 포트 이름 `http` |
| 호출 | 같은 네임스페이스의 Django는 `RECOMMENDATION_API_HOST=backend:80`으로 접속한다. |
| 기능 | 준비된 백엔드 파드의 `http` 포트로 연결을 전달한다. |
