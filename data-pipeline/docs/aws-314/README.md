# 7주 데이터 02 · 전체 AWS 통합 검수

12월 30일 인프라 #325 배포 직후, 철거 전 수행한다. 기존 로그 대조 또는 모의 시험을 AWS 결과로 제출하지 않는다. 이 도구는 수집한 증빙만 읽는다.

## 준비 순서와 시간

각 단계 시작과 완료 시각을 UTC epoch 밀리초로 기록한다. Linux에서 date +%s%3N으로 확인할 수 있다. 아래 순서는 검수용 제안이다. 사전 적재한 항목은 적재 시간과 확인 시간을 구분한다. prep.json은 아래 순서의 JSON 배열이며 각 항목은 {"step":"catalog","reference":"실제 버전 또는 확인 기록","start_ms":...,"end_ms":...} 형태다.

1. catalog — 상품 목록 적재 건수와 해당 시점 조회 가능한 상품 3개 확인
2. interval — 짧은 재생 구간의 UTC 시작·끝, 입력 파일, 건수와 새 실행 ID 확정
3. topics — 원본·정제 토픽명, 파티션 수 일치, 시작 오프셋, Redis 대상 DB 확인
4. bundle — 모델 묶음과 관계표 버전, 체크섬 대조
5. current — current.json이 가리키는 버전과 API가 읽은 버전 일치 확인
6. fallback — 해당 시점의 base 또는 실행별 manifest와 체크섬, API 읽기 확인
7. grafana — Prometheus 수집 대상 상태와 Grafana에서 실제 지표 증가 확인

## 촬영 구간 수집

- 재생과 웹을 각각 분리한다. 재생은 replay/ 아래에, 웹은 상위 디렉터리에 proof.json과 times.txt를 둔다. 다른 실행과 섞지 말고 시험 대상 ID 범위만 추출한다. DB 0 재생과 DB 1 live의 실제 run_id를 각각 기록한다.
- proof.json은 기존 측정 형식의 source 및 refined 배열이다. 각 행은 partition, offset, timestamp=[시각유형,epoch_ms], v=메시지 객체를 포함한다. 재생은 통과 예정인 짧은 구간을 미리 정하고, 실패행을 임의로 빼지 않는다. 원본 건수는 사전 입력과 따로 대조한다.
- times.txt에는 해당 소비자 전체의 DATA06_LATENCY와 가능한 경우 DATA06_REDIS_APPLIED 로그를 저장한다. 후자는 benchmark_progress에서만 출력된다. 이미 수집 중이면 원본 위치와 응답 시각을 대조한다. 없으면 원본·판정·정제 밀리초 조합의 유일한 일치만 허용한다. 이 경우 Redis 응답 시각은 간접 대조다. 동일 시각 충돌은 검증 실패다.
- 새 세션에서 상품 2개 조회 후 홈, 세 번째 조회 반영 후 홈을 기록한다. screen.json의 view_ids에 조회 순서대로 세 이벤트 ID를 둔다. redis에는 해당 세션 hash 키 이름(key), features, feature_revision을 저장한다. before와 after에는 각 홈 응답의 request_id, session_id, feature_revision, is_fallback, recommendations(순서대로 상품 ID 배열)를 둔다. 화면에 버전이 없으면 동일 요청 ID의 API 피처 기록을 대조한다. 값을 추정하거나 임의 기입하지 않는다. 세 번째 조회 뒤 추가 행동 전에 Redis를 캡처한다.
- 기존 소비자 그룹의 오프셋을 변경하지 않는다. 인증값, 쿠키, 사용자 원문을 첨부하지 않는다. 시간 역전이 보이면 노드 시계부터 확인한다.

## 실행

data-pipeline 폴더에서 실행한다. 출력 JSON은 종료 코드 0일 때만 사용한다.

~~~sh
python -m unittest discover -s tests -p test_aws_integration_trace.py
python experiments/aws_integration_trace.py "$DIR" "$LIVE_RUN" --replay-run "$REPLAY_RUN" > "$DIR/result.json"
~~~

--trace-only는 한 구간의 로그만 대조한다. 전체 통과 근거로 사용하지 않는다. 최종 증빙에는 결과 JSON, AWS 환경 및 이미지 버전 증빙, 상품 조회·홈 응답 원본의 비식별 발췌, 실제 준비 순서와 소요 시간, Grafana 캡처를 함께 둔다.
