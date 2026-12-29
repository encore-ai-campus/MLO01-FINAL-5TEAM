# Redis 컨슈머 이미지 전환 비교

| 항목 | 내용 |
|---|---|
| 경로 | [redis_transition.py](../../../../../srcs/kubernetes/ci-cd/argocd/redis_transition.py) |
| 시그니처 | `def validate_watcher(doc, image)` · `def legacy_patch(entry)` · `def prepare(directory, image)` · `def validate_consumer(doc)` · `def check(old, candidate, image, mounted)` · `def deployment(path)` |
| 파라미터 | `entry` · `directory` · `doc` · `old` · `candidate` · `image` · `mounted` · `path` |
| 호출 | `redis_mode` · `PATCH_SLOTS.get` · `digest` · `yaml.safe_load` · `require` · `check_mount` · `deepcopy` · `validate_consumer` · `re.fullmatch` · `yaml.safe_load_all` · `check` · `deployment` |
| 기능 | 감시기 1개와 읽기 전용 delta-state PVC를 유지하고 추가 코드 경로 마운트를 거부한다. 기존 GitOps 순서(인덱스 1)와 운영 순서(인덱스 2)의 패치 해시만 허용한다. 해시에 대응하는 위치에 코드 볼륨과 마운트를 재구성하고, 컨슈머와 복구 워커의 이미지가 같을 때 첫 교체에서 제거할 패치를 반환한다. 기존 Redis 이미지와 마운트 해시를 확인한 뒤 새 digest 적용 및 코드 볼륨 제거 이외의 변경을 거부한다. 구조 검사만으로 배포 권한을 부여하지 않는다. |
