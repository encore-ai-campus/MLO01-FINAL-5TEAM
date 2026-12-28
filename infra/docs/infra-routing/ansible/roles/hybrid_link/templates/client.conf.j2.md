# client.conf.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/templates/client.conf.j2](../../../../../../srcs/ansible/roles/hybrid_link/templates/client.conf.j2) |
| 시그니처 | `template` |
| 파라미터 | `hostvars`, `hybrid_dispatch`, `hybrid_monitoring`, `hybrid_rustfs_ip`, `hybrid_mlflow_ip`, `hybrid_haproxy_ip` |
| 호출 | `bool`, `default` |
| 기능 | 기존 세 역방향 연결에 필요할 때만 Airflow 실행용 15422와 지표용 19100을 VM 루프백에 추가한다. |
