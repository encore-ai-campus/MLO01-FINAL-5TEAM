# receipt_scope.py

| 항목 | 내용 |
|---|---|
| 경로 | [receipt_scope.py](../../../../../srcs/kubernetes/ci-cd/argocd/receipt_scope.py) |
| 시그니처 | `<module>` · `def matches(record, ledger)` · `def independent(candidate, paths)` · `def unchanged(candidate, head)` · `def compatible(record, head, root)` · `def bound(record, head, root)` · `def verify_checkout(candidate, head)` |
| 파라미터 | record, head, root, ledger, paths, candidate |
| 호출 | success.published, detector.plan, git merge-base, git diff |
| 기능 | 게시 기록의 빌드 번호와 이미지 digest를 대조하고 조상 커밋과 현재 dev의 변경 경로가 빌드에 영향을 주는지 검사한다. |
