# kubernetes/ci-cd/argocd/retraining_guard.py

| 항목 | 내용 |
|---|---|
| 경로 | [retraining_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/retraining_guard.py) |
| 시그니처 | `def status(connection)` · `def main()` · `def begin(image)` · `def finish(image, owner=None)` |
| 파라미터 | connection, image, owner |
| 호출 | `Path` · `len` · `main` · `print` · `sys.exit` · `ValueError` · `any` · `closing` · `connection.cursor` · `cursor.execute` · `cursor.fetchall` · `create_engine` · `engine.raw_connection` · `status` · `GATE.open` · `GATE.unlink` · `marker.write` · `GATE.read_text` · `TEMPLATE.read_bytes` · `TimeoutError` · `image.split` · `range` · `time.sleep` · `yaml.safe_load` |
| 기능 | Read the scheduler's Airflow 3.4 metadata in one snapshot. No task payloads or secrets. 복구 시에는 실패한 후보의 소유권과 이전 학습 이미지 및 커밋을 확인한 뒤 게이트를 해제한다. |
