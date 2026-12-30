# kubernetes/ci-cd/argocd/stream_probe.py

| 항목 | 내용 |
|---|---|
| 경로 | [stream_probe.py](../../../../../srcs/kubernetes/ci-cd/argocd/stream_probe.py) |
| 시그니처 | `def redis_files(name)` · `def stream_state(app, mode)` · `def fingerprint(value)` · `def hadoop(*args)` · `def checkpoint(app, run, root)` · `def kafka(run)` · `def assignments(group, topic)` · `def main(app, mode=...)` |
| 파라미터 | `value` · `args` · `app` · `run` · `root` · group · topic · mode |
| 호출 | `read_bytes` · `main` · `sys.exit` · `type` · `hashlib.sha256` · `value.encode` · `subprocess.run` · `Path` · `ValueError` · `hadoop` · `int` · `json.loads` · `max` · `pin.read_bytes` · `re.findall` · `re.fullmatch` · `root.rstrip` · `root.split` · `Consumer` · `TopicPartition` · `client.close` · `client.committed` · `client.get_watermark_offsets` · `client.list_topics` · `map` · `set` · `str` · `checkpoint` · `fingerprint` · `json.dumps` · `kafka` · `os.environ.items` · `print` · AdminClient.describe_consumer_groups · assignments |
| 기능 | 피드백 체크포인트 경로의 Hadoop 조회만 JVM 힙 256 MiB와 호출당 85초를 사용한다. files 모드에서는 정해진 컨슈머 또는 복구 감시기 실행 파일 3개의 지문만 반환한다. Redis 두 모듈의 LF 기준 해시를 각 파드에서 읽는다. Delta 옵션 8개의 지문과 요청 시 실행 코드 3개의 SHA-256을 반환한다. Read-only probe executed in an existing stream container. Never create a checkpoint. Redis 그룹의 파티션 할당과 멤버별 코드 해시를 읽는다. |
