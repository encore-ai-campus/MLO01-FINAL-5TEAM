# kubernetes/ci-cd/frontend/browser/compose.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [compose.yaml](../../../../../../srcs/kubernetes/ci-cd/frontend/browser/compose.yaml) |
| 시그니처 | `service/db` · `service/redis` · `service/web` · `service/nginx` · `service/browser` |
| 파라미터 | `POSTGRES_DB` · `POSTGRES_USER` · `POSTGRES_PASSWORD` · `POSTGRES_HOST` · `DJANGO_SECRET_KEY` · `DJANGO_ALLOWED_HOSTS` · `REDIS_URL` |
| 호출 | `postgres:18-alpine` · `redis:8.2-alpine` · `${STOREFRONT_TEST_IMAGE:?}` · `nginx:stable-alpine@sha256:e34b30a4e3653605a212b827a52133b54fb40b187547e5899ecd5f0cbe5f9e90` |
| 기능 | browser의 서비스 또는 컨테이너 이미지의 빌드·실행 구성을 정의한다. |
