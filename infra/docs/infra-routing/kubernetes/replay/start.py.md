# 재생 Job 생성

| 항목 | 내용 |
|---|---|
| 경로 | [start.py](../../../../srcs/kubernetes/replay/start.py) |
| 시그니처 | `infra/srcs/kubernetes/replay/start.py::prepare(data, run, expected)` |
| 파라미터 | 실행 ID, 현재 정책 사본, 게시 판본 또는 UTC 대상일 범위, 긴 재생용 Job 경로 |
| 호출 | 재생 시작 명령에서 호출한다. |
| 기능 | [일반·긴 재생 준비](../../../kubernetes/release.md)에서 RustFS 읽기 권한안을 생성한다. 별도 적용 뒤 명시적인 `--start`에서만 새 Job을 요청한다. |
