# kubernetes/ci-cd/dispatcher/preflight.py

| 항목 | 내용 |
|---|---|
| 경로 | [preflight.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/preflight.py) |
| 시그니처 | `def controls(root)` · `def missing(data, digest, config=...)` |
| 파라미터 | --evidence, --config, root, data, digest |
| 호출 | ci.control_review, discord_approval.ids, approver_ids |
| 기능 | 제어 파일 4개의 해시, 등록 앱, 보호 정책을 확인한다. 잡별 플래그·자격 증명 ID·승인자와 제출된 점검 기록을 대조한다. 자료가 없으면 종료 코드 2를 반환한다. |
