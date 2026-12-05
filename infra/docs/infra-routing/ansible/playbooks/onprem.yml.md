# On-Premises 통합 배포

`redis_servers` 대상의 Redis 비밀번호를 비공개로 입력받습니다. 이어서 VM 점검, PostgreSQL·Patroni·etcd·HAProxy, Kafka, Redis, Kubernetes 플레이북을 차례로 불러옵니다. [실행 경로와 SSH 설정](../../../ansible/onprem.md)

[소스 파일](../../../../srcs/ansible/playbooks/onprem.yml)
