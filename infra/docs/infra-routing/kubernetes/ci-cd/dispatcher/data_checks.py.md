# 데이터 파이프라인 검사

| 항목 | 내용 |
|---|---|
| 경로 | [data_checks.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/data_checks.py) |
| 시그니처 | `def prepare_redis()` · `<module>` · `def _run_redis_worker_tests()` · `def main()` |
| 파라미터 | `redis` · `redis-worker` · `CI_DISPOSABLE_REDIS_ID` · `DATA01_TEST_REDIS_URL` · `DATA04_TEST_REDIS_URL` · `DATA09_TEST_REDIS_URL` · `DATA01_TEST_SIX_MINUTES` · `REDIS_WORKER` · `REDIS` · `sys.argv` · `offline` · `spark` · `OFFLINE` · `SPARK` |
| 호출 | `os.environ.get` · `os.environ.pop` · `Redis` · client.info · `prepare_redis` · `_run_redis_worker_tests` · `subprocess.run` · case.id · workers.countTestCases · `len` · `Path` · `main` · `str` · `unittest.TestSuite` · `unittest.defaultTestLoader.loadTestsFromName` · tests.countTestCases · suite.addTests · `unittest.TextTestRunner` · result.wasSuccessful · `SystemExit` |
| 기능 | 임시 Redis의 실행 ID가 일치할 때만 루프백으로 검사하고 복구 워커는 사례별로 별도 프로세스에서 실행한다. 일반 Python과 격리 Spark 이미지에서 실행할 검사 목록을 분리하고 누락·빈 목록·실패·건너뛰기를 차단한다. |
