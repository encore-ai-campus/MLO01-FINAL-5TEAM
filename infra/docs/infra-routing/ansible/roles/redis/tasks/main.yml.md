# Redis 설치 태스크

| 항목 | 내용 |
|---|---|
| 경로 | [main.yml](../../../../../../srcs/ansible/roles/redis/tasks/main.yml) |
| 시그니처 | 역할 `redis`의 `tasks/main.yml` |
| 파라미터 | `redis_password`, `redis_package_version`, `redis_bind_address`, `redis_port` |
| 호출 | APT, `redis.conf.j2`, systemd, `redis-cli` |
| 기능 | 기존 데이터와 설정을 확인한 뒤 단일 서버를 기동하고 미인증 요청 거부, 인증 후 읽기·쓰기, AOF 설정을 검사한다. |
