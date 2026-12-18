# 재생 Job 생성

| 항목 | 내용 |
|---|---|
| 경로 | [start.py](../../../../srcs/kubernetes/replay/start.py) |
| 시그니처 | `infra/srcs/kubernetes/replay/start.py::prepare(data, run, expected)` |
| 파라미터 | 실행 ID와 재생 템플릿 및 실행 설정 |
| 호출 | 재생 시작 명령에서 호출한다. |
| 기능 | 승인된 명세와 이미지 digest를 확인해 새 Job만 생성한다. |
