# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_secrets/tasks/main.yml](../../../../../../srcs/ansible/roles/cloud_secrets/tasks/main.yml) |
| 시그니처 | `ansible.builtin.assert/Require the cloud control plane and the validated HAProxy group`, `ansible.builtin.assert/Reject non-cloud control plane and Kafka endpoints`, `ansible.builtin.assert/Check that all cloud proxies advertise the configured write listener`, `ansible.builtin.command/Validate all Vault inputs locally before connecting to the control plane`, `ansible.builtin.command/Check ownership before writing any cloud Secret and verify the result` |
| 파라미터 | `cloud_secret_input`, `writer_port`, `haproxy_rw_port`, `cloud_redis_port`, `that`, `fail_msg`, `loop`, `tags`, `no_log`, `vars`, `argv`, `stdin`, `expand_argument_vars`, `register`, `changed_when`, `become`, `delegate_to` |
| 호출 | `ansible.builtin.assert`, `ansible.builtin.command`, `cloud_app_config.py` |
| 기능 | 인벤토리와 입력을 로컬에서 먼저 확인한다. Vault 값은 표준 입력으로 전달하며 원격 실행에서는 Secret을 검사·생성·갱신·검증한다. |
