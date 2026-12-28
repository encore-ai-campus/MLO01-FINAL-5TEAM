# transfer.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/transfer.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/transfer.py) |
| 시그니처 | `<module>`, `def identity(task, args)`, `def digest(path)`, `def _chunks(stream, size, error)`, `def send(stream, info, base, paths)`, `def receive(stream, empty)` |
| 파라미터 | `task`, `args`, `path`, `stream`, `size`, `error`, `info`, `base`, `paths`, `empty` |
| 호출 | `re.fullmatch`, `hashlib.file_digest`, `json.dumps`, `digest`, `_chunks`, `stream.write`, `json.loads`, `shutil.disk_usage`, `hashlib.sha256`, `stream.read` |
| 기능 | 허용한 태스크와 실행 ID를 검사하고 파일 크기와 SHA-256을 검증하며 양방향으로 전송한다. |
