# 재생 Job 생성

| 항목 | 내용 |
|---|---|
| 경로 | [start.py](../../../../srcs/kubernetes/replay/start.py) |
| 시그니처 | `def prepare(data, run, expected)` · `def long_job(path, run_id)` · `def _write_review(candidate, path)` · `def launch(options)` · `def launch.managed_keys(policy)` · `def submit(run_id, job)` · `def submit.read(name)` · `def parse_args(argv)` |
| 파라미터 | 실행 ID, 현재 정책 사본, 게시 판본 또는 UTC 대상일 범위, 긴 재생용 Job 경로 |
| 호출 | `launch`가 검토용 권한안을 `_write_review`로 출력하거나, 시작 조건을 확인한 뒤 `submit`으로 Job을 제출한다. |
| 기능 | [일반·긴 재생 준비](../../../kubernetes/release.md)에서 RustFS 읽기 권한안을 생성한다. 별도 적용 뒤 명시적인 `--start`에서만 새 Job을 요청한다. |
