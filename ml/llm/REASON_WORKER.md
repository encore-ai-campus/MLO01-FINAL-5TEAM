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
- 각 시도에 동일한 영속 상위 디렉터리 아래 새 하위 디렉터리를 지정한다. `receipt.json`에 입력 검수 요약, 요청·응답 해시와 경과 시간, 생성·통과·탈락 수와 공개 시각을 남긴다.
- 배치 중 방문별 표시 시간과 누락은 [표시 시간 검사](home_visits.py)에 별도 입력한다. 생성 호출 시간은 화면 표시 p95에 사용할 수 없다.

## 모델 호출 전 상품 근거 검수

실행 담당자는 같은 마감에서 읽은 상품별 근거와 [확정된 조회 조건](DAILY_REASONS.md)을 연결한다. `summary.json`만으로 상품 행을 구성할 수 없다. 행동 근거에 팀 조회기를 쓸 경우 같은 실행의 통계 판에서 `stats.parquet`와 `pairs.parquet`를 읽을 수 있어야 한다.

```python
from ml.llm.reason_worker import load_plan, preflight_day

plan = load_plan(version_bytes, approved_version_sha256)
rows = tuple(rows)
report = preflight_day(source, rows, plan, sources)
```

[사전 검사](day_inputs.py)는 마감 완료 기록과 요약 원문 해시, 상품 JSON 형식, 근거 시점·버전·상품, 이유별 숫자와 허용 표현을 확인한다. 해당 종류에 필요한 브랜드 속성명, 최소 구매 비율, 분류별 가격 상한과 경계 포함 여부가 없으면 중단한다. 시험용 값을 기본값으로 넣지 않는다. 결과에는 상품 수, 종류별 건수, 판 정보와 입력 해시가 있다. 모델 호출과 Redis 게시가 없으며 `run_day`에서도 모든 행을 먼저 검증하고 같은 조회 결과를 사용한다.

## 재실행 판단

- [실행 기록](day_guard.py)은 재생 실행 ID와 UTC 마감을 기준으로 상위 디렉터리에 `.home-<해시>`를 한 번만 만든다. 동시에 시도하는 작업자는 같은 경로와 원자적인 디렉터리 생성을 지원하는 파일시스템을 사용해야 한다. 별도 로컬 디스크끼리의 동시 실행은 막을 수 없다. 팀의 공용 실행 잠금을 유지한다.
- 완료 기록과 입력 해시, 모델 버전, Redis의 해당 마감 색인·내용·공개 시각이 모두 맞으면 최초 결과를 돌려준다. `published=false`와 빈 `calls`가 재사용을 뜻한다. 생성·통과·탈락 수는 최초 판 기준이므로 다시 합산하지 않는다.
- 기존 판만 있거나 실행 중단·시간 초과·내용 변경으로 확정할 수 없으면 호출을 보류한다. 새 시도 폴더를 만들어도 보류는 유지된다. 담당자가 이전 시도의 기록과 게시 판을 대조할 때까지 기록을 지우거나 다른 경로로 우회하지 않는다. 배치에서는 기록을 관리하는 `run_day`를 사용한다.

## 모델 응답 시간 초과 복구

자동 작업은 계속 `run_day`만 사용한다. 모델 호출이 시간 초과되면 해당 마감만 보류한다. [복구 절차와 승인 입력](DAY_RECOVERY.md)에 따라 처리 여부가 확인된 경우에만 운영 담당자가 같은 영속 경로에서 `resume_day`를 한 번 호출한다. 승인되지 않았거나 원본 기록이 불충분하면 재개할 수 없다. 홈에서 노출되는 문구와 이전 판 선택 조건도 절차서에 정리했다.
