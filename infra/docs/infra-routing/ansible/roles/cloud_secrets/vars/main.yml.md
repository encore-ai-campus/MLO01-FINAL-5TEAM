# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_secrets/vars/main.yml](../../../../../../srcs/ansible/roles/cloud_secrets/vars/main.yml) |
| 시그니처 | `variables` |
| 파라미터 | `listeners`, `writer_port`, `cloud_redis`, `redis_defaults`, `cloud_redis_port`, `cloud_secret_script`, `cloud_secret_input` |
| 호출 | `lookup`, `ansible.builtin.file`, `from_yaml`, `haproxy/defaults/main.yml`, `redis/defaults/main.yml`, `cloud_app_config.py` |
| 기능 | 클라우드 인벤토리의 HAProxy·단일 Redis·Kafka 주소와 포트를 구하고 필요한 DB 계정 5개, Redis 및 앱 인증 입력을 구성한다. |
