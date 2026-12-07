# Windows 백업 전용 실행기

| 항목 | 내용 |
|---|---|
| 경로 | [run-backup.ps1](../../../../../srcs/kubernetes/airflow/backup/run-backup.ps1) |
| 시그니처 | Windows OpenSSH에서 고정 명령으로 실행 |
| 파라미터 | `SSH_ORIGINAL_COMMAND` 값은 `backup`, `validate`, `alert-test` |
| 호출 | .240의 Python 3.12로 `rustfs-d-backup/run_once.py` 실행 |
| 기능 | 원격 종료 코드를 전달하고 이번 실행의 `verification.json`에서 성공 여부·스냅샷 ID를 확인한다. 알림 시험은 백업 시작 전에 42로 종료한다. |
