# 320 일 마감 후 홈 이유 생성

[일 배치 규격](DAILY_REASONS.md)의 확정 입력과 데이터 담당의 공개 함수를 연결한다. 같은 실행의 마감 영수증, 공개된 행동 집계 원문과 별도 확인한 SHA-256, 상품 행, 근거 자료가 필요하다. 담당 배치에서 다음과 같이 호출한다.

```python
from ml.llm.reason_worker import DayInput, publisher, run_day

source = DayInput(run_id, day_close_receipt, summary_bytes, approved_summary_sha256)
result = run_day(source, rows, sources, publisher(redis_db0, replay_now), attempt_dir)
```

- `PYTHONPATH=data-pipeline`으로 실행한다. 팀 이미지에 공용 검사 의존성 및 `data08.publish_home_reasons`가 필요하다. `replay_now`는 생성이 끝난 시각의 재생 UTC 시각을 반환한다. 게시 모듈을 못 찾으면 중단한다.
- `ML_HOME_VERSION_FILE`은 전달받은 model-version.json 경로, `ML_HOME_VERSION_SHA256`은 별도로 확인한 승인 해시다. 서비스용 생성 버전을 사용한다. 상황용 LoRA는 허용하지 않는다.
- 배포 담당이 `RUNPOD_ENDPOINT_ID`와 `RUNPOD_API_KEY`를 제공한다. 키는 Kubernetes Secret에서만 주입한다. 승인된 엔드포인트인지 319번 확인 기록과 대조한 뒤 사용한다.
- 각 시도에 새 디렉터리를 지정한다. receipt.json에 요청·응답 해시와 경과 시간, 생성·통과·탈락 수와 공개 시각을 남긴다. 기존 판을 재사용하면 published가 false다. 응답이 불확실하면 자동 재호출하지 않는다. 공개 판과 실행 기록을 먼저 대조한다.
- 배치 중 방문별 표시 시간과 누락은 [표시 시간 검사](home_visits.py)에 별도 입력한다. 생성 호출 시간은 화면 표시 p95에 사용할 수 없다.
