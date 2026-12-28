# kubernetes/ci-cd/dispatcher/dag_bundle.py

| 항목 | 내용 |
|---|---|
| 경로 | [dag_bundle.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/dag_bundle.py) |
| 시그니처 | `<module>` · `def daily_template(source)` · `def bundle(directory)` · `def hashes(directory)` · `def promote(source, destination, approved)` |
| 파라미터 | source, directory, destination, approved |
| 호출 | bundle, compile, hashlib.sha256, path.read_text, path.resolve, ValueError |
| 기능 | 일반 DAG 세 파일의 구문과 해시를 확인하고 승인된 파일만 복사한다. 일 배치 템플릿의 DAG 참조를 GitOps 전용으로 바꾼다. |
