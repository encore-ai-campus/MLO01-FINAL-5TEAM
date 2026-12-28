# Redis 컨슈머 이미지 전환 비교

| 항목 | 내용 |
|---|---|
| 경로 | [redis_transition.py](../../../../../srcs/kubernetes/ci-cd/argocd/redis_transition.py) |
| 시그니처 | `def validate_consumer(doc)` · `def check(old, candidate, image, mounted)` · `def deployment(path)` |
| 파라미터 | `doc` · `old` · `candidate` · `image` · `mounted` · `path` |
| 호출 | `require` · `check_mount` · `deepcopy` · `validate_consumer` · `re.fullmatch` · `yaml.safe_load_all` · `check` · `deployment` |
| 기능 | 기존 Redis 이미지와 마운트 해시를 확인한 뒤 새 digest 적용 및 코드 볼륨 제거 이외의 변경을 거부한다. 로컬 비교 전용이며 배포 권한을 부여하지 않는다. |
