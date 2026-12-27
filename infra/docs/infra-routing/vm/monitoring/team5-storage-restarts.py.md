# vm/monitoring/team5-storage-restarts.py

| 항목 | 내용 |
|---|---|
| 경로 | [team5-storage-restarts.py](../../../../srcs/vm/monitoring/team5-storage-restarts.py) |
| 시그니처 | `<module>` · `def read(*cmd)` |
| 파라미터 | sys.argv[1] 서비스 단위명, *cmd |
| 호출 | journalctl, systemctl show, os.replace |
| 기능 | 현재 부팅의 서비스 시작 이력과 자동 재시작 수를 service-restarts.prom에 기록한다. |
