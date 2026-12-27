# kubernetes/ci-cd/dispatcher/pinned_inputs.py

| 항목 | 내용 |
|---|---|
| 경로 | [pinned_inputs.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/pinned_inputs.py) |
| 시그니처 | `def daily(text)` · `def freeze(folder, files, revision)` · `def read(folder, frozen, name, revision)` |
| 파라미터 | 검증 폴더, 커밋, 파일과 해시 |
| 호출 | hashlib.sha256, Path.resolve |
| 기능 | 에이전트 간 전달 파일의 이름과 커밋 및 SHA-256을 검사한다. |
