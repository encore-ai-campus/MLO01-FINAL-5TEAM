# kubernetes/ci-cd/dispatcher/data_gate.py

| 항목 | 내용 |
|---|---|
| 경로 | [data_gate.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/data_gate.py) |
| 시그니처 | `def require_runners(commits)` · `def base_for(path)` · `def revisions(base, head)` · `def revisions.git(*args)` · `def verify_log(row, folder)` · `def validate(batch, expected, folder, status)` · `def receipt(path, base, passed)` · `def save(path, record)` · `def check()` · `def main()` |
| 파라미터 | `check` · `save` · `CI_REVISION` · `CI_BASE` · `CI_DATA_INITIAL_BASE` · `BUILD_NUMBER` · `DATA_GATE_FAILED` |
| 호출 | `git cat-file` · `success.require_mount` · `checks.install_data_dependencies` · `git rev-list` · `ci_commit_gate.py` · `os.replace` |
| 기능 | 검사 범위와 커밋별 로그를 확인한다. 실패 요약 뒤에 기존 offline 실행기의 종료 문구 한 줄이 있어도 실패로 기록한다. 완료된 검사만 마지막 검사 기록에 반영하며 빌드 번호가 오래됐거나 기준 SHA가 달라지면 저장을 막는다. |
