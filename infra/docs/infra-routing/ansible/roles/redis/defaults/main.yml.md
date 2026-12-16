# Redis 기본 설치 변수

| 항목 | 내용 |
|---|---|
| 경로 | [main.yml](../../../../../../srcs/ansible/roles/redis/defaults/main.yml) |
| 시그니처 | 역할 `redis`의 기본 변수 |
| 파라미터 | `redis_bind_address`, `redis_port`, `redis_package_version` |
| 호출 | `roles/redis/tasks/main.yml`과 `redis.conf.j2`에서 참조 |
| 기능 | 단일 Redis 서버의 사설 주소와 포트, Ubuntu용 패키지 버전을 정한다. |
