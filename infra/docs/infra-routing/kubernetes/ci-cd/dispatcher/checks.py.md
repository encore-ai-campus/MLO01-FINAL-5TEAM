# kubernetes/ci-cd/dispatcher/checks.py

| 항목 | 내용 |
|---|---|
| 경로 | [checks.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/checks.py) |
| 시그니처 | `def install_kubectl(directory)` · `def test_environment()` · `def python(*args)` · `def validate_files(paths)` · `def main()` · `def run_suites(checks, *, gitops=...)` · `def validate_monitoring(client, changed)` |
| 파라미터 | CD_* · REDEPLOY_SERVICE · `args` · `paths` · `directory` · `checks` · `--install-kubectl` · `PATH` · `client` · `changed` |
| 호출 | `python -B -m unittest infra.test.replay_policy_prepare_test` · `dispatcher/data_checks.py offline` · `env.update` · `infra.test.day_close_boundary_test` · `test_environment` · `sh ml/run-tests.sh --airflow-only` · os.environ.items · `Path` · `main` · `subprocess.run` · `compile` · `file.is_file` · `file.is_symlink` · `file.read_bytes` · `file.read_text` · `json.loads` · `tomllib.loads` · `list` · `yaml.safe_load_all` · `plan.get` · `python` · `set` · `validate_files` · `argparse.ArgumentParser` · `parser.add_argument` · `parser.parse_args` · `platform.machine` · `binary.open` · `hashlib.file_digest` · `binary.chmod` · `tempfile.TemporaryDirectory` · `install_kubectl` · `shutil.which` · `print` · `run_suites` · `curl` · `kubectl version --client` · `validate_monitoring` · `kubectl kustomize` |
| 기능 | `replay-policy`가 선택되면 재생 정책 준비 단위 테스트를 실행한다. 파이프라인 공통 검사에 필요한 패키지를 설치하고 데이터 검사, 일 마감 경계와 Redis 지연 검사를 선택한다. ML 단계가 없을 때 Airflow·태스크·일 마감 변경에 대해 Airflow 단위 검사를 한 번 실행한다. 오프라인 단위 검사 하위 프로세스에서만 잡의 CD 설정과 재배포 대상을 제외한다. Ruff 설정은 TOML 문법을 검사한다. Git 변경 파일과 대기 후보에서 이어받은 설정 파일을 검증한다. 계획이 지정한 검사와 공통 회귀 테스트를 실행한다. 검사 대상이 있는 경우에만 Jenkins 설치 옵션으로 Linux 클라이언트를 내려받고 SHA-256을 대조한다. 설치 옵션이 없으면 PATH에서 찾는다. 모니터링 검사에서 변경된 `data-alerts`와 `purchase` 디렉터리를 각각 한 번씩 렌더링한다. ConfigMap 입력 누락 등으로 렌더링이 실패하면 빌드 전에 중단한다. 알림 프로그램은 실행하지 않는다. |
| GitOps 전환 | GitOps 기준 커밋이 있으면 빌드가 없는 경우에도 렌더링 검사를 먼저 실행한다. |
