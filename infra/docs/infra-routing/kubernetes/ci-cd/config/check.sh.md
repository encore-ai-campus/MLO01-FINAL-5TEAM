# 서비스 설정 검사 진입점

| 항목 | 내용 |
|---|---|
| 경로 | [check.sh](../../../../../srcs/kubernetes/ci-cd/config/check.sh) |
| 시그니처 | `check.sh` |
| 파라미터 | 그룹 인자(기본 all), CONFIG_SECRET_KEYS_FILE, dispatcher/requirements.txt |
| 호출 | mktemp, python3 -m venv, pip install, config/check.py |
| 기능 | 그룹마다 check.py를 실행한다. 키 목록 파일이 지정되면 --secret-keys로 전달하고 검사 실패 시 중단한다. |
