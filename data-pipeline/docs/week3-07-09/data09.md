# 3주-데이터-09 Redis Sentinel 접속 전환

[Plane #200](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-200/)

Redis 실시간 반영(Spark 및 Kafka 직접 읽기), 최근 7일 관심 일 배치, 초기 적재·복구에서 같은 접속 함수를 사용한다. Sentinel에 등록된 주 서버 이름으로 쓰기 대상 주소를 찾는다. 이전 서버와의 연결이 끊기면 새 주소를 다시 찾는다. Sentinel 설정이 일부만 들어오면 오류로 종료한다.

## 팀 환경 설정

| 설정 | 값 |
| --- | --- |
| `DATA06_REDIS_SENTINELS` | 작업 컨테이너에서 접근 가능한 Sentinel 주소를 쉼표로 구분 |
| `DATA06_REDIS_SENTINEL_MASTER` | Sentinel의 모니터링 이름 |
| `DATA06_REDIS_DB` | 피처를 저장할 논리 DB 번호. 기본값은 0 |
| `DATA06_REDIS_USERNAME`, `DATA06_REDIS_PASSWORD` | Redis 인증을 쓰는 경우 배포 비밀 설정으로 주입 |
| `DATA06_REDIS_SENTINEL_USERNAME`, `DATA06_REDIS_SENTINEL_PASSWORD` | Sentinel 인증을 쓰는 경우 배포 비밀 설정으로 주입 |

Redis 반영 작업과 일 배치에 같은 연결 설정을 전달한다. Spark로 실행할 때는 Python 코드를 실행하는 드라이버 환경에 넣는다. Sentinel이 돌려준 주·복제본 주소와 포트는 작업 컨테이너에서 접근 가능해야 한다. 단일 Redis 로컬 시험은 기존 `--redis-url` 또는 `DATA06_REDIS_URL`을 사용한다.

## 로컬 시험 재현

저장소의 `recommendation-model` 디렉터리에서 아래 명령을 실행한다. Redis 8.2.11 주 서버 1대·복제본 1대와 Sentinel 3대를 별도 Docker 네트워크에 띄운다. 시험은 주 서버를 강제 종료한 뒤 기존 클라이언트로 다시 쓰고, 격리된 상태 키 한 개의 누락을 주입해 재적재를 대조한다.

```powershell
./data06/run_redis_sentinel_test.ps1 -Output 'data/week3-sentinel'
```

실시간 시험은 반영 작업이 호출하는 Redis 배치 적용 함수를, 일 배치 시험은 집계 결과를 게시하는 함수를 사용한다. 재적재 시험은 순서가 고정된 시험 이벤트와 실제 복구 작업의 Redis 교체 함수를 사용한다.

| 검증 항목 | 로컬 결과 |
| --- | --- |
| 시험 구성 | Redis 8.2.11, redis-py 7.4.1, 주 서버 1대·복제본 1대·Sentinel 3대 |
| 새 주 서버 재접속 | 강제 종료 요청부터 3.765초. 실시간·일 배치 클라이언트 재시작 없이 새 주 서버에 연결 |
| 전환 직후 표본 일치 | 5/5, 100%. 사용자 상태 2개, 재생 시각 1개, 일 배치 키 2개 |
| 전환 뒤 신규 쓰기 | 실시간 1건 반영, 동일 이벤트 재전송 1건 건너뜀. 일 배치 다음 날짜 게시 성공 |
| 누락 감지와 재적재 | 사용자 상태 키 1개 삭제 후 4/5(80%), 시험 이벤트에서 다시 계산해 재적재 후 5/5(100%) |
| 설정 확인 | Python 9개 구문 검사 및 단일·클러스터 Spark Compose 설정 전달 통과 |

시험 프로젝트 ID는 `mlo-sentinel-1b399859`이다. 주 서버를 내리기 전에 테스트 초기 쓰기가 복제본에 도달했는지 확인했다. 첫 시도에서 Docker 내부 DNS 이름이 컨테이너 종료 뒤 사라져 승격이 지연됐다. 최종 시험은 시험망 내 주 서버 주소를 고정했다. 위 값은 격리 환경 1회 실측이며, 팀 Redis와 전체 Kafka·Spark·Delta 복구 경로는 팀에서 별도로 확인한다.

## 팀 노트북에서 완료할 확인

1. 두 작업이 Sentinel 설정으로 뜨는지 확인하고, 재생을 멈춘 동일 경계에서 표본 키와 기대값을 기록한다. 복구에 쓸 Delta 버전과 Kafka 파티션별 위치도 남긴다.
2. 팀 시험 창에서 주 서버를 전환하고 재접속·신규 쓰기를 확인한다. 같은 경계의 키를 대조해 불일치가 있으면 재생과 쓰기 작업을 일시 중지한다.
3. 3주-데이터-06의 Delta 기반 복구 절차를 같은 경계에서 적용하고, 일 배치 피처가 달라졌다면 고정 Delta 버전에서 해당 집계·게시도 복구한다. 일치율 100%가 확인된 뒤 재개하고, 전환·대조·재개 로그를 남긴다.

표본 확인 도구 `data06/redis_sample.py`는 `{"키명":{"type":"string","value":"기대 문자열"}}` 형식의 JSON을 받는다. 해시는 필드별 문자열 객체, 리스트는 순서가 있는 문자열 배열을 값으로 사용한다. 불일치가 있으면 종료 코드 1을 반환한다. Redis 복제는 비동기이므로 주 서버 전환 뒤 쓰기 재개와 상태 일치를 각각 기록한다. [Redis Sentinel 문서](https://redis.io/docs/latest/operate/oss_and_stack/management/sentinel/)
