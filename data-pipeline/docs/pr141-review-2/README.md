# PR #141 추가 리뷰 6건 수정

| 요청 | 반영 내용 | 로컬 검증 |
| --- | --- | --- |
| 형식 1 manifest·base 전환 | data_cutoff_utc 항목도 읽고, 기존 형식 1 객체는 보존한다. 같은 r1으로 조용히 건너뛰지 않고 다음 --revision 번호를 안내한다. 형식 2 r2 게시 뒤 같은 버전 재시도는 건너뛴다 | 실제 S3Mock의 구 manifest에서 형식 2 base r2 게시·재시도 성공 |
| 동시각 상품 정보 | October와 정제 Delta를 legacy_event_columns로 맞춘 뒤 원본 파일명·행 순번을 사용한다 | 같은 상품·시각의 가격 30/40, 행 순번 5/6에서 가격 40·brand-6 선택. 생성 시각을 고정한 두 번의 빌드 바이트 동일 |
| 남은 직접 Redis 접속 | data09/bootstrap_state.py와 재생 시계 쓰기도 connect_redis 사용 | 두 경로의 접속 회귀 검사, Sentinel 설정 우선 적용·설정 누락 거부 통과 |
| 버전별 시각 필드 선택 | schema_version=2일 때 새 이름을 읽고, 1에서는 기존 이름을 읽는다 | 형식 1에 새 이름이 덤으로 붙어도 판정 시각과 Delta 저장 시각이 일치 |
| 최근 행동 검증기 | 예측 요청에서 occurred_at·input_occurred_at 읽기. 내부 행동 목록은 저장 형식의 시각을 대응해 읽기 | 최신 이미지에서 입력 14건·예측 요청 10건 검증. Kafka 확인 실패 시 Redis 불변, 재시도 후 발행·반영 성공 |
| 회귀 단위 시험 | tests/test_wire_v2_contract.py 추가 | 팀 Spark 이미지에서 6개 모두 통과 |

## base 산출물

실제 10월 공용 사용자 2% 표본의 2019-10-25 이상·2019-11-01 미만 구매로 base를 다시 만들었다. format_version=2, list_version=pop-20191101T000000Z-r2이며 전체 200개, 카테고리 182개다. JSON SHA-256은 b566eb0f6400f63b8d66a0ab5246342260c6c3cfd22d74425a14cb096b38e210이다.

팀 S3의 기존 수정 번호를 확인해 다음 번호로 게시하고, 서비스 배포 이미지의 base도 생성 파일과 체크섬으로 교체해야 한다. 이번에는 로컬 생성·검증까지 진행했다.

## 재현 환경

Spark 4.2.0, Java 21, Delta 4.4.1, redis-py 7.4.1, confluent-kafka 2.16.1을 사용했다. 실제 Kafka·S3Mock 시험은 verify_wire_v2.py, 단위 시험은 tests/test_wire_v2_contract.py, 최근 행동·예측 요청은 verify_recent_actions.py로 실행했다. 결과 JSON과 로그는 증빙 폴더에 있다.

호스트 Python에 Spark나 botocore가 없으면 해당 의존성이 필요한 단위 시험은 건너뛴다. 팀 Spark 이미지와 S3 검증 런타임을 사용한 6개 통과 결과를 최종 증빙으로 삼는다.

## 남은 팀 확인

S3 실제 게시와 API 이미지 base 교체, 팀 Sentinel 주소·인증 및 실제 초기 적재·재생 시계 쓰기, 팀 화면/API 통합·전체 부하 성능 확인이 남아 있다. 이전 후속 항목인 DB 0·1 선택·rec:feat: 접두사·비로그인 구매·current_events 연결도 계속 남아 있다.
