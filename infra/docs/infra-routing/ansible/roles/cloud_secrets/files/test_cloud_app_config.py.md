# test_cloud_app_config.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_secrets/files/test_cloud_app_config.py](../../../../../../srcs/ansible/roles/cloud_secrets/files/test_cloud_app_config.py) |
| 시그니처 | `def sample()`, `def decode(obj)`, `class CloudSecretTest(unittest.TestCase)`, `def CloudSecretTest.setUp(self)`, `def CloudSecretTest.test_only_approved_objects_and_keys(self)`, `def CloudSecretTest.test_web_and_backend_use_their_own_accounts(self)`, `def CloudSecretTest.test_single_redis_and_three_kafka_addresses(self)`, `def CloudSecretTest.test_sqlalchemy_uses_driver_and_repeated_write_hosts(self)`, `def CloudSecretTest.test_registry_and_admin_formats(self)`, `def CloudSecretTest.test_invalid_credentials_fail_before_kubectl(self)`, `def CloudSecretTest.test_late_foreign_secret_blocks_all_writes(self)`, `def CloudSecretTest.test_dsn_uses_only_writer_and_all_inventory_write_endpoints(self)`, `def CloudSecretTest.test_create_via_stdin_and_read_back(self)`, `def CloudSecretTest.test_same_secret_does_not_write(self)`, `def CloudSecretTest.test_reject_foreign_owner_and_extra_keys(self)`, `def CloudSecretTest.test_verify_detects_drift_without_writing(self)`, `def CloudSecretTest.test_missing_preflight_does_not_create(self)`, `def CloudSecretTest.test_no_replace_of_immutable_secret(self)`, `def CloudSecretTest.test_update_requires_observed_resource_version(self)`, `def CloudSecretTest.test_failed_readback_is_not_success(self)` |
| 파라미터 | `self`, `obj` |
| 호출 | `sample`, `decode`, `manifests`, `reconcile`, `patch.object`, `urlsplit`, `unquote` |
| 기능 | 임의 비밀번호로 네임스페이스·키·DB 드라이버·계정·Redis·Kafka 주소를 확인한다. 소유권 충돌, 반복 적용과 저장 결과 검증도 시험한다. |
