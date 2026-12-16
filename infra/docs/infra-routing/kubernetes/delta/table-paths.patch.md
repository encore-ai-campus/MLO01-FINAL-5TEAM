# Delta 테이블 분류

| 항목 | 내용 |
|---|---|
| 경로 | [table-paths.patch](../../../../srcs/kubernetes/delta/table-paths.patch) |
| 시그니처 | `refined.action_table(root, name)` |
| 파라미터 | 실행별 상태 디렉터리 `root`, 테이블 이름 `name`, Bronze·Silver·Gold URI 세 개 |
| 호출 | `delta_worker`, `write_action_contract`, `inspect_worker` 등이 테이블 위치를 찾을 때 사용한다. |
| 기능 | 각 테이블을 해당 계층의 `<루트>/<실행ID>/<테이블>`로 연결한다. 세 URI를 모두 생략하면 기존 dev 경로 규칙을 사용한다. |
