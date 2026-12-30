# kubernetes/ci-cd/argocd/retraining_guard.py

| 항목 | 내용 |
|---|---|
| 경로 | [retraining_guard.py](../../../../../srcs/kubernetes/ci-cd/argocd/retraining_guard.py) |
| 시그니처 | `def status(connection)` · `def main()` · `def begin(image)` · `def finish(image, owner=...)` |
| 파라미터 | connection, image, owner |
| 호출 | `Path` · `len` · `main` · `print` · `sys.exit` · `ValueError` · `any` · `closing` · `connection.cursor` · `cursor.execute` · `cursor.fetchall` · `create_engine` · `engine.raw_connection` · `status` · `GATE.open` · `GATE.unlink` · `marker.write` · `GATE.read_text` · `TEMPLATE.read_bytes` · `TimeoutError` · `image.split` · `range` · `time.sleep` · `yaml.safe_load` |
| 기능 | 재생 중 자료 내보내기와 목록 갱신, 학습 요청이 진행 중이면 ML 이미지 교체를 대기시킨다. 공통 재학습과 성능 하락 요청의 미완료 실행 및 태스크, 재생기의 학습 요청이 남아 있으면 이미지 교체를 보류한다. 성능 하락 DAG 도입 전에는 기존 공통 DAG 검사를 유지한다. 복구 시에는 실패한 후보의 소유권과 이전 학습 이미지 및 커밋을 확인한 뒤 게이트를 해제한다. |
