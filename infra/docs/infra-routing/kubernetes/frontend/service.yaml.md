# 쇼핑몰 프론트 Service

| 항목 | 내용 |
|---|---|
| 경로 | [service.yaml](../../../../srcs/kubernetes/frontend/service.yaml) |
| 시그니처 | `v1 Service` · `frontend` |
| 파라미터 | `ClusterIP`, 선택 라벨 `app: frontend`, TCP 포트 `80`, 대상 포트 `8080` |
| 호출 | 같은 네임스페이스의 Cloudflare 터널이 `http://frontend:80`으로 접속한다. |
| 기능 | 준비된 프론트 파드의 Nginx로 연결을 전달한다. |
