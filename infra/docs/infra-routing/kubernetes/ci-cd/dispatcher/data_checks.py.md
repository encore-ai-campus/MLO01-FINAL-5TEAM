# 데이터 파이프라인 검사

| 항목 | 내용 |
|---|---|
| 경로 | [data_checks.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/data_checks.py) |
| 시그니처 | `<module>` · `def main()` |
| 파라미터 | `sys.argv` · `offline` · `spark` · `OFFLINE` · `SPARK` |
| 호출 | `Path` · `main` · `str` · `unittest.TestSuite` · `unittest.defaultTestLoader.loadTestsFromName` · `tests.countTestCases` · `suite.addTests` · `unittest.TextTestRunner` · `result.wasSuccessful` · `SystemExit` |
| 기능 | 일반 Python과 격리 Spark 이미지에서 실행할 검사 목록을 분리하고 누락·빈 목록·실패·건너뛰기를 차단한다. |
