# 단일 Redis 서버 설정

| 항목 | 내용 |
|---|---|
| 경로 | [redis.conf.j2](../../../../../../srcs/ansible/roles/redis/templates/redis.conf.j2) |
| 시그니처 | `redis.conf` Jinja2 템플릿 |
| 파라미터 | `redis_bind_address`, `redis_port`, `redis_password` |
| 호출 | 역할 `redis`가 설정을 렌더링하고 `redis-server`가 읽는다. |
| 기능 | 루프백·사설 주소에 바인딩하고 기본 사용자의 비밀번호 해시와 AOF 초당 동기화를 설정한다. |
