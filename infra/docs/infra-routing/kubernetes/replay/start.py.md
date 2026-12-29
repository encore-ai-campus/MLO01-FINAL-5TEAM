# 재생 Job 생성

| 항목 | 내용 |
|---|---|
| 경로 | [start.py](../../../../srcs/kubernetes/replay/start.py) |
| 시그니처 | `def workload(root, run_id)` · `def retraining_end(speed)` · `def _set_producer_end(producer, end)` · `def configure_retraining(job, speed)` · `def prepare(data, run, expected)` · `def long_job(path, run_id)` · `def _write_review(candidate, path)` · `def _review_job(options)` · `def launch(options)` · `def launch.managed_keys(policy)` · `def submit(run_id, job, retraining_speed=..., *, delta_root=...)` · `def submit.read(name)` · `def parse_args(argv)` |
| 파라미터 | 실행 ID, 현재 정책 사본, 게시 판본 또는 UTC 대상일 범위, 긴 재생용 Job 경로, 선택 사항인 재학습 시험 배속(10·15) |
| 호출 | `launch`는 `_review_job`으로 긴 재생 설정을 검사한다. 시험 배속을 지정하면 `configure_retraining`에서 `retraining_end`와 `_set_producer_end`로 종료 시각을 넣는다. `_write_review`로 권한안을 출력하거나 시작 조건을 확인한 뒤 `submit`으로 Job을 제출한다. |
| 기능 | 일반 재생 시작 전에 --delta-state-root 아래 입력과 실행 설정을 확인하고, verify-replay-input이 실제 마운트를 검사한다. [일반·긴 재생 준비](../../../kubernetes/release.md)에서 RustFS 읽기 권한안을 생성한다. 별도 적용 뒤 명시적인 `--start`에서만 새 Job을 요청한다. 재학습 시험은 실행별 배속이 일치해야 하며 12월 1일 경계 이후 5시간 분량을 지정한다. |
