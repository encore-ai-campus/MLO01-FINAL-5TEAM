# cloud_app_config.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_secrets/files/cloud_app_config.py](../../../../../../srcs/ansible/roles/cloud_secrets/files/cloud_app_config.py) |
| 시그니처 | `def validate(config)`, `def encode(value)`, `def secret(name, fields, namespace="default", kind="Opaque")`, `def postgres(config, user, database="team5_shop", driver=None)`, `def serving(config)`, `def manifests(config)`, `def kubectl(action, obj)`, `def matches(current, desired)`, `def plan(desired)`, `def reconcile(mode, batch)` |
| 파라미터 | `config`, `value`, `name`, `fields`, `namespace`, `kind`, `user`, `database`, `driver`, `action`, `obj`, `current`, `desired`, `mode`, `batch` |
| 호출 | `quote`, `base64.b64encode`, `subprocess.run`, `kubectl`, `matches`, `manifests`, `plan`, `reconcile` |
| 기능 | 허용한 인증 키와 접속 정보로 Secret 9개를 구성한다. 전체 소유권을 검사한 뒤 필요한 객체만 생성·갱신하고 저장된 키와 값을 다시 확인한다. |
