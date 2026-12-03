# 3주차 데이터 파이프라인 인계

기준은 팀 `dev`의 `8485e32`다. 아래 결과는 로컬 시험과 공유 산출물을 기준으로 기록했다. 팀 클러스터에서 확인할 조건은 각 카드에 남겼다.

12/03 데이터-02 행만 최신 `dev` `40170bf`와 VM 재검증에 맞춰 보완했다. 다른 카드 행은 기존 기록을 유지했다.

| Plane 카드 | 코드와 산출물 | 확인한 내용과 남은 검증 |
| --- | --- | --- |
| [데이터-01 #167](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-167/) | `data06/refined.py`, `data06/online_features/`, `data06/feature_history.py`, `reco/replay_status.py`, `data06/verify_session_write_failures.py`, `data06/compare_data03_day.py` | 재생 시계, 세션 처리 위치, 오늘 관심 중복 방지, 예측 요청 발행·Redis 쓰기 후 복구를 로컬에서 확인했다. 발행 후 장애 시 같은 요청이 Kafka에 한 번 재전송될 수 있다. 팀 예측 소비자의 중복 제거와 공식 지연·동기화 검증이 남았다. |
| [데이터-02 #168](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-168/) | `experiments/week3_wbs_exports.py purchase`, `reco/visit_outcomes.py`, `data06/session_outcomes.py`, `data06/completion_guard.py`, `tests/test_done_02510.py` | 10월 입력 804,279행(확정804,123·대기150·제외6). VM 재생 결과5,157행(구매1,022·미구매3,700·미종료435), 완료 경계·공통 코드 대조 완료. PM이12/03 데이터 기준 충족을 확인했고 ML이11:01 수신 확인했다. 10월 내보내기·재생 결과가 같은 `reco.visit_outcomes`를 사용하도록 연결했다. 기존 월간11월216,830행과 실제6시간5,157행을 구분한다. 학습표/정답 파일은 변경하지 않았다. |
| [데이터-03 #169](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-169/) | `data09/daily_quality_batch.py`, `data09/quality_report_inputs.py`, `data09/required_event_checks.txt` | 11월 하루치 6,395,377행의 필수 검사 10건이 통과했다. 실패·SQL 오류·검사 누락은 차단하고 경고는 진행했다. 팀 Airflow와 알림 채널 검증이 남았다. |
| [데이터-04 #170](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-170/) | `reco/core.py`, `experiments/week3_wbs_exports.py ranking`, `experiments/feature_parity.py` | 10월 8·15·22·25일 기준 관계표로 요청 26,000건, 후보 2,600,000행의 학습표를 생성했다. 추천 API 연결은 백엔드-04에서 확인한다. |
| [데이터-05 #171](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-171/) | `data06/feedback.py`, `data06/verify_feedback.py` | Kafka→Delta 고유 로그 16건을 대조했다. 재생 ID가 없는 화면 로그가 포함되며 누락·중복은 0건이다. 실제 API 발행과 팀 환경 지연 측정이 남았다. |
| [데이터-06 #172](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-172/) | `data06/recover_redis.py`, `data06/verify_prediction_recovery.py`, 기존 `data09/bootstrap_state.py` | 시점 초기 적재와 정제 이력 복구, 예측 요청 재발행을 로컬에서 확인했다. 팀 Redis의 11월 첫 요청과 실제 서비스 연동을 확인한다. |
| [데이터-07 #194](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-194/) | `data06/spark_decision.py`, `data06/replay_policy.py`, `data06/verify_decision_retention.py`, `reco/rename_common_parquet_columns.py` | 교차 키 재전송·재시작에서 중복 통과 0건. 보존 3시간에서 10배속 허용·18배속 차단을 확인했다. 새 실행 ID와 체크포인트로 팀 처리량을 재측정한다. |
| [데이터-08 #195](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-195/) | `data06/verify_driver_replacement.py` | 로컬 Spark 드라이버 교체 후 밀린 28건을 이어 처리했고 Redis·Delta 누락·중복은 0건이었다. 다른 팀 노드와 객체 저장소 체크포인트 복구 시험이 남았다. |
| [데이터-09 #200](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-200/) | 팀 Redis Sentinel 배포·전환 의존 | Sentinel 접속·전환 후 동일 논리 DB 사용과 읽기·쓰기 일치는 팀 환경에서 검증한다. |
| [데이터-10 #201](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-201/) | `reco/prediction_labels.py`, `data06/verify_prediction_label_boundaries.py` | 늦은 세션 제외와 미구매 확정 경계 포함 14건을 확인했다. 팀 Delta 및 ML 읽기 연결이 남았다. |
| [백엔드-04 #182](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-182/) · [기존 합의 #13](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-13/) | **`data-pipeline/data06/online_features/`** · [호출 계약](data06/online_features/README.md) | 비동기 세션·사용자·후보 읽기, 처리 위치 확인, 자료 없음과 조회 실패 구분, 관심 신호를 넘긴다. 추천 API 통합과 Sentinel 재접속 시 논리 DB 전환은 팀에서 확인한다. |
| [PM-05 #165](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5R-165/) | `experiments/local_integration.py`, `experiments/integration_request_bundle.py`, `experiments/integration_request_redis.py`, `experiments/verify_redis_contract.py` | 고정 요청의 Redis 상태, 후보 100개·피처 18개·상위 추천 10개 로컬 재현 자료를 만들었다. 팀 공용 데이터·모델·실제 서빙을 연결한다. |

## 성능 기록

하루치 119,424건·10배속에서 Redis Spark 1초와 Kafka 직접 읽기의 Kafka→Redis p95/p99는 각각 5.655/6.363초, 4.512/5.237초였다. Spark 0.5초 Redis 방식은 Kafka 발행 시간 초과로 중단됐다. 이후 동일 556건에서 교차 키 검사 추가 전 5.227/6.033초, 현재 판정 8.086/8.496초였다. 각각 p95 3초·p99 5초 목표를 초과했다. 정상 재생 Redis·Delta 누락·중복은 0건이었다. 본 실행들은 로컬 지연 기록이며 예측 요청의 Kafka 확인을 포함한 팀 공식 측정은 진행 대상이다.

## 팀 경로와 로컬 재현

- 저장소 루트에서 Spark 실행 이미지를 빌드할 때 `docker build -f data-pipeline/data06/Dockerfile .`를 사용한다. 공용 함수는 루트 `libs/`를 사용한다.
- 학습표 생성 명령은 루트와 `data-pipeline`을 Python 경로에 두고 `python data-pipeline/experiments/week3_wbs_exports.py --help`로 확인한다. 전체 Parquet·모델·검증 ZIP은 Plane 각 카드의 공유 자료 경로를 사용한다.
- 데이터-07의 판정 상태 형식을 적용하는 실행에는 새 실행 ID·토픽·체크포인트를 사용한다.
