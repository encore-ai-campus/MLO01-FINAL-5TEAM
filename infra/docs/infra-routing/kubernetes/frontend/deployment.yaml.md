# 쇼핑몰 프론트 Deployment

| 항목 | 내용 |
|---|---|
| 경로 | [deployment.yaml](../../../../srcs/kubernetes/frontend/deployment.yaml) |
| 시그니처 | `apps/v1 Deployment` · `frontend` |
| 파라미터 | [HPA](hpa.yaml.md)가 관리하는 파드 1~3개, `app: frontend`, Secret `frontend-env`·선택적 `recommendation-token`, 서비스 계정 토큰 자동 마운트 해제, ConfigMap `frontend-nginx`, 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | `copy-static`이 Django 이미지에서 정적 파일을 공유 볼륨에 복사한다. Nginx와 Django가 각각 8080, 8000에서 요청을 받는다. |
| 기능 | 두 컨테이너의 준비 상태를 확인해 프론트 Service의 대상으로 등록한다. |
