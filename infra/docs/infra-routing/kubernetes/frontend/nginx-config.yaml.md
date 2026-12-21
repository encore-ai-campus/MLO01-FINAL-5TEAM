# 프론트 Nginx 설정

| 항목 | 내용 |
|---|---|
| 경로 | [nginx-config.yaml](../../../../srcs/kubernetes/frontend/nginx-config.yaml) |
| 시그니처 | `v1 ConfigMap` · `frontend-nginx` |
| 파라미터 | `default.conf`, 수신 포트 `8080` |
| 호출 | `/static/`은 `/srv/static/`에서 제공하고 나머지 요청은 같은 파드의 `127.0.0.1:8000`에 전달한다. |
| 기능 | 쇼핑몰 정적 파일 제공과 Django 요청 전달을 담당한다. |
