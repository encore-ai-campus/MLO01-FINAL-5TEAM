# kubernetes/ci-cd/dispatcher/pinned_inputs.py

| 항목 | 내용 |
|---|---|
| 경로 | [pinned_inputs.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/pinned_inputs.py) |
| 시그니처 | `def daily(text)` · `def freeze(folder, files, revision)` · `def read(folder, frozen, name, revision)` |
| 파라미터 | 검증 폴더, 커밋, 파일과 해시 |
| 호출 | hashlib.sha256, Path.resolve |
| 기능 | 검증된 Nginx 설정과 일 배치 템플릿을 GitOps 커밋 및 SHA-256에 묶어 후속 에이전트가 재검증하도록 한다. |
