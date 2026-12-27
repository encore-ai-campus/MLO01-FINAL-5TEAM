# kubernetes/ci-cd/dispatcher/tests/test_preflight.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_preflight.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_preflight.py) |
| 시그니처 | `class Preflight(unittest.TestCase)` · `def Preflight.test_isolated_reader(self)` · `def Preflight.test_workspace(self)` · `def Preflight.test_source_guard(self)` · `def Preflight.test_job_bindings(self)` · `def Preflight.test_missing_review(self)` |
| 파라미터 | 합성 잡 메타데이터, 임시 검토 파일 |
| 호출 | preflight.controls, preflight.missing, pending_cd.settings |
| 기능 | 격리 실행, 임시 파일 제외, 보호 정책 변조와 잡별 설정 누락을 합성 자료로 검사한다. |
