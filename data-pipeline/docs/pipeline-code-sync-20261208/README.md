# 파이프라인 코드 동기화 — 2026-12-08

GitHub dev `d749b854762fc3933f3d0651946fb4d3f1d75f3f`를 기준으로 작업한다. PR #217·#237은 이미 병합되어 있다.

VM에는 GitHub에 없는 계층별 Delta 경로 선택 코드가 있었다. 이를 `data06/delta_paths.py`에 보존하고 `refined.action_table`에서도 같은 함수를 사용한다. 환경 변수는 기존 `DATA06_BRONZE_DELTA_URI`, `DATA06_SILVER_DELTA_URI`, `DATA06_GOLD_DELTA_URI`를 그대로 사용한다. 세 변수가 없으면 기존 `DATA06_ACTION_DELTA_URI`, 이것도 없으면 로컬 Path를 사용한다. 일부 계층만 설정되거나 모르는 표를 지정하면 저장 전에 실패한다.

피드백 적재 작업에만 있던 `feedback_storage.py`도 현재 배포본 그대로 보존했다. `DATA06_FEEDBACK_DELTA_URI`가 없으면 기존 NFS 경로를 유지하고, 설정한 실행은 저장 위치 계약을 고정한다. 기존 표가 있는 실행의 임의 경로 변경을 금지한다.

## 검증

- 경로 규칙 6개: 로컬·단일 객체 저장소·계층별 저장소·live 표·골드 구명칭·설정 누락·모르는 표 검사.
- 실제 팀 Spark 이미지의 임시 디렉터리에서 경로·관심 피처·판정 호환 18개 통과. 실제 Redis 소비 이미지에서 지표 시험 6개 통과. 공용 작업과 별도 Python 프로세스에서 시험했으며 실제 이벤트를 발행하지 않았다.
- Windows 기본 Python에는 redis/prometheus-client가 없어 관련 시험 import가 실패했다. 해당 시험은 의존성이 설치된 위 팀 이미지에서 재실행해 통과했다. Spark 시험을 건너뛴 결과를 성공으로 세지 않았다.

## 배포 원칙

- 대상은 `spark-decision`, `delta-loader`, `redis-consumer`, `feedback-rehearsal-pvc`의 파이프라인 Python 코드뿐이다.
- GitHub에 있는 같은 소스 묶음을 immutable ConfigMap으로 고정해 드라이버와 실행기 모두에 배포한다. 기존 두 파일/지표 전용 코드 마운트의 겹치는 경로는 새 릴리스 마운트로 대체한다.
- 실행 ID·토픽·DB·JCEKS·저장소 URI·체크포인트·Spark 자원·트리거는 바꾸지 않는다. 기존 실행의 inline metadata 옵션은 비활성으로 유지한다.
- 기존 Deployment 템플릿은 컨트롤 플레인에 보관한다. 동일 체크포인트에 두 드라이버가 붙지 않도록 각 작업을 0개로 중지하고 종료를 확인한 뒤 코드만 교체하여 1개로 재기동한다.
- Redis 최근 행동·관심·구매·내부 상태 해시와 Kafka 그룹 위치를 교체 전후 대조한다. 값 차이나 기동 실패 시 기존 템플릿으로 복원한다.
- 웹·ML·Airflow·infra 소스와 다른 Deployment는 변경하지 않는다. 공용 라이브러리를 다른 담당 소스에서 복사해 덮어쓰지 않는다.
- 전체 11월 재생·성능 부하 시험은 실행하지 않는다. 프로세스 재시작으로 Histogram 카운터가 초기화되는 것은 정상이며 데이터 재반영과 구분한다.

최종 런타임 해시 및 상태 확인 결과는 `verification.json`에 기록한다. PR 병합 전에는 GitHub PR 브랜치가 배포 소스이며 dev 병합 대기를 명시한다.
