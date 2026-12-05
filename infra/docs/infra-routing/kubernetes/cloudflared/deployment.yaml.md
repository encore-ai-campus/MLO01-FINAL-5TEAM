# 쇼핑몰 시연용 Cloudflare Quick Tunnel

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/cloudflared/deployment.yaml) |
| 시그니처 | `apps/v1 Deployment` · `cloudflared` |
| 파라미터 | 복제 수 `1`, 업데이트 전략 `Recreate`, 파드 라벨 `app: cloudflared` |
| 호출 | `cloudflared tunnel --no-autoupdate --url http://$(FRONTEND_SERVICE_HOST):$(FRONTEND_SERVICE_PORT)` |
| 기능 | 같은 네임스페이스의 `frontend` Service로 요청을 전달한다. 프로세스가 시작될 때 발급되는 임시 주소는 파드 로그에 출력된다. |
