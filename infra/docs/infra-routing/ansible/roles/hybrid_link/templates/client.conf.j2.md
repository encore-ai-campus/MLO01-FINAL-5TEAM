# client.conf.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/templates/client.conf.j2](../../../../../../srcs/ansible/roles/hybrid_link/templates/client.conf.j2) |
| 시그니처 | `template` |
| 파라미터 | `hostvars`, `hybrid_dispatch`, `hybrid_rustfs_ip`, `hybrid_mlflow_ip`, `hybrid_haproxy_ip` |
| 호출 | `bool`, `default` |
| 기능 | 배스천을 거쳐 세 서비스를 역방향으로 연결한다. 실행 기능을 켜면 VM의 루프백 15422를 EC2의 SSH로 연결한다. |
