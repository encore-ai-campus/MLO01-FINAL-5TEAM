# 단일 Redis 배포

| 항목 | 내용 |
|---|---|
| 경로 | [redis.yml](../../../../srcs/ansible/playbooks/redis.yml) |
| 시그니처 | 플레이북 `redis.yml`, 대상 `redis_servers` |
| 파라미터 | 인벤토리 사설 주소, `redis_password` |
| 호출 | 역할 `redis` |
| 기능 | Redis 단일 서버를 설치하고 인증된 연결을 확인한다. |
