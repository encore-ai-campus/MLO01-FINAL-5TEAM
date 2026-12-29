# kubernetes/ci-cd/argocd/prepare_lock_reads.py

| 항목 | 내용 |
|---|---|
| 경로 | [prepare_lock_reads.py](../../../../../srcs/kubernetes/ci-cd/argocd/prepare_lock_reads.py) |
| 시그니처 | `def render(original)` · `def prepare(source, destination)` · `def main()` |
| 파라미터 | `original` · `source` · `destination` |
| 호출 | `hashlib.sha256` · `Path.read_text` · `render` · `compile` · `os.open` · `os.fdopen` · `prepare` |
| 기능 | 검토한 제한기 버전과 기존 조회 분기를 확인하고 잠금 조회 코드를 포함한 새 로컬 파일을 생성한다. 기존 파일은 덮어쓰지 않으며 원본·사본 실행, SSH 접속과 서버 설치는 수행하지 않는다. |
